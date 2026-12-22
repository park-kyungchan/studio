import hashlib, json, os, shutil, signal, struct, subprocess, sys, tempfile, threading, time, unittest, zipfile
from collections import namedtuple
from pathlib import Path
from unittest import mock
from studio.cli import init_schema, main as cli_main
from studio.db import PGError, connect
from studio.look import render_look_html
from studio.parse import walk_safe_folder

_CT = '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'
_RELS = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
_col = lambda n: ("" if n <= 0 else _col((n - 1) // 26) + chr(65 + (n - 1) % 26))
_sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()

def _make_xlsx(path: Path, sheet_name: str, rows: list[list], merges: list[str] = (), xxe: bool = False):
    rx = []
    for ri, row in enumerate(rows, 1):
        cs = []
        for ci, v in enumerate(row, 1):
            if v is None: continue
            ref = f"{_col(ci)}{ri}"
            if isinstance(v, tuple) and v[0] == "F":
                f_txt, cached = v[1], v[2]
                vtag = "" if cached is None else f"<v>{cached}</v>"
                cs.append(f'<c r="{ref}"><f>{f_txt}</f>{vtag}</c>')
            elif isinstance(v, str) and v.startswith("="):
                cs.append(f'<c r="{ref}"><f>{v[1:]}</f><v>0</v></c>')
            else:
                esc = str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                cs.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
        rx.append(f'<row r="{ri}">{"".join(cs)}</row>')
    mg = f'<mergeCells count="{len(merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in merges) + "</mergeCells>" if merges else ""
    doc = '<!DOCTYPE foo [<!ENTITY xxe "bad">]>' if xxe else ""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CT); z.writestr("_rels/.rels", _RELS)
        z.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8"?>{doc}<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(rx)}</sheetData>{mg}</worksheet>')

def _make_jpeg(path: Path, gps: bool = False, orig_dt: bytes | None = None, mod_dt: bytes = b"2026:03:02 10:15:00\x00"):
    if orig_dt is None:
        es = [struct.pack("<HHII", 0x0132, 2, len(mod_dt), 38)] + ([struct.pack("<HHII", 0x8825, 4, 1, 58)] if gps else [])
        ifd = struct.pack("<H", len(es)) + b"".join(es) + struct.pack("<I", 0)
        tiff = b"II" + struct.pack("<HI", 42, 8) + ifd + b"\x00" * (38 - 8 - len(ifd)) + mod_dt + (b"37.5123,127.0456\x00\x00" if gps else b"")
    else:
        # IFD0 at 8: 0x0132 (mod_dt at 64), 0x8769 (Exif sub-IFD at 96), optional 0x8825 (GPS at 140)
        es = [struct.pack("<HHII", 0x0132, 2, len(mod_dt), 64), struct.pack("<HHII", 0x8769, 4, 1, 96)] + ([struct.pack("<HHII", 0x8825, 4, 1, 140)] if gps else [])
        ifd0 = struct.pack("<H", len(es)) + b"".join(es) + struct.pack("<I", 0)
        exif_ifd = struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(orig_dt), 116) + struct.pack("<I", 0)
        buf = bytearray(b"II" + struct.pack("<HI", 42, 8) + ifd0)
        buf.extend(b"\x00" * (64 - len(buf)) + mod_dt)
        buf.extend(b"\x00" * (96 - len(buf)) + exif_ifd)
        buf.extend(b"\x00" * (116 - len(buf)) + orig_dt)
        if gps: buf.extend(b"\x00" * (140 - len(buf)) + b"37.5123,127.0456\x00\x00")
        tiff = bytes(buf)
    app1 = b"Exif\x00\x00" + tiff
    path.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")

class StudioIntakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_url, cls.tmp = os.environ["DATABASE_URL"], Path(tempfile.mkdtemp(prefix="studio_t2_"))
        cls.files_dir = cls.tmp / "blobs"; os.environ["STUDIO_FILES"] = str(cls.files_dir)
        with connect(cls.db_url) as c: init_schema(c)

    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, *args):
        out = tempfile.NamedTemporaryFile("w+", delete=False); out.close(); old = sys.stdout
        try:
            with open(out.name, "w", encoding="utf-8") as f: sys.stdout = f; rc = cli_main(list(args))
            return rc, Path(out.name).read_text(encoding="utf-8")
        finally: sys.stdout = old; os.unlink(out.name)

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

        rc, out = self._run("intake", str(d), "--json"); self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual([t["sheet_name"] for t in look["tables"]], ["1월", "2월"])
            unread_finds = [f["summary"] for f in look["findings"] if f["kind"] == "not_read"]
            self.assertTrue(any("chartsheet:차트1" in s and "macro:vbaProject" in s for s in unread_finds))
            with connect(self.db_url) as c:
                cells = {(r[0], r[1]): (r[2], r[3], r[4]) for r in c.query("SELECT s.sheet_name,c.col_ref,c.raw_value,c.formula,c.is_formula FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id WHERE c.import_id=$1", [imp_id])}
            self.assertEqual(cells[("1월", "C2")], ("200", "=B2*2", True))
            self.assertEqual(cells[("1월", "C3")], ("400", "=B3*2", True))
            self.assertEqual(cells[("1월", "D2")], ("=B2+1", "=B2+1", True))
            self.assertEqual(cells[("2월", "B2")], ("300", "=300+0", True))
            self.assertEqual(cells[("2월", "C2")], ("휴원", None, False))
            self.assertEqual(cells[("2월", "C3")], ("복귀", None, False))
            ask = json.loads(self._run("ask", imp_id, "휴원 300")[1])
            self.assertTrue(any(e["sheet"] == "2월" and "휴원" in e["text"] and "300 (=300+0)" in e["text"] for e in ask["evidence"]))
        finally: self._run("destroy", imp_id)

    def test_03_merged_cells_two_header_rows_cp949_leading_zeros_and_odd_files(self):
        d = self.tmp / "hdrs"; d.mkdir()
        (d / "same_col.csv").write_text("이름,금액,금액\n가,100,5\n가,200,5\n나,300,5\n", encoding="utf-8")
        _make_xlsx(d / "two_hdr.xlsx", "출석표", [
            ["이름", "3월", None, "4월", None], [None, "출석", "금액", "출석", "금액"],
            ["가", "1회", "100", "1회", "100"], ["가", "9회", "200", "1회", "100"], ["나", "2회", "150", "2회", "150"],
        ], merges=["A1:A2", "B1:C1", "D1:E1"])
        (d / "cp949_lead.csv").write_bytes("이름,연락처\r\n다라,01000000009\r\n마바,01000000010\r\n".encode("cp949"))
        (d / "bad_utf8.csv").write_bytes("이름,값\n가,1\n".encode("utf-8") + b"\xff\n")
        (d / "utf16_nobom.csv").write_bytes("이름,값\n가,10\n".encode("utf-16-le"))
        with zipfile.ZipFile(d / "fake.xlsx", "w") as z: z.writestr("hello.txt", "not xlsx")
        (d / "huge_field.csv").write_text("k,v\n1," + ("A" * 140_000) + "\n", encoding="utf-8")

        rc, out = self._run("intake", str(d), "--json"); self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            by_f = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_f["cp949_lead.csv"]["read_status"], "read")
            for bad in ("bad_utf8.csv", "utf16_nobom.csv", "fake.xlsx", "huge_field.csv"):
                self.assertEqual(by_f[bad]["read_status"], "kept, not read", bad)
            self.assertEqual([f for f in look["findings"] if f["kind"] == "duplicate_row"], [])
            xt = next(t for t in look["tables"] if t["rel_path"] == "two_hdr.xlsx")
            self.assertEqual([c["name"] for c in xt["columns"]], ["이름", "3월 / 출석", "3월 / 금액", "4월 / 출석", "4월 / 금액"])
            contras = [f for f in look["findings"] if f["kind"] == "contradiction"]
            self.assertTrue(any(f["detail"]["left"]["file"] == "same_col.csv" and f["detail"]["left"]["value"] == "100" and f["detail"]["right"]["value"] == "200" for f in contras))
            self.assertTrue(any(f["detail"]["left"]["file"] == "two_hdr.xlsx" and f["detail"]["left"]["value"] == "100" and f["detail"]["right"]["value"] == "200" for f in contras))
            with connect(self.db_url) as c:
                self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND raw_value='01000000009'", [imp_id])[0], 1)
        finally: self._run("destroy", imp_id)

    def test_04_bombs_30_full_sheets_streaming_and_free_disk_refusal(self):
        d = self.tmp / "bombs"; d.mkdir()
        (d / "ok.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8")
        # 1. Zip bomb (60 MB uncompressed) and XXE
        with zipfile.ZipFile(d / "zip_bomb.xlsx", "w", zipfile.ZIP_DEFLATED) as z: z.writestr("xl/worksheets/sheet1.xml", "A" * (60 * 1024 * 1024))
        _make_xlsx(d / "xxe.xlsx", "s1", [["a", "b"]], xxe=True)
        # 2. Shared-formula bomb (~1 MB formula x 1000 followers -> hits child RLIMIT_AS 600MB)
        big_f = '"' + ("A" * (1024 * 1024)) + '"&amp;A1'
        sf_rows = '<row r="1"><c r="A1"><v>1</v></c><c r="B1"><f t="shared" ref="B1:B1000" si="0">' + big_f + '</f><v>1</v></c></row>' + "".join(f'<row r="{i}"><c r="B{i}"><f t="shared" si="0"/><v>{i}</v></c></row>' for i in range(2, 1001))
        with zipfile.ZipFile(d / "sf_bomb.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CT); z.writestr("_rels/.rels", _RELS)
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="s1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{sf_rows}</sheetData></worksheet>')
        # 3. Huge merge bomb (A1:XFD1048576 -> hits child RLIMIT_AS/timeout)
        _make_xlsx(d / "huge_merge.xlsx", "s1", [["k", "v"], ["a", "1"]], merges=["A1:XFD1048576"])
        # 4. 30 full sheets (30 sheets x 120 rows x 4 cols = 14,400 cells, tested with STUDIO_MAX_CELLS=2000 -> read up to row n)
        with zipfile.ZipFile(d / "thirty_sheets.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            ov = "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, 31))
            z.writestr("[Content_Types].xml", f'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>{ov}</Types>')
            z.writestr("_rels/.rels", _RELS)
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + "".join(f'<sheet name="S{i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, 31)) + '</sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, 31)) + '</Relationships>')
            rx = '<row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="B1" t="inlineStr"><is><t>v1</t></is></c><c r="C1" t="inlineStr"><is><t>v2</t></is></c><c r="D1" t="inlineStr"><is><t>v3</t></is></c></row>' + "".join(f'<row r="{r}"><c r="A{r}"><v>{r}</v></c><c r="B{r}"><v>{r}</v></c><c r="C{r}"><v>{r}</v></c><c r="D{r}"><v>{r}</v></c></row>' for r in range(2, 121))
            for i in range(1, 31): z.writestr(f"xl/worksheets/sheet{i}.xml", f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rx}</sheetData></worksheet>')
        # 5. Large binary file kept by streaming (no per-file size rejection)
        big_bin = d / "large_stream.bin"; big_bin.write_bytes(b"Z" * (2 * 1024 * 1024))

        # Free disk refusal: folder > half of free disk refuses to start before writing anything
        Usage = namedtuple("usage", ["total", "used", "free"])
        with mock.patch("studio.cli.shutil.disk_usage", return_value=Usage(10_000_000, 9_000_000, 1_000_000)):
            with self.assertRaises(ValueError): self._run("intake", str(d), "--json")
        self.assertFalse((self.files_dir / _sha(big_bin)[:2] / _sha(big_bin)).exists())

        os.environ["STUDIO_CHILD_TIMEOUT"], os.environ["STUDIO_MAX_CELLS"] = "6", "2000"
        try: rc, out = self._run("intake", str(d), "--json")
        finally: os.environ.pop("STUDIO_CHILD_TIMEOUT", None); os.environ.pop("STUDIO_MAX_CELLS", None)
        self.assertEqual(rc, 0); imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            by_f = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_f["ok.csv"]["read_status"], "read")
            self.assertEqual(by_f["zip_bomb.xlsx"]["read_status"], "kept, not read")
            self.assertEqual(by_f["xxe.xlsx"]["read_status"], "kept, not read")
            self.assertTrue(by_f["sf_bomb.xlsx"]["read_status"] == "kept, not read" or by_f["sf_bomb.xlsx"]["read_status"].startswith("read up to row "))
            self.assertTrue(by_f["huge_merge.xlsx"]["read_status"] == "kept, not read" or by_f["huge_merge.xlsx"]["read_status"].startswith("read up to row "))
            self.assertTrue(by_f["thirty_sheets.xlsx"]["read_status"].startswith("read up to row "))
            self.assertEqual(by_f["large_stream.bin"]["read_status"], "kept, not read")
            self.assertEqual(by_f["large_stream.bin"]["sha256"], _sha(big_bin))
            self.assertTrue(any(t["rel_path"] == "thirty_sheets.xlsx" and t["truncated"] for t in look["tables"]))
            self.assertIn("일부만 읽음", render_look_html(look))
        finally: self._run("destroy", imp_id)

    def test_05_365_daily_files_sql_comparisons_and_single_finding_cap(self):
        d = self.tmp / "daily365"; d.mkdir()
        body = "이름,출석\n" + "\n".join(f"학생{j:02d},출석" for j in range(1, 21)) + "\n"
        for i in range(365): (d / f"day_{i:03d}.csv").write_text(body + f"비고{i},확인\n", encoding="utf-8")
        t0 = time.monotonic()
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0); self.assertLess(time.monotonic() - t0, 60.0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual(len(look["files"]), 365)
            sims = [f for f in look["findings"] if f["kind"] == "similar_row"]
            self.assertEqual(len(sims), 201)
            self.assertTrue(any("생략" in f["summary"] and f["detail"].get("omitted", 0) > 60000 for f in sims))
            self.assertLess(len(render_look_html(look)), 200_000)
        finally: self._run("destroy", imp_id)

    def test_06_cut_import_abort_orphans_and_shared_originals(self):
        # 1. Cut import (SIGTERM after blob written, before DB commit) leaves 0 DB rows, keeps blob, shown by orphans & look
        d_cut = self.tmp / "cut"; d_cut.mkdir()
        f_cut = d_cut / "cut_only.csv"; f_cut.write_text("k,v\n1,2\n", encoding="utf-8"); cut_sha = _sha(f_cut)
        cut_blob = self.files_dir / cut_sha[:2] / cut_sha
        from studio import parse as pmod
        real_store = pmod.stream_store_file
        def term_after_store(src, fdir):
            res = real_store(src, fdir); os.kill(os.getpid(), signal.SIGTERM); return res
        with mock.patch("studio.cli.stream_store_file", side_effect=term_after_store):
            with self.assertRaises(SystemExit) as se: self._run("intake", str(d_cut), "--json")
            self.assertEqual(se.exception.code, 143)
        self.assertTrue(cut_blob.exists())
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE source=$1", [str(d_cut.resolve())])[0], 0)
        orph = json.loads(self._run("orphans", "--json")[1])
        self.assertIn(cut_sha, orph["sha256s"]); self.assertEqual(orph["count"], 1)

        # 2. Shared originals, abort leaves files, destroy deletes ONLY that import's unshared files
        d1, d2 = self.tmp / "sh1", self.tmp / "sh2"; d1.mkdir(); d2.mkdir()
        (d1 / "shared.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8"); (d1 / "only1.txt").write_text("one", encoding="utf-8")
        shutil.copy2(d1 / "shared.csv", d2 / "shared.csv"); (d2 / "only2.txt").write_text("two", encoding="utf-8")
        s_sha, o1_sha, o2_sha = _sha(d1 / "shared.csv"), _sha(d1 / "only1.txt"), _sha(d2 / "only2.txt")
        imp1 = json.loads(self._run("intake", str(d1), "--json")[1])["import_id"]
        imp2_ab = json.loads(self._run("intake", str(d2), "--json")[1])["import_id"]
        # look shows orphan count/list
        look1 = json.loads(self._run("look", imp1, "--json")[1])
        self.assertIn(cut_sha, look1["orphans"]["sha256s"])
        # abort removes DB rows, leaves originals on disk (now o2_sha is an orphan too!)
        ab_rep = json.loads(self._run("abort", imp2_ab)[1])
        self.assertEqual(ab_rep["deleted_blobs"], 0); self.assertTrue((self.files_dir / o2_sha[:2] / o2_sha).exists())
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE id=$1", [imp2_ab])[0], 0)
        self.assertEqual(set(json.loads(self._run("orphans", "--json")[1])["sha256s"]), {cut_sha, o2_sha})
        # Re-import d2 so shared.csv is referenced by imp1 and imp2
        imp2 = json.loads(self._run("intake", str(d2), "--json")[1])["import_id"]
        # destroy imp1: deletes ONLY o1_sha, keeps s_sha, o2_sha, and unrelated orphan cut_sha!
        rep1 = json.loads(self._run("destroy", imp1)[1])
        self.assertEqual(rep1["removed_sha256s"], [o1_sha]); self.assertEqual(rep1["kept_shared_blobs"], 1)
        self.assertFalse((self.files_dir / o1_sha[:2] / o1_sha).exists())
        self.assertTrue((self.files_dir / s_sha[:2] / s_sha).exists()); self.assertTrue(cut_blob.exists())
        # destroy imp2: deletes s_sha and o2_sha, still leaves unrelated orphan cut_sha untouched
        rep2 = json.loads(self._run("destroy", imp2)[1])
        self.assertEqual(set(rep2["removed_sha256s"]), {s_sha, o2_sha})
        self.assertFalse((self.files_dir / s_sha[:2] / s_sha).exists()); self.assertTrue(cut_blob.exists())
        cut_blob.unlink()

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
        d = self.tmp / "wb_edge"; d.mkdir()
        (d / "good.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8")
        # 1. Embedded PNG + drawing + cell comment (no Pillow installed)
        pic_wb = d / "pic_comment.xlsx"
        _make_xlsx(pic_wb, "시트1", [["이름", "금액"], ["가", "1000"]])
        with zipfile.ZipFile(pic_wb, "a", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/media/image1.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
            z.writestr("xl/drawings/drawing1.xml", '<?xml version="1.0"?><xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"/>')
            z.writestr("xl/comments1.xml", '<?xml version="1.0"?><comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><commentList><comment ref="B2"><text><t>미납! 실제 2000</t></text></comment></commentList></comments>')
        # 2. DataTableFormula + stale <dimension> tag (cached value 42 outside A1:A1)
        dt_wb = d / "datatable.xlsx"
        with zipfile.ZipFile(dt_wb, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CT); z.writestr("_rels/.rels", _RELS)
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="표" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:A1"/><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c><c r="B2"><f t="dataTable" ref="B2:B2" dt2D="1" r1="A1" r2="A2"/><v>42</v></c></row></sheetData></worksheet>')
        # 3. Hostile coordinate > int4 max (must NOT fail sibling files)
        big_wb = d / "big_row.xlsx"
        with zipfile.ZipFile(big_wb, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CT); z.writestr("_rels/.rels", _RELS)
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="3000000000"><c r="A3000000000"><v>7</v></c></row></sheetData></worksheet>')

        rc, out = self._run("intake", str(d), "--json"); self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            by_f = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_f["good.csv"]["read_status"], "read")
            self.assertEqual(by_f["big_row.xlsx"]["read_status"], "kept, not read")
            nr = [f["summary"] for f in look["findings"] if f["kind"] == "not_read" and "pic_comment.xlsx" in f["summary"]]
            self.assertTrue(any("images" in s and "drawings" in s and "comments" in s for s in nr), nr)
            with connect(self.db_url) as c:
                dt_cell = c.one("SELECT c.raw_value,c.formula FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 AND f.rel_path='datatable.xlsx' AND c.col_ref='B2'", [imp_id])
            self.assertEqual(dt_cell[0], "42")
            self.assertNotIn("object at 0x", str(dt_cell[1]))
            self.assertEqual(dt_cell[1], "=TABLE(A1,A2)")
            ask = self._run("ask", imp_id, "42")[1]
            self.assertNotIn("object at 0x", ask)
        finally: self._run("destroy", imp_id)

        # 4. Mid-row cell limit must NOT keep a half-row
        d2 = self.tmp / "midrow"; d2.mkdir()
        (d2 / "fourcol.csv").write_text("a,b,c,d\n1,2,3,4\n5,6,7,8\n", encoding="utf-8")
        os.environ["STUDIO_MAX_CELLS"] = "6"
        try: rc, out = self._run("intake", str(d2), "--json")
        finally: os.environ.pop("STUDIO_MAX_CELLS", None)
        imp2 = json.loads(out)["import_id"]
        try:
            look2 = json.loads(self._run("look", imp2, "--json")[1])
            self.assertEqual(look2["files"][0]["read_status"], "read up to row 1")
            with connect(self.db_url) as c:
                self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp2])[0], 4)
        finally: self._run("destroy", imp2)

    def test_09_text_unmatched_lines_and_system_lines(self):
        d = self.tmp / "txt_edge"; d.mkdir()
        (d / "mixed_chat.txt").write_text(
            "중요 메모: 가나다 환불 50000원\n둘째 줄 메모\n[가상인물A] [오후 3:00] 안녕\n가상인물B님이 나갔습니다.\n", encoding="utf-8")
        rc, out = self._run("intake", str(d), "--json"); self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            f0 = look["files"][0]
            self.assertNotEqual(f0["read_status"], "read")
            self.assertTrue(any(f["kind"] == "not_read" and "mixed_chat.txt" in f["summary"] and "unmatched_lines:3" in f["summary"] for f in look["findings"]), look["findings"])
            with connect(self.db_url) as c:
                msgs = c.query("SELECT sender,body FROM raw.chat_message WHERE import_id=$1 ORDER BY seq", [imp_id])
            self.assertEqual(msgs, [("가상인물A", "안녕")])
            ask = json.loads(self._run("ask", imp_id, "환불 50000원")[1])
            self.assertTrue(any("50000원" in e["text"] and e["file"] == "mixed_chat.txt" for e in ask["evidence"]), ask)
        finally: self._run("destroy", imp_id)

    def test_10_concurrent_destroy_intake_lock_temp_cleanup_and_orphans_tmp(self):
        d1, d2 = self.tmp / "race1", self.tmp / "race2"; d1.mkdir(); d2.mkdir()
        (d1 / "shared.csv").write_text("이름,값\n가,1\n나,2\n", encoding="utf-8"); (d1 / "only1.txt").write_text("a", encoding="utf-8")
        shutil.copy2(d1 / "shared.csv", d2 / "shared.csv")
        shared_sha = _sha(d1 / "shared.csv"); shared_blob = self.files_dir / shared_sha[:2] / shared_sha
        imp1 = json.loads(self._run("intake", str(d1), "--json")[1])["import_id"]

        d_proc, blocked_ok = [], []
        from studio import parse as pmod
        real_store = pmod.stream_store_file
        def slow_store(src, fdir):
            res = real_store(src, fdir)
            p = subprocess.Popen([sys.executable, "-m", "studio", "destroy", imp1], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            d_proc.append(p); time.sleep(0.5); blocked_ok.append(p.poll() is None and shared_blob.exists()); return res
        with mock.patch("studio.cli.stream_store_file", side_effect=slow_store):
            imp2 = json.loads(self._run("intake", str(d2), "--json")[1])["import_id"]
        d_out, d_err = d_proc[0].communicate(timeout=15)
        self.assertEqual(d_proc[0].returncode, 0, d_err); self.assertEqual(blocked_ok, [True], "destroy must wait for active intake lock")
        d_rep = json.loads(d_out)
        self.assertEqual(d_rep["kept_shared_blobs"], 1); self.assertTrue(shared_blob.exists())
        exp2 = self.tmp / "exp_race2"
        try:
            self.assertEqual(self._run("export", imp2, str(exp2))[0], 0)
            self.assertEqual(_sha(exp2 / "shared.csv"), shared_sha)
        finally: self._run("destroy", imp2)

        # Cut import during child wait must unlink /tmp/studio_nd_*.jsonl
        d_sig = self.tmp / "sig_nd"; d_sig.mkdir(); (d_sig / "a.csv").write_text("k,v\n1,2\n", encoding="utf-8")
        before_nd = set(Path(tempfile.gettempdir()).glob("studio_nd_*.jsonl"))
        def kill_in_wait(_t): os.kill(os.getpid(), signal.SIGTERM)
        with mock.patch("studio.parse.time.sleep", side_effect=kill_in_wait):
            with self.assertRaises(SystemExit) as se: self._run("intake", str(d_sig), "--json")
            self.assertEqual(se.exception.code, 143)
        after_nd = set(Path(tempfile.gettempdir()).glob("studio_nd_*.jsonl"))
        self.assertEqual(after_nd - before_nd, set())
        # Leftover .tmp.* file in STUDIO_FILES listed by orphans
        dangling = self.files_dir / ".tmp.99999.deadbeef"; dangling.write_bytes(b"partial")
        try:
            orph = json.loads(self._run("orphans", "--json")[1])
            self.assertIn(".tmp.99999.deadbeef", orph.get("temp_files", []))
            self.assertGreaterEqual(orph["count"], 1)
        finally:
            dangling.unlink(missing_ok=True)
            s_sig = _sha(d_sig / "a.csv"); (self.files_dir / s_sig[:2] / s_sig).unlink(missing_ok=True)

    def test_11_blanks_flood_exif_ocr_init_ask_cut_and_export_guard(self):
        # init command works cleanly
        rc, init_out = self._run("init"); self.assertEqual(rc, 0); self.assertEqual(json.loads(init_out)["status"], "ok")
        d = self.tmp / "misc11"; d.mkdir()
        # 1. 1 blank in 300 rows must NOT round to 100%
        rows300 = ["이름,메모"] + [f"학생{i},{'값' if i > 0 else ''}" for i in range(300)]
        (d / "blanks300.csv").write_text("\n".join(rows300) + "\n", encoding="utf-8")
        # 2. Wide table (3,000 cols) + 12 duplicate files
        (d / "wide.csv").write_text(",".join(f"c{i}" for i in range(3000)) + "\n" + ",".join("1" for _ in range(3000)) + "\n", encoding="utf-8")
        for i in range(12): (d / f"dup_{i:02d}.bin").write_bytes(b"SAME")
        # 3. EXIF DateTimeOriginal (0x9003 in sub-IFD) vs DateTime (0x0132) + long ask row
        _make_jpeg(d / "edited.jpg", gps=True, orig_dt=b"2020:01:02 03:04:05\x00", mod_dt=b"2024:05:05 12:00:00\x00")
        _make_jpeg(d / "mod_only.jpg", gps=False, orig_dt=None, mod_dt=b"2024:05:05 12:00:00\x00")
        (d / "long_ask.csv").write_text("이름,내용\n가," + ("X" * 2400) + "숨은키워드99끝\n", encoding="utf-8")

        rc, out = self._run("intake", str(d), "--json"); self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            t300 = next(t for t in look["tables"] if t["rel_path"] == "blanks300.csv")
            memo_c = next(c for c in t300["columns"] if c["name"] == "메모")
            self.assertLess(memo_c["filled"], 1.0); self.assertEqual(memo_c["blanks"], 1)
            html = render_look_html(look)
            self.assertIn("빈칸 1", html); self.assertNotIn("메모: 채움 100%", html)
            self.assertIn("외 2970개 열", html); self.assertLess(len(html), 100_000)
            dup_f = next(f for f in look["findings"] if f["kind"] == "duplicate_file")
            self.assertIn("외 7개", dup_f["summary"]); self.assertEqual(len(dup_f["detail"]["files"]), 5)
            by_f = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_f["edited.jpg"]["taken_at"], "2020:01:02 03:04:05")
            self.assertEqual(by_f["edited.jpg"]["place_status"], "present")
            self.assertIsNone(by_f["mod_only.jpg"]["taken_at"])
            # ask finds keyword beyond 2000 chars and marks cut
            ask = json.loads(self._run("ask", imp_id, "숨은키워드99")[1])
            self.assertTrue(any(e["file"] == "long_ask.csv" and "잘림" in e["text"] for e in ask["evidence"]), ask)
            self.assertTrue(ask["truncated"])
            # export refuses non-empty destination
            nonempty = self.tmp / "nonempty_exp"; nonempty.mkdir(); (nonempty / "keep.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(SystemExit): self._run("export", imp_id, str(nonempty))
        finally: self._run("destroy", imp_id)

        # Synthetic 40,000-column look card flood check
        huge_look = {"import": {"state": "open", "purpose": "p", "actor": "a"}, "files": [], "findings": [], "orphans": {"count": 0, "sha256s": []},
                     "tables": [{"rel_path": "w.csv", "sheet_name": "w", "row_count": 1, "header_row_count": 1, "likely_keys": [f"k{i}" for i in range(50)],
                                 "columns": [{"name": f"c{i}", "filled": 1.0, "blanks": 0, "kind": "text"} for i in range(40000)], "truncated": False}]}
        h_huge = render_look_html(huge_look)
        self.assertLess(len(h_huge), 20_000); self.assertIn("외 39970개 열", h_huge)

        # OCR timeout preserves EXIF GPS + taken_at; child kill on image records place_status='unchecked'
        from studio.parse import _child_parse
        from studio.cli import _ingest_ndjson
        buf = tempfile.NamedTemporaryFile("w+", delete=False)
        try:
            def fake_run(cmd, **_kw):
                if "--list-langs" in cmd: return subprocess.CompletedProcess(cmd, 0, "kor\n", "")
                raise subprocess.TimeoutExpired(cmd, 20)
            with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/tesseract"), mock.patch("studio.parse.subprocess.run", side_effect=fake_run):
                _child_parse(d / "edited.jpg", ".jpg", "edited", buf)
            buf.seek(0); ev = json.loads(buf.readline())
            self.assertEqual(ev["place_status"], "present"); self.assertEqual(ev["taken_at"], "2020:01:02 03:04:05")
        finally: buf.close(); os.unlink(buf.name)
        empty_nd = tempfile.NamedTemporaryFile("w+", delete=False); empty_nd.close()
        with connect(self.db_url) as c:
            res = _ingest_ndjson(c, "00000000-0000-0000-0000-000000000000", 1, ".jpg", empty_nd.name, "time limit (60.0s)")
            self.assertEqual(res[3], "unchecked")

if __name__ == "__main__": unittest.main()
