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

import unicodedata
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

def _ref_sheet_rows_sql(by_sheet: bool, include_vals: bool = False) -> str:
    flt = " AND s.id=$2::bigint" if by_sheet else ""
    vals = ",(SELECT COALESCE(jsonb_agg(x.v),'[]'::jsonb) FROM raw.cell c LEFT JOIN mv ON mv.sheet_id=r.sheet_id AND c.is_merged AND mv.merge_range=c.merge_range CROSS JOIN LATERAL (VALUES (c.raw_value),(mv.v),(c.formula)) AS x(v) WHERE c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND x.v IS NOT NULL AND x.v~'\\S')" if include_vals else ""
    return (
        "WITH mv AS (SELECT DISTINCT ON (c.sheet_id,c.merge_range) c.sheet_id,c.merge_range,c.raw_value AS v FROM raw.cell c WHERE c.import_id=$1::uuid AND c.is_merged AND c.merge_range IS NOT NULL AND c.raw_value~'\\S' ORDER BY c.sheet_id,c.merge_range,c.row_num,c.col_num), "
        "rows AS (SELECT s.id AS sheet_id,f.rel_path,s.sheet_name,c.row_num,(s.header_decided_at IS NOT NULL) AS hdr_dec,s.header_rows,"
        "(s.header_decided_at IS NOT NULL AND jsonb_array_length(COALESCE(s.header_rows,'[]'::jsonb))>0) AS has_hdr,bool_and(c.is_header) AS is_hdr "
        f"FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1::uuid{flt} GROUP BY s.id,f.rel_path,s.sheet_name,c.row_num,s.header_decided_at,s.header_rows) "
        "SELECT r.rel_path,r.sheet_name,r.row_num,r.hdr_dec,r.header_rows,(SELECT string_agg(CASE WHEN r.has_hdr AND NOT r.is_hdr AND sc.is_named AND sc.col_name<>raw._col_letter(sc.col_num) "
        "THEN raw._col_letter(sc.col_num)||' '||sc.col_name ELSE raw._col_letter(sc.col_num) END||': '||raw._cell_text(c.raw_value,c.formula,c.is_formula,c.is_merged,c.merge_range,c.id IS NOT NULL,mv.v),' | ' ORDER BY sc.col_num) "
        f"FROM raw.sheet_col sc LEFT JOIN raw.cell c ON c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND c.col_num=sc.col_num LEFT JOIN mv ON mv.sheet_id=r.sheet_id AND c.is_merged AND mv.merge_range=c.merge_range WHERE sc.sheet_id=r.sheet_id){vals} FROM rows r ORDER BY r.rel_path,r.sheet_name,r.row_num"
    )
