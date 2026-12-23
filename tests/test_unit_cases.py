import fcntl, hashlib, http.client, io, json, os, re, shutil, signal, socket, stat, struct, subprocess, sys, tempfile, threading, time, unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock
from studio import cli as climod, db as dbmod, look as lookmod, parse as parsemod

_REPO = Path(__file__).resolve().parent.parent


def _col_let(n: int) -> str:
    return "" if n <= 0 else _col_let((n - 1) // 26) + chr(65 + (n - 1) % 26)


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
            has_dec = "header_decided_at" in sql
            out = []
            for s in self.sheets:
                decided = s.get("decided", False)
                hrows = s.get("header_rows", [])
                has_hdr = decided and bool(hrows)
                max_h = max(hrows) if has_hdr else 0
                cols = s["cols"]
                for rn, cells in s["rows"]:
                    by_c = {c["c"]: c for c in cells}
                    is_hdr = has_hdr and rn <= max_h
                    parts = []
                    for col in cols:
                        let = _col_let(col["c"])
                        nm = col["name"]
                        is_named = col.get("is_named", has_hdr and nm != let)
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
                        lbl = f"{let} {nm}" if (has_hdr and not is_hdr and is_named and nm != let) else let
                        parts.append(f"{lbl}: {val}")
                    txt = " | ".join(parts)
                    out.append((s["file"], s["sheet"], rn, decided, txt) if has_dec else (s["file"], s["sheet"], rn, txt))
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

    def test_case01_ask_before_and_after_header_decision_blanks_and_unread(self):
        # Undecided sheet: letter alone ("A: 나래솔 | B: (빈칸) | C: ×"), "제목줄 미정", first 6 rows carried ONCE
        rows_att = [
            (1, [{"c": 1, "v": "12월 출석부"}]),
            (2, [{"c": 1, "v": "번호"}, {"c": 2, "v": "이름"}, {"c": 3, "v": "9일"}]),
            (3, [{"c": 1, "v": "1"}, {"c": 2, "v": "나래솔"}, {"c": 3, "v": "×"}]),
            (4, [{"c": 1, "v": "2"}, {"c": 2, "v": "다솜"}, {"c": 3, "v": "○"}]),
            (5, [{"c": 1, "v": "3"}, {"c": 2, "v": "나래솔"}, {"c": 3, "v": "○"}]),
            (6, [{"c": 1, "v": "4"}, {"c": 2, "v": "라온"}, {"c": 3, "v": "○"}]),
            (7, [{"c": 1, "v": "5"}, {"c": 2, "v": "시우"}, {"c": 3, "v": "×"}]),
        ]
        cols_raw = [{"c": 1, "name": "A"}, {"c": 2, "name": "B"}, {"c": 3, "name": "C"}]
        conn_undec = _AskStubConn([
            {"file": "att.xlsx", "sheet": "출석", "decided": False, "cols": cols_raw, "rows": rows_att},
            {
                "file": "broken.xlsx",
                "sheet": "S1",
                "decided": True,
                "header_rows": [1],
                "cols": [
                    {"c": 1, "name": "이름", "is_named": True},
                    {"c": 2, "name": "읽기실패", "is_named": True},
                    {"c": 3, "name": "C", "is_named": False},
                    {"c": 4, "name": "수식열", "is_named": True},
                ],
                "rows": [
                    (2, [
                        {"c": 1, "v": "최라온", "f": None, "isf": False, "ism": False, "mr": None},
                        {"c": 2, "v": None, "f": None, "isf": False, "ism": False, "mr": None},
                        {"c": 4, "v": None, "f": None, "isf": True, "ism": False, "mr": None},
                    ])
                ],
            },
        ])
        res = lookmod.ask_import(conn_undec, "00000000-0000-0000-0000-000000000001", "나래솔")
        att_evs = [e for e in res["evidence"] if e["file"] == "att.xlsx"]
        self.assertGreaterEqual(len(att_evs), 2)
        self.assertIn("A: 1 | B: 나래솔 | C: ×", att_evs[0]["text"])
        self.assertEqual(att_evs[0].get("header_status"), "제목줄 미정")
        # First 6 rows carried ONCE per undecided sheet
        with_top = [e for e in att_evs if "sheet_top_rows" in e]
        self.assertEqual(len(with_top), 1)
        self.assertEqual(len(with_top[0]["sheet_top_rows"]), 6)
        self.assertEqual([r["row"] for r in with_top[0]["sheet_top_rows"]], [1, 2, 3, 4, 5, 6])

        # After header decision: letter AND name ("C 9일: ×"), no "제목줄 미정", no sheet_top_rows
        cols_dec = [
            {"c": 1, "name": "번호", "is_named": True},
            {"c": 2, "name": "이름", "is_named": True},
            {"c": 3, "name": "9일", "is_named": True},
        ]
        conn_dec = _AskStubConn([
            {"file": "att.xlsx", "sheet": "출석", "decided": True, "header_rows": [2], "cols": cols_dec, "rows": rows_att}
        ])
        res_dec = lookmod.ask_import(conn_dec, "00000000-0000-0000-0000-000000000001", "나래솔")
        ev3 = next(e for e in res_dec["evidence"] if e["row"] == 3)
        self.assertIn("A 번호: 1 | B 이름: 나래솔 | C 9일: ×", ev3["text"])
        self.assertNotIn("header_status", ev3)
        self.assertNotIn("sheet_top_rows", ev3)

        # Unreadable cells vs blank cells, and blank header cell uses letter alone (no "C C:")
        res2 = lookmod.ask_import(conn_undec, "00000000-0000-0000-0000-000000000001", "최라온")
        btxt = next(e["text"] for e in res2["evidence"] if e["file"] == "broken.xlsx")
        self.assertIn("A 이름: 최라온", btxt)
        self.assertIn("C: (빈칸)", btxt)
        self.assertNotIn("C C:", btxt)
        self.assertIn("B 읽기실패: (읽지 못함)", btxt)
        self.assertIn("D 수식열: (읽지 못함)", btxt)

    def test_case02_no_header_guess_five_academy_sheets_and_preview(self):
        # Requirement 5: _header_and_cols is removed
        self.assertFalse(hasattr(parsemod, "_header_and_cols"))

        # All 5 academy sheet cases produce hdr=0, cols=[], ish=False after parse (no code guesses headers)
        cases = {
            "lesson_att.csv": "2026년 12월 출석부\n번호,이름,2,4,9,11\n1,나래솔,○,,×,○\n2,다솜,○,○,○,\n",
            "merged_ban.csv": "반,이름,과목\n피아노반,나래솔,피아노\n,다솜,피아노\n",
            "title_director.csv": "2026년 12월 원생\n담당: 원장\n이름,과목,금액\n나래솔,피아노,180000\n다솜,미술,200000\n",
            "no_header_list.csv": "나래솔,피아노,화목\n다솜,미술,월수\n라온,바이올린,금\n",
            "recurring_word.csv": "구분,이름,비고\n신규,나래솔,비고\n재원,다솜,정상\n",
        }
        student_names = ("나래솔", "다솜", "라온")
        for fn, body in cases.items():
            p = self.tmp / fn
            p.write_text(body, encoding="utf-8")
            evs = _parse_events(p, ".csv", p.stem)
            sh = next(e for e in evs if e["t"] == "sheet")
            rows = [e for e in evs if e["t"] == "row"]
            self.assertEqual(sh["hdr"], 0, fn)
            self.assertEqual(sh["cols"], [], fn)
            for r in rows:
                for c in r["cells"]:
                    self.assertFalse(c["ish"], fn)

        # Preview before decision: shows first 6 rows as they stand with row numbers & A,B,C,
        # merged/blank marked, "내용이 있는 줄 수", "제목줄 미정", never student name as col name or "추정" of headers
        look_before = {
            "import": {"id": "1", "state": "open", "purpose": "첫 폴더", "actor": "원장"},
            "files": [], "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
            "tables": [{
                "rel_path": "merged_ban.xlsx", "sheet_name": "명단", "row_count": 3, "header_row_count": 0,
                "header_rows": None, "header_decided_by": None, "header_decided_at": None,
                "columns": [{"col": "A", "name": "A", "filled": 1.0, "blanks": 0, "kind": "text"},
                            {"col": "B", "name": "B", "filled": 1.0, "blanks": 0, "kind": "text"}],
                "likely_keys": [], "truncated": False, "is_hidden": False,
                "preview_rows": [
                    {"row": 1, "cells": [{"col": "A", "text": "반"}, {"col": "B", "text": "이름"}]},
                    {"row": 2, "cells": [{"col": "A", "text": "피아노반"}, {"col": "B", "text": "나래솔"}]},
                    {"row": 3, "cells": [{"col": "A", "text": "(병합 A2:A3)"}, {"col": "B", "text": "다솜"}]},
                ],
            }],
        }
        html_before = lookmod.render_look_html(look_before)
        self.assertIn("내용이 있는 줄 수", html_before)
        self.assertIn("제목줄 미정", html_before)
        self.assertIn("(병합 A2:A3)", html_before)
        self.assertIn("<th>A</th>", html_before)
        self.assertIn("<th>B</th>", html_before)
        self.assertNotIn("머리글", html_before)
        self.assertNotIn("학생 수", html_before)
        self.assertNotIn("레코드", html_before)
        for nm in student_names:
            self.assertNotIn(f"<th>{nm}</th>", html_before)

        # Preview after decision: shows who & when ("사람 결정"), decided rows, and content row count below
        look_after = {
            **look_before,
            "tables": [{
                **look_before["tables"][0],
                "row_count": 2, "header_row_count": 1,
                "header_rows": [1], "header_decided_by": "원장", "header_decided_at": "2026-12-25T09:00:00+09:00",
                "columns": [{"col": "A", "name": "반", "filled": 0.5, "blanks": 1, "kind": "text"},
                            {"col": "B", "name": "이름", "filled": 1.0, "blanks": 0, "kind": "text"}],
                "likely_keys": ["이름"],
            }],
        }
        html_after = lookmod.render_look_html(look_after)
        self.assertIn("원장", html_after)
        self.assertIn("2026-12-25", html_after)
        self.assertIn("A 반", html_after)
        self.assertIn("B 이름", html_after)
        self.assertNotIn("제목줄 미정", html_after)

    def test_case03_header_spec_parsing_and_unknown_ids_korean_no_traceback(self):
        self.assertEqual(climod._parse_header_spec("2"), [2])
        self.assertEqual(climod._parse_header_spec("2-3"), [2, 3])
        self.assertEqual(climod._parse_header_spec("none"), [])
        self.assertEqual(climod._parse_header_spec("NONE"), [])
        for bad in ("0", "-1", "3-2", "abc", ""):
            with self.assertRaises(SystemExit) as se:
                climod._parse_header_spec(bad)
            self.assertIn("제목줄", str(se.exception))

        # abort, destroy, header with unknown id (both non-UUID and missing UUID) -> 1 Korean line, no traceback
        for cmd in (
            ["abort", "not-a-uuid"],
            ["destroy", "not-a-uuid"],
            ["header", "not-a-uuid", "a.csv", "a", "1"],
            ["abort", "00000000-0000-0000-0000-000000000000"],
            ["destroy", "00000000-0000-0000-0000-000000000000"],
            ["header", "00000000-0000-0000-0000-000000000000", "a.csv", "a", "1"],
        ):
            code = (
                "import os, sys\n"
                "from contextlib import contextmanager\n"
                "from unittest import mock\n"
                "from studio import cli, db\n"
                "class _C:\n"
                "    def __enter__(self): return self\n"
                "    def __exit__(self, *_): pass\n"
                "    @contextmanager\n"
                "    def tx(self): yield self\n"
                "    def execute(self, s, p=None): pass\n"
                "    def one(self, s, p=None):\n"
                "        if 'not-a-uuid' in str(p): raise db.PGError('22P02', 'invalid input syntax for type uuid')\n"
                "        raise db.PGError('P0002', 'import_not_found')\n"
                "with mock.patch.object(cli, 'connect', return_value=_C()):\n"
                f"    raise SystemExit(cli.main({cmd!r}))\n"
            )
            env = {**os.environ, "DATABASE_URL": "postgres://x/y", "STUDIO_FILES": str(self.tmp)}
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=str(_REPO))
            self.assertNotEqual(r.returncode, 0, cmd)
            self.assertEqual(r.stdout.strip(), "", cmd)
            self.assertNotIn("Traceback", r.stderr, cmd)
            lines = [ln for ln in r.stderr.splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (cmd, r.stderr))
            self.assertTrue(re.search(r"[가-힣]", lines[0]), (cmd, lines))

    def test_case04_ask_korean_particles_and_name_ending_in_particle_syllable(self):
        rows = [(1, [{"c": 1, "v": "이름"}, {"c": 2, "v": "과목"}])]
        names = ["최라온", "김가은", "김가영", "박다솜"] + [f"학생{i:02d}" for i in range(1, 45)]
        for idx, nm in enumerate(names, 2):
            rows.append((idx, [{"c": 1, "v": nm}, {"c": 2, "v": "피아노"}]))
        conn = _AskStubConn([{
            "file": "roster.csv", "sheet": "roster", "decided": True, "header_rows": [1],
            "cols": [{"c": 1, "name": "이름", "is_named": True}, {"c": 2, "name": "과목", "is_named": True}],
            "rows": rows,
        }])

        base_rows = [e["row"] for e in lookmod.ask_import(conn, "1", "최라온")["evidence"]]
        self.assertEqual(base_rows, [2])
        for q in ("최라온이", "최라온은", "최라온의", "최라온에게"):
            got = [e["row"] for e in lookmod.ask_import(conn, "1", q)["evidence"]]
            self.assertEqual(got, base_rows, q)

        gaeun = [e["row"] for e in lookmod.ask_import(conn, "1", "김가은")["evidence"]]
        self.assertIn(3, gaeun)
        self.assertNotIn(4, gaeun)  # must not falsely match 김가영

    def test_case05_purge_orphans_lock_reader_files_dry_run_yes_and_vacuum(self):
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
        # Reader temp files: one leftover (unlocked), one belonging to a live load (flock-locked)
        rdir = fdir / parsemod.READER_TMP_DIR
        rdir.mkdir(mode=0o700)
        dead_nd = rdir / "nd_99999_dead.jsonl"
        dead_nd.write_text('{"t":"row","v":"leftover"}\n', encoding="utf-8")
        live_nd = rdir / "nd_11111_live.jsonl"
        live_nd.write_text('{"t":"row","v":"running"}\n', encoding="utf-8")
        live_fd = os.open(live_nd, os.O_RDWR)
        self.addCleanup(os.close, live_fd)
        fcntl.flock(live_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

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
            # Dry run without --yes: lists orphan blob, .tmp, and dead reader file; NEVER live reader file
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = climod.main(["purge-orphans"])
            self.assertEqual(rc, 0)
            out_dry = buf.getvalue()
            self.assertIn(orph_sha, out_dry)
            self.assertIn(".tmp.12345.deadbeef", out_dry)
            self.assertIn("nd_99999_dead.jsonl", out_dry)
            self.assertNotIn("nd_11111_live.jsonl", out_dry)
            self.assertTrue(dead_nd.exists() and live_nd.exists())

            # With --yes: removes orphans + dead reader file, keeps live blob & live reader file, vacuums raw tables
            fake.sqls.clear()
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc = climod.main(["purge-orphans", "--yes"])
            self.assertEqual(rc, 0)
            out_yes = buf2.getvalue()
            self.assertIn(orph_sha, out_yes)
            self.assertIn("nd_99999_dead.jsonl", out_yes)
            self.assertNotIn("nd_11111_live.jsonl", out_yes)
            self.assertFalse((fdir / orph_sha[:2] / orph_sha).exists())
            self.assertFalse(tmp_f.exists())
            self.assertFalse(dead_nd.exists())
            self.assertTrue((fdir / keep_sha[:2] / keep_sha).exists())
            self.assertTrue(live_nd.exists())
            self.assertTrue(any(f"pg_advisory_lock({climod._LOCK})" in s for s in fake.sqls), fake.sqls)
            self.assertTrue(any(f"pg_advisory_unlock({climod._LOCK})" in s for s in fake.sqls), fake.sqls)
            self.assertTrue(any("VACUUM raw.cell" in s for s in fake.sqls), fake.sqls)

    def test_case06_set_statistics_zero_vacuum_on_destroy_and_readme_traces(self):
        readme = (_REPO / "README.md").read_text(encoding="utf-8").lower()
        self.assertTrue("write-ahead log" in readme or "wal" in readme)
        self.assertIn("backup", readme)
        self.assertTrue("vacuum" in readme or "heap" in readme)
        sql = (_REPO / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertIn("SET STATISTICS 0", sql)
        self.assertNotIn("pg_statistic", sql)
        self.assertNotIn("CREATE OR REPLACE FUNCTION raw._refresh_table_stats", sql)

        # destroy vacuums raw tables outside the transaction
        class _DestroyConn:
            def __init__(self):
                self.in_tx = False
                self.vacuums = []
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self):
                self.in_tx = True
                try: yield self
                finally: self.in_tx = False
            def execute(self, sql, params=None):
                if sql.startswith("VACUUM "):
                    assert not self.in_tx, "VACUUM must not run inside a transaction"
                    self.vacuums.append(sql)
            def one(self, sql, params=None):
                return ({"import_id": params[0], "unreferenced_sha256s": []},)

        dc = _DestroyConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.tmp), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "connect", return_value=dc), \
             mock.patch("sys.stdout", io.StringIO()):
            rc = climod.main(["destroy", "00000000-0000-0000-0000-000000000001"])
        self.assertEqual(rc, 0)
        self.assertIn("VACUUM raw.cell", dc.vacuums)
        self.assertIn("VACUUM raw.look_table", dc.vacuums)

    def test_case07_serve_reads_each_request_404_empty_and_nonblocking(self):
        state = {"alive": True}
        sample_look = {
            "import": {"id": "imp-1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [], "tables": [], "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        }

        def fake_load(_conn, imp_id, _fdir=None):
            if imp_id == "imp-1" and state["alive"]:
                return sample_look
            raise SystemExit(f"가져오기 기록을 찾을 수 없습니다: {imp_id}")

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
                idle = socket.create_connection(("127.0.0.1", port), timeout=2)
                c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                c1.request("GET", "/")
                r1 = c1.getresponse()
                b1 = r1.read()
                c1.close()
                self.assertEqual(r1.status, 200)
                self.assertIn("들어온 자료 확인", b1.decode("utf-8"))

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

    def test_case08_owner_only_permissions_reader_tmp_sighup_kill9_and_lost_db(self):
        old_umask = os.umask(0o000)
        self.addCleanup(os.umask, old_umask)
        fdir = self.tmp / "priv_blobs"
        src = self.tmp / "a.csv"
        marker = "비밀학생_KILL9_TEST_7721"
        src.write_text(f"이름,값\n{marker},1\n", encoding="utf-8")

        sha, _, dst = parsemod.stream_store_file(src, fdir)
        self.assertEqual(stat.S_IMODE(os.stat(fdir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(dst.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o600)

        # Reader temp files live below STUDIO_FILES in a 0700 dir with 0600 files (not in /tmp)
        before_sys_tmp = set(Path(tempfile.gettempdir()).glob("*studio*"))
        fast, nd_path, kill_err = parsemod.read_file_isolated(dst, "a.csv", fdir)
        try:
            self.assertIsNone(fast)
            self.assertIsNone(kill_err)
            nd_p = Path(nd_path)
            self.assertEqual(nd_p.parent, fdir / parsemod.READER_TMP_DIR)
            self.assertEqual(stat.S_IMODE(os.stat(nd_p.parent).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(nd_p).st_mode), 0o600)
            self.assertEqual(set(Path(tempfile.gettempdir()).glob("*studio*")) - before_sys_tmp, set())
        finally:
            parsemod.release_reader_tmp(nd_path)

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

        # SIGHUP during intake cleans up reader temp file like SIGTERM
        in_dir = self.tmp / "in_hup"
        in_dir.mkdir()
        (in_dir / "x.csv").write_text(f"이름,값\n{marker},1\n", encoding="utf-8")
        class _HupConn:
            def execute(self, sql, params=None): pass
            def one(self, sql, params=None):
                if "open_import" in sql: return ("00000000-0000-0000-0000-000000000099",)
                return (0, 0)
        @contextmanager
        def hup_tx(_role): yield _HupConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=hup_tx), \
             mock.patch("studio.parse.time.sleep", side_effect=lambda _t: os.kill(os.getpid(), signal.SIGHUP)):
            with self.assertRaises(SystemExit) as se:
                climod.main(["intake", str(in_dir), "--json"])
            self.assertEqual(se.exception.code, 129)
        rdir = fdir / parsemod.READER_TMP_DIR
        self.assertEqual(list(rdir.glob("*")) if rdir.exists() else [], [])

        # Lost DB connection at SAVEPOINT f_sp leaves no reader temp file
        class _DropConn:
            def execute(self, sql, params=None):
                if "SAVEPOINT f_sp" in sql:
                    raise dbmod.PGError("08006", "unexpected EOF")
            def one(self, sql, params=None):
                if "open_import" in sql: return ("00000000-0000-0000-0000-000000000099",)
                return (0, 0)
        @contextmanager
        def drop_tx(_role): yield _DropConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=drop_tx):
            with self.assertRaises(dbmod.PGError):
                climod.main(["intake", str(in_dir), "--json"])
        self.assertEqual(list(rdir.glob("*")) if rdir.exists() else [], [])

        # kill -9 during reading -> reader file left in STUDIO_FILES/.reader_tmp (not /tmp),
        # then purge-orphans --yes leaves no file containing marker anywhere under STUDIO_FILES or /tmp
        fdir_k9 = self.tmp / "k9_blobs"
        big_csv = self.tmp / "k9.csv"
        big_csv.write_text("이름,값\n" + "".join(f"{marker}_{i},{i}\n" for i in range(500)), encoding="utf-8")
        _, _, k9_blob = parsemod.stream_store_file(big_csv, fdir_k9)
        before_tmp = set(Path(tempfile.gettempdir()).iterdir())
        probe_py = (
            "import os, time\n"
            "from pathlib import Path\n"
            "from studio import parse\n"
            "orig = parse._child_parse\n"
            "def slow(p, e, s, fp):\n"
            "    orig(p, e, s, fp)\n"
            "    time.sleep(30)\n"
            "parse._child_parse = slow\n"
            f"parse.read_file_isolated(Path({str(k9_blob)!r}), 'k9.csv', Path({str(fdir_k9)!r}))\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", probe_py], cwd=str(_REPO), env={**os.environ, "STUDIO_FILES": str(fdir_k9)})
        rdir_k9 = fdir_k9 / parsemod.READER_TMP_DIR
        try:
            deadline = time.monotonic() + 5.0
            nd_files = []
            while time.monotonic() < deadline:
                nd_files = list(rdir_k9.glob("*.jsonl")) if rdir_k9.exists() else []
                if nd_files and nd_files[0].stat().st_size > 0:
                    break
                time.sleep(0.02)
            self.assertTrue(nd_files, "reader temp file never created")
            # While running, find_orphans must NOT list the live reader file
            class _NoOrphConn:
                def one(self, sql, params=None): return (params[0],)
            live_orph = lookmod.find_orphans(_NoOrphConn(), fdir_k9)
            self.assertEqual(live_orph["temp_files"], [])
            # Now kill -9 parent during reading
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
            time.sleep(0.1)
        finally:
            if proc.poll() is None:
                proc.kill(); proc.wait()

        # After kill -9, purge-orphans --yes cleans both blob and reader temp file
        class _PurgeAllConn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self): yield self
            def execute(self, sql, params=None): pass
            def one(self, sql, params=None): return (params[0],)
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir_k9), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "connect", return_value=_PurgeAllConn()), \
             mock.patch("sys.stdout", io.StringIO()):
            climod.main(["purge-orphans", "--yes"])
        # Zero files with marker anywhere below STUDIO_FILES or newly created in /tmp
        for p in fdir_k9.rglob("*"):
            if p.is_file():
                self.assertNotIn(marker.encode(), p.read_bytes(), p)
        for p in set(Path(tempfile.gettempdir()).iterdir()) - before_tmp:
            if p.is_file():
                self.assertNotIn(marker.encode(), p.read_bytes(), p)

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

    def test_case10_cancel_request_compare_timeout_on_header_and_test17_probe_syntax(self):
        # Verify tests/test_intake.py test_17 probe compiles cleanly (Requirement 8)
        src_intake = (_REPO / "tests" / "test_intake.py").read_text(encoding="utf-8")
        m = re.search(r"def test_17_.*?(?=\n    def |\Z)", src_intake, re.S)
        self.assertIsNotNone(m)
        self.assertNotIn("; with connect(", m.group(0))
        self.assertNotIn("); \"", m.group(0))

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
                            for qc in list(query_conn_holder):
                                try:
                                    err_b = b"C57014\x00Mcanceling statement\x00\x00"
                                    qc.sendall(b"E" + struct.pack("!I", len(err_b) + 4) + err_b + b"Z" + struct.pack("!I", 5) + b"I")
                                except OSError:
                                    pass
                            return
                        rem = ln - 8
                        while rem > 0:
                            chunk = s.recv(rem)
                            if not chunk:
                                return
                            rem -= len(chunk)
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

        # 2) Comparison timeout on `header` keeps decision and records Korean timeout finding
        timeout_called = []
        class _HdrTmoConn:
            def execute(self, sql, params=None):
                if "raw.recompare_import($1::uuid,NULL)" in sql:
                    raise dbmod.PGError("57014", "canceling statement due to statement timeout")
                if "raw.recompare_import($1::uuid,$2::int)" in sql:
                    timeout_called.append(params)
            def one(self, sql, params=None):
                if "raw.set_header" in sql:
                    return ({"import_id": params[0], "file": params[1], "sheet": params[2], "header_rows": params[3]},)
                return (0,)
        @contextmanager
        def tmo_tx(_role): yield _HdrTmoConn()
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=tmo_tx), \
             mock.patch("sys.stdout", buf):
            rc = climod.main(["header", "00000000-0000-0000-0000-000000000077", "a.csv", "a", "1"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(timeout_called), 1)

    def test_case11_korean_findings_korean_reasons_hidden_sheet_and_export_unknown(self):
        look = {
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [
                {"rel_path": "묶음.zip", "sha256": "a" * 64, "size_bytes": 10, "kind": "archive", "read_status": "kept, not read", "read_reason": "archive not unpacked", "file_mtime": None, "taken_at": None, "place_status": "absent"},
                {"rel_path": "매크로.xlsm", "sha256": "b" * 64, "size_bytes": 10, "kind": "other", "read_status": "kept, not read", "read_reason": "macro not run", "file_mtime": None, "taken_at": None, "place_status": "absent"},
                {"rel_path": "깨짐.csv", "sha256": "c" * 64, "size_bytes": 10, "kind": "spreadsheet", "read_status": "kept, not read", "read_reason": "damaged or unsupported text encoding", "file_mtime": None, "taken_at": None, "place_status": "absent"},
            ],
            "tables": [
                {"rel_path": "장부.xlsx", "sheet_name": "숨겨진시트", "row_count": 3, "header_row_count": 0, "header_rows": None, "header_decided_by": None, "header_decided_at": None, "columns": [], "likely_keys": [], "preview_rows": [], "truncated": False, "is_hidden": True},
            ],
            "findings": [
                {"kind": "contradiction", "is_guess": True, "summary": "값 충돌 예시", "detail": {}},
                {"kind": "not_read", "is_guess": False, "summary": "읽지 않음/일부 읽음(묶음.zip): kept, not read", "detail": {"file": "묶음.zip", "status": "kept, not read", "meta": {"reason": "archive not unpacked"}}},
                {"kind": "not_read", "is_guess": False, "summary": "미읽음 요소(장부.xlsx): images:media(1), comments(2), chartsheet:차트1", "detail": {"file": "장부.xlsx", "unread_parts": ["images:media(1)", "comments(2)", "chartsheet:차트1"]}},
                {"kind": "duplicate_row", "is_guess": False, "summary": "중복 예시", "detail": {}},
                {"kind": "empty", "is_guess": False, "summary": "빈 열 예시", "detail": {}},
            ],
            "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        }
        html_out = lookmod.render_look_html(look)
        self.assertIn("압축", html_out)
        self.assertIn("매크로", html_out)
        self.assertIn("인코딩", html_out)
        # No English finding keys, statuses, or unread_parts tokens in HTML findings list
        for eng in ("[contradiction]", "[not_read]", "[duplicate_row]", "[empty]", "kept, not read", "images:media", "comments(2)", "chartsheet:"):
            self.assertNotIn(eng, html_out)
        self.assertIn("값 충돌", html_out)
        self.assertIn("읽지 않음", html_out)
        self.assertIn("중복 행", html_out)
        self.assertIn("빈 곳", html_out)
        self.assertIn("그림 1개", html_out)
        self.assertIn("메모 2개", html_out)
        self.assertIn("차트 시트(차트1)", html_out)
        self.assertIn("숨김", html_out)
        # reason_ko has no raw English leaks
        self.assertNotIn("child exit", lookmod.reason_ko("child exit 137"))
        self.assertNotIn("KeyError", lookmod.reason_ko("KeyError: 'foo'"))

        class _EmptyConn:
            def one(self, sql, params=None): return None
            def query(self, sql, params=None): return []
        @contextmanager
        def empty_tx(_role): yield _EmptyConn()
        dest = self.tmp / "exp_unknown"
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.tmp), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=empty_tx):
            with self.assertRaises(SystemExit):
                climod.main(["export", "00000000-0000-0000-0000-000000000000", str(dest)])
        self.assertFalse(dest.exists())

    def test_case12_vacuum_lock_timeout_not_vacuumed_and_stderr(self):
        class _LockConn:
            def __init__(self, fail_tables: set[str]):
                self.fail_tables = fail_tables
                self.in_tx = False
                self.sqls: list[str] = []
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self):
                self.in_tx = True
                try: yield self
                finally: self.in_tx = False
            def execute(self, sql, params=None):
                self.sqls.append(sql)
                if sql.startswith("SET lock_timeout") or sql.startswith("VACUUM "):
                    assert not self.in_tx, f"{sql} must run outside a transaction"
                if sql.startswith("VACUUM "):
                    tbl = sql.split()[1]
                    if tbl in self.fail_tables:
                        raise dbmod.PGError("55P03", "canceling statement due to lock timeout")
            def one(self, sql, params=None):
                if "raw.orphan_blobs" in sql:
                    return ([],)
                return ({"import_id": params[0], "unreferenced_sha256s": []},)

        env = {"STUDIO_FILES": str(self.tmp), "DATABASE_URL": "postgres://x/y"}
        with mock.patch.dict(os.environ, env):
            # 1) _vacuum_raw sets 3s lock_timeout first, continues past failures, returns full table names
            c_raw = _LockConn({"raw.cell", "raw.look_stat"})
            with mock.patch.object(climod, "connect", return_value=c_raw):
                skipped = climod._vacuum_raw(c_raw)
            self.assertEqual(skipped, ["raw.cell", "raw.look_stat"])
            self.assertEqual(c_raw.sqls[0], "SET lock_timeout = '3s'")
            self.assertEqual(c_raw.sqls[1:], [f"VACUUM raw.{t}" for t in climod._RAW_TABLES])

            # 2) destroy with raw.cell locked: exit 0, not_vacuumed=["raw.cell"], one Korean stderr line
            c_d = _LockConn({"raw.cell"})
            out_d, err_d = io.StringIO(), io.StringIO()
            with mock.patch.object(climod, "connect", return_value=c_d), \
                 mock.patch("sys.stdout", out_d), mock.patch("sys.stderr", err_d):
                rc_d = climod.main(["destroy", "00000000-0000-0000-0000-000000000001"])
            self.assertEqual(rc_d, 0)
            self.assertEqual(json.loads(out_d.getvalue())["not_vacuumed"], ["raw.cell"])
            lines_d = [ln for ln in err_d.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines_d), 1)
            self.assertIn("raw.cell", lines_d[0])
            self.assertIn("purge-orphans --yes", lines_d[0])
            self.assertRegex(lines_d[0], r"[가-힣]")
            self.assertIn("SET lock_timeout = '3s'", c_d.sqls)

            # 3) destroy with no lock: exit 0, not_vacuumed=[], empty stderr
            c_d_ok = _LockConn(set())
            out_d_ok, err_d_ok = io.StringIO(), io.StringIO()
            with mock.patch.object(climod, "connect", return_value=c_d_ok), \
                 mock.patch("sys.stdout", out_d_ok), mock.patch("sys.stderr", err_d_ok):
                rc_d_ok = climod.main(["destroy", "00000000-0000-0000-0000-000000000001"])
            self.assertEqual(rc_d_ok, 0)
            self.assertEqual(json.loads(out_d_ok.getvalue())["not_vacuumed"], [])
            self.assertEqual(err_d_ok.getvalue().strip(), "")

            # 4) purge-orphans --yes with NO orphans and raw.cell locked: still vacuums, exit 0, warns
            c_p = _LockConn({"raw.cell"})
            out_p, err_p = io.StringIO(), io.StringIO()
            with mock.patch.object(climod, "connect", return_value=c_p), \
                 mock.patch("sys.stdout", out_p), mock.patch("sys.stderr", err_p):
                rc_p = climod.main(["purge-orphans", "--yes"])
            self.assertEqual(rc_p, 0)
            rep_p = json.loads(out_p.getvalue())
            self.assertEqual(rep_p["removed_count"], 0)
            self.assertEqual(rep_p["not_vacuumed"], ["raw.cell"])
            lines_p = [ln for ln in err_p.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines_p), 1)
            self.assertIn("raw.cell", lines_p[0])
            self.assertIn("purge-orphans --yes", lines_p[0])
            self.assertRegex(lines_p[0], r"[가-힣]")
            self.assertIn("SET lock_timeout = '3s'", c_p.sqls)

            # 5) purge-orphans --yes with NO orphans and no lock: still vacuums, not_vacuumed=[], empty stderr
            c_p_ok = _LockConn(set())
            out_p_ok, err_p_ok = io.StringIO(), io.StringIO()
            with mock.patch.object(climod, "connect", return_value=c_p_ok), \
                 mock.patch("sys.stdout", out_p_ok), mock.patch("sys.stderr", err_p_ok):
                rc_p_ok = climod.main(["purge-orphans", "--yes"])
            self.assertEqual(rc_p_ok, 0)
            self.assertEqual(json.loads(out_p_ok.getvalue())["not_vacuumed"], [])
            self.assertEqual(err_p_ok.getvalue().strip(), "")
            self.assertIn("VACUUM raw.cell", c_p_ok.sqls)


if __name__ == "__main__":
    unittest.main()
