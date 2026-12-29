"""H30 tests for all plan and day actions, reads, DB clock, and deciding cases.

Runs against real PostgreSQL 17 via tests/pg.py (never skipped).
"""

from __future__ import annotations

import copy
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from studio import db
from studio.contract.check import load_schema
from studio.contract.play import format_result, load_case_files, play_case
from studio.fake.service import Service as FakeService
from studio.rules import KST, SHUT_ACTIONS, parse_ts
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_cookie_hash, test_device_cookies
from tests.pg import Cluster
from tests import test_table as tt

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"

H29_ACTIONS = frozenset(
    {"child_absent", "child_back", "list_handed", "list_given", "driver_knows"}
)
H30_NEW_ACTIONS = frozenset(
    {
        "ride_set",
        "receiver_set",
        "stop_set",
        "weekday_confirm",
        "list_withdrawn",
        "run_set",
        "day_closed",
        "period_open",
        "period_close",
        "period_again",
        "enrolment_set",
        "enrolment_end",
        "came",
        "came_undo",
        "undo",
        "choice_set",
    }
)
ALL_H30_ACTIONS = H29_ACTIONS | H30_NEW_ACTIONS

NON_P_TABLES_H30 = (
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


def _load_academy_json() -> dict[str, Any]:
    return json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))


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


def _strip_volatile(obj: Any) -> Any:
    out = copy.deepcopy(obj)
    if isinstance(out, dict):
        out.pop("version", None)
        if "runs" in out and isinstance(out["runs"], list):
            for r in out["runs"]:
                if isinstance(r, dict):
                    r.pop("version", None)
    return out


