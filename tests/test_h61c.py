"""H61c proof tests: weekday_confirm undo fields (point 5) and _read_day_rows_opt barrier."""

from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timedelta
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.fake.service import Service as FakeService
from studio.rules import parse_ts
from studio.service import StoreService
from studio.store import compute_day_from_snapshot
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster
from tests.test_table import EXCLUDED_NEEDS, _make_academy
from tests.test_weeks_at_random import (
    MONDAYS,
    WEEKDAY,
    _make_tracker,
    _make_weeks_academy,
    _ts,
)

MON0 = "2027-01-04"
MON1 = "2027-01-11"
MON2 = "2027-01-18"
MON4 = "2027-02-01"
MON5 = "2027-02-08"
MON6 = "2027-02-15"
MON8 = "2027-03-01"


def _h61c_academy(*, mon_state: str = "usual", include_k_dup: bool = False) -> dict[str, Any]:
    a = _make_academy(mon_state=mon_state, include_k_dup_on_r1=include_k_dup)
    a["vehicles"] = [
        {"van": "va", "number": "01가0001", "seats": 10},
        {"van": "vb", "number": "01가0002", "seats": 10},
    ]
    a["runs"] = [
        {"period": "p1", "weekday": "mon", "run": "r_in", "van": "va", "way": "in", "leaves": "14:00", "ends": "14:20", "from": "2027-01-01", "to": None},
        {"period": "p1", "weekday": "mon", "run": "r1", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-01-01", "to": None},
        {"period": "p1", "weekday": "mon", "run": "r2", "van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "from": "2027-01-01", "to": None},
    ]
    return a


def _ents(r: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in r["entries"]:
        rec: dict[str, Any] = {"kind": e["receive"]["kind"]}
        if rec["kind"] == "call":
            rec["who"] = e["receive"]["who"]["id"]
        item: dict[str, Any] = {
            "child": e["child"],
            "run": r["run"],
            "stop": e["stop"]["id"] if e["stop"] else None,
            "receive": rec,
        }
        if e.get("at") is not None:
            item["at"] = e["at"]
        out.append(item)
    return out


class WeekdayConfirmUndoTests(unittest.TestCase):
    """Open point 1: weekday_confirm all_day_changes must carry press_action and undo_of (point 5)."""

    cluster: Cluster
    admin_dsn: str
    svc_dsn: str
    schema: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def _for_both(self, check: Any) -> None:
        acad = _h61c_academy(mon_state="draft")
        fake = FakeService(copy.deepcopy(acad), f"{MON4}T09:00:00+09:00", schema=self.schema)
        with self.subTest(service="fake"):
            check(fake, fake.at)

        load_academy(self.admin_dsn, copy.deepcopy(acad), clear=True)
        self.cluster.set_clock(f"{MON4}T09:00:00+09:00")
        real = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            with self.subTest(service="real"):
                check(real, self.cluster.set_clock)
        finally:
            real.close()

    def _press(self, svc: Any, set_clock: Any, pid: str, action: str, inp: dict[str, Any], ts: str, *, was: Any = None) -> dict[str, Any]:
        set_clock(ts)
        st, ans = svc.request(
            "dev_ph",
            "POST",
            "/api/press",
            {
                "press": pid,
                "action": action,
                "input": inp,
                "saw": {"gen": 1, "day": 0},
                "was": was,
                "proposal": None,
                "line": True,
                "pressed_at": ts,
                "clock_off": 0,
            },
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (pid, st, ans))
        return ans

    def test_undo_today_stop_then_from_date_stop_preview_and_result(self) -> None:
        def _check(svc: Any, set_clock: Any) -> None:
            self._press(svc, set_clock, "p1", "stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "today", "date": MON4}, f"{MON4}T10:00:00+09:00", was="st1")
            self._press(svc, set_clock, "p2", "undo", {"press": "p1"}, f"{MON4}T10:05:00+09:00")
            self._press(svc, set_clock, "p3", "stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "from_date", "date": MON4, "weekdays": ["mon"]}, f"{MON4}T10:10:00+09:00", was="st1")
            prev = self._press(svc, set_clock, "p4", "weekday_confirm", {"period": "p1", "weekday": "mon", "ways": ["home"], "first_day": MON4, "moves": [], "preview": True, "digest": None}, f"{MON4}T10:15:00+09:00")
            k1_prev = next(it for it in prev["preview"]["items"] if it["child"] == "k1" and it["way"] == "home")
            self.assertEqual(k1_prev["part"], "rest", k1_prev)
            self.assertEqual(k1_prev["usual"]["stop"], "st2", k1_prev)
            self.assertEqual(k1_prev["today"]["stop"], "st2", k1_prev)
            self._press(svc, set_clock, "p5", "weekday_confirm", {"period": "p1", "weekday": "mon", "ways": ["home"], "first_day": MON4, "moves": [], "preview": False, "digest": prev["preview"]["digest"]}, f"{MON4}T10:16:00+09:00")
            st, d = svc.request("dev_ph", "GET", f"/api/day/{MON5}")
            self.assertEqual(st, 200)
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            k1 = next(e for e in r1["entries"] if e["child"] == "k1")
            self.assertEqual(k1["stop"]["id"], "st2")

        self._for_both(_check)

    def test_undo_today_receiver_then_from_date_alone_preview_and_result(self) -> None:
        def _check(svc: Any, set_clock: Any) -> None:
            self._press(svc, set_clock, "p1", "receiver_set", {"child": "k1", "way": "home", "receive": {"kind": "not_known"}, "scope": "today", "date": MON4}, f"{MON4}T10:00:00+09:00", was={"kind": "call", "who": "g1"})
            self._press(svc, set_clock, "p2", "undo", {"press": "p1"}, f"{MON4}T10:05:00+09:00")
            self._press(svc, set_clock, "p3", "receiver_set", {"child": "k1", "way": "home", "receive": {"kind": "alone"}, "scope": "from_date", "date": MON4, "weekdays": ["mon"]}, f"{MON4}T10:10:00+09:00", was={"kind": "call", "who": "g1"})
            prev = self._press(svc, set_clock, "p4", "weekday_confirm", {"period": "p1", "weekday": "mon", "ways": ["home"], "first_day": MON4, "moves": [], "preview": True, "digest": None}, f"{MON4}T10:15:00+09:00")
            k1_prev = next(it for it in prev["preview"]["items"] if it["child"] == "k1" and it["way"] == "home")
            self.assertEqual(k1_prev["part"], "rest", k1_prev)
            self.assertEqual(k1_prev["usual"]["receive"]["kind"], "alone", k1_prev)
            self.assertEqual(k1_prev["today"]["receive"]["kind"], "alone", k1_prev)
            self._press(svc, set_clock, "p5", "weekday_confirm", {"period": "p1", "weekday": "mon", "ways": ["home"], "first_day": MON4, "moves": [], "preview": False, "digest": prev["preview"]["digest"]}, f"{MON4}T10:16:00+09:00")
            st, d = svc.request("dev_ph", "GET", f"/api/day/{MON5}")
            self.assertEqual(st, 200)
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            k1 = next(e for e in r1["entries"] if e["child"] == "k1")
            self.assertEqual(k1["receive"]["kind"], "alone")

        self._for_both(_check)

    def test_undo_today_ride_for_child_without_usual_leaves_no_new_correction(self) -> None:
        acad = _h61c_academy(mon_state="draft")
        acad["children"].append({"child": "k3", "label": "하늘", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False})
        acad["enrolments"].append({
            "enrolment": "en3", "child": "k3", "subject": "music", "joined": MON4,
            "left": None, "leave_reason": None,
            "terms": [{"from": MON4, "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
        })

        def _check(svc: Any, set_clock: Any) -> None:
            self._press(svc, set_clock, "p1", "ride_set", {"children": ["k3"], "way": "home", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "alone"}, "scope": "today", "date": MON4}, f"{MON4}T10:00:00+09:00", was=[{"child": "k3", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
            self._press(svc, set_clock, "p2", "undo", {"press": "p1"}, f"{MON4}T10:05:00+09:00")
            prev = self._press(svc, set_clock, "p3", "weekday_confirm", {"period": "p1", "weekday": "mon", "ways": ["home"], "first_day": MON4, "moves": [], "preview": True, "digest": None}, f"{MON4}T10:15:00+09:00")
            k3_prev = [it for it in prev["preview"]["items"] if it["child"] == "k3" and it["way"] == "home"]
            self.assertEqual(len(k3_prev), 1, k3_prev)
            self.assertEqual(k3_prev[0]["part"], "not_known", k3_prev[0])
            self.assertIsNone(k3_prev[0]["today"], k3_prev[0])
            self._press(svc, set_clock, "p4", "weekday_confirm", {"period": "p1", "weekday": "mon", "ways": ["home"], "first_day": MON4, "moves": [], "preview": False, "digest": prev["preview"]["digest"]}, f"{MON4}T10:16:00+09:00")
            st, d = svc.request("dev_ph", "GET", f"/api/day/{MON5}")
            self.assertEqual(st, 200)
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            self.assertNotIn("k3", {e["child"] for e in r1["entries"]})

        fake = FakeService(copy.deepcopy(acad), f"{MON4}T09:00:00+09:00", schema=self.schema)
        with self.subTest(service="fake"):
            _check(fake, fake.at)

        load_academy(self.admin_dsn, copy.deepcopy(acad), clear=True)
        self.cluster.set_clock(f"{MON4}T09:00:00+09:00")
        real = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            with self.subTest(service="real"):
                _check(real, self.cluster.set_clock)
        finally:
            real.close()


class ReadDayRowsBarrierTests(unittest.TestCase):
    """Open point 2: app._read_day_rows_opt barrier must match reading every earlier issue."""

    cluster: Cluster
    admin_dsn: str
    svc_dsn: str
    schema: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def _press(self, svc: StoreService, pid: str, action: str, inp: dict[str, Any], ts: str, *, was: Any = None) -> dict[str, Any]:
        self.cluster.set_clock(ts)
        st, ans = svc.request(
            "dev_ph",
            "POST",
            "/api/press",
            {
                "press": pid,
                "action": action,
                "input": inp,
                "saw": {"gen": 1, "day": 0},
                "was": was,
                "proposal": None,
                "line": True,
                "pressed_at": ts,
                "clock_off": 0,
            },
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (pid, st, ans))
        return ans

    def _day_run(self, svc: StoreService, date_str: str, run_id: str) -> dict[str, Any]:
        st, d = svc.request("dev_ph", "GET", f"/api/day/{date_str}")
        self.assertEqual(st, 200, d)
        return next(r for r in d["runs"] if r["run"] == run_id)

    def _assert_barrier_matches_full(self, day_str: str, now_ts: str) -> None:
        self.cluster.set_clock(now_ts)
        now_dt = parse_ts(now_ts)
        with db.connect(self.admin_dsn) as conn:
            opt_raw = conn.query("SELECT app._read_day_rows_opt($1::date, false)::text", [day_str])[0][0]
            opt_snap = json.loads(opt_raw)
            full_issues_raw = conn.query(
                """
                SELECT COALESCE(jsonb_agg(app._issue_to_json(li.seq, $1::date) ORDER BY li.seq), '[]'::jsonb)::text
                  FROM app.list_issue li
                 WHERE li.day <= $1::date
                   AND ((($1::date - li.day) % 7) = 0)
                   AND EXISTS (
                     SELECT 1 FROM app.period_span ps
                      WHERE ps.period_id = (
                        SELECT ps2.period_id FROM app.period_span ps2
                         WHERE ps2.from_day <= $1::date AND (ps2.to_day IS NULL OR ps2.to_day >= $1::date)
                         LIMIT 1
                      )
                        AND ps.from_day <= li.day
                        AND (ps.to_day IS NULL OR ps.to_day >= li.day)
                   )
                """,
                [day_str],
            )[0][0]
            full_snap = copy.deepcopy(opt_snap)
            full_snap["issues"] = json.loads(full_issues_raw)

        opt_day = compute_day_from_snapshot(opt_snap, now_dt)
        full_day = compute_day_from_snapshot(full_snap, now_dt)

        def _proj(d: dict[str, Any]) -> list[dict[str, Any]]:
            return [
                {
                    "run": r["run"],
                    "van": r["van"],
                    "leaves": r["leaves"],
                    "cancelled": r["cancelled"],
                    "has": r["has"],
                    "told": r["told"],
                    "needs": sorted(set(r["needs"]) - EXCLUDED_NEEDS),
                }
                for r in d["runs"]
            ]

        self.assertEqual(_proj(opt_day), _proj(full_day), f"barrier != full read on {day_str} at {now_ts}")

    def test_gap_above_28_days_with_and_without_barrier(self) -> None:
        load_academy(self.admin_dsn, _h61c_academy(), clear=True)
        svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            r1 = self._day_run(svc, MON0, "r1")
            # Tell on MON0 (42 days before MON6, 56 days before MON8).
            self._press(svc, "g1", "list_given", {"date": MON0, "runs": [{"run": "r1", "van": r1["van"], "leaves": r1["leaves"]}], "entries": _ents(r1), "without_text": True}, f"{MON0}T12:00:00+09:00")
            self._assert_barrier_matches_full(MON6, f"{MON6}T12:00:00+09:00")
            self._assert_barrier_matches_full(MON8, f"{MON8}T12:00:00+09:00")
            # Now put a barrier on MON6 (only k2 shown? no, usual k1+k2) and read on MON8.
            self._press(svc, "s1", "stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "from_date", "date": MON6, "weekdays": ["mon"]}, f"{MON6}T10:00:00+09:00", was="st1")
            r1b = self._day_run(svc, MON6, "r1")
            self._press(svc, "g2", "list_given", {"date": MON6, "runs": [{"run": "r1", "van": r1b["van"], "leaves": r1b["leaves"]}], "entries": _ents(r1b), "without_text": True}, f"{MON6}T12:05:00+09:00")
            self._assert_barrier_matches_full(MON8, f"{MON8}T12:00:00+09:00")
            r1_m8 = self._day_run(svc, MON8, "r1")
            k1_m8 = next(e for e in r1_m8["has"]["entries"] if e["child"] == "k1")
            self.assertEqual(k1_m8["stop"]["id"], "st2")
        finally:
            svc.close()

    def test_same_child_across_barrier_and_gap(self) -> None:
        load_academy(self.admin_dsn, _h61c_academy(include_k_dup=True), clear=True)
        svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            r1 = self._day_run(svc, MON0, "r1")
            self._press(svc, "sc1", "list_given", {"date": MON0, "runs": [{"run": "r1", "van": r1["van"], "leaves": r1["leaves"]}], "entries": _ents(r1), "without_text": True}, f"{MON0}T12:00:00+09:00")
            # On MON6 (42 days later): k_dup absent, give r1 -> keep=['k_dup'] so NOT a barrier!
            self._press(svc, "sc2", "child_absent", {"child": "k_dup", "date": MON6}, f"{MON6}T11:00:00+09:00", was="none")
            r1b = self._day_run(svc, MON6, "r1")
            self._press(svc, "sc3", "list_given", {"date": MON6, "runs": [{"run": "r1", "van": r1b["van"], "leaves": r1b["leaves"]}], "entries": _ents(r1b), "without_text": True}, f"{MON6}T12:00:00+09:00")
            self._assert_barrier_matches_full(MON8, f"{MON8}T12:00:00+09:00")
            # Merge k_dup into k1 and recheck.
            self._press(svc, "sc4", "same_child", {"keep": "k1", "merge": "k_dup", "decided": True}, f"{MON8}T09:00:00+09:00")
            self._assert_barrier_matches_full(MON8, f"{MON8}T12:00:00+09:00")
            # Give a complete barrier after same_child and check one week later.
            mon9 = "2027-03-08"
            r1c = self._day_run(svc, MON8, "r1")
            self._press(svc, "sc5", "list_given", {"date": MON8, "runs": [{"run": "r1", "van": r1c["van"], "leaves": r1c["leaves"]}], "entries": _ents(r1c), "without_text": True}, f"{MON8}T12:05:00+09:00")
            self._assert_barrier_matches_full(mon9, f"{mon9}T12:00:00+09:00")
        finally:
            svc.close()

    def test_withdrawn_and_undone_presses_do_not_hide_older_telling(self) -> None:
        load_academy(self.admin_dsn, _h61c_academy(), clear=True)
        svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            r1 = self._day_run(svc, MON0, "r1")
            # Real telling on MON0 (more than 28 days before MON6).
            self._press(svc, "w1", "list_given", {"date": MON0, "runs": [{"run": "r1", "van": r1["van"], "leaves": r1["leaves"]}], "entries": _ents(r1), "without_text": True}, f"{MON0}T12:00:00+09:00")
            # Change usual on MON4, hand and withdraw a list on MON4 (must not act as barrier).
            self._press(svc, "w2", "stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "from_date", "date": MON4, "weekdays": ["mon"]}, f"{MON4}T10:00:00+09:00", was="st1")
            r1b = self._day_run(svc, MON4, "r1")
            self._press(svc, "w3", "list_handed", {"issue": "wi_wd", "date": MON4, "runs": [{"run": "r1", "van": r1b["van"], "leaves": r1b["leaves"]}], "entries": _ents(r1b), "text": "wd"}, f"{MON4}T11:00:00+09:00")
            self._press(svc, "w4", "list_withdrawn", {"issues": ["wi_wd"]}, f"{MON4}T11:05:00+09:00")
            # Textless list_given on MON4, then UNDONE (must not act as barrier).
            self._press(svc, "w5", "list_given", {"date": MON4, "runs": [{"run": "r1", "van": r1b["van"], "leaves": r1b["leaves"]}], "entries": _ents(r1b), "without_text": True}, f"{MON4}T11:10:00+09:00")
            self._press(svc, "w6", "undo", {"press": "w5"}, f"{MON4}T11:15:00+09:00")
            # Handed list on MON4, given then undone (must not act as barrier).
            self._press(svc, "w7", "list_handed", {"issue": "wi_ug", "date": MON4, "runs": [{"run": "r1", "van": r1b["van"], "leaves": r1b["leaves"]}], "entries": _ents(r1b), "text": "ug"}, f"{MON4}T11:20:00+09:00")
            self._press(svc, "w8", "list_given", {"issues": ["wi_ug"]}, f"{MON4}T11:25:00+09:00")
            self._press(svc, "w9", "undo", {"press": "w8"}, f"{MON4}T11:30:00+09:00")
            # driver_knows on MON4 (van-specific, NOT given -> must not act as barrier for another van!).
            self._press(svc, "w10", "driver_knows", {"date": MON4, "runs": [{"run": "r1", "van": "va", "leaves": r1b["leaves"]}], "entries": _ents(r1b), "how": "i_called"}, f"{MON4}T11:35:00+09:00")
            self._press(svc, "w11", "run_set", {"run": "r1", "kind": "time_today", "date": MON6, "van": "vb", "way": "home", "leaves": r1b["leaves"], "ends": "16:10"}, f"{MON6}T09:00:00+09:00", was={"van": "va", "way": "home", "leaves": r1b["leaves"], "ends": "16:10", "cancelled": False})
            # Check barrier == full read on MON6 (on van vb!) and on MON8 (back on va!).
            self._assert_barrier_matches_full(MON6, f"{MON6}T12:00:00+09:00")
            self._assert_barrier_matches_full(MON8, f"{MON8}T12:00:00+09:00")
            r1_m6 = self._day_run(svc, MON6, "r1")
            self.assertEqual(r1_m6["has"]["from_date"], MON0)
            self.assertEqual(r1_m6["has"]["issue"], "w1")
        finally:
            svc.close()


def _play_p6_earlier_known_then_given_before_cutoff(tr: Any) -> None:
    # known [k2] on 02-01; given [k1, k2] on 02-15 before 15:30 cutoff; k1 out after cutoff (15:35).
    d1, d3 = MONDAYS[0], MONDAYS[2]
    tr.set_date(d1, f"{d1}T10:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d1}, was="none")
    rm, ents = tr.issue_entries_input(["r1"], date_str=d1)
    tr.send("driver_knows", {"date": d1, "runs": rm, "entries": ents, "how": "i_called"})

    tr.set_date(d3, f"{d3}T10:00:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=d3)
    tr.send("list_given", {"date": d3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(d3, f"{d3}T15:35:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d3}, was="none")
    tr.set_date(d3, f"{d3}T15:36:00+09:00")


def _play_p6_same_day_known_then_given_before_cutoff(tr: Any) -> None:
    # known [k2] on 02-15 at 10:05; given [k1, k2] on 02-15 at 11:05 before cutoff; k1 out at 15:35.
    d3 = MONDAYS[2]
    tr.set_date(d3, f"{d3}T10:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d3}, was="none")
    tr.set_date(d3, f"{d3}T10:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=d3)
    tr.send("driver_knows", {"date": d3, "runs": rm, "entries": ents, "how": "i_called"})
    tr.set_date(d3, f"{d3}T11:00:00+09:00")
    tr.send("child_back", {"child": "k1", "date": d3}, was="absent")
    tr.set_date(d3, f"{d3}T11:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=d3)
    tr.send("list_given", {"date": d3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(d3, f"{d3}T15:35:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d3}, was="none")
    tr.set_date(d3, f"{d3}T15:36:00+09:00")


def _play_p6_known_nothing_after_settles(tr: Any) -> None:
    # known [k2] on 02-01; nothing told after; k1 out on 02-15 after cutoff -> settled (needs=[]).
    d1, d3 = MONDAYS[0], MONDAYS[2]
    tr.set_date(d1, f"{d1}T10:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d1}, was="none")
    rm, ents = tr.issue_entries_input(["r1"], date_str=d1)
    tr.send("driver_knows", {"date": d1, "runs": rm, "entries": ents, "how": "i_called"})

    tr.set_date(d3, f"{d3}T15:35:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d3}, was="none")
    tr.set_date(d3, f"{d3}T15:36:00+09:00")


def _play_p7_run_cancelled_before_undone_after_end(tr: Any) -> None:
    d3 = MONDAYS[2]
    tr.set_date(d3, f"{d3}T15:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "cancelled", "date": d3, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_cancel",
    )
    tr.set_date(d3, f"{d3}T16:20:00+09:00")
    tr.send("undo", {"press": "p_cancel"}, press_id="p_undo")
    tr.set_date(d3, f"{d3}T16:21:00+09:00")


def _play_p7_child_absent_before_undone_after_end(tr: Any) -> None:
    d3 = MONDAYS[2]
    tr.set_date(d3, f"{d3}T15:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": d3}, was="none", press_id="p_abs")
    tr.set_date(d3, f"{d3}T16:20:00+09:00")
    tr.send("undo", {"press": "p_abs"}, press_id="p_undo")
    tr.set_date(d3, f"{d3}T16:21:00+09:00")


def _play_p7_ride_set_self_before_undone_after_end(tr: Any) -> None:
    d3 = MONDAYS[2]
    tr.set_date(d3, f"{d3}T15:00:00+09:00")
    tr.send(
        "ride_set",
        {"children": ["k1"], "way": "home", "mode": "self", "scope": "today", "date": d3},
        was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}],
        press_id="p_ride",
    )
    tr.set_date(d3, f"{d3}T16:20:00+09:00")
    tr.send("undo", {"press": "p_ride"}, press_id="p_undo")
    tr.set_date(d3, f"{d3}T16:21:00+09:00")


class Point6And7OracleTests(unittest.TestCase):
    """Named tests for points 6 and 7 in the pure oracle alone (no service)."""

    def test_point6_earlier_known_overridden_by_later_given_before_cutoff(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_p6_earlier_known_then_given_before_cutoff(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, MONDAYS[2])["r1"]
        self.assertEqual(exp_needs, {"ask_driver", "give"})

    def test_point6_same_day_known_overridden_by_later_given_before_cutoff(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_p6_same_day_known_then_given_before_cutoff(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, MONDAYS[2])["r1"]
        self.assertEqual(exp_needs, {"ask_driver", "give"})

    def test_point6_known_with_nothing_else_after_settles(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_p6_known_nothing_after_settles(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, MONDAYS[2])["r1"]
        self.assertEqual(exp_needs, set())

    def test_point7_run_cancelled_before_and_undone_after_end(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_p7_run_cancelled_before_undone_after_end(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, MONDAYS[2])["r1"]
        self.assertEqual(exp_needs, set())

    def test_point7_child_absent_before_and_undone_after_end(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_p7_child_absent_before_undone_after_end(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, MONDAYS[2])["r1"]
        self.assertEqual(exp_needs, set())

    def test_point7_ride_set_self_before_and_undone_after_end(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_p7_ride_set_self_before_undone_after_end(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, MONDAYS[2])["r1"]
        self.assertEqual(exp_needs, set())


class Point6And7ServicesTests(unittest.TestCase):
    """Named tests for points 6 and 7 on BOTH services (fake and real PostgreSQL)."""

    def _for_both(self, check: Any) -> None:
        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                tr, close = _make_tracker(_make_weeks_academy(3), service_kind=service_kind, start_date=MONDAYS[0])
                try:
                    check(service_kind, tr)
                finally:
                    close()

    def _r1_needs(self, tr: Any, date_str: str) -> tuple[set[str], list[dict[str, Any]]]:
        st, d = tr.svc.request("dev_ph", "GET", f"/api/day/{date_str}", None, role="head")
        self.assertEqual(st, 200, d)
        r1 = next(r for r in d["runs"] if r["run"] == "r1")
        vgs = [a for a in d["attention"] if a["code"] == "van_gone"]
        return set(r1["needs"]) - EXCLUDED_NEEDS, vgs

    def test_point6_earlier_known_overridden_by_later_given_before_cutoff(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p6_earlier_known_then_given_before_cutoff(tr)
            needs, _ = self._r1_needs(tr, MONDAYS[2])
            self.assertEqual(needs, {"ask_driver", "give"})

        self._for_both(_check)

    def test_point6_same_day_known_overridden_by_later_given_before_cutoff(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p6_same_day_known_then_given_before_cutoff(tr)
            needs, _ = self._r1_needs(tr, MONDAYS[2])
            self.assertEqual(needs, {"ask_driver", "give"})

        self._for_both(_check)

    def test_point6_known_with_nothing_else_after_settles(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p6_known_nothing_after_settles(tr)
            needs, _ = self._r1_needs(tr, MONDAYS[2])
            self.assertEqual(needs, set())

        self._for_both(_check)

    def test_point7_run_cancelled_before_and_undone_after_end(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p7_run_cancelled_before_undone_after_end(tr)
            needs, vgs = self._r1_needs(tr, MONDAYS[2])
            self.assertEqual(needs, set())
            self.assertEqual(vgs, [])

        self._for_both(_check)

    def test_point7_child_absent_before_and_undone_after_end(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p7_child_absent_before_undone_after_end(tr)
            needs, vgs = self._r1_needs(tr, MONDAYS[2])
            self.assertEqual(needs, set())
            self.assertEqual(vgs, [])

        self._for_both(_check)

    def test_point7_ride_set_self_before_and_undone_after_end(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p7_ride_set_self_before_undone_after_end(tr)
            needs, vgs = self._r1_needs(tr, MONDAYS[2])
            self.assertEqual(needs, set())
            self.assertEqual(vgs, [])

        self._for_both(_check)


if __name__ == "__main__":
    unittest.main()
