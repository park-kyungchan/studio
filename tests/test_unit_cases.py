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


class _RowStubConn:
    """In-memory stub simulating raw.import / raw.cell / raw.sheet_col / raw.sheet / raw.file for find_text and load_rows."""
    def __init__(self, sheets: list[dict], texts=None, imports=None, files=None, not_kept: int = 0):
        self.sheets = sheets
        self.texts = texts or []
        self.files = files
        self.not_kept = not_kept
        self.imports = imports if imports is not None else {"00000000-0000-0000-0000-000000000001", "1"}

    def _file_meta(self, rel: str) -> tuple[str, str | None]:
        for f in (self.files or []):
            if f["rel_path"] == rel:
                return f.get("read_status", "read"), f.get("read_reason")
        for s in self.sheets:
            if s["file"] == rel:
                return s.get("read_status", "read"), s.get("read_reason")
        return "read", None

    def _sheet_rows(self, s: dict, include_vals: bool = False):
        decided = s.get("decided", False)
        hrows = s.get("header_rows", [])
        has_hdr = decided and bool(hrows)
        max_h = max(hrows) if has_hdr else 0
        cols = s["cols"]
        merged_vals: dict[str, str] = {}
        for _, cells in sorted(s["rows"], key=lambda x: x[0]):
            for c in sorted(cells, key=lambda x: x["c"]):
                if c.get("ism") and c.get("mr") and isinstance(c.get("v"), str) and c["v"].strip():
                    merged_vals.setdefault(c["mr"], c["v"])
        out = []
        for rn, cells in sorted(s["rows"], key=lambda x: x[0]):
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
                        mv = merged_vals.get(mr or "")
                        val = f"{mv} (병합 {mr})" if mv and mr else (f"{mv} (병합)" if mv else (f"(병합 {mr})" if mr else "(병합)"))
                    elif v is None:
                        val = "(읽지 못함)"
                    else:
                        val = "(빈칸)"
                lbl = f"{let} {nm}" if (has_hdr and not is_hdr and is_named and nm != let) else let
                parts.append(f"{lbl}: {val}")
            row_t = (s["file"], s["sheet"], rn, decided, hrows, " | ".join(parts))
            if include_vals:
                cvals = []
                for c in cells:
                    for x in (c.get("v"), merged_vals.get(c.get("mr") or "") if c.get("ism") else None, c.get("f")):
                        if isinstance(x, str) and x.strip():
                            cvals.append(x)
                row_t = (*row_t, cvals)
            out.append(row_t)
        return out

    def one(self, sql: str, params=None):
        import unicodedata
        self.calls = getattr(self, "calls", [])
        self.calls.append((sql, params))
        if "SELECT not_kept_count FROM raw.import" in sql:
            return (self.not_kept,) if (params and params[0] in self.imports) else None
        if "SELECT count(DISTINCT row_num) FROM raw.cell" in sql:
            sid = params[1]
            return (len(self.sheets[sid - 1]["rows"]),)
        if "FROM raw.import" in sql:
            return (1,) if (params and params[0] in self.imports) else None
        if "FROM raw.file" in sql and "ORDER BY rel_path OFFSET" in sql:
            all_f = self._all_files()
            off = params[1]
            if 0 <= off < len(all_f):
                return all_f[off]
            return None
        if "FROM raw.file" in sql and "normalize(" in sql:
            target = unicodedata.normalize("NFC", params[1])
            matches = [f for f in self._all_files() if unicodedata.normalize("NFC", f[1]) == target]
            return matches[0] if matches else None
        if "FROM raw.sheet" in sql and "normalize(" in sql:
            target_sh = unicodedata.normalize("NFC", params[2])
            for idx, s in enumerate(self.sheets, 1):
                if unicodedata.normalize("NFC", s["sheet"]) == target_sh:
                    return (idx, s["sheet"], s.get("decided", False), s.get("header_rows"))
            return None
        return None

    def _all_files(self):
        items = {}
        for fid, (rel, kind, ext) in enumerate(self.texts, 1):
            rs, rsn = self._file_meta(rel)
            items[rel] = (fid, rel, kind, rs, rsn, None, ext)
        nxt = len(self.texts) + 1
        for s in self.sheets:
            if s["file"] not in items:
                rs, rsn = self._file_meta(s["file"])
                items[s["file"]] = (nxt, s["file"], "spreadsheet", rs, rsn, s.get("separator"), None)
                nxt += 1
        for idx, f in enumerate(self.files or [], 1):
            rel = f["rel_path"]
            if rel not in items:
                items[rel] = (1000 + idx, rel, f.get("kind", "other"), f.get("read_status", "read"), f.get("read_reason"), f.get("separator"), None)
            else:
                old = items[rel]
                items[rel] = (old[0], old[1], old[2], f.get("read_status", old[3]), f.get("read_reason", old[4]), f.get("separator", old[5]), old[6])
        return [items[k] for k in sorted(items)]

    def query(self, sql: str, params=None):
        import unicodedata
        self.calls = getattr(self, "calls", [])
        self.calls.append((sql, params))
        if "FROM raw.v_look_imports" in sql:
            return getattr(self, "import_rows", [])
        if "FROM raw.file" in sql and "rel_path=$2" in sql:
            return [f for f in self._all_files() if f[1] == params[1]]
        if "FROM raw.file" in sql and "normalize(rel_path,NFC)=normalize($2,NFC)" in sql:
            target = unicodedata.normalize("NFC", params[1])
            return [f for f in self._all_files() if unicodedata.normalize("NFC", f[1]) == target]
        if "SELECT rel_path,read_status,meta->>'reason' FROM raw.file" in sql:
            every = [(f[1], f[3], f[4]) for f in self._all_files()]
            return [r for r in every if r[1] != "read"] if "read_status<>'read'" in sql else every
        if "SELECT rel_path,meta->>'original_path' FROM raw.file" in sql:
            return []
        if "SELECT rel_path FROM raw.file" in sql and "ORDER BY rel_path" in sql:
            return [(f[1],) for f in self._all_files()]
        if "SELECT s.id,f.rel_path,s.sheet_name FROM raw.sheet s JOIN raw.file f" in sql:
            return [(idx, s["file"], s["sheet"]) for idx, s in enumerate(self.sheets, 1)]
        if "FROM raw.sheet" in sql and "sheet_name=$3" in sql:
            fid = params[1]
            fname = next((f[1] for f in self._all_files() if f[0] == fid), None)
            return [(idx, s["sheet"], s.get("decided", False), s.get("header_rows")) for idx, s in enumerate(self.sheets, 1) if s["file"] == fname and s["sheet"] == params[2]]
        if "FROM raw.sheet" in sql and "normalize(sheet_name,NFC)=normalize($3,NFC)" in sql:
            fid = params[1]
            fname = next((f[1] for f in self._all_files() if f[0] == fid), None)
            target_sh = unicodedata.normalize("NFC", params[2])
            return [(idx, s["sheet"], s.get("decided", False), s.get("header_rows")) for idx, s in enumerate(self.sheets, 1) if s["file"] == fname and unicodedata.normalize("NFC", s["sheet"]) == target_sh]
        if "jsonb_to_recordset($2::jsonb)" in sql:
            wanted = {(t["sheet_id"], t["row_num"]) for t in (params[1] or [])}
            rows = []
            for sid, s in enumerate(self.sheets, 1):
                for r in self._sheet_rows(s, False):
                    if (sid, r[2]) in wanted:
                        rows.append((sid, *r))
            return sorted(rows, key=lambda x: (x[1], x[2], x[3]))
        if "SELECT DISTINCT ON (c.sheet_id,c.merge_range)" in sql and "c.raw_value FROM raw.cell" in sql:
            out = []
            for sid, s in enumerate(self.sheets, 1):
                seen = {}
                for _, cells in sorted(s["rows"], key=lambda x: x[0]):
                    for c in sorted(cells, key=lambda x: x["c"]):
                        if c.get("ism") and c.get("mr") and isinstance(c.get("v"), str) and c["v"].strip():
                            seen.setdefault(c["mr"], c["v"])
                for mr, v in seen.items():
                    out.append((sid, mr, v))
            return out
        if "SELECT c.sheet_id,c.row_num,c.raw_value,c.formula,c.is_merged,c.merge_range FROM raw.cell" in sql:
            out = []
            for sid, s in enumerate(self.sheets, 1):
                for rn, cells in s["rows"]:
                    for c in cells:
                        rv, fm, ism, mr = c.get("v"), c.get("f"), c.get("ism", False), c.get("mr")
                        if rv is not None or fm is not None or (ism and mr is not None):
                            out.append((sid, rn, rv, fm, ism, mr))
            return out
        if "FROM raw.cell" in sql:
            inc = "jsonb_agg(x.v)" in sql
            if len(params or []) >= 2:
                sid = params[1]
                rows = self._sheet_rows(self.sheets[sid - 1], inc)
                m_ge = re.search(r"c\.row_num>=\$(\d+)", sql)
                m_le = re.search(r"c\.row_num<=\$(\d+)", sql)
                m_lim = re.search(r"LIMIT (\d+)", sql)
                if m_ge:
                    fv = params[int(m_ge.group(1)) - 1]
                    rows = [r for r in rows if r[2] >= fv]
                if m_le:
                    tv = params[int(m_le.group(1)) - 1]
                    rows = [r for r in rows if r[2] <= tv]
                if m_lim:
                    rows = rows[:int(m_lim.group(1))]
            else:
                rows = []
                for s in self.sheets:
                    rows.extend(self._sheet_rows(s, inc))
            return rows
        if "FROM raw.sheet" in sql and "ORDER BY sheet_index" in sql:
            fid = params[1] if params and len(params) >= 2 else None
            fname = next((f[1] for f in self._all_files() if f[0] == fid), None) if fid is not None else None
            return [(idx, s["sheet"], s.get("decided", False), s.get("header_rows")) for idx, s in enumerate(self.sheets, 1) if fname is None or s["file"] == fname]
        if "FROM raw.file" in sql and "read_status<>'read'" in sql:
            items = []
            seen = set()
            for f in (self.files or []):
                if f.get("read_status", "read") != "read":
                    items.append((f["rel_path"], f["read_status"], f.get("read_reason")))
                    seen.add(f["rel_path"])
            for s in self.sheets:
                if s["file"] not in seen and s.get("read_status", "read") != "read":
                    items.append((s["file"], s["read_status"], s.get("read_reason")))
                    seen.add(s["file"])
            return sorted(items, key=lambda x: x[0])
        if "FROM raw.file" in sql:
            return self.texts
        return []


class StudioUnitCaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_u_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_case01_find_and_rows_before_and_after_header_decision_blanks_and_unread(self):
        # Removed ask helpers must not exist
        for gone in ("_query_terms", "_score_match", "_JOSA", "_ASK_CELLS_SQL", "ask_import"):
            self.assertFalse(hasattr(lookmod, gone), gone)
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
        conn_undec = _RowStubConn([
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
        res = lookmod.find_text(conn_undec, "00000000-0000-0000-0000-000000000001", "나래 솔")
        self.assertEqual((res["matched"], res["shown"]), (2, 2))
        self.assertEqual([h["row"] for h in res["hits"]], [3, 5])
        self.assertEqual(res["hits"][0]["text"], "A: 1 | B: 나래솔 | C: ×")
        self.assertEqual(res["hits"][0]["header"], "제목줄 미정")

        # After header decision: letter AND name ("C 9일: ×"), header shows decided row
        cols_dec = [
            {"c": 1, "name": "번호", "is_named": True},
            {"c": 2, "name": "이름", "is_named": True},
            {"c": 3, "name": "9일", "is_named": True},
        ]
        conn_dec = _RowStubConn([
            {"file": "att.xlsx", "sheet": "출석", "decided": True, "header_rows": [2], "cols": cols_dec, "rows": rows_att}
        ])
        res_dec = lookmod.find_text(conn_dec, "00000000-0000-0000-0000-000000000001", "나래솔")
        ev3 = next(h for h in res_dec["hits"] if h["row"] == 3)
        self.assertEqual(ev3["text"], "A 번호: 1 | B 이름: 나래솔 | C 9일: ×")
        self.assertEqual(ev3["header"], "제목줄 2행")

        # Unreadable cells vs blank cells, and blank header cell uses letter alone
        res2 = lookmod.find_text(conn_undec, "00000000-0000-0000-0000-000000000001", "최라온")
        btxt = res2["hits"][0]["text"]
        self.assertIn("A 이름: 최라온", btxt)
        self.assertIn("C: (빈칸)", btxt)
        self.assertNotIn("C C:", btxt)
        self.assertIn("B 읽기실패: (읽지 못함)", btxt)
        self.assertIn("D 수식열: (읽지 못함)", btxt)

        # A row is never cut in the middle
        long_val = "길다" * 2000 + "끝표시"
        conn_long = _RowStubConn([{
            "file": "long.csv", "sheet": "long", "decided": False,
            "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": long_val}])],
        }])
        res_long = lookmod.find_text(conn_long, "1", "끝표시")
        self.assertEqual(res_long["matched"], 1)
        self.assertIn(long_val, res_long["hits"][0]["text"])
        self.assertNotIn("잘림", res_long["hits"][0]["text"])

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
            if fn in ("lesson_att.csv", "title_director.csv"):
                # Ragged CSVs are never guessed; stored line by line with kind='csv'
                self.assertEqual(evs[0]["kind"], "csv", fn)
                self.assertTrue(evs[0]["read_status"].startswith("partial"), fn)
                bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
                try:
                    parsemod._child_parse(p, ".csv", p.stem, bf, sep=",")
                    bf.seek(0)
                    evs = [json.loads(ln) for ln in bf if ln.strip()]
                finally:
                    bf.close(); os.unlink(bf.name)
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
                    {"row": 3, "cells": [{"col": "A", "text": "피아노반 (병합 A2:A3)"}, {"col": "B", "text": "다솜"}]},
                ],
            }],
        }
        html_before = lookmod.render_look_html(look_before)
        self.assertIn("내용이 있는 줄 수", html_before)
        self.assertIn("제목줄 미정", html_before)
        self.assertIn("피아노반 (병합 A2:A3)", html_before)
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

    def test_case04_find_literal_no_stemming_and_unpaid_two_of_twelve(self):
        rows = [(1, [{"c": 1, "v": "이름"}, {"c": 2, "v": "납부상태"}])]
        names = [
            ("최라온", "납부"), ("김가은", "미납"), ("김가영", "납부"), ("박다솜", "납부"),
            ("은가람", "미납"), ("해빛", "납부"), ("바다솔", "납부"), ("나무결", "납부"),
            ("하늘빛", "납부"), ("도담", "납부"), ("새봄", "납부"), ("별하", "납부"),
        ]
        for idx, (nm, st) in enumerate(names, 2):
            rows.append((idx, [{"c": 1, "v": nm}, {"c": 2, "v": st}]))
        conn = _RowStubConn([{
            "file": "roster.csv", "sheet": "roster", "decided": True, "header_rows": [1],
            "cols": [{"c": 1, "name": "이름", "is_named": True}, {"c": 2, "name": "납부상태", "is_named": True}],
            "rows": rows,
        }])

        # Two unpaid students among twelve
        unpaid = lookmod.find_text(conn, "1", "미납")
        self.assertEqual((unpaid["matched"], unpaid["shown"]), (2, 2))
        self.assertEqual([h["row"] for h in unpaid["hits"]], [3, 6])
        self.assertEqual(lookmod.find_text(conn, "1", "미납자")["matched"], 0)

        # No stemming / no particle stripping
        self.assertEqual([h["row"] for h in lookmod.find_text(conn, "1", "최라온")["hits"]], [2])
        for q in ("최라온이", "최라온은", "최라온의", "최라온에게"):
            self.assertEqual(lookmod.find_text(conn, "1", q)["matched"], 0, q)

        gaeun = [h["row"] for h in lookmod.find_text(conn, "1", "김가은")["hits"]]
        self.assertEqual(gaeun, [3])

    def test_case05_orphans_lists_only_and_no_purge_orphans(self):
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
                if "pg_try_advisory_xact_lock" in sql:
                    return (True,)
                if "raw.orphan_blobs" in sql:
                    return ([s for s in params[0] if s != keep_sha],)
                return (None,)

        fake = _FakeConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "connect", return_value=fake):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = climod.main(["orphans", "--json"])
            self.assertEqual(rc, 0)
            out_orph = json.loads(buf.getvalue())
            self.assertIn(orph_sha, out_orph["sha256s"])
            self.assertIn(".tmp.12345.deadbeef", out_orph["temp_files"])
            self.assertIn(f"{parsemod.READER_TMP_DIR}/nd_99999_dead.jsonl", out_orph["temp_files"])
            self.assertNotIn(f"{parsemod.READER_TMP_DIR}/nd_11111_live.jsonl", out_orph["temp_files"])
            # orphans never deletes anything
            self.assertTrue((fdir / orph_sha[:2] / orph_sha).exists())
            self.assertTrue(tmp_f.exists())
            self.assertTrue(dead_nd.exists() and live_nd.exists())
            self.assertFalse(any("VACUUM" in s for s in fake.sqls))
            # purge-orphans command no longer exists
            with self.assertRaises(SystemExit) as se:
                with mock.patch("sys.stderr", io.StringIO()):
                    climod.main(["purge-orphans"])
            self.assertNotEqual(se.exception.code, 0)

    def test_case06_set_statistics_zero_vacuum_on_destroy_and_readme_traces(self):
        readme = (_REPO / "README.md").read_text(encoding="utf-8").lower()
        self.assertTrue("write-ahead log" in readme or "wal" in readme)
        self.assertIn("backup", readme)
        self.assertTrue("vacuum" in readme or "heap" in readme)
        sql = (_REPO / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertIn("SET STATISTICS 0", sql)
        self.assertIn("pg_attribute", sql)
        self.assertNotIn("('import','source')", sql)
        self.assertNotIn("raw.chat_message", sql)
        self.assertNotIn("raw.add_messages", sql)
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
            climod.main(["look", "00000000-0000-0000-0000-000000000001", "--html", str(out_html)])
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
        err_drop = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=drop_tx), \
             mock.patch("sys.stderr", err_drop):
            rc_drop = climod.main(["intake", str(in_dir), "--json"])
        self.assertEqual(rc_drop, 1)
        drop_lines = [ln for ln in err_drop.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(drop_lines), 1)
        self.assertRegex(drop_lines[0], r"[가-힣]")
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

        # After kill -9, orphans lists leftover reader file (nothing but destroy deletes originals)
        class _ListOrphConn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self): yield self
            def execute(self, sql, params=None): pass
            def one(self, sql, params=None):
                if "pg_try_advisory_xact_lock" in sql:
                    return (True,)
                return (params[0],)
        buf_k9 = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir_k9), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "connect", return_value=_ListOrphConn()), \
             mock.patch("sys.stdout", buf_k9):
            climod.main(["orphans", "--json"])
        self.assertTrue(json.loads(buf_k9.getvalue())["temp_files"])
        for p in set(Path(tempfile.gettempdir()).iterdir()) - before_tmp:
            if p.is_file():
                self.assertNotIn(marker.encode(), p.read_bytes(), p)

    def test_case09_text_files_stored_as_lines_and_truncated_cleanly(self):
        for gone in ("_K_DASH", "_K_PLAIN", "_K_PC", "_K_MOB", "_K_SYS"):
            self.assertFalse(hasattr(parsemod, gone), gone)
        # Phone chat with 3-line message whose line 2 is a date, plus blank lines, 24-hour & English lines
        p = self.tmp / "phone_chat.txt"
        content = (
            "첫째 줄 안내\n"
            "2026년 12월 27일 일요일\n"
            "셋째 줄 보강 시간 확인\n"
            "\n"
            "14:30, 해빛 보호자 : 네 확인했습니다\n"
            "Dec 27, 2026, 2:35 PM - Teacher: Confirmed\n"
        )
        p.write_text(content, encoding="utf-8")
        evs = _parse_events(p, ".txt", "phone_chat")
        self.assertEqual(len(evs), 1)
        done = evs[0]
        self.assertEqual(done["kind"], "text")
        self.assertEqual(done["read_status"], "read")
        self.assertEqual(done["extracted_text"].splitlines(), content.splitlines())
        self.assertEqual(done["extracted_text"].splitlines()[3], "")

        # PC chat line whose sender holds brackets
        pc_line = "[[미술] 솔미도 아버지] [오후 1:20] 토요일 수업 문의드립니다"
        p_pc = self.tmp / "pc_chat.txt"
        p_pc.write_text("시작 안내\n" + pc_line + "\n끝 안내\n", encoding="utf-8")
        pc_done = _parse_events(p_pc, ".txt", "pc_chat")[0]
        self.assertEqual(pc_done["kind"], "text")
        self.assertEqual(pc_done["extracted_text"].splitlines()[1], pc_line)

        # find_text on both texts
        conn = _RowStubConn([], texts=[
            ("phone_chat.txt", "text", done["extracted_text"]),
            ("pc_chat.txt", "text", pc_done["extracted_text"]),
        ])
        hit_date = lookmod.find_text(conn, "1", "2026년 12월 27일 일요일")
        self.assertEqual(hit_date["matched"], 1)
        self.assertEqual(hit_date["hits"][0]["row"], 2)
        hit_pc = lookmod.find_text(conn, "1", pc_line)
        self.assertEqual(hit_pc["matched"], 1)
        self.assertEqual(hit_pc["hits"][0]["text"], pc_line)
        self.assertEqual(hit_pc["hits"][0]["row"], 2)

        # rows keeps blank line numbers
        r_phone = lookmod.load_rows(conn, "1", "phone_chat.txt")
        self.assertEqual(r_phone["total"], 6)
        self.assertEqual(r_phone["rows"][3]["row"], 4)
        self.assertEqual(r_phone["rows"][3]["text"], "")

        # Truncation marks read up to row <last_line> without cutting a line
        p_cut = self.tmp / "cut.txt"
        p_cut.write_text("첫줄가나다라마\n둘째줄바사아자\n셋째줄차카타파\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "18"}):
            cut_done = _parse_events(p_cut, ".txt", "cut")[0]
        self.assertEqual(cut_done["kind"], "text")
        self.assertEqual(cut_done["read_status"], "read up to row 2")
        self.assertEqual(cut_done["extracted_text"], "첫줄가나다라마\n둘째줄바사아자")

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
        err_exp = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.tmp), "DATABASE_URL": "postgres://x/y"}), \
             mock.patch.object(climod, "_tx", side_effect=empty_tx), \
             mock.patch("sys.stderr", err_exp):
            rc_exp = climod.main(["export", "00000000-0000-0000-0000-000000000000", str(dest)])
        self.assertEqual(rc_exp, 1)
        self.assertRegex(err_exp.getvalue(), r"[가-힣]")
        self.assertFalse(dest.exists())
        self.assertEqual(lookmod._FILE_KIND_KO.get("text"), "텍스트")
        self.assertNotIn("chat", lookmod._FILE_KIND_KO)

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

            # 2) destroy with raw.cell locked: exit 0, not_vacuumed=["raw.cell"], one Korean stderr line without purge-orphans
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
            self.assertNotIn("purge-orphans", lines_d[0])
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

    def test_case13_merged_7x10_approval_box_600_hits_nfc_and_cli_errors(self):
        import unicodedata
        # 1) 7 classes x 10 students merged -> find "3반" gives exactly 10 rows
        m_rows = [(1, [{"c": 1, "v": "반"}, {"c": 2, "v": "학생"}])]
        rnum = 2
        for cls_i in range(1, 8):
            rng = f"A{rnum}:A{rnum + 9}"
            for st_i in range(1, 11):
                cells = [
                    {"c": 1, "v": f"{cls_i}반" if st_i == 1 else None, "ism": True, "mr": rng},
                    {"c": 2, "v": f"원생{cls_i}_{st_i:02d}"},
                ]
                m_rows.append((rnum, cells))
                rnum += 1
        conn_m = _RowStubConn([{
            "file": "classes.xlsx", "sheet": "반배정", "decided": False,
            "cols": [{"c": 1, "name": "A"}, {"c": 2, "name": "B"}],
            "rows": m_rows,
        }])
        res3 = lookmod.find_text(conn_m, "1", "3반")
        self.assertEqual((res3["matched"], res3["shown"]), (10, 10))
        self.assertEqual([h["row"] for h in res3["hits"]], list(range(22, 32)))
        self.assertIn("3반 (병합 A22:A31)", res3["hits"][1]["text"])

        # 2) Approval box + header in row 8: rows shows row 8, NFC matches NFD file & sheet
        ap_rows = [(r, [{"c": 1, "v": f"결재{r}"}]) for r in range(1, 8)]
        ap_rows.append((8, [{"c": 1, "v": "이름"}, {"c": 2, "v": "과목"}]))
        ap_rows.append((9, [{"c": 1, "v": "바다솔"}, {"c": 2, "v": "피아노"}]))
        conn_ap = _RowStubConn([{
            "file": unicodedata.normalize("NFD", "결재표.xlsx"),
            "sheet": unicodedata.normalize("NFD", "출석부"),
            "decided": False,
            "cols": [{"c": 1, "name": "A"}, {"c": 2, "name": "B"}],
            "rows": ap_rows,
        }])
        rows_ap = lookmod.load_rows(conn_ap, "1", unicodedata.normalize("NFC", "결재표.xlsx"), unicodedata.normalize("NFC", "출석부"))
        self.assertEqual(rows_ap["total"], 9)
        self.assertEqual(rows_ap["rows"][7]["row"], 8)
        self.assertIn("이름", rows_ap["rows"][7]["text"])

        # 3) 600 hits: default limit 500 -> stderr "전체 600건 중 500건만 표시"; --limit 1000 -> all 600
        rows_600 = [(i, [{"c": 1, "v": f"공통표시_{i:04d}"}]) for i in range(1, 601)]
        conn_600 = _RowStubConn([{
            "file": "many.csv", "sheet": "many", "decided": False,
            "cols": [{"c": 1, "name": "A"}], "rows": rows_600,
        }])
        @contextmanager
        def _fake_tx(_role): yield conn_600
        with mock.patch.object(climod, "_tx", side_effect=_fake_tx):
            out1, err1 = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out1), mock.patch("sys.stderr", err1):
                rc1 = climod.main(["find", "00000000-0000-0000-0000-000000000001", "공통표시"])
            self.assertEqual(rc1, 0)
            d1 = json.loads(out1.getvalue())
            self.assertEqual((d1["matched"], d1["shown"], len(d1["hits"])), (600, 500, 500))
            self.assertEqual(err1.getvalue().strip(), "전체 600건 중 500건만 표시")

            out2, err2 = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out2), mock.patch("sys.stderr", err2):
                rc2 = climod.main(["find", "00000000-0000-0000-0000-000000000001", "공통표시", "--limit", "1000"])
            self.assertEqual(rc2, 0)
            d2 = json.loads(out2.getvalue())
            self.assertEqual((d2["matched"], d2["shown"], len(d2["hits"])), (600, 600, 600))
            self.assertEqual(err2.getvalue().strip(), "")

            # file names: listed apart from "matched", at most 100, said on stderr when more
            named = [{"rel_path": f"사진/가나다{i:03d}.jpg", "read_status": "not read"} for i in range(101)]
            named += [{"rel_path": "100%_a.hwp"}, {"rel_path": "100xxa.hwp"}]
            conn_600.files = named
            for q, total, shown, said in (("가 나 다", 101, 100, "이름에 검색어가 있는 파일 101개 중 100개만 표시"), ("100%_", 1, 1, "")):
                out4, err4 = io.StringIO(), io.StringIO()
                with mock.patch("sys.stdout", out4), mock.patch("sys.stderr", err4):
                    self.assertEqual(climod.main(["find", "00000000-0000-0000-0000-000000000001", q]), 0)
                d4 = json.loads(out4.getvalue())
                self.assertEqual((d4["matched"], d4["files_matched"], len(d4["files"])), (0, total, shown), q)
                self.assertEqual([x for x in err4.getvalue().splitlines() if x.startswith("이름에")], [said] if said else [])
            self.assertEqual(d4["files"][0]["file"], "100%_a.hwp")
            self.assertEqual(sorted(d4["files"][0]), ["file", "file_num", "read_status"])
            conn_600.files = None

            # rows default 200 on 600 rows
            out3, err3 = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out3), mock.patch("sys.stderr", err3):
                rc3 = climod.main(["rows", "00000000-0000-0000-0000-000000000001", "many.csv"])
            self.assertEqual(rc3, 0)
            d3 = json.loads(out3.getvalue())
            self.assertEqual((d3["total"], d3["shown"], len(d3["rows"])), (600, 200, 200))
            self.assertEqual(err3.getvalue().strip(), "전체 600건 중 200건만 표시")

        # 4) Single error handler in main turns PGError, OSError, ValueError into 1 Korean line & exit 1
        uid = "00000000-0000-0000-0000-000000000001"
        err_cases = [
            (["intake", str(self.tmp / "missing_folder")], FileNotFoundError(2, "No such file or directory", str(self.tmp / "missing_folder"))),
            (["confirm", uid], dbmod.PGError("P0002", "import_not_open")),
            (["abort", uid], dbmod.PGError("P0002", "import_not_open")),
            (["find", "bad-id", "x"], dbmod.PGError("22P02", "invalid input syntax for type uuid")),
            (["find", "00000000-0000-0000-0000-000000000000", "x"], dbmod.PGError("P0002", "import_not_found")),
            (["rows", "bad-id", "a.csv"], dbmod.PGError("22P02", "invalid input syntax for type uuid")),
            (["rows", "00000000-0000-0000-0000-000000000000", "a.csv"], dbmod.PGError("P0002", "import_not_found")),
            (["rows", uid, "no_such_file.csv"], dbmod.PGError("P0002", "file_not_found")),
            (["header", uid, "a.csv", "a", "99"], dbmod.PGError("P0002", "row_not_found:99")),
            (["find", uid, "   "], ValueError("검색할 글자를 입력해 주세요")),
        ]
        for argv, exc in err_cases:
            class _ErrConn:
                def __enter__(self): return self
                def __exit__(self, *_): pass
                @contextmanager
                def tx(self): yield self
                def execute(self, *_): raise exc
                def one(self, *_): raise exc
                def query(self, *_): raise exc
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"DATABASE_URL": "postgres://x/y", "STUDIO_FILES": str(self.tmp)}), \
                 mock.patch.object(climod, "connect", return_value=_ErrConn()), \
                 mock.patch("sys.stdout", buf_out), mock.patch("sys.stderr", buf_err):
                rc = climod.main(argv)
            self.assertEqual(rc, 1, argv)
            self.assertEqual(buf_out.getvalue().strip(), "", argv)
            self.assertNotIn("Traceback", buf_err.getvalue(), argv)
            lines = [ln for ln in buf_err.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (argv, buf_err.getvalue()))
            self.assertRegex(lines[0], r"[가-힣]", (argv, lines))

    def test_case14_find_single_cell_matching_not_fully_read_and_rows_limit_message(self):
        # Verify row rendering SQL uses jsonb_to_recordset targets and _sheet_rows_sql omits jsonb_agg(x.v)
        self.assertIn("jsonb_to_recordset", lookmod._RENDER_ROWS_SQL)
        self.assertNotIn("jsonb_agg(x.v)", lookmod._sheet_rows_sql())

        # Sheet with decided header, blank/whitespace cells, merged range, formula, and a data row containing "수강료"
        conn = _RowStubConn(
            [{
                "file": "tuition.xlsx",
                "sheet": "수강표",
                "decided": True,
                "header_rows": [1],
                "cols": [
                    {"c": 1, "name": "반", "is_named": True},
                    {"c": 2, "name": "이름", "is_named": True},
                    {"c": 3, "name": "수강료", "is_named": True},
                    {"c": 4, "name": "비고", "is_named": True},
                ],
                "rows": [
                    (1, [{"c": 1, "v": "반"}, {"c": 2, "v": "이름"}, {"c": 3, "v": "수강료"}, {"c": 4, "v": "비고"}]),
                    (2, [{"c": 1, "v": "3반", "ism": True, "mr": "A2:A4"}, {"c": 2, "v": "가나"}, {"c": 3, "v": "300", "f": "=300+0", "isf": True}, {"c": 4, "v": "   "}]),
                    (3, [{"c": 1, "v": None, "ism": True, "mr": "A2:A4"}, {"c": 2, "v": "다라"}, {"c": 3, "v": "180000"}]),
                    (4, [{"c": 1, "v": None, "ism": True, "mr": "A2:A4"}, {"c": 2, "v": "마바"}, {"c": 3, "v": "수강료 면제"}, {"c": 4, "v": None}]),
                ],
            }],
            files=[
                {"rel_path": "tuition.xlsx", "kind": "spreadsheet", "read_status": "read", "read_reason": None},
                {"rel_path": "cut.csv", "kind": "spreadsheet", "read_status": "read up to row 250", "read_reason": "cell or text limit reached"},
                {"rel_path": "clip.mp4", "kind": "other", "read_status": "kept, not read", "read_reason": "unsupported file format"},
            ],
        )

        # Header name matches only header row (1) and row whose own cell holds the word (4)
        res_col = lookmod.find_text(conn, "1", "수강료")
        self.assertEqual([h["row"] for h in res_col["hits"]], [1, 4])
        self.assertEqual(res_col["hits"][1]["text"], "A 반: 3반 (병합 A2:A4) | B 이름: 마바 | C 수강료: 수강료 면제 | D 비고: (읽지 못함)")
        # Markers, letters, cross-cell strings, and formula-display glue do not match
        for q in ("빈칸", "병합", "A2:A4", "읽지 못함", "3반가나", "가나300", "300(=300+0)", "B이름"):
            self.assertEqual(lookmod.find_text(conn, "1", q)["matched"], 0, q)
        # Merged value still gives all its rows; formula text still matches
        self.assertEqual([h["row"] for h in lookmod.find_text(conn, "1", "3반")["hits"]], [2, 3, 4])
        self.assertEqual([h["row"] for h in lookmod.find_text(conn, "1", "=300+0")["hits"]], [2])
        # not_fully_read includes partial and kept-not-read files, excludes read files
        self.assertEqual(res_col["not_fully_read"], [
            {"file_num": 1, "file": "clip.mp4", "status": "보관(읽지 않음): 지원하지 않는 파일 형식"},
            {"file_num": 2, "file": "cut.csv", "status": "일부만 읽음(250행까지): 셀 또는 글자 수 상한 도달"},
        ])

        @contextmanager
        def _fake_tx(_role): yield conn

        with mock.patch.object(climod, "_tx", side_effect=_fake_tx):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                rc = climod.main(["find", "00000000-0000-0000-0000-000000000001", "수강료"])
            self.assertEqual(rc, 0)
            self.assertEqual(err.getvalue().strip(), "다 읽지 못한 파일 2개는 찾지 못했을 수 있습니다: clip.mp4, cut.csv")

            # rows on a fully read file -> read_status == "읽음", no unread warning
            out_r, err_r = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out_r), mock.patch("sys.stderr", err_r):
                rc_r = climod.main(["rows", "00000000-0000-0000-0000-000000000001", "tuition.xlsx"])
            self.assertEqual(rc_r, 0)
            self.assertEqual(json.loads(out_r.getvalue())["read_status"], "읽음")
            self.assertEqual(err_r.getvalue().strip(), "")

            # rows on a kept-not-read file -> Korean read_status + stderr warning
            out_v, err_v = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out_v), mock.patch("sys.stderr", err_v):
                rc_v = climod.main(["rows", "00000000-0000-0000-0000-000000000001", "clip.mp4"])
            self.assertEqual(rc_v, 0)
            self.assertEqual(json.loads(out_v.getvalue())["read_status"], "보관(읽지 않음): 지원하지 않는 파일 형식")
            self.assertEqual(err_v.getvalue().strip(), "다 읽지 못한 파일입니다: clip.mp4 (보관(읽지 않음): 지원하지 않는 파일 형식)")

        # More than 5 not_fully_read files -> "외 k개"
        many_files = [{"rel_path": f"u{i}.mp4", "kind": "other", "read_status": "kept, not read", "read_reason": None} for i in range(1, 8)]
        conn_many = _RowStubConn([], files=many_files)
        @contextmanager
        def _fake_many(_role): yield conn_many
        with mock.patch.object(climod, "_tx", side_effect=_fake_many):
            out_m, err_m = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", out_m), mock.patch("sys.stderr", err_m):
                rc_m = climod.main(["find", "00000000-0000-0000-0000-000000000001", "없음"])
            self.assertEqual(rc_m, 0)
            self.assertEqual(err_m.getvalue().strip(), "다 읽지 못한 파일 7개는 찾지 못했을 수 있습니다: u1.mp4, u2.mp4, u3.mp4, u4.mp4, u5.mp4 외 2개")

        # rows prints "전체 n건 중 m건만 표시" ONLY when its own 200-row limit cuts the answer
        rows_600 = [(i, [{"c": 1, "v": f"줄_{i:04d}"}]) for i in range(1, 601)]
        conn_600 = _RowStubConn([{"file": "many.csv", "sheet": "many", "decided": False, "cols": [{"c": 1, "name": "A"}], "rows": rows_600}])
        uid = "00000000-0000-0000-0000-000000000001"
        @contextmanager
        def _fake_600(_role): yield conn_600
        with mock.patch.object(climod, "_tx", side_effect=_fake_600):
            for args, exp_shown, exp_err in [
                (["rows", uid, "many.csv", "--from", "2", "--to", "4"], 3, ""),
                (["rows", uid, "many.csv", "--from", "550"], 51, ""),
                (["rows", uid, "many.csv", "--from", "401"], 200, ""),
                (["rows", uid, "many.csv", "--from", "400"], 200, "전체 600건 중 200건만 표시"),
                (["rows", uid, "many.csv", "--from", "1", "--to", "250"], 250, ""),
                (["rows", uid, "many.csv"], 200, "전체 600건 중 200건만 표시"),
            ]:
                bo, be = io.StringIO(), io.StringIO()
                with mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
                    self.assertEqual(climod.main(args), 0, args)
                self.assertEqual(json.loads(bo.getvalue())["shown"], exp_shown, args)
                self.assertEqual(be.getvalue().strip(), exp_err, args)

    def test_case15_ko_builtin_dates_default_text_limit_and_readme(self):
        import types, zipfile
        # Exact Korean built-in id sets (34 and 35 are dates; 32 and 33 stay times)
        self.assertEqual(set(parsemod._KO_DATE_FMT_IDS), {27, 28, 29, 30, 31, 34, 35, 36, *range(50, 59)})
        self.assertEqual(set(parsemod._KO_TIME_FMT_IDS), {32, 33})

        # _defined_numfmt_ids reads custom/overridden numFmtIds from styles.xml
        p_def = self.tmp / "styles_def.xlsx"
        with zipfile.ZipFile(p_def, "w") as z:
            z.writestr(
                "xl/styles.xml",
                '<?xml version="1.0"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<numFmts count="2"><numFmt numFmtId="30" formatCode="0"/><numFmt numFmtId="164" formatCode="0.00"/></numFmts>'
                '</styleSheet>',
            )
        self.assertEqual(parsemod._defined_numfmt_ids(p_def), {30, 164})

        p_no_ns = self.tmp / "styles_nons.xlsx"
        with zipfile.ZipFile(p_no_ns, "w") as z:
            z.writestr("xl/styles.xml", '<styleSheet><numFmts><numFmt numFmtId="32" formatCode="0"/></numFmts></styleSheet>')
        self.assertEqual(parsemod._defined_numfmt_ids(p_no_ns), {32})

        p_missing = self.tmp / "no_styles.xlsx"
        with zipfile.ZipFile(p_missing, "w") as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
        self.assertEqual(parsemod._defined_numfmt_ids(p_missing), set())

        # Temporary patch of BUILTIN_FORMATS leaves workbook-defined ids untouched and restores after
        builtin = {0: "General", 14: "mm-dd-yy", 21: "h:mm:ss"}
        seen = {}
        fake_num = types.SimpleNamespace(BUILTIN_FORMATS=builtin)
        fake_ws_mod = types.SimpleNamespace(Worksheet=type("WS", (), {"_clean_merge_range": lambda ws, mcr: None}))
        fake_rd_mod = types.SimpleNamespace(from_excel=lambda v, ep=None, timedelta=False: v, WINDOWS_EPOCH=None)
        class _FakeER:
            def __init__(self, f, read_only=False, data_only=False): pass
            def read(self):
                seen.update(builtin)
                raise RuntimeError("stop after read")
        fake_ex_mod = types.SimpleNamespace(ExcelReader=_FakeER)
        fake_ox = types.SimpleNamespace(
            reader=types.SimpleNamespace(excel=fake_ex_mod),
            worksheet=types.SimpleNamespace(_reader=fake_rd_mod, worksheet=fake_ws_mod),
            styles=types.SimpleNamespace(numbers=fake_num),
            load_workbook=lambda *a, **kw: None,
        )
        p_xlsx = self.tmp / "ko_check.xlsx"
        with zipfile.ZipFile(p_xlsx, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr(
                "xl/styles.xml",
                '<?xml version="1.0"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<numFmts count="2"><numFmt numFmtId="30" formatCode="0"/><numFmt numFmtId="164" formatCode="0.00"/></numFmts>'
                '</styleSheet>',
            )
        mods = {
            "openpyxl": fake_ox,
            "openpyxl.reader.excel": fake_ex_mod,
            "openpyxl.worksheet._reader": fake_rd_mod,
            "openpyxl.worksheet.worksheet": fake_ws_mod,
            "openpyxl.styles.numbers": fake_num,
        }
        with mock.patch.dict(sys.modules, mods):
            with self.assertRaises(RuntimeError):
                _parse_events(p_xlsx, ".xlsx", "ko_check")
        self.assertNotIn(30, seen)
        self.assertNotIn(164, seen)
        for nid in (27, 28, 29, 31, 34, 35, 36, *range(50, 59)):
            self.assertEqual(seen[nid], "mm-dd-yy", nid)
        for nid in (32, 33):
            self.assertEqual(seen[nid], "h:mm:ss", nid)
        # Restored cleanly even after exception
        self.assertEqual(builtin, {0: "General", 14: "mm-dd-yy", 21: "h:mm:ss"})

        # Default STUDIO_MAX_TEXT_CHARS is 5000000
        p_txt = self.tmp / "big_default.txt"
        p_txt.write_text("가" * 100_050 + "\n", encoding="utf-8")
        env_no_mt = {k: v for k, v in os.environ.items() if k != "STUDIO_MAX_TEXT_CHARS"}
        with mock.patch.dict(os.environ, env_no_mt, clear=True):
            ev = _parse_events(p_txt, ".txt", "big_default")[0]
        self.assertEqual(ev["read_status"], "read")
        self.assertEqual(len(ev["extracted_text"]), 100_050)

        # README.md names both env vars
        readme = (_REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("STUDIO_MAX_TEXT_CHARS", readme)
        self.assertIn("STUDIO_MAX_CELLS", readme)

    def test_case16_nfc_nfd_collision_file_numbers_and_preview_marker(self):
        import unicodedata
        nfc_f = unicodedata.normalize("NFC", "회비.csv")
        nfd_f = unicodedata.normalize("NFD", "회비.csv")
        mixed_f = unicodedata.normalize("NFC", "회") + unicodedata.normalize("NFD", "비") + ".csv"
        nfc_s = unicodedata.normalize("NFC", "회비")
        nfd_s = unicodedata.normalize("NFD", "회비")
        mixed_s = unicodedata.normalize("NFC", "회") + unicodedata.normalize("NFD", "비")
        self.assertNotEqual(nfc_f, nfd_f)
        self.assertNotIn(mixed_f, (nfc_f, nfd_f))

        conn = _RowStubConn([
            {"file": nfc_f, "sheet": nfc_s, "decided": False, "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "NFC내용"}])]},
            {"file": nfd_f, "sheet": nfd_s, "decided": False, "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "NFD내용"}])]},
            {"file": unicodedata.normalize("NFD", "명단.csv"), "sheet": unicodedata.normalize("NFD", "명단"), "decided": False, "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "단일"}])]},
        ])
        sorted_rels = sorted([nfc_f, nfd_f, unicodedata.normalize("NFD", "명단.csv")])
        num_of = {rel: i for i, rel in enumerate(sorted_rels, 1)}

        # find shows file_num for every file
        fr = lookmod.find_text(conn, "1", "내용")
        self.assertEqual(fr["matched"], 2)
        for h in fr["hits"]:
            self.assertEqual(h["file_num"], num_of[h["file"]])

        # Exact match wins for NFC and NFD
        self.assertIn("NFC내용", lookmod.load_rows(conn, "1", nfc_f)["rows"][0]["text"])
        self.assertIn("NFD내용", lookmod.load_rows(conn, "1", nfd_f)["rows"][0]["text"])
        # File numbers reach each
        self.assertIn("NFC내용", lookmod.load_rows(conn, "1", f"#{num_of[nfc_f]}")["rows"][0]["text"])
        self.assertIn("NFD내용", lookmod.load_rows(conn, "1", f"#{num_of[nfd_f]}")["rows"][0]["text"])
        # Unique NFC match still works
        self.assertIn("단일", lookmod.load_rows(conn, "1", unicodedata.normalize("NFC", "명단.csv"))["rows"][0]["text"])
        # Multiple NFC matches without exact match -> refused with one Korean line mentioning count & numbers
        @contextmanager
        def _fake_tx(_role): yield conn
        with mock.patch.object(climod, "_tx", side_effect=_fake_tx):
            bo, be = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
                rc = climod.main(["rows", "00000000-0000-0000-0000-000000000001", mixed_f])
        self.assertEqual(rc, 1)
        self.assertEqual(bo.getvalue().strip(), "")
        lines = [ln for ln in be.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn("2", lines[0])
        self.assertIn("번호", lines[0])
        self.assertIn(f"#{num_of[nfc_f]}", lines[0])
        self.assertIn(f"#{num_of[nfd_f]}", lines[0])

        # Ambiguous sheets inside one file
        conn_sh = _RowStubConn([
            {"file": "dup_sh.xlsx", "sheet": nfc_s, "decided": False, "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "S_NFC"}])]},
            {"file": "dup_sh.xlsx", "sheet": nfd_s, "decided": False, "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "S_NFD"}])]},
        ])
        self.assertIn("S_NFC", lookmod.load_rows(conn_sh, "1", "dup_sh.xlsx", nfc_s)["rows"][0]["text"])
        self.assertIn("S_NFD", lookmod.load_rows(conn_sh, "1", "dup_sh.xlsx", nfd_s)["rows"][0]["text"])
        with self.assertRaises(dbmod.PGError) as cm:
            lookmod.load_rows(conn_sh, "1", "dup_sh.xlsx", mixed_s)
        self.assertEqual(cm.exception.code, "P0002")
        self.assertIn("ambiguous_sheet:2", cm.exception.message)

        # render_look_html shows file numbers and marks duplicate NFC files
        look = {
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [
                {"num": 1, "rel_path": nfc_f, "sha256": "a" * 64, "size_bytes": 10, "kind": "spreadsheet", "read_status": "read", "place_status": "absent"},
                {"num": 2, "rel_path": nfd_f, "sha256": "b" * 64, "size_bytes": 10, "kind": "spreadsheet", "read_status": "read", "place_status": "absent"},
                {"num": 3, "rel_path": "단독.csv", "sha256": "c" * 64, "size_bytes": 10, "kind": "spreadsheet", "read_status": "read", "place_status": "absent"},
            ],
            "tables": [
                {"rel_path": nfc_f, "sheet_name": nfc_s, "row_count": 1, "header_row_count": 0, "columns": [], "likely_keys": [], "preview_rows": [], "truncated": False, "is_hidden": False},
                {"rel_path": nfd_f, "sheet_name": nfd_s, "row_count": 1, "header_row_count": 0, "columns": [], "likely_keys": [], "preview_rows": [], "truncated": False, "is_hidden": False},
            ],
            "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        }
        h = lookmod.render_look_html(look)
        self.assertIn("#1", h)
        self.assertIn("#2", h)
        self.assertIn("#3", h)
        self.assertIn("이름이 같은 파일이 또 있음", h)
        # Only the two colliding files get the marker
        self.assertGreaterEqual(h.count("이름이 같은 파일이 또 있음"), 2)
        self.assertNotIn("단독.csv (이름이 같은 파일이 또 있음)", h)

    def test_case17_csv_separator_no_guessing_and_manual_sep(self):
        # Strict _detect_csv_sep: ',' only when no tab/;/| anywhere and every non-empty row has >=2 equal fields
        cases = {
            "comma": ('이름,금액\n김하나,"185,000"\n', ","),
            "title": ("2026년 12월 수납표\n이름;금액\n김하나;185,000\n", None),
            "inch": ('품목\t값\n12" 파이프\t185,000\n', None),
            "headless": ("김하나;185,000\n이두리;92,500\n", None),
            "tab in comma": ("이름,계좌\t,금액\n김,123\t,185000\n", None),
            "one column": ("결석; 보강\n지각; 연락\n", None),
            "pipe": ("이름|금액\n김|185,000\n", None),
            "ragged": ("수납표\n이름,금액\n김,1\n", None),
            "empty": ("", None),
            "single_col": ("이름\n김하나\n", None),
        }
        for name, (txt, want) in cases.items():
            self.assertEqual(parsemod._detect_csv_sep(txt), want, name)

        # Ambiguous CSV stored line by line with kind='csv', partial status, and Korean reason
        p_semi = self.tmp / "semi.csv"
        p_semi.write_text("이름;금액;상태\n가나다;185,000;미납\n라마바;185,000;완납\n", encoding="utf-8")
        evs_semi_auto = _parse_events(p_semi, ".csv", "semi")
        self.assertEqual(len(evs_semi_auto), 1)
        dn = evs_semi_auto[0]
        self.assertEqual(dn["kind"], "csv")
        self.assertTrue(dn["read_status"].startswith("partial"))
        self.assertEqual(dn["meta"].get("reason"), "구분 기호를 사람이 정해야 함: intake --sep")
        self.assertEqual(dn["extracted_text"].splitlines(), ["이름;금액;상태", "가나다;185,000;미납", "라마바;185,000;완납"])

        # Explicit sep splits the file and records separator in meta
        bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
        try:
            parsemod._child_parse(p_semi, ".csv", "semi", bf, sep=";")
            bf.seek(0)
            evs_semi = [json.loads(ln) for ln in bf if ln.strip()]
        finally:
            bf.close()
            os.unlink(bf.name)
        rows_semi = [e for e in evs_semi if e["t"] == "row"]
        self.assertEqual([c["v"] for c in rows_semi[0]["cells"]], ["이름", "금액", "상태"])
        self.assertEqual([c["v"] for c in rows_semi[1]["cells"]], ["가나다", "185,000", "미납"])
        self.assertEqual(evs_semi[-1]["meta"].get("separator"), ";")

        # Ordinary comma file with quoted "185,000" -> comma, no separator key
        p_com = self.tmp / "comma.csv"
        p_com.write_text('이름,금액,상태\n가나다,"185,000",미납\n', encoding="utf-8")
        evs_com = _parse_events(p_com, ".csv", "comma")
        self.assertEqual([c["v"] for c in evs_com[2]["cells"]], ["가나다", "185,000", "미납"])
        self.assertNotIn("separator", evs_com[-1]["meta"])

        # rows and preview show Korean separator label and pass through Korean reason verbatim
        self.assertEqual(lookmod._status_ko("partial (separator unknown)", "구분 기호를 사람이 정해야 함: intake --sep"), "일부만 읽음: 구분 기호를 사람이 정해야 함: intake --sep")
        conn = _RowStubConn([
            {"file": "tab.csv", "sheet": "tab", "separator": "\t", "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "x"}])]},
            {"file": "semi.csv", "sheet": "semi", "separator": ";", "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "x"}])]},
            {"file": "comma.csv", "sheet": "comma", "separator": None, "cols": [{"c": 1, "name": "A"}], "rows": [(1, [{"c": 1, "v": "x"}])]},
        ], texts=[("raw.csv", "csv", "이름;금액\n김하나;1000\n")], files=[
            {"rel_path": "raw.csv", "kind": "csv", "read_status": "partial (separator unknown)", "read_reason": "구분 기호를 사람이 정해야 함: intake --sep"},
        ])
        self.assertEqual(lookmod.load_rows(conn, "1", "tab.csv").get("separator"), "구분: 탭")
        self.assertEqual(lookmod.load_rows(conn, "1", "semi.csv").get("separator"), "구분: 쌍반점")
        self.assertNotIn("separator", lookmod.load_rows(conn, "1", "comma.csv"))
        rr = lookmod.load_rows(conn, "1", "raw.csv")
        self.assertEqual(rr["rows"][1]["text"], "김하나;1000")
        self.assertEqual(rr["read_status"], "일부만 읽음: 구분 기호를 사람이 정해야 함: intake --sep")
        fr = lookmod.find_text(conn, "1", "김하나")
        self.assertEqual(fr["hits"][0]["text"], "김하나;1000")

        h = lookmod.render_look_html({
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [
                {"num": 1, "rel_path": "tab.csv", "sha256": "a" * 64, "size_bytes": 1, "kind": "spreadsheet", "read_status": "read", "place_status": "absent", "separator": "\t"},
                {"num": 2, "rel_path": "semi.csv", "sha256": "b" * 64, "size_bytes": 1, "kind": "spreadsheet", "read_status": "read", "place_status": "absent", "separator": ";"},
                {"num": 3, "rel_path": "raw.csv", "sha256": "c" * 64, "size_bytes": 1, "kind": "csv", "read_status": "partial (separator unknown)", "read_reason": "구분 기호를 사람이 정해야 함: intake --sep", "place_status": "absent", "separator": None},
            ],
            "tables": [], "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        })
        self.assertIn("구분: 탭", h)
        self.assertIn("구분: 쌍반점", h)
        self.assertIn("구분 기호를 사람이 정해야 함: intake --sep", h)

    def test_case18_list_command_and_sql_guards(self):
        conn = _RowStubConn([])
        conn.import_rows = [
            ("id-2", "2026-12-25 10:00:00+09", "committed", "/folder/new", 5),
            ("id-1", "2026-12-24 09:00:00+09", "open", "/folder/old", 2),
        ]
        items = lookmod.list_imports(conn)
        self.assertEqual([x["id"] for x in items], ["id-2", "id-1"])
        @contextmanager
        def _fake_tx(_role): yield conn
        with mock.patch.object(climod, "_tx", side_effect=_fake_tx):
            bo, be = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
                rc = climod.main(["list", "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(bo.getvalue())[0]["file_count"], 5)
            bt, bte = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdout", bt), mock.patch("sys.stderr", bte):
                rc2 = climod.main(["list"])
            self.assertEqual(rc2, 0)
            lines = [ln for ln in bt.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("id-2", lines[0])
            self.assertIn("/folder/new", lines[0])
            self.assertIn("확정됨", lines[0])
            self.assertIn("5", lines[0])

        sql = (_REPO / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertIn("b.sheet_id>a.sheet_id AND b.vn<>a.vn", sql)
        self.assertIn("count(DISTINCT sheet_id)>1", sql)
        self.assertNotIn("count(DISTINCT vn) OVER", sql)
        self.assertIn("ambiguous_file", sql)
        self.assertIn("ambiguous_sheet", sql)
        self.assertIn("ORDER BY imported_at DESC", (_REPO / "studio" / "look.py").read_text(encoding="utf-8"))

    def test_case19_intake_sep_validation_photo_pdf_destroy_missing_blobs(self):
        # 1) intake --sep refuses missing file or bad word before anything is stored (1 Korean line)
        in_d = self.tmp / "sep_in"
        in_d.mkdir()
        (in_d / "data.csv").write_text("이름;금액\n김;1000\n", encoding="utf-8")
        fdir = self.tmp / "sep_blobs"
        for bad_spec in ("nope.csv=tab", "data.csv=colon", "data.csv"):
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
                 mock.patch.object(climod, "connect", side_effect=AssertionError("DB must not be opened")), \
                 mock.patch("sys.stderr", err):
                rc = climod.main(["intake", str(in_d), "--sep", bad_spec])
            self.assertEqual(rc, 1, bad_spec)
            lines = [ln for ln in err.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (bad_spec, err.getvalue()))
            self.assertRegex(lines[0], r"[가-힣]")
        self.assertFalse(fdir.exists())

        # 2) Photos: kept, EXIF facts preserved, status is not read, no OCR
        jpg = self.tmp / "pic.jpg"
        mod_dt = b"2026:03:02 10:15:00\x00"
        orig_dt = b"2026:01:02 03:04:05\x00"
        es = [struct.pack("<HHII", 0x0132, 2, len(mod_dt), 64), struct.pack("<HHII", 0x8769, 4, 1, 96), struct.pack("<HHII", 0x8825, 4, 1, 140)]
        buf = bytearray(b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", len(es)) + b"".join(es) + struct.pack("<I", 0))
        buf.extend(b"\x00" * (64 - len(buf)) + mod_dt)
        buf.extend(b"\x00" * (96 - len(buf)) + struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(orig_dt), 116) + struct.pack("<I", 0))
        buf.extend(b"\x00" * (116 - len(buf)) + orig_dt)
        buf.extend(b"\x00" * (140 - len(buf)) + b"37.5,127.0\x00\x00")
        app1 = b"Exif\x00\x00" + bytes(buf)
        jpg.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")
        with mock.patch("studio.parse.subprocess.run", side_effect=AssertionError("photo must not run OCR")):
            ev_img = _parse_events(jpg, ".jpg", "pic")[0]
        self.assertEqual(ev_img["kind"], "image")
        self.assertEqual(ev_img["read_status"], "not read")
        self.assertEqual(ev_img["taken_at"], "2026:01:02 03:04:05")
        self.assertEqual(ev_img["place_status"], "present")
        self.assertIsNone(ev_img.get("extracted_text"))

        # 3) PDF: never plainly "read"; stderr and non-zero exit code named in reason
        pdf = self.tmp / "doc.pdf"
        pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"), \
             mock.patch("studio.parse.subprocess.run", return_value=subprocess.CompletedProcess(["pdftotext"], 0, "Hello p1\x0c", "")):
            ev_pdf = _parse_events(pdf, ".pdf", "doc")[0]
        self.assertTrue(ev_pdf["read_status"].startswith("partial"))
        self.assertIn("글자만 읽음, 그림과 스캔은 읽지 않음", ev_pdf["meta"]["reason"])
        self.assertIn("글자만 읽음, 그림과 스캔은 읽지 않음", lookmod._status_ko(ev_pdf["read_status"], ev_pdf["meta"]["reason"]))

        with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"), \
             mock.patch("studio.parse.subprocess.run", return_value=subprocess.CompletedProcess(["pdftotext"], 2, "Partial text\x0c", "Syntax Warning: bad xref\n")):
            ev_pdf2 = _parse_events(pdf, ".pdf", "doc")[0]
        self.assertTrue(ev_pdf2["read_status"].startswith("partial"))
        self.assertIn("글자만 읽음, 그림과 스캔은 읽지 않음", ev_pdf2["meta"]["reason"])
        self.assertIn("2", ev_pdf2["meta"]["reason"])
        self.assertIn("Syntax Warning: bad xref", ev_pdf2["meta"]["reason"])

        with mock.patch("studio.parse.shutil.which", return_value="/usr/bin/pdftotext"), \
             mock.patch("studio.parse.subprocess.run", return_value=subprocess.CompletedProcess(["pdftotext"], 1, "", "Encrypted PDF\n")):
            ev_pdf3 = _parse_events(pdf, ".pdf", "doc")[0]
        self.assertEqual(ev_pdf3["read_status"], "not read")
        self.assertIn("1", ev_pdf3["meta"]["reason"])
        self.assertIn("Encrypted PDF", ev_pdf3["meta"]["reason"])

        # 4) destroy names missing_blobs and exits 1
        miss_sha = "a" * 64
        class _MissConn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self): yield self
            def execute(self, sql, params=None): pass
            def one(self, sql, params=None):
                return ({"import_id": params[0], "unreferenced_sha256s": [miss_sha]},)
        bo, be = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.tmp), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "connect", return_value=_MissConn()), \
             mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
            rc_m = climod.main(["destroy", "00000000-0000-0000-0000-000000000001"])
        self.assertEqual(rc_m, 1)
        self.assertEqual(json.loads(bo.getvalue())["missing_blobs"], [miss_sha])
        self.assertRegex(be.getvalue(), r"[가-힣]")

    def test_case20_database_url_validation_and_vacuum_warning(self):
        # 5) DATABASE_URL only allows Unix socket dir, localhost, 127.0.0.1, ::1, and only ?host= query param
        for bad_dsn in (
            "postgres://u:p@db.example.com:5432/studio",
            "postgres://u:p@10.0.0.1:5432/studio",
            "postgres://u:p@127.0.0.2:5432/studio",
            "postgres://u:p@localhost:5432/studio?sslmode=disable",
            "postgres://u:p@/studio?host=/var/run/postgresql&options=-csearch_path=evil",
            "postgres://u:p@/studio?host=remote.host",
            "postgres://u:p@evil.com/studio?host=/var/run/postgresql",
        ):
            with self.assertRaises(ValueError, msg=bad_dsn) as cm:
                dbmod.PGConn(bad_dsn)
            self.assertRegex(str(cm.exception), r"[가-힣]", bad_dsn)

        # Accepted hosts pass validation (fail only on connecting to closed port/socket)
        for good_dsn in (
            "postgres://u:p@localhost:1/studio",
            "postgres://u:p@127.0.0.1:1/studio",
            "postgres://u:p@[::1]:1/studio",
            "postgres://u:p@/studio?host=/nonexistent_pg_sock_dir",
        ):
            with self.assertRaises(OSError, msg=good_dsn):
                dbmod.PGConn(good_dsn)

        # 6) Server WARNING notice during VACUUM counts table as not vacuumed
        fake_c = dbmod.PGConn.__new__(dbmod.PGConn)
        fake_c.notices = []
        fake_c._busy = True
        warn_b = b"VWARNING\x00SWARNING\x00Mskipping \"cell\" --- permission denied\x00\x00"
        msgs = [(b"N", warn_b), (b"Z", b"I")]
        fake_c._msg = mock.Mock(side_effect=msgs)
        fake_c._drain()
        self.assertTrue(any(n.get("V") == "WARNING" for n in fake_c.notices))

        class _WarnConn:
            def __init__(self):
                self.notices = []
            def execute(self, sql, params=None):
                self.notices = [{"V": "WARNING", "M": "skipping"}] if sql == "VACUUM raw.cell" else []
        self.assertEqual(climod._vacuum_raw(_WarnConn()), ["raw.cell"])

    def test_case21_sql_cuts_full_compare_omitted_and_no_analyze(self):
        sql = (_REPO / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        # 7) Truncations end with '…'; full-length comparisons without md5 hash shortcut
        self.assertIn("raw._cut(", sql)
        self.assertNotIn("left(raw._cell_text(", sql)
        self.assertNotIn("left(btrim(raw_value", sql)
        self.assertNotIn("left(btrim(c.raw_value", sql)
        self.assertNotIn("left(btrim(COALESCE", sql)
        self.assertNotIn("'__h:'||md5(", sql)
        self.assertNotIn("md5(string_agg(", sql)
        # 8) Omitted findings tracked per scope and emitted on set_header
        self.assertIn("scope", sql)
        self.assertIn("GROUP BY kind", sql)
        # 9) No ANALYZE on raw tables or temp tables
        self.assertNotRegex(sql, r"(?i)\bANALYZE\s+(raw\.|_k)")
        self.assertNotIn("not_kept_count", "")  # sanity
        self.assertIn("not_kept_count", sql)

    def test_case22_fsync_corrupt_blob_replace_path_finding_export_nocluster_not_kept(self):
        # 10) fsync of file and dir before DB names it; corrupt existing blob replaced with finding
        fdir = self.tmp / "fsync_blobs"
        src = self.tmp / "orig.csv"
        src.write_text("a,b\n1,2\n", encoding="utf-8")
        fsync_calls = []
        real_fsync = os.fsync
        with mock.patch("studio.parse.os.fsync", side_effect=lambda fd: (fsync_calls.append(fd), real_fsync(fd))[1]):
            res = parsemod.stream_store_file(src, fdir)
        sha, size, dst = res
        self.assertGreaterEqual(len(fsync_calls), 2)
        self.assertFalse(getattr(res, "replaced", False))

        # Corrupt the existing blob and re-store: replaced=True and content restored
        dst.write_bytes(b"corrupted!")
        res2 = parsemod.stream_store_file(src, fdir)
        self.assertTrue(getattr(res2, "replaced", False))
        self.assertEqual(dst.read_bytes(), b"a,b\n1,2\n")

        # 11) Whenever stored path differs from disk name, finding holds both, original whole
        pd_dir = self.tmp / "path_diff"
        pd_dir.mkdir()
        long_seg = ("가" * 80) + ".csv"
        (pd_dir / long_seg).write_text("a,b\n1,2\n", encoding="utf-8")
        items, notes, _ = parsemod.walk_safe_folder(pd_dir)
        self.assertEqual(len(items), 1)
        sr = items[0][0]
        self.assertNotEqual(sr, long_seg)
        match = [n for n in notes if n[3].get("stored_path") == sr]
        self.assertEqual(len(match), 1, notes)
        self.assertEqual(match[0][3].get("original_path"), long_seg)

        # Collision rename (UTF-8 vs CP949 with same decoded name) also emits finding with both
        col_dir = self.tmp / "col_diff"
        col_dir.mkdir()
        (col_dir / "학생.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        with open(os.path.join(os.fsencode(col_dir), "학생.csv".encode("cp949")), "wb") as f:
            f.write("a,b\n3,4\n".encode("cp949"))
        c_items, c_notes, _ = parsemod.walk_safe_folder(col_dir)
        self.assertEqual(len(c_items), 2)
        self.assertTrue(any("__raw_" in n[3].get("stored_path", "") and n[3].get("original_path") == "학생.csv" for n in c_notes), c_notes)

        # 12a) export never overwrites existing file or existing directory
        existing_file = self.tmp / "already.txt"
        existing_file.write_text("keep me", encoding="utf-8")
        existing_dir = self.tmp / "already_dir"
        existing_dir.mkdir()
        for tgt in (existing_file, existing_dir):
            bo, be = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
                 mock.patch.object(climod, "connect", side_effect=AssertionError("must stop before DB")), \
                 mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
                rc = climod.main(["export", "00000000-0000-0000-0000-000000000001", str(tgt)])
            self.assertEqual(rc, 1, tgt)
            lines = [ln for ln in be.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, be.getvalue())
            self.assertRegex(lines[0], r"[가-힣]")
        self.assertEqual(existing_file.read_text(encoding="utf-8"), "keep me")

        # 12b) intake reports not-kept count on stderr and find names that number
        nk_dir = self.tmp / "nk_in"
        nk_dir.mkdir()
        (nk_dir / "ok.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        os.symlink(existing_file, nk_dir / "link1.csv")
        os.mkfifo(nk_dir / "fifo1")
        nk_calls = []
        class _NKConn:
            def execute(self, sql, params=None):
                nk_calls.append((sql, params))
            def one(self, sql, params=None):
                if "open_import" in sql: return ("00000000-0000-0000-0000-000000000055",)
                if "add_file" in sql: return (1,)
                return (1, 2)
        @contextmanager
        def _nk_tx(_role): yield _NKConn()
        err_nk = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "_tx", side_effect=_nk_tx), \
             mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", err_nk):
            rc_nk = climod.main(["intake", str(nk_dir)])
        self.assertEqual(rc_nk, 0)
        self.assertIn("2", err_nk.getvalue())
        self.assertRegex(err_nk.getvalue(), r"[가-힣]")
        self.assertTrue(any("set_not_kept" in s and p[1] == 2 for s, p in nk_calls), nk_calls)

        conn_nk = _RowStubConn([], texts=[("ok.csv", "text", "찾는말\n")], not_kept=2)
        @contextmanager
        def _f_tx(_role): yield conn_nk
        fo, fe = io.StringIO(), io.StringIO()
        with mock.patch.object(climod, "_tx", side_effect=_f_tx), \
             mock.patch("sys.stdout", fo), mock.patch("sys.stderr", fe):
            rc_f = climod.main(["find", "00000000-0000-0000-0000-000000000001", "찾는말"])
        self.assertEqual(rc_f, 0)
        self.assertEqual(json.loads(fo.getvalue())["not_kept"], 2)
        self.assertIn("2", fe.getvalue())
        self.assertRegex(fe.getvalue(), r"[가-힣]")

    def test_case23_find_two_phase_and_rows_sql_limits(self):
        rows_10 = [(i, [{"c": 1, "v": f"항목_{i:02d} 공통"}, {"c": 2, "v": "값" if i != 3 else None, "ism": i in (2, 3), "mr": "B2:B3" if i in (2, 3) else None}]) for i in range(1, 11)]
        rows_10[0][1].append({"c": 3, "v": "300", "f": "=100+200", "isf": True})
        conn = _RowStubConn([{
            "file": "a.xlsx", "sheet": "S1", "decided": True, "header_rows": [1],
            "cols": [{"c": 1, "name": "이름", "is_named": True}, {"c": 2, "name": "그룹", "is_named": True}, {"c": 3, "name": "합계", "is_named": True}],
            "rows": rows_10,
        }])
        res = lookmod.find_text(conn, "1", "공통", limit=2)
        self.assertEqual((res["matched"], res["shown"]), (10, 2))
        self.assertEqual([h["row"] for h in res["hits"]], [1, 2])
        render_calls = [(s, p) for s, p in conn.calls if "jsonb_to_recordset" in s]
        self.assertEqual(len(render_calls), 1)
        self.assertEqual(render_calls[0][1][1], [{"sheet_id": 1, "row_num": 1}, {"sheet_id": 1, "row_num": 2}])
        self.assertFalse(any("_cell_text" in s and "jsonb_to_recordset" not in s for s, _ in conn.calls))

        # limit=0 counts all matches without rendering any row
        conn.calls.clear()
        res0 = lookmod.find_text(conn, "1", "공통", limit=0)
        self.assertEqual((res0["matched"], res0["shown"], res0["hits"]), (10, 0, []))
        self.assertFalse(any("_cell_text" in s for s, _ in conn.calls))

        # Merged range & formula still match
        self.assertEqual([h["row"] for h in lookmod.find_text(conn, "1", "값")["hits"]], [1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual([h["row"] for h in lookmod.find_text(conn, "1", "=100+200")["hits"]], [1])

        # rows pushes --from, --to, and default 200 (LIMIT 201) into SQL
        conn.calls.clear()
        rep_def, cut_def = lookmod._load_rows_inner(conn, "1", "a.xlsx", "S1", from_row=3, to_row=None)
        self.assertFalse(cut_def)
        self.assertEqual(rep_def["total"], 10)
        self.assertEqual([r["row"] for r in rep_def["rows"]], list(range(3, 11)))
        row_sqls = [(s, p) for s, p in conn.calls if "_cell_text" in s]
        self.assertEqual(len(row_sqls), 1)
        self.assertIn("c.row_num>=$3", row_sqls[0][0])
        self.assertIn("LIMIT 201", row_sqls[0][0])
        self.assertEqual(row_sqls[0][1][2], 3)

        conn.calls.clear()
        rep_rng, cut_rng = lookmod._load_rows_inner(conn, "1", "a.xlsx", "S1", from_row=2, to_row=4)
        self.assertFalse(cut_rng)
        self.assertEqual([r["row"] for r in rep_rng["rows"]], [2, 3, 4])
        row_sqls2 = [(s, p) for s, p in conn.calls if "_cell_text" in s]
        self.assertIn("c.row_num>=$3", row_sqls2[0][0])
        self.assertIn("c.row_num<=$4", row_sqls2[0][0])
        self.assertNotIn("LIMIT", row_sqls2[0][0])

    def test_case24_csv_thousands_comma_and_strict_quotes(self):
        for name, txt, want in (
            ("name_amount", "김가나 185,000\n이다라 92,500\n", None),
            ("bare_amount", "185,000\n92,500\n", None),
            ("one_to_three_digits", "1,234\n5,678\n", None),
            ("two_digits", "12,345\n67,890\n", None),
            ("quoted_thousands", '이름,금액\n김하나,"185,000"\n', ","),
            ("quoted_first", '이름,번호\n"185",000\n', ","),
            ("four_digits_left", "a,b\n1234,000\n", ","),
            ("two_digits_right", "a,b\n1,23\n", ","),
            ("four_digits_right", "a,b\n1,2345\n", ","),
        ):
            self.assertEqual(parsemod._detect_csv_sep(txt), want, name)

        # Unquoted thousands line stored as lines (auto)
        p_th = self.tmp / "thousands.csv"
        p_th.write_text("김가나 185,000\n이다라 92,500\n", encoding="utf-8")
        dn_th = _parse_events(p_th, ".csv", "thousands")[0]
        self.assertEqual(dn_th["kind"], "csv")
        self.assertTrue(dn_th["read_status"].startswith("partial"))
        self.assertEqual(dn_th["meta"]["reason"], "구분 기호를 사람이 정해야 함: intake --sep")

        def _parse_with_sep(path: Path, sep: str):
            bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
            try:
                parsemod._child_parse(path, ".csv", path.stem, bf, sep=sep)
                bf.seek(0)
                return [json.loads(ln) for ln in bf if ln.strip()]
            finally:
                bf.close()
                os.unlink(bf.name)

        # Bad quote (strict=True raises): auto and with --sep
        p_bad = self.tmp / "badq.csv"
        p_bad.write_text('a,b\n1,"2"x\n', encoding="utf-8")
        dn_bad_auto = _parse_events(p_bad, ".csv", "badq")[0]
        self.assertEqual(dn_bad_auto["kind"], "csv")
        self.assertTrue(dn_bad_auto["read_status"].startswith("partial"))
        self.assertEqual(dn_bad_auto["meta"]["reason"], "따옴표가 맞지 않아 줄 그대로 둠")
        for sp in (",", ";", "\t", "|"):
            p_bs = self.tmp / f"badq_{ord(sp)}.csv"
            p_bs.write_text(f'a{sp}b\n1{sp}"2"x\n', encoding="utf-8")
            evs = _parse_with_sep(p_bs, sp)
            self.assertEqual(len(evs), 1, sp)
            self.assertEqual(evs[0]["kind"], "csv", sp)
            self.assertTrue(evs[0]["read_status"].startswith("partial"), sp)
            self.assertEqual(evs[0]["meta"]["reason"], "따옴표가 맞지 않아 줄 그대로 둠", sp)
            self.assertEqual(evs[0]["extracted_text"].splitlines(), [f"a{sp}b", f'1{sp}"2"x'], sp)

        # Unclosed quote on row 2 after valid row 1 with --sep emits NO sheet rows
        p_unc = self.tmp / "unc.csv"
        p_unc.write_text('a,b\n1,2\n3,"4\n5,6\n', encoding="utf-8")
        evs_unc = _parse_with_sep(p_unc, ",")
        self.assertEqual(len(evs_unc), 1)
        self.assertEqual(evs_unc[0]["kind"], "csv")
        self.assertEqual(evs_unc[0]["meta"]["reason"], "따옴표가 맞지 않아 줄 그대로 둠")

        # Multiline quoted field with tab -> stored as lines with bad-quote reason
        p_tab_ml = self.tmp / "tab_ml.csv"
        p_tab_ml.write_text('a\tb\n1\t"line1\nline2"\n', encoding="utf-8")
        evs_tab_ml = _parse_with_sep(p_tab_ml, "\t")
        self.assertEqual(len(evs_tab_ml), 1)
        self.assertEqual(evs_tab_ml[0]["kind"], "csv")
        self.assertTrue(evs_tab_ml[0]["read_status"].startswith("partial"))
        self.assertEqual(evs_tab_ml[0]["meta"]["reason"], "따옴표가 맞지 않아 줄 그대로 둠")

        # Multiline quoted field with ',' or ';' -> stays one cell, partial + "칸 안에 줄바꿈 있음"
        for sp, fn in ((",", "c_ml.csv"), (";", "s_ml.csv")):
            p_ml = self.tmp / fn
            p_ml.write_text(f'a{sp}b\n1{sp}"line1\nline2"\n', encoding="utf-8")
            evs_ml = _parse_with_sep(p_ml, sp)
            rows_ml = [e for e in evs_ml if e["t"] == "row"]
            self.assertEqual(len(rows_ml), 2, sp)
            self.assertEqual(rows_ml[1]["cells"][1]["v"], "line1\nline2", sp)
            self.assertEqual(evs_ml[-1]["kind"], "spreadsheet", sp)
            self.assertTrue(evs_ml[-1]["read_status"].startswith("partial"), sp)
            self.assertEqual(evs_ml[-1]["meta"]["reason"], "칸 안에 줄바꿈 있음", sp)
        self.assertIn("따옴표가 맞지 않아 줄 그대로 둠", lookmod._status_ko("partial (bad quote)", "따옴표가 맞지 않아 줄 그대로 둠"))
        self.assertIn("칸 안에 줄바꿈 있음", lookmod._status_ko("partial (multiline cell)", "칸 안에 줄바꿈 있음"))

    def test_case25_sep_pipe_and_non_csv_refusal(self):
        in_d = self.tmp / "pipe_in"
        in_d.mkdir()
        (in_d / "pipe.csv").write_text("이름|금액\n가나|1000\n", encoding="utf-8")
        (in_d / "note.txt").write_text("a|b\n1|2\n", encoding="utf-8")
        (in_d / "book.xlsx").write_bytes(b"PK")
        (in_d / "pic.jpg").write_bytes(b"\xff\xd8")
        items, _, _ = parsemod.walk_safe_folder(in_d)
        self.assertEqual(climod._parse_sep_specs(["pipe.csv=pipe"], items, in_d), {"pipe.csv": "|"})

        # Pipe separator parsed and labelled in Korean
        bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
        try:
            parsemod._child_parse(in_d / "pipe.csv", ".csv", "pipe", bf, sep="|")
            bf.seek(0)
            evs = [json.loads(ln) for ln in bf if ln.strip()]
        finally:
            bf.close(); os.unlink(bf.name)
        self.assertEqual(evs[-1]["meta"].get("separator"), "|")
        self.assertEqual([c["v"] for c in evs[2]["cells"]], ["가나", "1000"])
        self.assertEqual(lookmod._sep_ko("|"), "구분: 세로줄")
        h = lookmod.render_look_html({
            "import": {"id": "1", "state": "open", "purpose": "p", "actor": "a"},
            "files": [{"num": 1, "rel_path": "pipe.csv", "sha256": "a" * 64, "size_bytes": 1, "kind": "spreadsheet", "read_status": "read", "place_status": "absent", "separator": "|"}],
            "tables": [], "findings": [], "orphans": {"count": 0, "sha256s": [], "temp_files": []},
        })
        self.assertIn("구분: 세로줄", h)

        # --sep for non-csv refuses before DB or storage with 1 Korean line
        fdir = self.tmp / "pipe_blobs"
        for bad_spec in ("note.txt=tab", "book.xlsx=comma", "pic.jpg=pipe"):
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
                 mock.patch.object(climod, "connect", side_effect=AssertionError("DB must not be opened")), \
                 mock.patch("sys.stderr", err):
                rc = climod.main(["intake", str(in_d), "--sep", bad_spec])
            self.assertEqual(rc, 1, bad_spec)
            lines = [ln for ln in err.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (bad_spec, err.getvalue()))
            self.assertRegex(lines[0], r"[가-힣]", bad_spec)
        self.assertFalse(fdir.exists())

    def test_case26_database_url_scheme_validation(self):
        for bad_dsn in (
            "http://localhost/studio",
            "mysql://127.0.0.1/studio",
            "file:///tmp/studio",
            "localhost/studio",
            "POSTGRES://localhost/studio",
            "postgres:/studio",
            "",
        ):
            with self.assertRaises(ValueError, msg=repr(bad_dsn)) as cm:
                dbmod.PGConn(bad_dsn)
            self.assertRegex(str(cm.exception), r"[가-힣]", bad_dsn)

        # Via CLI: one Korean line, exit 1, no traceback
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"DATABASE_URL": "http://localhost/studio"}), \
             mock.patch("sys.stderr", err):
            rc = climod.main(["list"])
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err.getvalue())
        lines = [ln for ln in err.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, err.getvalue())
        self.assertRegex(lines[0], r"[가-힣]")

        for good_dsn in ("postgres://u:p@127.0.0.1:1/studio", "postgresql://u:p@127.0.0.1:1/studio"):
            with self.assertRaises(OSError, msg=good_dsn):
                dbmod.PGConn(good_dsn)

    def test_case27_export_atomic_temp_missing_and_damaged(self):
        fdir = self.tmp / "exp_blobs"
        fdir.mkdir(mode=0o700)
        ok_data = b"hello good\n"
        ok_sha = hashlib.sha256(ok_data).hexdigest()
        (fdir / ok_sha[:2]).mkdir(mode=0o700)
        (fdir / ok_sha[:2] / ok_sha).write_bytes(ok_data)
        dmg_data = b"expected original\n"
        dmg_sha = hashlib.sha256(dmg_data).hexdigest()
        (fdir / dmg_sha[:2]).mkdir(mode=0o700, exist_ok=True)
        (fdir / dmg_sha[:2] / dmg_sha).write_bytes(b"corrupted!!")
        miss_sha = "f" * 64
        class _ExpConn:
            def one(self, sql, params=None): return (1,)
            def query(self, sql, params=None):
                if "FROM raw.file" in sql:
                    return [("ok.txt", ok_sha), ("sub/damaged.txt", dmg_sha), ("sub/missing.txt", miss_sha)]
                return []
        @contextmanager
        def _etx(_role): yield _ExpConn()
        dest = self.tmp / "exp_out"
        linked = []
        real_link = os.link
        def _track_link(src, dst, *a, **kw):
            linked.append((Path(src).name, Path(dst).name))
            return real_link(src, dst, *a, **kw)
        bo, be = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "_tx", side_effect=_etx), \
             mock.patch("studio.cli.os.link", side_effect=_track_link), \
             mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
            rc = climod.main(["export", "00000000-0000-0000-0000-000000000001", str(dest)])
        self.assertEqual(rc, 1)
        rep = json.loads(bo.getvalue())
        self.assertEqual(rep["exported_files"], 1)
        self.assertEqual(rep["missing_files"], ["sub/missing.txt"])
        self.assertEqual(rep["damaged_files"], ["sub/damaged.txt"])
        self.assertTrue(any(s.startswith(".tmp.") and d == "ok.txt" for s, d in linked), linked)
        self.assertEqual((dest / "ok.txt").read_bytes(), ok_data)
        self.assertEqual(stat.S_IMODE(os.stat(dest / "ok.txt").st_mode), 0o600)
        self.assertFalse((dest / "sub" / "damaged.txt").exists())
        self.assertFalse((dest / "sub" / "missing.txt").exists())
        leftover = [p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()]
        self.assertEqual(leftover, ["ok.txt"])
        self.assertIn("sub/missing.txt", be.getvalue())
        self.assertIn("sub/damaged.txt", be.getvalue())
        self.assertRegex(be.getvalue(), r"[가-힣]")

    def test_case28_ctrl_c_one_korean_line_exit_130(self):
        uid = "00000000-0000-0000-0000-000000000001"
        for argv, target in (
            (["list"], "list_imports"),
            (["find", uid, "x"], "find_text"),
            (["rows", uid, "a.csv"], "_load_rows_inner"),
            (["serve", uid], "cmd_serve"),
        ):
            @contextmanager
            def _ok_tx(_role): yield object()
            bo, be = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"DATABASE_URL": "postgres://127.0.0.1/y", "STUDIO_FILES": str(self.tmp)}), \
                 mock.patch.object(climod, "_tx", side_effect=_ok_tx), \
                 mock.patch.object(climod, target, side_effect=KeyboardInterrupt), \
                 mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
                rc = climod.main(argv)
            self.assertEqual(rc, 130, argv)
            self.assertEqual(bo.getvalue(), "", argv)
            self.assertNotIn("Traceback", be.getvalue(), argv)
            lines = [ln for ln in be.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (argv, be.getvalue()))
            self.assertRegex(lines[0], r"[가-힣]", (argv, lines))

    def test_case29_no_abbrev_drop_index_defaults_uuid_check_and_export_0700(self):
        # 6: allow_abbrev=False rejects abbreviated options on main and subparsers
        uid = "00000000-0000-0000-0000-000000000001"
        for bad_argv in (
            ["intake", "--p", "why", str(self.tmp)],
            ["serve", uid, "--ho", "0.0.0.0"],
            ["find", uid, "x", "--lim", "1"],
        ):
            # Nothing may start: an accepted option must fail here, not serve until a timeout signals it.
            with self.assertRaises(SystemExit, msg=bad_argv) as se:
                with mock.patch.object(climod, "cmd_serve", return_value=0), mock.patch.object(climod, "cmd_intake", return_value=0), \
                     mock.patch.object(climod, "_tx", side_effect=AssertionError("parsed")), mock.patch("sys.stderr", io.StringIO()):
                    climod.main(bad_argv)
            self.assertEqual(se.exception.code, 2, bad_argv)

        # 10: idx_raw_cell_imp removed from migration and dropped where it exists
        sql = (_REPO / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertNotIn("CREATE INDEX IF NOT EXISTS idx_raw_cell_imp", sql)
        self.assertIn("DROP INDEX IF EXISTS raw.idx_raw_cell_imp", sql)

        # 11: STUDIO_MAX_CELLS default 500000, reader timeout 120 s, README updated
        p_csv = self.tmp / "big_25k.csv"
        p_csv.write_text("a,b,c,d,e\n" + "".join(f"{i},v,w,x,y\n" for i in range(25000)), encoding="utf-8")
        env_clean = {k: v for k, v in os.environ.items() if k not in ("STUDIO_MAX_CELLS", "STUDIO_CHILD_TIMEOUT")}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            evs = _parse_events(p_csv, ".csv", "big_25k")
        self.assertEqual(evs[-1]["read_status"], "read")
        readme = (_REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("500000", readme)
        self.assertIn("120 s", readme)
        self.assertNotIn("100000", readme)
        self.assertNotIn("60 s", readme)
        parse_src = (_REPO / "studio" / "parse.py").read_text(encoding="utf-8")
        self.assertIn('STUDIO_CHILD_TIMEOUT", "120"', parse_src)
        self.assertIn('STUDIO_MAX_CELLS", "500000"', parse_src)

        # 12: non-UUID import_id refused before anything goes to the database
        for bad_cmd in (
            ["header", "not-a-uuid", "a.csv", "a", "1"],
            ["look", "not-a-uuid"],
            ["find", "not-a-uuid", "needle"],
            ["rows", "not-a-uuid", "a.csv"],
            ["confirm", "not-a-uuid"],
            ["abort", "not-a-uuid"],
            ["destroy", "not-a-uuid"],
            ["export", "not-a-uuid", str(self.tmp / "never_created")],
            ["serve", "not-a-uuid"],
        ):
            bo, be = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"DATABASE_URL": "postgres://127.0.0.1/y", "STUDIO_FILES": str(self.tmp)}), \
                 mock.patch.object(climod, "connect", side_effect=AssertionError("DB must not be opened")), \
                 mock.patch("sys.stdout", bo), mock.patch("sys.stderr", be):
                rc = climod.main(bad_cmd)
            self.assertEqual(rc, 1, bad_cmd)
            self.assertEqual(bo.getvalue(), "", bad_cmd)
            self.assertNotIn("Traceback", be.getvalue(), bad_cmd)
            lines = [ln for ln in be.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (bad_cmd, be.getvalue()))
            self.assertRegex(lines[0], r"[가-힣]", (bad_cmd, lines))

        # 13: export creates its directories with mode 0700 even under umask 0000
        old_umask = os.umask(0o000)
        self.addCleanup(os.umask, old_umask)
        fdir = self.tmp / "exp0700_blobs"
        fdir.mkdir(mode=0o700)
        data = b"secret row\n"
        sha = hashlib.sha256(data).hexdigest()
        (fdir / sha[:2]).mkdir(mode=0o700)
        (fdir / sha[:2] / sha).write_bytes(data)
        class _Exp0700Conn:
            def one(self, sql, params=None): return (1,)
            def query(self, sql, params=None):
                if "FROM raw.file" in sql: return [("a/b/ok.txt", sha)]
                return []
        @contextmanager
        def _e0700_tx(_role): yield _Exp0700Conn()
        dest_root = self.tmp / "exp_parent" / "exp_out"
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "_tx", side_effect=_e0700_tx), \
             mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            rc = climod.main(["export", uid, str(dest_root)])
        self.assertEqual(rc, 0)
        for d in (dest_root.parent, dest_root, dest_root / "a", dest_root / "a" / "b"):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700, d)
        self.assertEqual(stat.S_IMODE(os.stat(dest_root / "a" / "b" / "ok.txt").st_mode), 0o600)

    def test_case30_amount_with_unit_is_asked_and_damaged_exif_is_unchecked(self):
        # README guarantee 5: an unquoted amount with a unit never proves the comma
        for name, txt, want in (
            ("won", "김가나 185,000원\n이다라 92,500원\n", None),
            ("count", "연필 185,000개\n공책 92,500개\n", None),
            ("won_after_comma", "김가나,185,000원\n이다라,92,500원\n", None),
            ("trailing_space", "김가나 185,000 \n이다라 92,500 \n", None),
            ("header_quoted_won", '이름,금액\n김가나,"185,000원"\n', ","),
            ("headless_quoted_won", '김가나,"185,000원"\n이다라,"92,500원"\n', ","),
            ("header_proves_comma", "학년,점수\n3,100점\n", ","),
            ("four_digits_right", "김가나 1,2345원\n이다라 1,2345원\n", ","),
        ):
            self.assertEqual(parsemod._detect_csv_sep(txt), want, name)

        for unit in ("원", "개"):
            lines = [f"가나다 185,000{unit}", f"라마바 92,500{unit}"]
            p = self.tmp / f"unit_{unit}.csv"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            evs = _parse_events(p, ".csv", p.stem)
            self.assertEqual(len(evs), 1, unit)
            self.assertEqual(evs[0]["kind"], "csv", unit)
            self.assertTrue(evs[0]["read_status"].startswith("partial"), unit)
            self.assertEqual(evs[0]["meta"]["reason"], "구분 기호를 사람이 정해야 함: intake --sep", unit)
            conn = _RowStubConn([], texts=[(p.name, "csv", evs[0]["extracted_text"])])
            self.assertEqual([r["text"] for r in lookmod.load_rows(conn, "1", p.name)["rows"]], lines, unit)

        # README guarantee 6: a damaged EXIF record is unchecked; a photo without one is absent
        pic, tail = self.tmp / "damaged.jpg", b"\xff\xda\x00\x02"
        for tf in (b"", b"II*\x00", b"XX*\x00\x08\x00\x00\x00\x00\x00"):
            seg = b"Exif\x00\x00" + tf
            pic.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg + tail)
            self.assertEqual(parsemod._inspect_exif(pic, ".jpg"), (None, "unchecked"), tf)
        pic.write_bytes(b"\xff\xd8" + tail)
        self.assertEqual(parsemod._inspect_exif(pic, ".jpg"), (None, "absent"))

if __name__ == "__main__": unittest.main()