def _ref_find_text(conn, import_id: str, text: str, limit: int = 500) -> dict:
    from studio.look import _header_label, _norm_find, _status_ko
    if limit < 0: raise ValueError("표시 상한은 0 이상이어야 합니다")
    if not (needle := _norm_find(text)): raise ValueError("검색할 글자를 입력해 주세요")
    imp_row = conn.one("SELECT not_kept_count FROM raw.import WHERE id=$1::uuid", [import_id])
    if not imp_row: raise PGError("P0002", "import_not_found")
    not_kept = int(imp_row[0] or 0)
    file_nums = {rel: i for i, (rel,) in enumerate(conn.query("SELECT rel_path FROM raw.file WHERE import_id=$1::uuid ORDER BY rel_path", [import_id]), 1)}
    file_orig = {rel: orig for rel, orig in conn.query("SELECT rel_path,meta->>'original_path' FROM raw.file WHERE import_id=$1::uuid AND meta ? 'original_path' ORDER BY rel_path", [import_id]) if orig}
    hits = [{**{"file_num": file_nums.get(rel), "file": rel, "sheet": sh, "row": rn, "header": _header_label(hdr_dec, hrows), "text": txt or ""}, **({"original_path": file_orig[rel]} if rel in file_orig else {})}
            for rel, sh, rn, hdr_dec, hrows, txt, vals in conn.query(_ref_sheet_rows_sql(False, True), [import_id])
            if any(v and needle in _norm_find(v) for v in (vals or ()))]
    for rel, kind, ext in conn.query("SELECT rel_path,kind,extracted_text FROM raw.file WHERE import_id=$1::uuid AND extracted_text IS NOT NULL ORDER BY rel_path", [import_id]):
        orig_kw = {"original_path": file_orig[rel]} if rel in file_orig else {}
        hits.extend({**{"file_num": file_nums.get(rel), "file": rel, "sheet": kind, "row": lno, "header": None, "text": ln}, **orig_kw} for lno, ln in enumerate(ext.splitlines(), 1) if needle in _norm_find(ln))
    hits.sort(key=lambda h: (h["file"], h["sheet"], h["row"]))
    not_fully_read = [{"file_num": file_nums.get(rel), "file": rel, "status": _status_ko(rs, rsn)}
                      for rel, rs, rsn in conn.query("SELECT rel_path,read_status,meta->>'reason' FROM raw.file WHERE import_id=$1::uuid AND read_status<>'read' ORDER BY rel_path", [import_id])]
    shown = hits[:limit]
    named = [{**{"file_num": file_nums.get(rel), "file": rel, "read_status": _status_ko(rs, rsn)}, **({"original_path": file_orig[rel]} if rel in file_orig else {})}
             for rel, rs, rsn in conn.query("SELECT rel_path,read_status,meta->>'reason' FROM raw.file WHERE import_id=$1::uuid ORDER BY rel_path", [import_id])
             if needle in _norm_find(rel) or needle in _norm_find(file_orig.get(rel, ""))]
    return {"import_id": import_id, "text": text, "matched": len(hits), "shown": len(shown), "not_kept": not_kept, "not_fully_read": not_fully_read, "hits": shown, "files_matched": len(named), "files": named[:100]}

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
                txt_row = c.one("SELECT kind,read_status,extracted_text FROM raw.file WHERE import_id=$1 AND rel_path='카톡대화.txt'", [imp_id])
                self.assertEqual(txt_row[0], "text"); self.assertEqual(txt_row[1], "read")
                self.assertIn("2026년 3월 9일 어때요", txt_row[2]); self.assertEqual(len(txt_row[2].splitlines()), 5)
                gps = c.one("SELECT place_status,read_status FROM raw.file WHERE import_id=$1 AND rel_path='사진/img_00.jpg'", [imp_id])
                self.assertEqual(gps[0], "present")
                self.assertEqual(c.one("SELECT place_status FROM raw.file WHERE import_id=$1 AND rel_path='사진/note.png'", [imp_id])[0], "unchecked")
                dump = json.dumps(c.query("SELECT rel_path,place_status,extracted_text,meta FROM raw.file WHERE import_id=$1", [imp_id]), ensure_ascii=False)
                self.assertNotIn("37.5123", dump); self.assertNotIn("127.0456", dump)
                self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='묶음.zip'", [imp_id])[0], "kept, not read")
                self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='매크로.xlsm'", [imp_id])[0], "kept, not read")

            look = json.loads(self._run("look", imp_id, "--json")[1])
            # Before header decision: no conflicts/similar_rows/likely_keys; duplicate_file, duplicate_row, not_read work
            fkinds_pre = {f["kind"] for f in look["findings"]}
            self.assertTrue({"duplicate_row", "duplicate_file", "not_read"} <= fkinds_pre)
            self.assertFalse({"contradiction", "similar_row"} & fkinds_pre)
            self.assertTrue(all(t["likely_keys"] == [] for t in look["tables"]))
            # Decide headers for the spreadsheets
            self.assertEqual(self._run("header", imp_id, "01_목록.xlsx", "명단", "2", "--who", "tester")[0], 0)
            self.assertEqual(self._run("header", imp_id, "02_회비_cp949.csv", "02_회비_cp949", "1", "--who", "tester")[0], 0)
            self.assertEqual(self._run("header", imp_id, "03_출석_utf8.csv", "03_출석_utf8", "1", "--who", "tester")[0], 0)
            self.assertEqual(self._run("header", imp_id, "03_출석_복사본.csv", "03_출석_복사본", "1", "--who", "tester")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])
            fkinds = {f["kind"] for f in look["findings"]}
            self.assertTrue({"empty", "duplicate_row", "duplicate_file", "similar_row", "contradiction", "not_read"} <= fkinds)
            self.assertTrue(any("01_목록.xlsx" in json.dumps(f, ensure_ascii=False) and "02_회비_cp949.csv" in json.dumps(f, ensure_ascii=False) for f in look["findings"] if f["kind"] == "contradiction"))
            html = render_look_html(look)
            self.assertIn('name="viewport"', html); self.assertIn("추정", html); self.assertIn("미확인", html)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html); self.assertNotIn("<script>alert(1)</script>", html); self.assertNotIn("37.5123", html)

            rc, aout = self._run("find", imp_id, "가나다")
            self.assertEqual(rc, 0)
            adata = json.loads(aout)
            cited = {(x["file"], x["sheet"]) for x in adata["hits"]}
            self.assertTrue({("01_목록.xlsx", "명단"), ("02_회비_cp949.csv", "02_회비_cp949"), ("카톡대화.txt", "text")} <= cited)

            self.assertEqual(self._run("confirm", imp_id)[0], 0)
            self.assertEqual(self._run("abort", imp_id)[0], 1)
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
            found = json.loads(self._run("find", imp_id, "휴원")[1]); self.assertTrue(any(e["sheet"] == "2월" and "휴원" in e["text"] and "300 (=300+0)" in e["text"] for e in found["hits"]))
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
            self.assertEqual(self._run("header", imp_id, "same_col.csv", "same_col", "1")[0], 0)
            self.assertEqual(self._run("header", imp_id, "two_hdr.xlsx", "출석표", "1-2")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual([c["name"] for c in next(t for t in look["tables"] if t["rel_path"] == "two_hdr.xlsx")["columns"]], ["이름", "3월 / 출석", "3월 / 금액", "4월 / 출석", "4월 / 금액"])
            contras = [f for f in look["findings"] if f["kind"] == "contradiction"]
            for fn in ("same_col.csv", "two_hdr.xlsx"): self.assertFalse(any(f["detail"]["left"]["file"] == fn for f in contras))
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
            self.assertEqual(self._run("intake", str(d), "--json")[0], 1)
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
        with self._intake(d) as (imp_id, look):
            self.assertEqual(len(look["files"]), 365)
            with connect(self.db_url) as c, c.tx():
                c.execute("SET LOCAL ROLE studio_intake_writer")
                for i in range(364): c.one("SELECT raw.set_header($1::uuid,$2,$3,$4::jsonb,$5)", [imp_id, f"day_{i:03d}.csv", f"day_{i:03d}", [1], "tester"])
            self.assertEqual(self._run("header", imp_id, "day_364.csv", "day_364", "1")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertLess(time.monotonic() - t0, 60.0)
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
                for tbl in ("raw.cell", "raw.file"):
                    with c.tx():
                        c.execute("SET LOCAL ROLE studio_look_reader")
                        with self.assertRaises(PGError) as e: c.execute(f"SELECT count(*) FROM {tbl}")
                        self.assertEqual(e.exception.code, "42501")
            self.assertEqual(self._run("confirm", imp_id)[0], 0)
            with connect(self.db_url) as c:
                fid = c.one("SELECT id FROM raw.file WHERE import_id=$1 LIMIT 1", [imp_id])[0]
                for sql, ps in (
                    ("SELECT raw.add_sheet($1::uuid,$2::bigint,9,'x',1,'[]'::jsonb,false)", [imp_id, fid]),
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
            self.assertEqual(dt_cell, ("42", "=TABLE(A1,A2)")); self.assertNotIn("object at 0x", self._run("find", imp_id, "42")[1])
        d2 = self.tmp / "midrow"; d2.mkdir(); (d2 / "fourcol.csv").write_text("a,b,c,d\n1,2,3,4\n5,6,7,8\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_CELLS": "6"}), self._intake(d2) as (imp2, look2):
            self.assertEqual(look2["files"][0]["read_status"], "read up to row 1")
            with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp2])[0], 4)
    def test_09_text_files_keep_every_line_and_system_lines(self):
        d = self.tmp / "txt_edge"; d.mkdir(); (d / "mixed_chat.txt").write_text("중요 메모: 가나다 환불 50000원\n둘째 줄 메모\n[가상인물A] [오후 3:00] 안녕\n가상인물B님이 나갔습니다.\n", encoding="utf-8")
        with self._intake(d) as (imp_id, look):
            self.assertEqual(look["files"][0]["kind"], "text")
            self.assertEqual(look["files"][0]["read_status"], "read")
            f_res = json.loads(self._run("find", imp_id, "환불 50000원")[1])
            self.assertTrue(any("50000원" in e["text"] and e["file"] == "mixed_chat.txt" and e["row"] == 1 for e in f_res["hits"]), f_res)
            r_res = json.loads(self._run("rows", imp_id, "mixed_chat.txt")[1])
            self.assertEqual(r_res["total"], 4)
            self.assertEqual(r_res["rows"][3]["text"], "가상인물B님이 나갔습니다.")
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
        d_sig = self.tmp / "sig_nd"; d_sig.mkdir(); (d_sig / "a.csv").write_text("k,v\n1,2\n", encoding="utf-8"); rdir = self.files_dir / ".reader_tmp"
        with mock.patch("studio.parse.time.sleep", side_effect=lambda _t: os.kill(os.getpid(), signal.SIGTERM)):
            with self.assertRaises(SystemExit) as se: self._run("intake", str(d_sig), "--json")
            self.assertEqual(se.exception.code, 143)
        self.assertEqual(list(rdir.glob("*.jsonl")) if rdir.exists() else [], [])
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
            self.assertEqual(self._run("header", imp_id, "blanks300.csv", "blanks300", "1")[0], 0)
            self.assertEqual(self._run("header", imp_id, "wide.csv", "wide", "1")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])
            memo_c = next(c for c in next(t for t in look["tables"] if t["rel_path"] == "blanks300.csv")["columns"] if c["name"] == "메모"); self.assertLess(memo_c["filled"], 1.0); self.assertEqual(memo_c["blanks"], 1)
            html = render_look_html(look); self.assertIn("빈칸 1", html); self.assertNotIn("메모: 채움 100%", html); self.assertIn("외 2970개 열", html); self.assertLess(len(html), 100_000)
            dup_f = next(f for f in look["findings"] if f["kind"] == "duplicate_file"); self.assertIn("외 7개", dup_f["summary"]); self.assertEqual(len(dup_f["detail"]["files"]), 5)
            by_f = {f["rel_path"]: f for f in look["files"]}; self.assertEqual(by_f["edited.jpg"]["taken_at"], "2020:01:02 03:04:05"); self.assertEqual(by_f["edited.jpg"]["place_status"], "present"); self.assertIsNone(by_f["mod_only.jpg"]["taken_at"])
            ask = json.loads(self._run("find", imp_id, "숨은키워드99")[1]); self.assertTrue(any(e["file"] == "long_ask.csv" and "숨은키워드99끝" in e["text"] and "잘림" not in e["text"] for e in ask["hits"]), ask)
            nonempty = self.tmp / "nonempty_exp"; nonempty.mkdir(); (nonempty / "keep.txt").write_text("x", encoding="utf-8")
            self.assertEqual(self._run("export", imp_id, str(nonempty))[0], 1)
        h_huge = render_look_html({"import": {"state": "open", "purpose": "p", "actor": "a"}, "files": [], "findings": [], "orphans": {"count": 0, "sha256s": []}, "tables": [{"rel_path": "w.csv", "sheet_name": "w", "row_count": 1, "header_row_count": 1, "header_rows": [1], "header_decided_by": "t", "header_decided_at": "2026-12-25", "likely_keys": [f"k{i}" for i in range(50)], "columns": [{"col": "A", "name": f"c{i}", "filled": 1.0, "blanks": 0, "kind": "text"} for i in range(40000)], "preview_rows": [], "truncated": False}]})
        self.assertLess(len(h_huge), 20_000); self.assertIn("외 39970개 열", h_huge)
        ev = self._parse_ev(d / "edited.jpg", ".jpg", "edited")[0]
        self.assertEqual((ev["kind"], ev["read_status"], ev["place_status"], ev["taken_at"]), ("image", "not read", "present", "2020:01:02 03:04:05"))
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
            for fn in ("a_sim.csv", "b_sim.csv", "c_sim.csv", "d_sim.csv", "spaces.csv"):
                self.assertEqual(self._run("header", imp_id, fn, Path(fn).stem, "1")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])
            by_f = {f["rel_path"]: f for f in look["files"]}
            sim = next(f for f in look["findings"] if f["kind"] == "similar_row" and "a_sim.csv" in f["summary"] and "b_sim.csv" in f["summary"]); self.assertNotIn("가 2행↔2행", sim["summary"]); self.assertIn("나 2행↔2행", sim["summary"])
            sim2 = next(f for f in look["findings"] if f["kind"] == "similar_row" and "c_sim.csv" in f["summary"] and "d_sim.csv" in f["summary"]); self.assertIn("가 3행↔4행", sim2["summary"])
            self.assertEqual(by_f["legacy.xls"]["read_status"], "kept, not read")
            for rn, tok in [(1, "5만원"), (2, "280000원"), (3, "안녕"), (4, "나갔습니다")]:
                ev_m = [e for e in json.loads(self._run("find", imp_id, tok)[1])["hits"] if e["file"] == "m.txt"]
                self.assertTrue(any(e["sheet"] == "text" and e["row"] == rn and tok in e["text"] for e in ev_m), ev_m)
            with connect(self.db_url) as c: dc = dict(c.query("SELECT c.col_ref,c.raw_value FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='dates.xlsx'", [imp_id]))
            self.assertEqual((dc["B2"], dc["B3"], dc["B4"]), ("20260302", "-5", "2026-03-02")); self.assertTrue(any(e["file"] == "dates.xlsx" and "20260302" in e["text"] for e in json.loads(self._run("find", imp_id, "20260302")[1])["hits"]))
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
        for out_s, has_empty in [("Hello p1\n\n\x0c\x0c", True), ("Hello p1\n\n\x0cHello p2\n\n\x0c", False)]:
            with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"), mock.patch("studio.parse.subprocess.run", return_value=subprocess.CompletedProcess(["pdftotext"], 0, out_s, "")): ev = self._parse_ev(p_pdf, ".pdf", "two_page")[0]
            self.assertTrue(ev["read_status"].startswith("partial"))
            self.assertIn("글자만 읽음, 그림과 스캔은 읽지 않음", ev["meta"].get("reason", ""))
            if has_empty: self.assertIn("pdf_pages_no_text:1(p2)", ev["meta"].get("unread_parts", []))
        bad_jpg = d / "bad_exif.jpg"; app1 = b"Exif\x00\x00II" + struct.pack("<HI", 42, 9999); bad_jpg.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"); self.assertEqual(_inspect_exif(bad_jpg, ".jpg")[1], "unchecked")
        u_txt = d / "long_unm.txt"; u_txt.write_text(("메모줄 " + "가" * 60 + "\n") * 5 + "[A] [오전 9:00] ok\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "140"}): dn = self._parse_ev(u_txt, ".txt", "long_unm")[-1]
        self.assertEqual(dn["kind"], "text"); self.assertEqual(dn["read_status"], "read up to row 2"); self.assertIn("text_truncated", dn["meta"].get("unread_parts", []))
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
        with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "17"}), self._intake(d, "--sep", "tabs.csv=comma") as (imp_id, look):
            self.assertLess(time.monotonic() - t0, 20.0); by_f = {f["rel_path"]: f for f in look["files"]}; self.assertNotEqual(by_f["missing_sh.xlsx"]["read_status"], "read")
            self.assertTrue(any("missing_sh.xlsx" in f["summary"] and "sheet_missing:B" in f["summary"] and "sheet_missing:C" in f["summary"] for f in look["findings"] if f["kind"] == "not_read"), look["findings"])
            with connect(self.db_url) as c:
                mc = {r[0]: r[1:] for r in c.query("SELECT c.col_ref,c.raw_value,c.formula,c.is_merged,c.merge_range FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='merge_val.xlsx'", [imp_id])}
                dz = c.one("SELECT c.raw_value FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='long_unread_name.xlsx' AND c.col_ref='B2'", [imp_id])[0]
            self.assertEqual((mc["B3"], mc["B4"], dz), (("55555", None, True, "B2:B4"), ("=1+2", "=1+2", True, "B2:B4"), "0"))
            self.assertTrue(any(e["file"] == "merge_val.xlsx" and "55555" in e["text"] for e in json.loads(self._run("find", imp_id, "55555")[1])["hits"]))
            self.assertTrue(any(f["kind"] == "not_read" and "미읽음 요소" in f["summary"] and "long_unread_name.xlsx" in f["summary"] for f in look["findings"]), look["findings"])
            self.assertEqual(self._run("header", imp_id, "tabs.csv", "tabs", "1")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual(next(c for c in next(t for t in look["tables"] if t["rel_path"] == "tabs.csv")["columns"] if c["name"] == "메모")["blanks"], 1)
            self.assertTrue(any(f["kind"] == "renamed" and "p0_00_" in f["summary"] for f in look["findings"]), look["findings"])
            self.assertEqual(json.loads(self._run("find", imp_id, "L ok")[1])["matched"], 0)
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

    def test_14_cases_1_2_3_4_ask_attendance_guess_and_particles(self):
        import openpyxl  # type: ignore
        d = self.tmp / "c1234"; d.mkdir()
        # Case 1: tuition csv with blank paid cell + xlsx with uncached/empty formula cell
        (d / "수강료.csv").write_text("이름,과목,청구액,납부액,미납액,연락처\n박다솜,피아노,180000,,180000,010-0000-0101\n", encoding="utf-8")
        _make_raw_xlsx(d / "수식셀.xlsx", [("표", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>빈셀</t></is></c><c r="C1" t="inlineStr"><is><t>미계산</t></is></c><c r="D1" t="inlineStr"><is><t>읽기불가</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>한시우</t></is></c><c r="C2"><f>1+2</f></c><c r="D2" t="e"/></row></sheetData></worksheet>')])
        # Case 2: attendance sheets (plain title, merged title + weekday row, partial merge, headerless)
        att_rows = [["2026년 12월 출석부"] + [None] * 32, ["번호", "이름"] + [str(i) for i in range(1, 32)]]
        for i in range(1, 81):
            r = [str(i), f"출석생{i:02d}"] + [None] * 31
            if i == 1: r[2], r[5], r[9] = "○", "×", "○"
            else: r[2] = "○"
            att_rows.append(r)
        _make_xlsx(d / "출석1.xlsx", "출석", att_rows)
        wds = ["화", "수", "목", "금", "토", "일", "월"]
        att_wd = [att_rows[0], att_rows[1], [None, None] + [wds[(i - 1) % 7] for i in range(1, 32)]] + att_rows[2:]
        _make_xlsx(d / "출석2_요일병합.xlsx", "출석요일", att_wd, merges=["A1:AG1"])
        _make_xlsx(d / "출석3_부분병합.xlsx", "출석부분", att_rows, merges=["A1:E1"])
        (d / "머리글없음.csv").write_text("박다솜,피아노,180000,010-0000-0101\n최라온,미술,200000,010-0000-0102\n", encoding="utf-8")
        # Case 3: single-header empty sheet
        (d / "빈단일머리글.csv").write_text("이름,과목\n", encoding="utf-8")
        # Case 4: 50 students for particle queries + name ending in particle syllable
        roster = ["이름,과목"] + ["최라온,미술", "김가은,피아노", "김가영,바이올린"] + [f"원생{i:02d},피아노" for i in range(1, 48)]
        (d / "원생명단.csv").write_text("\n".join(roster) + "\n", encoding="utf-8")

        with self._intake(d) as (imp_id, look):
            # Decide headers explicitly (no auto-guess)
            for fn, sh, spec in [
                ("수강료.csv", "수강료", "1"), ("수식셀.xlsx", "표", "1"),
                ("출석1.xlsx", "출석", "2"), ("출석2_요일병합.xlsx", "출석요일", "2-3"),
                ("출석3_부분병합.xlsx", "출석부분", "2"), ("머리글없음.csv", "머리글없음", "none"),
                ("빈단일머리글.csv", "빈단일머리글", "1"), ("원생명단.csv", "원생명단", "1"),
            ]:
                self.assertEqual(self._run("header", imp_id, fn, sh, spec, "--who", "원장")[0], 0)
            look = json.loads(self._run("look", imp_id, "--json")[1])

            # Case 1 assertions
            ask1 = json.loads(self._run("find", imp_id, "박다솜")[1])
            t_row = next(e["text"] for e in ask1["hits"] if e["file"] == "수강료.csv" and e["row"] == 2)
            for part in ("A 이름: 박다솜", "B 과목: 피아노", "C 청구액: 180000", "D 납부액: (빈칸)", "E 미납액: 180000", "F 연락처: 010-0000-0101"):
                self.assertIn(part, t_row)
            self.assertNotIn("180000 | 180000", t_row)
            ask_f = json.loads(self._run("find", imp_id, "한시우")[1])
            f_row = next(e["text"] for e in ask_f["hits"] if e["file"] == "수식셀.xlsx" and e["row"] == 2)
            self.assertIn("B 빈셀: (빈칸)", f_row); self.assertIn("C 미계산: =1+2", f_row); self.assertNotIn("읽기불가: (빈칸)", f_row)

            # Case 2 assertions
            by_t = {t["rel_path"]: t for t in look["tables"]}
            for fn in ("출석1.xlsx", "출석3_부분병합.xlsx"):
                self.assertEqual(by_t[fn]["row_count"], 80, fn)
                self.assertEqual([c["name"] for c in by_t[fn]["columns"]], ["번호", "이름"] + [str(i) for i in range(1, 32)], fn)
            self.assertEqual(by_t["출석2_요일병합.xlsx"]["row_count"], 80)
            self.assertEqual(by_t["출석2_요일병합.xlsx"]["columns"][0]["name"], "번호")
            self.assertEqual(by_t["출석2_요일병합.xlsx"]["columns"][1]["name"], "이름")
            self.assertTrue(by_t["출석2_요일병합.xlsx"]["columns"][2]["name"].startswith("1"))
            self.assertEqual(by_t["머리글없음.csv"]["header_row_count"], 0)
            self.assertEqual(by_t["머리글없음.csv"]["row_count"], 2)
            ask_att = json.loads(self._run("find", imp_id, "출석생01")[1])
            r_att1 = next(e["text"] for e in ask_att["hits"] if e["file"] == "출석1.xlsx")
            self.assertIn("C 1: ○", r_att1); self.assertIn("D 2: (빈칸)", r_att1); self.assertIn("F 4: ×", r_att1); self.assertIn("J 8: ○", r_att1)
            r_att2 = next(e["text"] for e in ask_att["hits"] if e["file"] == "출석2_요일병합.xlsx")
            self.assertIn("D 2 / 수: (빈칸)", r_att2); self.assertIn("F 4 / 금: ×", r_att2)

            # Case 3: decided empty table is not a guess
            emp_f = next(f for f in look["findings"] if f["kind"] == "empty" and "빈단일머리글.csv" in f["summary"])
            self.assertFalse(emp_f["is_guess"])

            # Case 4 assertions: literal find (no particle stripping)
            base = [(e["file"], e["row"]) for e in json.loads(self._run("find", imp_id, "최라온")[1])["hits"] if e["file"] == "원생명단.csv"]
            self.assertEqual(len(base), 1)
            for q in ("최라온이", "최라온은", "최라온의", "최라온에게"):
                got = [(e["file"], e["row"]) for e in json.loads(self._run("find", imp_id, q)[1])["hits"] if e["file"] == "원생명단.csv"]
                self.assertEqual(got, [], q)
            ge = [e["text"] for e in json.loads(self._run("find", imp_id, "김가은")[1])["hits"] if e["file"] == "원생명단.csv"]
            self.assertTrue(any("김가은" in t for t in ge)); self.assertFalse(any("김가영" in t for t in ge))

    def test_15_cases_5_6_orphans_list_only_and_pg_stats_scrub(self):
        # Case 5: cut intake + abort + live import -> orphans lists without deleting
        d_live, d_cut, d_ab = self.tmp / "c5_live", self.tmp / "c5_cut", self.tmp / "c5_ab"
        for x in (d_live, d_cut, d_ab): x.mkdir()
        (d_live / "keep.csv").write_text("이름,값\n박다솜,100\n최라온,200\n", encoding="utf-8")
        (d_cut / "cut.csv").write_text("이름,값\n임시절단,1\n", encoding="utf-8")
        (d_ab / "ab.csv").write_text("이름,값\n취소자료,2\n", encoding="utf-8")
        live_sha, cut_sha, ab_sha = _sha(d_live / "keep.csv"), _sha(d_cut / "cut.csv"), _sha(d_ab / "ab.csv")
        imp_live = json.loads(self._run("intake", str(d_live), "--json")[1])["import_id"]
        try:
            from studio import parse as pmod
            real_store = pmod.stream_store_file
            def term_after_store(src, fdir): res = real_store(src, fdir); os.kill(os.getpid(), signal.SIGTERM); return res
            with mock.patch("studio.cli.stream_store_file", side_effect=term_after_store):
                with self.assertRaises(SystemExit) as se: self._run("intake", str(d_cut), "--json")
                self.assertEqual(se.exception.code, 143)
            imp_ab = json.loads(self._run("intake", str(d_ab), "--json")[1])["import_id"]
            self._run("abort", imp_ab)
            dangling = self.files_dir / ".tmp.77777.abc12345"; dangling.write_bytes(b"tmp")
            try:
                rc_o, out_o = self._run("orphans", "--json")
                self.assertEqual(rc_o, 0); self.assertIn(cut_sha, out_o); self.assertIn(ab_sha, out_o); self.assertIn(dangling.name, out_o)
                self.assertTrue((self.files_dir / cut_sha[:2] / cut_sha).exists() and (self.files_dir / ab_sha[:2] / ab_sha).exists() and dangling.exists())
                self.assertTrue((self.files_dir / live_sha[:2] / live_sha).exists())
            finally:
                dangling.unlink(missing_ok=True)
                for s in (cut_sha, ab_sha): (self.files_dir / s[:2] / s).unlink(missing_ok=True)
            self.assertEqual(self._run("export", imp_live, str(self.tmp / "c5_exp"))[0], 0)

            # Case 6: destroy scrubs pg_stats both when another import remains and when tables become empty
            d_sec = self.tmp / "c6_sec"; d_sec.mkdir()
            marker = "비밀원생_Z9X8Q7"
            (d_sec / "secret.csv").write_text("이름,메모\n" + "\n".join(f"{marker},{marker}_{i}" for i in range(30)) + "\n", encoding="utf-8")
            (d_sec / "chat.txt").write_text("\n".join(f"2026년 12월 4일 오후 3:{i:02d}, {marker} : {marker} 내용 {i}" for i in range(10, 30)) + "\n", encoding="utf-8")
            imp_sec = json.loads(self._run("intake", str(d_sec), "--json")[1])["import_id"]
            self._run("destroy", imp_sec)
            with connect(self.db_url) as c:
                stats_dump = json.dumps(c.query("SELECT tablename,attname,most_common_vals::text,histogram_bounds::text FROM pg_stats WHERE schemaname='raw'"), ensure_ascii=False)
            self.assertNotIn(marker, stats_dump)
        finally:
            self._run("destroy", imp_live)
        with connect(self.db_url) as c:
            stats_empty = json.dumps(c.query("SELECT tablename,attname,most_common_vals::text,histogram_bounds::text FROM pg_stats WHERE schemaname='raw'"), ensure_ascii=False)
        self.assertNotIn("박다솜", stats_empty); self.assertNotIn("최라온", stats_empty)

    def test_16_cases_7_8_serve_live_404_nonblocking_perms_and_lost_db(self):
        import http.client, socket, stat as statmod, threading
        from studio import cli as climod
        old_umask = os.umask(0o000)
        try:
            d = self.tmp / "c78"; d.mkdir(); (d / "a.csv").write_text("이름,값\n박다솜,100\n", encoding="utf-8")
            imp_id = json.loads(self._run("intake", str(d), "--json")[1])["import_id"]
            try:
                sha = _sha(d / "a.csv"); blob = self.files_dir / sha[:2] / sha
                self.assertEqual(statmod.S_IMODE(os.stat(self.files_dir).st_mode), 0o700)
                self.assertEqual(statmod.S_IMODE(os.stat(blob.parent).st_mode), 0o700)
                self.assertEqual(statmod.S_IMODE(os.stat(blob).st_mode), 0o600)
                out_html = self.tmp / "c8_look.html"
                self._run("look", imp_id, "--html", str(out_html))
                self.assertEqual(statmod.S_IMODE(os.stat(out_html).st_mode), 0o600)

                srv = climod._make_serve_server("127.0.0.1", 0, imp_id, self.files_dir)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
                idle = None
                try:
                    idle = socket.create_connection(("127.0.0.1", port), timeout=3)
                    c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=3); c1.request("GET", "/"); r1 = c1.getresponse(); b1 = r1.read(); c1.close()
                    self.assertEqual(r1.status, 200); self.assertIn("들어온 자료 확인", b1.decode("utf-8"))
                    self._run("destroy", imp_id); imp_id = None
                    c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=3); c2.request("GET", "/"); r2 = c2.getresponse(); b2 = r2.read(); c2.close()
                    self.assertEqual(r2.status, 404); self.assertEqual(b2, b"")
                finally:
                    if idle: idle.close()
                    srv.shutdown(); srv.server_close()

                srv_none = climod._make_serve_server("127.0.0.1", 0, "00000000-0000-0000-0000-000000000000", self.files_dir)
                p_none = srv_none.server_address[1]
                th2 = threading.Thread(target=srv_none.serve_forever, daemon=True); th2.start()
                try:
                    c3 = http.client.HTTPConnection("127.0.0.1", p_none, timeout=3); c3.request("GET", "/"); r3 = c3.getresponse(); b3 = r3.read(); c3.close()
                    self.assertEqual(r3.status, 404); self.assertEqual(b3, b"")
                finally:
                    srv_none.shutdown(); srv_none.server_close()
            finally:
                if imp_id: self._run("destroy", imp_id)
        finally:
            os.umask(old_umask)

    def test_17_cases_9_10_android_chat_autovacuum_timeout_and_cancel(self):
        # Case 9: Android KakaoTalk export
        d = self.tmp / "c910"; d.mkdir()
        (d / "안드로이드카톡.txt").write_text(
            "2026년 12월 4일 금요일\n2026년 12월 4일 오후 3:11, 박다솜 어머님 : 오늘 피아노 보강 되나요?\n2026년 12월 4일 오후 3:12, 원장 : 네 가능합니다\n",
            encoding="utf-8",
        )
        # Case 10a: autovacuum simulation (concurrent SHARE UPDATE EXCLUSIVE lock on raw.cell)
        with connect(self.db_url) as lock_c, lock_c.tx():
            lock_c.execute("LOCK TABLE raw.cell IN SHARE UPDATE EXCLUSIVE MODE")
            with self._intake(d) as (imp_id, look):
                self.assertEqual(look["files"][0]["kind"], "text")
                self.assertEqual(look["files"][0]["read_status"], "read")
                found = json.loads(self._run("find", imp_id, "보강")[1])
                self.assertTrue(any(e["sheet"] == "text" and "박다솜 어머님" in e["text"] for e in found["hits"]), found)

        # Case 10b: comparison timeout keeps import and emits Korean finding
        d_cmp = self.tmp / "c10_cmp"; d_cmp.mkdir()
        for i in range(20):
            (d_cmp / f"t{i:02d}.csv").write_text("이름,값\n" + "\n".join(f"학생{j:03d},{i+j}" for j in range(100)) + "\n", encoding="utf-8")
        with self._intake(d_cmp) as (imp_t, _):
            with connect(self.db_url) as c, c.tx():
                c.execute("SET LOCAL ROLE studio_intake_writer")
                for i in range(19): c.one("SELECT raw.set_header($1::uuid,$2,$3,$4::jsonb,$5)", [imp_t, f"t{i:02d}.csv", f"t{i:02d}", [1], "tester"])
            with mock.patch.dict(os.environ, {"STUDIO_ANALYZE_TIMEOUT_MS": "1"}):
                self.assertEqual(self._run("header", imp_t, "t19.csv", "t19", "1")[0], 0)
            look_t = json.loads(self._run("look", imp_t, "--json")[1])
            self.assertEqual(look_t["import"]["state"], "open")
            self.assertEqual(len(look_t["files"]), 20)
            self.assertGreater(len(look_t["tables"]), 0)
            self.assertTrue(any("비교" in f["summary"] and ("완료" in f["summary"] or "끝나지" in f["summary"]) for f in look_t["findings"]), look_t["findings"])

        # Case 10c: client exit cancels running server query
        tag = "studio_cancel_probe_7711"
        code = (
            "import os, signal, sys\n"
            "from studio.db import connect\n"
            "signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(143)))\n"
            f"with connect(os.environ['DATABASE_URL']) as c:\n"
            f"    c.query('SELECT pg_sleep(30) /* {tag} */')\n"
        )
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5.0
            seen = False
            while time.monotonic() < deadline:
                with connect(self.db_url) as c:
                    if c.one("SELECT count(*) FROM pg_stat_activity WHERE query LIKE $1 AND pid <> pg_backend_pid()", [f"%{tag}%"])[0] > 0:
                        seen = True; break
                time.sleep(0.05)
            self.assertTrue(seen, "probe query never started")
            p.terminate()
            p.wait(timeout=5)
            with connect(self.db_url) as c:
                left = c.one("SELECT count(*) FROM pg_stat_activity WHERE state='active' AND query LIKE $1 AND pid <> pg_backend_pid()", [f"%{tag}%"])[0]
            self.assertEqual(left, 0)
        finally:
            if p.poll() is None: p.kill(); p.wait()

    def test_18_case_11_korean_reasons_kinds_hidden_sheet_and_export_unknown(self):
        d = self.tmp / "c11"; d.mkdir()
        with zipfile.ZipFile(d / "묶음.zip", "w") as z: z.writestr("a.txt", "x")
        (d / "매크로.xlsm").write_bytes(b"PK\x03\x04fake")
        (d / "깨짐.csv").write_bytes(b"\xff\xfe\x00\x00bad")
        (d / "구형.xls").write_bytes(b"\xd0\xcf\x11\xe0legacy")
        ok_s = '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>금액</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>박다솜</t></is></c><c r="B2"><v>180000</v></c></row></sheetData></worksheet>'
        with zipfile.ZipFile(d / "숨김포함.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
            z.writestr("_rels/.rels", _RELS)
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="보임" sheetId="1" r:id="rId1"/><sheet name="비밀시트" sheetId="2" state="hidden" r:id="rId2"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", ok_s); z.writestr("xl/worksheets/sheet2.xml", ok_s)
        with self._intake(d) as (imp_id, look):
            html_out = render_look_html(look)
            _, txt_out = self._run("look", imp_id)
            self.assertIn("압축", html_out); self.assertIn("매크로", html_out)
            for eng in ("[not_read]", "[empty]", "[contradiction]", "[duplicate_row]", "[similar_row]"):
                self.assertNotIn(eng, html_out); self.assertNotIn(eng, txt_out)
            self.assertIn("읽지 않음", html_out); self.assertIn("읽지 않음", txt_out)
            hid_t = next(t for t in look["tables"] if t["sheet_name"] == "비밀시트")
            vis_t = next(t for t in look["tables"] if t["sheet_name"] == "보임")
            self.assertTrue(hid_t["is_hidden"]); self.assertFalse(vis_t["is_hidden"])
            self.assertRegex(html_out, r"비밀시트.*?숨김")
        exp_bad = self.tmp / "exp_unknown_id"
        self.assertEqual(self._run("export", "00000000-0000-0000-0000-000000000000", str(exp_bad))[0], 1)
        self.assertFalse(exp_bad.exists())
        self.assertEqual(self._run("export", "not-a-uuid", str(exp_bad))[0], 1)
        self.assertFalse(exp_bad.exists())

    def test_19_five_academy_sheets_no_guess_header_decision_and_ask(self):
        d = self.tmp / "acad5"; d.mkdir()
        # 1) lesson-day attendance with 번호,이름,2,4,9,11
        _make_xlsx(d / "01_출석.xlsx", "출석", [
            ["2026년 12월 수업일 출석부", None, None, None, None, None],
            ["번호", "이름", "2", "4", "9", "11"],
            ["1", "나래솔", "○", None, "×", "○"],
            ["2", "다솜", "○", "○", "○", None],
            ["3", "나래솔", "○", "×", "○", "○"],
        ])
        # 2) merged group column 반 over two students
        _make_xlsx(d / "02_반배정.xlsx", "반배정", [
            ["반", "이름", "과목"],
            ["피아노반", "나래솔", "피아노"],
            [None, "다솜", "피아노"],
        ], merges=["A2:A3"])
        # 3) title, then "담당: 원장", then the header
        _make_xlsx(d / "03_수강료.xlsx", "수강료", [
            ["2026년 12월 수강료 명단", None, None],
            ["담당: 원장", None, None],
            ["이름", "과목", "금액"],
            ["나래솔", "피아노", "180000"],
            ["다솜", "미술", "200000"],
        ])
        # 4) a list without a header
        (d / "04_목록.csv").write_text("나래솔,피아노,화목\n다솜,미술,월수\n라온,바이올린,금\n", encoding="utf-8")
        # 5) a header whose word recurs below it
        (d / "05_비고.csv").write_text("구분,이름,비고\n신규,나래솔,비고\n재원,다솜,정상\n", encoding="utf-8")

        students = {"나래솔", "다솜", "라온"}
        with self._intake(d) as (imp_id, look):
            # Before decision: no student name as column name, preview has first 6 rows, "내용이 있는 줄 수", no cross-sheet findings
            for t in look["tables"]:
                self.assertIsNone(t["header_decided_at"])
                self.assertEqual(t["likely_keys"], [])
                for c in t["columns"]:
                    self.assertNotIn(c["name"], students)
                    self.assertEqual(c["name"], c["col"])
            html_pre = render_look_html(look)
            self.assertIn("내용이 있는 줄 수", html_pre)
            self.assertIn("제목줄 미정", html_pre)
            self.assertIn("피아노반 (병합 A2:A3)", html_pre)
            self.assertNotIn("머리글", html_pre)
            self.assertEqual([f for f in look["findings"] if f["kind"] in ("contradiction", "similar_row")], [])

            # find before decision: letter alone, "제목줄 미정"
            find_pre = json.loads(self._run("find", imp_id, "나래솔")[1])
            att_evs = [e for e in find_pre["hits"] if e["file"] == "01_출석.xlsx"]
            self.assertGreaterEqual(len(att_evs), 2)
            self.assertIn("B: 나래솔", att_evs[0]["text"])
            self.assertIn("D: (빈칸)", att_evs[0]["text"])
            self.assertIn("E: ×", att_evs[0]["text"])
            self.assertEqual(att_evs[0]["header"], "제목줄 미정")

            # Decide all five with the right rows
            for fn, sh, spec in [
                ("01_출석.xlsx", "출석", "2"),
                ("02_반배정.xlsx", "반배정", "1"),
                ("03_수강료.xlsx", "수강료", "3"),
                ("04_목록.csv", "04_목록", "none"),
                ("05_비고.csv", "05_비고", "1"),
            ]:
                self.assertEqual(self._run("header", imp_id, fn, sh, spec, "--who", "원장")[0], 0)
            look_post = json.loads(self._run("look", imp_id, "--json")[1])
            by_f = {t["rel_path"]: t for t in look_post["tables"]}
            self.assertEqual(([c["name"] for c in by_f["01_출석.xlsx"]["columns"]], by_f["01_출석.xlsx"]["row_count"]), (["번호", "이름", "2", "4", "9", "11"], 3))
            self.assertEqual(([c["name"] for c in by_f["02_반배정.xlsx"]["columns"]], by_f["02_반배정.xlsx"]["row_count"]), (["반", "이름", "과목"], 2))
            self.assertEqual(([c["name"] for c in by_f["03_수강료.xlsx"]["columns"]], by_f["03_수강료.xlsx"]["row_count"]), (["이름", "과목", "금액"], 2))
            self.assertEqual(([c["name"] for c in by_f["04_목록.csv"]["columns"]], by_f["04_목록.csv"]["row_count"]), (["A", "B", "C"], 3))
            self.assertEqual(([c["name"] for c in by_f["05_비고.csv"]["columns"]], by_f["05_비고.csv"]["row_count"]), (["구분", "이름", "비고"], 2))
            for t in look_post["tables"]:
                self.assertEqual(t["header_decided_by"], "원장")
                self.assertIsNotNone(t["header_decided_at"])
            html_post = render_look_html(look_post)
            self.assertIn("원장", html_post)
            self.assertNotIn("제목줄 미정", html_post)

            # find after decision: letter and name ("E 9: ×"), header shows decided row
            find_post = json.loads(self._run("find", imp_id, "나래솔")[1])
            r3 = next(e for e in find_post["hits"] if e["file"] == "01_출석.xlsx" and e["row"] == 3)
            self.assertIn("B 이름: 나래솔", r3["text"])
            self.assertIn("D 4: (빈칸)", r3["text"])
            self.assertIn("E 9: ×", r3["text"])
            self.assertEqual(r3["header"], "제목줄 2행")

            # Changeable: change 03_수강료.xlsx header to none and back to 3
            self.assertEqual(self._run("header", imp_id, "03_수강료.xlsx", "수강료", "none", "--who", "부원장")[0], 0)
            t3_none = next(t for t in json.loads(self._run("look", imp_id, "--json")[1])["tables"] if t["rel_path"] == "03_수강료.xlsx")
            self.assertEqual((t3_none["row_count"], t3_none["header_decided_by"]), (5, "부원장"))
            self.assertEqual(self._run("header", imp_id, "03_수강료.xlsx", "수강료", "3", "--who", "원장")[0], 0)
            t3_back = next(t for t in json.loads(self._run("look", imp_id, "--json")[1])["tables"] if t["rel_path"] == "03_수강료.xlsx")
            self.assertEqual((t3_back["row_count"], [c["name"] for c in t3_back["columns"]]), (2, ["이름", "과목", "금액"]))

    def test_20_cross_sheet_findings_only_decided_and_same_column_name(self):
        d = self.tmp / "cmp_dec"; d.mkdir()
        (d / "s1.csv").write_text("이름,금액\n나래솔,180000\n다솜,200000\n", encoding="utf-8")
        (d / "s2.csv").write_text("이름,금액\n나래솔,210000\n다솜,200000\n", encoding="utf-8")
        (d / "s3.csv").write_text("이름,수강료\n나래솔,999000\n다솜,200000\n", encoding="utf-8")
        with self._intake(d) as (imp_id, look):
            self.assertEqual([f for f in look["findings"] if f["kind"] in ("contradiction", "similar_row")], [])
            self.assertEqual(self._run("header", imp_id, "s1.csv", "s1", "1")[0], 0)
            l1 = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual([f for f in l1["findings"] if f["kind"] in ("contradiction", "similar_row")], [])
            self.assertEqual(self._run("header", imp_id, "s2.csv", "s2", "1")[0], 0)
            l2 = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertTrue(any(f["kind"] == "contradiction" and f["detail"]["column"] == "금액" for f in l2["findings"]))
            self.assertTrue(any(f["kind"] == "similar_row" for f in l2["findings"]))
            self.assertEqual(self._run("header", imp_id, "s3.csv", "s3", "1")[0], 0)
            l3 = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertFalse(any(f["kind"] == "contradiction" and f["detail"]["column"] == "수강료" for f in l3["findings"]))
            # Changing s2 to none removes cross-sheet contradiction with s1
            self.assertEqual(self._run("header", imp_id, "s2.csv", "s2", "none")[0], 0)
            l4 = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual([f for f in l4["findings"] if f["kind"] == "contradiction"], [])

    def test_21_sighup_kill9_stats0_and_unknown_id_korean_cli(self):
        # 1) SIGHUP during intake rolls back and leaves no reader temp files
        d_hup = self.tmp / "hup21"; d_hup.mkdir()
        (d_hup / "h.csv").write_text("이름,값\n나래솔,1\n", encoding="utf-8")
        rdir = self.files_dir / ".reader_tmp"
        with mock.patch("studio.parse.time.sleep", side_effect=lambda _t: os.kill(os.getpid(), signal.SIGHUP)):
            with self.assertRaises(SystemExit) as se: self._run("intake", str(d_hup), "--json")
            self.assertEqual(se.exception.code, 129)
        self.assertEqual(list(rdir.glob("*.jsonl")) if rdir.exists() else [], [])

        # 2) SET STATISTICS 0: no user value ever enters pg_stats (even while import is alive!)
        d_st = self.tmp / "st21"; d_st.mkdir()
        marker = "통계금지마커_Q8W7E6"
        (d_st / "sec.csv").write_text("이름,메모\n" + "\n".join(f"{marker},{marker}_{i}" for i in range(40)) + "\n", encoding="utf-8")
        with self._intake(d_st) as (imp_id, _):
            with connect(self.db_url) as c:
                for t in ("file", "sheet", "sheet_col", "cell", "look_file", "look_table", "look_finding"):
                    c.execute(f"ANALYZE raw.{t}")
                dump = json.dumps(c.query("SELECT tablename,attname,most_common_vals::text,histogram_bounds::text FROM pg_stats WHERE schemaname='raw'"), ensure_ascii=False)
            self.assertNotIn(marker, dump)

        # 3) kill -9 during reading -> destroy + purge-orphans --yes leaves zero files with marker below STUDIO_FILES or /tmp
        d_k9 = self.tmp / "k9_21"; d_k9.mkdir()
        k9_marker = "강제종료마커_K9Z8Y7"
        (d_k9 / "k9.csv").write_text("이름,값\n" + "".join(f"{k9_marker}_{i},{i}\n" for i in range(500)), encoding="utf-8")
        imp_k9 = json.loads(self._run("intake", str(d_k9), "--json")[1])["import_id"]
        before_tmp = set(Path(tempfile.gettempdir()).iterdir())
        k9_code = (
            "import sys, time\n"
            "from studio import cli, parse\n"
            "orig = parse._child_parse\n"
            "def slow(p, e, s, fp):\n"
            "    orig(p, e, s, fp)\n"
            "    time.sleep(30)\n"
            "parse._child_parse = slow\n"
            f"raise SystemExit(cli.main(['intake', {str(d_k9)!r}, '--json']))\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", k9_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if rdir.exists() and any(p.stat().st_size > 0 for p in rdir.glob("*.jsonl")):
                    break
                time.sleep(0.05)
            self.assertTrue(rdir.exists() and list(rdir.glob("*.jsonl")), "reader file never appeared")
            # Live load's reader file must not be listed by orphans
            self.assertEqual(self._run("orphans", "--json"), (1, ""))
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
            time.sleep(0.1)
        finally:
            if proc.poll() is None: proc.kill(); proc.wait()
        self.assertEqual(self._run("destroy", imp_k9)[0], 0)
        self.assertIn("temp_files", json.loads(self._run("orphans", "--json")[1]))
        for p in set(Path(tempfile.gettempdir()).iterdir()) - before_tmp:
            if p.is_file(): self.assertNotIn(k9_marker.encode(), p.read_bytes(), p)

        # 4) abort, destroy, header with unknown id end with one Korean line and no traceback
        for argv in (
            ["abort", "00000000-0000-0000-0000-000000000000"],
            ["destroy", "00000000-0000-0000-0000-000000000000"],
            ["header", "00000000-0000-0000-0000-000000000000", "a.csv", "a", "1"],
            ["abort", "not-a-uuid"],
            ["destroy", "not-a-uuid"],
            ["header", "not-a-uuid", "a.csv", "a", "1"],
        ):
            r = subprocess.run([sys.executable, "-m", "studio", *argv], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, argv)
            self.assertNotIn("Traceback", r.stderr, argv)
            lines = [ln for ln in r.stderr.splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (argv, r.stderr))
            self.assertRegex(lines[0], r"[가-힣]", (argv, lines))

    def test_22_vacuum_lock_timeout_destroy_and_purge_orphans(self):
        import io
        from contextlib import redirect_stderr
        d = self.tmp / "vac_lock"; d.mkdir()
        (d / "a.csv").write_text("이름,값\n박다솜,100\n", encoding="utf-8")
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        err_d = io.StringIO()
        try:
            with connect(self.db_url) as lock_c, lock_c.tx():
                lock_c.execute("LOCK TABLE raw.cell IN SHARE UPDATE EXCLUSIVE MODE")
                t0 = time.monotonic()
                with redirect_stderr(err_d):
                    rc_d, out_d = self._run("destroy", imp_id)
                elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 15.0)
            self.assertEqual(rc_d, 0)
            rep_d = json.loads(out_d)
            self.assertEqual(rep_d["not_vacuumed"], ["raw.cell"])
            err_lines = [ln for ln in err_d.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(err_lines), 1)
            self.assertIn("raw.cell", err_lines[0])
            self.assertRegex(err_lines[0], r"[가-힣]")
            with connect(self.db_url) as c:
                self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE id=$1", [imp_id])[0], 0)
                self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp_id])[0], 0)
            imp_id = None
        finally:
            if imp_id: self._run("destroy", imp_id)

    def test_23_intake_ready_cases_merged_chat_unpaid_approval_limit_stats_phone_nfc_errors(self):
        import openpyxl  # type: ignore
        import unicodedata
        d = self.tmp / "ready23"; d.mkdir()
        # 1) 7 classes x 10 students merged over class column
        wb_m = openpyxl.Workbook(); ws_m = wb_m.active; ws_m.title = "반명단"
        ws_m.append(["반", "원생"])
        r = 2
        for ci in range(1, 8):
            ws_m.cell(r, 1, f"{ci}반")
            for si in range(1, 11):
                ws_m.cell(r + si - 1, 2, f"해빛_{ci}_{si:02d}")
            ws_m.merge_cells(start_row=r, start_column=1, end_row=r + 9, end_column=1)
            r += 10
        wb_m.save(d / "반배정70.xlsx")

        # 2) phone chat 3-line message with date on line 2 + blank line
        (d / "휴대폰대화.txt").write_text(
            "첫째 줄 인사말입니다\n"
            "2026년 12월 27일 일요일\n"
            "셋째 줄 보강 시간 확인 부탁드립니다\n"
            "\n"
            "2026. 12. 27. 14:30, 은가람 : 네 확인했습니다\n",
            encoding="utf-8",
        )
        # 3) PC chat line whose sender holds brackets
        pc_line = "[[미술] 솔미도 아버지] [오후 1:20] 다음 주 회비 일정 문의합니다"
        (d / "피씨대화.txt").write_text("안내 시작\n" + pc_line + "\n안내 끝\n", encoding="utf-8")

        # 4) two unpaid students among twelve
        unpaid_csv = ["이름,납부상태"] + [
            f"바다솔{i:02d},{'미납' if i in (4, 9) else '완료'}" for i in range(1, 13)
        ]
        (d / "납부현황.csv").write_text("\n".join(unpaid_csv) + "\n", encoding="utf-8")

        # 5) approval box + header in row 8
        wb_a = openpyxl.Workbook(); ws_a = wb_a.active; ws_a.title = "출결"
        for i in range(1, 8):
            ws_a.append([f"결재란{i}", "담당", "원장"])
        ws_a.append(["이름", "연락처", "비고"])
        ws_a.append(["나무결", "01012345678", "정상"])
        wb_a.save(d / "결재양식.xlsx")

        # 6) 600 hits
        (d / "육백줄.csv").write_text("항목,메모\n" + "\n".join(f"반복항목_{i:04d},점검" for i in range(1, 601)) + "\n", encoding="utf-8")

        # 7) phone digit equality (01012345678 vs 1012345678) across sheets
        (d / "연락처_가.csv").write_text("이름,전화\n도담별,01012345678\n", encoding="utf-8")
        (d / "연락처_나.csv").write_text("이름,전화\n도담별,1012345678\n", encoding="utf-8")
        (d / "연락처_다.csv").write_text("이름,전화\n도담별,010-1234-5678\n", encoding="utf-8")

        # 8) multi-sheet workbook hitting reading limit -> zero pg_stats rows in raw
        wb_lim = openpyxl.Workbook()
        for si in range(1, 6):
            ws = wb_lim.active if si == 1 else wb_lim.create_sheet(f"시트{si}")
            if si == 1: ws.title = "시트1"
            for ri in range(1, 100):
                ws.append([f"값_{si}_{ri}", f"내용_{si}_{ri}", ri])
        wb_lim.save(d / "한도초과.xlsx")

        with mock.patch.dict(os.environ, {"STUDIO_MAX_CELLS": "500"}), self._intake(d) as (imp_id, look):
            # Merged 7x10: find "3반" gives exactly 10 rows, filled=1.0, blanks=0; not_fully_read names only cut files
            rf3 = subprocess.run([sys.executable, "-m", "studio", "find", imp_id, "3반"], capture_output=True, text=True)
            self.assertEqual(rf3.returncode, 0)
            f3 = json.loads(rf3.stdout)
            self.assertEqual((f3["matched"], f3["shown"]), (10, 10))
            self.assertEqual([h["row"] for h in f3["hits"]], list(range(22, 32)))
            self.assertTrue(any("3반 (병합 A22:A31)" in h["text"] for h in f3["hits"]))
            cut_files = {f["rel_path"] for f in look["files"] if f["read_status"] != "read"}
            self.assertEqual(cut_files, {"육백줄.csv", "한도초과.xlsx"})
            self.assertEqual({x["file"] for x in f3["not_fully_read"]}, cut_files)
            self.assertEqual(rf3.stderr.strip(), "다 읽지 못한 파일 2개는 찾지 못했을 수 있습니다: 육백줄.csv, 한도초과.xlsx")
            rc_cut_rows = subprocess.run([sys.executable, "-m", "studio", "rows", imp_id, "육백줄.csv", "--from", "1", "--to", "5"], capture_output=True, text=True)
            self.assertEqual(rc_cut_rows.returncode, 0)
            j_cut_rows = json.loads(rc_cut_rows.stdout)
            self.assertNotEqual(j_cut_rows["read_status"], "읽음")
            self.assertIn("일부만 읽음", j_cut_rows["read_status"])
            self.assertEqual(rc_cut_rows.stderr.strip(), f"다 읽지 못한 파일입니다: 육백줄.csv ({j_cut_rows['read_status']})")
            self.assertEqual(self._run("header", imp_id, "반배정70.xlsx", "반명단", "1")[0], 0)
            look_m = json.loads(self._run("look", imp_id, "--json")[1])
            ban_col = next(c for c in next(t for t in look_m["tables"] if t["rel_path"] == "반배정70.xlsx")["columns"] if c["name"] == "반")
            self.assertEqual((ban_col["filled"], ban_col["blanks"]), (1, 0))

            # 3-line phone chat with date on line 2
            r_ph = json.loads(self._run("rows", imp_id, "휴대폰대화.txt")[1])
            self.assertEqual(r_ph["total"], 5)
            self.assertEqual(r_ph["read_status"], "읽음")
            self.assertEqual([x["row"] for x in r_ph["rows"][:3]], [1, 2, 3])
            self.assertEqual(r_ph["rows"][3]["text"], "")
            f_dt = json.loads(self._run("find", imp_id, "2026년 12월 27일 일요일")[1])
            self.assertEqual((f_dt["matched"], f_dt["hits"][0]["row"]), (1, 2))

            # PC chat line with brackets in sender
            f_pc = json.loads(self._run("find", imp_id, pc_line)[1])
            self.assertEqual(f_pc["matched"], 1)
            self.assertEqual(f_pc["hits"][0]["text"], pc_line)

            # 2 unpaid among 12
            f_un = json.loads(self._run("find", imp_id, "미납")[1])
            self.assertEqual(f_un["matched"], 2)
            self.assertEqual(json.loads(self._run("find", imp_id, "미납자")[1])["matched"], 0)

            # Approval box + header in row 8 + NFC/NFD match + refuse row 99
            nfd_file = unicodedata.normalize("NFD", "결재양식.xlsx")
            nfd_sheet = unicodedata.normalize("NFD", "출결")
            r_ap = json.loads(self._run("rows", imp_id, nfd_file, nfd_sheet)[1])
            self.assertEqual(r_ap["rows"][7]["row"], 8)
            self.assertIn("연락처", r_ap["rows"][7]["text"])
            self.assertEqual(self._run("header", imp_id, nfd_file, nfd_sheet, "8")[0], 0)
            r99 = subprocess.run([sys.executable, "-m", "studio", "header", imp_id, "결재양식.xlsx", "출결", "99"], capture_output=True, text=True)
            self.assertEqual(r99.returncode, 1)
            self.assertNotIn("Traceback", r99.stderr)
            self.assertEqual(len([ln for ln in r99.stderr.splitlines() if ln.strip()]), 1)
            self.assertRegex(r99.stderr, r"[가-힣]")

            # Phone digit equality across sheets: no conflict
            for fn in ("연락처_가.csv", "연락처_나.csv", "연락처_다.csv"):
                self.assertEqual(self._run("header", imp_id, fn, Path(fn).stem, "1")[0], 0)
            look_p = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual([f for f in look_p["findings"] if f["kind"] == "contradiction" and f["detail"].get("column") == "전화"], [])

            # No row of pg_stats with schemaname='raw' after workbook hitting reading limit
            with connect(self.db_url) as c:
                cnt_stats = c.one("SELECT count(*) FROM pg_stats WHERE schemaname='raw'")[0]
            self.assertEqual(cnt_stats, 0)

            # Single error handler in main: missing folder, confirm twice, abort after confirm, find/rows bad/unknown id, missing file
            self.assertEqual(self._run("confirm", imp_id)[0], 0)
            for argv in (
                ["intake", str(self.tmp / "does_not_exist")],
                ["confirm", imp_id],
                ["abort", imp_id],
                ["find", "not-a-uuid", "x"],
                ["find", "00000000-0000-0000-0000-000000000000", "x"],
                ["rows", "not-a-uuid", "납부현황.csv"],
                ["rows", "00000000-0000-0000-0000-000000000000", "납부현황.csv"],
                ["rows", imp_id, "missing_file.csv"],
            ):
                res_e = subprocess.run([sys.executable, "-m", "studio", *argv], capture_output=True, text=True)
                self.assertEqual(res_e.returncode, 1, argv)
                self.assertNotIn("Traceback", res_e.stderr, argv)
                lines = [ln for ln in res_e.stderr.splitlines() if ln.strip()]
                self.assertEqual(len(lines), 1, (argv, res_e.stderr))
                self.assertRegex(lines[0], r"[가-힣]", (argv, lines))

        # 600 hits in its own load without STUDIO_MAX_CELLS
        d600 = self.tmp / "ready23_600"; d600.mkdir()
        (d600 / "육백줄.csv").write_text("항목,메모\n" + "\n".join(f"반복항목_{i:04d},점검" for i in range(1, 601)) + "\n", encoding="utf-8")
        with self._intake(d600) as (imp600, _):
            r600 = subprocess.run([sys.executable, "-m", "studio", "find", imp600, "반복항목"], capture_output=True, text=True)
            self.assertEqual(r600.returncode, 0)
            j600 = json.loads(r600.stdout)
            self.assertEqual((j600["matched"], j600["shown"], j600["not_fully_read"]), (600, 500, []))
            self.assertEqual(r600.stderr.strip(), "전체 600건 중 500건만 표시")
            r1000 = subprocess.run([sys.executable, "-m", "studio", "find", imp600, "반복항목", "--limit", "1000"], capture_output=True, text=True)
            self.assertEqual(r1000.returncode, 0)
            j1000 = json.loads(r1000.stdout)
            self.assertEqual((j1000["matched"], j1000["shown"], j1000["not_fully_read"]), (600, 600, []))
            self.assertEqual(r1000.stderr.strip(), "")
            # rows truncation message only when its own limit of 200 cuts the answer
            rs_narrow = subprocess.run([sys.executable, "-m", "studio", "rows", imp600, "육백줄.csv", "--from", "2", "--to", "4"], capture_output=True, text=True)
            self.assertEqual(rs_narrow.returncode, 0)
            self.assertEqual(json.loads(rs_narrow.stdout)["read_status"], "읽음")
            self.assertEqual(rs_narrow.stderr.strip(), "")
            rs_default = subprocess.run([sys.executable, "-m", "studio", "rows", imp600, "육백줄.csv"], capture_output=True, text=True)
            self.assertEqual(rs_default.returncode, 0)
            self.assertEqual(rs_default.stderr.strip(), "전체 601건 중 200건만 표시")

    def test_24_find_exact_cell_match_and_unread_warnings(self):
        import openpyxl  # type: ignore
        d = self.tmp / "exact24"; d.mkdir()
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "수강표"
        ws.append(["반", "이름", "수강료", "비고"])
        ws.append(["3반", "가나", "=300+0", "   "])
        ws.append([None, "다라", 180000, None])
        ws.append([None, "마바", "수강료 면제", None])
        ws.merge_cells("A2:A4")
        wb.save(d / "tuition.xlsx")
        (d / "clip.mp4").write_bytes(b"fake video bytes")
        with self._intake(d) as (imp_id, _):
            self.assertEqual(self._run("header", imp_id, "tuition.xlsx", "수강표", "1")[0], 0)
            rf = subprocess.run([sys.executable, "-m", "studio", "find", imp_id, "수강료"], capture_output=True, text=True)
            self.assertEqual(rf.returncode, 0)
            jf = json.loads(rf.stdout)
            self.assertEqual([h["row"] for h in jf["hits"]], [1, 4])
            self.assertEqual([x["file"] for x in jf["not_fully_read"]], ["clip.mp4"])
            self.assertIn("보관(읽지 않음)", jf["not_fully_read"][0]["status"])
            self.assertEqual(rf.stderr.strip(), "다 읽지 못한 파일 1개는 찾지 못했을 수 있습니다: clip.mp4")
            for q in ("빈칸", "병합", "A2:A4", "3반가나", "가나=300+0", "다라180000"):
                self.assertEqual(json.loads(self._run("find", imp_id, q)[1])["matched"], 0, q)
            fm = json.loads(self._run("find", imp_id, "3반")[1])
            self.assertEqual([h["row"] for h in fm["hits"]], [2, 3, 4])
            self.assertIn("3반 (병합 A2:A4)", fm["hits"][1]["text"])
            ff = json.loads(self._run("find", imp_id, "=300+0")[1])
            self.assertEqual([h["row"] for h in ff["hits"]], [2])
            rv = subprocess.run([sys.executable, "-m", "studio", "rows", imp_id, "clip.mp4"], capture_output=True, text=True)
            self.assertEqual(rv.returncode, 0)
            jv = json.loads(rv.stdout)
            self.assertIn("보관(읽지 않음)", jv["read_status"])
            self.assertEqual(rv.stderr.strip(), f"다 읽지 못한 파일입니다: clip.mp4 ({jv['read_status']})")

    def test_25_ko_builtin_dates_nfc_collisions_csv_sep_list_and_cross_sheet_only(self):
        import unicodedata
        d = self.tmp / "intake_ready25"; d.mkdir()

        # 1) Korean built-in Excel date/time formats via raw XML + styles.xml
        date_ids = [27, 28, 29, 30, 31, 34, 35, 36, *range(50, 59)]
        time_ids = [32, 33]
        xf_ids = [0, 14, 21, 164, *date_ids, *time_ids]
        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="1"><numFmt numFmtId="164" formatCode="0.00"/></numFmts>'
            f'<cellXfs count="{len(xf_ids)}">'
            + "".join(f'<xf numFmtId="{nid}"/>' for nid in xf_ids)
            + '</cellXfs></styleSheet>'
        )
        sidx = {nid: i for i, nid in enumerate(xf_ids)}
        rows_xml = [f'<row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="B1" t="inlineStr"><is><t>v</t></is></c></row>']
        rn = 2
        for label, nid, serial in [
            ("plain", 0, "46384"),
            ("id14", 14, "46384"),
            ("id21", 21, "0.6875"),
            ("id164", 164, "46384"),
            *[(f"id{nid}", nid, "46384") for nid in date_ids],
            *[(f"id{nid}", nid, "0.6875") for nid in time_ids],
            ("zero30", 30, "0"),
            ("neg30", 30, "-5"),
            ("big30", 30, "20260302"),
        ]:
            rows_xml.append(
                f'<row r="{rn}"><c r="A{rn}" t="inlineStr"><is><t>{label}</t></is></c>'
                f'<c r="B{rn}" s="{sidx[nid]}"><v>{serial}</v></c></row>'
            )
            rn += 1
        _make_raw_xlsx(
            d / "ko_dates.xlsx",
            [("날짜", f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(rows_xml)}</sheetData></worksheet>')],
            extra={"xl/styles.xml": styles_xml},
        )
        # Workbook that explicitly overrides id 30 with numeric format "0"
        _make_raw_xlsx(
            d / "ko_override.xlsx",
            [("S", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" s="1"><v>46384</v></c></row></sheetData></worksheet>')],
            extra={"xl/styles.xml": '<?xml version="1.0"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="1"><numFmt numFmtId="30" formatCode="0"/></numFmts><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="30"/></cellXfs></styleSheet>'},
        )

        # 2) NFC and NFD filenames with different content + unique NFD filename
        nfc_f = unicodedata.normalize("NFC", "회비.csv")
        nfd_f = unicodedata.normalize("NFD", "회비.csv")
        mixed_f = unicodedata.normalize("NFC", "회") + unicodedata.normalize("NFD", "비") + ".csv"
        (d / nfc_f).write_text("이름,금액\n엔에프씨,10000\n", encoding="utf-8")
        (d / nfd_f).write_text("이름,금액\n엔에프디,20000\n", encoding="utf-8")
        (d / unicodedata.normalize("NFD", "단독명단.csv")).write_text("이름,금액\n단독,30000\n", encoding="utf-8")

        # 3) CSV separators
        (d / "tab.csv").write_text("이름\t금액\t상태\n가나다\t185,000\t미납\n라마바\t185,000\t완납\n", encoding="utf-8")
        (d / "semi.csv").write_text("이름;금액;상태\n가나다;185,000;미납\n라마바;185,000;완납\n", encoding="utf-8")
        (d / "comma_q.csv").write_text('이름,금액,상태\n가나다,"185,000",미납\n', encoding="utf-8")
        (d / "comma_mix.csv").write_text("이름,메모\n가나다,a\tb\n라마바,c;d\n", encoding="utf-8")

        # 4) Same-sheet differing values (must NOT produce contradiction by itself)
        (d / "one_sheet.csv").write_text("이름,수강료\n같은애,100\n같은애,200\n", encoding="utf-8")

        with self._intake(d, "--sep", "tab.csv=tab", "--sep", "semi.csv=semicolon", "--sep", "comma_mix.csv=comma") as (imp_id, look):
            # 1) Korean built-in dates/times
            with connect(self.db_url) as c:
                vals = dict(c.query(
                    "SELECT a.raw_value, b.raw_value FROM raw.cell a JOIN raw.cell b ON b.sheet_id=a.sheet_id AND b.row_num=a.row_num AND b.col_num=2 "
                    "JOIN raw.sheet s ON s.id=a.sheet_id JOIN raw.file f ON f.id=s.file_id "
                    "WHERE a.import_id=$1 AND f.rel_path='ko_dates.xlsx' AND a.col_num=1 AND a.row_num>1",
                    [imp_id],
                ))
                ov_val = c.one(
                    "SELECT c.raw_value FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id "
                    "WHERE c.import_id=$1 AND f.rel_path='ko_override.xlsx' AND c.col_ref='A1'",
                    [imp_id],
                )[0]
            self.assertEqual(vals["plain"], "46384")
            self.assertEqual(vals["id14"], "2026-12-28")
            self.assertEqual(vals["id164"], "46384")
            self.assertEqual((vals["zero30"], vals["neg30"], vals["big30"]), ("0", "-5", "20260302"))
            for nid in date_ids:
                self.assertEqual(vals[f"id{nid}"], "2026-12-28", f"numFmtId={nid}")
            self.assertTrue(vals["id21"].startswith("16:30"), vals["id21"])
            for nid in time_ids:
                self.assertEqual(vals[f"id{nid}"], vals["id21"], f"numFmtId={nid}")
            self.assertEqual(ov_val, "46384")

            # 2) NFC/NFD collisions
            fnums = {f["rel_path"]: f["num"] for f in look["files"]}
            self.assertEqual(sorted(fnums.values()), list(range(1, len(look["files"]) + 1)))
            html_out = render_look_html(look)
            self.assertIn("이름이 같은 파일이 또 있음", html_out)
            self.assertIn("엔에프씨", self._run("rows", imp_id, nfc_f)[1])
            self.assertIn("엔에프디", self._run("rows", imp_id, nfd_f)[1])
            self.assertIn("엔에프씨", self._run("rows", imp_id, f"#{fnums[nfc_f]}")[1])
            self.assertIn("엔에프디", self._run("rows", imp_id, f"#{fnums[nfd_f]}")[1])
            self.assertIn("단독", self._run("rows", imp_id, unicodedata.normalize("NFC", "단독명단.csv"))[1])
            r_amb = subprocess.run([sys.executable, "-m", "studio", "rows", imp_id, mixed_f], capture_output=True, text=True)
            self.assertEqual(r_amb.returncode, 1)
            self.assertIn("2", r_amb.stderr)
            self.assertNotIn("Traceback", r_amb.stderr)
            # header on NFC file leaves NFD file undecided
            self.assertEqual(self._run("header", imp_id, nfc_f, unicodedata.normalize("NFC", "회비"), "1")[0], 0)
            look_h = json.loads(self._run("look", imp_id, "--json")[1])
            t_nfc = next(t for t in look_h["tables"] if t["rel_path"] == nfc_f)
            t_nfd = next(t for t in look_h["tables"] if t["rel_path"] == nfd_f)
            self.assertIsNotNone(t_nfc["header_decided_at"])
            self.assertIsNone(t_nfd["header_decided_at"])
            # header by number reaches NFD file
            self.assertEqual(self._run("header", imp_id, f"#{fnums[nfd_f]}", unicodedata.normalize("NFD", "회비"), "1")[0], 0)
            look_h2 = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertIsNotNone(next(t for t in look_h2["tables"] if t["rel_path"] == nfd_f)["header_decided_at"])

            # 3) CSV separators
            f185 = json.loads(self._run("find", imp_id, "185,000")[1])
            tab_hits = [h for h in f185["hits"] if h["file"] == "tab.csv"]
            semi_hits = [h for h in f185["hits"] if h["file"] == "semi.csv"]
            self.assertEqual(len(tab_hits), 2)
            self.assertEqual(len(semi_hits), 2)
            for h in f185["hits"]:
                self.assertEqual(h["file_num"], fnums[h["file"]])
            r_tab = json.loads(self._run("rows", imp_id, "tab.csv")[1])
            r_semi = json.loads(self._run("rows", imp_id, "semi.csv")[1])
            r_cq = json.loads(self._run("rows", imp_id, "comma_q.csv")[1])
            r_cm = json.loads(self._run("rows", imp_id, "comma_mix.csv")[1])
            self.assertEqual(r_tab.get("separator"), "구분: 탭")
            self.assertEqual(r_semi.get("separator"), "구분: 쌍반점")
            self.assertNotIn("separator", r_cq)
            self.assertNotIn("separator", r_cm)
            self.assertIn("구분: 탭", html_out)
            self.assertIn("구분: 쌍반점", html_out)

            # 4) studio list (newest first)
            d2 = self.tmp / "intake_ready25_2"; d2.mkdir()
            (d2 / "extra.csv").write_text("이름,수강료\n같은애,300\n", encoding="utf-8")
            with self._intake(d2) as (imp_id2, _):
                lst = json.loads(self._run("list", "--json")[1])
                ids = [x["id"] for x in lst]
                self.assertLess(ids.index(imp_id2), ids.index(imp_id))
                txt_lst = self._run("list")[1]
                self.assertIn(imp_id2, txt_lst)
                self.assertIn(imp_id, txt_lst)

            # 5) Conflicts only between two different sheets
            self.assertEqual(self._run("header", imp_id, "one_sheet.csv", "one_sheet", "1")[0], 0)
            l_one = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual([f for f in l_one["findings"] if f["kind"] == "contradiction" and f["detail"].get("column") == "수강료"], [])
            # Duplicate sheet with same key & different value in same import -> cross-sheet contradiction
            # (Already tested in test_20; here check one_sheet alone produced 0)

    def test_26_find_matches_reference_on_mixed_import(self):
        from studio.look import find_text
        d = self.tmp / "find_ref_26"; d.mkdir()
        _make_xlsx(d / "01_merged.xlsx", "명단", [
            ["반", "이름", "금액", "메모", "빈열"],
            ["3반", "가나다", ("F", "100+200", "300"), "   ", None],
            [None, "라마바", ("F", "1+2", None), "공통 메모", None],
            [None, "사아자", "185,000", None, None],
            ["4반", "가나다", "0", "종료", None],
        ], merges=["A2:A4"])
        (d / "02_rows.csv").write_text("이름,메모\n가나다,공통\n차카타,테스트\n", encoding="utf-8")
        (d / "03_notes.txt").write_text("첫 줄 가나다\n둘째 줄 공통\n셋째 줄 빈칸\n", encoding="utf-8")
        (d / "04_undec.csv").write_text("이름;금액\n가나다;185,000\n", encoding="utf-8")
        (d / "05_skip.bin").write_bytes(b"\x00\x01")
        with self._intake(d) as (imp_id, _):
            self.assertEqual(self._run("header", imp_id, "01_merged.xlsx", "명단", "1")[0], 0)
            with connect(self.db_url) as c:
                for q in ("3반", "가나다", "공통", "=100+200", "=1+2", "185,000", "300", "빈칸", "병합", "없음XYZ"):
                    for lim in (0, 1, 2, 500):
                        with self.subTest(q=q, limit=lim):
                            self.assertEqual(find_text(c, imp_id, q, lim), _ref_find_text(c, imp_id, q, lim))
    def test_27_find_lists_files_by_name(self):
        d = self.tmp / "names27"; (d / "2026 발표회").mkdir(parents=True)
        _make_jpeg(d / "2026 발표회" / "가나다 독주.jpg")
        (d / "가나다_원서.hwp").write_bytes(b"\x00hwp")
        (d / "100%_명단.xls").write_bytes(b"\x00xls")
        (d / "100AB명단.xls").write_bytes(b"\x00xls2")
        (d / "메모.txt").write_text("첫 줄\n", encoding="utf-8")
        for i in range(101): (d / f"연습{i:03d}.bin").write_bytes(b"\x00" + str(i).encode())
        with self._intake(d) as (imp_id, _):
            def find(q):
                rc, out = self._run("find", imp_id, q); self.assertEqual(rc, 0, q); return json.loads(out)
            res = find("가 나 다")
            self.assertEqual((res["matched"], res["files_matched"]), (0, 2))
            self.assertEqual(sorted(f["file"] for f in res["files"]), ["2026 발표회/가나다 독주.jpg", "가나다_원서.hwp"])
            self.assertTrue(all(f["file_num"] >= 1 and f["read_status"] != "읽음" for f in res["files"]), res)
            self.assertEqual([f["file"] for f in find(unicodedata.normalize("NFD", "발표회/가나다"))["files"]], ["2026 발표회/가나다 독주.jpg"])
            for q in ("100%", "%_명"):
                self.assertEqual([f["file"] for f in find(q)["files"]], ["100%_명단.xls"], q)
            many = find("연습")
            self.assertEqual((many["files_matched"], len(many["files"])), (101, 100))
            none = find("없음XYZ")
            self.assertEqual((none["files_matched"], none["files"]), (0, []))

    def test_raw_ownership_non_superuser_views_temp_host_login_and_set_local_role(self):
        # Verify 001b_roles_and_ownership.sql (R4, M-07, A-09, R2-01) end-to-end.
        with connect(self.db_url) as c:
            # 1. Roles exist with exact least-privilege attributes.
            roles = {
                r[0]: r[1:]
                for r in c.query(
                    "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, rolbypassrls "
                    "FROM pg_roles "
                    "WHERE rolname IN ('studio_app_owner','studio_app','studio_app_host','studio_intake_writer','studio_raw_reader','studio_look_reader')"
                )
            }
            self.assertEqual(roles["studio_app_owner"], (False, False, False, False, False, False, False))
            self.assertEqual(roles["studio_app"], (True, False, False, False, False, False, False))
            self.assertEqual(roles["studio_app_host"], (True, False, False, False, False, False, False))
            for rname in ("studio_intake_writer", "studio_raw_reader", "studio_look_reader"):
                self.assertEqual(roles[rname], (False, False, False, False, False, False, False), rname)

            # 2. Zero superuser-owned objects in schema raw (schema, tables, all 5 views, sequences, all functions).
            super_objs = c.query(
                "SELECT 'schema', n.nspname, r.rolname FROM pg_namespace n JOIN pg_roles r ON r.oid=n.nspowner WHERE n.nspname='raw' AND r.rolsuper "
                "UNION ALL "
                "SELECT c.relkind::text, c.relname, r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner "
                "WHERE n.nspname='raw' AND c.relkind IN ('r','p','v','m','S') AND r.rolsuper "
                "UNION ALL "
                "SELECT CASE WHEN p.prosecdef THEN 'secdef' ELSE 'func' END, p.proname, r.rolname "
                "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_roles r ON r.oid=p.proowner "
                "WHERE n.nspname='raw' AND r.rolsuper"
            )
            self.assertEqual(super_objs, [])

            # All 5 raw views and all 15+ SECURITY DEFINER functions belong to studio_app_owner.
            view_owners = dict(c.query("SELECT viewname, viewowner FROM pg_views WHERE schemaname='raw'"))
            want_views = {"v_look_imports", "v_committed_imports", "v_look_files", "v_look_tables", "v_look_findings"}
            self.assertEqual(set(view_owners.keys()), want_views)
            self.assertTrue(all(owner == "studio_app_owner" for owner in view_owners.values()), view_owners)

            secdef_funcs = c.query(
                "SELECT p.proname, r.rolname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_roles r ON r.oid=p.proowner "
                "WHERE n.nspname='raw' AND p.prosecdef"
            )
            self.assertGreaterEqual(len(secdef_funcs), 15)
            self.assertTrue(all(owner == "studio_app_owner" for _, owner in secdef_funcs), secdef_funcs)

            # 3. Database TEMP grant (A-09) and role memberships (M-07) and PUBLIC revocations.
            self.assertTrue(c.one("SELECT has_database_privilege('studio_app_owner', current_database(), 'TEMP')")[0])
            self.assertFalse(c.one("SELECT has_database_privilege('studio_app', current_database(), 'TEMP')")[0])
            self.assertFalse(c.one("SELECT has_database_privilege('studio_app_host', current_database(), 'TEMP')")[0])
            self.assertFalse(c.one("SELECT has_database_privilege('public', current_database(), 'TEMP')")[0])
            for rname in ("studio_intake_writer", "studio_raw_reader", "studio_look_reader"):
                self.assertTrue(c.one("SELECT pg_has_role('studio_app', $1, 'MEMBER')", [rname])[0], rname)
                self.assertFalse(c.one("SELECT pg_has_role('studio_app_host', $1, 'MEMBER')", [rname])[0], rname)

            # 4. Run full studio_app lifecycle under SET SESSION AUTHORIZATION studio_app:
            #    - direct raw access & direct CREATE TEMP TABLE fail (NOINHERIT + REVOKE TEMP)
            #    - SET LOCAL ROLE studio_intake_writer + analyze_import + recompare_import (CREATE TEMP TABLE) pass!
            imp_id = None
            try:
                c.execute("SET SESSION AUTHORIZATION studio_app")
                with c.tx():
                    with self.assertRaises(PGError) as e:
                        c.execute("SELECT * FROM raw.import LIMIT 1")
                    self.assertEqual(e.exception.code, "42501")
                with c.tx():
                    with self.assertRaises(PGError) as e:
                        c.execute("CREATE TEMP TABLE _blocked_temp(x int) ON COMMIT DROP")
                    self.assertEqual(e.exception.code, "42501")

                with c.tx():
                    c.execute("SET LOCAL ROLE studio_intake_writer")
                    imp_id = c.one("SELECT raw.open_import('role_test', 'tester', 'r4_check')::text")[0]
                    f1 = c.one("SELECT raw.add_file($1::uuid,'a.csv','1111',10,'spreadsheet','read',now(),NULL,'absent',NULL,'{}'::jsonb)", [imp_id])[0]
                    f2 = c.one("SELECT raw.add_file($1::uuid,'b.csv','2222',10,'spreadsheet','read',now(),NULL,'absent',NULL,'{}'::jsonb)", [imp_id])[0]
                    s1 = c.one("SELECT raw.add_sheet($1::uuid,$2::bigint,1,'a',0,'[]'::jsonb,false,false)", [imp_id, f1])[0]
                    s2 = c.one("SELECT raw.add_sheet($1::uuid,$2::bigint,1,'b',0,'[]'::jsonb,false,false)", [imp_id, f2])[0]
                    cells1 = [
                        {"r": 1, "c": 1, "ref": "A1", "v": "이름", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 1, "c": 2, "ref": "B1", "v": "금액", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 2, "c": 1, "ref": "A2", "v": "별솔", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 2, "c": 2, "ref": "B2", "v": "100000", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 3, "c": 1, "ref": "A3", "v": "다솜", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 3, "c": 2, "ref": "B3", "v": "200000", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                    ]
                    cells2 = [
                        {"r": 1, "c": 1, "ref": "A1", "v": "이름", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 1, "c": 2, "ref": "B1", "v": "금액", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 2, "c": 1, "ref": "A2", "v": "별솔", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 2, "c": 2, "ref": "B2", "v": "150000", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 3, "c": 1, "ref": "A3", "v": "다솜", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"r": 3, "c": 2, "ref": "B3", "v": "200000", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                    ]
                    c.execute("SELECT raw.add_cells($1::uuid,$2::bigint,$3::jsonb)", [imp_id, s1, cells1])
                    c.execute("SELECT raw.add_cells($1::uuid,$2::bigint,$3::jsonb)", [imp_id, s2, cells2])
                    c.execute("SELECT raw.analyze_import($1::uuid)", [imp_id])
                    c.one("SELECT raw.set_header($1::uuid,'a.csv','a',$2::jsonb,'tester')", [imp_id, [1]])
                    c.one("SELECT raw.set_header($1::uuid,'b.csv','b',$2::jsonb,'tester')", [imp_id, [1]])
                    # Exercises CREATE TEMP TABLE _mv/_kr/_kd as SECURITY DEFINER studio_app_owner (A-09).
                    c.execute("SELECT raw.recompare_import($1::uuid,NULL)", [imp_id])

                with c.tx():
                    c.execute("SET LOCAL ROLE studio_look_reader")
                    f_cnt = c.one("SELECT count(*) FROM raw.v_look_findings WHERE import_id=$1::uuid AND kind='contradiction'", [imp_id])[0]
                    self.assertGreaterEqual(f_cnt, 1)
                with c.tx():
                    c.execute("SET LOCAL ROLE studio_raw_reader")
                    self.assertEqual(c.one("SELECT count(*) FROM raw.v_look_files WHERE import_id=$1::uuid", [imp_id])[0], 2)

                # 5. studio_app_host is non-superuser and cannot access raw or assume raw roles (R2-01).
                c.execute("RESET SESSION AUTHORIZATION")
                c.execute("SET SESSION AUTHORIZATION studio_app_host")
                with c.tx():
                    with self.assertRaises(PGError) as e:
                        c.execute("SET LOCAL ROLE studio_intake_writer")
                    self.assertEqual(e.exception.code, "42501")
                with c.tx():
                    with self.assertRaises(PGError) as e:
                        c.execute("SELECT count(*) FROM raw.import")
                    self.assertEqual(e.exception.code, "42501")
                with c.tx():
                    with self.assertRaises(PGError) as e:
                        c.execute("CREATE TEMP TABLE _host_blocked(x int) ON COMMIT DROP")
                    self.assertEqual(e.exception.code, "42501")
            finally:
                c.execute("RESET SESSION AUTHORIZATION")
                if imp_id:
                    with c.tx():
                        c.execute("SET LOCAL ROLE studio_intake_writer")
                        c.execute("SELECT raw.destroy_import($1::uuid)", [imp_id])
if __name__ == "__main__": unittest.main()
