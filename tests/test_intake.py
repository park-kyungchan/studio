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

    def test_03_truncation_reported_not_silent(self):
        d = self.tmp / "trunc"; d.mkdir()
        rows = ["c1,c2,c3,c4,c5,c6,c7,c8,c9,c10"] + [f"r{i},1,2,3,4,5,6,7,8,9" for i in range(1, 15000)]
        (d / "big.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        _make_xlsx(d / "small_cap.xlsx", "s1", [["k", "v"]] + [[f"n{i}", f"v{i}"] for i in range(1, 20)])
        (d / "chat.txt").write_text(
            "--------------- 2026년 3월 2일 월요일 ---------------\n"
            + "".join(f"[A] [오전 9:{i:02d}] msg {i}\n" for i in range(1, 10)),
            encoding="utf-8",
        )
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            csv_f = next(f for f in look["files"] if f["rel_path"] == "big.csv")
            self.assertEqual(csv_f["read_status"], "partially read")
            csv_t = next(t for t in look["tables"] if t["rel_path"] == "big.csv")
            self.assertTrue(csv_t.get("truncated"))
            self.assertTrue(any(f["kind"] == "not_read" and "big.csv" in f["summary"] for f in look["findings"]))
            self.assertIn("일부만 읽음", render_look_html(look))
        finally:
            self._run("destroy", imp_id)

        # Also test xlsx and chat truncation via env bounds so post-limit rows do not keep 1st cell
        d2 = self.tmp / "trunc2"; d2.mkdir()
        _make_xlsx(d2 / "x.xlsx", "s1", [["k", "v", "w"]] + [[f"n{i}", f"v{i}", f"w{i}"] for i in range(1, 12)])
        (d2 / "chat.txt").write_text(
            "--------------- 2026년 3월 2일 월요일 ---------------\n"
            + "".join(f"[A] [오전 9:{i:02d}] msg {i}\n" for i in range(1, 10)),
            encoding="utf-8",
        )
        os.environ["STUDIO_MAX_CELLS"], os.environ["STUDIO_MAX_MESSAGES"] = "10", "4"
        try:
            rc, out = self._run("intake", str(d2), "--json")
        finally:
            os.environ.pop("STUDIO_MAX_CELLS", None)
            os.environ.pop("STUDIO_MAX_MESSAGES", None)
        self.assertEqual(rc, 0)
        imp2 = json.loads(out)["import_id"]
        try:
            look2 = json.loads(self._run("look", imp2, "--json")[1])
            xf = next(f for f in look2["files"] if f["rel_path"] == "x.xlsx")
            cf = next(f for f in look2["files"] if f["rel_path"] == "chat.txt")
            self.assertEqual(xf["read_status"], "partially read")
            self.assertEqual(cf["read_status"], "partially read")
            with connect(self.db_url) as c:
                self.assertLessEqual(c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp2])[0], 10)
                self.assertEqual(c.one("SELECT count(*) FROM raw.chat_message WHERE import_id=$1", [imp2])[0], 4)
        finally:
            self._run("destroy", imp2)

    def test_04_duplicate_columns_and_merged_headers(self):
        d = self.tmp / "dupcols"; d.mkdir()
        (d / "same_col.csv").write_text("이름,금액,금액\n가,100,5\n가,200,5\n나,300,5\n", encoding="utf-8")
        _make_xlsx(d / "two_hdr.xlsx", "출석표", [
            ["이름", "3월", None, "4월", None],
            [None, "출석", "금액", "출석", "금액"],
            ["가", "1회", "100", "1회", "100"],
            ["가", "9회", "200", "1회", "100"],
            ["나", "2회", "150", "2회", "150"],
        ], merges=["A1:A2", "B1:C1", "D1:E1"])
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            dup_rows = [f for f in look["findings"] if f["kind"] == "duplicate_row"]
            self.assertEqual(dup_rows, [])
            contras = [f for f in look["findings"] if f["kind"] == "contradiction"]
            self.assertTrue(any(f["detail"]["left"]["file"] == "same_col.csv" and f["detail"]["left"]["value"] == "100" and f["detail"]["right"]["value"] == "200" for f in contras))
            self.assertTrue(any(f["detail"]["left"]["file"] == "two_hdr.xlsx" and f["detail"]["left"]["value"] == "100" and f["detail"]["right"]["value"] == "200" for f in contras))
            xt = next(t for t in look["tables"] if t["rel_path"] == "two_hdr.xlsx")
            cnames = [c["name"] for c in xt["columns"]]
            self.assertEqual(cnames, ["이름", "3월 / 출석", "3월 / 금액", "4월 / 출석", "4월 / 금액"])
        finally:
            self._run("destroy", imp_id)

    def test_05_odd_files_damaged_encoding_timeout_and_non_jpeg_exif(self):
        from unittest import mock
        import subprocess
        d = self.tmp / "odd"; d.mkdir()
        (d / "good.csv").write_text("이름,값\n가,1\n", encoding="utf-8")
        with zipfile.ZipFile(d / "fake.xlsx", "w") as z: z.writestr("hello.txt", "not an xlsx")
        (d / "lone_cr.csv").write_bytes(b"k,v\r1,ok\r2,yes\r")
        (d / "huge_field.csv").write_text("k,v\n1," + ("A" * 140_000) + "\n", encoding="utf-8")
        (d / "utf16_bom.csv").write_bytes("이름,값\n가,10\n".encode("utf-16"))
        (d / "utf16_nobom.csv").write_bytes("이름,값\n가,10\n".encode("utf-16-le"))
        (d / "bad_utf8.csv").write_bytes("이름,값\n가,1\n".encode("utf-8") + b"\xff\n")
        (d / "bad_chat.txt").write_bytes("[A] [오전 9:15] 안녕\n".encode("utf-8") + b"\xff\n")
        (d / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
        (d / "slow.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        real_run = subprocess.run
        def fake_run(cmd, *args, **kwargs):
            if cmd and cmd[0] == "pdftotext":
                raise subprocess.TimeoutExpired(cmd, 10)
            return real_run(cmd, *args, **kwargs)
        with mock.patch("studio.parse.subprocess.run", side_effect=fake_run), mock.patch("studio.parse.shutil.which", side_effect=lambda x: "/usr/bin/pdftotext" if x == "pdftotext" else shutil.which(x)):
            rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            by_p = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_p["good.csv"]["read_status"], "read")
            self.assertEqual(by_p["lone_cr.csv"]["read_status"], "read")
            self.assertEqual(by_p["utf16_bom.csv"]["read_status"], "read")
            self.assertEqual(by_p["fake.xlsx"]["read_status"], "kept, not read")
            self.assertEqual(by_p["huge_field.csv"]["read_status"], "kept, not read")
            self.assertEqual(by_p["utf16_nobom.csv"]["read_status"], "kept, not read")
            self.assertEqual(by_p["bad_utf8.csv"]["read_status"], "kept, not read")
            self.assertEqual(by_p["bad_chat.txt"]["read_status"], "kept, not read")
            self.assertEqual(by_p["slow.pdf"]["read_status"], "not read")
            self.assertEqual(by_p["photo.png"]["place_status"], "unchecked")
            self.assertIn("미확인", render_look_html(look))
            self.assertTrue(any(f["kind"] == "not_read" and "bad_utf8.csv" in f["summary"] for f in look["findings"]))
        finally:
            self._run("destroy", imp_id)

    def test_06_huge_merge_sparse_col_and_late_xxe(self):
        d = self.tmp / "merge_bomb"; d.mkdir()
        _make_xlsx(d / "huge_merge.xlsx", "s1", [["제목", "값"], ["a", "1"]], merges=["A1:XFD1048576"])
        # Late XXE placed after byte 4096 and sparse XFD100 cell
        with zipfile.ZipFile(d / "late_xxe.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?>' + (" " * 5000) + '<!DOCTYPE foo [<!ENTITY x "y">]><workbook/>')
        with zipfile.ZipFile(d / "sparse.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="s1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="XFD1" t="inlineStr"><is><t>far</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>1</t></is></c><c r="XFD2" t="inlineStr"><is><t>2</t></is></c></row></sheetData></worksheet>')
        t0 = time.monotonic()
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        self.assertLess(time.monotonic() - t0, 5.0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            by_p = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_p["late_xxe.xlsx"]["read_status"], "kept, not read")
            for fn in ("huge_merge.xlsx", "sparse.xlsx"):
                mt = next((t for t in look["tables"] if t["rel_path"] == fn), None)
                self.assertIsNotNone(mt)
                self.assertLessEqual(len(mt["columns"]), 4)
        finally:
            self._run("destroy", imp_id)

    def test_07_cut_import_keyboard_sigterm_and_orphan_reap(self):
        import signal
        from unittest import mock
        d = self.tmp / "cut"; d.mkdir()
        u = d / "private.csv"; u.write_text("k,v\nsecret,1\n", encoding="utf-8")
        uh = _sha(u)
        blob_path = self.files_dir / uh[:2] / uh
        # 1. KeyboardInterrupt during DB phase must leave 0 blobs and 0 rows
        with mock.patch("studio.cli.connect", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self._run("intake", str(d), "--json")
        self.assertFalse(blob_path.exists())
        # 2. Real SIGTERM delivered mid-blob-copy must roll back DB and unlink staged/new blobs
        real_copy = shutil.copy2
        def term_on_copy(src, dst):
            real_copy(src, dst)
            os.kill(os.getpid(), signal.SIGTERM)
        with mock.patch("studio.cli.shutil.copy2", side_effect=term_on_copy):
            with self.assertRaises(SystemExit) as se:
                self._run("intake", str(d), "--json")
            self.assertEqual(se.exception.code, 143)
        self.assertFalse(blob_path.exists())
        with connect(self.db_url) as c:
            self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE source=$1", [str(d.resolve())])[0], 0)
        # 3. Simulate SIGKILL orphan blob + dead-PID staging file, then verify next intake cleans them
        orphan_sha = "a" * 64
        orphan_blob = self.files_dir / "aa" / orphan_sha
        orphan_blob.parent.mkdir(parents=True, exist_ok=True)
        orphan_blob.write_bytes(b"orphan")
        stale_stage = self.files_dir / ".staging" / "999999-dead"
        stale_stage.mkdir(parents=True, exist_ok=True)
        (stale_stage / "x").write_bytes(b"stale")
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            self.assertFalse(orphan_blob.exists())
            self.assertFalse(stale_stage.exists())
            self.assertTrue(blob_path.exists())
        finally:
            self._run("destroy", imp_id)
        self.assertFalse(blob_path.exists())

    def test_08_kakao_multiline_date_and_walk_visibility(self):
        from studio.parse import walk_safe_folder
        d = self.tmp / "walk_chat"; d.mkdir()
        (d / "chat.txt").write_text(
            "--------------- 2026년 3월 2일 월요일 ---------------\n"
            "[A] [오전 9:15] 보강 날짜\n"
            "2026년 3월 9일 어때요\n"
            "[B] [오전 9:20] 네\n",
            encoding="utf-8",
        )
        ext_dir = self.tmp / "ext_dir"; ext_dir.mkdir(); (ext_dir / "x.txt").write_text("x", encoding="utf-8")
        os.symlink(ext_dir, d / "linkdir")
        os.mkfifo(d / "pipe1")
        with self.assertRaises(FileNotFoundError):
            walk_safe_folder(self.tmp / "does_not_exist_typo")
        # Also exercise os.walk onerror even when tests run as root
        from unittest import mock
        def fake_walk(top, followlinks=False, onerror=None):
            if onerror:
                onerror(PermissionError(13, "Permission denied", str(Path(top) / "locked_sub")))
            yield str(top), [], []
        with mock.patch("studio.parse.os.walk", side_effect=fake_walk):
            _, wnotes = walk_safe_folder(d)
        self.assertTrue(any("locked_sub" in n["summary"] for n in wnotes))
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            with connect(self.db_url) as c:
                msgs = c.query("SELECT seq, sent_at_text, sender, body FROM raw.chat_message WHERE import_id=$1 ORDER BY seq", [imp_id])
            self.assertEqual(len(msgs), 2)
            self.assertIn("2026년 3월 9일 어때요", msgs[0][3])
            self.assertEqual(msgs[1][1], "2026년 3월 2일 월요일 오전 9:20")
            look = json.loads(self._run("look", imp_id, "--json")[1])
            sums = " ".join(f["summary"] for f in look["findings"])
            self.assertIn("linkdir", sums)
            self.assertIn("pipe1", sums)
        finally:
            self._run("destroy", imp_id)

    def test_09_writer_open_guard_pdf_ask_similar_group_and_export_skips(self):
        from unittest import mock
        d = self.tmp / "notes"; d.mkdir()
        rows = ["이름,점수"] + [f"학생{i},{i*10}" for i in range(1, 11)]
        (d / "a.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (d / "b.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (d / "guide.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        (d / "too_big.bin").write_bytes(b"Z" * 50_000)
        class FakeProc:
            returncode = 0
            stdout = "보강 안내\n학생3 목요일 수업 변경\n"
            stderr = ""
        os.environ["STUDIO_MAX_FILE_BYTES"] = "20000"
        try:
            with mock.patch("studio.parse.subprocess.run", return_value=FakeProc()), mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"):
                rc, out = self._run("intake", str(d), "--json")
        finally:
            os.environ.pop("STUDIO_MAX_FILE_BYTES", None)
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            sim = [f for f in look["findings"] if f["kind"] == "similar_row"]
            self.assertEqual(len(sim), 1)
            ask_out = json.loads(self._run("ask", imp_id, "학생3 목요일 변경")[1])
            self.assertTrue(any(e["file"] == "guide.pdf" and e["sheet"] == "pdf" for e in ask_out["evidence"]))
            self.assertEqual(self._run("confirm", imp_id)[0], 0)
            with connect(self.db_url) as c:
                fid = c.one("SELECT id FROM raw.file WHERE import_id=$1 LIMIT 1", [imp_id])[0]
                for call in (
                    ("SELECT raw.add_sheet_cells($1::uuid,$2::bigint,9,'x',1,'[]'::jsonb)", [imp_id, fid]),
                    ("SELECT raw.add_messages($1::uuid,$2::bigint,'[]'::jsonb)", [imp_id, fid]),
                    ("SELECT raw.save_look($1::uuid,'[]'::jsonb,'[]'::jsonb)", [imp_id]),
                ):
                    with c.tx():
                        c.execute("SET LOCAL ROLE studio_intake_writer")
                        with self.assertRaises(PGError) as e:
                            c.execute(call[0], call[1])
                        self.assertEqual(e.exception.code, "P0002")
            exp_dir = self.tmp / "exp_notes"
            exp_out = json.loads(self._run("export", imp_id, str(exp_dir))[1])
            self.assertIn("too_big.bin", exp_out.get("skipped_at_intake", []))
        finally:
            self._run("destroy", imp_id)

    def test_10_b1_store_identity_and_orphan_reap_guards(self):
        from studio.cli import _reap_orphans
        # 1. Calling _reap_orphans with a stub/empty DB on an unbound or foreign blob dir must refuse and keep blobs
        foreign_dir = self.tmp / "foreign_blobs"
        other_sha = "b" * 64
        other_blob = foreign_dir / "bb" / other_sha
        other_blob.parent.mkdir(parents=True, exist_ok=True)
        other_blob.write_bytes(b"other-db-original")
        class EmptyStubConn:
            def one(self, sql, params=None):
                if "orphan_blobs" in sql: return (params[0],)
                if "store_identity" in sql: return ("00000000-0000-0000-0000-000000000099", 0, "00000000-0000-0000-0000-000000000001", None)
                return None
        with self.assertRaises(Exception):
            _reap_orphans(EmptyStubConn(), foreign_dir)
        self.assertTrue(other_blob.exists())

        # 2. Bind a store dir to current DB, then test mismatch (wrong store_id) and older DB (higher folder gen)
        d = self.tmp / "b1_src"; d.mkdir()
        (d / "a.csv").write_text("k,v\n1,2\n", encoding="utf-8")
        b1_dir = self.tmp / "b1_blobs"
        old_files = os.environ["STUDIO_FILES"]
        os.environ["STUDIO_FILES"] = str(b1_dir)
        try:
            rc, out = self._run("intake", str(d), "--json")
            self.assertEqual(rc, 0)
            imp_id = json.loads(out)["import_id"]
            a_sha = _sha(d / "a.csv")
            a_blob = b1_dir / a_sha[:2] / a_sha
            self.assertTrue(a_blob.exists())
            id_path = b1_dir / ".store-identity"
            self.assertTrue(id_path.exists())
            saved_id = json.loads(id_path.read_text(encoding="utf-8"))
            # Simulate wrong DB (different store_id)
            id_path.write_text(json.dumps({"store_id": "11111111-1111-1111-1111-111111111111", "generation": 0, "state_token": saved_id["state_token"]}), encoding="utf-8")
            with self.assertRaises(Exception):
                self._run("intake", str(d), "--json")
            self.assertTrue(a_blob.exists())
            # Simulate older restored DB (folder generation ahead of DB)
            id_path.write_text(json.dumps({"store_id": saved_id["store_id"], "generation": saved_id["generation"] + 50, "state_token": saved_id["state_token"]}), encoding="utf-8")
            with self.assertRaises(Exception):
                self._run("intake", str(d), "--json")
            with self.assertRaises(Exception):
                self._run("destroy", imp_id)
            self.assertTrue(a_blob.exists())
            # Restore valid identity and verify orphan is NOT deleted if intake fails before commit
            id_path.write_text(json.dumps(saved_id), encoding="utf-8")
            pre_orphan_sha = "c" * 64
            pre_orphan = b1_dir / "cc" / pre_orphan_sha
            pre_orphan.parent.mkdir(parents=True, exist_ok=True)
            pre_orphan.write_bytes(b"pre-orphan")
            from unittest import mock
            with mock.patch("studio.cli.shutil.copy2", side_effect=RuntimeError("boom before commit")):
                d2 = self.tmp / "b1_src2"; d2.mkdir()
                (d2 / "b.csv").write_text("k,v\n3,4\n", encoding="utf-8")
                with self.assertRaises(RuntimeError):
                    self._run("intake", str(d2), "--json")
            self.assertTrue(pre_orphan.exists())
            self._run("destroy", imp_id)
            self.assertFalse(pre_orphan.exists())
        finally:
            os.environ["STUDIO_FILES"] = old_files
            with connect(self.db_url) as c:
                row = c.one("SELECT store_id::text, generation, state_token::text FROM raw.store_identity()")
            if (self.files_dir / ".store-identity").exists():
                (self.files_dir / ".store-identity").write_text(json.dumps({"store_id": row[0], "generation": row[1], "state_token": row[2]}), encoding="utf-8")

    def test_11_b2_non_utf8_cp949_and_colliding_filenames(self):
        d = self.tmp / "cp949_names"; d.mkdir()
        d_bytes = os.fsencode(d)
        # CP949 filename 학생.csv, UTF-8 학생.csv (collision), CP949 subdir, arbitrary invalid UTF-8 bytes, normal file
        (d / "학생.csv").write_text("이름,값\n가,1\n", encoding="utf-8")
        with open(os.path.join(d_bytes, "학생.csv".encode("cp949")), "wb") as f:
            f.write("이름,값\n나,2\n".encode("cp949"))
        sub_b = os.path.join(d_bytes, "출석".encode("cp949"))
        os.mkdir(sub_b)
        with open(os.path.join(sub_b, "명단.csv".encode("cp949")), "wb") as f:
            f.write("이름,값\n다,3\n".encode("cp949"))
        with open(os.path.join(d_bytes, b"\xff\xfe\x80.csv"), "wb") as f:
            f.write("이름,값\n라,4\n".encode("utf-8"))
        (d / "ok.csv").write_text("이름,값\n마,5\n", encoding="utf-8")

        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual(len(look["files"]), 5)
            self.assertTrue(all(f["read_status"] == "read" for f in look["files"]))
            self.assertIn("출석/명단.csv", {f["rel_path"] for f in look["files"]})
            html = render_look_html(look)
            self.assertIn("출석/명단.csv", html)
            exp = self.tmp / "exp_cp949"
            exp_out = json.loads(self._run("export", imp_id, str(exp))[1])
            self.assertEqual(exp_out["exported_files"], 5)
        finally:
            self._run("destroy", imp_id)

    def test_12_b3_bounded_analysis_row_pairs_and_shared_strings(self):
        from studio.look import analyze_import
        d = self.tmp / "b3_mem"; d.mkdir()
        # 1. High-cardinality duplicate key ("미정": 40% in A, 100% in B, 2000 rows each)
        rows_a = ["이름,금액"] + [f"미정,{i}" for i in range(800)] + [f"학생{i},{i}" for i in range(1200)]
        rows_b = ["이름,금액"] + [f"미정,{i + 5000}" for i in range(2000)]
        (d / "a.csv").write_text("\n".join(rows_a) + "\n", encoding="utf-8")
        (d / "b.csv").write_text("\n".join(rows_b) + "\n", encoding="utf-8")
        # 2. Shared-string amplification xlsx (~17KB): one 1MB shared string referenced by 2,998 cells
        big_s = "A" * (1024 * 1024)
        rows_xml = "".join(f'<row r="{i}"><c r="A{i}" t="s"><v>0</v></c></row>' for i in range(1, 2999))
        with zipfile.ZipFile(d / "ss_bomb.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>')
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="s1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>')
            z.writestr("xl/sharedStrings.xml", f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="2998" uniqueCount="1"><si><t>{big_s}</t></si></sst>')
            z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows_xml}</sheetData></worksheet>')
        (d / "ok.csv").write_text("이름,점수\n가,10\n", encoding="utf-8")

        t0 = time.monotonic()
        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        self.assertLess(time.monotonic() - t0, 10.0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertLess(len(look["findings"]), 500)
            by_p = {f["rel_path"]: f for f in look["files"]}
            self.assertEqual(by_p["ok.csv"]["read_status"], "read")
            self.assertEqual(by_p["ss_bomb.xlsx"]["read_status"], "partially read")
            self.assertTrue(any(f["kind"] == "similar_row" for f in look["findings"]))
            self.assertTrue(any(f["kind"] == "contradiction" for f in look["findings"]))
        finally:
            self._run("destroy", imp_id)

        # Direct analyze_import call with 2,998 cells sharing one 1MB string object must stay fast and bounded
        t1 = time.monotonic()
        synth_cells = [{"r": i, "c": 1, "ref": f"A{i}", "v": big_s, "f": None, "isf": False, "ism": False, "mr": None, "ish": i == 1} for i in range(1, 2999)]
        _, sfinds = analyze_import([{"rel_path": "synth.xlsx", "sha256": "0" * 64, "read_status": "read", "kind": "spreadsheet", "meta": {}, "sheets": [{"idx": 1, "name": "s1", "hdr": 1, "cells": synth_cells, "truncated": False}]}], [])
        self.assertLess(time.monotonic() - t1, 5.0)
        self.assertLess(len(sfinds), 500)

    def test_13_b4_commit_interruption_keeps_blobs(self):
        from unittest import mock
        from studio.db import PGConn
        d = self.tmp / "b4_commit"; d.mkdir()
        u = d / "keep_me.csv"; u.write_text("k,v\n1,important\n", encoding="utf-8")
        uh = _sha(u)
        blob_path = self.files_dir / uh[:2] / uh
        real_exec = PGConn.execute
        rollback_after_commit = []
        commit_seen = {"done": False}
        def cut_at_commit(self_conn, sql, params=None):
            if sql == "COMMIT" and not commit_seen["done"]:
                commit_seen["done"] = True
                real_exec(self_conn, sql, params)
                raise SystemExit(143)
            if sql == "ROLLBACK" and commit_seen["done"]:
                rollback_after_commit.append(True)
            return real_exec(self_conn, sql, params)
        with mock.patch.object(PGConn, "execute", autospec=True, side_effect=cut_at_commit):
            with self.assertRaises(SystemExit) as se:
                self._run("intake", str(d), "--json")
            self.assertEqual(se.exception.code, 143)
        self.assertEqual(rollback_after_commit, [])
        self.assertTrue(blob_path.exists())
        with connect(self.db_url) as c:
            imp_id = c.one("SELECT id::text FROM raw.import WHERE source=$1 ORDER BY imported_at DESC LIMIT 1", [str(d.resolve())])[0]
        try:
            exp = self.tmp / "b4_exp"
            self.assertEqual(self._run("export", imp_id, str(exp))[0], 0)
            self.assertEqual(_sha(exp / "keep_me.csv"), uh)
        finally:
            self._run("destroy", imp_id)

        # Also test timeout at COMMIT when server did NOT commit: blob stays until next intake asks DB and reaps it
        d2 = self.tmp / "b4_uncommitted"; d2.mkdir()
        u2 = d2 / "maybe_lost.csv"; u2.write_text("k,v\n2,uncommitted\n", encoding="utf-8")
        u2h = _sha(u2)
        blob2 = self.files_dir / u2h[:2] / u2h
        def timeout_before_commit(self_conn, sql, params=None):
            if sql == "COMMIT": raise TimeoutError("timed out awaiting COMMIT reply")
            return real_exec(self_conn, sql, params)
        with mock.patch.object(PGConn, "execute", autospec=True, side_effect=timeout_before_commit):
            with self.assertRaises(TimeoutError):
                self._run("intake", str(d2), "--json")
        self.assertTrue(blob2.exists())
        d3 = self.tmp / "b4_next"; d3.mkdir()
        (d3 / "next.csv").write_text("k,v\n3,ok\n", encoding="utf-8")
        rc, out3 = self._run("intake", str(d3), "--json")
        self.assertEqual(rc, 0)
        try:
            self.assertFalse(blob2.exists())
        finally:
            self._run("destroy", json.loads(out3)["import_id"])

    def test_14_b5_xlsx_shared_formula_no_r_strict_missing_sheet_and_notes(self):
        from unittest import mock
        d = self.tmp / "b5_cases"; d.mkdir()
        ct_std = '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'
        # 1. Shared formula with cached values 100, 200, and 300
        with zipfile.ZipFile(d / "shared_f.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct_std)
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="합계표" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                       '<row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>금액</t></is></c></row>'
                       '<row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c><c r="B2"><f t="shared" ref="B2:B4" si="0">SUM(D2:E2)</f><v>100</v></c></row>'
                       '<row r="3"><c r="A3" t="inlineStr"><is><t>가</t></is></c><c r="B3"><f t="shared" si="0"/><v>200</v></c></row>'
                       '<row r="4"><c r="A4" t="inlineStr"><is><t>가</t></is></c><c r="B4"><f t="shared" si="0"/><v>300</v></c></row>'
                       '</sheetData></worksheet>')
        # 2. Cells without optional r attribute
        with zipfile.ZipFile(d / "no_r.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct_std)
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="목록" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                       '<row><c t="inlineStr"><is><t>이름</t></is></c><c t="inlineStr"><is><t>점수</t></is></c></row>'
                       '<row><c t="inlineStr"><is><t>가나다</t></is></c><c><v>95</v></c></row>'
                       '</sheetData></worksheet>')
        # 3. Strict Open XML workbook
        with zipfile.ZipFile(d / "strict.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct_std)
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main" xmlns:r="http://purl.oclc.org/ooxml/officeDocument/relationships"><sheets><sheet name="엄격표" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://purl.oclc.org/ooxml/officeDocument/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main"><sheetData>'
                       '<row r="1"><c r="A1" t="inlineStr"><is><t>과목</t></is></c><c r="B1" t="inlineStr"><is><t>반</t></is></c></row>'
                       '<row r="2"><c r="A2" t="inlineStr"><is><t>수학</t></is></c><c r="B2" t="inlineStr"><is><t>초등</t></is></c></row>'
                       '</sheetData></worksheet>')
        # 4. Missing sheet target part
        with zipfile.ZipFile(d / "missing_sheet.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct_std)
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="있는표" sheetId="1" r:id="rId1"/><sheet name="빠진표" sheetId="2" r:id="rId2"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>v</t></is></c></row></sheetData></worksheet>')
        # 4b. All worksheet parts missing
        with zipfile.ZipFile(d / "all_missing.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct_std)
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="없음" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        # 5. Single-column 1 heading + 1 data row (Note 3)
        (d / "one_col.csv").write_text("이름\n가나다\n", encoding="utf-8")
        # 6. Unreadable entry via OSError in parse_any_file (Note 2)
        (d / "unreadable.csv").write_text("x\n1\n", encoding="utf-8")

        from studio.parse import parse_any_file as real_parse
        def fail_unreadable(rel, path, st, *args, **kwargs):
            if rel == "unreadable.csv": raise PermissionError(13, "Permission denied", str(path))
            return real_parse(rel, path, st, *args, **kwargs)

        for force_stdlib in (False, True):
            ctx = mock.patch.dict(sys.modules, {"openpyxl": None}) if force_stdlib else mock.MagicMock()
            with ctx, mock.patch("studio.cli.parse_any_file", side_effect=fail_unreadable):
                rc, out = self._run("intake", str(d), "--json")
            self.assertEqual(rc, 0)
            imp_id = json.loads(out)["import_id"]
            try:
                look = json.loads(self._run("look", imp_id, "--json")[1])
                by_p = {f["rel_path"]: f for f in look["files"]}
                by_t = {t["rel_path"]: t for t in look["tables"]}
                # Shared formula: NOT duplicate_row, shifted formulas and cached values kept
                self.assertFalse(any(f["kind"] == "duplicate_row" and f["detail"].get("file") == "shared_f.xlsx" for f in look["findings"]))
                ask_res = json.loads(self._run("ask", imp_id, "200 300 SUM")[1])
                self.assertTrue(any(e["file"] == "shared_f.xlsx" and "200" in e["text"] and "=SUM(D3:E3)" in e["text"] for e in ask_res["evidence"]))
                self.assertTrue(any(e["file"] == "shared_f.xlsx" and "300" in e["text"] and "=SUM(D4:E4)" in e["text"] for e in ask_res["evidence"]))
                # No-r sheet: read and has 1 data row, NOT 빈 표
                self.assertEqual(by_p["no_r.xlsx"]["read_status"], "read")
                self.assertEqual(by_t["no_r.xlsx"]["row_count"], 1)
                self.assertFalse(any(f["kind"] == "empty" and f["detail"].get("file") == "no_r.xlsx" for f in look["findings"]))
                # Strict Open XML: parsed sheet with 1 data row
                self.assertEqual(by_p["strict.xlsx"]["read_status"], "read")
                self.assertEqual(by_t["strict.xlsx"]["sheet_name"], "엄격표")
                self.assertEqual(by_t["strict.xlsx"]["row_count"], 1)
                # Missing sheet part: partially read + finding; all missing: kept, not read
                self.assertEqual(by_p["missing_sheet.xlsx"]["read_status"], "partially read")
                self.assertTrue(any(f["kind"] == "not_read" and "missing_sheet.xlsx" in f["summary"] for f in look["findings"]))
                self.assertEqual(by_p["all_missing.xlsx"]["read_status"], "kept, not read")
                # Single-column 2-row list: 1 header, 1 data row, NOT 빈 표
                self.assertEqual(by_t["one_col.csv"]["header_row_count"], 1)
                self.assertEqual(by_t["one_col.csv"]["row_count"], 1)
                self.assertFalse(any(f["kind"] == "empty" and f["detail"].get("file") == "one_col.csv" for f in look["findings"]))
                # Export skipped_at_intake includes unreadable.csv
                exp_dir = self.tmp / f"exp_b5_{force_stdlib}"
                exp_out = json.loads(self._run("export", imp_id, str(exp_dir))[1])
                self.assertIn("unreadable.csv", exp_out.get("skipped_at_intake", []))
            finally:
                self._run("destroy", imp_id)

    def test_15_r3_b1_chart_sheet_alignment_and_date_formats(self):
        from types import SimpleNamespace
        from unittest import mock
        from studio.parse import parse_xlsx
        d = self.tmp / "r3_b1_chart"; d.mkdir()
        xlsx = d / "with_chart.xlsx"
        with zipfile.ZipFile(xlsx, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                '<Override PartName="/xl/chartsheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.chartsheet+xml"/>'
                '<Override PartName="/xl/chartsheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.chartsheet+xml"/>'
                '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '</Types>')
            z.writestr("_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                '</Relationships>')
            z.writestr("xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets>'
                '<sheet name="차트0" sheetId="1" r:id="rId1"/>'
                '<sheet name="1월" sheetId="2" r:id="rId2"/>'
                '<sheet name="차트1" sheetId="3" r:id="rId3"/>'
                '<sheet name="2월" sheetId="4" r:id="rId4"/>'
                '</sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chartsheet" Target="chartsheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chartsheet" Target="chartsheets/sheet2.xml"/>'
                '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
                '<Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                '</Relationships>')
            z.writestr("xl/styles.xml",
                '<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<fonts count="1"><font/></fonts><fills count="1"><fill/></fills><borders count="1"><border/></borders>'
                '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/><xf numFmtId="14" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/></cellXfs></styleSheet>')
            chart_xml = '<?xml version="1.0" encoding="UTF-8"?><chartsheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetViews><sheetView tabSelected="0" workbookViewId="0"/></sheetViews></chartsheet>'
            z.writestr("xl/chartsheets/sheet1.xml", chart_xml)
            z.writestr("xl/chartsheets/sheet2.xml", chart_xml)
            z.writestr("xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>금액</t></is></c><c r="C1" t="inlineStr"><is><t>합계</t></is></c><c r="D1" t="inlineStr"><is><t>날짜</t></is></c></row>'
                '<row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c><c r="B2"><v>100</v></c><c r="C2"><f>B2*2</f><v>200</v></c><c r="D2" s="1"><v>45292</v></c></row>'
                '<row r="3"><c r="A3" t="inlineStr"><is><t>나</t></is></c><c r="B3"><v>200</v></c><c r="C3"><f>B3*2</f><v>400</v></c><c r="D3" s="1"><f>D2+1</f><v>45293</v></c></row>'
                '</sheetData></worksheet>')
            z.writestr("xl/worksheets/sheet2.xml",
                '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="inlineStr"><is><t>이름</t></is></c><c r="B1" t="inlineStr"><is><t>금액</t></is></c><c r="C1" t="inlineStr"><is><t>상태</t></is></c></row>'
                '<row r="2"><c r="A2" t="inlineStr"><is><t>가</t></is></c><c r="B2"><f>300+0</f><v>300</v></c><c r="C2" t="inlineStr"><is><t>휴원</t></is></c></row>'
                '<row r="3"><c r="A3" t="inlineStr"><is><t>나</t></is></c><c r="B3"><v>307</v></c><c r="C3" t="inlineStr"><is><t>복귀</t></is></c></row>'
                '</sheetData></worksheet>')

        def _fake_openpyxl_mod():
            # Faithful stub of openpyxl 3.1.5 when not installed: wb.worksheets omits chartsheets
            import datetime as _dt
            def _cell(r, c, ref, v): return SimpleNamespace(row=r, column=c, coordinate=ref, value=v)
            ws1 = SimpleNamespace(title="1월", merged_cells=SimpleNamespace(ranges=[]), _cells={
                (1,1): _cell(1,1,"A1","이름"), (1,2): _cell(1,2,"B1","금액"), (1,3): _cell(1,3,"C1","합계"), (1,4): _cell(1,4,"D1","날짜"),
                (2,1): _cell(2,1,"A2","가"), (2,2): _cell(2,2,"B2",100), (2,3): _cell(2,3,"C2","=B2*2"), (2,4): _cell(2,4,"D2",_dt.datetime(2024,1,1,0,0)),
                (3,1): _cell(3,1,"A3","나"), (3,2): _cell(3,2,"B3",200), (3,3): _cell(3,3,"C3","=B3*2"), (3,4): _cell(3,4,"D3","=D2+1"),
            })
            ws2 = SimpleNamespace(title="2월", merged_cells=SimpleNamespace(ranges=[]), _cells={
                (1,1): _cell(1,1,"A1","이름"), (1,2): _cell(1,2,"B1","금액"), (1,3): _cell(1,3,"C1","상태"),
                (2,1): _cell(2,1,"A2","가"), (2,2): _cell(2,2,"B2","=300+0"), (2,3): _cell(2,3,"C2","휴원"),
                (3,1): _cell(3,1,"A3","나"), (3,2): _cell(3,2,"B3",307), (3,3): _cell(3,3,"C3","복귀"),
            })
            wb = SimpleNamespace(worksheets=[ws1, ws2], close=lambda: None)
            return SimpleNamespace(load_workbook=lambda *a, **kw: wb)

        try:
            import openpyxl as _real_opx  # type: ignore
        except ImportError:
            _real_opx = None

        modes = [("stdlib", mock.patch.dict(sys.modules, {"openpyxl": None}))]
        if _real_opx is not None:
            modes.append(("openpyxl_real", mock.MagicMock()))
        else:
            modes.append(("openpyxl_stub", mock.patch.dict(sys.modules, {"openpyxl": _fake_openpyxl_mod()})))

        for label, ctx in modes:
            with ctx:
                sheets, missing, err = parse_xlsx(xlsx)
            self.assertIsNone(err, label)
            self.assertEqual(missing, [], label)
            self.assertEqual([s["name"] for s in sheets], ["1월", "2월"], label)
            s1 = {c["ref"]: c for c in sheets[0]["cells"]}
            s2 = {c["ref"]: c for c in sheets[1]["cells"]}
            self.assertEqual(s1["C2"]["v"], "200", label)
            self.assertEqual(s1["C2"]["f"], "=B2*2", label)
            self.assertTrue(str(s1["D2"]["v"]).startswith("2024-01-01"), f"{label}: {s1['D2']}")
            self.assertTrue(str(s1["D3"]["v"]).startswith("2024-01-02"), f"{label}: {s1['D3']}")
            self.assertEqual(s2["B2"]["v"], "300", label)
            self.assertEqual(s2["B2"]["f"], "=300+0", label)
            self.assertEqual(s2["C2"]["v"], "휴원", label)
            self.assertFalse(s2["C2"]["isf"], label)
            self.assertEqual(s2["C3"]["v"], "복귀", label)
            self.assertFalse(s2["C3"]["isf"], label)

        rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        imp_id = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            self.assertEqual(look["files"][0]["read_status"], "read")
            self.assertEqual([t["sheet_name"] for t in look["tables"]], ["1월", "2월"])
            self.assertFalse(any(f["kind"] == "empty" for f in look["findings"]))
            ask_res = json.loads(self._run("ask", imp_id, "휴원 300")[1])
            self.assertTrue(any(e["sheet"] == "2월" and "휴원" in e["text"] and "300" in e["text"] and "=300+0" in e["text"] for e in ask_res["evidence"]))
        finally:
            self._run("destroy", imp_id)

    def test_16_r3_b2_shared_formula_bomb_import_cell_cap_and_similar_cap(self):
        from studio.parse import _read_xlsx_formula_info, parse_xlsx
        # 1. Shared formula amplification bomb (~250MB if unbounded, ~10KB zip)
        d_sf = self.tmp / "r3_b2_sf"; d_sf.mkdir()
        big_f = "SUM(" + "+".join(["A1"] * 170000) + ")"  # ~510 KB formula
        rows_xml = (
            '<row r="1"><c r="A1"><v>1</v></c><c r="B1"><f t="shared" ref="B1:B500" si="0">' + big_f + '</f><v>1</v></c></row>'
            + "".join(f'<row r="{i}"><c r="B{i}"><f t="shared" si="0"/><v>{i}</v></c></row>' for i in range(2, 501))
        )
        sf_xlsx = d_sf / "sf_bomb.xlsx"
        with zipfile.ZipFile(sf_xlsx, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
            z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="s1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows_xml}</sheetData></worksheet>')
        t0 = time.monotonic()
        res_f = _read_xlsx_formula_info(sf_xlsx)
        self.assertLess(time.monotonic() - t0, 3.0)
        # Either returns (info, hit_limit=True) or a bounded dict far smaller than 500 entries
        if isinstance(res_f, tuple):
            self.assertTrue(res_f[1])
        else:
            self.assertLess(len(res_f), 20)
        sheets, _, err = parse_xlsx(sf_xlsx)
        self.assertIsNone(err)
        self.assertTrue(any(s.get("truncated") for s in sheets))
        self.assertLess(sum(len(s["cells"]) for s in sheets), 20)

        # 2. Multi-sheet workbook & import-wide cell cap
        d_mc = self.tmp / "r3_b2_cells"; d_mc.mkdir()
        def _make_multisheet(path: Path, n_sheets: int, n_rows: int):
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                ov = "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, n_sheets + 1))
                z.writestr("[Content_Types].xml", f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>{ov}</Types>')
                z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
                shs = "".join(f'<sheet name="S{i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, n_sheets + 1))
                z.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>{shs}</sheets></workbook>')
                rels = "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, n_sheets + 1))
                z.writestr("xl/_rels/workbook.xml.rels", f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')
                rx = '<row r="1"><c r="A1" t="inlineStr"><is><t>k</t></is></c><c r="B1" t="inlineStr"><is><t>v</t></is></c></row>' + "".join(
                    f'<row r="{r}"><c r="A{r}"><v>{r}</v></c><c r="B{r}"><v>{r}</v></c></row>' for r in range(2, n_rows + 1)
                )
                for i in range(1, n_sheets + 1):
                    z.writestr(f"xl/worksheets/sheet{i}.xml", f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rx}</sheetData></worksheet>')
        for k in range(4):
            _make_multisheet(d_mc / f"wb_{k}.xlsx", n_sheets=6, n_rows=200)
        os.environ["STUDIO_MAX_CELLS"] = "600"
        os.environ["STUDIO_MAX_IMPORT_CELLS"] = "1500"
        try:
            rc, out = self._run("intake", str(d_mc), "--json")
        finally:
            os.environ.pop("STUDIO_MAX_CELLS", None)
            os.environ.pop("STUDIO_MAX_IMPORT_CELLS", None)
        self.assertEqual(rc, 0)
        imp_mc = json.loads(out)["import_id"]
        try:
            with connect(self.db_url) as c:
                tot_cells = c.one("SELECT count(*) FROM raw.cell WHERE import_id=$1", [imp_mc])[0]
                per_file = c.query("SELECT f.rel_path, count(c.id), f.read_status FROM raw.file f LEFT JOIN raw.sheet s ON s.file_id=f.id LEFT JOIN raw.cell c ON c.sheet_id=s.id WHERE f.import_id=$1 GROUP BY f.rel_path, f.read_status ORDER BY f.rel_path", [imp_mc])
            self.assertLessEqual(tot_cells, 1500)
            for rel, cnt, status in per_file:
                self.assertLessEqual(cnt, 600, rel)
                self.assertIn(status, ("partially read", "kept, not read"), rel)
            self.assertEqual(per_file[-1][1], 0)
            self.assertEqual(per_file[-1][2], "kept, not read")
        finally:
            self._run("destroy", imp_mc)

        # 3. similar_row findings cap across many daily files
        d_sim = self.tmp / "r3_b2_sim"; d_sim.mkdir()
        body = "이름,출석\n" + "\n".join(f"학생{j},출석" for j in range(1, 6)) + "\n"
        for i in range(40):
            (d_sim / f"day_{i:02d}.csv").write_text(body + f"메모{i},확인\n", encoding="utf-8")
        t1 = time.monotonic()
        rc, out = self._run("intake", str(d_sim), "--json")
        self.assertEqual(rc, 0)
        self.assertLess(time.monotonic() - t1, 5.0)
        imp_sim = json.loads(out)["import_id"]
        try:
            look = json.loads(self._run("look", imp_sim, "--json")[1])
            sims = [f for f in look["findings"] if f["kind"] == "similar_row"]
            self.assertLessEqual(len(sims), 201)
            self.assertTrue(any("생략" in f["summary"] for f in sims))
            self.assertLess(len(render_look_html(look)), 200_000)
        finally:
            self._run("destroy", imp_sim)

    def test_17_r3_b3_confirm_restore_bypass_and_state_token(self):
        b3_dir = self.tmp / "r3_b3_blobs"
        old_files = os.environ["STUDIO_FILES"]
        os.environ["STUDIO_FILES"] = str(b3_dir)
        try:
            d_a = self.tmp / "r3_b3_a"; d_a.mkdir(); (d_a / "a.csv").write_text("k,v\na,1\n", encoding="utf-8")
            d_b = self.tmp / "r3_b3_b"; d_b.mkdir(); (d_b / "b.csv").write_text("k,v\nb,2\n", encoding="utf-8")
            d_c = self.tmp / "r3_b3_c"; d_c.mkdir(); (d_c / "c.csv").write_text("k,v\nc,3\n", encoding="utf-8")
            b_sha = _sha(d_b / "b.csv")
            b_blob = b3_dir / b_sha[:2] / b_sha

            # 1. Intake A (gen 1, token T1), snapshot store_meta
            rc, out_a = self._run("intake", str(d_a), "--json"); self.assertEqual(rc, 0)
            imp_a = json.loads(out_a)["import_id"]
            id_path = b3_dir / ".store-identity"
            snap_folder_a = json.loads(id_path.read_text(encoding="utf-8"))
            with connect(self.db_url) as c:
                snap_db_a = c.one("SELECT store_id::text, generation, state_token::text, prev_token::text FROM raw.store_identity()")

            # 2. Intake B (gen 2, token T2)
            rc, out_b = self._run("intake", str(d_b), "--json"); self.assertEqual(rc, 0)
            imp_b = json.loads(out_b)["import_id"]
            self.assertTrue(b_blob.exists())
            folder_after_b = json.loads(id_path.read_text(encoding="utf-8"))

            # 3. Simulate restoring DB backup taken after A (DB back to gen 1/T1, B unknown to DB; folder still at gen 2/T2 with b_blob)
            with connect(self.db_url) as c:
                c.execute("DELETE FROM raw.import WHERE id=$1", [imp_b])
                c.execute("DELETE FROM raw.blob WHERE sha256=$1", [b_sha])
                c.execute("UPDATE raw.store_meta SET generation=$1, state_token=$2::uuid, prev_token=$3::uuid WHERE id=true",
                          [snap_db_a[1], snap_db_a[2], snap_db_a[3]])

            # 4. confirm A MUST be refused by CLI
            with self.assertRaises(Exception):
                self._run("confirm", imp_a)
            # 5. Even if raw.confirm_import(A) is called directly in SQL, DB must NOT catch up; intake C must refuse and keep b_blob
            with connect(self.db_url) as c, c.tx():
                c.execute("SET LOCAL ROLE studio_intake_writer")
                c.execute("SELECT raw.confirm_import($1::uuid)", [imp_a])
            with self.assertRaises(Exception):
                self._run("intake", str(d_c), "--json")
            self.assertTrue(b_blob.exists())

            # 6. Even if DB advances generation directly in SQL to match folder's generation (diverged history, new random token), intake C MUST still refuse
            with connect(self.db_url) as c, c.tx():
                c.execute("SET LOCAL ROLE studio_intake_writer")
                c.execute("SELECT raw.open_import('sql_fork','x','y')")
            with self.assertRaises(Exception):
                self._run("intake", str(d_c), "--json")
            self.assertTrue(b_blob.exists())

            # 7. Single-step post-commit crash recovery: folder 1 step behind with matching prev_token MUST succeed
            with connect(self.db_url) as c:
                cur = c.one("SELECT store_id::text, generation, state_token::text, prev_token::text FROM raw.store_identity()")
            id_path.write_text(json.dumps({"store_id": cur[0], "generation": cur[1] - 1, "state_token": cur[3]}), encoding="utf-8")
            rc, out_c = self._run("intake", str(d_c), "--json")
            self.assertEqual(rc, 0)
            imp_c = json.loads(out_c)["import_id"]
            self._run("destroy", imp_c)
            self._run("destroy", imp_a)
            with connect(self.db_url) as c:
                c.execute("DELETE FROM raw.import WHERE source='sql_fork'")
        finally:
            os.environ["STUDIO_FILES"] = old_files
            with connect(self.db_url) as c:
                row = c.one("SELECT store_id::text, generation, state_token::text FROM raw.store_identity()")
            if (self.files_dir / ".store-identity").exists():
                (self.files_dir / ".store-identity").write_text(json.dumps({"store_id": row[0], "generation": row[1], "state_token": row[2]}), encoding="utf-8")

    def test_18_r3_notes_contradiction_count_post_commit_id_mtime_and_long_cp949(self):
        from unittest import mock
        from studio.parse import parse_any_file
        # 1. Exact contradiction pair count (3x100 vs 2x100+1x200 => 3 conflicts => "외 2건", NOT "외 8건")
        d = self.tmp / "r3_notes"; d.mkdir()
        (d / "a.csv").write_text("이름,금액\n가,100\n가,100\n가,100\n나,50\n다,60\n라,70\n마,80\n", encoding="utf-8")
        (d / "b.csv").write_text("이름,금액\n가,100\n가,100\n가,200\n나,50\n다,60\n라,70\n마,80\n", encoding="utf-8")
        # 2. Long CP949 filename (204 bytes in CP949 -> 304 bytes in UTF-8, > 255 byte Linux NAME_MAX)
        long_cp949 = ("가" * 100 + ".csv").encode("cp949")
        self.assertEqual(len(long_cp949), 204)
        with open(os.path.join(os.fsencode(d), long_cp949), "wb") as f:
            f.write("이름,값\n다,1\n".encode("utf-8"))
        (d / "z_after.csv").write_text("이름,값\n라,2\n", encoding="utf-8")

        # 3. Post-commit sync failure must still print import_id and return 0
        with mock.patch("studio.cli._sync_store_identity", side_effect=OSError("sync failed after commit")):
            rc, out = self._run("intake", str(d), "--json")
        self.assertEqual(rc, 0)
        parsed_out = json.loads(out)
        imp_id = parsed_out["import_id"]
        try:
            look = json.loads(self._run("look", imp_id, "--json")[1])
            contras = [f for f in look["findings"] if f["kind"] == "contradiction" and f["detail"].get("key_value") == "가"]
            cross = [f for f in contras if f["detail"]["left"]["file"] != f["detail"]["right"]["file"]]
            self_c = [f for f in contras if f["detail"]["left"]["file"] == f["detail"]["right"]["file"]]
            self.assertEqual(len(cross), 1)
            self.assertIn("외 2건", cross[0]["summary"])
            self.assertNotIn("외 8건", cross[0]["summary"])
            self.assertEqual(len(self_c), 1)
            self.assertIn("외 1건", self_c[0]["summary"])
            # Export must succeed for all 4 files including the long CP949 name and z_after.csv
            exp_dir = self.tmp / "exp_r3_notes"
            exp_out = json.loads(self._run("export", imp_id, str(exp_dir))[1])
            self.assertEqual(exp_out["exported_files"], 4)
            self.assertTrue((exp_dir / "z_after.csv").exists())
        finally:
            self._run("destroy", imp_id)

        # 4. Out-of-range mtime (> year 9999) must not crash parse_any_file
        f_ts = d / "z_after.csv"
        real_st = os.lstat(f_ts)
        fake_st = os.stat_result((real_st.st_mode, real_st.st_ino, real_st.st_dev, real_st.st_nlink, real_st.st_uid, real_st.st_gid, real_st.st_size, real_st.st_atime, 1e15, real_st.st_ctime))
        pf = parse_any_file("z_after.csv", f_ts, fake_st)
        self.assertEqual(pf["read_status"], "read")
        self.assertIsNone(pf["mtime"])

if __name__ == "__main__": unittest.main()
