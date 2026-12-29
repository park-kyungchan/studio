"""H34 reproduction and regression tests covering every finding and decision.

Each test replays the exact sequence that fails before repair and passes after.
Runs against real PostgreSQL 17 via tests/pg.py (never skipped).
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.fake.service import Service as FakeService
from studio.rules import SHUT_ACTIONS, compute_confirm_preview, parse_ts
from studio.service import StoreService
from studio.web import create_app_server
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
ORIGIN = "https://studio-app.example.ts.net"


def _make_press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    pressed_at: str = "2027-02-08T12:40:00+09:00",
    line: bool = True,
    clock_off: int = 0,
    day: int = 0,
    gen: int = 1,
) -> dict[str, Any]:
    return {
        "press": pid,
        "action": action,
        "input": inp,
        "saw": {"gen": gen, "day": day},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": pressed_at,
        "clock_off": clock_off,
    }


def _dump_db(cluster: Cluster, dest: Path) -> None:
    cluster._run(
        "pg_dump",
        "-U",
        "postgres",
        "-h",
        f"{cluster.dir}/run",
        "-d",
        "postgres",
        "--inserts",
        "-f",
        str(dest),
    )


def _restore_db(cluster: Cluster, src: Path) -> None:
    cleaned = src.with_suffix(".clean.sql")
    lines = [
        ln
        for ln in src.read_text(encoding="utf-8").splitlines(True)
        if not ln.startswith(("\\restrict ", "\\unrestrict "))
    ]
    cleaned.write_text("".join(lines), encoding="utf-8")
    with db.connect(cluster.dsn) as conn:
        conn.exec_script("DROP SCHEMA IF EXISTS api CASCADE; DROP SCHEMA IF EXISTS app CASCADE; DROP SCHEMA IF EXISTS studio_meta CASCADE;")
    cluster._run(
        "psql",
        "-U",
        "postgres",
        "-h",
        f"{cluster.dir}/run",
        "-d",
        "postgres",
        "-v",
        "ON_ERROR_STOP=1",
        "-f",
        str(cleaned),
    )


def _unix_http(
    sock_path: Path,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    hdrs: list[tuple[str, str]] = [("Host", "studio-app.example.ts.net"), ("Connection", "close")]
    if headers:
        hdrs.extend(headers)
    if body:
        hdrs.append(("Content-Length", str(len(body))))
    req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        try:
            s.sendall(req.encode("iso-8859-1") + body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        chunks: list[bytes] = []
        while True:
            try:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
            except socket.timeout:
                break
        raw = b"".join(chunks)
    finally:
        s.close()
    head, _, resp_body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    hmap: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hmap[k.lower()] = v.strip()
    return status, hmap, resp_body


def _search_db_needles(admin_dsn: str, needles: list[str], *, skip_tables: set[str] | None = None) -> list[str]:
    hits: list[str] = []
    skip = skip_tables or set()
    with db.connect(admin_dsn) as conn:
        tables = [r[0] for r in conn.query("SELECT tablename FROM pg_tables WHERE schemaname = 'app' ORDER BY tablename")]
        for tbl in tables:
            if tbl in skip:
                continue
            cols = [
                r[0]
                for r in conn.query(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'app' AND table_name = $1 ORDER BY ordinal_position",
                    [tbl],
                )
            ]
            for row in conn.query(f"SELECT {', '.join(f'{c}::text' for c in cols)} FROM app.{tbl}"):
                joined = " ".join(x or "" for x in row)
                for n in needles:
                    if n and n in joined:
                        hits.append(f"app.{tbl}: {n}")
    return hits


class _FaultConn:
    """Wrapper around PGConn that injects exceptions at named points."""

    def __init__(self, inner: db.PGConn, fault_spec: dict[str, BaseException]) -> None:
        self._inner = inner
        self._fault_spec = fault_spec
        self._calls = 0

    def _maybe_fault(self, point: str) -> None:
        exc = self._fault_spec.pop(point, None)
        if exc is not None:
            raise exc

    def execute(self, sql: str, params: list | None = None):
        s = sql.strip().upper()
        if s == "BEGIN":
            self._maybe_fault("before_begin")
            res = self._inner.execute(sql, params)
            self._maybe_fault("after_begin")
            return res
        if s == "COMMIT":
            self._maybe_fault("before_commit")
            return self._inner.execute(sql, params)
        if s == "ROLLBACK":
            self._maybe_fault("during_rollback")
            return self._inner.execute(sql, params)
        return self._inner.execute(sql, params)

    def one(self, sql: str, params: list | None = None):
        self._calls += 1
        if "api.begin" in sql:
            self._maybe_fault("in_api_begin")
        elif "api.commit" in sql:
            self._maybe_fault("in_api_commit")
        elif "api.read" in sql:
            self._maybe_fault("in_api_read")
        res = self._inner.one(sql, params)
        if "api.begin" in sql:
            self._maybe_fault("after_api_begin")
        elif "api.read" in sql:
            self._maybe_fault("after_api_read")
        return res

    def query(self, sql: str, params: list | None = None):
        return self._inner.query(sql, params)

    def close(self) -> None:
        self._inner.close()


class StoreH34Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="studio-h34-"))
        cls.static_dir = cls.tmp_dir / "public"
        cls.static_dir.mkdir(mode=0o700)
        (cls.static_dir / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def _init_mnu(self, path: Path) -> None:
        try:
            from studio.app_host import host_list_begin

            if path.exists():
                path.unlink()
            host_list_begin(path)
        except ImportError:
            # Before H34 repair, list-begin doesn't exist yet.
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")

    def setUp(self) -> None:
        self.mnu_path = self.tmp_dir / f"mnu-{self._testMethodName}.jsonl"
        self._init_mnu(self.mnu_path)
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.cluster.set_deletion_open(False)
        self.cluster.set_clock("2027-02-08T12:00:00+09:00")
        self.svc = StoreService(
            self.svc_dsn,
            schema=self.schema,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=0.3,
            open_all_actions=True,
            device_cookies=test_device_cookies(self.admin_dsn),
        )

    def tearDown(self) -> None:
        self.svc.close()

    def _get_service_role_name(self) -> str:
        with db.connect(self.admin_dsn) as conn:
            row = conn.one("SELECT rolname FROM pg_roles WHERE rolname = 'studio_app'")
        return "studio_app" if row else "studio_service"

    # ---- Finding 1: rules.py:1951 & crash leaves transaction open ----

    def test_01a_rules_1951_st_none_with_move_in(self) -> None:
        ac = copy.deepcopy(self.academy)
        ac["children"].append(
            {"child": "c_ghost", "label": "유령아동", "tell": None, "birth_year": 2020, "preschool": False, "provisional": False}
        )
        enrols = list(ac["enrolments"]) + [
            {
                "enrolment": "en_ghost",
                "child": "c_ghost",
                "subject": "art",
                "joined": "2026-01-01",
                "left": "2026-12-31",
                "leave_reason": "moved",
                "terms": [{"from": "2026-01-01", "to": "2026-12-31", "times_per_week": 1, "weekdays": ["mon"]}],
            }
        ]
        preview = compute_confirm_preview(
            period_id="term-2027-1",
            weekday="mon",
            ways=["in", "home"],
            first_day="2027-02-08",
            moves=[{"child": "c_ghost", "way": "in", "to": "only_today"}],
            academy=ac,
            usual_rides=ac["usual_rides"],
            usual_runs=ac["runs"],
            day_changes=[],
            arrivals=[],
            run_day_overrides=[],
            enrolments=enrols,
            deleted_children=set(),
            now_dt=parse_ts("2027-02-08T12:00:00+09:00"),
        )
        self.assertIn("items", preview)

    def test_01b_ten_crash_points_leave_no_open_tx_or_lock(self) -> None:
        points: list[tuple[str, str, BaseException]] = [
            ("press", "before_begin", RuntimeError("boom")),
            ("press", "after_begin", KeyboardInterrupt("sigint")),
            ("press", "in_api_begin", MemoryError("oom")),
            ("press", "after_api_begin", RuntimeError("boom")),
            ("press", "before_commit", KeyboardInterrupt("sigint")),
            ("press", "in_api_commit", RuntimeError("boom")),
            ("press", "during_rollback", OSError("broken pipe")),
            ("read", "in_api_read", MemoryError("oom")),
            ("read", "after_api_read", KeyboardInterrupt("sigint")),
            ("press", "after_api_begin", TypeError("unexpected")),
        ]
        for idx, (mode, pt, exc) in enumerate(points):
            with self.subTest(idx=idx, mode=mode, point=pt):
                faults = {pt: exc}
                if pt == "during_rollback":
                    faults["after_api_begin"] = RuntimeError("trigger rollback")
                svc = StoreService(
                    self.svc_dsn,
                    schema=self.schema,
                    must_not_undo_path=self.mnu_path,
                    device_cookies=test_device_cookies(self.admin_dsn),
                    conn_factory=lambda d, _f=faults: _FaultConn(db.connect(d), _f),
                )
                try:
                    with self.assertRaises(BaseException):
                        if mode == "press":
                            svc.request(
                                "phone",
                                "POST",
                                "/api/press",
                                _make_press(f"cr_{idx}", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none"),
                            )
                        else:
                            svc.request("phone", "GET", "/api/day/2027-02-08")

                    # Check no idle-in-transaction connection remains and no advisory lock is held.
                    with db.connect(self.admin_dsn) as conn:
                        idle_tx = conn.one(
                            "SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction' AND pid <> pg_backend_pid()"
                        )[0]
                    self.assertEqual(idle_tx, 0, f"leftover open tx after {pt}")

                    # Next press must succeed with right time and right list.
                    self.cluster.set_clock("2027-02-08T12:10:00+09:00")
                    st, ans = svc.request(
                        "phone",
                        "POST",
                        "/api/press",
                        _make_press(
                            f"cr_ok_{idx}",
                            "child_absent",
                            {"child": "c01", "date": "2027-02-08"},
                            was="none",
                            pressed_at="2027-02-08T12:10:00+09:00",
                        ),
                    )
                    self.assertEqual((st, ans["result"]), (200, "done"))
                finally:
                    svc.close()

    # ---- Finding 2: joined child via one helper ----

    def test_02_joined_child_actions_on_both_numbers(self) -> None:
        # Ensure canonical helpers exist.
        from studio import rules

        self.assertTrue(hasattr(rules, "child_ids"), "studio.rules.child_ids helper missing")
        with db.connect(self.admin_dsn) as conn:
            fn = conn.one("SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'app' AND p.proname = '_child_ids'")
            self.assertIsNotNone(fn, "app._child_ids SQL helper missing")

        # Create c_j_keep and c_j_merge, give c_j_merge an enrolment and a usual ride, then join.
        self.svc.request("phone", "POST", "/api/press", _make_press("j_cn1", "child_new", {"child": "c_j_keep", "label": "두리", "tell": "하나", "birth_year": 2020, "preschool": False}))
        self.svc.request("phone", "POST", "/api/press", _make_press("j_cn2", "child_new", {"child": "c_j_merge", "label": "두리", "tell": "둘", "birth_year": 2020, "preschool": False}))
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "j_enr",
                "enrolment_set",
                {
                    "enrolment": "en_j_1",
                    "child": "c_j_merge",
                    "subject": "art",
                    "from": "2027-02-01",
                    "times_per_week": 2,
                    "weekdays": ["mon", "wed"],
                    "preview": False,
                },
            ),
        )
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "j_ur",
                "ride_set",
                {
                    "children": ["c_j_merge"],
                    "way": "home",
                    "mode": "run",
                    "run": "mon-r10",
                    "stop": "pl03",
                    "receive": {"kind": "alone"},
                    "scope": "from_date",
                    "date": "2027-02-08",
                    "weekdays": ["mon"],
                },
                was=[{"child": "c_j_merge", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ),
        )
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "j_ur_wed",
                "ride_set",
                {
                    "children": ["c_j_merge"],
                    "way": "home",
                    "mode": "run",
                    "run": "wed-r10",
                    "stop": "pl03",
                    "receive": {"kind": "alone"},
                    "scope": "from_date",
                    "date": "2027-02-08",
                    "weekdays": ["wed"],
                },
                was=[{"child": "c_j_merge", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ),
        )
        # Join c_j_merge -> c_j_keep
        _, aj = self.svc.request("pc", "POST", "/api/press", _make_press("j_join", "same_child", {"keep": "c_j_keep", "merge": "c_j_merge", "decided": True}))
        self.assertEqual(aj["result"], "done")

        # Enrolment preview on c_j_keep dropping wed MUST see c_j_merge's wed usual ride!
        _, ep = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "j_ep",
                "enrolment_set",
                {
                    "enrolment": "en_j_1",
                    "child": "c_j_keep",
                    "subject": "art",
                    "from": "2027-02-08",
                    "times_per_week": 1,
                    "weekdays": ["mon"],
                    "preview": True,
                },
            ),
        )
        self.assertEqual(ep["result"], "done")
        self.assertTrue(any(e["weekday"] == "wed" for e in ep["preview"]["ends"]), ep["preview"])

        # Enrolment end must end the usual ride stored under the merged number!
        _, ee = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press("j_ee", "enrolment_end", {"enrolment": "en_j_1", "left": "2027-02-15", "reason": "moved"}),
        )
        self.assertEqual(ee["result"], "done")
        _, u_after = self.svc.request("phone", "GET", "/api/usual/term-2027-1/mon")
        self.assertFalse(
            any(r["child"] in ("c_j_keep", "c_j_merge") and (r["to"] is None or r["to"] > "2027-02-15") for r in u_after["rides"]),
            "usual ride under merged child id survived enrolment_end",
        )

        # weekday_confirm preview with a move naming merged id c_j_merge must match c_j_keep
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "j_rs_m",
                "ride_set",
                {
                    "children": ["c_j_merge"],
                    "way": "home",
                    "mode": "run",
                    "run": "mon-r10",
                    "stop": "pl03",
                    "receive": {"kind": "alone"},
                    "scope": "today",
                    "date": "2027-02-08",
                },
                was=[{"child": "c_j_merge", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ),
        )
        _, wc = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "j_wc",
                "weekday_confirm",
                {
                    "period": "term-2027-1",
                    "weekday": "mon",
                    "ways": ["home"],
                    "first_day": "2027-02-08",
                    "moves": [{"child": "c_j_merge", "way": "home", "to": "usual"}],
                    "preview": True,
                    "digest": None,
                },
            ),
        )
        self.assertEqual(wc["result"], "done")
        item_k = next((it for it in wc["preview"]["items"] if it["child"] == "c_j_keep" and it["way"] == "home"), None)
        self.assertIsNotNone(item_k)
        self.assertEqual(item_k["part"], "new_from_corrections")

    # ---- Finding 3: "from now on" checks usual `was` ----

    def test_03_from_date_checks_usual_was(self) -> None:
        # c26 mon home usual stop is pl06. Override TODAY to pl03.
        _, a0 = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "fd_today",
                "stop_set",
                {"child": "c26", "way": "home", "stop": "pl03", "scope": "today", "date": "2027-02-08"},
                was="pl06",
            ),
        )
        self.assertEqual(a0["result"], "done")

        # Now send from_date stop_set with was="pl03" (today's value, NOT usual pl06!) and new="pl04" -> MUST be choose!
        _, a1 = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "fd_conflict",
                "stop_set",
                {"child": "c26", "way": "home", "stop": "pl04", "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]},
                was="pl03",
            ),
        )
        self.assertEqual(a1["result"], "choose", f"from_date ignored usual was: {a1}")

        # Same check on fake service!
        fake = FakeService(schema=self.schema)
        try:
            fake.reset(self.academy, "2027-02-08T12:00:00+09:00")
            fake.request("phone", "POST", "/api/press", _make_press("fd_today", "stop_set", {"child": "c26", "way": "home", "stop": "pl03", "scope": "today", "date": "2027-02-08"}, was="pl06"))
            _, f1 = fake.request("phone", "POST", "/api/press", _make_press("fd_conflict", "stop_set", {"child": "c26", "way": "home", "stop": "pl04", "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]}, was="pl03"))
            self.assertEqual(f1["result"], "choose", f"fake from_date ignored usual was: {f1}")
        finally:
            fake.close()

    # ---- Finding 4: slow clock ----

    def test_04_slow_clock_takes_effect_1us_after_replaced_value(self) -> None:
        self.cluster.set_clock("2027-02-08T12:05:00+09:00")
        _, a1 = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press("sc_1", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none", pressed_at="2027-02-08T12:05:00+09:00"),
        )
        self.assertEqual(a1["result"], "done")

        # Slow clock press arrives at 12:06 claiming pressed_at=12:00 (earlier than 12:05!)
        self.cluster.set_clock("2027-02-08T12:06:00+09:00")
        _, a2 = self.svc.request(
            "pc",
            "POST",
            "/api/press",
            _make_press("sc_2", "child_back", {"child": "c01", "date": "2027-02-08"}, was="absent", pressed_at="2027-02-08T12:00:00+09:00"),
        )
        self.assertEqual(a2["result"], "done")

        with db.connect(self.admin_dsn) as conn:
            t1_eff = conn.one("SELECT effective_at FROM app.press WHERE id = 'sc_1'")[0]
            t2_pressed, t2_eff = conn.one("SELECT pressed_at, effective_at FROM app.press WHERE id = 'sc_2'")
            t2_dc_eff = conn.one("SELECT effective_at FROM app.day_change WHERE press_id = 'sc_2'")[0]
        self.assertEqual(parse_ts(t2_pressed), parse_ts("2027-02-08T12:00:00+09:00"))
        self.assertGreater(parse_ts(t2_eff), parse_ts(t1_eff))
        self.assertGreater(parse_ts(t2_dc_eff), parse_ts(t1_eff))
        delta_us = round((parse_ts(t2_dc_eff) - parse_ts(t1_eff)).total_seconds() * 1_000_000)
        self.assertEqual(delta_us, 1)

        _, d = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        c01 = next(c for c in d["children"] if c["child"] == "c01")
        self.assertNotEqual(c01["presence"], "absent")

    # ---- Finding 5: names in press.answer ----

    def test_05_press_answer_clean_and_retry_after_delete(self) -> None:
        # Produce a stale list_handed answer containing child/guardian/place names.
        p_lh = _make_press(
            "pa_stale",
            "list_handed",
            {
                "issue": "iss_pa1",
                "date": "2027-02-08",
                "runs": [{"run": "mon-r10", "van": "v2", "leaves": "15:50"}],
                "entries": [],
                "text": "15:50 비어있음",
            },
        )
        _, ans = self.svc.request("phone", "POST", "/api/press", p_lh)
        self.assertEqual(ans["result"], "stale")
        self.assertTrue(len(ans["runs"]) > 0)

        with db.connect(self.admin_dsn) as conn:
            stored_ans = json.dumps(conn.one("SELECT answer FROM app.press WHERE id = 'pa_stale'")[0], ensure_ascii=False)
        for c in self.academy["children"]:
            self.assertNotIn(c["label"], stored_ans, f"child label {c['label']} leaked into app.press.answer")
        for pl in self.academy["places"]:
            self.assertNotIn(pl["label"], stored_ans, f"place label {pl['label']} leaked into app.press.answer")

        # Retry BEFORE deletion returns the full original answer including runs.
        _, retry1 = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_lh))
        self.assertEqual(retry1["result"], "already")
        self.assertTrue(len(retry1["first"]["runs"]) > 0)

        # Also check weekday_confirm preview answer.
        p_wc = _make_press(
            "pa_wc",
            "weekday_confirm",
            {
                "period": "term-2027-1",
                "weekday": "fri",
                "ways": ["in", "home"],
                "first_day": "2027-02-12",
                "moves": [],
                "preview": True,
                "digest": None,
            },
        )
        _, ans_wc = self.svc.request("phone", "POST", "/api/press", p_wc)
        self.assertEqual(ans_wc["result"], "done")
        with db.connect(self.admin_dsn) as conn:
            stored_wc = json.dumps(conn.one("SELECT answer FROM app.press WHERE id = 'pa_wc'")[0], ensure_ascii=False)
        self.assertNotIn("preview", json.loads(stored_wc))

    # ---- Finding 6: control chars refused at door & deploy/install log settings ----

    def test_06_control_chars_refused_and_install_log_settings(self) -> None:
        from studio.app_host import host_device_approve, host_login_add

        host_login_add(self.admin_dsn, "head@example.test", "u01", "head")
        sock_dir = Path(tempfile.mkdtemp(prefix="sw34-", dir="/tmp"))
        sock_path = sock_dir / "a.sock"
        srv = create_app_server(
            socket_path=sock_path,
            static_dir=self.static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            must_not_undo_path=self.mnu_path,
        )
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            st, hdrs, raw = _unix_http(
                sock_path,
                "POST",
                "/api/devices/register",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Origin", ORIGIN), ("Content-Type", "application/json")],
                body=b'{"kind":"phone"}',
            )
            self.assertEqual(st, 200, raw)
            tok = hdrs["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            dev_num = json.loads(raw)["device_num"]
            host_device_approve(self.admin_dsn, str(dev_num), must_not_undo_path=self.mnu_path)

            for bad_ch in ("\x00", "\x01", "\x07", "\x0a", "\x0d", "\x1f", "\x7f"):
                with self.subTest(ch=repr(bad_ch)):
                    payload = json.dumps(
                        _make_press("ctrl_1", "child_new", {"child": "c_ctrl", "label": f"가{bad_ch}나", "tell": None, "birth_year": 2020, "preschool": False})
                    ).encode("utf-8")
                    st_c, _, raw_c = _unix_http(
                        sock_path,
                        "POST",
                        "/api/press",
                        headers=[
                            ("Tailscale-User-Login", "head@example.test"),
                            ("Cookie", f"studio_dev={tok}"),
                            ("Origin", ORIGIN),
                            ("Content-Type", "application/json"),
                        ],
                        body=payload,
                    )
                    self.assertEqual(st_c, 400, f"control char {bad_ch!r} not refused: {st_c} {raw_c}")
                    self.assertEqual(json.loads(raw_c)["code"], "invalid_input")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)
            shutil.rmtree(sock_dir, ignore_errors=True)

        # Check deploy/install configures quiet logging from the shared list in deploy/pg/check_rules.py and reads back.
        install_txt = (REPO_ROOT / "deploy" / "install").read_text(encoding="utf-8")
        self.assertIn("check_rules.py", install_txt)
        self.assertIn("--log-alter-sql", install_txt)
        self.assertIn("--log-settings", install_txt)
        rules_txt = (REPO_ROOT / "deploy" / "pg" / "check_rules.py").read_text(encoding="utf-8")
        for needle in (
            "log_error_verbosity",
            "terse",
            "log_statement",
            "log_min_error_statement",
            "log_min_messages",
            "log_parameter_max_length",
            "log_parameter_max_length_on_error",
        ):
            self.assertIn(needle, rules_txt, f"deploy/pg/check_rules.py missing {needle}")

    # ---- Finding 7: studio_app role, least privilege, startup refusal, real pg_hba ----

    def test_07a_studio_app_role_refuses_everything_extra(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            has_studio_app = conn.one("SELECT 1 FROM pg_roles WHERE rolname = 'studio_app'")
            self.assertIsNotNone(has_studio_app, "role must be studio_app")

        app_dsn = service_dsn_from_admin(self.admin_dsn, user="studio_app")
        with db.connect(app_dsn) as conn:
            # Every table in app refused
            with db.connect(self.admin_dsn) as admin:
                tables = [r[0] for r in admin.query("SELECT tablename FROM pg_tables WHERE schemaname = 'app'")]
                funcs = admin.query(
                    "SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid) "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname IN ('app', 'api')"
                )
            for t in tables:
                with self.subTest(table=t):
                    with self.assertRaises(db.PGError):
                        conn.query(f"SELECT 1 FROM app.{t} LIMIT 1")
            for schema, fname, args in funcs:
                if schema == "api" and fname in ("read", "begin", "commit"):
                    continue
                with self.subTest(func=f"{schema}.{fname}"):
                    with self.assertRaises(db.PGError):
                        conn.query(f"SELECT {schema}.{fname}({','.join('NULL' for _ in (args.split(',') if args else []))})")
            for bad_sql in (
                "COPY (SELECT 1) TO PROGRAM 'true'",
                "SET ROLE studio_app_owner",
                "CREATE TEMP TABLE t_forbidden(x int)",
                "SELECT pg_read_file('/etc/passwd')",
            ):
                with self.subTest(sql=bad_sql):
                    with self.assertRaises(db.PGError):
                        conn.query(bad_sql)

    def test_07b_serve_app_refuses_superuser_and_other_login(self) -> None:
        sock_dir = Path(tempfile.mkdtemp(prefix="sw34s-", dir="/tmp"))
        try:
            # Refuses superuser (postgres)
            with self.assertRaises((ValueError, RuntimeError, SystemExit, PermissionError)):
                srv = create_app_server(
                    socket_path=sock_dir / "s.sock",
                    static_dir=self.static_dir,
                    origin=ORIGIN,
                    dsn=self.admin_dsn,
                    must_not_undo_path=self.mnu_path,
                )
                srv.server_close()

            # Refuses another non-superuser login that can read an app table
            with db.connect(self.admin_dsn) as conn:
                conn.execute("DROP ROLE IF EXISTS bad_reader")
                conn.execute("CREATE ROLE bad_reader LOGIN NOSUPERUSER")
                conn.execute("GRANT USAGE ON SCHEMA app TO bad_reader")
                conn.execute("GRANT SELECT ON app.child TO bad_reader")
            try:
                bad_dsn = service_dsn_from_admin(self.admin_dsn, user="bad_reader")
                with self.assertRaises((ValueError, RuntimeError, SystemExit, PermissionError)):
                    srv = create_app_server(
                        socket_path=sock_dir / "s2.sock",
                        static_dir=self.static_dir,
                        origin=ORIGIN,
                        dsn=bad_dsn,
                        must_not_undo_path=self.mnu_path,
                    )
                    srv.server_close()
            finally:
                with db.connect(self.admin_dsn) as conn:
                    conn.execute("REVOKE ALL ON app.child FROM bad_reader")
                    conn.execute("REVOKE ALL ON SCHEMA app FROM bad_reader")
                    conn.execute("DROP ROLE IF EXISTS bad_reader")
        finally:
            shutil.rmtree(sock_dir, ignore_errors=True)

    def test_07c_real_pg_hba_and_pg_ident(self) -> None:
        import pwd

        # Cluster() runs PG under `unshare --user` when os.getuid() == 0, where the host caller
        # appears as unmapped uid 65534 ("nobody") across SO_PEERCRED.
        peer_os_user = "nobody" if os.getuid() == 0 else pwd.getpwuid(os.geteuid()).pw_name
        c = Cluster()
        try:
            admin_dsn = c.start()
            with db.connect(admin_dsn) as conn:
                conn.execute("CREATE ROLE studio LOGIN SUPERUSER")
                conn.execute("CREATE DATABASE studio OWNER studio")
                conn.execute("CREATE ROLE studio_app_host LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
                conn.execute("CREATE ROLE studio_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
            # Copy real deploy/pg files (R2 peer + ident map rules) into the throwaway cluster.
            shutil.copy2(REPO_ROOT / "deploy" / "pg" / "pg_ident.conf", Path(c.dir) / "data" / "pg_ident.conf")
            shutil.copy2(REPO_ROOT / "deploy" / "pg" / "pg_hba.conf", Path(c.dir) / "data" / "pg_hba.conf")
            os.chmod(Path(c.dir) / "data" / "pg_ident.conf", 0o600)
            os.chmod(Path(c.dir) / "data" / "pg_hba.conf", 0o600)
            c._run("pg_ctl", "-D", f"{c.dir}/data", "reload")
            time.sleep(0.2)

            # postgres login on studio MUST always be refused (local studio all reject).
            with self.assertRaises(db.PGError) as ctx_pg:
                with db.connect(f"postgres://postgres@/studio?host={c.dir}/run") as conn:
                    conn.one("SELECT 1")
            self.assertEqual(ctx_pg.exception.code, "28000")

            # studio (superuser) is only mapped for OS user postgres (studio_admin).
            if peer_os_user == "postgres":
                with db.connect(f"postgres://studio@/studio?host={c.dir}/run") as conn:
                    self.assertEqual(conn.one("SELECT current_user")[0], "studio")
            else:
                with self.assertRaises(db.PGError) as ctx_st:
                    with db.connect(f"postgres://studio@/studio?host={c.dir}/run") as conn:
                        conn.one("SELECT 1")
                self.assertEqual(ctx_st.exception.code, "28000")

            # studio_app_host is only mapped for OS user root (studio_host).
            if peer_os_user == "root":
                with db.connect(f"postgres://studio_app_host@/studio?host={c.dir}/run") as conn:
                    self.assertEqual(conn.one("SELECT current_user")[0], "studio_app_host")
            else:
                with self.assertRaises(db.PGError) as ctx_host:
                    with db.connect(f"postgres://studio_app_host@/studio?host={c.dir}/run") as conn:
                        conn.one("SELECT 1")
                self.assertEqual(ctx_host.exception.code, "28000")

            # studio_app is only mapped for OS users studio-app and root (studio_app).
            if peer_os_user in ("root", "studio-app"):
                with db.connect(f"postgres://studio_app@/studio?host={c.dir}/run") as conn:
                    self.assertEqual(conn.one("SELECT current_user")[0], "studio_app")
            else:
                with self.assertRaises(db.PGError) as ctx_app:
                    with db.connect(f"postgres://studio_app@/studio?host={c.dir}/run") as conn:
                        conn.one("SELECT 1")
                self.assertEqual(ctx_app.exception.code, "28000")

                # Verify positive peer-map login on unmapped test users by mapping only studio_app.
                ident_path = Path(c.dir) / "data" / "pg_ident.conf"
                ident_path.write_text(
                    ident_path.read_text(encoding="utf-8") + f"\nstudio_app {peer_os_user} studio_app\n",
                    encoding="utf-8",
                )
                os.chmod(ident_path, 0o600)
                c._run("pg_ctl", "-D", f"{c.dir}/data", "reload")
                time.sleep(0.2)
                with db.connect(f"postgres://studio_app@/studio?host={c.dir}/run") as conn:
                    self.assertEqual(conn.one("SELECT current_user")[0], "studio_app")
                with self.assertRaises(db.PGError) as ctx_host2:
                    with db.connect(f"postgres://studio_app_host@/studio?host={c.dir}/run") as conn:
                        conn.one("SELECT 1")
                self.assertEqual(ctx_host2.exception.code, "28000")
        finally:
            c.stop()

    # ---- Findings 8 & 9: 400-day cookie, POST /api/session, device states ----

    def test_08_and_09_session_reopen_and_device_states(self) -> None:
        from studio.app_host import host_device_approve, host_login_add, host_restore_begins

        host_login_add(self.admin_dsn, "head@example.test", "u01", "head")
        sock_dir = Path(tempfile.mkdtemp(prefix="sw34w-", dir="/tmp"))
        sock_path = sock_dir / "a.sock"
        srv = create_app_server(
            socket_path=sock_path,
            static_dir=self.static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=0.3,
        )
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # Register waiting PC device
            st, hdrs, raw = _unix_http(
                sock_path,
                "POST",
                "/api/devices/register",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Origin", ORIGIN), ("Content-Type", "application/json")],
                body=b'{"kind":"pc"}',
            )
            self.assertEqual(st, 200)
            self.assertIn("Max-Age=34560000", hdrs["set-cookie"])
            tok = hdrs["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            dev_num = json.loads(raw)["device_num"]

            # Waiting device with own login learns state="waiting"
            st_w, _, raw_w = _unix_http(
                sock_path,
                "GET",
                "/api/session",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
            )
            self.assertEqual(st_w, 403)
            self.assertEqual(json.loads(raw_w).get("state"), "waiting")

            # Approve at 08:00 -> 12h PC session ends at 20:00
            self.cluster.set_clock("2027-02-08T08:00:00+09:00")
            host_device_approve(self.admin_dsn, str(dev_num), must_not_undo_path=self.mnu_path)

            # Next day noon -> session ended!
            self.cluster.set_clock("2027-02-09T12:00:00+09:00")
            st_e, _, raw_e = _unix_http(
                sock_path,
                "GET",
                "/api/day/2027-02-09",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
            )
            self.assertEqual(st_e, 403)
            self.assertEqual(json.loads(raw_e).get("state"), "ended")

            # Reopen session with one POST /api/session call (no brother!)
            st_open, hdrs_open, raw_open = _unix_http(
                sock_path,
                "POST",
                "/api/session",
                headers=[
                    ("Tailscale-User-Login", "head@example.test"),
                    ("Cookie", f"studio_dev={tok}"),
                    ("Origin", ORIGIN),
                    ("Content-Type", "application/json"),
                ],
                body=b"{}",
            )
            self.assertEqual(st_open, 200, raw_open)
            self.assertIn("Max-Age=34560000", hdrs_open.get("set-cookie", ""))

            # Now the waiting press from 20:01 arrives and succeeds!
            p_wait = _make_press(
                "wait_2001",
                "child_absent",
                {"child": "c01", "date": "2027-02-08"},
                was="none",
                pressed_at="2027-02-08T20:01:00+09:00",
                line=False,
            )
            st_p, _, raw_p = _unix_http(
                sock_path,
                "POST",
                "/api/press",
                headers=[
                    ("Tailscale-User-Login", "head@example.test"),
                    ("Cookie", f"studio_dev={tok}"),
                    ("Origin", ORIGIN),
                    ("Content-Type", "application/json"),
                ],
                body=json.dumps(p_wait).encode("utf-8"),
            )
            self.assertEqual(st_p, 200, raw_p)
            self.assertEqual(json.loads(raw_p)["result"], "done")

            # Cut off device learns state="cut_off"
            with db.connect(self.admin_dsn) as conn:
                conn.execute("UPDATE app.device SET state = 'cut_off' WHERE dev_num = $1", [dev_num])
            st_c, _, raw_c = _unix_http(
                sock_path,
                "GET",
                "/api/session",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
            )
            self.assertEqual(st_c, 403)
            self.assertEqual(json.loads(raw_c).get("state"), "cut_off")

            # Restored server says "waiting" (never "cut_off") to previously approved device!
            with db.connect(self.admin_dsn) as conn:
                conn.execute("UPDATE app.device SET state = 'approved' WHERE dev_num = $1", [dev_num])
            host_restore_begins(self.admin_dsn, must_not_undo_path=self.mnu_path)
            st_r, _, raw_r = _unix_http(
                sock_path,
                "GET",
                "/api/session",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
            )
            self.assertEqual(st_r, 403)
            self.assertEqual(json.loads(raw_r).get("state"), "waiting")

            # Unknown caller gets plain {"code":"denied"} without state
            st_u, _, raw_u = _unix_http(sock_path, "GET", "/api/session", headers=[])
            self.assertEqual(st_u, 403)
            self.assertEqual(raw_u, b'{"code":"denied"}')
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)
            shutil.rmtree(sock_dir, ignore_errors=True)

    # ---- Finding 10: must-not-undo checksum, list-begin, required everywhere ----

    def test_10_must_not_undo_checksum_and_refusals(self) -> None:
        from studio.app_host import host_restore_begins, host_word_delete

        # Missing file -> restore-begins fails & serve-app refuses to start.
        missing = self.tmp_dir / "does_not_exist.jsonl"
        with self.assertRaises(Exception):
            host_restore_begins(self.admin_dsn, must_not_undo_path=missing)
        sock_dir = Path(tempfile.mkdtemp(prefix="sw34m-", dir="/tmp"))
        try:
            with self.assertRaises(Exception):
                srv = create_app_server(
                    socket_path=sock_dir / "m.sock",
                    static_dir=self.static_dir,
                    origin=ORIGIN,
                    dsn=self.svc_dsn,
                    must_not_undo_path=missing,
                )
                srv.server_close()
        finally:
            shutil.rmtree(sock_dir, ignore_errors=True)

        # Truncated / tampered line -> restore-begins and child_delete refuse!
        corrupt = self.tmp_dir / "corrupt.jsonl"
        corrupt.write_text('{"kind":"delete","child":"c01"', encoding="utf-8")
        with self.assertRaises(Exception):
            host_restore_begins(self.admin_dsn, must_not_undo_path=corrupt)

        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        host_word_delete(self.admin_dsn, "c01", must_not_undo_path=self.mnu_path)
        bad_svc = StoreService(self.svc_dsn, schema=self.schema, must_not_undo_path=corrupt, deletion_open=True, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            with self.assertRaises(Exception):
                bad_svc.request("pc", "POST", "/api/press", _make_press("del_bad_mnu", "child_delete", {"child": "c01"}), role="keeper")
        finally:
            bad_svc.close()

    # ---- Findings 11, 12, 13, 14: complete deletion, shared contact, places, taken-out, 3 copies, byte-for-byte day ----

    def test_11_12_13_14_deletion_completeness_and_other_child_day(self) -> None:
        from studio.app_host import host_restore_begins, host_word_delete

        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")

        # Backup 1: before child existed
        bak_before_child = self.tmp_dir / "bak1_before_child.sql"
        _dump_db(self.cluster, bak_before_child)

        # Create c1 (prefix of c10!), c1_m (to join into c1), shared grandmother g_sh, exclusive place pl_ex.
        s_name = "달빛특이아동"
        s_gname = "달빛전용할머니"
        s_phone = "010-0000-7766"
        s_shared_name = "공유할머니특이"
        s_shared_phone = "010-0000-5544"
        s_place = "달빛전용정류장"

        self.svc.request("phone", "POST", "/api/press", _make_press("d_cn1", "child_new", {"child": "c1", "label": s_name, "tell": "가", "birth_year": 2020, "preschool": False}))
        self.svc.request("phone", "POST", "/api/press", _make_press("d_cn2", "child_new", {"child": "c1_m", "label": s_name, "tell": "나", "birth_year": 2020, "preschool": False}))
        self.svc.request("phone", "POST", "/api/press", _make_press("d_pl", "place_new", {"place": "pl_ex", "label": s_place}))
        self.svc.request("phone", "POST", "/api/press", _make_press("d_g_ex", "person_new", {"person": "g_ex", "label": s_gname, "phone": s_phone, "child": "c1", "relation": "mother", "is_contact": True, "may_call": True}))
        self.svc.request("phone", "POST", "/api/press", _make_press("d_g_sh", "person_new", {"person": "g_sh", "label": s_shared_name, "phone": s_shared_phone, "child": "c1", "relation": "grandmother", "is_contact": True, "may_call": True}))
        # c10 uses g_sh ONLY as receiver (no child_guardian link!) and uses pl03 (shared stop with c01).
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "d_c10_rec",
                "receiver_set",
                {"child": "c10", "way": "home", "receive": {"kind": "call", "who": "g_sh"}, "scope": "today", "date": "2027-02-08"},
                was={"kind": "call", "who": "p09"},
            ),
        )
        # c1 rides mon-r10 to exclusive stop pl_ex
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "d_c1_ride",
                "ride_set",
                {"children": ["c1"], "way": "home", "mode": "run", "run": "mon-r10", "stop": "pl_ex", "receive": {"kind": "call", "who": "g_ex"}, "scope": "today", "date": "2027-02-08"},
                was=[{"child": "c1", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ),
        )
        # Issue where c1 is in out_json (taken out!) — issue_text must still be removed on delete.
        with db.connect(self.admin_dsn) as conn:
            conn.execute(
                "INSERT INTO app.list_issue(id, day, runs_json, by_person_id, out_json, in_json, usual_runs_json) "
                "VALUES ('iss_out_only', '2027-02-08', '[{\"run\":\"mon-r10\",\"van\":\"v2\",\"leaves\":\"15:50\"}]'::jsonb, 'u01', '[{\"run\":\"mon-r10\",\"child\":\"c1\"}]'::jsonb, '[]'::jsonb, '{}'::jsonb)"
            )
            conn.execute("INSERT INTO app.issue_text(issue_id, body) VALUES ('iss_out_only', $1)", [f"{s_name} 제외"])

        # Backup 2: before join
        bak_before_join = self.tmp_dir / "bak2_before_join.sql"
        _dump_db(self.cluster, bak_before_join)

        _, aj_res = self.svc.request("phone", "POST", "/api/press", _make_press("d_join", "same_child", {"keep": "c1", "merge": "c1_m", "decided": True}))
        self.assertEqual(aj_res["result"], "done", aj_res)
        self.svc.freeze_day("phone", "2027-02-08")

        # Snapshot c10's day before deletion (byte-for-byte comparison)
        _, day_before = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        c10_before = json.dumps(next(c for c in day_before["children"] if c["child"] == "c10"), sort_keys=True, ensure_ascii=False)
        dr_before = self.svc.read_day_record("phone", "2027-02-08")

        # Backup 3: before deletion
        bak_before_del = self.tmp_dir / "bak3_before_del.sql"
        _dump_db(self.cluster, bak_before_del)

        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.svc.close()
        self.svc = StoreService(self.svc_dsn, schema=self.schema, must_not_undo_path=self.mnu_path, deletion_open=True, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
        host_word_delete(self.admin_dsn, "c1", must_not_undo_path=self.mnu_path)
        _, adel = self.svc.request("pc", "POST", "/api/press", _make_press("d_exec", "child_delete", {"child": "c1"}), role="keeper")
        self.assertEqual(adel["result"], "done")

        # Must-not-undo MUST hold both c1 and c1_m!
        mnu_txt = self.mnu_path.read_text(encoding="utf-8")
        self.assertIn("c1_m", mnu_txt)
        self.assertIn('"c1"', mnu_txt)

        # Finding 11: shared grandmother g_sh MUST survive!
        with db.connect(self.admin_dsn) as conn:
            gsh_row = conn.one("SELECT label, phone FROM app.guardian WHERE id = 'g_sh'")
            self.assertEqual(gsh_row, (s_shared_name, s_shared_phone))
            # Finding 12: taken-out issue_text gone, exclusive place scrubbed!
            it_cnt = conn.one("SELECT count(*) FROM app.issue_text WHERE issue_id = 'iss_out_only'")[0]
            self.assertEqual(it_cnt, 0)
            pl_lbl = conn.one("SELECT label FROM app.place WHERE id = 'pl_ex'")[0]
            self.assertEqual(pl_lbl, "")
            # Finding 14: frozen day_record kept c10; c1 stands by number only!
            dr_cnt = conn.one("SELECT count(*) FROM app.day_record WHERE day = '2027-02-08'")[0]
            self.assertGreaterEqual(dr_cnt, 1)

        _, day_after = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        c10_after = json.dumps(next(c for c in day_after["children"] if c["child"] == "c10"), sort_keys=True, ensure_ascii=False)
        self.assertEqual(c10_before, c10_after)
        dr_after = self.svc.read_day_record("phone", "2027-02-08")
        self.assertEqual(len(dr_before["runs"]), len(dr_after["runs"]))

        # Finding 13: restore each of the 3 older copies -> restore-begins -> old presses return gone & store nothing!
        needles = [s_name, s_gname, s_phone, s_place]
        for label, bak in (("before_child", bak_before_child), ("before_join", bak_before_join), ("before_del", bak_before_del)):
            with self.subTest(copy=label):
                self.svc.close()
                _restore_db(self.cluster, bak)
                self.cluster.set_deletion_open(True)
                host_restore_begins(self.admin_dsn, must_not_undo_path=self.mnu_path)
                with db.connect(self.admin_dsn) as conn:
                    conn.execute("UPDATE app.device SET state = 'approved' WHERE id = 'phone'")
                    conn.execute(
                        "UPDATE app.device_session SET ended_at = NULL, expires_at = '2099-12-31T23:59:59Z'::timestamptz "
                        "WHERE device_id = 'phone'"
                    )
                self.svc = StoreService(self.svc_dsn, schema=self.schema, must_not_undo_path=self.mnu_path, device_cookies=test_device_cookies(self.admin_dsn))
                for cid in ("c1", "c1_m"):
                    _, r_cn = self.svc.request(
                        "phone",
                        "POST",
                        "/api/press",
                        _make_press(f"re_cn_{label}_{cid}", "child_new", {"child": cid, "label": s_name, "tell": "재등장", "birth_year": 2020, "preschool": False}, line=False),
                    )
                    self.assertEqual(r_cn["result"], "gone", f"{label} child_new {cid}: {r_cn}")
                    _, r_pn = self.svc.request(
                        "phone",
                        "POST",
                        "/api/press",
                        _make_press(f"re_pn_{label}_{cid}", "person_new", {"person": "g_re", "label": s_gname, "phone": s_phone, "child": cid, "relation": "mother", "is_contact": True, "may_call": True}, line=False),
                    )
                    self.assertEqual(r_pn["result"], "gone", f"{label} person_new {cid}: {r_pn}")
                hits = _search_db_needles(self.admin_dsn, needles)
                self.assertEqual(hits, [], f"deleted PII reappeared on {label}: {hits}")

    # ---- Finding 15: schema freeze and reject older ----

    def test_15_schema_freeze_and_reject_older(self) -> None:
        from studio.app_host import host_freeze_schema

        st, res = host_freeze_schema(self.admin_dsn, must_not_undo_path=self.mnu_path)
        self.assertEqual(st, 200, res)
        with db.connect(self.admin_dsn) as conn:
            sha = conn.one("SELECT sha256 FROM app.applied_migration WHERE name = '002_van.sql'")[0]
        self.assertEqual(sha, hashlib.sha256((REPO_ROOT / "db" / "migrations" / "002_van.sql").read_bytes()).hexdigest())

        # Changed 002 refused
        changed = self.tmp_dir / "002_changed.sql"
        changed.write_text((REPO_ROOT / "db" / "migrations" / "002_van.sql").read_text(encoding="utf-8") + "\n-- changed\n", encoding="utf-8")
        with self.assertRaises(Exception):
            apply_migration(self.admin_dsn, migration_path=changed)

        # Older file after newer one refused
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.applied_migration(name) VALUES ('003_later.sql') ON CONFLICT DO NOTHING")
        try:
            with self.assertRaises(Exception):
                apply_migration(self.admin_dsn)
        finally:
            with db.connect(self.admin_dsn) as conn:
                conn.execute("DELETE FROM app.applied_migration WHERE name = '003_later.sql'")

    # ---- Finding 16: go_on for outgoing must not lift all ----

    def test_16_go_on_outgoing_does_not_lift_all(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.stop(active, level, reason, since_at, by_person_id) VALUES (true, 'all', 'incident', now(), 'u02')")
            conn.execute("INSERT INTO app.stop(active, level, reason, since_at, by_person_id) VALUES (false, 'outgoing', 'done', now(), 'u02')")
            cur = conn.one("SELECT app._current_stop()")[0]
        self.assertIsNotNone(cur, "go_on(outgoing) lifted stop(all) in DB!")
        self.assertEqual(cur["level"], "all")

        # Also check fake service
        fake = FakeService(schema=self.schema, open_all_actions=True)
        try:
            fake.reset(self.academy, "2027-02-08T12:00:00+09:00")
            fake.request("pc", "POST", "/api/press", _make_press("st_all", "stop", {"level": "all", "reason": "incident"}, was=False), role="keeper")
            fake._stop_state = {"active": True, "level": "all", "reason": "incident", "since": "2027-02-08T12:00:00+09:00", "by": "u02"}
            fake._act_go_on_check = None
            from studio.service import append_must_not_undo, read_must_not_undo

            tmp_mnu = self.tmp_dir / "mnu_stop.jsonl"
            self._init_mnu(tmp_mnu)
            append_must_not_undo(tmp_mnu, {"kind": "stop", "level": "all", "reason": "incident"})
            append_must_not_undo(tmp_mnu, {"kind": "go_on", "level": "outgoing", "reason": "done"})
            _, _, stop_st = read_must_not_undo(tmp_mnu)
            self.assertIsNotNone(stop_st, "go_on(outgoing) lifted stop(all) in must_not_undo!")
            self.assertEqual(stop_st["level"], "all")
        finally:
            fake.close()

    # ---- Finding 17: slow client after 413 must not hold accept loop ----

    def test_17_slow_client_after_413_does_not_block_accept_loop(self) -> None:
        from studio.app_host import host_device_approve, host_login_add

        host_login_add(self.admin_dsn, "head@example.test", "u01", "head")
        sock_dir = Path(tempfile.mkdtemp(prefix="sw34p-", dir="/tmp"))
        sock_path = sock_dir / "a.sock"
        srv = create_app_server(
            socket_path=sock_path,
            static_dir=self.static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            must_not_undo_path=self.mnu_path,
        )
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        slow_socks: list[socket.socket] = []
        try:
            st, hdrs, raw = _unix_http(
                sock_path,
                "POST",
                "/api/devices/register",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Origin", ORIGIN), ("Content-Type", "application/json")],
                body=b'{"kind":"phone"}',
            )
            tok = hdrs["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            host_device_approve(self.admin_dsn, str(json.loads(raw)["device_num"]), must_not_undo_path=self.mnu_path)

            # Open 6 slow clients triggering 413 without reading responses.
            for _ in range(6):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(sock_path))
                s.sendall(b"POST /api/press HTTP/1.1\r\nHost: x\r\nContent-Length: 400000\r\n\r\n")
                slow_socks.append(s)

            t0 = time.perf_counter()
            st_ok, _, _ = _unix_http(
                sock_path,
                "GET",
                "/api/session",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
                timeout=1.0,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(st_ok, 200)
            self.assertLessEqual(elapsed_ms, 300.0, f"accept loop blocked for {elapsed_ms:.1f}ms")
        finally:
            for s in slow_socks:
                s.close()
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)
            shutil.rmtree(sock_dir, ignore_errors=True)

    # ---- Finding 18: held /api/changes that brings nothing writes no access row ----

    def test_18_held_changes_timeout_writes_no_access_row(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            before_cnt = conn.one("SELECT count(*) FROM app.access_record")[0]
        st, ans = self.svc.request("phone", "GET", "/api/changes?date=2027-02-08&gen=1&after=0")
        self.assertEqual(st, 200)
        self.assertFalse(ans["changed"])
        with db.connect(self.admin_dsn) as conn:
            after_cnt = conn.one("SELECT count(*) FROM app.access_record")[0]
        self.assertEqual(before_cnt, after_cnt, "empty /api/changes wait wrote an access_record row!")

    def test_19_h56_run_set_undo_refused_while_used_missing_run_and_wrong_way(self) -> None:
        from studio.fake.service import Service as FakeService
        from studio import rules

        self.cluster.set_clock("2027-02-08T12:00:00+09:00")
        fake = FakeService(copy.deepcopy(self.academy), "2027-02-08T12:00:00+09:00", schema=self.schema)
        try:
            for name, target in (("store", self.svc), ("fake", fake)):
                with self.subTest(service=name):
                    # Today extra_run + ride_set -> undo refused with changed_since
                    _, a_xr = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_xr", "run_set",
                        {"run": "mon-xh56", "kind": "extra_run", "date": "2027-02-08", "van": "v1", "way": "home", "leaves": "16:30", "ends": "16:50"},
                    ))
                    self.assertEqual(a_xr["result"], "done", a_xr)
                    _, a_rs = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_rs_xr", "ride_set",
                        {"children": ["c01"], "way": "home", "mode": "run", "run": "mon-xh56", "scope": "today", "date": "2027-02-08"},
                        was=[{"child": "c01", "mode": "run", "run": "mon-r10", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    ))
                    self.assertEqual(a_rs["result"], "done", a_rs)
                    _, a_u1 = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_u_xr1", "undo", {"press": "h56_xr"},
                    ))
                    self.assertEqual((a_u1["result"], a_u1.get("code")), ("refused", "changed_since"), a_u1)
                    # Hand over & give list for the extra run, move child off -> undo still refused
                    _, a_lh_x = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lh_xr", "list_handed",
                        {
                            "issue": "iss_h57_xr",
                            "date": "2027-02-08",
                            "runs": [{"run": "mon-xh56", "van": "v1", "leaves": "16:30"}],
                            "entries": [{"run": "mon-xh56", "child": "c01", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                            "text": "16:30 c01",
                        },
                    ))
                    self.assertEqual(a_lh_x["result"], "done", a_lh_x)
                    _, a_lg_x = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lg_xr", "list_given", {"issues": ["iss_h57_xr"]},
                    ))
                    self.assertEqual(a_lg_x["result"], "done", a_lg_x)
                    # Moving child off still refuses undo because driver holds a non-empty list
                    _, a_mv = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_mv_xr", "ride_set",
                        {"children": ["c01"], "way": "home", "mode": "run", "run": "mon-r10", "scope": "today", "date": "2027-02-08"},
                        was=[{"child": "c01", "mode": "run", "run": "mon-xh56", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    ))
                    self.assertEqual(a_mv["result"], "done", a_mv)
                    _, a_u2_ref = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_u_xr_held", "undo", {"press": "h56_xr"},
                    ))
                    self.assertEqual((a_u2_ref["result"], a_u2_ref.get("code")), ("refused", "changed_since"), a_u2_ref)
                    # Giving an empty list since lets undo succeed
                    _, a_lhem_x = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lhem_xr", "list_handed",
                        {"issue": "iss_h57_xre", "date": "2027-02-08", "runs": [{"run": "mon-xh56", "van": "v1", "leaves": "16:30"}], "entries": [], "text": "16:30 없음"},
                    ))
                    self.assertEqual(a_lhem_x["result"], "done", a_lhem_x)
                    _, a_lgem_x = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lgem_xr", "list_given", {"issues": ["iss_h57_xre"]},
                    ))
                    self.assertEqual(a_lgem_x["result"], "done", a_lgem_x)
                    _, a_u2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_u_xr2", "undo", {"press": "h56_xr"},
                    ))
                    self.assertEqual(a_u2["result"], "done", a_u2)

                    # Extra run copied (list_handed only) refuses undo until withdrawn
                    _, a_xr2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_xr2", "run_set",
                        {"run": "mon-xh57", "kind": "extra_run", "date": "2027-02-08", "van": "v1", "way": "home", "leaves": "16:35", "ends": "16:55"},
                    ))
                    self.assertEqual(a_xr2["result"], "done", a_xr2)
                    _, a_rs2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_rs_xr2", "ride_set",
                        {"children": ["c01"], "way": "home", "mode": "run", "run": "mon-xh57", "scope": "today", "date": "2027-02-08"},
                        was=[{"child": "c01", "mode": "run", "run": "mon-r10", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    ))
                    self.assertEqual(a_rs2["result"], "done", a_rs2)
                    _, a_lh_x2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lh_xr2", "list_handed",
                        {
                            "issue": "iss_h57_xr2",
                            "date": "2027-02-08",
                            "runs": [{"run": "mon-xh57", "van": "v1", "leaves": "16:35"}],
                            "entries": [{"run": "mon-xh57", "child": "c01", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                            "text": "16:35 c01",
                        },
                    ))
                    self.assertEqual(a_lh_x2["result"], "done", a_lh_x2)
                    _, a_mv2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_mv_xr2", "ride_set",
                        {"children": ["c01"], "way": "home", "mode": "run", "run": "mon-r10", "scope": "today", "date": "2027-02-08"},
                        was=[{"child": "c01", "mode": "run", "run": "mon-xh57", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    ))
                    self.assertEqual(a_mv2["result"], "done", a_mv2)
                    _, a_u2h = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_u_xr2h", "undo", {"press": "h57_xr2"},
                    ))
                    self.assertEqual((a_u2h["result"], a_u2h.get("code")), ("refused", "changed_since"), a_u2h)
                    _, a_lw_x2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lw_xr2", "list_withdrawn", {"issues": ["iss_h57_xr2"]},
                    ))
                    self.assertEqual(a_lw_x2["result"], "done", a_lw_x2)
                    _, a_u2w = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_u_xr2w", "undo", {"press": "h57_xr2"},
                    ))
                    self.assertEqual(a_u2w["result"], "done", a_u2w)

                    # Usual run_set + from_date ride_set -> undo refused with changed_since
                    _, a_ur = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_ur", "run_set",
                        {"run": "mon-uh56", "kind": "usual", "period": "term-2027-1", "weekday": "mon", "date": "2027-02-08", "van": "v1", "way": "home", "leaves": "16:40", "ends": "17:00"},
                    ))
                    self.assertEqual(a_ur["result"], "done", a_ur)
                    _, a_rs_u = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_rs_ur", "ride_set",
                        {"children": ["c13"], "way": "home", "mode": "run", "run": "mon-uh56", "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]},
                        was=[{"child": "c13", "mode": "run", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "alone"}}],
                    ))
                    self.assertEqual(a_rs_u["result"], "done", a_rs_u)
                    _, a_uu1 = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_u_ur1", "undo", {"press": "h56_ur"},
                    ))
                    self.assertEqual((a_uu1["result"], a_uu1.get("code")), ("refused", "changed_since"), a_uu1)
                    # Hand over & give list for the usual run, move child off -> undo still refused
                    _, a_lh_u = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lh_ur", "list_handed",
                        {
                            "issue": "iss_h57_ur",
                            "date": "2027-02-08",
                            "runs": [{"run": "mon-uh56", "van": "v1", "leaves": "16:40"}],
                            "entries": [{"run": "mon-uh56", "child": "c13", "stop": "pl03", "receive": {"kind": "alone"}}],
                            "text": "16:40 c13",
                        },
                    ))
                    self.assertEqual(a_lh_u["result"], "done", a_lh_u)
                    _, a_lg_u = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lg_ur", "list_given", {"issues": ["iss_h57_ur"]},
                    ))
                    self.assertEqual(a_lg_u["result"], "done", a_lg_u)
                    # Moving child off still refuses undo because driver holds a non-empty list
                    _, a_mv_u = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_mv_ur", "ride_set",
                        {"children": ["c13"], "way": "home", "mode": "run", "run": "mon-r10", "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]},
                        was=[{"child": "c13", "mode": "run", "run": "mon-uh56", "stop": "pl03", "receive": {"kind": "alone"}}],
                    ))
                    self.assertEqual(a_mv_u["result"], "done", a_mv_u)
                    _, a_uu_held = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_u_ur_held", "undo", {"press": "h56_ur"},
                    ))
                    self.assertEqual((a_uu_held["result"], a_uu_held.get("code")), ("refused", "changed_since"), a_uu_held)
                    # Giving an empty list since lets undo succeed
                    _, a_lhem_u = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lhem_ur", "list_handed",
                        {"issue": "iss_h57_ure", "date": "2027-02-08", "runs": [{"run": "mon-uh56", "van": "v1", "leaves": "16:40"}], "entries": [], "text": "16:40 없음"},
                    ))
                    self.assertEqual(a_lhem_u["result"], "done", a_lhem_u)
                    _, a_lgem_u = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_lgem_ur", "list_given", {"issues": ["iss_h57_ure"]},
                    ))
                    self.assertEqual(a_lgem_u["result"], "done", a_lgem_u)
                    _, a_uu2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_u_ur2", "undo", {"press": "h56_ur"},
                    ))
                    self.assertEqual(a_uu2["result"], "done", a_uu2)

                    # run_set with another way for an existing run is refused with invalid_input
                    _, a_rw1 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_rw_t", "run_set",
                        {"run": "mon-r10", "kind": "time_today", "date": "2027-02-08", "van": "v2", "way": "in", "leaves": "15:50", "ends": "16:10"},
                    ))
                    self.assertEqual((a_rw1["result"], a_rw1.get("code")), ("refused", "invalid_input"), a_rw1)
                    _, a_rw2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h57_rw_u", "run_set",
                        {"run": "mon-r10", "kind": "usual", "period": "term-2027-1", "weekday": "mon", "date": "2027-02-08", "van": "v2", "way": "in", "leaves": "15:50", "ends": "16:10"},
                    ))
                    self.assertEqual((a_rw2["result"], a_rw2.get("code")), ("refused", "invalid_input"), a_rw2)

                    # ride_set refuses run going the other way (today and from_date)
                    _, a_ww1 = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_ww_t", "ride_set",
                        {"children": ["c01"], "way": "in", "mode": "run", "run": "mon-r10", "scope": "today", "date": "2027-02-08"},
                        was=[{"child": "c01", "mode": "run", "run": "mon-r04", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    ))
                    self.assertEqual((a_ww1["result"], a_ww1.get("code")), ("refused", "not_found"), a_ww1)
                    _, a_ww2 = target.request("phone", "POST", "/api/press", _make_press(
                        "h56_ww_u", "ride_set",
                        {"children": ["c01"], "way": "in", "mode": "run", "run": "mon-r10", "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]},
                        was=[{"child": "c01", "mode": "run", "run": "mon-r04", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    ))
                    self.assertEqual((a_ww2["result"], a_ww2.get("code")), ("refused", "not_found"), a_ww2)

            # Missing run is treated as cancelled (no_way_home fires for home; in becomes mode=none)
            from datetime import datetime, timezone
            ac = copy.deepcopy(self.academy)
            bad_rides = copy.deepcopy(ac["usual_rides"])
            for r in bad_rides:
                if r["child"] == "c01" and r["period"] == "term-2027-1" and r["weekday"] == "mon":
                    r["run"] = "mon-missing-in" if r["way"] == "in" else "mon-missing-home"
            now_dt = datetime.fromisoformat("2027-02-08T12:00:00+09:00").astimezone(timezone.utc)
            day = rules.compute_day(
                date_str="2027-02-08", now_dt=now_dt, gen=1, version=0, academy=ac,
                day_changes=[], run_day_overrides=[], arrivals=[], issues=[], choices=[],
                weekday_states={}, usual_rides=bad_rides, usual_runs=ac["runs"],
                enrolments=ac["enrolments"], deleted_children=set(), fresh_rides={},
                reference_today="2027-02-08", arrivals_used=False,
            )
            c01 = next(c for c in day["children"] if c["child"] == "c01")
            self.assertEqual(c01["in"], {"mode": "none", "run": None})
            self.assertEqual(c01["home"], {"mode": "none", "run": None})
            self.assertTrue(
                any(a["code"] == "no_way_home" and a["child"] == "c01" for a in day["attention"]),
                day["attention"],
            )
        finally:
            fake.close()


if __name__ == "__main__":
    unittest.main()
