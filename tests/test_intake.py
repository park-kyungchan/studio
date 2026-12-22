import hashlib, json, os, shutil, struct, sys, tempfile, time, unittest, zipfile
from pathlib import Path
from studio.cli import init_schema, main as cli_main
from studio.db import PGError, connect
from studio.look import render_look_html

def _make_xlsx(path: Path, sheet_name: str, rows: list[list], merges: list[str] = (), xxe: bool = False):
    col = lambda n: (col((n - 1) // 26) if n > 26 else "") + chr(65 + (n - 1) % 26)
    rx = []
    for ri, row in enumerate(rows, 1):
        cs = []
        for ci, v in enumerate(row, 1):
            if v is None: continue
            ref = f"{col(ci)}{ri}"
            if isinstance(v, str) and v.startswith("="): cs.append(f'<c r="{ref}"><f>{v[1:]}</f><v>0</v></c>')
            else: cs.append(f'<c r="{ref}" t="inlineStr"><is><t>{str(v).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")}</t></is></c>')
        rx.append(f'<row r="{ri}">{"".join(cs)}</row>')
    mg = f'<mergeCells count="{len(merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in merges) + "</mergeCells>" if merges else ""
    doc = '<!DOCTYPE foo [<!ENTITY xxe "bad">]>' if xxe else ""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8"?>{doc}<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{"".join(rx)}</sheetData>{mg}</worksheet>')

def _make_jpeg(path: Path, gps: bool = False):
    dt = b"2026:03:02 10:15:00\x00"
    es = [struct.pack("<HHII", 0x0132, 2, len(dt), 38)] + ([struct.pack("<HHII", 0x8825, 4, 1, 58)] if gps else [])
    ifd = struct.pack("<H", len(es)) + b"".join(es) + struct.pack("<I", 0)
    tiff = b"II" + struct.pack("<HI", 42, 8) + ifd + b"\x00" * (38 - 8 - len(ifd)) + dt + (b"37.5123,127.0456\x00\x00" if gps else b"")
    app1 = b"Exif\x00\x00" + tiff
    path.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")

_sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()

class StudioIntakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_url, cls.tmp = os.environ["DATABASE_URL"], Path(tempfile.mkdtemp(prefix="studio_test_"))
        cls.files_dir = cls.tmp / "blobs"
        os.environ["STUDIO_FILES"] = str(cls.files_dir)
        with connect(cls.db_url) as c: init_schema(c)

    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, *args):
        out = tempfile.NamedTemporaryFile("w+", delete=False); out.close(); old = sys.stdout
        try:
            with open(out.name, "w", encoding="utf-8") as f: sys.stdout = f; rc = cli_main(list(args))
            return rc, Path(out.name).read_text(encoding="utf-8")
        finally: sys.stdout = old; os.unlink(out.name)

    def test_01_intake_look_ask_confirm_export_destroy_and_perf(self):
        d = self.tmp / "messy"; d.mkdir()
        _make_xlsx(d / "01_목록.xlsx", "명단", [
            ["2026년 3월 가상 목록", None, None, None, None], ["이름", "연락처", "금액", "메모", "빈열"],
            ["가나다", "010-0000-0001", "250,000원", "피아노반", None],
            ["라마바", "010-0000-0002", "200,000원", "<script>alert(1)</script>", None],
            ["가나다", "010-0000-0001", "250,000원", "피아노반", None], ["합계", None, "=SUM(C3:C5)", None, None],
        ], merges=["A1:E1"])
        (d / "02_회비_cp949.csv").write_bytes("이름,연락처,금액,상태\r\n가나다,01000000001,280000,미납\r\n라마바,010-0000-0002,200000,완납\r\n".encode("cp949"))
        (d / "03_출석_utf8.csv").write_text("이름,요일,수식\n가나다,월수,=1+1\n사아자,화목,정상\n", encoding="utf-8")
        (d / "카톡대화.txt").write_text("가상방 님과 카카오톡 대화\n저장한 날짜 : 2026-03-02\n--------------- 2026년 3월 2일 월요일 ---------------\n"
                                      "[가상보호자A] [오전 9:15] 가나다 이번주 목요일 보강 요청\n추가 줄\n2026. 3. 2. 오후 1:05, 가상담당 : 280000원 확인\n", encoding="utf-8")
        pics = d / "사진"; pics.mkdir()
        for i in range(40): _make_jpeg(pics / f"img_{i:02d}.jpg", gps=(i == 0))
        (d / "스캔.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
        with zipfile.ZipFile(d / "묶음.zip", "w") as z: z.writestr("in.txt", "no unpack")
        (d / "매크로.xlsm").write_bytes(b"PK\x03\x04fake"); (d / "기타.bin").write_bytes(b"\x00\x01\x02")

        t0 = time.monotonic()
        rc, out = self._run("intake", str(d), "--purpose", "첫 폴더 <script>alert(1)</script>", "--who", "tester", "--json")
        self.assertEqual(rc, 0); self.assertLess(time.monotonic() - t0, 60.0)
        imp_id = json.loads(out)["import_id"]
        with connect(self.db_url) as c:
            self.assertEqual(c.one("SELECT count(*) FROM raw.v_committed_imports WHERE id=$1", [imp_id])[0], 0)
            self.assertGreater(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND is_merged", [imp_id])[0], 0)
            self.assertGreaterEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND is_formula", [imp_id])[0], 2)
            self.assertGreater(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND is_header", [imp_id])[0], 0)
            self.assertEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1 AND raw_value='01000000001'", [imp_id])[0], 1)
            self.assertEqual(c.one("SELECT count(*) FROM raw.chat_message WHERE import_id=$1", [imp_id])[0], 2)
            gps = c.one("SELECT place_status, read_status FROM raw.file WHERE import_id=$1 AND rel_path='사진/img_00.jpg'", [imp_id])
            dump = json.dumps(c.query("SELECT rel_path, place_status, extracted_text, meta FROM raw.file WHERE import_id=$1", [imp_id]), ensure_ascii=False)
            self.assertEqual(gps[0], "present"); self.assertNotIn("37.5123", dump); self.assertNotIn("127.0456", dump)
            if not shutil.which("tesseract"): self.assertEqual(gps[1], "not read")
            self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='묶음.zip'", [imp_id])[0], "kept, not read")

        rc, lj = self._run("look", imp_id, "--json"); self.assertEqual(rc, 0)
        look = json.loads(lj)
        self.assertTrue({"empty", "duplicate_row", "similar_row", "contradiction", "not_read"} <= {f["kind"] for f in look["findings"]})
        self.assertTrue(any("01_목록.xlsx" in json.dumps(f, ensure_ascii=False) and "02_회비_cp949.csv" in json.dumps(f, ensure_ascii=False) for f in look["findings"] if f["kind"] == "contradiction"))
        html = render_look_html(look)
        self.assertIn('name="viewport"', html); self.assertIn("추정", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html); self.assertNotIn("<script>alert(1)</script>", html); self.assertNotIn("37.5123", html)

        rc, aout = self._run("ask", imp_id, "가나다 금액 보강", "--max-chars", "4000")
        self.assertEqual(rc, 0); self.assertLessEqual(len(aout), 4000)
        adata = json.loads(aout); self.assertFalse(adata["model_called"])
        cited = {(x["file"], x["sheet"]) for x in adata["evidence"]}
        self.assertIn(("01_목록.xlsx", "명단"), cited); self.assertIn(("02_회비_cp949.csv", "02_회비_cp949"), cited); self.assertIn(("카톡대화.txt", "chat"), cited)

        self.assertEqual(self._run("confirm", imp_id)[0], 0)
        with self.assertRaises(PGError): self._run("abort", imp_id)
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT state FROM raw.v_committed_imports WHERE id=$1", [imp_id])[0], "committed")

        exp = self.tmp / "exported"; self.assertEqual(self._run("export", imp_id, str(exp))[0], 0)
        for p in d.rglob("*"):
            if p.is_file(): self.assertEqual(_sha(p), _sha(exp / p.relative_to(d)))

        d2 = self.tmp / "second"; d2.mkdir()
        shutil.copy2(d / "03_출석_utf8.csv", d2 / "copy.csv")
        u = d2 / "only2.txt"; u.write_text("unique", encoding="utf-8"); uh, sh = _sha(u), _sha(d2 / "copy.csv")
        rc, o2 = self._run("intake", str(d2), "--json"); imp2 = json.loads(o2)["import_id"]
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT purpose FROM raw.import WHERE id=$1", [imp2])[0], "unknown")
        self.assertTrue((self.files_dir / uh[:2] / uh).exists())
        self.assertEqual(self._run("abort", imp2)[0], 0)
        self.assertFalse((self.files_dir / uh[:2] / uh).exists()); self.assertTrue((self.files_dir / sh[:2] / sh).exists())
        with connect(self.db_url) as c: self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE id=$1", [imp2])[0], 0)

        rc, dout = self._run("destroy", imp_id); self.assertEqual(rc, 0)
        self.assertGreater(json.loads(dout)["removed_blobs"], 0); self.assertFalse((self.files_dir / sh[:2] / sh).exists())

    def test_02_hostile_folder_and_role_rights(self):
        out_f = self.tmp / "secret.txt"; out_f.write_text("outside", encoding="utf-8")
        h = self.tmp / "hostile"; h.mkdir()
        os.symlink(out_f, h / "escape.csv")
        _make_xlsx(h / "xxe.xlsx", "s1", [["a", "b"]], xxe=True)
        with zipfile.ZipFile(h / "bomb.xlsx", "w", zipfile.ZIP_DEFLATED) as z: z.writestr("xl/worksheets/sheet1.xml", "A" * (60 * 1024 * 1024))
        (h / "ok.csv").write_text("k,v\n1,safe\n", encoding="utf-8")
        (h / "big.bin").write_bytes(b"X" * 120_000)
        os.environ["STUDIO_MAX_FILE_BYTES"] = "100000"
        try: rc, out = self._run("intake", str(h), "--json")
        finally: os.environ.pop("STUDIO_MAX_FILE_BYTES", None)
        self.assertEqual(rc, 0); imp_id = json.loads(out)["import_id"]
        with connect(self.db_url) as c:
            paths = [r[0] for r in c.query("SELECT rel_path FROM raw.file WHERE import_id=$1", [imp_id])]
            self.assertNotIn("escape.csv", paths); self.assertNotIn("big.bin", paths)
            self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='xxe.xlsx'", [imp_id])[0], "kept, not read")
            self.assertEqual(c.one("SELECT read_status FROM raw.file WHERE import_id=$1 AND rel_path='bomb.xlsx'", [imp_id])[0], "kept, not read")
            for role in ("studio_intake_writer", "studio_raw_reader", "studio_look_reader"):
                with c.tx():
                    c.execute(f"SET LOCAL ROLE {role}")
                    with self.assertRaises(PGError) as e: c.execute("DELETE FROM raw.import")
                    self.assertEqual(e.exception.code, "42501")
            with c.tx():
                c.execute("SET LOCAL ROLE studio_raw_reader")
                self.assertGreater(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp_id])[0], 0)
            with c.tx():
                c.execute("SET LOCAL ROLE studio_raw_reader")
                with self.assertRaises(PGError) as e: c.execute("SELECT raw.open_import('x','y','z')")
                self.assertEqual(e.exception.code, "42501")
            with c.tx():
                c.execute("SET LOCAL ROLE studio_look_reader")
                self.assertGreater(c.one("SELECT count(*) FROM raw.v_look_findings WHERE import_id=$1", [imp_id])[0], 0)
            for tbl in ("raw.cell", "raw.chat_message", "raw.file"):
                with c.tx():
                    c.execute("SET LOCAL ROLE studio_look_reader")
                    with self.assertRaises(PGError) as e: c.execute(f"SELECT count(*) FROM {tbl}")
                    self.assertEqual(e.exception.code, "42501")
        self._run("destroy", imp_id)

if __name__ == "__main__": unittest.main()
