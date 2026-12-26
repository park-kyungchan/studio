import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path

from studio.cli import init_schema, main as cli_main
from studio.db import connect

_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="xl/workbook.xml"/>'
    "</Relationships>"
)


def _make_raw_xlsx(path: Path, sheets: list[tuple[str, str]]) -> None:
    ov = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{ov}</Types>",
        )
        z.writestr("_rels/.rels", _RELS)
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>"
            + "".join(f'<sheet name="{nm}" sheetId="{i}" r:id="rId{i}"/>' for i, (nm, _) in enumerate(sheets, 1))
            + "</sheets></workbook>",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(
                f'<Relationship Id="rId{i}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{i}.xml"/>'
                for i in range(1, len(sheets) + 1)
            )
            + "</Relationships>",
        )
        for i, (_, xml) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", xml)


def _cell_text(ref: str, value: str, *, preserve: bool = False) -> str:
    sp = ' xml:space="preserve"' if preserve else ""
    esc = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f'<c r="{ref}" t="inlineStr"><is><t{sp}>{esc}</t></is></c>'


def _preview_cell(table: dict, row_num: int, col_letter: str) -> str:
    row = next(r for r in table["preview_rows"] if r["row"] == row_num)
    return next(c["text"] for c in row["cells"] if c["col"] == col_letter)


def _row_by_num(rows_rep: dict, row_num: int) -> str:
    return next(r["text"] for r in rows_rep["rows"] if r["row"] == row_num)


def _table_by_file(look: dict, rel_path: str) -> dict:
    return next(t for t in look["tables"] if t["rel_path"] == rel_path)


def _col_by_name(table: dict, name: str) -> dict:
    return next(c for c in table["columns"] if c["name"] == name)


class IntakeDbBreakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_url = os.environ["DATABASE_URL"]
        cls.tmp = Path(tempfile.mkdtemp(prefix="studio_breaks_db_"))
        cls.files_dir = cls.tmp / "blobs"
        cls._prev_files = os.environ.get("STUDIO_FILES")
        os.environ["STUDIO_FILES"] = str(cls.files_dir)
        with connect(cls.db_url) as c:
            init_schema(c)

    @classmethod
    def tearDownClass(cls):
        if cls._prev_files is None:
            os.environ.pop("STUDIO_FILES", None)
        else:
            os.environ["STUDIO_FILES"] = cls._prev_files
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, *args) -> tuple[int, str]:
        out = tempfile.NamedTemporaryFile("w+", delete=False)
        out.close()
        old = sys.stdout
        try:
            with open(out.name, "w", encoding="utf-8") as f:
                sys.stdout = f
                rc = cli_main(list(args))
            return rc, Path(out.name).read_text(encoding="utf-8")
        finally:
            sys.stdout = old
            os.unlink(out.name)

    @contextmanager
    def _intake(self, folder: Path):
        rc, out = self._run("intake", str(folder), "--json")
        self.assertEqual(rc, 0, out)
        imp_id = json.loads(out)["import_id"]
        try:
            rc_look, look_out = self._run("look", imp_id, "--json")
            self.assertEqual(rc_look, 0, look_out)
            yield imp_id, json.loads(look_out)
        finally:
            self._run("destroy", imp_id)

    # db/migrations/001_intake.sql:134 — raw.set_header marks row_num <= v_max instead of row_num = ANY(v_arr)
    def test_01_non_contiguous_header_rows_keep_middle_row_as_data(self):
        d = self.tmp / "hdr_gap"
        d.mkdir()
        (d / "gap_a.csv").write_text(
            "이름,금액\n김가나,100000\n이름,금액\n이다라,150000\n박마바,180000\n최사아,210000\n",
            encoding="utf-8",
        )
        (d / "gap_b.csv").write_text(
            "이름,금액\n김가나,999999\n이다라,150000\n박마바,180000\n최사아,210000\n",
            encoding="utf-8",
        )
        with self._intake(d) as (imp_id, _):
            rc_a, out_a = self._run("header", imp_id, "gap_a.csv", "gap_a", "1,3", "--who", "tester")
            self.assertEqual(rc_a, 0, out_a)
            rep_a = json.loads(out_a)
            self.assertEqual(rep_a["header_rows"], [1, 3])
            self.assertEqual([c["name"] for c in rep_a["columns"]], ["이름", "금액"])

            rc_b, out_b = self._run("header", imp_id, "gap_b.csv", "gap_b", "1", "--who", "tester")
            self.assertEqual(rc_b, 0, out_b)

            look = json.loads(self._run("look", imp_id, "--json")[1])
            tbl_a = _table_by_file(look, "gap_a.csv")
            rows_a = json.loads(self._run("rows", imp_id, "gap_a.csv", "gap_a")[1])

            with self.subTest(check="row_count"):
                self.assertEqual(
                    tbl_a["row_count"],
                    4,
                    "row 2 between header rows 1 and 3 must stay counted as data",
                )

            with self.subTest(check="contradiction"):
                contras = [
                    f
                    for f in look["findings"]
                    if f["kind"] == "contradiction"
                    and f["detail"].get("key") == "이름"
                    and f["detail"].get("key_value") == "김가나"
                    and f["detail"].get("column") == "금액"
                ]
                self.assertEqual(len(contras), 1, contras)
                vals = {contras[0]["detail"]["left"]["value"], contras[0]["detail"]["right"]["value"]}
                self.assertEqual(vals, {"100000", "999999"})

            with self.subTest(check="rows_label"):
                self.assertEqual(_row_by_num(rows_a, 2), "A 이름: 김가나 | B 금액: 100000")

    def test_02_contiguous_header_rows_neighbour(self):
        d = self.tmp / "hdr_contig"
        d.mkdir()
        body = "이름,금액\n성명,청구액\n김가나,100000\n이다라,150000\n"
        (d / "contig_range.csv").write_text(body, encoding="utf-8")
        (d / "contig_list.csv").write_text(body, encoding="utf-8")
        with self._intake(d) as (imp_id, _):
            for fn, spec in (("contig_range.csv", "1-2"), ("contig_list.csv", "1,2")):
                with self.subTest(spec=spec):
                    stem = Path(fn).stem
                    rc, out = self._run("header", imp_id, fn, stem, spec, "--who", "tester")
                    self.assertEqual(rc, 0, out)
                    rep = json.loads(out)
                    self.assertEqual(rep["header_rows"], [1, 2])
                    self.assertEqual([c["name"] for c in rep["columns"]], ["이름 / 성명", "금액 / 청구액"])
                    self.assertEqual(rep["row_count"], 2)

                    rows_rep = json.loads(self._run("rows", imp_id, fn, stem)[1])
                    self.assertEqual(_row_by_num(rows_rep, 1), "A: 이름 | B: 금액")
                    self.assertEqual(_row_by_num(rows_rep, 2), "A: 성명 | B: 청구액")
                    self.assertEqual(_row_by_num(rows_rep, 3), "A 이름 / 성명: 김가나 | B 금액 / 청구액: 100000")

    # db/migrations/001_intake.sql:35,85,93,98,103,162,164 — covered merged cells with "" or blanks only fail raw_value IS NULL checks
    def test_03_merged_blank_and_empty_cells_take_merged_value(self):
        d = self.tmp / "merge_blanks"
        d.mkdir()
        blanks_xml = (
            '<?xml version="1.0"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            f'<row r="1">{_cell_text("A1", "이름")}{_cell_text("B1", "반")}{_cell_text("C1", "금액")}</row>'
            f'<row r="2">{_cell_text("A2", "김가나")}{_cell_text("B2", "1반")}{_cell_text("C2", "100000")}</row>'
            f'<row r="3">{_cell_text("A3", "   ", preserve=True)}{_cell_text("B3", "   ", preserve=True)}{_cell_text("C3", "200000")}</row>'
            f'<row r="4">{_cell_text("A4", "   ", preserve=True)}{_cell_text("B4", "   ", preserve=True)}</row>'
            f'<row r="5">{_cell_text("A5", "이다라")}{_cell_text("B5", "2반")}{_cell_text("C5", "150000")}</row>'
            f'<row r="6">{_cell_text("A6", "박마바")}{_cell_text("B6", "3반")}{_cell_text("C6", "180000")}</row>'
            f'<row r="7">{_cell_text("A7", "최사아")}{_cell_text("B7", "4반")}{_cell_text("C7", "210000")}</row>'
            "</sheetData>"
            '<mergeCells count="2"><mergeCell ref="A2:A4"/><mergeCell ref="B2:B4"/></mergeCells>'
            "</worksheet>"
        )
        _make_raw_xlsx(d / "merged_a.xlsx", [("명단", blanks_xml)])
        (d / "merged_b.csv").write_text(
            "이름,반,금액\n김가나,1반,100000\n이다라,2반,150000\n박마바,3반,180000\n최사아,4반,210000\n",
            encoding="utf-8",
        )
        empty_xml = (
            '<?xml version="1.0"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            f'<row r="1">{_cell_text("A1", "이름")}{_cell_text("B1", "금액")}</row>'
            f'<row r="2">{_cell_text("A2", "김가나")}{_cell_text("B2", "100000")}</row>'
            f'<row r="3"><c r="A3" t="str"><v></v></c>{_cell_text("B3", "200000")}</row>'
            '<row r="4"><c r="A4" t="inlineStr"><is><t></t></is></c></row>'
            "</sheetData>"
            '<mergeCells count="1"><mergeCell ref="A2:A4"/></mergeCells>'
            "</worksheet>"
        )
        _make_raw_xlsx(d / "merged_empty.xlsx", [("명단", empty_xml)])

        with self._intake(d) as (imp_id, _):
            self.assertEqual(self._run("header", imp_id, "merged_a.xlsx", "명단", "1", "--who", "tester")[0], 0)
            self.assertEqual(self._run("header", imp_id, "merged_b.csv", "merged_b", "1", "--who", "tester")[0], 0)
            self.assertEqual(self._run("header", imp_id, "merged_empty.xlsx", "명단", "1", "--who", "tester")[0], 0)

            look = json.loads(self._run("look", imp_id, "--json")[1])
            tbl_a = _table_by_file(look, "merged_a.xlsx")
            rows_a = json.loads(self._run("rows", imp_id, "merged_a.xlsx", "명단")[1])

            with self.subTest(check="blanks_preview_and_rows"):
                self.assertEqual(_preview_cell(tbl_a, 3, "A"), "김가나 (병합 A2:A4)")
                self.assertEqual(_preview_cell(tbl_a, 3, "B"), "1반 (병합 B2:B4)")
                self.assertEqual(_preview_cell(tbl_a, 4, "A"), "김가나 (병합 A2:A4)")
                self.assertEqual(_preview_cell(tbl_a, 4, "B"), "1반 (병합 B2:B4)")
                self.assertEqual(
                    _row_by_num(rows_a, 3),
                    "A 이름: 김가나 (병합 A2:A4) | B 반: 1반 (병합 B2:B4) | C 금액: 200000",
                )

            with self.subTest(check="blanks_row_count_and_col_stats"):
                self.assertEqual(tbl_a["row_count"], 6)
                self.assertEqual((_col_by_name(tbl_a, "이름")["filled"], _col_by_name(tbl_a, "이름")["blanks"]), (1, 0))
                self.assertEqual((_col_by_name(tbl_a, "반")["filled"], _col_by_name(tbl_a, "반")["blanks"]), (1, 0))

            with self.subTest(check="blanks_recompare_contradiction"):
                contras = [
                    f
                    for f in look["findings"]
                    if f["kind"] == "contradiction"
                    and f["detail"].get("key") == "이름"
                    and f["detail"].get("key_value") == "김가나"
                    and f["detail"].get("column") == "금액"
                ]
                self.assertEqual(len(contras), 1, contras)
                vals = {contras[0]["detail"]["left"]["value"], contras[0]["detail"]["right"]["value"]}
                self.assertEqual(vals, {"100000", "200000"})

            with self.subTest(check="empty_str_covered_cell"):
                tbl_e = _table_by_file(look, "merged_empty.xlsx")
                rows_e = json.loads(self._run("rows", imp_id, "merged_empty.xlsx", "명단")[1])
                self.assertEqual(tbl_e["row_count"], 3)
                self.assertEqual(_preview_cell(tbl_e, 3, "A"), "김가나 (병합 A2:A4)")
                self.assertEqual(_preview_cell(tbl_e, 4, "A"), "김가나 (병합 A2:A4)")
                self.assertEqual(_row_by_num(rows_e, 3), "A 이름: 김가나 (병합 A2:A4) | B 금액: 200000")
                self.assertEqual(_row_by_num(rows_e, 4), "A 이름: 김가나 (병합 A2:A4) | B 금액: (빈칸)")

    def test_04_merged_cell_with_own_value_neighbour(self):
        d = self.tmp / "merge_own"
        d.mkdir()
        own_xml = (
            '<?xml version="1.0"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            f'<row r="1">{_cell_text("A1", "이름")}{_cell_text("B1", "반")}</row>'
            f'<row r="2">{_cell_text("A2", "김가나")}{_cell_text("B2", "1반")}</row>'
            f'<row r="3">{_cell_text("A3", "이다라")}{_cell_text("B3", "2반")}</row>'
            "</sheetData>"
            '<mergeCells count="1"><mergeCell ref="A2:A3"/></mergeCells>'
            "</worksheet>"
        )
        _make_raw_xlsx(d / "merged_own_a.xlsx", [("명단", own_xml)])
        (d / "merged_own_b.csv").write_text("이름,반\n김가나,1반\n이다라,9반\n", encoding="utf-8")

        with self._intake(d) as (imp_id, _):
            self.assertEqual(self._run("header", imp_id, "merged_own_a.xlsx", "명단", "1", "--who", "tester")[0], 0)
            self.assertEqual(self._run("header", imp_id, "merged_own_b.csv", "merged_own_b", "1", "--who", "tester")[0], 0)

            look = json.loads(self._run("look", imp_id, "--json")[1])
            tbl = _table_by_file(look, "merged_own_a.xlsx")
            rows_rep = json.loads(self._run("rows", imp_id, "merged_own_a.xlsx", "명단")[1])

            self.assertEqual(tbl["row_count"], 2)
            self.assertEqual(_preview_cell(tbl, 3, "A"), "이다라")
            self.assertEqual(_row_by_num(rows_rep, 3), "A 이름: 이다라 | B 반: 2반")
            col_name = _col_by_name(tbl, "이름")
            self.assertEqual((col_name["filled"], col_name["blanks"], col_name["unique"]), (1, 0, 1))

            contras = [
                f
                for f in look["findings"]
                if f["kind"] == "contradiction"
                and f["detail"].get("key") == "이름"
                and f["detail"].get("key_value") == "이다라"
                and f["detail"].get("column") == "반"
            ]
            self.assertEqual(len(contras), 1, contras)
            vals = {contras[0]["detail"]["left"]["value"], contras[0]["detail"]["right"]["value"]}
            self.assertEqual(vals, {"2반", "9반"})


if __name__ == "__main__":
    unittest.main()
