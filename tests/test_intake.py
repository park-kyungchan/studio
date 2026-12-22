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

if __name__ == "__main__": unittest.main()
