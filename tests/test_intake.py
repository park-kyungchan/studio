import hashlib, json, os, shutil, signal, struct, subprocess, sys, tempfile, time, unittest, zipfile
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path
from unittest import mock
from studio.cli import _ingest_ndjson, init_schema, main as cli_main
from studio.db import PGError, connect
from studio.look import render_look_html
from studio.parse import _child_parse, _inspect_exif, walk_safe_folder
_RELS = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
_col = lambda n: ("" if n <= 0 else _col((n - 1) // 26) + chr(65 + (n - 1) % 26))
_sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()

def _make_raw_xlsx(path: Path, sheets: list[tuple[str, str]], extra: dict[str, bytes | str] | None = None, zip_names: dict[int, str | None] | None = None):
    ov = "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(sheets) + 1))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", f'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>{ov}</Types>')
        z.writestr("_rels/.rels", _RELS)
        z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + "".join(f'<sheet name="{nm}" sheetId="{i}" r:id="rId{i}"/>' for i, (nm, _) in enumerate(sheets, 1)) + '</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1)) + '</Relationships>')
        for i, (_, xml) in enumerate(sheets, 1):
            zn = (zip_names or {}).get(i, f"xl/worksheets/sheet{i}.xml")
            if zn: z.writestr(zn, xml)
        for k, v in (extra or {}).items(): z.writestr(k, v)
def _make_xlsx(path: Path, sheet_name: str, rows: list[list], merges: list[str] = (), xxe: bool = False):
    rx = [f'<row r="{ri}">' + "".join(f'<c r="{_col(ci)}{ri}"><f>{v[1]}</f>{"" if v[2] is None else f"<v>{v[2]}</v>"}</c>' if (isinstance(v, tuple) and v[0] == "F") else f'<c r="{_col(ci)}{ri}"><f>{v[1:]}</f><v>0</v></c>' if (isinstance(v, str) and v.startswith("=")) else f'<c r="{_col(ci)}{ri}" t="inlineStr"><is><t>{str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}</t></is></c>' for ci, v in enumerate(row, 1) if v is not None) + "</row>" for ri, row in enumerate(rows, 1)]
    mg = f'<mergeCells count="{len(merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in merges) + "</mergeCells>" if merges else ""
    _make_raw_xlsx(path, [(sheet_name, f'<?xml version="1.0" encoding="UTF-8"?>{"<!DOCTYPE foo [<!ENTITY xxe \"bad\">]>" if xxe else ""}<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(rx)}</sheetData>{mg}</worksheet>')])
def _make_jpeg(path: Path, gps: bool = False, orig_dt: bytes | None = None, mod_dt: bytes = b"2026:03:02 10:15:00\x00"):
    if orig_dt is None:
        es = [struct.pack("<HHII", 0x0132, 2, len(mod_dt), 38)] + ([struct.pack("<HHII", 0x8825, 4, 1, 58)] if gps else [])
        ifd = struct.pack("<H", len(es)) + b"".join(es) + struct.pack("<I", 0); tiff = b"II" + struct.pack("<HI", 42, 8) + ifd + b"\x00" * (38 - 8 - len(ifd)) + mod_dt + (b"37.5123,127.0456\x00\x00" if gps else b"")
    else:
        es = [struct.pack("<HHII", 0x0132, 2, len(mod_dt), 64), struct.pack("<HHII", 0x8769, 4, 1, 96)] + ([struct.pack("<HHII", 0x8825, 4, 1, 140)] if gps else [])
        buf = bytearray(b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", len(es)) + b"".join(es) + struct.pack("<I", 0))
        buf.extend(b"\x00" * (64 - len(buf)) + mod_dt); buf.extend(b"\x00" * (96 - len(buf)) + struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(orig_dt), 116) + struct.pack("<I", 0)); buf.extend(b"\x00" * (116 - len(buf)) + orig_dt)
        (buf.extend(b"\x00" * (140 - len(buf)) + b"37.5123,127.0456\x00\x00") if gps else None); tiff = bytes(buf)
    app1 = b"Exif\x00\x00" + tiff; path.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")

class StudioIntakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_url, cls.tmp = os.environ["DATABASE_URL"], Path(tempfile.mkdtemp(prefix="studio_t2_")); cls.files_dir = cls.tmp / "blobs"; os.environ["STUDIO_FILES"] = str(cls.files_dir)
        with connect(cls.db_url) as c: init_schema(c)
    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp, ignore_errors=True)
    def _run(self, *args):
        out = tempfile.NamedTemporaryFile("w+", delete=False); out.close(); old = sys.stdout
        try:
            with open(out.name, "w", encoding="utf-8") as f: sys.stdout = f; rc = cli_main(list(args))
            return rc, Path(out.name).read_text(encoding="utf-8")
        finally: sys.stdout = old; os.unlink(out.name)
    @contextmanager
    def _intake(self, d, *extra):
        rc, out = self._run("intake", str(d), *extra, "--json"); self.assertEqual(rc, 0); imp_id = json.loads(out)["import_id"]
        try: yield imp_id, json.loads(self._run("look", imp_id, "--json")[1])
        finally: self._run("destroy", imp_id)
    def _parse_ev(self, path, ext, stem):
        bf = tempfile.NamedTemporaryFile("w+", delete=False)
        try: _child_parse(path, ext, stem, bf); bf.seek(0); return [json.loads(ln) for ln in bf if ln.strip()]
        finally: bf.close(); os.unlink(bf.name)

    def test_01_intake_look_ask_confirm_export_destroy_same_file_twice_and_perf(self):
        d = self.tmp / "messy"; d.mkdir()
        _make_xlsx(d / "01_목록.xlsx", "명단", [
            ["2026년 3월 가상 목록", None, None, None, None], ["이름", "연락처", "금액", "메모", "빈열"],
            ["가나다", "010-0000-0001", "250,000원", "피아노반", None],
            ["라마바", "010-0000-0002", "200,000원", "<script>alert(1)</script>", None],
            ["가나다", "010-0000-0001", "250,000원", "피아노반", None],
            ["합계", None, "=SUM(C3:C5)", ("F", "1+2", None), None],
        ], merges=["A1:E1"])
        (d / "02_회비_cp949.csv").write_bytes("이름,연락처,금액,상태\r\n가나다,01000000001,280000,미납\r\n라마바,010-0000-0002,200000,완납\r\n".encode("cp949"))
        (d / "03_출석_utf8.csv").write_text("이름,요일,수식\n가나다,월수,=1+1\n사아자,화목,정상\n", encoding="utf-8")
        shutil.copy2(d / "03_출석_utf8.csv", d / "03_출석_복사본.csv")
        (d / "카톡대화.txt").write_text(
            "가상방 님과 카카오톡 대화\n--------------- 2026년 3월 2일 월요일 ---------------\n"
            "[가상보호자A] [오전 9:15] 가나다 이번주 목요일 보강 요청\n2026년 3월 9일 어때요\n"
            "2026. 3. 2. 오후 1:05, 가상담당 : 280000원 확인\n", encoding="utf-8")
        pics = d / "사진"; pics.mkdir()
        for i in range(40): _make_jpeg(pics / f"img_{i:02d}.jpg", gps=(i == 0))
        (pics / "note.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
        (d / "스캔.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
        with zipfile.ZipFile(d / "묶음.zip", "w") as z: z.writestr("in.txt", "no unpack")
        (d / "매크로.xlsm").write_bytes(b"PK\x03\x04fake"); (d / "기타.bin").write_bytes(b"\x00\x01\x02")

        t0 = time.monotonic()
        rc, out = self._run("intake", str(d), "--purpose", "첫 폴더 <script>alert(1)</script>", "--who", "tester", "--json")
        self.assertEqual(rc, 0); self.assertLess(time.monotonic() - t0, 60.0)
        imp_id = json.loads(out)["import_id"]
        try:
            with connect(self.db_url) as c:
                self.assertEqual(c.one("SELECT count(*) FROM raw.v_committed_imports WHERE id=$1", [imp_id])[0], 0)
                self.assertGreater(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND is_merged", [imp_id])[0], 0)
                self.assertGreaterEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND is_formula", [imp_id])[0], 3)
                self.assertEqual(c.one("SELECT raw_value FROM raw.cell WHERE import_id=$1 AND col_ref='D6'", [imp_id])[0], "=1+2")
                self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND raw_value='01000000001'", [imp_id])[0], 1)
                msgs = c.query("SELECT seq,sent_at_text,body FROM raw.chat_message WHERE import_id=$1 ORDER BY seq", [imp_id])
                self.assertEqual(len(msgs), 2); self.assertIn("2026년 3월 9일 어때요", msgs[0][2])
                gps = c.one("SELECT place_status,read_status FROM raw.file WHERE import_id=$1 AND rel_path='사진/img_00.jpg'", [imp_id])
                self.assertEqual(gps[0], "present")
                self.assertEqual(c.one("SELECT place_status FROM raw.file WHERE import_id=$1 AND rel_path='사진/note.png'", [imp_id])[0], "unchecked")
                dump = json.dumps(c.query("SELECT rel_path,place_status,extracted_text,meta FROM raw.file WHERE import_id=$1", [imp_id]), ensure_ascii=False)
                self.assertNotIn("37.5123", dump); self.assertNotIn("127.0456", dump)
                self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='묶음.zip'", [imp_id])[0], "kept, not read")
                self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='매크로.xlsm'", [imp_id])[0], "kept, not read")

            look = json.loads(self._run("look", imp_id, "--json")[1])
            fkinds = {f["kind"] for f in look["findings"]}
            self.assertTrue({"empty", "duplicate_row", "duplicate_file", "similar_row", "contradiction", "not_read"} <= fkinds)
            self.assertTrue(any("01_목록.xlsx" in json.dumps(f, ensure_ascii=False) and "02_회비_cp949.csv" in json.dumps(f, ensure_ascii=False) for f in look["findings"] if f["kind"] == "contradiction"))
            html = render_look_html(look)
            self.assertIn('name="viewport"', html); self.assertIn("추정", html); self.assertIn("미확인", html)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html); self.assertNotIn("<script>alert(1)</script>", html); self.assertNotIn("37.5123", html)

            rc, aout = self._run("ask", imp_id, "가나다 금액 보강", "--max-chars", "4000")
            self.assertEqual(rc, 0); self.assertLessEqual(len(aout), 4000)
            adata = json.loads(aout); self.assertFalse(adata["model_called"])
            cited = {(x["file"], x["sheet"]) for x in adata["evidence"]}
            self.assertTrue({("01_목록.xlsx", "명단"), ("02_회비_cp949.csv", "02_회비_cp949"), ("카톡대화.txt", "chat")} <= cited)

            self.assertEqual(self._run("confirm", imp_id)[0], 0)
            with self.assertRaises(PGError): self._run("abort", imp_id)
            exp = self.tmp / "exported"; self.assertEqual(self._run("export", imp_id, str(exp))[0], 0)
            for p in d.rglob("*"):
                if p.is_file(): self.assertEqual(_sha(p), _sha(exp / p.relative_to(d)))
        finally:
            rep = json.loads(self._run("destroy", imp_id)[1])
            self.assertGreater(rep["removed_blobs"], 0)
        self.assertEqual(json.loads(self._run("orphans", "--json")[1])["count"], 0)

    def test_02_chart_sheet_formulas_and_macro_unread(self):
        import openpyxl  # type: ignore
        from openpyxl.chart import BarChart, Reference  # type: ignore
        d = self.tmp / "chart_case"; d.mkdir(); p = d / "chart_wb.xlsx"
        wb = openpyxl.Workbook()
        ws1 = wb.active; ws1.title = "1월"; ws1.append(["이름", "기본", "수식", "미계산"]); ws1.append(["가", 100, "=B2*2", "=B2+1"]); ws1.append(["나", 200, "=B3*2", None])
        ws2 = wb.create_sheet("2월"); ws2.append(["이름", "합계", "상태"]); ws2.append(["가", "=300+0", "휴원"]); ws2.append(["나", 307, "복귀"])
        cs = wb.create_chartsheet(title="차트1", index=0); ch = BarChart(); ch.add_data(Reference(ws1, min_col=2, min_row=1, max_row=3)); cs.add_chart(ch)
        wb.save(p)
        # Inject cached <v> for 1월!C2(200), C3(400), 2월!B2(300) while leaving 1월!D2 uncached, plus vbaProject.bin
        p2 = d / "chart_cached.xlsx"
        with zipfile.ZipFile(p, "r") as zin, zipfile.ZipFile(p2, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "xl/worksheets/sheet1.xml":
                    s = data.decode("utf-8").replace("<f>B2*2</f>", "<f>B2*2</f><v>200</v>").replace("<f>B3*2</f>", "<f>B3*2</f><v>400</v>")
                    data = s.encode("utf-8")
                elif item.filename == "xl/worksheets/sheet2.xml":
                    data = data.decode("utf-8").replace("<f>300+0</f>", "<f>300+0</f><v>300</v>").encode("utf-8")
                zout.writestr(item, data)
            zout.writestr("xl/vbaProject.bin", b"fake-vba")
        p.unlink()

        with self._intake(d) as (imp_id, look):
            self.assertEqual([t["sheet_name"] for t in look["tables"]], ["1월", "2월"])
            self.assertTrue(any("chartsheet:차트1" in f["summary"] and "macro:vbaProject" in f["summary"] for f in look["findings"] if f["kind"] == "not_read"))
            with connect(self.db_url) as c: cells = {(r[0], r[1]): (r[2], r[3], r[4]) for r in c.query("SELECT s.sheet_name,c.col_ref,c.raw_value,c.formula,c.is_formula FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id WHERE c.import_id=$1", [imp_id])}
            for k, v in [(("1월", "C2"), ("200", "=B2*2", True)), (("1월", "C3"), ("400", "=B3*2", True)), (("1월", "D2"), ("=B2+1", "=B2+1", True)), (("2월", "B2"), ("300", "=300+0", True)), (("2월", "C2"), ("휴원", None, False)), (("2월", "C3"), ("복귀", None, False))]: self.assertEqual(cells[k], v)
            ask = json.loads(self._run("ask", imp_id, "휴원 300")[1]); self.assertTrue(any(e["sheet"] == "2월" and "휴원" in e["text"] and "300 (=300+0)" in e["text"] for e in ask["evidence"]))
    def test_03_merged_cells_two_header_rows_cp949_leading_zeros_and_odd_files(self):
        d = self.tmp / "hdrs"; d.mkdir(); (d / "same_col.csv").write_text("이름,금액,금액\n가,100,5\n가,200,5\n나,300,5\n", encoding="utf-8")
        _make_xlsx(d / "two_hdr.xlsx", "출석표", [["이름", "3월", None, "4월", None], [None, "출석", "금액", "출석", "금액"], ["가", "1회", "100", "1회", "100"], ["가", "9회", "200", "1회", "100"], ["나", "2회", "150", "2회", "150"]], merges=["A1:A2", "B1:C1", "D1:E1"])
        (d / "cp949_lead.csv").write_bytes("이름,연락처\r\n다라,01000000009\r\n마바,01000000010\r\n".encode("cp949"))
        (d / "bad_utf8.csv").write_bytes("이름,값\n가,1\n".encode("utf-8") + b"\xff\n"); (d / "utf16_nobom.csv").write_bytes("이름,값\n가,10\n".encode("utf-16-le"))
        with zipfile.ZipFile(d / "fake.xlsx", "w") as z: z.writestr("hello.txt", "not xlsx")
        (d / "huge_field.csv").write_text("k,v\n1," + ("A" * 140_000) + "\n", encoding="utf-8")
        with self._intake(d) as (imp_id, look):
            by_f = {f["rel_path"]: f for f in look["files"]}; self.assertEqual(by_f["cp949_lead.csv"]["read_status"], "read")
            for bad in ("bad_utf8.csv", "utf16_nobom.csv", "fake.xlsx", "huge_field.csv"): self.assertEqual(by_f[bad]["read_status"], "kept, not read", bad)
            self.assertEqual([f for f in look["findings"] if f["kind"] == "duplicate_row"], [])
            self.assertEqual([c["name"] for c in next(t for t in look["tables"] if t["rel_path"] == "two_hdr.xlsx")["columns"]], ["이름", "3월 / 출석", "3월 / 금액", "4월 / 출석", "4월 / 금액"])
            contras = [f for f in look["findings"] if f["kind"] == "contradiction"]
            for fn in ("same_col.csv", "two_hdr.xlsx"): self.assertTrue(any(f["detail"]["left"]["file"] == fn and f["detail"]["left"]["value"] == "100" and f["detail"]["right"]["value"] == "200" for f in contras))
            with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND raw_value='01000000009'", [imp_id])[0], 1)

    def test_04_bombs_30_full_sheets_streaming_and_free_disk_refusal(self):
        d = self.tmp / "bombs"; d.mkdir(); (d / "ok.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8")
        with zipfile.ZipFile(d / "zip_bomb.xlsx", "w", zipfile.ZIP_DEFLATED) as z: z.writestr("xl/worksheets/sheet1.xml", "A" * (60 * 1024 * 1024))
        _make_xlsx(d / "xxe.xlsx", "s1", [["a", "b"]], xxe=True)
        sf_rows = '<row r="1"><c r="A1"><v>1</v></c><c r="B1"><f t="shared" ref="B1:B1000" si="0">"' + ("A" * (1024 * 1024)) + '"&amp;A1</f><v>1</v></c></row>' + "".join(f'<row r="{i}"><c r="B{i}"><f t="shared" si="0"/><v>{i}</v></c></row>' for i in range(2, 1001))
        _make_raw_xlsx(d / "sf_bomb.xlsx", [("s1", f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{sf_rows}</sheetData></worksheet>')])
        _make_xlsx(d / "huge_merge.xlsx", "s1", [["k", "v"], ["a", "1"]], merges=["A1:XFD1048576"])
        rx = '<row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="B1" t="inlineStr"><is><t>v1</t></is></c><c r="C1" t="inlineStr"><is><t>v2</t></is></c><c r="D1" t="inlineStr"><is><t>v3</t></is></c></row>' + "".join(f'<row r="{r}"><c r="A{r}"><v>{r}</v></c><c r="B{r}"><v>{r}</v></c><c r="C{r}"><v>{r}</v></c><c r="D{r}"><v>{r}</v></c></row>' for r in range(2, 121))
        _make_raw_xlsx(d / "thirty_sheets.xlsx", [(f"S{i}", f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rx}</sheetData></worksheet>') for i in range(1, 31)])
        big_bin = d / "large_stream.bin"; big_bin.write_bytes(b"Z" * (2 * 1024 * 1024)); Usage = namedtuple("usage", ["total", "used", "free"])
        with mock.patch("studio.cli.shutil.disk_usage", return_value=Usage(10_000_000, 9_000_000, 1_000_000)):
            with self.assertRaises(ValueError): self._run("intake", str(d), "--json")
        self.assertFalse((self.files_dir / _sha(big_bin)[:2] / _sha(big_bin)).exists())
        with mock.patch.dict(os.environ, {"STUDIO_CHILD_TIMEOUT": "6", "STUDIO_MAX_CELLS": "2000"}), self._intake(d) as (_, look):
            by_f = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual((by_f["ok.csv"]["read_status"], by_f["zip_bomb.xlsx"]["read_status"], by_f["xxe.xlsx"]["read_status"]), ("read", "kept, not read", "kept, not read"))
            for k in ("sf_bomb.xlsx", "huge_merge.xlsx"): self.assertTrue(by_f[k]["read_status"] == "kept, not read" or by_f[k]["read_status"].startswith("read up to row "))
            self.assertTrue(by_f["thirty_sheets.xlsx"]["read_status"].startswith("read up to row ")); self.assertEqual((by_f["large_stream.bin"]["read_status"], by_f["large_stream.bin"]["sha256"]), ("kept, not read", _sha(big_bin)))
            self.assertTrue(any(t["rel_path"] == "thirty_sheets.xlsx" and t["truncated"] for t in look["tables"])); self.assertIn("일부만 읽음", render_look_html(look))
    def test_05_365_daily_files_sql_comparisons_and_single_finding_cap(self):
        d = self.tmp / "daily365"; d.mkdir(); body = "이름,출석\n" + "\n".join(f"학생{j:02d},출석" for j in range(1, 21)) + "\n"
        for i in range(365): (d / f"day_{i:03d}.csv").write_text(body + f"비고{i},확인\n", encoding="utf-8")
        t0 = time.monotonic()
        with self._intake(d) as (_, look):
            self.assertLess(time.monotonic() - t0, 60.0); self.assertEqual(len(look["files"]), 365)
            sims = [f for f in look["findings"] if f["kind"] == "similar_row"]; self.assertEqual(len(sims), 201)
            self.assertTrue(any("생략" in f["summary"] and f["detail"].get("omitted", 0) > 60000 for f in sims)); self.assertLess(len(render_look_html(look)), 200_000)

    def test_06_cut_import_abort_orphans_and_shared_originals(self):
        d_cut = self.tmp / "cut"; d_cut.mkdir(); f_cut = d_cut / "cut_only.csv"; f_cut.write_text("k,v\n1,2\n", encoding="utf-8"); cut_sha = _sha(f_cut); cut_blob = self.files_dir / cut_sha[:2] / cut_sha
        from studio import parse as pmod
        real_store = pmod.stream_store_file
        def term_after_store(src, fdir): res = real_store(src, fdir); os.kill(os.getpid(), signal.SIGTERM); return res
        with mock.patch("studio.cli.stream_store_file", side_effect=term_after_store):
            with self.assertRaises(SystemExit) as se: self._run("intake", str(d_cut), "--json")
            self.assertEqual(se.exception.code, 143)
        self.assertTrue(cut_blob.exists())
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE source=$1", [str(d_cut.resolve())])[0], 0)
        orph = json.loads(self._run("orphans", "--json")[1]); self.assertIn(cut_sha, orph["sha256s"]); self.assertEqual(orph["count"], 1)
        d1, d2 = self.tmp / "sh1", self.tmp / "sh2"; d1.mkdir(); d2.mkdir()
        (d1 / "shared.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8"); (d1 / "only1.txt").write_text("one", encoding="utf-8")
        shutil.copy2(d1 / "shared.csv", d2 / "shared.csv"); (d2 / "only2.txt").write_text("two", encoding="utf-8")
        s_sha, o1_sha, o2_sha = _sha(d1 / "shared.csv"), _sha(d1 / "only1.txt"), _sha(d2 / "only2.txt")
        imp1, imp2_ab = json.loads(self._run("intake", str(d1), "--json")[1])["import_id"], json.loads(self._run("intake", str(d2), "--json")[1])["import_id"]
        self.assertIn(cut_sha, json.loads(self._run("look", imp1, "--json")[1])["orphans"]["sha256s"])
        ab_rep = json.loads(self._run("abort", imp2_ab)[1]); self.assertEqual(ab_rep["deleted_blobs"], 0); self.assertTrue((self.files_dir / o2_sha[:2] / o2_sha).exists())
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE id=$1", [imp2_ab])[0], 0)
        self.assertEqual(set(json.loads(self._run("orphans", "--json")[1])["sha256s"]), {cut_sha, o2_sha})
        imp2 = json.loads(self._run("intake", str(d2), "--json")[1])["import_id"]
        rep1 = json.loads(self._run("destroy", imp1)[1]); self.assertEqual((rep1["removed_sha256s"], rep1["kept_shared_blobs"]), ([o1_sha], 1))
        self.assertFalse((self.files_dir / o1_sha[:2] / o1_sha).exists()); self.assertTrue((self.files_dir / s_sha[:2] / s_sha).exists() and cut_blob.exists())
        rep2 = json.loads(self._run("destroy", imp2)[1]); self.assertEqual(set(rep2["removed_sha256s"]), {s_sha, o2_sha})
        self.assertFalse((self.files_dir / s_sha[:2] / s_sha).exists()); self.assertTrue(cut_blob.exists()); cut_blob.unlink()

    def test_07_non_utf8_names_walk_skips_and_role_rights(self):
        d = self.tmp / "cp949_and_roles"; d.mkdir(); db = os.fsencode(d)
        (d / "학생.csv").write_text("이름,값\n가,1\n", encoding="utf-8")
        with open(os.path.join(db, "학생.csv".encode("cp949")), "wb") as f: f.write("이름,값\n나,2\n".encode("cp949"))
        sub_b = os.path.join(db, "출석".encode("cp949")); os.mkdir(sub_b)
        with open(os.path.join(sub_b, "명단.csv".encode("cp949")), "wb") as f: f.write("이름,값\n다,3\n".encode("cp949"))
        with open(os.path.join(db, ("가" * 100 + ".csv").encode("cp949")), "wb") as f: f.write("이름,값\n라,4\n".encode("utf-8"))
        with open(os.path.join(db, b"\xff\xfe\x80.csv"), "wb") as f: f.write("이름,값\n마,5\n".encode("utf-8"))
        out_f = self.tmp / "secret.txt"; out_f.write_text("outside", encoding="utf-8"); os.symlink(out_f, d / "escape.csv")
        ext_d = self.tmp / "ext_d"; ext_d.mkdir(); os.symlink(ext_d, d / "linkdir"); os.mkfifo(d / "pipe1")
        with self.assertRaises(FileNotFoundError): walk_safe_folder(self.tmp / "no_such_dir")

        rc, out = self._run("intake", str(d), "--json"); self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual(len(look["files"]), 5); self.assertTrue(all(f["read_status"] == "read" for f in look["files"]))
            self.assertIn("출석/명단.csv", {f["rel_path"] for f in look["files"]})
            sums = " ".join(f["summary"] for f in look["findings"])
            for sk in ("escape.csv", "linkdir", "pipe1"): self.assertIn(sk, sums)
            exp = self.tmp / "exp_cp949"; exp_rep = json.loads(self._run("export", imp_id, str(exp))[1])
            self.assertEqual(exp_rep["exported_files"], 5); self.assertIn("escape.csv", exp_rep["skipped_at_intake"])

            with connect(self.db_url) as c:
                for role in ("studio_intake_writer", "studio_raw_reader", "studio_look_reader"):
                    with c.tx():
                        c.execute(f"SET LOCAL ROLE {role}")
                        with self.assertRaises(PGError) as e: c.execute("DELETE FROM raw.import")
                        self.assertEqual(e.exception.code, "42501")
                with c.tx():
                    c.execute("SET LOCAL ROLE studio_raw_reader")
                    self.assertGreater(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp_id])[0], 0)
                    with self.assertRaises(PGError) as e: c.execute("SELECT raw.open_import('x','y','z')")
                    self.assertEqual(e.exception.code, "42501")
                with c.tx():
                    c.execute("SET LOCAL ROLE studio_look_reader")
                    self.assertGreater(c.one("SELECT count(*) FROM raw.v_look_findings WHERE import_id=$1", [imp_id])[0], 0)
                    self.assertEqual(c.one("SELECT raw.orphan_blobs('[]'::jsonb)")[0], [])
                for tbl in ("raw.cell", "raw.chat_message", "raw.file"):
                    with c.tx():
                        c.execute("SET LOCAL ROLE studio_look_reader")
                        with self.assertRaises(PGError) as e: c.execute(f"SELECT count(*) FROM {tbl}")
                        self.assertEqual(e.exception.code, "42501")
            self.assertEqual(self._run("confirm", imp_id)[0], 0)
            with connect(self.db_url) as c:
                fid = c.one("SELECT id FROM raw.file WHERE import_id=$1 LIMIT 1", [imp_id])[0]
                for sql, ps in (
                    ("SELECT raw.add_sheet($1::uuid,$2::bigint,9,'x',1,'[]'::jsonb,false)", [imp_id, fid]),
                    ("SELECT raw.add_messages($1::uuid,$2::bigint,'[]'::jsonb)", [imp_id, fid]),
                    ("SELECT raw.add_finding($1::uuid,'empty',false,'x','{}'::jsonb,1)", [imp_id]),
                ):
                    with c.tx():
                        c.execute("SET LOCAL ROLE studio_intake_writer")
                        with self.assertRaises(PGError) as e: c.execute(sql, ps)
                        self.assertEqual(e.exception.code, "P0002")
        finally: self._run("destroy", imp_id)

    def test_08_workbook_unread_parts_datatable_stale_dim_hostile_coord_and_midrow(self):
        d = self.tmp / "wb_edge"; d.mkdir(); (d / "good.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8"); pic_wb = d / "pic_comment.xlsx"
        _make_xlsx(pic_wb, "시트1", [["이름", "금액"], ["가", "1000"]])
        with zipfile.ZipFile(pic_wb, "a", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/media/image1.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16); z.writestr("xl/drawings/drawing1.xml", '<?xml version="1.0"?><xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"/>'); z.writestr("xl/comments1.xml", '<?xml version="1.0"?><comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><commentList><comment ref="B2"><text><t>미납! 실제 2000</t></text></comment></commentList></comments>')
        _make_raw_xlsx(d / "datatable.xlsx", [("표", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:A1"/><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c><c r="B2"><f t="dataTable" ref="B2:B2" dt2D="1" r1="A1" r2="A2"/><v>42</v></c></row></sheetData></worksheet>')])
        _make_raw_xlsx(d / "big_row.xlsx", [("Valid1", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>ok</t></is></c></row></sheetData></worksheet>'), ("Bad2", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="3000000000"><c r="A3000000000"><v>7</v></c></row></sheetData></worksheet>')])
        with self._intake(d) as (imp_id, look):
            by_f = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual((by_f["good.csv"]["read_status"], by_f["big_row.xlsx"]["read_status"]), ("read", "kept, not read")); self.assertFalse(any(t["rel_path"] == "big_row.xlsx" for t in look["tables"]))
            nr = [f["summary"] for f in look["findings"] if f["kind"] == "not_read" and "pic_comment.xlsx" in f["summary"]]; self.assertTrue(any("images" in s and "drawings" in s and "comments" in s for s in nr), nr)
            with connect(self.db_url) as c: dt_cell = c.one("SELECT c.raw_value,c.formula FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='datatable.xlsx' AND c.col_ref='B2'", [imp_id])
            self.assertEqual(dt_cell, ("42", "=TABLE(A1,A2)")); self.assertNotIn("object at 0x", self._run("ask", imp_id, "42")[1])
        d2 = self.tmp / "midrow"; d2.mkdir(); (d2 / "fourcol.csv").write_text("a,b,c,d\n1,2,3,4\n5,6,7,8\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_CELLS": "6"}), self._intake(d2) as (imp2, look2):
            self.assertEqual(look2["files"][0]["read_status"], "read up to row 1")
            with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp2])[0], 4)
    def test_09_text_unmatched_lines_and_system_lines(self):
        d = self.tmp / "txt_edge"; d.mkdir(); (d / "mixed_chat.txt").write_text("중요 메모: 가나다 환불 50000원\n둘째 줄 메모\n[가상인물A] [오후 3:00] 안녕\n가상인물B님이 나갔습니다.\n", encoding="utf-8")
        with self._intake(d) as (imp_id, look):
            self.assertNotEqual(look["files"][0]["read_status"], "read")
            self.assertTrue(any(f["kind"] == "not_read" and "mixed_chat.txt" in f["summary"] and "unmatched_lines:3" in f["summary"] for f in look["findings"]), look["findings"])
            with connect(self.db_url) as c: self.assertEqual(c.query("SELECT sender,body FROM raw.chat_message WHERE import_id=$1 ORDER BY seq", [imp_id]), [("가상인물A", "안녕")])
            ask = json.loads(self._run("ask", imp_id, "환불 50000원")[1]); self.assertTrue(any("50000원" in e["text"] and e["file"] == "mixed_chat.txt" for e in ask["evidence"]), ask)
    def test_10_concurrent_destroy_intake_lock_temp_cleanup_and_orphans_tmp(self):
        d1, d2 = self.tmp / "race1", self.tmp / "race2"; d1.mkdir(); d2.mkdir(); (d1 / "shared.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8"); (d1 / "only1.txt").write_text("a", encoding="utf-8"); shutil.copy2(d1 / "shared.csv", d2 / "shared.csv")
        shared_sha = _sha(d1 / "shared.csv"); shared_blob = self.files_dir / shared_sha[:2] / shared_sha; imp1 = json.loads(self._run("intake", str(d1), "--json")[1])["import_id"]
        d_proc, blocked_ok = [], []; from studio import parse as pmod; real_store = pmod.stream_store_file
        def slow_store(src, fdir):
            res = real_store(src, fdir); p = subprocess.Popen([sys.executable, "-m", "studio", "destroy", imp1], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            d_proc.append(p); time.sleep(0.5); blocked_ok.append(p.poll() is None and shared_blob.exists()); return res
        with mock.patch("studio.cli.stream_store_file", side_effect=slow_store): imp2 = json.loads(self._run("intake", str(d2), "--json")[1])["import_id"]
        d_out, d_err = d_proc[0].communicate(timeout=15); self.assertEqual(d_proc[0].returncode, 0, d_err); self.assertEqual(blocked_ok, [True]); self.assertEqual(json.loads(d_out)["kept_shared_blobs"], 1); self.assertTrue(shared_blob.exists())
        exp2 = self.tmp / "exp_race2"
        try: self.assertEqual(self._run("export", imp2, str(exp2))[0], 0); self.assertEqual(_sha(exp2 / "shared.csv"), shared_sha)
        finally: self._run("destroy", imp2)
        d_sig = self.tmp / "sig_nd"; d_sig.mkdir(); (d_sig / "a.csv").write_text("k,v\n1,2\n", encoding="utf-8"); before_nd = set(Path(tempfile.gettempdir()).glob("studio_nd_*.jsonl"))
        with mock.patch("studio.parse.time.sleep", side_effect=lambda _t: os.kill(os.getpid(), signal.SIGTERM)):
            with self.assertRaises(SystemExit) as se: self._run("intake", str(d_sig), "--json")
            self.assertEqual(se.exception.code, 143)
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("studio_nd_*.jsonl")) - before_nd, set())
        dangling = self.files_dir / ".tmp.99999.deadbeef"; dangling.write_bytes(b"partial")
        try: orph = json.loads(self._run("orphans", "--json")[1]); self.assertIn(".tmp.99999.deadbeef", orph.get("temp_files", [])); self.assertGreaterEqual(orph["count"], 1)
        finally: dangling.unlink(missing_ok=True); s_sig = _sha(d_sig / "a.csv"); (self.files_dir / s_sig[:2] / s_sig).unlink(missing_ok=True)
    def test_11_blanks_flood_exif_ocr_init_ask_cut_and_export_guard(self):
        rc, init_out = self._run("init"); self.assertEqual(rc, 0); self.assertEqual(json.loads(init_out)["status"], "ok")
        d = self.tmp / "misc11"; d.mkdir(); (d / "blanks300.csv").write_text("\n".join(["이름,메모"] + [f"학생{i},{'값' if i > 0 else ''}" for i in range(300)]) + "\n", encoding="utf-8")
        (d / "wide.csv").write_text(",".join(f"c{i}" for i in range(3000)) + "\n" + ",".join("1" for _ in range(3000)) + "\n", encoding="utf-8")
        for i in range(12): (d / f"dup_{i:02d}.bin").write_bytes(b"SAME")
        _make_jpeg(d / "edited.jpg", gps=True, orig_dt=b"2020:01:02 03:04:05\x00", mod_dt=b"2024:05:05 12:00:00\x00"); _make_jpeg(d / "mod_only.jpg", gps=False, orig_dt=None, mod_dt=b"2024:05:05 12:00:00\x00")
        (d / "long_ask.csv").write_text("이름,내용\n가," + ("X" * 2400) + "숨은키워드99끝\n", encoding="utf-8")
        with self._intake(d) as (imp_id, look):
            memo_c = next(c for c in next(t for t in look["tables"] if t["rel_path"] == "blanks300.csv")["columns"] if c["name"] == "메모"); self.assertLess(memo_c["filled"], 1.0); self.assertEqual(memo_c["blanks"], 1)
            html = render_look_html(look); self.assertIn("빈칸 1", html); self.assertNotIn("메모: 채움 100%", html); self.assertIn("외 2970개 열", html); self.assertLess(len(html), 100_000)
            dup_f = next(f for f in look["findings"] if f["kind"] == "duplicate_file"); self.assertIn("외 7개", dup_f["summary"]); self.assertEqual(len(dup_f["detail"]["files"]), 5)
            by_f = {f["rel_path"]: f for f in look["files"]}; self.assertEqual(by_f["edited.jpg"]["taken_at"], "2020:01:02 03:04:05"); self.assertEqual(by_f["edited.jpg"]["place_status"], "present"); self.assertIsNone(by_f["mod_only.jpg"]["taken_at"])
            ask = json.loads(self._run("ask", imp_id, "숨은키워드99")[1]); self.assertTrue(any(e["file"] == "long_ask.csv" and "잘림" in e["text"] for e in ask["evidence"]), ask); self.assertTrue(ask["truncated"])
            nonempty = self.tmp / "nonempty_exp"; nonempty.mkdir(); (nonempty / "keep.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(SystemExit): self._run("export", imp_id, str(nonempty))
        h_huge = render_look_html({"import": {"state": "open", "purpose": "p", "actor": "a"}, "files": [], "findings": [], "orphans": {"count": 0, "sha256s": []}, "tables": [{"rel_path": "w.csv", "sheet_name": "w", "row_count": 1, "header_row_count": 1, "likely_keys": [f"k{i}" for i in range(50)], "columns": [{"name": f"c{i}", "filled": 1.0, "blanks": 0, "kind": "text"} for i in range(40000)], "truncated": False}]})
        self.assertLess(len(h_huge), 20_000); self.assertIn("외 39970개 열", h_huge)
        def fake_run(cmd, **_kw):
            if "--list-langs" in cmd: return subprocess.CompletedProcess(cmd, 0, "kor\n", "")
            raise subprocess.TimeoutExpired(cmd, 20)
        with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/tesseract"), mock.patch("studio.parse.subprocess.run", side_effect=fake_run): ev = self._parse_ev(d / "edited.jpg", ".jpg", "edited")[0]
        self.assertEqual((ev["place_status"], ev["taken_at"]), ("present", "2020:01:02 03:04:05"))
        empty_nd = tempfile.NamedTemporaryFile("w+", delete=False); empty_nd.close()
        with connect(self.db_url) as c: self.assertEqual(_ingest_ndjson(c, "00000000-0000-0000-0000-000000000000", 1, ".jpg", empty_nd.name, "time limit (60.0s)")[3], "unchecked")
    def test_12_r2_sheet_limit_similar_row_ask_row_dates_pdf_title_and_notes(self):
        import openpyxl  # type: ignore
        d = self.tmp / "r2_cases"; d.mkdir(); (d / "a_sim.csv").write_text("이름,값\n나,1\n가,2\n", encoding="utf-8"); (d / "b_sim.csv").write_text("이름,값\n나,10\n다,20\n가,30\n", encoding="utf-8")
        (d / "m.txt").write_text("저장한 날짜 : 2024-01-01 환불 5만원\n메모: 가나다 280000원\n[가상A] [오후 3:00] 안녕\n가상B님이 나갔습니다.\n", encoding="utf-8")
        wb_d = openpyxl.Workbook(); ws_d = wb_d.active; ws_d.title = "날짜"; ws_d.append(["이름", "날짜"]); ws_d.append(["가", 20260302]); ws_d.append(["나", -5]); ws_d.append(["다", 46083])
        for cell in ("B2", "B3", "B4"): ws_d[cell].number_format = "yyyy-mm-dd"
        wb_d.save(d / "dates.xlsx")
        _make_raw_xlsx(d / "long_title.xlsx", [("시트" * 100_000, '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>빈열</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c></row></sheetData></worksheet>')])
        (d / "unclosed.csv").write_text('a,b\nx,"1\ny,2\nz,3\n', encoding="utf-8"); (d / "spaces.csv").write_text("이름,메모\n가,값\n나,   \n다,값2\n", encoding="utf-8"); (d / "legacy.xls").write_bytes(b"\xd0\xcf\x11\xe0dummy")
        (d / "c_sim.csv").write_text("이름,값\n다,1\n가,2\n나,3\n", encoding="utf-8"); (d / "d_sim.csv").write_text("이름,값\n나,10\n라,20\n가,30\n", encoding="utf-8")
        deep = d
        for i in range(16): deep = deep / f"sub{i:02d}_{'x' * 180}"
        deep.mkdir(parents=True); (deep / "leaf.csv").write_text("이름,값\n가,1\n", encoding="utf-8")
        with self._intake(d) as (imp_id, look):
            by_f = {f["rel_path"]: f for f in look["files"]}
            sim = next(f for f in look["findings"] if f["kind"] == "similar_row" and "a_sim.csv" in f["summary"] and "b_sim.csv" in f["summary"]); self.assertNotIn("가 2행↔2행", sim["summary"]); self.assertIn("나 2행↔2행", sim["summary"])
            sim2 = next(f for f in look["findings"] if f["kind"] == "similar_row" and "c_sim.csv" in f["summary"] and "d_sim.csv" in f["summary"]); self.assertIn("가 3행↔4행", sim2["summary"])
            self.assertEqual(by_f["legacy.xls"]["read_status"], "kept, not read")
            ev_m = [e for e in json.loads(self._run("ask", imp_id, "환불 5만원 280000원 나갔습니다 안녕")[1])["evidence"] if e["file"] == "m.txt"]
            for sh, rn, tok in [("unmatched", 1, "5만원"), ("unmatched", 2, "280000원"), ("unmatched", 4, "나갔습니다"), ("chat", 1, "안녕")]: self.assertTrue(any(e["sheet"] == sh and e["row"] == rn and tok in e["text"] for e in ev_m), ev_m)
            with connect(self.db_url) as c: dc = dict(c.query("SELECT c.col_ref,c.raw_value FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='dates.xlsx'", [imp_id]))
            self.assertEqual((dc["B2"], dc["B3"], dc["B4"]), ("20260302", "-5", "2026-03-02")); self.assertTrue(any(e["file"] == "dates.xlsx" and "20260302" in e["text"] for e in json.loads(self._run("ask", imp_id, "20260302")[1])["evidence"]))
            lt = next(t for t in look["tables"] if t["rel_path"] == "long_title.xlsx"); self.assertLessEqual(len(lt["sheet_name"]), 130); self.assertIn("잘림", lt["sheet_name"])
            self.assertTrue(any(f["kind"] == "not_read" and "title_truncated" in f["summary"] for f in look["findings"])); self.assertLess(len(render_look_html(look)), 30_000)
            self.assertNotEqual(by_f["unclosed.csv"]["read_status"], "read"); self.assertTrue(any(f["kind"] == "not_read" and "unclosed_quote" in f["summary"] for f in look["findings"]))
            sp_c = next(c for c in next(t for t in look["tables"] if t["rel_path"] == "spaces.csv")["columns"] if c["name"] == "메모"); self.assertEqual(sp_c["blanks"], 1); self.assertLess(sp_c["filled"], 1.0)
            self.assertTrue(any(f["rel_path"].endswith("leaf.csv") and len(f["rel_path"].encode("utf-8")) <= 1000 for f in look["files"])); self.assertEqual(self._run("export", imp_id, str(self.tmp / "exp_r2"))[0], 0)
        d_lim = self.tmp / "r2_lim"; d_lim.mkdir(); wb_l = openpyxl.Workbook(); wa = wb_l.active; wa.title = "A"; [wa.append([f"a{i}", i]) for i in range(1, 4)]; wb_b = wb_l.create_sheet("B"); [wb_b.append([f"b{i}", i, i]) for i in range(1, 4)]; wb_l.create_sheet("C").append(["c1"]); wb_l.save(d_lim / "abc.xlsx")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_CELLS": "8"}), self._intake(d_lim) as (_, ll):
            self.assertNotEqual(ll["files"][0]["read_status"], "read up to row 3"); nr_l = [f["summary"] for f in ll["findings"] if f["kind"] == "not_read"]; self.assertTrue(any("sheet:B(limit)" in s and "sheet:C(limit)" in s for s in nr_l), nr_l)
        with mock.patch.dict(os.environ, {"STUDIO_MAX_CELLS": "12"}), self._intake(d_lim) as (_, ll2):
            self.assertEqual(ll2["files"][0]["read_status"], "read up to row 2 (B)")
            self.assertTrue(any("sheet:C(limit)" in f["summary"] for f in ll2["findings"] if f["kind"] == "not_read"))
        p_pdf = d / "two_page.pdf"; p_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        for out_s, exp_plain in [("Hello p1\n\n\x0c\x0c", False), ("Hello p1\n\n\x0cHello p2\n\n\x0c", True)]:
            with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"), mock.patch("studio.parse.subprocess.run", return_value=subprocess.CompletedProcess(["pdftotext"], 0, out_s, "")): ev = self._parse_ev(p_pdf, ".pdf", "two_page")[0]
            if exp_plain: self.assertEqual(ev["read_status"], "read")
            else: self.assertNotEqual(ev["read_status"], "read"); self.assertIn("pdf_pages_no_text:1(p2)", ev["meta"].get("unread_parts", []))
        bad_jpg = d / "bad_exif.jpg"; app1 = b"Exif\x00\x00II" + struct.pack("<HI", 42, 9999); bad_jpg.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"); self.assertEqual(_inspect_exif(bad_jpg, ".jpg")[1], "unchecked")
        u_txt = d / "long_unm.txt"; u_txt.write_text(("메모줄 " + "가" * 60 + "\n") * 5 + "[A] [오전 9:00] ok\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "40"}): dn = self._parse_ev(u_txt, ".txt", "long_unm")[-1]
        self.assertTrue(dn["meta"].get("unmatched_truncated")); self.assertIn("truncated", str(dn["meta"].get("unread_parts")))
        nd2 = tempfile.NamedTemporaryFile("w+", delete=False); nd2.write('{"t":"sheet","idx":1,"name":"S1","hdr":1,"cols":[]}\n{"t":"row","idx":1,"r":50,"cells":[]}\n{"t":"sheet","idx":2,"name":"S2","hdr":1,"cols":[]}\n{"t":"row","idx":2,"r":2,"cells":[]}\n'); nd2.close()
        class _StubC:
            def __init__(self): self.i = 0
            def one(self, *_): self.i += 1; return (self.i,)
            def execute(self, *_): pass
        self.assertEqual(_ingest_ndjson(_StubC(), "00000000-0000-0000-0000-000000000000", 1, ".xlsx", nd2.name, "time limit (60.0s)")[1], "read up to row 2 (S2)")

    def test_13_r3_killed_sheet_missing_merged_hidden_and_notes(self):
        import openpyxl  # type: ignore
        from openpyxl.chart import BarChart  # type: ignore
        d = self.tmp / "r3_cases"; d.mkdir(); ok_s = '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>v</t></is></c></row></sheetData></worksheet>'
        _make_raw_xlsx(d / "missing_sh.xlsx", [("A", ok_s), ("B", ok_s), ("C", ok_s)], zip_names={2: "xl/worksheets/Sheet2.xml", 3: None})
        _make_raw_xlsx(d / "merge_val.xlsx", [("M", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>값</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c><c r="B2"><v>100</v></c></row><row r="3"><c r="A3" t="inlineStr"><is><t>나</t></is></c><c r="B3"><v>55555</v></c></row><row r="4"><c r="A4" t="inlineStr"><is><t>다</t></is></c><c r="B4"><f>1+2</f></c></row></sheetData><mergeCells count="1"><mergeCell ref="B2:B4"/></mergeCells></worksheet>')])
        m_rows = ['<row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="B1" t="inlineStr"><is><t>v</t></is></c></row>'] + [f'<row r="{r}"><c r="A{r}"><v>{r}</v></c><c r="B{r}"><v>{r}</v></c><c r="C{r}"><v>{r}</v></c></row>' for r in range(2, 3002)]
        _make_raw_xlsx(d / "many_merges.xlsx", [("S1", f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(m_rows)}</sheetData><mergeCells count="3000">{"".join(f"<mergeCell ref=\"A{r}:B{r}\"/>" for r in range(2, 3002))}</mergeCells></worksheet>')])
        wb0 = openpyxl.Workbook(); w0 = wb0.active; w0.title = "날짜0"; w0.append(["이름", "날짜"]); w0.append(["가", 0]); w0["B2"].number_format = "yyyy-mm-dd"
        for i in range(6): wb0.create_chartsheet(title=f"차트{i}_" + ("긴" * 95)).add_chart(BarChart())
        wb0.save(d / "long_unread_name.xlsx"); (d / "tabs.csv").write_text("이름,메모\n가,값\n나,\"\t\n\"\n다,값2\n", encoding="utf-8"); (d / "cut_prefix.txt").write_text("메모1: 가나다라마바사\n메모2: 둘째줄\n[A] [오전 9:00] ok\n", encoding="utf-8")
        deep = d
        for i in range(16): deep = deep / f"p0_{i:02d}_{'x' * 180}"
        deep.mkdir(parents=True); (deep / "deep_leaf.csv").write_text("이름,값\n가,1\n", encoding="utf-8"); t0 = time.monotonic()
        with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "17"}), self._intake(d) as (imp_id, look):
            self.assertLess(time.monotonic() - t0, 20.0); by_f = {f["rel_path"]: f for f in look["files"]}; self.assertNotEqual(by_f["missing_sh.xlsx"]["read_status"], "read")
            self.assertTrue(any("missing_sh.xlsx" in f["summary"] and "sheet_missing:B" in f["summary"] and "sheet_missing:C" in f["summary"] for f in look["findings"] if f["kind"] == "not_read"), look["findings"])
            with connect(self.db_url) as c:
                mc = {r[0]: r[1:] for r in c.query("SELECT c.col_ref,c.raw_value,c.formula,c.is_merged,c.merge_range FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='merge_val.xlsx'", [imp_id])}
                dz = c.one("SELECT c.raw_value FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='long_unread_name.xlsx' AND c.col_ref='B2'", [imp_id])[0]
            self.assertEqual((mc["B3"], mc["B4"], dz), (("55555", None, True, "B2:B4"), ("=1+2", "=1+2", True, "B2:B4"), "0"))
            self.assertTrue(any(e["file"] == "merge_val.xlsx" and "55555" in e["text"] for e in json.loads(self._run("ask", imp_id, "55555")[1])["evidence"]))
            self.assertTrue(any(f["kind"] == "not_read" and "미읽음 요소" in f["summary"] and "long_unread_name.xlsx" in f["summary"] for f in look["findings"]), look["findings"])
            self.assertEqual(next(c for c in next(t for t in look["tables"] if t["rel_path"] == "tabs.csv")["columns"] if c["name"] == "메모")["blanks"], 1)
            self.assertTrue(any(f["kind"] == "not_read" and "p0_00_" in f["summary"] for f in look["findings"]), look["findings"])
            self.assertFalse(any(e["sheet"] == "chat" and e["text"].startswith("L") for e in json.loads(self._run("ask", imp_id, "L ok")[1])["evidence"] if e["file"] == "cut_prefix.txt"))
        class _TrackC:
            def __init__(self): self.i, self.truncs = 0, []
            def one(self, *_): self.i += 1; return (self.i,)
            def execute(self, sql, ps=None): (self.truncs.append(ps[1]) if "mark_sheet_truncated" in sql else None)
        for lines, exp_rs, exp_tr, exp_un in [
            (['{"t":"sheet_list","names":["표지","원장","끝"],"unread":[]}', '{"t":"sheet","idx":1,"name":"표지","hdr":1,"cols":[]}', '{"t":"row","idx":1,"r":3,"cells":[]}', '{"t":"sheet_done","idx":1}'], "partial (interrupted)", [], ["sheet:원장(interrupted)", "sheet:끝(interrupted)"]),
            (['{"t":"sheet_list","names":["A","B","C"],"unread":[]}', '{"t":"sheet","idx":1,"name":"A","hdr":1,"cols":[]}', '{"t":"row","idx":1,"r":3,"cells":[]}', '{"t":"sheet_done","idx":1}', '{"t":"sheet","idx":2,"name":"B","hdr":1,"cols":[]}', '{"t":"row","idx":2,"r":12,"cells":[]}'], "read up to row 12 (B)", [2], ["sheet:C(interrupted)"]),
            (['{"t":"sheet_list","names":["A","B","C"],"unread":[]}', '{"t":"sheet","idx":1,"name":"A","hdr":1,"cols":[]}', '{"t":"row","idx":1,"r":2,"cells":[]}'], "read up to row 2 (A)", [1], ["sheet:B(interrupted)", "sheet:C(interrupted)"]),
        ]:
            tc, nd = _TrackC(), tempfile.NamedTemporaryFile("w+", delete=False); nd.write("\n".join(lines) + "\n"); nd.close()
            _, rs, _, _, _, mt = _ingest_ndjson(tc, "00000000-0000-0000-0000-000000000000", 1, ".xlsx", nd.name, "memory limit"); self.assertEqual((rs, tc.truncs, mt.get("unread_parts")), (exp_rs, exp_tr, exp_un))
        wb3 = openpyxl.Workbook(); wb3.active.title = "S1"; wb3.active.append(["k", "v"]); wb3.create_sheet("S2").append(["k", "v"]); p3 = d / "three.xlsx"; wb3.save(p3); evs = self._parse_ev(p3, ".xlsx", "three")
        self.assertEqual((evs[0]["t"], evs[0]["names"], [e["idx"] for e in evs if e["t"] == "sheet_done"]), ("sheet_list", ["S1", "S2"], [1, 2]))
        p_pdf = d / "big.pdf"; p_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "20"}), mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"), mock.patch("studio.parse.subprocess.run", return_value=subprocess.CompletedProcess(["pdftotext"], 0, ("A" * 50) + "\x0c\x0c", "")): ev_p = self._parse_ev(p_pdf, ".pdf", "big")[0]
        self.assertNotIn("row 1", ev_p["read_status"]); self.assertIn("text cut", ev_p["read_status"]); self.assertIn("text_truncated", ev_p["meta"].get("unread_parts", []))
if __name__ == "__main__": unittest.main()
