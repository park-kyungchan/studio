import hashlib, http.client, io, json, os, shutil, socket, stat, struct, tempfile, threading, time, unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock
from studio import cli as climod, db as dbmod, look as lookmod, parse as parsemod


def _parse_events(path: Path, ext: str, stem: str) -> list[dict]:
    bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
    try:
        parsemod._child_parse(path, ext, stem, bf)
        bf.seek(0)
        return [json.loads(ln) for ln in bf if ln.strip()]
    finally:
        bf.close()
        os.unlink(bf.name)


class _AskStubConn:
    """In-memory stub simulating raw.cell / raw.sheet_col / raw.sheet / raw.file for ask_import."""
    def __init__(self, sheets: list[dict], chats=None, texts=None, findings=None):
        self.sheets = sheets
        self.chats = chats or []
        self.texts = texts or []
        self.findings = findings or []

    def query(self, sql: str, params=None):
        if "FROM raw.cell" in sql:
            # Verify whether ask_import SQL uses raw.sheet_col to label columns & show blanks.
            if "sheet_col" not in sql:
                # Old behavior: skip blank cells and omit column names
                out = []
                for s in self.sheets:
                    for rn, cells in s["rows"]:
                        vals = []
                        for c in sorted(cells, key=lambda x: x["c"]):
                            v, f, isf = c.get("v"), c.get("f"), c.get("isf", False)
                            if isf and f and (v or "") != "" and v != f:
                                vals.append(f"{v} ({f})")
                            else:
                                vals.append(v if v is not None else (f or ""))
                        out.append((s["file"], s["sheet"], rn, " | ".join(vals)))
                return out
            # New behavior: join raw.sheet_col for data rows
            out = []
            for s in self.sheets:
                cols = s["cols"]
                for rn, cells in s["rows"]:
                    by_c = {c["c"]: c for c in cells}
                    is_hdr = bool(cells) and all(c.get("ish", False) for c in cells)
                    if is_hdr:
                        parts = []
                        for c in sorted(cells, key=lambda x: x["c"]):
                            v, f, isf = c.get("v"), c.get("f"), c.get("isf", False)
                            vt = (v or "").strip() if v is not None else ""
                            if vt or f:
                                if isf and f and vt and v != f:
                                    parts.append(f"{v} ({f})")
                                elif isf and not vt:
                                    parts.append((f or "").strip() or "(읽지 못함)")
                                else:
                                    parts.append(v if v is not None else (f or ""))
                        out.append((s["file"], s["sheet"], rn, " | ".join(parts)))
                    else:
                        parts = []
                        for col in cols:
                            c = by_c.get(col["c"])
                            if c is None:
                                val = "(빈칸)"
                            else:
                                v, f, isf, ism, mr = c.get("v"), c.get("f"), c.get("isf", False), c.get("ism", False), c.get("mr")
                                vt = v.strip() if isinstance(v, str) else ""
                                ft = f.strip() if isinstance(f, str) else ""
                                if isf and f is not None and vt and v != f:
                                    val = f"{v} ({f})"
                                elif isf:
                                    val = (v if vt else (f if ft else "(읽지 못함)"))
                                elif vt:
                                    val = v
                                elif v is None and ism:
                                    val = f"(병합 {mr})" if mr else "(병합)"
                                elif v is None:
                                    val = "(읽지 못함)"
                                else:
                                    val = "(빈칸)"
                            parts.append(f"{col['name']}: {val}")
                        out.append((s["file"], s["sheet"], rn, " | ".join(parts)))
            return out
        if "FROM raw.chat_message" in sql:
            return self.chats
        if "FROM raw.file" in sql:
            return self.texts
        if "FROM raw.v_look_findings" in sql:
            return self.findings
        return []


class StudioUnitCaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_u_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_case01_ask_labels_columns_marks_blanks_and_unread_cells(self):
        p = self.tmp / "tuition.csv"
        p.write_text("이름,과목,청구액,납부액,미납액,연락처\n박다솜,피아노,180000,,180000,010-0000-0101\n", encoding="utf-8")
        evs = _parse_events(p, ".csv", "tuition")
        sh = next(e for e in evs if e["t"] == "sheet")
        rows = [(e["r"], e["cells"]) for e in evs if e["t"] == "row"]
        # Add a second sheet with an unreadable cell (v=None, not merged) and an uncached formula
        conn = _AskStubConn([
            {"file": "tuition.csv", "sheet": sh["name"], "cols": sh["cols"], "rows": rows},
            {
                "file": "broken.xlsx",
                "sheet": "S1",
                "cols": [{"c": 1, "name": "이름"}, {"c": 2, "name": "읽기실패"}, {"c": 3, "name": "빈칸열"}, {"c": 4, "name": "수식열"}],
                "rows": [
                    (2, [
                        {"c": 1, "v": "최라온", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"c": 2, "v": None, "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        {"c": 4, "v": None, "f": None, "isf": True, "ism": False, "mr": None, "ish": False},
                    ])
                ],
            },
        ])
        res = lookmod.ask_import(conn, "00000000-0000-0000-0000-000000000001", "박다솜 수강료")
        row_txt = next(e["text"] for e in res["evidence"] if e["file"] == "tuition.csv" and e["row"] == 2)
        self.assertIn("이름: 박다솜", row_txt)
        self.assertIn("과목: 피아노", row_txt)
        self.assertIn("청구액: 180000", row_txt)
        self.assertIn("납부액: (빈칸)", row_txt)
        self.assertIn("미납액: 180000", row_txt)
        self.assertIn("연락처: 010-0000-0101", row_txt)
        self.assertNotIn("180000 | 180000", row_txt)

        res2 = lookmod.ask_import(conn, "00000000-0000-0000-0000-000000000001", "최라온")
        btxt = next(e["text"] for e in res2["evidence"] if e["file"] == "broken.xlsx")
        self.assertIn("빈칸열: (빈칸)", btxt)
        self.assertNotIn("읽기실패: (빈칸)", btxt)
        self.assertNotIn("수식열: (빈칸)", btxt)

    def test_case02_attendance_headers_weekdays_merged_title_and_headerless(self):
        # 1) Title + 번호,이름,1..31 + 80 students
        p1 = self.tmp / "att1.csv"
        lines = ["2026년 12월 출석부"]
        lines.append("번호,이름," + ",".join(str(d) for d in range(1, 32)))
        for i in range(1, 81):
            days = [""] * 31
            if i == 1:
                days[0], days[3], days[7] = "○", "×", "○"
            else:
                days[0] = "○"
            lines.append(f"{i},학생{i:02d}," + ",".join(days))
        p1.write_text("\n".join(lines) + "\n", encoding="utf-8")
        evs = _parse_events(p1, ".csv", "att1")
        sh = next(e for e in evs if e["t"] == "sheet")
        data_rows = [e for e in evs if e["t"] == "row" and not all(c["ish"] for c in e["cells"])]
        self.assertEqual(sh["hdr"], 2)
        self.assertEqual(len(data_rows), 80)
        self.assertEqual([c["name"] for c in sh["cols"]], ["번호", "이름"] + [str(d) for d in range(1, 32)])

        # Verify ask shows day 2 blank and day 4 as ×
        conn = _AskStubConn([{"file": "att1.csv", "sheet": sh["name"], "cols": sh["cols"], "rows": [(e["r"], e["cells"]) for e in evs if e["t"] == "row"]}])
        ask = lookmod.ask_import(conn, "00000000-0000-0000-0000-000000000001", "학생01")
        st1 = next(e["text"] for e in ask["evidence"] if e["row"] == 3)
        self.assertIn("1: ○", st1)
        self.assertIn("2: (빈칸)", st1)
        self.assertIn("4: ×", st1)
        self.assertIn("8: ○", st1)

        # 2) Same with weekday second header row AND merged title cells (both partial and full width)
        wds = ["화", "수", "목", "금", "토", "일", "월"]
        for merge_end_col, merge_ref in [(33, "A1:AG1"), (5, "A1:E1")]:
            rows_in = [
                (1, [{"r": 1, "c": 1, "v": "2026년 12월 출석부", "ism": True, "mr": merge_ref, "isf": False}]),
                (2, [{"r": 2, "c": 1, "v": "번호", "ism": False, "mr": None, "isf": False}, {"r": 2, "c": 2, "v": "이름", "ism": False, "mr": None, "isf": False}] +
                    [{"r": 2, "c": d + 2, "v": str(d), "ism": False, "mr": None, "isf": False} for d in range(1, 32)]),
                (3, [{"r": 3, "c": d + 2, "v": wds[(d - 1) % 7], "ism": False, "mr": None, "isf": False} for d in range(1, 32)]),
                (4, [{"r": 4, "c": 1, "v": "1", "ism": False, "mr": None, "isf": False}, {"r": 4, "c": 2, "v": "박다솜", "ism": False, "mr": None, "isf": False},
                     {"r": 4, "c": 3, "v": "○", "ism": False, "mr": None, "isf": False}, {"r": 4, "c": 6, "v": "×", "ism": False, "mr": None, "isf": False}]),
                (5, [{"r": 5, "c": 1, "v": "2", "ism": False, "mr": None, "isf": False}, {"r": 5, "c": 2, "v": "최라온", "ism": False, "mr": None, "isf": False},
                     {"r": 5, "c": 3, "v": "○", "ism": False, "mr": None, "isf": False}]),
            ]
            hdr, cols = parsemod._header_and_cols(rows_in, [(1, 1, 1, merge_end_col, merge_ref)])
            self.assertEqual(hdr, 3, merge_ref)
            self.assertEqual(cols[0]["name"], "번호")
            self.assertEqual(cols[1]["name"], "이름")
            self.assertTrue(cols[2]["name"].startswith("1"), cols[2])
            self.assertNotIn("출석부", cols[0]["name"])
            self.assertNotIn("출석부", cols[2]["name"])

        # 3) Headerless sheet stays without a header (hdr == 0)
        p_nohdr = self.tmp / "nohdr.csv"
        p_nohdr.write_text("박다솜,피아노,180000,010-0000-0101\n최라온,미술,200000,010-0000-0102\n", encoding="utf-8")
        evs_nh = _parse_events(p_nohdr, ".csv", "nohdr")
        sh_nh = next(e for e in evs_nh if e["t"] == "sheet")
        self.assertEqual(sh_nh["hdr"], 0)
        self.assertEqual(len([e for e in evs_nh if e["t"] == "row" and not any(c["ish"] for c in e["cells"])]), 2)

    def test_case03_preview_marks_row_count_as_guess_when_header_row_count_is_one(self):
        look_one = {
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [],
            "findings": [],
            "orphans": {"count": 0, "sha256s": [], "temp_files": []},
            "tables": [{"rel_path": "a.csv", "sheet_name": "a", "row_count": 80, "header_row_count": 1, "columns": [], "likely_keys": [], "truncated": False, "is_hidden": False}],
        }
        html_one = lookmod.render_look_html(look_one)
        self.assertRegex(html_one, r"행\s*80\s*(?:\(추정\)|추정)")
        sql = (Path(__file__).resolve().parent.parent / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertNotIn("s.header_row_count>1", sql)

    def test_case04_ask_korean_particles_and_name_ending_in_particle_syllable(self):
        rows = [(1, [{"c": 1, "v": "이름", "ish": True}, {"c": 2, "v": "과목", "ish": True}])]
        names = ["최라온", "김가은", "김가영", "박다솜"] + [f"학생{i:02d}" for i in range(1, 45)]
        for idx, nm in enumerate(names, 2):
            rows.append((idx, [{"c": 1, "v": nm, "ish": False}, {"c": 2, "v": "피아노", "ish": False}]))
        conn = _AskStubConn([{"file": "roster.csv", "sheet": "roster", "cols": [{"c": 1, "name": "이름"}, {"c": 2, "name": "과목"}], "rows": rows}])

        base_rows = [e["row"] for e in lookmod.ask_import(conn, "1", "최라온")["evidence"]]
        self.assertEqual(base_rows, [2])
        for q in ("최라온이", "최라온은", "최라온의", "최라온에게"):
            got = [e["row"] for e in lookmod.ask_import(conn, "1", q)["evidence"]]
            self.assertEqual(got, base_rows, q)

        gaeun = [e["row"] for e in lookmod.ask_import(conn, "1", "김가은")["evidence"]]
        self.assertIn(3, gaeun)
        self.assertNotIn(4, gaeun)  # must not falsely match 김가영

    def test_case05_purge_orphans_lock_dry_run_and_yes(self):
        fdir = self.tmp / "blobs"
        fdir.mkdir(mode=0o700)
        keep_sha = hashlib.sha256(b"keep").hexdigest()
        orph_sha = hashlib.sha256(b"orph").hexdigest()
        for sha, data in [(keep_sha, b"keep"), (orph_sha, b"orph")]:
            d = fdir / sha[:2]
            d.mkdir(mode=0o700, exist_ok=True)
            (d / sha).write_bytes(data)
        tmp_f = fdir / ".tmp.12345.deadbeef"
        tmp_f.write_bytes(b"partial")

        class _FakeConn:
            def __init__(self):
                self.sqls = []
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self): yield self
            def execute(self, sql, params=None): self.sqls.append(sql)
            def one(self, sql, params=None):
                self.sqls.append(sql)
                if "raw.orphan_blobs" in sql:
                    return ([s for s in params[0] if s != keep_sha],)
                return (None,)

        fake = _FakeConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "connect", return_value=fake):
            # Dry run without --yes: lists only, removes nothing
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = climod.main(["purge-orphans"])
            self.assertEqual(rc, 0)
            out_dry = buf.getvalue()
            self.assertIn(orph_sha, out_dry)
            self.assertIn(".tmp.12345.deadbeef", out_dry)
            self.assertTrue((fdir / orph_sha[:2] / orph_sha).exists())
            self.assertTrue(tmp_f.exists())
            self.assertTrue((fdir / keep_sha[:2] / keep_sha).exists())

            # With --yes: acquires same exclusive advisory lock as destroy, removes orphans + temps, keeps live
            fake.sqls.clear()
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc = climod.main(["purge-orphans", "--yes"])
            self.assertEqual(rc, 0)
            out_yes = buf2.getvalue()
            self.assertIn(orph_sha, out_yes)
            self.assertIn(".tmp.12345.deadbeef", out_yes)
            self.assertFalse((fdir / orph_sha[:2] / orph_sha).exists())
            self.assertFalse(tmp_f.exists())
            self.assertTrue((fdir / keep_sha[:2] / keep_sha).exists())
            self.assertTrue(any(f"pg_advisory_lock({climod._LOCK})" in s for s in fake.sqls), fake.sqls)
            self.assertTrue(any(f"pg_advisory_unlock({climod._LOCK})" in s for s in fake.sqls), fake.sqls)

    def test_case06_destroy_refreshes_stats_and_readme_mentions_wal_and_backups(self):
        repo = Path(__file__).resolve().parent.parent
        readme = (repo / "README.md").read_text(encoding="utf-8").lower()
        self.assertTrue("write-ahead log" in readme or "wal" in readme)
        self.assertIn("backup", readme)
        sql = (repo / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertIn("ANALYZE", sql)
        self.assertIn("pg_statistic", sql)

    def test_case07_serve_reads_each_request_404_empty_and_nonblocking(self):
        state = {"alive": True}
        sample_look = {
            "import": {"id": "imp-1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [], "tables": [], "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        }

        def fake_load(_conn, imp_id, _fdir=None):
            if imp_id == "imp-1" and state["alive"]:
                return sample_look
            raise SystemExit(f"import not found: {imp_id}")

        @contextmanager
        def fake_tx(_role):
            yield object()

        with mock.patch.object(climod, "_tx", side_effect=fake_tx), \
             mock.patch.object(climod, "load_look", side_effect=fake_load):
            srv = climod._make_serve_server("127.0.0.1", 0, "imp-1", None)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            idle = None
            try:
                # Hold an idle connection open without sending bytes
                idle = socket.create_connection(("127.0.0.1", port), timeout=2)
                # Another client must still get 200 immediately
                c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                c1.request("GET", "/")
                r1 = c1.getresponse()
                b1 = r1.read()
                c1.close()
                self.assertEqual(r1.status, 200)
                self.assertIn("들어온 자료 확인", b1.decode("utf-8"))

                # After destroy, next request must return 404 with empty body
                state["alive"] = False
                c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                c2.request("GET", "/")
                r2 = c2.getresponse()
                b2 = r2.read()
                c2.close()
                self.assertEqual(r2.status, 404)
                self.assertEqual(b2, b"")
            finally:
                if idle:
                    idle.close()
                srv.shutdown()
                srv.server_close()

            # Never existed import also starts and answers 404 without content
            srv2 = climod._make_serve_server("127.0.0.1", 0, "never-existed", None)
            port2 = srv2.server_address[1]
            t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
            t2.start()
            try:
                c3 = http.client.HTTPConnection("127.0.0.1", port2, timeout=2)
                c3.request("GET", "/")
                r3 = c3.getresponse()
                b3 = r3.read()
                c3.close()
                self.assertEqual(r3.status, 404)
                self.assertEqual(b3, b"")
            finally:
                srv2.shutdown()
                srv2.server_close()

    def test_case08_owner_only_permissions_and_lost_db_cleanup(self):
        old_umask = os.umask(0o000)
        self.addCleanup(os.umask, old_umask)
        fdir = self.tmp / "priv_blobs"
        src = self.tmp / "a.csv"
        src.write_text("이름,값\n박다솜,1\n", encoding="utf-8")

        sha, _, dst = parsemod.stream_store_file(src, fdir)
        self.assertEqual(stat.S_IMODE(os.stat(fdir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(dst.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o600)

        fast, nd_path, kill_err = parsemod.read_file_isolated(dst, "a.csv")
        try:
            self.assertIsNone(fast)
            self.assertIsNone(kill_err)
            self.assertEqual(stat.S_IMODE(os.stat(nd_path).st_mode), 0o600)
        finally:
            if nd_path:
                Path(nd_path).unlink(missing_ok=True)

        # look --html must be 0600 even under umask 0000
        out_html = self.tmp / "preview.html"
        sample_look = {
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [], "tables": [], "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        }
        @contextmanager
        def fake_tx(_role):
            yield object()
        with mock.patch.object(climod, "_tx", side_effect=fake_tx), \
             mock.patch.object(climod, "load_look", return_value=sample_look), \
             mock.patch("sys.stdout", io.StringIO()):
            climod.main(["look", "1", "--html", str(out_html)])
        self.assertEqual(stat.S_IMODE(os.stat(out_html).st_mode), 0o600)

        # Lost DB connection right at SAVEPOINT f_sp must leave no studio_nd_*.jsonl
        in_dir = self.tmp / "in_lost"
        in_dir.mkdir()
        (in_dir / "x.csv").write_text("이름,값\n박다솜,1\n", encoding="utf-8")
        before_nd = set(Path(tempfile.gettempdir()).glob("studio_nd_*.jsonl"))

        class _DropConn:
            def execute(self, sql, params=None):
                if "SAVEPOINT f_sp" in sql:
                    raise dbmod.PGError("08006", "unexpected EOF")
            def one(self, sql, params=None):
                if "open_import" in sql:
                    return ("00000000-0000-0000-0000-000000000099",)
                return (0, 0)

        @contextmanager
        def drop_tx(_role):
            yield _DropConn()

        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=drop_tx):
            with self.assertRaises(dbmod.PGError):
                climod.main(["intake", str(in_dir), "--json"])
        after_nd = set(Path(tempfile.gettempdir()).glob("studio_nd_*.jsonl"))
        self.assertEqual(after_nd - before_nd, set())

    def test_case09_android_kakaotalk_export_parsed_as_chat(self):
        p = self.tmp / "kakao_android.txt"
        p.write_text(
            "2026년 12월 4일 금요일\n"
            "2026년 12월 4일 오후 3:11, 박다솜 어머님 : 오늘 피아노 보강 되나요?\n"
            "5시 가능합니다\n"
            "2026년 12월 4일 오후 3:15, 원장 : 네 5시에 뵙겠습니다\n",
            encoding="utf-8",
        )
        evs = _parse_events(p, ".txt", "kakao_android")
        msgs = [e for e in evs if e["t"] == "msg"]
        done = evs[-1]
        self.assertEqual(done["kind"], "chat")
        self.assertEqual(done["read_status"], "read")
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["tm"], "2026년 12월 4일 오후 3:11")
        self.assertEqual(msgs[0]["s"], "박다솜 어머님")
        self.assertEqual(msgs[0]["b"], "오늘 피아노 보강 되나요?\n5시 가능합니다")
        self.assertEqual(msgs[1]["s"], "원장")
        self.assertEqual(msgs[1]["b"], "네 5시에 뵙겠습니다")

    def test_case10_cancel_request_on_interrupt_and_compare_timeout_keeps_import(self):
        # 1) Fake PG v3 TCP server verifying CancelRequest is sent when client aborts a running query
        cancel_seen = []
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", 0))
        port = srv_sock.getsockname()[1]
        srv_sock.listen(5)
        stop_ev = threading.Event()
        query_conn_holder = []

        def _pg_server():
            srv_sock.settimeout(0.2)
            while not stop_ev.is_set():
                try:
                    cs, _ = srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                def _handle(s):
                    try:
                        hdr = s.recv(8)
                        if len(hdr) < 8:
                            return
                        ln, code = struct.unpack("!II", hdr)
                        if code == 80877102:
                            rest = s.recv(8)
                            pid, key = struct.unpack("!II", rest)
                            cancel_seen.append((pid, key))
                            # Simulate backend aborting query on original connection
                            for qc in list(query_conn_holder):
                                try:
                                    err_b = b"C57014\x00Mcanceling statement\x00\x00"
                                    qc.sendall(b"E" + struct.pack("!I", len(err_b) + 4) + err_b + b"Z" + struct.pack("!I", 5) + b"I")
                                except OSError:
                                    pass
                            return
                        # Startup packet
                        rem = ln - 8
                        while rem > 0:
                            chunk = s.recv(rem)
                            if not chunk:
                                return
                            rem -= len(chunk)
                        # Send AuthOK + BackendKeyData(pid=4242, key=9999) + ReadyForQuery
                        s.sendall(
                            b"R" + struct.pack("!II", 8, 0)
                            + b"K" + struct.pack("!III", 12, 4242, 9999)
                            + b"Z" + struct.pack("!I", 5) + b"I"
                        )
                        query_conn_holder.append(s)
                        while not stop_ev.is_set():
                            t = s.recv(1)
                            if not t or t == b"X":
                                break
                            mlen = struct.unpack("!I", s.recv(4))[0] - 4
                            body = b""
                            while len(body) < mlen:
                                body += s.recv(mlen - len(body))
                            if b"SET client_connection_check_interval" in body:
                                s.sendall(b"C" + struct.pack("!I", 8) + b"SET\x00" + b"Z" + struct.pack("!I", 5) + b"I")
                            else:
                                # Block simulating long-running query until cancel arrives
                                stop_ev.wait(5)
                                break
                    except OSError:
                        pass
                    finally:
                        s.close()
                threading.Thread(target=_handle, args=(cs,), daemon=True).start()

        th = threading.Thread(target=_pg_server, daemon=True)
        th.start()
        try:
            with mock.patch.dict(os.environ, {"STUDIO_DB_TIMEOUT": "1"}):
                with self.assertRaises((TimeoutError, socket.timeout)):
                    with dbmod.connect(f"postgres://u:p@127.0.0.1:{port}/db") as conn:
                        conn.query("SELECT pg_sleep(60)")
            self.assertEqual(cancel_seen, [(4242, 9999)])
        finally:
            stop_ev.set()
            srv_sock.close()
            th.join(timeout=2)

        # 2) Analysis timeout keeps import and adds Korean finding
        in_dir = self.tmp / "in_tmo"
        in_dir.mkdir()
        (in_dir / "a.csv").write_text("이름,값\n박다솜,1\n", encoding="utf-8")
        fdir = self.tmp / "blobs_tmo"
        findings_added = []

        class _TimeoutConn:
            def __init__(self):
                self.phase = "all"
            def execute(self, sql, params=None):
                if "studio.analyze_phase" in sql and params:
                    self.phase = params[0]
                elif "raw.analyze_import" in sql and self.phase == "compare":
                    raise dbmod.PGError("57014", "canceling statement due to statement timeout")
                elif "raw.add_finding" in sql:
                    findings_added.append((sql, params[1] if len(params) == 3 else params[3]))
            def one(self, sql, params=None):
                if "open_import" in sql:
                    return ("00000000-0000-0000-0000-000000000077",)
                if "raw.add_file" in sql:
                    return (1,)
                if "raw.add_sheet" in sql:
                    return (1,)
                if "v_look_tables" in sql:
                    return (1, len(findings_added))
                return (0,)

        tconn = _TimeoutConn()
        @contextmanager
        def tmo_tx(_role):
            yield tconn

        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=tmo_tx), \
             mock.patch("sys.stdout", buf):
            rc = climod.main(["intake", str(in_dir), "--json"])
        self.assertEqual(rc, 0)
        rep = json.loads(buf.getvalue())
        self.assertEqual(rep["state"], "open")
        self.assertTrue(any("비교" in sm and ("완료" in sm or "끝나지" in sm or "중단" in sm) for _, sm in findings_added), findings_added)

    def test_case11_korean_reasons_korean_finding_kinds_hidden_sheet_and_export_unknown(self):
        look = {
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [
                {"rel_path": "묶음.zip", "sha256": "a" * 64, "size_bytes": 10, "kind": "archive", "read_status": "kept, not read", "read_reason": "archive not unpacked", "file_mtime": None, "taken_at": None, "place_status": "absent"},
                {"rel_path": "매크로.xlsm", "sha256": "b" * 64, "size_bytes": 10, "kind": "other", "read_status": "kept, not read", "read_reason": "macro not run", "file_mtime": None, "taken_at": None, "place_status": "absent"},
                {"rel_path": "깨짐.csv", "sha256": "c" * 64, "size_bytes": 10, "kind": "spreadsheet", "read_status": "kept, not read", "read_reason": "damaged or unsupported text encoding", "file_mtime": None, "taken_at": None, "place_status": "absent"},
            ],
            "tables": [
                {"rel_path": "장부.xlsx", "sheet_name": "숨겨진시트", "row_count": 3, "header_row_count": 1, "columns": [], "likely_keys": [], "truncated": False, "is_hidden": True},
            ],
            "findings": [
                {"kind": "contradiction", "is_guess": True, "summary": "값 충돌 예시", "detail": {}},
                {"kind": "not_read", "is_guess": False, "summary": "묶음.zip", "detail": {}},
                {"kind": "duplicate_row", "is_guess": False, "summary": "중복 예시", "detail": {}},
                {"kind": "empty", "is_guess": False, "summary": "빈 열 예시", "detail": {}},
            ],
            "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        }
        html_out = lookmod.render_look_html(look)
        # Reasons in Korean
        self.assertIn("압축", html_out)
        self.assertIn("매크로", html_out)
        self.assertIn("인코딩", html_out)
        # Finding kinds in Korean, not raw English keys
        for raw_kind in ("[contradiction]", "[not_read]", "[duplicate_row]", "[empty]"):
            self.assertNotIn(raw_kind, html_out)
        self.assertIn("값 충돌", html_out)
        self.assertIn("읽지 않음", html_out)
        self.assertIn("중복 행", html_out)
        self.assertIn("빈 곳", html_out)
        # Hidden sheet marked hidden
        self.assertIn("숨김", html_out)

        # export with unknown import id ends with an error and does not create dest
        class _EmptyConn:
            def one(self, sql, params=None): return None
            def query(self, sql, params=None): return []
        @contextmanager
        def empty_tx(_role):
            yield _EmptyConn()
        dest = self.tmp / "exp_unknown"
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.tmp), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=empty_tx):
            with self.assertRaises(SystemExit):
                climod.main(["export", "00000000-0000-0000-0000-000000000000", str(dest)])
        self.assertFalse(dest.exists())

    def test_case12_header_regression_checks(self):
        # two_hdr.xlsx (merged 2-row header)
        two_hdr = [
            (1, [{"c": 1, "v": "이름", "ism": True, "mr": "A1:A2", "isf": False}, {"c": 2, "v": "3월", "ism": True, "mr": "B1:C1", "isf": False}, {"c": 4, "v": "4월", "ism": True, "mr": "D1:E1", "isf": False}]),
            (2, [{"c": 2, "v": "출석", "ism": False, "mr": None, "isf": False}, {"c": 3, "v": "금액", "ism": False, "mr": None, "isf": False}, {"c": 4, "v": "출석", "ism": False, "mr": None, "isf": False}, {"c": 5, "v": "금액", "ism": False, "mr": None, "isf": False}]),
            (3, [{"c": 1, "v": "가", "ism": False, "mr": None, "isf": False}, {"c": 2, "v": "1회", "ism": False, "mr": None, "isf": False}, {"c": 3, "v": "100", "ism": False, "mr": None, "isf": False}]),
        ]
        hdr, cols = parsemod._header_and_cols(two_hdr, [(1, 1, 2, 1, "A1:A2"), (1, 2, 1, 3, "B1:C1"), (1, 4, 1, 5, "D1:E1")])
        self.assertEqual(hdr, 2)
        self.assertEqual([c["name"] for c in cols], ["이름", "3월 / 출석", "3월 / 금액", "4월 / 출석", "4월 / 금액"])

        # fourcol.csv: a,b,c,d / 1,2,3,4 / 5,6,7,8 -> hdr=1
        fourcol = [
            (1, [{"c": i, "v": ch, "ism": False, "mr": None, "isf": False} for i, ch in enumerate(["a", "b", "c", "d"], 1)]),
            (2, [{"c": i, "v": str(i), "ism": False, "mr": None, "isf": False} for i in range(1, 5)]),
            (3, [{"c": i, "v": str(i + 4), "ism": False, "mr": None, "isf": False} for i in range(1, 5)]),
        ]
        self.assertEqual(parsemod._header_and_cols(fourcol, [])[0], 1)

        # huge_merge: k,v / a,1 with A1:XFD1048576 -> hdr=1
        huge = [
            (1, [{"c": 1, "v": "k", "ism": True, "mr": "A1:XFD1048576", "isf": False}, {"c": 2, "v": "v", "ism": True, "mr": "A1:XFD1048576", "isf": False}]),
            (2, [{"c": 1, "v": "a", "ism": True, "mr": "A1:XFD1048576", "isf": False}, {"c": 2, "v": "1", "ism": True, "mr": "A1:XFD1048576", "isf": False}]),
        ]
        self.assertEqual(parsemod._header_and_cols(huge, [(1, 1, 1048576, 16384, "A1:XFD1048576")])[0], 1)

        # datatable: ["이름"] / ["가", "=TABLE(A1,A2)"] -> hdr=1
        dt = [
            (1, [{"c": 1, "v": "이름", "ism": False, "mr": None, "isf": False}]),
            (2, [{"c": 1, "v": "가", "ism": False, "mr": None, "isf": False}, {"c": 2, "v": "42", "ism": False, "mr": None, "isf": True}]),
        ]
        self.assertEqual(parsemod._header_and_cols(dt, [])[0], 1)

        # attendance without title row: 번호,이름,1..31 / 화,수,목... / 1,박다솜,○... -> hdr=2
        wds = ["화", "수", "목", "금", "토", "일", "월"]
        att_nt = [
            (1, [{"c": 1, "v": "번호", "ism": False, "mr": None, "isf": False}, {"c": 2, "v": "이름", "ism": False, "mr": None, "isf": False}] +
                [{"c": d + 2, "v": str(d), "ism": False, "mr": None, "isf": False} for d in range(1, 32)]),
            (2, [{"c": d + 2, "v": wds[(d - 1) % 7], "ism": False, "mr": None, "isf": False} for d in range(1, 32)]),
            (3, [{"c": 1, "v": "1", "ism": False, "mr": None, "isf": False}, {"c": 2, "v": "박다솜", "ism": False, "mr": None, "isf": False}, {"c": 3, "v": "○", "ism": False, "mr": None, "isf": False}]),
        ]
        hdr_nt, cols_nt = parsemod._header_and_cols(att_nt, [])
        self.assertEqual(hdr_nt, 2)
        self.assertEqual(cols_nt[0]["name"], "번호")
        self.assertEqual(cols_nt[1]["name"], "이름")
        self.assertEqual(cols_nt[2]["name"], "1 / 화")


if __name__ == "__main__":
    unittest.main()