class _H30ContractAdapter:
    """Adapter exposing reset/at/request for studio.contract.play.play_case."""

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
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.cluster.set_clock(now)
        self.service = StoreService(self.svc_dsn, schema=self.schema, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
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
            # Send the COMMIT command on the wire without waiting for the reply, then pause.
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


class _TableServiceAdapter:
    """Adapter presenting StoreService with reset/at/request for tests/test_table.py."""

    def __init__(self, cluster: Cluster, admin_dsn: str, svc_dsn: str) -> None:
        self.cluster = cluster
        self.admin_dsn = admin_dsn
        self.svc_dsn = svc_dsn
        self.service: StoreService | None = None

    def reset(self, academy: dict[str, Any], now: str) -> dict[str, Any]:
        if self.service is not None:
            self.service.close()
        load_academy(self.admin_dsn, academy, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.cluster.set_clock(now)
        self.service = StoreService(self.svc_dsn, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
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


class StoreH30Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()
        cls.academy = _load_academy_json()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.cluster.set_clock("2027-02-08T12:00:00+09:00")
        self.svc = StoreService(self.svc_dsn, schema=self.schema, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))

    def tearDown(self) -> None:
        self.svc.close()

    def _set_clock(self, ts: str) -> None:
        self.cluster.set_clock(ts)

    # ---- A2: Database clock alone ----

    def test_a2_db_clock_ignores_session_now_and_refuses_service_login(self) -> None:
        # 1. Service login cannot read or modify app.test_clock.
        with db.connect(self.svc_dsn) as conn:
            for stmt in (
                "SELECT * FROM app.test_clock",
                "UPDATE app.test_clock SET enabled = true, now_at = '2035-01-01T00:00:00Z'",
                "INSERT INTO app.test_clock(id, enabled, now_at) VALUES (true, true, '2035-01-01T00:00:00Z')",
                "DELETE FROM app.test_clock",
            ):
                with self.subTest(stmt=stmt):
                    with self.assertRaises(db.PGError) as ctx:
                        conn.execute(stmt)
                    self.assertEqual(ctx.exception.code, "42501")

        # 2. Passing a forged `now` in p_session is ignored by api.begin / api.commit.
        self._set_clock("2027-02-08T12:00:00+09:00")
        phone_cookie = test_device_cookies(self.admin_dsn)["phone"]
        forged_session = {
            "device": "phone",
            "role": "head",
            "cookie_hash": phone_cookie,
            "now": "2040-06-01T09:00:00+09:00",
        }
        press = _make_press(
            "a2_forged_01",
            "child_absent",
            {"child": "c01", "date": "2027-02-08", "who_said": "mother"},
            was="none",
            pressed_at="2027-02-08T12:00:00+09:00",
        )
        with db.connect(self.svc_dsn) as conn:
            with conn.tx():
                beg = conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [forged_session, press])[0]
                self.assertEqual(parse_ts(beg["received_at"]), parse_ts("2027-02-08T12:00:00+09:00"))
                p_rows = {
                    "day_change": [
                        {
                            "day": "2027-02-08",
                            "child": "c01",
                            "aspect": "presence",
                            "way": None,
                            "value": "absent",
                            "who_said": "mother",
                        }
                    ],
                    "day_version": [{"day": "2027-02-08"}],
                    "_received_at": "2040-06-01T09:00:00+09:00",
                    "_answer": {"press": "a2_forged_01", "result": "done", "scope": "today", "day": 1, "runs": [], "undo": True},
                    "_meta": {"date": "2027-02-08"},
                }
                conn.one("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [forged_session, press, p_rows])

        with db.connect(self.admin_dsn) as conn:
            rec_at = conn.one("SELECT received_at FROM app.press WHERE id = 'a2_forged_01'")[0]
        self.assertEqual(parse_ts(rec_at), parse_ts("2027-02-08T12:00:00+09:00"))

        # 3. With test clock disabled, DB returns real wall-clock time.
        self.cluster.set_clock(None)
        with db.connect(self.svc_dsn) as conn:
            snap = conn.one(
                "SELECT api.read($1::jsonb, 'day', '2027-02-08'::date)",
                [{"device": "phone", "cookie_hash": phone_cookie}],
            )[0]
            db_now = parse_ts(snap["now"])
        with db.connect(self.admin_dsn) as conn:
            pg_now = parse_ts(conn.one("SELECT now()")[0])
        self.assertLess(abs((db_now - pg_now).total_seconds()), 5.0)

    # ---- B1: Contract cases ----

    def test_01_all_h30_contract_cases_match_fake_service(self) -> None:
        all_cases = load_case_files()
        matched: list[dict[str, Any]] = []
        unmatched: list[tuple[str, list[str]]] = []
        for case in all_cases:
            actions = {sp["press"]["action"] for sp in case["start"]["presses"]}
            for st in case["steps"]:
                if st["kind"] == "request" and st["path"] == "/api/press":
                    actions.add(st["body"]["action"])
            missing = sorted(actions - ALL_H30_ACTIONS)
            if not missing:
                matched.append(case)
            else:
                unmatched.append((case["id"], missing))

        print(f"\nH30_CASES matched={len(matched)}/{len(all_cases)}")
        for cid, miss in unmatched:
            print(f"  UNMATCHED {cid}: lacks {miss}")

        self.assertGreaterEqual(len(matched), 50)
        adapter = _H30ContractAdapter(self.cluster, self.admin_dsn, self.svc_dsn, self.schema)
        fake = FakeService(schema=self.schema, open_all_actions=True)
        try:
            for case in matched:
                with self.subTest(case=case["id"]):
                    res_fake = play_case(fake, case, schema=self.schema)
                    res_store = play_case(adapter, case, schema=self.schema)
                    self.assertTrue(res_fake["ok"], format_result(res_fake))
                    self.assertTrue(res_store["ok"], format_result(res_store))
        finally:
            adapter.close()
            fake.close()

    # ---- B2: "from now on" first day, later day, before future ride ----

    def test_02_from_now_on_three_positions_no_overlap_history_kept(self) -> None:
        # First check baseline: c01 mon/home rides in term-2027-1 from 2027-01-04 open-ended on mon-r10
        self._set_clock("2027-02-08T12:00:00+09:00")
        # 1. From first day of ride (2027-01-04): replace ride on first day, keep old row readable.
        b1 = _make_press(
            "fno_first",
            "ride_set",
            {
                "children": ["c01"],
                "way": "home",
                "mode": "run",
                "run": "mon-r08",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            was=[{"child": "c01", "mode": "run", "run": "mon-r10", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
            pressed_at="2027-02-08T12:00:00+09:00",
        )
        _, a1 = self.svc.request("phone", "POST", "/api/press", b1)
        self.assertEqual(a1["result"], "done")

        # 2. From a later day (2027-03-01): ends previous 2027-02-28, starts new 2027-03-01.
        self._set_clock("2027-02-08T12:05:00+09:00")
        b2 = _make_press(
            "fno_later",
            "ride_set",
            {
                "children": ["c01"],
                "way": "home",
                "mode": "run",
                "run": "mon-r07",
                "scope": "from_date",
                "date": "2027-03-01",
                "weekdays": ["mon"],
            },
            was=[{"child": "c01", "mode": "run", "run": "mon-r08", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
            pressed_at="2027-02-08T12:05:00+09:00",
        )
        _, a2 = self.svc.request("phone", "POST", "/api/press", b2)
        self.assertEqual(a2["result"], "done")

        # 3. Before a ride that begins still later: clear c45's seeded mon/home ride,
        #    insert a future-only ride at 2027-05-03, then change from 2027-04-05.
        with db.connect(self.admin_dsn) as conn:
            conn.execute(
                "DELETE FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND child_id = 'c45' AND weekday = 'mon' AND way = 'home'"
            )
            conn.execute(
                """
                INSERT INTO app.usual_ride(
                  period_id, child_id, weekday, way, mode, run_id, stop_id,
                  receive_kind, receive_person_id, receive_source, source, from_day, to_day
                ) VALUES (
                  'term-2027-1', 'c45', 'mon', 'home', 'run', 'mon-r10', 'pl01',
                  'alone', NULL, 'table', 'table', '2027-05-03', NULL
                )
                """
            )
        self._set_clock("2027-02-08T12:10:00+09:00")
        b3 = _make_press(
            "fno_before_future",
            "ride_set",
            {
                "children": ["c45"],
                "way": "home",
                "mode": "run",
                "run": "mon-r08",
                "scope": "from_date",
                "date": "2027-04-05",
                "weekdays": ["mon"],
            },
            was=[{"child": "c45", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            pressed_at="2027-02-08T12:10:00+09:00",
        )
        _, a3 = self.svc.request("phone", "POST", "/api/press", b3)
        self.assertEqual(a3["result"], "done")

        with db.connect(self.admin_dsn) as conn:
            # Verify c45 active rows do NOT overlap and cap at 2027-05-02
            c45_active = conn.query(
                "SELECT from_day::text, to_day::text, run_id FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND child_id = 'c45' AND weekday = 'mon' AND way = 'home' "
                "AND superseded_at IS NULL ORDER BY from_day"
            )
            self.assertEqual(
                c45_active,
                [
                    ("2027-04-05", "2027-05-02", "mon-r08"),
                    ("2027-05-03", None, "mon-r10"),
                ],
            )
            # Verify c01 old rows are still in the table (superseded_at IS NOT NULL)
            c01_old = conn.one(
                "SELECT count(*) FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND child_id = 'c01' AND weekday = 'mon' AND way = 'home' "
                "AND superseded_at IS NOT NULL"
            )[0]
            self.assertGreaterEqual(c01_old, 2)

        # Old row still readable as it stood before fno_first
        day_before = self.svc.read_day_at("phone", "2027-02-08", "2027-02-08T11:59:00+09:00")
        c01_before = next(c for c in day_before["children"] if c["child"] == "c01")
        self.assertEqual(c01_before["home"]["run"], "mon-r10")

        # After fno_first but before fno_later
        day_mid = self.svc.read_day_at("phone", "2027-02-08", "2027-02-08T12:02:00+09:00")
        c01_mid = next(c for c in day_mid["children"] if c["child"] == "c01")
        self.assertEqual(c01_mid["home"]["run"], "mon-r08")

        # On 2027-03-08 (after fno_later took effect)
        _, day_mar = self.svc.request("phone", "GET", "/api/day/2027-03-08")
        c01_mar = next(c for c in day_mar["children"] if c["child"] == "c01")
        self.assertEqual(c01_mar["home"]["run"], "mon-r07")

    # ---- B3: weekday_confirm twice and stale digest ----

    def test_03_weekday_confirm_twice_and_stale_digest(self) -> None:
        # 'fri' starts as draft in academy.json; 2027-02-12 is a Friday.
        self._set_clock("2027-02-12T12:00:00+09:00")
        bp = _make_press(
            "wc_prev",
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
            pressed_at="2027-02-12T12:00:00+09:00",
        )
        _, ap = self.svc.request("phone", "POST", "/api/press", bp)
        self.assertEqual(ap["result"], "done")
        digest = ap["preview"]["digest"]

        # Confirm with wrong digest -> stale, nothing written
        b_stale = _make_press(
            "wc_stale",
            "weekday_confirm",
            {
                "period": "term-2027-1",
                "weekday": "fri",
                "ways": ["in", "home"],
                "first_day": "2027-02-12",
                "moves": [],
                "preview": False,
                "digest": "0" * len(digest),
            },
            pressed_at="2027-02-12T12:01:00+09:00",
        )
        _, a_stale = self.svc.request("phone", "POST", "/api/press", b_stale)
        self.assertEqual(a_stale["result"], "stale")
        with db.connect(self.admin_dsn) as conn:
            ws = conn.one(
                "SELECT state FROM app.weekday_state WHERE period_id='term-2027-1' AND weekday='fri' AND way='home'"
            )[0]
            self.assertEqual(ws, "draft")

        # Confirm twice on the same day -> one active row for each child/way
        for idx in (1, 2):
            bc = _make_press(
                f"wc_ok_{idx}",
                "weekday_confirm",
                {
                    "period": "term-2027-1",
                    "weekday": "fri",
                    "ways": ["in", "home"],
                    "first_day": "2027-02-12",
                    "moves": [],
                    "preview": False,
                    "digest": digest,
                },
                pressed_at=f"2027-02-12T12:0{idx + 1}:00+09:00",
            )
            _, ac = self.svc.request("phone", "POST", "/api/press", bc)
            if idx == 1:
                self.assertEqual(ac["result"], "done")
            else:
                self.assertIn(ac["result"], ("done", "stale"))

        with db.connect(self.admin_dsn) as conn:
            dups = conn.query(
                "SELECT child_id, way, count(*) FROM app.usual_ride "
                "WHERE period_id='term-2027-1' AND weekday='fri' AND superseded_at IS NULL "
                "AND from_day <= '2027-02-12' AND (to_day IS NULL OR to_day >= '2027-02-12') "
                "GROUP BY child_id, way HAVING count(*) > 1"
            )
            self.assertEqual(dups, [])

    # ---- B4: Same press of EACH of the 21 actions twice -> one effect ----

    def _sample_presses_all_21(self) -> list[tuple[str, dict[str, Any]]]:
        # Order matters so dependencies exist (e.g., list_handed before list_withdrawn, came before came_undo, etc.)
        return [
            (
                "child_absent",
                _make_press("id_ca", "child_absent", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="none"),
            ),
            (
                "child_back",
                _make_press("id_cb", "child_back", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="absent", pressed_at="2027-02-08T12:41:00+09:00"),
            ),
            (
                "ride_set",
                _make_press("id_rs", "ride_set", {"children": ["c02"], "way": "home", "mode": "self", "scope": "today", "date": "2027-02-08"}, was=[{"child": "c02", "mode": "run", "run": "mon-r08", "stop": "pl02", "receive": {"kind": "call", "who": "p02g"}}], pressed_at="2027-02-08T12:42:00+09:00"),
            ),
            (
                "receiver_set",
                _make_press("id_rv", "receiver_set", {"child": "c03", "way": "home", "receive": {"kind": "alone"}, "scope": "today", "date": "2027-02-08"}, was={"kind": "call", "who": "p03f"}, pressed_at="2027-02-08T12:43:00+09:00"),
            ),
            (
                "stop_set",
                _make_press("id_ss", "stop_set", {"child": "c04", "way": "home", "stop": "pl03", "scope": "today", "date": "2027-02-08"}, was="pl04", pressed_at="2027-02-08T12:44:00+09:00"),
            ),
            (
                "weekday_confirm",
                _make_press("id_wc", "weekday_confirm", {"period": "term-2027-1", "weekday": "tue", "ways": ["in", "home"], "first_day": "2027-02-09", "moves": [], "preview": True, "digest": None}, pressed_at="2027-02-08T12:45:00+09:00"),
            ),
            (
                "list_handed",
                _make_press(
                    "id_lh",
                    "list_handed",
                    {
                        "issue": "iss_id_1",
                        "date": "2027-02-08",
                        "runs": [{"run": "mon-r10", "van": "v2", "leaves": "15:50"}],
                        "entries": [
                            {"child": "c01", "run": "mon-r10", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}},
                            {"child": "c13", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "alone"}},
                            {"child": "c23", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p23"}},
                            {"child": "c33", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p33"}},
                            {"child": "c43", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p43"}},
                        ],
                        "text": "15:50 목록",
                    },
                    pressed_at="2027-02-08T12:46:00+09:00",
                ),
            ),
            (
                "list_withdrawn",
                _make_press("id_lw", "list_withdrawn", {"issues": ["iss_id_1"]}, pressed_at="2027-02-08T12:47:00+09:00"),
            ),
            (
                "list_given",
                _make_press(
                    "id_lg",
                    "list_given",
                    {
                        "date": "2027-02-08",
                        "runs": [{"run": "mon-r10", "van": "v2", "leaves": "15:50"}],
                        "entries": [
                            {"child": "c01", "run": "mon-r10", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}},
                        ],
                        "without_text": True,
                    },
                    pressed_at="2027-02-08T12:48:00+09:00",
                ),
            ),
            (
                "driver_knows",
                _make_press("id_dk", "driver_knows", {"issue": "id_lg", "run": "mon-r10", "how": "he_answered"}, pressed_at="2027-02-08T12:49:00+09:00"),
            ),
            (
                "run_set",
                _make_press("id_rn", "run_set", {"run": "mon-r10", "kind": "time_today", "date": "2027-02-08", "van": "v2", "way": "home", "leaves": "15:55", "ends": "16:15"}, pressed_at="2027-02-08T12:50:00+09:00"),
            ),
            (
                "day_closed",
                _make_press("id_dc", "day_closed", {"date": "2027-02-12", "state": "closed"}, pressed_at="2027-02-08T12:51:00+09:00"),
            ),
            (
                "period_close",
                _make_press("id_pc", "period_close", {"period": "term-2027-1", "to": "2027-06-30"}, pressed_at="2027-02-08T12:52:00+09:00"),
            ),
            (
                "period_open",
                _make_press("id_po", "period_open", {"period": "term-2027-summer", "title": "summer", "from": "2027-07-01", "to": "2027-08-31", "copy_runs_from": "term-2027-1"}, pressed_at="2027-02-08T12:53:00+09:00"),
            ),
            (
                "period_again",
                _make_press("id_pa", "period_again", {"period": "term-2027-1", "from": "2027-09-01", "to": None}, pressed_at="2027-02-08T12:54:00+09:00"),
            ),
            (
                "enrolment_set",
                _make_press("id_es", "enrolment_set", {"enrolment": "en01", "child": "c01", "subject": "music", "times_per_week": 3, "weekdays": ["mon", "wed", "fri"], "from": "2027-02-15", "preview": True}, pressed_at="2027-02-08T12:55:00+09:00"),
            ),
            (
                "enrolment_end",
                _make_press("id_ee", "enrolment_end", {"enrolment": "en01", "left": "2027-02-26", "reason": "moved"}, pressed_at="2027-02-08T12:56:00+09:00"),
            ),
            (
                "came",
                _make_press("id_cm", "came", {"child": "c05", "date": "2027-02-08"}, pressed_at="2027-02-08T12:57:00+09:00"),
            ),
            (
                "came_undo",
                _make_press("id_cu", "came_undo", {"child": "c05", "date": "2027-02-08", "arrival_press": "id_cm"}, pressed_at="2027-02-08T12:58:00+09:00"),
            ),
            (
                "undo",
                _make_press("id_un", "undo", {"press": "id_ss"}, pressed_at="2027-02-08T12:59:00+09:00"),
            ),
            (
                "choice_set",
                _make_press("id_ch", "choice_set", {"press": "id_ch_src", "child": "c01", "aspect": "presence", "pick": "current"}, was="none", pressed_at="2027-02-08T13:00:00+09:00"),
            ),
        ]

    def test_04_each_action_pressed_twice_one_effect(self) -> None:
        self._set_clock("2027-02-08T13:05:00+09:00")
        pairs = self._sample_presses_all_21()
        self.assertEqual({a for a, _ in pairs}, ALL_H30_ACTIONS)
        for act, body in pairs:
            with self.subTest(action=act):
                if act == "choice_set":
                    _, ch = self.svc.request(
                        "pc",
                        "POST",
                        "/api/press",
                        _make_press("id_ch_src", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="came", line=False, pressed_at="2027-02-08T12:59:30+09:00"),
                    )
                    self.assertEqual(ch["result"], "choose", ch)
                _, a1 = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(body))
                replay_body = copy.deepcopy(body)
                if act not in ("weekday_confirm", "period_open", "period_close", "period_again"):
                    replay_body["line"] = not body["line"]
                _, a2 = self.svc.request("phone", "POST", "/api/press", replay_body)
                self.assertEqual(a1["result"], "done", f"{act} first failed: {a1}")
                self.assertEqual(a2["result"], "already", f"{act} replay failed: {a2}")
                self.assertEqual(a2["first"], a1)

    # ---- B5: Undo of each undoable action, undo twice, undo when changed_since ----

    def test_05_undo_each_undoable_twice_and_changed_since(self) -> None:
        self._set_clock("2027-02-08T12:40:00+09:00")
        _, day0 = self.svc.request("phone", "GET", "/api/day/2027-02-08")

        cases = [
            ("child_absent", _make_press("u_ca", "child_absent", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="none", pressed_at="2027-02-08T12:40:00+09:00")),
            ("ride_set_today", _make_press("u_rs", "ride_set", {"children": ["c02"], "way": "home", "mode": "self", "scope": "today", "date": "2027-02-08"}, was=[{"child": "c02", "mode": "run", "run": "mon-r08", "stop": "pl02", "receive": {"kind": "call", "who": "p02g"}}], pressed_at="2027-02-08T12:41:00+09:00")),
            ("receiver_set_today", _make_press("u_rv", "receiver_set", {"child": "c03", "way": "home", "receive": {"kind": "alone"}, "scope": "today", "date": "2027-02-08"}, was={"kind": "call", "who": "p03f"}, pressed_at="2027-02-08T12:42:00+09:00")),
            ("stop_set_today", _make_press("u_ss", "stop_set", {"child": "c04", "way": "home", "stop": "pl03", "scope": "today", "date": "2027-02-08"}, was="pl04", pressed_at="2027-02-08T12:43:00+09:00")),
            ("run_set_today", _make_press("u_rn", "run_set", {"run": "mon-r10", "kind": "time_today", "date": "2027-02-08", "van": "v2", "way": "home", "leaves": "15:55", "ends": "16:15"}, pressed_at="2027-02-08T12:44:00+09:00")),
            ("came", _make_press("u_cm", "came", {"child": "c05", "date": "2027-02-08"}, pressed_at="2027-02-08T12:45:00+09:00")),
            ("list_given", _make_press("u_lg", "list_given", {"date": "2027-02-08", "runs": [{"run": "mon-r08", "van": "v1", "leaves": "15:00"}], "entries": [], "without_text": True}, pressed_at="2027-02-08T12:46:00+09:00")),
            ("driver_knows", _make_press("u_dk", "driver_knows", {"date": "2027-02-08", "runs": [{"run": "mon-r07", "van": "v2", "leaves": "14:50"}], "entries": [], "how": "i_called"}, pressed_at="2027-02-08T12:47:00+09:00")),
        ]
        for label, body in cases:
            with self.subTest(case=label):
                _, a = self.svc.request("phone", "POST", "/api/press", body)
                self.assertEqual(a["result"], "done")
                self.assertTrue(a["undo"], f"{label} should say undo=true")

                u1 = _make_press(f"undo1_{label}", "undo", {"press": body["press"]}, pressed_at="2027-02-08T12:50:00+09:00")
                _, au1 = self.svc.request("phone", "POST", "/api/press", u1)
                self.assertEqual(au1["result"], "done", f"undo1 {label}: {au1}")

                # Undo twice -> refused
                u2 = _make_press(f"undo2_{label}", "undo", {"press": body["press"]}, pressed_at="2027-02-08T12:51:00+09:00")
                _, au2 = self.svc.request("phone", "POST", "/api/press", u2)
                self.assertEqual(au2["result"], "refused")

        # Undo when something later changed the same aspect -> changed_since
        self.svc.request("phone", "POST", "/api/press", _make_press("cs_1", "child_absent", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="none", pressed_at="2027-02-08T13:00:00+09:00"))
        self.svc.request("phone", "POST", "/api/press", _make_press("cs_2", "child_back", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="absent", pressed_at="2027-02-08T13:01:00+09:00"))
        _, a_cs = self.svc.request("phone", "POST", "/api/press", _make_press("cs_undo", "undo", {"press": "cs_1"}, pressed_at="2027-02-08T13:02:00+09:00"))
        self.assertEqual((a_cs["result"], a_cs["code"]), ("refused", "changed_since"))

        # Check day state returned to baseline for c02, c03, c04, mon-r10
        _, day_after = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        for cid in ("c02", "c03", "c04"):
            c0 = next(c for c in day0["children"] if c["child"] == cid)
            c1 = next(c for c in day_after["children"] if c["child"] == cid)
            self.assertEqual(c1["home"], c0["home"])
            self.assertEqual(c1["stop"], c0["stop"])
            self.assertEqual(c1["receive"]["kind"], c0["receive"]["kind"])
            self.assertEqual(c1["receive"].get("who"), c0["receive"].get("who"))

    # ---- B6: Cut-off device & forbidden row kind for EACH of the 21 actions ----

    def test_06_every_action_refused_for_cut_off_and_bad_row_kind(self) -> None:
        self._set_clock("2027-02-08T13:00:00+09:00")
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET state = 'cut_off' WHERE id = 'pc'")

        pairs = self._sample_presses_all_21()
        phone_sess = {"device": "phone", "role": "head", "cookie_hash": test_device_cookies(self.admin_dsn)["phone"]}
        for act, body in pairs:
            b = copy.deepcopy(body)
            b["press"] = f"cut_{act}"
            with self.subTest(cut_off_action=act):
                _, ans = self.svc.request("pc", "POST", "/api/press", b)
                self.assertEqual((ans["result"], ans["code"]), ("refused", "device_cut_off"))

            # Also verify api.commit refuses a disallowed row kind for every action (P0406)
            b2 = copy.deepcopy(body)
            b2["press"] = f"badrow_{act}"
            bad_kind = "generation"
            with self.subTest(bad_row_action=act):
                with db.connect(self.svc_dsn) as conn:
                    with self.assertRaises(db.PGError) as ctx:
                        with conn.tx():
                            conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [phone_sess, b2])
                            conn.query(
                                "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                                [phone_sess, b2, {bad_kind: [{"id": 99}]}],
                            )
                    self.assertEqual(ctx.exception.code, "P0406")

    # ---- B7: Overlapping spans & duplicate open enrolment refused by DB ----

    def test_07_overlap_span_and_duplicate_enrolment_refused_by_db(self) -> None:
        self._set_clock("2027-02-08T12:00:00+09:00")
        # 1. period_open overlapping term-2027-1
        b_ov = _make_press(
            "ov_span_01",
            "period_open",
            {"period": "term-overlap", "title": "bad", "from": "2027-02-01", "to": "2027-02-20", "copy_runs_from": None},
        )
        _, a_ov = self.svc.request("phone", "POST", "/api/press", b_ov)
        self.assertEqual((a_ov["result"], a_ov["code"]), ("refused", "period_overlap"))

        # Confirm DB constraint itself rejects overlapping period_span
        with db.connect(self.admin_dsn) as conn:
            with self.assertRaises(db.PGError) as e_sp:
                conn.execute(
                    "INSERT INTO app.period_span(period_id, from_day, to_day) VALUES ('term-2027-1', '2027-02-01', '2027-02-20')"
                )
            self.assertEqual(e_sp.exception.code, "23P01")

        # 2. Second open enrolment for same child + subject (c01, music)
        b_en = _make_press(
            "dup_enr_01",
            "enrolment_set",
            {
                "enrolment": "en_dup_c01",
                "child": "c01",
                "subject": "music",
                "times_per_week": 3,
                "weekdays": ["mon", "wed", "fri"],
                "from": "2027-02-15",
                "preview": False,
            },
        )
        _, a_en = self.svc.request("phone", "POST", "/api/press", b_en)
        self.assertEqual(a_en["result"], "refused")
        self.assertIn(a_en["code"], ("changed_since", "invalid_input"))

        # Confirm DB constraint itself rejects second open enrolment
        with db.connect(self.admin_dsn) as conn:
            with self.assertRaises(db.PGError) as e_en:
                conn.execute(
                    "INSERT INTO app.enrolment(id, child_id, subject, joined_day) VALUES ('en_db_dup', 'c01', 'music', '2027-02-15')"
                )
            self.assertEqual(e_en.exception.code, "23505")

    # ---- B8: enrolment_end with rides, today change, and list told ----

    def test_08_enrolment_end_keeps_told_list_untouched(self) -> None:
        self._set_clock("2027-02-08T12:00:00+09:00")
        # Give a list with c01 today
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "ee_lg",
                "list_given",
                {
                    "date": "2027-02-08",
                    "runs": [{"run": "mon-r10", "van": "v2", "leaves": "15:50"}],
                    "entries": [{"child": "c01", "run": "mon-r10", "stop": "pl01", "receive": {"kind": "call", "who": "p01"}}],
                    "without_text": True,
                },
            ),
        )
        # Today's change for c01
        self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press("ee_ch", "stop_set", {"child": "c01", "way": "home", "stop": "pl03", "scope": "today", "date": "2027-02-08"}, was="pl01"),
        )
        # End enrolment starting 2027-02-08
        _, a_end = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press("ee_end", "enrolment_end", {"enrolment": "en01", "left": "2027-02-08", "reason": "moved"}),
        )
        self.assertEqual(a_end["result"], "done")

        # Told issue is untouched (still lists c01 at pl01)
        _, day_today = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        iss = next(i for i in day_today["issues"] if i["issue"] == "ee_lg")
        self.assertEqual([e["child"] for e in iss["entries"]], ["c01"])
        self.assertEqual(iss["entries"][0]["stop"], "pl01")

        # Next Monday has no usual ride for c01
        _, day_next = self.svc.request("phone", "GET", "/api/day/2027-02-15")
        c01_next = next((c for c in day_next["children"] if c["child"] == "c01"), None)
        self.assertTrue(c01_next is None or c01_next["home"]["mode"] == "none")

    # ---- B9 & B10: day_record freeze, rule change, freeze twice, late press ----

    def test_09_10_day_record_freeze_rule_change_and_late_press(self) -> None:
        self._set_clock("2027-02-08T19:00:00+09:00")
        fr1 = self.svc.freeze_day("phone", "2027-02-08")
        self.assertEqual(fr1["version"], 1)

        # Freezing twice without changes keeps ONE record
        fr2 = self.svc.freeze_day("phone", "2027-02-08")
        self.assertEqual(fr2["version"], 1)
        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.day_record WHERE day = '2027-02-08'")[0], 1)

        old_rec = self.svc.read_day_record("phone", "2027-02-08", version=1)
        self.assertIn("c01", [e["child"] for r in old_rec["runs"] for e in r["entries"]])

        # Simulate a rule change in the test only (rules_version / compute_day behavior)
        def _alt_compute_day(*args, **kwargs):
            from studio import rules as real_rules
            res = real_rules.compute_day(*args, **kwargs)
            res = copy.deepcopy(res)
            for r in res["runs"]:
                r["entries"] = []
            return res

        with mock.patch("studio.store.compute_day", side_effect=_alt_compute_day):
            _, new_reading = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        self.assertTrue(all(len(r["entries"]) == 0 for r in new_reading["runs"]))
        # Frozen record still gives the old lists
        still_old = self.svc.read_day_record("phone", "2027-02-08", version=1)
        self.assertIn("c01", [e["child"] for r in still_old["runs"] for e in r["entries"]])

        # Late press for the frozen day is taken, adds version 2, keeps version 1
        self._set_clock("2027-02-09T09:00:00+09:00")
        _, a_late = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "late_frozen_01",
                "child_absent",
                {"child": "c01", "date": "2027-02-08", "who_said": "mother"},
                was="none",
                pressed_at="2027-02-08T18:30:00+09:00",
            ),
        )
        self.assertEqual(a_late["result"], "done")
        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.day_record WHERE day = '2027-02-08'")[0], 2)
        v1 = self.svc.read_day_record("phone", "2027-02-08", version=1)
        v2 = self.svc.read_day_record("phone", "2027-02-08", version=2)
        self.assertIn("c01", [e["child"] for r in v1["runs"] for e in r["entries"]])
        self.assertNotIn("c01", [e["child"] for r in v2["runs"] for e in r["entries"]])

    # ---- B11: Line lost between begin and commit on multi-row weekday_confirm ----

    def test_11_line_lost_during_45_child_weekday_confirm_all_or_nothing(self) -> None:
        self._set_clock("2027-02-12T12:00:00+09:00")
        _, prev = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc45_prev",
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
                pressed_at="2027-02-12T12:00:00+09:00",
            ),
        )
        digest = prev["preview"]["digest"]

        class MidDropConn:
            def __init__(self, inner: db.PGConn) -> None:
                self._inner = inner

            def query(self, sql: str, params: list | None = None):
                if "api.commit(" in sql:
                    self._inner.sock.close()
                    raise db.PGError("08006", "connection lost before commit")
                return self._inner.query(sql, params)

            execute = query

            def one(self, sql: str, params: list | None = None):
                rows = self.query(sql, params)
                return rows[0] if rows else None

            def close(self) -> None:
                self._inner.close()

        dropping = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn), conn_factory=lambda d: MidDropConn(db.connect(d)))
        try:
            with self.assertRaises(Exception):
                dropping.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "wc45_drop",
                        "weekday_confirm",
                        {
                            "period": "term-2027-1",
                            "weekday": "fri",
                            "ways": ["in", "home"],
                            "first_day": "2027-02-12",
                            "moves": [],
                            "preview": False,
                            "digest": digest,
                        },
                        pressed_at="2027-02-12T12:01:00+09:00",
                    ),
                )
        finally:
            dropping.close()

        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.press WHERE id = 'wc45_drop'")[0], 0)
            self.assertEqual(
                conn.one("SELECT count(*) FROM app.usual_ride WHERE press_id = 'wc45_drop'")[0], 0
            )
            states = conn.query(
                "SELECT way, state FROM app.weekday_state WHERE period_id='term-2027-1' AND weekday='fri' ORDER BY way"
            )
            self.assertEqual(states, [("home", "draft"), ("in", "draft")])

    # ---- B12: Killed at each of 5 places during weekday_confirm (45 children) ----

    def test_12_killed_during_45_child_weekday_confirm(self) -> None:
        self._set_clock("2027-02-12T12:00:00+09:00")
        worker_code = (
            "import os, sys\n"
            "from studio import db\n"
            "from studio.service import StoreService\n"
            "from tests.load_academy import test_cookie_hash\n"
            "from tests.test_store_h30 import _PauseConnWrapper\n"
            "dsn, pid, digest, point, fd = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])\n"
            "svc = StoreService(dsn, conn_factory=lambda d: _PauseConnWrapper(db.connect(d), point, fd), device_cookies={'phone': test_cookie_hash('phone')})\n"
            "body = {\n"
            "  'press': pid, 'action': 'weekday_confirm',\n"
            "  'input': {'period': 'term-2027-1', 'weekday': 'fri', 'ways': ['in', 'home'],\n"
            "            'first_day': '2027-02-12', 'moves': [], 'preview': False, 'digest': digest},\n"
            "  'saw': {'gen': 1, 'day': 0}, 'was': None, 'proposal': None,\n"
            "  'line': True, 'pressed_at': '2027-02-12T12:01:00+09:00', 'clock_off': 0,\n"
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

        for pt in points:
            load_academy(self.admin_dsn, self.academy, clear=True)
            self._set_clock("2027-02-12T12:00:00+09:00")
            _, prev = self.svc.request(
                "phone",
                "POST",
                "/api/press",
                _make_press(
                    f"wcp_{pt}",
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
                    pressed_at="2027-02-12T12:00:00+09:00",
                ),
            )
            digest = prev["preview"]["digest"]
            r_fd, w_fd = os.pipe()
            pid = f"wck_{pt}"
            proc = subprocess.Popen(
                [sys.executable, "-c", worker_code, self.svc_dsn, pid, digest, pt, str(w_fd)],
                env=env,
                pass_fds=(w_fd,),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            os.close(w_fd)
            try:
                ready = os.read(r_fd, 1)
                self.assertEqual(ready, b"R", f"worker never reached {pt}")
                os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            finally:
                os.close(r_fd)

            # Read all three counts in one MVCC snapshot so an in-flight COMMIT cannot tear them.
            with db.connect(self.admin_dsn) as conn:
                press_cnt, ride_cnt, st_in, st_home = conn.one(
                    "SELECT "
                    "(SELECT count(*) FROM app.press WHERE id = $1), "
                    "(SELECT count(*) FROM app.usual_ride WHERE press_id = $1), "
                    "(SELECT state FROM app.weekday_state WHERE period_id='term-2027-1' AND weekday='fri' AND way='in'), "
                    "(SELECT state FROM app.weekday_state WHERE period_id='term-2027-1' AND weekday='fri' AND way='home')",
                    [pid],
                )
                states = {"in": st_in, "home": st_home}
            if press_cnt == 0:
                self.assertEqual(ride_cnt, 0)
                self.assertEqual(states, {"in": "draft", "home": "draft"})
            else:
                self.assertEqual(press_cnt, 1)
                self.assertGreater(ride_cnt, 0)
                self.assertEqual(states, {"in": "usual", "home": "usual"})

            # Next press from another device must not wait > 2s for lock
            t0 = time.perf_counter()
            _, nxt = self.svc.request(
                "pc",
                "POST",
                "/api/press",
                _make_press(f"after_{pt}", "child_absent", {"child": "c01", "date": "2027-02-12", "who_said": "mother"}, was="none", pressed_at="2027-02-12T12:02:00+09:00"),
            )
            elapsed = time.perf_counter() - t0
            self.assertEqual(nxt["result"], "done")
            self.assertLessEqual(elapsed, 2.0, f"lock wait {elapsed:.3f}s after {pt}")

    # ---- B13: Table test (200 cells, fixed seed) ----

    def test_13_table_test_200_cells_match_fake(self) -> None:
        h30_unsupported_events = {
            "person_not_called",
            "person_may_call",
            "person_bar",
            "person_allow",
            "same_child",
            "child_joined",
            "child_new",
            "place_new",
            "undo_person_not_called",
            "undo_person_may_call",
            "undo_person_bar",
            "undo_person_allow",
            "undo_same_child",
            "undo_child_joined",
        }
        events = [
            ev
            for ev in tt._build_events()
            if ev.name not in h30_unsupported_events
            and (not ev.is_undo or ev.base_name not in h30_unsupported_events)
        ]
        # Filter to events whose underlying actions are all in H30
        cells = []
        for ev in events:
            for st in tt.STATES:
                for place in tt.PLACES:
                    if tt._impossibility_reason(ev, st, place) is None:
                        cells.append((ev, place, st))
        rng = random.Random(20270208)
        sample = rng.sample(cells, 200)

        def _run_cell(svc_cls, ev, place: str, st: str) -> set[str] | None:
            with mock.patch.object(tt, "Service", svc_cls):
                tr, ctx = tt._setup_tracker(ev, st)
                try:
                    ev_time = tt._ts(tt.PLACE_TIMES[place])
                    tr.set_time(tt._iso(ev_time))
                    if ev.is_undo:
                        base_pid, base_ans, _ = tt._fire_event(tr, ev.base_name, ctx)
                        if base_ans.get("result") != "done" or not base_ans.get("undo"):
                            return None
                        tr.set_time(tt._iso(ev_time + timedelta(seconds=10)))
                        ev_ans = tr.send("undo", {"press": base_pid})
                    else:
                        _, ev_ans, _ = tt._fire_event(tr, ev.name, ctx)
                    if ev_ans.get("result") != "done":
                        return None
                    _, day = tr.svc.request(tt.DEVICE, "GET", f"/api/day/{tt.TODAY}")
                    r1 = next(r for r in day["runs"] if r["run"] == "r1")
                    return set(r1["needs"]) - tt.EXCLUDED_NEEDS
                finally:
                    tr.svc.close()

        def _store_factory(academy: dict[str, Any], now_str: str, *, open_all_actions: bool = False) -> _TableServiceAdapter:
            ad = _TableServiceAdapter(self.cluster, self.admin_dsn, self.svc_dsn)
            ad.reset(academy, now_str)
            return ad

        compared = 0
        for ev, place, st in sample:
            with self.subTest(event=ev.name, place=place, state=st):
                try:
                    needs_f = _run_cell(FakeService, ev, place, st)
                except Exception:
                    continue
                if needs_f is None:
                    continue
                needs_s = _run_cell(_store_factory, ev, place, st)
                self.assertEqual(
                    needs_s,
                    needs_f,
                    f"needs mismatch for {ev.name}/{place}/{st}: store={needs_s} fake={needs_f}",
                )
                compared += 1
        self.assertGreaterEqual(compared, 100)

    # ---- B14: Search for invented names/phones/places in EVERY non-P table ----

    def test_14_no_pii_in_any_non_p_table_after_all_actions(self) -> None:
        self._set_clock("2027-02-08T13:10:00+09:00")
        for _, body in self._sample_presses_all_21():
            self.svc.request("phone", "POST", "/api/press", copy.deepcopy(body))
        p_new_body = _make_press(
            "h56_pnew",
            "person_new",
            {"person": "p_h56", "label": "임시 보호자", "phone": "010-0000-8811", "child": "c01", "relation": "aunt", "is_contact": True, "may_call": True},
        )
        p_set_body = _make_press(
            "h56_pset",
            "person_set",
            {"person": "p_h56", "label": "바뀐 보호자", "phone": "010-0000-8822", "child": "c01", "relation": "aunt", "is_contact": True, "may_call": False},
            was={"label": "임시 보호자", "phone": "010-0000-8811", "relation": "aunt", "is_contact": True, "may_call": True},
            pressed_at="2027-02-08T13:05:00+09:00",
        )
        _, a_new = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_new_body))
        self.assertEqual(a_new["result"], "done", a_new)
        _, a_set = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_set_body))
        self.assertEqual(a_set["result"], "done", a_set)
        _, a_set_rep = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_set_body))
        self.assertEqual(a_set_rep["result"], "already", a_set_rep)
        self.svc.freeze_day("phone", "2027-02-08")

        needles: set[str] = {"임시 보호자", "010-0000-8811", "바뀐 보호자", "010-0000-8822"}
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

        with db.connect(self.admin_dsn) as conn:
            was_val = conn.one("SELECT was_val FROM app.press WHERE id = 'h56_pset'")[0]
            self.assertIsNone(was_val, f"person_set was_val not stripped: {was_val!r}")
            for tbl in NON_P_TABLES_H30:
                rows = conn.query(f"SELECT row_to_json(t)::text FROM app.{tbl} t")
                blob = "\n".join(r[0] for r in rows)
                for needle in needles:
                    self.assertNotIn(needle, blob, f"PII leaked in app.{tbl}: {needle!r}")

    def test_15_weekday_confirm_preserves_at_and_digest(self) -> None:
        self._set_clock("2027-02-08T12:45:00+09:00")
        with db.connect(self.admin_dsn) as conn:
            row = conn.one(
                "SELECT child_id, run_id, stop_id, receive_kind, receive_person_id "
                "FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND weekday = 'mon' AND way = 'home' "
                "  AND mode = 'run' AND superseded_at IS NULL "
                "ORDER BY child_id LIMIT 1"
            )
            self.assertIsNotNone(row)
            cid, run_id, stop_id, rec_kind, rec_person = row
            conn.execute(
                "UPDATE app.usual_ride SET ride_at = '15:10' "
                "WHERE period_id = 'term-2027-1' AND weekday = 'mon' AND way = 'home' "
                "  AND child_id = $1 AND superseded_at IS NULL",
                [cid],
            )
        rec_inp = {"kind": "call", "who": rec_person} if rec_kind == "call" else {"kind": rec_kind}

        # Preview with no change preserves usual at
        _, p0 = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc_at_p0",
                "weekday_confirm",
                {"period": "term-2027-1", "weekday": "mon", "ways": ["home"], "first_day": "2027-02-08", "moves": [], "preview": True, "digest": None},
            ),
        )
        self.assertEqual(p0["result"], "done", p0)
        digest0 = p0["preview"]["digest"]

        # Today-only at change shifts item into only_today and changes digest
        _, ch_at = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc_at_chg",
                "ride_set",
                {"children": [cid], "date": "2027-02-08", "way": "home", "mode": "run", "run": run_id, "stop": stop_id, "receive": rec_inp, "at": "15:25", "scope": "today"},
                was=[{"child": cid, "mode": "run", "run": run_id, "stop": stop_id, "receive": rec_inp, "at": "15:10"}],
            ),
        )
        self.assertEqual(ch_at["result"], "done", ch_at)

        _, p1 = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc_at_p1",
                "weekday_confirm",
                {"period": "term-2027-1", "weekday": "mon", "ways": ["home"], "first_day": "2027-02-08", "moves": [], "preview": True, "digest": None},
            ),
        )
        self.assertEqual(p1["result"], "done", p1)
        self.assertNotEqual(p1["preview"]["digest"], digest0)
        it1 = next(it for it in p1["preview"]["items"] if it["child"] == cid and it["way"] == "home")
        self.assertEqual(it1["part"], "only_today", it1)

        # Default confirm keeps usual's ride_at ('15:10') rather than wiping it to NULL
        _, c_keep = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc_at_keep",
                "weekday_confirm",
                {"period": "term-2027-1", "weekday": "mon", "ways": ["home"], "first_day": "2027-02-08", "moves": [], "preview": False, "digest": p1["preview"]["digest"]},
            ),
        )
        self.assertEqual(c_keep["result"], "done", c_keep)
        with db.connect(self.admin_dsn) as conn:
            got_keep = conn.one(
                "SELECT ride_at FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND weekday = 'mon' AND way = 'home' "
                "  AND child_id = $1 AND from_day = '2027-02-08' AND superseded_at IS NULL",
                [cid],
            )[0]
        self.assertEqual(got_keep, "15:10")

        # Confirming move_to='usual' promotes today's ride_at ('15:25')
        _, p2 = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc_at_p2",
                "weekday_confirm",
                {"period": "term-2027-1", "weekday": "mon", "ways": ["home"], "first_day": "2027-02-08", "moves": [{"child": cid, "way": "home", "to": "usual"}], "preview": True, "digest": None},
            ),
        )
        self.assertEqual(p2["result"], "done", p2)
        _, c_move = self.svc.request(
            "phone",
            "POST",
            "/api/press",
            _make_press(
                "wc_at_move",
                "weekday_confirm",
                {"period": "term-2027-1", "weekday": "mon", "ways": ["home"], "first_day": "2027-02-08", "moves": [{"child": cid, "way": "home", "to": "usual"}], "preview": False, "digest": p2["preview"]["digest"]},
            ),
        )
        self.assertEqual(c_move["result"], "done", c_move)
        with db.connect(self.admin_dsn) as conn:
            got_hist = conn.one(
                "SELECT ride_at FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND weekday = 'mon' AND way = 'home' "
                "  AND child_id = $1 AND to_day = '2027-02-07' AND superseded_at IS NULL",
                [cid],
            )[0]
            got_move = conn.one(
                "SELECT ride_at FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND weekday = 'mon' AND way = 'home' "
                "  AND child_id = $1 AND from_day = '2027-02-08' AND superseded_at IS NULL",
                [cid],
            )[0]
        self.assertEqual(got_hist, "15:10")
        self.assertEqual(got_move, "15:25")

    def test_16_choice_set_mine_replays_already_undone_undo(self) -> None:
        self._set_clock("2027-02-08T12:45:00+09:00")
        with db.connect(self.admin_dsn) as conn:
            row = conn.one(
                "SELECT child_id, run_id, stop_id, receive_kind, receive_person_id "
                "FROM app.usual_ride "
                "WHERE period_id = 'term-2027-1' AND weekday = 'mon' AND way = 'home' "
                "  AND mode = 'run' AND stop_id IS NOT NULL AND receive_kind = 'call' "
                "  AND superseded_at IS NULL "
                "ORDER BY child_id LIMIT 1"
            )
            self.assertIsNotNone(row)
            cid, run_id, stop_id, _, rec_person = row
            alt_stop = conn.one("SELECT id FROM app.place WHERE id <> $1 ORDER BY id LIMIT 1", [stop_id])[0]
        self.assertIsNotNone(alt_stop)

        def _reset() -> None:
            load_academy(self.admin_dsn, self.academy, clear=True)
            self.cluster.set_actions_open(SHUT_ACTIONS, True)
            self._set_clock("2027-02-08T12:10:00+09:00")
            self.svc.close()
            self.svc = StoreService(self.svc_dsn, schema=self.schema, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))

        # 1) child_absent / presence
        _reset()
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("au_p1", "child_absent", {"child": cid, "date": "2027-02-08"}, was="none", pressed_at="2027-02-08T12:00:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("au_p2", "child_back", {"child": cid, "date": "2027-02-08"}, was="absent", pressed_at="2027-02-08T12:01:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("phone", "POST", "/api/press", _make_press("au_p3", "undo", {"press": "au_p1"}, line=False, was=None, pressed_at="2027-02-08T12:02:00+09:00"))[1]["result"], "choose")
        self.assertEqual(self.svc.request("phone", "POST", "/api/press", _make_press("au_p4", "undo", {"press": "au_p2"}, line=False, was=None, pressed_at="2027-02-08T12:03:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("au_p5", "undo", {"press": "au_p1"}, line=True, was=None, pressed_at="2027-02-08T12:04:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("au_p6", "child_absent", {"child": cid, "date": "2027-02-08"}, was="none", pressed_at="2027-02-08T12:05:00+09:00"))[1]["result"], "done")
        dp = self.svc.request("pc", "GET", "/api/day/2027-02-08")[1]
        qp = next(c for c in dp["choices"] if c["press"] == "au_p3" and c["child"] == cid)
        self.assertEqual((qp["mine"], qp["current"]), ("none", "absent"))
        ap = self.svc.request("pc", "POST", "/api/press", _make_press("au_p7", "choice_set", {"press": "au_p3", "child": cid, "aspect": "presence", "pick": "mine"}, was=qp["current"], pressed_at="2027-02-08T12:06:00+09:00"))[1]
        self.assertEqual(ap["result"], "done", ap)
        dp_after = self.svc.request("pc", "GET", "/api/day/2027-02-08")[1]
        self.assertIn(cid, {e["child"] for r in dp_after["runs"] if r["run"] == run_id for e in r["entries"]})

        # 2) receiver_set / receiver
        _reset()
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("rv_p1", "receiver_set", {"child": cid, "date": "2027-02-08", "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, was={"kind": "call", "who": rec_person}, pressed_at="2027-02-08T12:00:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("rv_p2", "receiver_set", {"child": cid, "date": "2027-02-08", "way": "home", "receive": {"kind": "not_known"}, "scope": "today"}, was={"kind": "alone"}, pressed_at="2027-02-08T12:01:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("phone", "POST", "/api/press", _make_press("rv_p3", "undo", {"press": "rv_p1"}, line=False, was=None, pressed_at="2027-02-08T12:02:00+09:00"))[1]["result"], "choose")
        self.assertEqual(self.svc.request("phone", "POST", "/api/press", _make_press("rv_p4", "undo", {"press": "rv_p2"}, line=False, was=None, pressed_at="2027-02-08T12:03:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("rv_p5", "undo", {"press": "rv_p1"}, line=True, was=None, pressed_at="2027-02-08T12:04:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("rv_p6", "receiver_set", {"child": cid, "date": "2027-02-08", "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, was={"kind": "call", "who": rec_person}, pressed_at="2027-02-08T12:05:00+09:00"))[1]["result"], "done")
        dr = self.svc.request("pc", "GET", "/api/day/2027-02-08")[1]
        qr = next(c for c in dr["choices"] if c["press"] == "rv_p3" and c["child"] == cid)
        self.assertEqual((qr["mine"]["kind"], qr["current"]["kind"]), ("call", "alone"))
        ar = self.svc.request("pc", "POST", "/api/press", _make_press("rv_p7", "choice_set", {"press": "rv_p3", "child": cid, "aspect": "receiver", "pick": "mine"}, was=qr["current"], pressed_at="2027-02-08T12:06:00+09:00"))[1]
        self.assertEqual(ar["result"], "done", ar)
        dr_after = self.svc.request("pc", "GET", "/api/day/2027-02-08")[1]
        ch_r = next(c for c in dr_after["children"] if c["child"] == cid)
        self.assertEqual(ch_r["receive"]["kind"], "call", ch_r)
        self.assertEqual(ch_r["receive"]["who"]["id"], rec_person, ch_r)

        # 3) stop_set / stop
        _reset()
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("st_p1", "stop_set", {"child": cid, "date": "2027-02-08", "way": "home", "stop": alt_stop, "scope": "today"}, was=stop_id, pressed_at="2027-02-08T12:00:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("st_p2", "stop_set", {"child": cid, "date": "2027-02-08", "way": "home", "stop": None, "scope": "today"}, was=alt_stop, pressed_at="2027-02-08T12:01:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("phone", "POST", "/api/press", _make_press("st_p3", "undo", {"press": "st_p1"}, line=False, was=None, pressed_at="2027-02-08T12:02:00+09:00"))[1]["result"], "choose")
        self.assertEqual(self.svc.request("phone", "POST", "/api/press", _make_press("st_p4", "undo", {"press": "st_p2"}, line=False, was=None, pressed_at="2027-02-08T12:03:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("st_p5", "undo", {"press": "st_p1"}, line=True, was=None, pressed_at="2027-02-08T12:04:00+09:00"))[1]["result"], "done")
        self.assertEqual(self.svc.request("pc", "POST", "/api/press", _make_press("st_p6", "stop_set", {"child": cid, "date": "2027-02-08", "way": "home", "stop": alt_stop, "scope": "today"}, was=stop_id, pressed_at="2027-02-08T12:05:00+09:00"))[1]["result"], "done")
        ds = self.svc.request("pc", "GET", "/api/day/2027-02-08")[1]
        qs = next(c for c in ds["choices"] if c["press"] == "st_p3" and c["child"] == cid)
        self.assertEqual((qs["mine"], qs["current"]), (stop_id, alt_stop))
        as_ = self.svc.request("pc", "POST", "/api/press", _make_press("st_p7", "choice_set", {"press": "st_p3", "child": cid, "aspect": "stop", "pick": "mine"}, was=qs["current"], pressed_at="2027-02-08T12:06:00+09:00"))[1]
        self.assertEqual(as_["result"], "done", as_)
        ds_after = self.svc.request("pc", "GET", "/api/day/2027-02-08")[1]
        ch_s = next(c for c in ds_after["children"] if c["child"] == cid)
        self.assertEqual(ch_s["stop"]["id"], stop_id, ch_s)

    def test_17_shut_actions_closed_by_default(self) -> None:
        self.cluster.set_actions_open(SHUT_ACTIONS, False)
        self._set_clock("2027-02-08T12:00:00+09:00")
        closed_svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            st, ans = closed_svc.request(
                "pc",
                "POST",
                "/api/press",
                _make_press("shut_p1", "period_close", {"period": "term-2027-1", "to": "2027-06-30"}),
            )
            self.assertEqual((st, ans["result"], ans["code"]), (200, "refused", "not_open"))
        finally:
            closed_svc.close()

    # ---- B15: Reads GET /api/usual/..., /api/periods, /api/enrolments, /api/keep ----

    def test_15_reads_match_fake_service(self) -> None:
        self._set_clock("2027-02-08T12:00:00+09:00")
        fake = FakeService(copy.deepcopy(self.academy), "2027-02-08T12:00:00+09:00", schema=self.schema)
        try:
            for path in (
                "/api/usual/term-2027-1/mon",
                "/api/periods",
                "/api/enrolments",
                "/api/keep",
            ):
                with self.subTest(path=path):
                    sf, af = fake.request("phone", "GET", path)
                    ss, as_ = self.svc.request("phone", "GET", path)
                    self.assertEqual(ss, sf)
                    if path == "/api/keep":
                        af = copy.deepcopy(af)
                        as_ = copy.deepcopy(as_)
                        af["days"] = [_strip_volatile(d) for d in af["days"]]
                        as_["days"] = [_strip_volatile(d) for d in as_["days"]]
                        af["usual"] = [
                            {**u, "rides": sorted(u["rides"], key=lambda r: json.dumps(r, sort_keys=True))}
                            for u in af["usual"]
                        ]
                        as_["usual"] = [
                            {**u, "rides": sorted(u["rides"], key=lambda r: json.dumps(r, sort_keys=True))}
                            for u in as_["usual"]
                        ]
                    elif path.startswith("/api/usual/"):
                        af = copy.deepcopy(af)
                        as_ = copy.deepcopy(as_)
                        af["rides"] = sorted(af["rides"], key=lambda r: json.dumps(r, sort_keys=True))
                        as_["rides"] = sorted(as_["rides"], key=lambda r: json.dumps(r, sort_keys=True))
                    self.assertEqual(_strip_volatile(as_), _strip_volatile(af))
        finally:
            fake.close()

    def test_18_short_name_set_was_private_and_delete_child(self) -> None:
        self._set_clock("2027-02-08T12:15:00+09:00")
        word_a = "별명단어A_지움"
        word_obj_a = "객체옛단어A_지움"
        set_body = _make_press(
            "sn_h30_set",
            "short_name_set",
            {"short_name": "sn_h30_del", "word": word_a, "child": "c01"},
            was=None,
            pressed_at="2027-02-08T12:10:00+09:00",
        )
        move_body = _make_press(
            "sn_h30_move",
            "short_name_set",
            {"short_name": "sn_h30_del", "word": word_a, "child": "c02"},
            was="c01",
            pressed_at="2027-02-08T12:11:00+09:00",
        )
        _, a_set = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(set_body))
        self.assertEqual(a_set["result"], "done", a_set)
        _, a_move = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(move_body))
        self.assertEqual(a_move["result"], "done", a_move)

        with db.connect(self.admin_dsn) as conn:
            self.assertTrue(conn.one("SELECT app._has_personal_was('short_name_set')")[0])
            set_was_val = conn.one("SELECT was_val FROM app.press WHERE id = 'sn_h30_set'")[0]
            move_was_val = conn.one("SELECT was_val FROM app.press WHERE id = 'sn_h30_move'")[0]
            self.assertIsNone(set_was_val, f"short_name_set initial was_val not NULL: {set_was_val!r}")
            self.assertIsNone(move_was_val, f"short_name_set change was_val not NULL: {move_was_val!r}")
            move_was_priv = conn.one(
                "SELECT payload->'was_private' FROM app.press_private WHERE press_id = 'sn_h30_move'"
            )[0]
            self.assertEqual(move_was_priv, "c01")

        # Identical replay of short_name_set change returns already.
        _, a_move_rep = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(move_body))
        self.assertEqual(a_move_rep["result"], "already", a_move_rep)

        # Also cover object-shaped was_private ({"child": "c01", "word": ...}) stored by direct callers.
        with db.connect(self.admin_dsn) as conn:
            stripped = conn.one(
                "SELECT app._strip_personal_was('short_name_set', $1::jsonb)",
                [json.dumps({"child": "c01", "word": word_obj_a}, ensure_ascii=False)],
            )[0]
            self.assertIsNone(stripped)
            extracted = conn.one(
                "SELECT app._extract_personal_was('short_name_set', $1::jsonb)",
                [json.dumps({"child": "c01", "word": word_obj_a}, ensure_ascii=False)],
            )[0]
            self.assertEqual(extracted, {"was_private": {"child": "c01", "word": word_obj_a}})
            with conn.tx():
                conn.execute(
                    "INSERT INTO app.press(id, action, input_ids, was_val, pressed_at, effective_at, received_at, result, answer, meta) "
                    "VALUES ('sn_h30_move_obj', 'short_name_set', $1::jsonb, NULL, now(), now(), now(), 'done', $2::jsonb, $3::jsonb)",
                    [
                        json.dumps({"short_name": "sn_h30_del", "child": "c02"}),
                        json.dumps({"press": "sn_h30_move_obj", "result": "done", "scope": "from_date", "day": 1, "runs": [], "undo": False}),
                        json.dumps({"child": "c02", "short_name": "sn_h30_del"}),
                    ],
                )
                conn.execute(
                    "INSERT INTO app.press_private(press_id, payload, salt, content_hash) "
                    "VALUES ('sn_h30_move_obj', $1::jsonb, decode('00', 'hex'), decode('00', 'hex'))",
                    [json.dumps({"word": word_obj_a, "was_private": {"child": "c01", "word": word_obj_a}}, ensure_ascii=False)],
                )
                conn.execute("SELECT app._delete_child_data('c01', now())")

            left_priv = conn.one(
                "SELECT count(*) FROM app.press_private WHERE press_id IN ('sn_h30_set', 'sn_h30_move', 'sn_h30_move_obj')"
            )[0]
            self.assertEqual(left_priv, 0, f"expected 0 press_private rows left after deleting c01, got {left_priv}")

            press_blob = "\n".join(r[0] for r in conn.query("SELECT row_to_json(t)::text FROM app.press t"))
            priv_blob = "\n".join(r[0] for r in conn.query("SELECT row_to_json(t)::text FROM app.press_private t"))
            for needle in (word_a, word_obj_a):
                self.assertNotIn(needle, press_blob, f"leaked {needle!r} in app.press")
                self.assertNotIn(needle, priv_blob, f"leaked {needle!r} in app.press_private")

    def test_19_first_load_refuses_non_empty_and_no_clear(self) -> None:
        import inspect
        from studio import first_load

        self.assertNotIn("clear", inspect.signature(first_load.load_data).parameters)
        self.assertFalse(hasattr(first_load, "_truncate_all"))
        self.assertFalse(hasattr(first_load, "ALL_TRUNCATE_TABLES"))

        with db.connect(self.admin_dsn) as conn:
            before_children = [r[0] for r in conn.query("SELECT id FROM app.child ORDER BY id")]
            before_guardians = conn.one("SELECT count(*) FROM app.guardian")[0]
            before_places = conn.one("SELECT count(*) FROM app.place")[0]
        self.assertGreater(len(before_children), 0)

        with self.assertRaises(first_load.FirstLoadError) as ctx:
            first_load.load_data(
                self.admin_dsn,
                self.academy,
                force_draft=False,
                record_manifest=False,
                skip_check=True,
            )
        self.assertEqual(ctx.exception.code, "database_not_empty")

        with db.connect(self.admin_dsn) as conn:
            after_children = [r[0] for r in conn.query("SELECT id FROM app.child ORDER BY id")]
            after_guardians = conn.one("SELECT count(*) FROM app.guardian")[0]
            after_places = conn.one("SELECT count(*) FROM app.place")[0]
        self.assertEqual(after_children, before_children)
        self.assertEqual(after_guardians, before_guardians)
        self.assertEqual(after_places, before_places)


if __name__ == "__main__":
    unittest.main()
