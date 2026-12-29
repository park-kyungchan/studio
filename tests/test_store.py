"""Tests for the PostgreSQL van store (H29 + A1/A2 hardening).

Every test runs against a real PostgreSQL 17 cluster provided by tests/pg.py
(never skipped). Covers the five H29 actions, GET /api/day, deterministic
5-place SIGKILL testing (A1), and database-only clock (A2).
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.contract.play import format_result, load_case_files, play_case
from studio.fake.service import Service as FakeService
from studio.rules import parse_ts
from studio.service import OutcomeUnknown, StoreService
from tests.load_academy import (
    apply_migration,
    load_academy,
    service_dsn_from_admin,
    test_cookie_hash,
    test_device_cookies,
)
from tests.pg import Cluster
from tests.security_gate_suite import SecurityGateTests  # noqa: F401 — run all 5 security gates in store_a

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
MIGRATION_001 = REPO_ROOT / "db" / "migrations" / "001_intake.sql"

ALLOWED_ACTIONS = frozenset(
    {"child_absent", "child_back", "list_handed", "list_given", "driver_knows"}
)

NON_P_TABLES = (
    "child_guardian",
    "vehicle",
    "person",
    "device",
    "role_grant",
    "period",
    "period_span",
    "usual_run",
    "usual_ride",
    "weekday_state",
    "closed_day",
    "run_day",
    "day_change",
    "list_issue",
    "issue_entry",
    "driver_known",
    "enrolment",
    "enrolment_term",
    "arrival",
    "open_choice",
    "day_record",
    "press",
    "day_version",
    "generation",
    "applied_migration",
)

PEOPLE_AND_PRESS_TABLES = (
    "child",
    "guardian",
    "child_guardian",
    "person",
    "device",
    "role_grant",
    "press",
    "press_private",
)


def _load_academy_json() -> dict[str, Any]:
    return json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))


def _matching_cases() -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for case in load_case_files():
        actions = {sp["press"]["action"] for sp in case["start"]["presses"]}
        for st in case["steps"]:
            if st["kind"] == "request" and st["path"] == "/api/press":
                actions.add(st["body"]["action"])
        if actions <= ALLOWED_ACTIONS:
            matched.append(case)
    return matched


def _make_press(
    press_id: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = "none",
    pressed_at: str = "2027-01-11T12:40:00+09:00",
    line: bool = True,
    clock_off: int = 0,
    day: int = 0,
    gen: int = 1,
) -> dict[str, Any]:
    return {
        "press": press_id,
        "action": action,
        "input": inp,
        "saw": {"gen": gen, "day": day},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": pressed_at,
        "clock_off": clock_off,
    }


def _strip_volatile_day_fields(day: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(day)
    out.pop("version", None)
    for r in out.get("runs", []):
        r.pop("version", None)
    return out


class _PauseConnWrapper:
    """Test-only PGConn wrapper that pauses at one of the 5 named points and signals parent."""

    def __init__(self, inner: db.PGConn, point: str, ready_fd: int) -> None:
        self._inner = inner
        self._point = point
        self._ready_fd = ready_fd
        self._armed = True

    def _signal_and_pause(self) -> None:
        self._armed = False
        os.write(self._ready_fd, b"R")
        time.sleep(30)

    def query(self, sql: str, params: list | None = None) -> list[tuple]:
        s = sql.strip()
        if self._armed and self._point == "before_begin" and s.upper() == "BEGIN":
            self._signal_and_pause()
        if self._armed and self._point == "between_judge_and_commit" and "api.commit(" in s:
            self._signal_and_pause()
        if self._armed and self._point == "during_commit" and s.upper() == "COMMIT":
            data = s.encode("utf-8") + b"\x00"
            self._inner.sock.sendall(b"Q" + (len(data) + 4).to_bytes(4, "big") + data)
            self._signal_and_pause()
        res = self._inner.query(sql, params)
        if self._armed and self._point == "between_begin_and_judge" and "api.begin(" in s:
            self._signal_and_pause()
        if self._armed and self._point == "after_commit_before_answer" and s.upper() == "COMMIT":
            self._signal_and_pause()
        return res

    execute = query

    def one(self, sql: str, params: list | None = None):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        self._inner.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _ContractAdapter:
    """Adapter presenting StoreService with reset/at/request for play_case."""

    def __init__(self, cluster: Cluster, admin_dsn: str, svc_dsn: str, schema: dict[str, Any]) -> None:
        self.cluster = cluster
        self.admin_dsn = admin_dsn
        self.svc_dsn = svc_dsn
        self.schema = schema
        self.service: StoreService | None = None

    def reset(self, academy: dict[str, Any], now: str) -> dict[str, Any]:
        if self.service is not None:
            self.service.close()
        load_academy(self.admin_dsn, academy, clear=True)
        self.cluster.set_clock(now)
        self.service = StoreService(
            self.svc_dsn,
            schema=self.schema,
            device_cookies=test_device_cookies(self.admin_dsn),
        )
        return {"ok": True, "gen": 1, "now": now}

    def at(self, time_str: str) -> dict[str, Any]:
        self.cluster.set_clock(time_str)
        return {"ok": True, "now": time_str}

    def request(
        self,
        device: str | None,
        method: str,
        path: str,
        body: Any = None,
        role: str | None = None,
        *,
        contract: str | None = "2",
    ) -> tuple[int, Any]:
        assert self.service is not None
        return self.service.request(device, method, path, body, role=role, contract=contract)

    def close(self) -> None:
        if self.service is not None:
            self.service.close()
            self.service = None


class StoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        with db.connect(cls.admin_dsn) as conn:
            conn.exec_script(MIGRATION_001.read_text(encoding="utf-8"))
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()
        cls.academy = _load_academy_json()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_clock("2027-01-11T12:00:00+09:00")
        self.cookies = test_device_cookies(self.admin_dsn)
        self.svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=self.cookies)

    def tearDown(self) -> None:
        self.svc.close()

    def test_01_contract_cases_match_fake_service(self) -> None:
        cases = _matching_cases()
        self.assertGreaterEqual(len(cases), 20)
        adapter = _ContractAdapter(self.cluster, self.admin_dsn, self.svc_dsn, self.schema)
        fake = FakeService(schema=self.schema)
        try:
            for case in cases:
                with self.subTest(case=case["id"]):
                    res_store = play_case(adapter, case, schema=self.schema)
                    res_fake = play_case(fake, case, schema=self.schema)
                    self.assertTrue(res_fake["ok"], format_result(res_fake))
                    self.assertTrue(res_store["ok"], format_result(res_store))
        finally:
            adapter.close()
            fake.close()

    def test_02_contract_cases_day_equals_fake_service(self) -> None:
        fake = FakeService(copy.deepcopy(self.academy), "2027-02-08T12:35:00+09:00", schema=self.schema)
        self.cluster.set_clock("2027-02-08T12:35:00+09:00")
        steps = [
            (
                "2027-02-08T12:40:00+09:00",
                _make_press(
                    "eq_01",
                    "child_absent",
                    {"child": "c01", "date": "2027-02-08", "who_said": "mother"},
                    pressed_at="2027-02-08T12:40:00+09:00",
                ),
            ),
            (
                "2027-02-08T12:41:00+09:00",
                _make_press(
                    "eq_02",
                    "list_handed",
                    {
                        "issue": "iss_eq_01",
                        "date": "2027-02-08",
                        "runs": [{"run": "mon-r10", "leaves": "15:50", "van": "v2"}],
                        "entries": [
                            {"child": "c13", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "alone"}},
                            {"child": "c23", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p23"}},
                            {"child": "c33", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p33"}},
                            {"child": "c43", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p43"}},
                        ],
                        "text": "오늘만 / 빠짐: 누리 (15:50)",
                    },
                    was=None,
                    pressed_at="2027-02-08T12:41:00+09:00",
                ),
            ),
            (
                "2027-02-08T12:42:00+09:00",
                _make_press(
                    "eq_03",
                    "list_given",
                    {"issues": ["iss_eq_01"]},
                    was=None,
                    pressed_at="2027-02-08T12:42:00+09:00",
                ),
            ),
            (
                "2027-02-08T12:43:00+09:00",
                _make_press(
                    "eq_04",
                    "driver_knows",
                    {"issue": "iss_eq_01", "run": "mon-r10", "how": "he_answered"},
                    was=None,
                    pressed_at="2027-02-08T12:43:00+09:00",
                ),
            ),
            (
                "2027-02-08T12:44:00+09:00",
                _make_press(
                    "eq_05",
                    "child_back",
                    {"child": "c01", "date": "2027-02-08", "who_said": "mother"},
                    was="absent",
                    pressed_at="2027-02-08T12:44:00+09:00",
                ),
            ),
        ]
        try:
            for ts, body in steps:
                fake.at(ts)
                self.cluster.set_clock(ts)
                st_f, ans_f = fake.request("phone", "POST", "/api/press", copy.deepcopy(body))
                st_s, ans_s = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(body))
                self.assertEqual(st_s, st_f)
                self.assertEqual(ans_s["result"], ans_f["result"])
                self.assertEqual(ans_s["scope"], ans_f["scope"])
                self.assertEqual(
                    [(r["run"], r["out"], r["in"], r["needs"]) for r in ans_s["runs"]],
                    [(r["run"], r["out"], r["in"], r["needs"]) for r in ans_f["runs"]],
                )
            _, day_f = fake.request("phone", "GET", "/api/day/2027-02-08")
            _, day_s = self.svc.request("phone", "GET", "/api/day/2027-02-08")
            self.assertEqual(_strip_volatile_day_fields(day_s), _strip_volatile_day_fields(day_f))
            _, next_f = fake.request("phone", "GET", "/api/day/2027-02-15")
            _, next_s = self.svc.request("phone", "GET", "/api/day/2027-02-15")
            self.assertEqual(_strip_volatile_day_fields(next_s), _strip_volatile_day_fields(next_f))
        finally:
            fake.close()

    def test_03_same_press_twice_and_concurrent(self) -> None:
        body = _make_press(
            "dup_seq_01",
            "child_absent",
            {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
        )
        s1, a1 = self.svc.request("phone", "POST", "/api/press", body)
        s2, a2 = self.svc.request("phone", "POST", "/api/press", {**body, "line": False})
        self.assertEqual((s1, a1["result"]), (200, "done"))
        self.assertEqual((s2, a2["result"]), (200, "already"))
        self.assertEqual(a2["first"], a1)

        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.press WHERE id = 'dup_seq_01'"), (1,))
            self.assertEqual(conn.one("SELECT count(*) FROM app.day_change WHERE press_id = 'dup_seq_01'"), (1,))

        body2 = _make_press(
            "dup_conc_01",
            "child_absent",
            {"child": "c02", "date": "2027-01-11", "who_said": "mother"},
        )
        barrier = threading.Barrier(2)

        def worker() -> dict[str, Any]:
            sv = StoreService(self.svc_dsn, schema=self.schema, device_cookies=self.cookies)
            try:
                barrier.wait(timeout=5)
                _, ans = sv.request("phone", "POST", "/api/press", copy.deepcopy(body2))
                return ans
            finally:
                sv.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1, f2 = pool.submit(worker), pool.submit(worker)
            r1, r2 = f1.result(timeout=15), f2.result(timeout=15)

        results = sorted([r1["result"], r2["result"]])
        self.assertEqual(results, ["already", "done"])
        first_ans = r1 if r1["result"] == "done" else r2
        replay_ans = r1 if r1["result"] == "already" else r2
        self.assertEqual(replay_ans["first"], first_ans)
        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.press WHERE id = 'dup_conc_01'"), (1,))
            self.assertEqual(conn.one("SELECT count(*) FROM app.day_change WHERE press_id = 'dup_conc_01'"), (1,))

    def test_04_same_number_other_content_refused(self) -> None:
        b1 = _make_press(
            "conflict_01",
            "child_absent",
            {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
        )
        b2 = _make_press(
            "conflict_01",
            "child_absent",
            {"child": "c02", "date": "2027-01-11", "who_said": "mother"},
        )
        _, a1 = self.svc.request("phone", "POST", "/api/press", b1)
        _, a2 = self.svc.request("phone", "POST", "/api/press", b2)
        self.assertEqual(a1["result"], "done")
        self.assertEqual(a2["result"], "refused")
        self.assertEqual(a2["code"], "press_conflict")
        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.press WHERE id = 'conflict_01'"), (1,))
            self.assertEqual(conn.one("SELECT count(*) FROM app.day_change WHERE child_id = 'c02'"), (0,))

    def test_05_two_presses_one_child_two_devices_serialized(self) -> None:
        b_phone = _make_press(
            "ser_phone_01",
            "child_absent",
            {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
            was="none",
            pressed_at="2027-01-11T12:40:01+09:00",
        )
        b_pc = _make_press(
            "ser_pc_01",
            "child_back",
            {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
            was="none",
            pressed_at="2027-01-11T12:40:02+09:00",
        )
        barrier = threading.Barrier(2)
        self.cluster.set_clock("2027-01-11T12:40:05+09:00")

        def send(dev: str, body: dict[str, Any]) -> dict[str, Any]:
            sv = StoreService(self.svc_dsn, schema=self.schema, device_cookies=self.cookies)
            try:
                barrier.wait(timeout=5)
                _, ans = sv.request(dev, "POST", "/api/press", body)
                return ans
            finally:
                sv.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fp = pool.submit(send, "phone", b_phone)
            fc = pool.submit(send, "pc", b_pc)
            ap, ac = fp.result(timeout=15), fc.result(timeout=15)

        _, day = self.svc.request("phone", "GET", "/api/day/2027-01-11")
        c01 = next(c for c in day["children"] if c["child"] == "c01")
        if ap["result"] == "done" and ac["result"] == "choose":
            self.assertEqual(ac["conflicts"][0]["current"], "absent")
            self.assertEqual(c01["presence"], "absent")
        elif ac["result"] == "done" and ap["result"] == "done":
            # H34 Finding 4 (slow clock): whichever accepted decision committed second
            # takes effect at least 1µs after the first, so presence matches the second press.
            with db.connect(self.admin_dsn) as conn:
                last_pid = conn.one(
                    "SELECT press_id FROM app.day_change WHERE child_id = 'c01' ORDER BY effective_at DESC, seq DESC LIMIT 1"
                )[0]
            self.assertEqual(c01["presence"], "absent" if last_pid == "ser_phone_01" else "expected")
        else:
            self.fail(f"unexpected concurrent outcome: phone={ap} pc={ac}")

    def test_06_killed_at_five_places_40_each(self) -> None:
        """A1: SIGKILL worker 40 times at each of 5 exact points (200 kills total)."""
        child_script = (
            "import os, sys\n"
            "from studio import db\n"
            "from studio.service import StoreService\n"
            "from tests.load_academy import test_cookie_hash\n"
            "from tests.test_store import _PauseConnWrapper\n"
            "dsn, pid, point, fd = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])\n"
            "svc = StoreService(dsn, conn_factory=lambda d: _PauseConnWrapper(db.connect(d), point, fd), device_cookies={'phone': test_cookie_hash('phone')})\n"
            "body = {\n"
            "  'press': pid, 'action': 'child_absent',\n"
            "  'input': {'child': 'c01', 'date': '2027-01-11', 'who_said': 'mother'},\n"
            "  'saw': {'gen': 1, 'day': 0}, 'was': 'none', 'proposal': None,\n"
            "  'line': True, 'pressed_at': '2027-01-11T12:40:00+09:00', 'clock_off': 0,\n"
            "}\n"
            "svc.request('phone', 'POST', '/api/press', body)\n"
        )
        points = (
            "before_begin",
            "between_begin_and_judge",
            "between_judge_and_commit",
            "during_commit",
            "after_commit_before_answer",
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT)
        self.cluster.set_clock("2027-01-11T12:40:00+09:00")
        counts_by_point: dict[str, int] = {}
        max_lock_wait = 0.0

        for pi, pt in enumerate(points):
            in_db = 0
            for i in range(40):
                pid = f"k_{pi}_{i:02d}"
                r_fd, w_fd = os.pipe()
                proc = subprocess.Popen(
                    [sys.executable, "-c", child_script, self.svc_dsn, pid, pt, str(w_fd)],
                    env=env,
                    pass_fds=(w_fd,),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                os.close(w_fd)
                try:
                    ready = os.read(r_fd, 1)
                    self.assertEqual(ready, b"R", f"worker never reached {pt} on iter {i}")
                    os.kill(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                finally:
                    os.close(r_fd)

                # Read both counts in one MVCC snapshot so an in-flight COMMIT cannot tear them.
                with db.connect(self.admin_dsn) as conn:
                    cnt_before, ch_before = conn.one(
                        "SELECT (SELECT count(*) FROM app.press WHERE id = $1), "
                        "(SELECT count(*) FROM app.day_change WHERE press_id = $1)",
                        [pid],
                    )
                self.assertIn(cnt_before, (0, 1))
                self.assertEqual(ch_before, cnt_before)
                in_db += cnt_before

                # Next press from another device must not wait > 2s for the lock.
                other_pid = f"o_{pi}_{i:02d}"
                t0 = time.perf_counter()
                _, other_ans = self.svc.request(
                    "pc",
                    "POST",
                    "/api/press",
                    _make_press(
                        other_pid,
                        "child_absent",
                        {"child": "c02", "date": "2027-01-11", "who_said": "mother"},
                    ),
                )
                wait_s = time.perf_counter() - t0
                max_lock_wait = max(max_lock_wait, wait_s)
                self.assertIn(other_ans["result"], ("done", "choose"))
                self.assertLessEqual(wait_s, 2.0, f"lock wait {wait_s:.3f}s > 2s after {pt}")

                # Replay killed press: exactly one press + one day_change afterward.
                body = _make_press(
                    pid,
                    "child_absent",
                    {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
                )
                _, ans = self.svc.request("phone", "POST", "/api/press", body)
                if pt == "during_commit":
                    # Server may have finished committing the in-flight COMMIT right after cnt_before.
                    self.assertIn(ans["result"], ("done", "already"))
                    if ans["result"] == "already":
                        self.assertEqual(ans["first"]["result"], "done")
                elif cnt_before == 1:
                    self.assertEqual(ans["result"], "already")
                    self.assertEqual(ans["first"]["result"], "done")
                else:
                    self.assertEqual(ans["result"], "done")

                with db.connect(self.admin_dsn) as conn:
                    cnt_after = conn.one("SELECT count(*) FROM app.press WHERE id = $1", [pid])[0]
                    ch_after = conn.one("SELECT count(*) FROM app.day_change WHERE press_id = $1", [pid])[0]
                self.assertEqual(cnt_after, 1)
                self.assertEqual(ch_after, 1)

            counts_by_point[pt] = in_db

        print("\nKILL_5_PLACES (40 each):")
        for pt in points:
            print(f"  {pt:28s}: {counts_by_point[pt]:2d}/40 in DB when killed")
        print(f"  max_other_device_lock_wait_s: {max_lock_wait:.4f}")
        self.assertEqual(counts_by_point["before_begin"], 0)
        self.assertEqual(counts_by_point["between_begin_and_judge"], 0)
        self.assertEqual(counts_by_point["between_judge_and_commit"], 0)
        self.assertEqual(counts_by_point["after_commit_before_answer"], 40)

    def test_07_line_lost_during_commit_is_not_known_then_found(self) -> None:
        class DroppingConn:
            def __init__(self, inner: db.PGConn, drop_on_commit: bool) -> None:
                self._inner = inner
                self._drop_on_commit = drop_on_commit

            def query(self, sql: str, params: list | None = None) -> list[tuple]:
                if self._drop_on_commit and sql.strip().upper() == "COMMIT":
                    self._inner.query(sql, params)
                    self._inner.sock.close()
                    raise db.PGError("08006", "unexpected EOF")
                return self._inner.query(sql, params)

            execute = query

            def one(self, sql: str, params: list | None = None):
                rows = self.query(sql, params)
                return rows[0] if rows else None

            def close(self) -> None:
                self._inner.close()

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        self.cluster.set_clock("2027-01-11T12:40:00+09:00")
        body = _make_press(
            "lost_commit_01",
            "child_absent",
            {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
        )
        dropping = StoreService(
            self.svc_dsn,
            schema=self.schema,
            device_cookies=self.cookies,
            conn_factory=lambda dsn: DroppingConn(db.connect(dsn), drop_on_commit=True),
        )
        try:
            with self.assertRaises(OutcomeUnknown) as ctx:
                dropping.request("phone", "POST", "/api/press", body)
            self.assertEqual(ctx.exception.press, "lost_commit_01")
        finally:
            dropping.close()

        _, held = self.svc.request("phone", "POST", "/api/held", {"presses": ["lost_commit_01", "never_sent"]})
        self.assertEqual(
            held["held"],
            [
                {"press": "lost_commit_01", "state": "in_database"},
                {"press": "never_sent", "state": "unknown"},
            ],
        )
        _, replay = self.svc.request("phone", "POST", "/api/press", body)
        self.assertEqual(replay["result"], "already")
        self.assertEqual(replay["first"]["result"], "done")

    def test_08_clock_rules_2030_and_25_hours_old(self) -> None:
        self.cluster.set_clock("2027-01-11T12:00:00+09:00")
        b_future = _make_press(
            "clock_2030",
            "child_absent",
            {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
            pressed_at="2030-01-01T12:00:00+09:00",
        )
        _, a_fut = self.svc.request("phone", "POST", "/api/press", b_future)
        self.assertEqual(a_fut["result"], "done")

        b_old = _make_press(
            "clock_25h",
            "child_absent",
            {"child": "c02", "date": "2027-01-11", "who_said": "mother"},
            pressed_at="2027-01-10T11:00:00+09:00",
        )
        _, a_old = self.svc.request("phone", "POST", "/api/press", b_old)
        self.assertEqual(a_old["result"], "done")

        with db.connect(self.admin_dsn) as conn:
            eff_f, rec_f, late_f = conn.one(
                "SELECT effective_at, received_at, came_late FROM app.press WHERE id = 'clock_2030'"
            )
            eff_o, rec_o, late_o = conn.one(
                "SELECT effective_at, received_at, came_late FROM app.press WHERE id = 'clock_25h'"
            )
            ch_eff_f = conn.one(
                "SELECT effective_at FROM app.day_change WHERE press_id = 'clock_2030'"
            )[0]
        self.assertEqual(parse_ts(eff_f), parse_ts(rec_f))
        self.assertEqual(parse_ts(ch_eff_f), parse_ts(rec_f))
        self.assertFalse(late_f)
        self.assertEqual(parse_ts(eff_o), parse_ts("2027-01-10T11:00:00+09:00"))
        self.assertTrue(late_o)

    def test_09_db_privileges_and_row_kind_refusals(self) -> None:
        with db.connect(self.svc_dsn) as conn:
            with self.assertRaises(db.PGError) as e_tbl:
                conn.query("SELECT * FROM app.child")
            self.assertEqual(e_tbl.exception.code, "42501")

            with self.assertRaises(db.PGError) as e_fn:
                conn.query("SELECT app._read_day_rows('2027-01-11'::date)")
            self.assertEqual(e_fn.exception.code, "42501")

            session = {"device": "phone", "role": "head", "cookie_hash": self.cookies["phone"]}
            press = _make_press(
                "bad_kind_01",
                "child_absent",
                {"child": "c01", "date": "2027-01-11", "who_said": "mother"},
            )
            with self.assertRaises(db.PGError) as e_kind:
                with conn.tx():
                    conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [session, press])
                    conn.query(
                        "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                        [
                            session,
                            press,
                            {"list_issue": [{"id": "ill_iss", "day": "2027-01-11", "runs": []}]},
                        ],
                    )
            self.assertEqual(e_kind.exception.code, "P0406")

            bad_press = _make_press("bad_act_01", "child_delete", {"child": "c01"}, was=None)
            with self.assertRaises(db.PGError) as e_act:
                conn.query("SELECT api.begin($1::jsonb, $2::jsonb)", [session, bad_press])
            self.assertEqual(e_act.exception.code, "P0404")

            unknown_press = _make_press("bad_act_02", "role_set", {"person": "u01", "role": "keeper"}, was=None)
            with self.assertRaises(db.PGError) as e_unk:
                conn.query("SELECT api.begin($1::jsonb, $2::jsonb)", [session, unknown_press])
            self.assertEqual(e_unk.exception.code, "P0405")

    def test_10_device_cut_off_unknown_no_role_refused(self) -> None:
        norole_cookie = test_cookie_hash("norole_dev")
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET state = 'cut_off' WHERE id = 'pc'")
            conn.execute("DELETE FROM app.role_grant WHERE person_id = 'u02'")
            conn.execute(
                "INSERT INTO app.device(id, person_id, kind, state, cookie_hash, session_expires_at) "
                "VALUES ('norole_dev', 'u02', 'pc', 'approved', decode($1, 'hex'), '2099-12-31T23:59:59Z'::timestamptz)",
                [norole_cookie],
            )
            conn.execute(
                "INSERT INTO app.device_session(device_id, opened_at, last_seen, expires_at, ended_at) "
                "VALUES ('norole_dev', '2020-01-01T00:00:00Z'::timestamptz, '2020-01-01T00:00:00Z'::timestamptz, "
                "'2099-12-31T23:59:59Z'::timestamptz, NULL)"
            )
        self.svc._device_cookies["norole_dev"] = norole_cookie

        with db.connect(self.svc_dsn) as conn:
            with self.assertRaises(db.PGError) as e_cut:
                conn.query(
                    "SELECT api.read($1::jsonb, 'day', '2027-01-11'::date)",
                    [{"device": "pc", "cookie_hash": self.cookies["pc"]}],
                )
            self.assertEqual(e_cut.exception.code, "P0403")

            with self.assertRaises(db.PGError) as e_unk:
                conn.query(
                    "SELECT api.read($1::jsonb, 'day', '2027-01-11'::date)",
                    [{"device": "unknown_xyz", "cookie_hash": test_cookie_hash("unknown_xyz")}],
                )
            self.assertEqual(e_unk.exception.code, "P0401")

            with self.assertRaises(db.PGError) as e_role:
                conn.query(
                    "SELECT api.read($1::jsonb, 'day', '2027-01-11'::date)",
                    [{"device": "norole_dev", "cookie_hash": norole_cookie}],
                )
            self.assertEqual(e_role.exception.code, "P0404")

        st_cut, ans_cut = self.svc.request("pc", "GET", "/api/day/2027-01-11")
        st_unk, ans_unk = self.svc.request("unknown_xyz", "GET", "/api/day/2027-01-11")
        st_role, ans_role = self.svc.request("norole_dev", "GET", "/api/day/2027-01-11")
        self.assertEqual((st_cut, ans_cut["code"]), (403, "device_cut_off"))
        self.assertEqual((st_unk, ans_unk["code"]), (401, "unauthenticated"))
        self.assertEqual((st_role, ans_role["code"]), (403, "role_denied"))

    def test_11_overlapping_ride_refused_by_btree_gist(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            with self.assertRaises(db.PGError) as e_ov:
                conn.execute(
                    """
                    INSERT INTO app.usual_ride(
                      period_id, child_id, weekday, way, mode, run_id, stop_id,
                      receive_kind, receive_person_id, receive_source, source, from_day, to_day
                    ) VALUES (
                      'term-2027-1', 'c01', 'mon', 'in', 'run', 'mon-r04', 'pl01',
                      'alone', NULL, 'table', 'table', '2027-02-01', '2027-03-01'
                    )
                    """
                )
            self.assertEqual(e_ov.exception.code, "23P01")

    def test_12_list_20_min_before_departure_after_later_change(self) -> None:
        fake = FakeService(copy.deepcopy(self.academy), "2027-02-08T15:20:00+09:00", schema=self.schema)
        self.cluster.set_clock("2027-02-08T15:20:00+09:00")
        try:
            b_late = _make_press(
                "late_1540",
                "child_absent",
                {"child": "c01", "date": "2027-02-08", "who_said": "mother"},
                pressed_at="2027-02-08T15:40:00+09:00",
            )
            fake.at("2027-02-08T15:40:00+09:00")
            self.cluster.set_clock("2027-02-08T15:40:00+09:00")
            fake.request("phone", "POST", "/api/press", copy.deepcopy(b_late))
            self.svc.request("phone", "POST", "/api/press", copy.deepcopy(b_late))

            fake.at("2027-02-08T15:30:00+09:00")
            day_f_1530 = fake._compute_day_snapshot("2027-02-08", parse_ts("2027-02-08T15:30:00+09:00"))
            day_s_1530 = self.svc.read_day_at("phone", "2027-02-08", "2027-02-08T15:30:00+09:00")
            r_f = next(r for r in day_f_1530["runs"] if r["run"] == "mon-r10")
            r_s = next(r for r in day_s_1530["runs"] if r["run"] == "mon-r10")
            self.assertEqual(r_s["entries"], r_f["entries"])
            self.assertIn("c01", [e["child"] for e in r_s["entries"]])

            fake.at("2027-02-08T15:45:00+09:00")
            self.cluster.set_clock("2027-02-08T15:45:00+09:00")
            _, day_f_1545 = fake.request("phone", "GET", "/api/day/2027-02-08")
            _, day_s_1545 = self.svc.request("phone", "GET", "/api/day/2027-02-08")
            rf45 = next(r for r in day_f_1545["runs"] if r["run"] == "mon-r10")
            rs45 = next(r for r in day_s_1545["runs"] if r["run"] == "mon-r10")
            self.assertEqual(rs45["entries"], rf45["entries"])
            self.assertEqual(rs45["needs"], rf45["needs"])
            self.assertIn("ask_driver", rs45["needs"])
        finally:
            fake.close()

    def test_13_migration_idempotent_and_001_untouched(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            before_001 = conn.query(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'raw' ORDER BY table_name, ordinal_position"
            )
            before_mig = conn.query("SELECT name FROM app.applied_migration ORDER BY name")
        apply_migration(self.admin_dsn)
        with db.connect(self.admin_dsn) as conn:
            after_001 = conn.query(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'raw' ORDER BY table_name, ordinal_position"
            )
            after_mig = conn.query("SELECT name FROM app.applied_migration ORDER BY name")
            bad_owners = conn.query(
                """
                SELECT n.nspname, p.proname, r.rolname
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                JOIN pg_roles r ON r.oid = p.proowner
                WHERE n.nspname IN ('app', 'api') AND (r.rolsuper OR r.rolcanlogin)
                """
            )
        self.assertEqual(after_001, before_001)
        self.assertEqual(after_mig, before_mig)
        self.assertEqual(bad_owners, [])

    def test_14_no_pii_outside_p_tables_and_no_van_columns(self) -> None:
        self.cluster.set_clock("2027-02-08T12:40:00+09:00")
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "pii_01",
                "child_absent",
                {"child": "c01", "date": "2027-02-08", "who_said": "mother"},
                pressed_at="2027-02-08T12:40:00+09:00",
            ),
        )
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "pii_02",
                "list_handed",
                {
                    "issue": "iss_pii_01",
                    "date": "2027-02-08",
                    "runs": [{"run": "mon-r10", "leaves": "15:50", "van": "v2"}],
                    "entries": [
                        {"child": "c13", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "alone"}},
                        {"child": "c23", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p23"}},
                        {"child": "c33", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p33"}},
                        {"child": "c43", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p43"}},
                    ],
                    "text": "오늘만 / 빠짐: 누리 (15:50)",
                },
                was=None,
                pressed_at="2027-02-08T12:41:00+09:00",
            ),
        )
        needles: set[str] = set()
        for c in self.academy["children"]:
            needles.add(c["label"])
            if c.get("tell"):
                needles.add(c["tell"])
        for g in self.academy["guardians"]:
            if g.get("label"):
                needles.add(g["label"])
            needles.add(g["phone"])
        for p in self.academy["places"]:
            needles.add(p["label"])
        for u in self.academy["persons"]:
            needles.add(u["label"])

        van_tokens = ("van", "vehicle", "run_id", "route", "bus")
        with db.connect(self.admin_dsn) as conn:
            for tbl in NON_P_TABLES:
                rows = conn.query(f"SELECT row_to_json(t)::text FROM app.{tbl} t")
                blob = "\n".join(r[0] for r in rows)
                for needle in needles:
                    self.assertNotIn(needle, blob, f"PII leaked in app.{tbl}: {needle!r}")

            for tbl in PEOPLE_AND_PRESS_TABLES:
                cols = [
                    r[0]
                    for r in conn.query(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'app' AND table_name = $1",
                        [tbl],
                    )
                ]
                for col in cols:
                    for tok in van_tokens:
                        self.assertNotIn(tok, col.lower(), f"van column {col} found in app.{tbl}")
