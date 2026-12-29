"""H62i tests: point 14 (a day closed or opened after its list was given/copied).

Covers every sub-point of DESIGN 4.4 point 14 on BOTH FakeService and StoreService (PostgreSQL):
  - 14a: list given, day closed (r1 stands cancelled, give; told: quiet; next week usual kept)
  - 14a: list only copied, day closed (confirm_pasted or give by the table; withdraw drops it)
  - 14b: nothing told or copied, day closed (no run, nothing asks)
  - 14a/14e: closed inside the last 20 minutes and on the road (give, ask_driver, settle by driver_knows)
  - 14c: a closed day opened by a press (has None, give for runs with a child, quiet for empty ones)
  - 14c: undecided holiday opened (counts like a closed day)
  - 14c/14e: closing undone and opening undone (restores day, Point 7 vs Point 8 look-backs)
  - 14a/14e: miss and van_gone on such a day
"""

from __future__ import annotations

import copy
import json
import unittest
from typing import Any

from studio.fake.service import Service as FakeService
from studio.rules import SHUT_ACTIONS, format_ts, parse_ts
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

EXCLUDED_NEEDS = frozenset({"receiver_unknown", "receiver_not_called", "ready_now", "changed_after_ready"})

M1 = "2027-02-01"
M2 = "2027-02-08"
M3 = "2027-02-15"
M4 = "2027-02-22"


def _make_academy(*, closed_days: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "contract": 2,
        "persons": [{"person": "acc_h", "label": "Head", "role": "head"}],
        "devices": [
            {"device": "dev_ph", "kind": "phone", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"}
        ],
        "periods": [
            {
                "period": "term",
                "title": "Term",
                "spans": [{"from": "2027-01-01", "to": None}],
                "active": True,
                "copied_from": None,
            }
        ],
        "closed_days": copy.deepcopy(closed_days) if closed_days is not None else [],
        "vehicles": [
            {"van": "va", "number": "01ga0001", "seats": 10},
            {"van": "vb", "number": "01ga0002", "seats": 10},
        ],
        "places": [
            {"place": "st1", "label": "Stop 1"},
            {"place": "st2", "label": "Stop 2"},
        ],
        "guardians": [
            {"person": "g1", "label": "Guardian 1", "phone": "010-0000-0001"},
            {"person": "g2", "label": "Guardian 2", "phone": "010-0000-0002"},
        ],
        "children": [
            {"child": "k1", "label": "Kid One", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k2", "label": "Kid Two", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
        ],
        "child_guardians": [
            {"child": "k1", "person": "g1", "relation": "mother", "is_contact": True, "may_call": True},
            {"child": "k2", "person": "g2", "relation": "mother", "is_contact": True, "may_call": True},
        ],
        "enrolments": [
            {
                "enrolment": "e1",
                "child": "k1",
                "subject": "music",
                "joined": "2027-01-01",
                "left": None,
                "leave_reason": None,
                "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
            },
            {
                "enrolment": "e2",
                "child": "k2",
                "subject": "music",
                "joined": "2027-01-01",
                "left": None,
                "leave_reason": None,
                "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
            },
        ],
        "runs": [
            {
                "period": "term",
                "weekday": "mon",
                "run": "r1",
                "van": "va",
                "way": "home",
                "leaves": "15:50",
                "ends": "16:10",
                "from": "2027-01-01",
                "to": None,
            },
            {
                "period": "term",
                "weekday": "mon",
                "run": "r2",
                "van": "vb",
                "way": "home",
                "leaves": "16:50",
                "ends": "17:10",
                "from": "2027-01-01",
                "to": None,
            },
        ],
        "usual_rides": [
            {
                "period": "term",
                "child": "k1",
                "weekday": "mon",
                "way": "home",
                "mode": "run",
                "run": "r1",
                "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "Guardian 1", "relation": "mother"}, "source": "table"},
                "from": "2027-01-01",
                "to": None,
                "source": "table",
            },
            # r2 has no children (empty run)
        ],
        "weekday_states": [{"weekday": "mon", "in": "usual", "home": "usual"}],
        "short_names": [],
    }


def _needs(run_obj: dict[str, Any]) -> set[str]:
    return set(run_obj["needs"]) - EXCLUDED_NEEDS


def _entries_from_run(r: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for e in r["entries"]:
        rec = e["receive"]
        rec_in = {"kind": "call", "who": rec["who"]["id"]} if rec["kind"] == "call" else {"kind": rec["kind"]}
        out.append({
            "run": r["run"],
            "child": e["child"],
            "stop": e["stop"]["id"] if isinstance(e.get("stop"), dict) else e.get("stop"),
            "receive": rec_in,
        })
    return out


class _Harness:
    def __init__(self, svc: Any, set_clock: Any) -> None:
        self.svc = svc
        self._set_clock = set_clock
        self._now = f"{M1}T10:00:00+09:00"
        self._seq = 0
        self._set_clock(self._now)

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    def at(self, ts: str) -> None:
        self._now = ts
        self._set_clock(ts)

    def day(self, date_str: str) -> dict[str, Any]:
        st, body = self.svc.request("dev_ph", "GET", f"/api/day/{date_str}", None, role="head")
        assert st == 200, f"GET /api/day/{date_str} -> {st}: {body}"
        return body

    def run_obj(self, date_str: str, run_id: str) -> dict[str, Any] | None:
        return next((r for r in self.day(date_str)["runs"] if r["run"] == run_id), None)

    def van_gone(self, date_str: str, run_id: str) -> list[str]:
        return sorted(
            a["child"]
            for a in self.day(date_str)["attention"]
            if a["code"] == "van_gone" and a.get("run") == run_id
        )

    def press(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        expect: str | None = "done",
    ) -> dict[str, Any]:
        pid = press_id or self._next_id(action[:6])
        body: dict[str, Any] = {
            "press": pid,
            "action": action,
            "input": inp,
            "saw": {"gen": 1, "day": 0},
            "was": was,
            "proposal": None,
            "pressed_at": self._now,
            "clock_off": 0,
            "line": True,
        }
        st, ans = self.svc.request("dev_ph", "POST", "/api/press", body, contract="2", role="head")
        assert st == 200, f"POST {action} -> {st}: {ans}"
        if expect is not None:
            assert ans.get("result") == expect, f"{action} expected {expect}, got {ans}"
        return ans

    def hand(
        self,
        date_str: str,
        run_id: str,
        *,
        issue_id: str | None = None,
        entries: list[dict[str, Any]] | None = None,
        van: str | None = None,
        leaves: str | None = None,
    ) -> str:
        iid = issue_id or self._next_id("iss")
        r = self.run_obj(date_str, run_id)
        if van is None or leaves is None:
            assert r is not None, f"run {run_id} missing on {date_str}"
            van = van or r["van"]
            leaves = leaves or r["leaves"]
        if entries is None:
            assert r is not None
            entries = _entries_from_run(r)
        self.press(
            "list_handed",
            {
                "issue": iid,
                "date": date_str,
                "runs": [{"run": run_id, "van": van, "leaves": leaves}],
                "entries": entries,
                "text": f"text {iid}",
            },
        )
        return iid

    def give(self, date_str: str, run_id: str, *, entries: list[dict[str, Any]] | None = None) -> str:
        iid = self.hand(date_str, run_id, entries=entries)
        self.at(format_ts(parse_ts(self._now)))
        self.press("list_given", {"issues": [iid]})
        return iid

    def knows(self, issue_id: str, run_id: str, how: str = "i_called") -> dict[str, Any]:
        return self.press("driver_knows", {"issue": issue_id, "run": run_id, "how": how})


class _BothServices(unittest.TestCase):
    cluster: Cluster
    admin_dsn: str
    svc_dsn: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def _run_both(
        self,
        fn: Any,
        *,
        closed_days: list[dict[str, Any]] | None = None,
        start: str = f"{M1}T10:00:00+09:00",
        more_children: list[dict[str, Any]] | None = None,
    ) -> None:
        for kind in ("fake", "real"):
            with self.subTest(service=kind):
                acad = _make_academy(closed_days=closed_days)
                acad["children"].extend(copy.deepcopy(more_children or []))
                if kind == "fake":
                    svc = FakeService(copy.deepcopy(acad), start, open_all_actions=True)
                    h = _Harness(svc, svc.at)
                    fn(h)
                else:
                    self.cluster.set_clock(start)
                    load_academy(self.admin_dsn, copy.deepcopy(acad), clear=True)
                    self.cluster.set_actions_open(SHUT_ACTIONS, True)
                    svc = StoreService(self.svc_dsn, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
                    try:
                        h = _Harness(svc, self.cluster.set_clock)
                        fn(h)
                    finally:
                        svc.close()


class Point14ClosedDayTests(_BothServices):
    def test_list_given_then_day_closed_cancels_asks_and_teaches_nothing(self) -> None:
        """14a/14d: list given at 12:00, closed at 13:00 -> r1 cancelled & give; told -> quiet; next week usual."""
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            self.assertEqual(_needs(h.run_obj(M1, "r1")), set())

            h.at(f"{M1}T13:00:00+09:00")
            cl = h.press("day_closed", {"date": M1, "state": "closed"})
            self.assertTrue(cl["undo"])
            # Press answer itself reflects the cancelled run asking give.
            cl_runs = {r["run"]: r for r in cl["runs"]}
            self.assertIn("r1", cl_runs)
            self.assertEqual(_needs(cl_runs["r1"]), {"give"})

            d = h.day(M1)
            self.assertEqual(d["children"], [])
            self.assertEqual(d["attention"], [])
            self.assertEqual(sorted(r["run"] for r in d["runs"]), ["r1"])
            r1 = d["runs"][0]
            self.assertTrue(r1["cancelled"])
            self.assertEqual(r1["entries"], [])
            self.assertEqual(_needs(r1), {"give"})

            # Telling the cancellation on the closed day makes it quiet.
            h.at(f"{M1}T13:05:00+09:00")
            h.give(M1, "r1", entries=[])
            r1_after = h.run_obj(M1, "r1")
            self.assertIsNotNone(r1_after)
            self.assertTrue(r1_after["cancelled"])
            self.assertEqual(_needs(r1_after), set())

            # 14d: what was told on the closed day taught nothing; next week he still knows M1 12:00 usual.
            h.at(f"{M2}T12:00:00+09:00")
            r1_next = h.run_obj(M2, "r1")
            self.assertIsNotNone(r1_next)
            self.assertFalse(r1_next["cancelled"])
            self.assertEqual(_needs(r1_next), set())
            self.assertIsNotNone(r1_next["has"])
            self.assertEqual([e["child"] for e in r1_next["has"]["entries"]], ["k1"])

        self._run_both(_check)

    def test_list_only_copied_then_day_closed(self) -> None:
        """14a: list only copied before closing -> give or confirm_pasted by the table; withdraw drops it."""
        def _check_no_prior(h: _Harness) -> None:
            # No prior telling, copied [k1], closed -> r1 stands cancelled, table gives 'give'.
            h.at(f"{M1}T12:00:00+09:00")
            iid = h.hand(M1, "r1")
            h.at(f"{M1}T13:00:00+09:00")
            h.press("day_closed", {"date": M1, "state": "closed"})
            r1 = h.run_obj(M1, "r1")
            self.assertIsNotNone(r1)
            self.assertTrue(r1["cancelled"])
            self.assertEqual(_needs(r1), {"give"})

            # Withdrawing the sole unanswered copy leaves nothing told or copied -> no runs, nothing asks.
            h.at(f"{M1}T13:05:00+09:00")
            h.press("list_withdrawn", {"issues": [iid]})
            d = h.day(M1)
            self.assertEqual(d["runs"], [])
            self.assertEqual(d["attention"], [])

        def _check_confirm_pasted(h: _Harness) -> None:
            # Empty list given today (k1 temporarily absent), k1 back and [k1] copied today, then closed -> has=[], copy stale -> confirm_pasted.
            h.at(f"{M1}T11:45:00+09:00")
            h.press("child_absent", {"child": "k1", "date": M1}, was="none")
            h.at(f"{M1}T11:50:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M1}T11:55:00+09:00")
            h.press("child_back", {"child": "k1", "date": M1}, was="absent")
            h.at(f"{M1}T12:00:00+09:00")
            iid = h.hand(M1, "r1")
            h.at(f"{M1}T13:00:00+09:00")
            h.press("day_closed", {"date": M1, "state": "closed"})
            r1 = h.run_obj(M1, "r1")
            self.assertIsNotNone(r1)
            self.assertTrue(r1["cancelled"])
            self.assertEqual(_needs(r1), {"confirm_pasted"})

            # Confirming "sent" makes it given -> now differs -> give.
            h.at(f"{M1}T13:05:00+09:00")
            h.press("list_given", {"issues": [iid]})
            self.assertEqual(_needs(h.run_obj(M1, "r1")), {"give"})

        def _check_prior_told_empty_copy(h: _Harness) -> None:
            # Prior Monday [k1] told; M2 empty list copied (not given), closed -> quiet before 20m, confirm_pasted inside 20m.
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M2}T11:50:00+09:00")
            h.press("child_absent", {"child": "k1", "date": M2}, was="none")
            h.at(f"{M2}T12:00:00+09:00")
            h.hand(M2, "r1")
            h.at(f"{M2}T13:00:00+09:00")
            h.press("day_closed", {"date": M2, "state": "closed"})
            r1_early = h.run_obj(M2, "r1")
            self.assertIsNotNone(r1_early)
            self.assertTrue(r1_early["cancelled"])
            self.assertEqual(_needs(r1_early), set())
            h.at(f"{M2}T15:35:00+09:00")
            self.assertEqual(_needs(h.run_obj(M2, "r1")), {"confirm_pasted"})

        self._run_both(_check_no_prior)
        self._run_both(_check_confirm_pasted)
        self._run_both(_check_prior_told_empty_copy)

    def test_nothing_told_day_closed_is_quiet(self) -> None:
        """14b: nothing told or copied today, day closed -> no run, nothing asks."""
        def _check(h: _Harness) -> None:
            # Even with last week told, nothing told today on closed M2 -> quiet, runs=[].
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M2}T10:00:00+09:00")
            h.press("day_closed", {"date": M2, "state": "closed"})
            d = h.day(M2)
            self.assertEqual(d["runs"], [])
            self.assertEqual(d["children"], [])
            self.assertEqual(d["attention"], [])

        self._run_both(_check)

    def test_closed_inside_20m_and_on_the_road(self) -> None:
        """14a/14e: closed at 15:40 (late) and at 15:55 (on the road) for 15:50-16:10 run."""
        def _check_late(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M1}T15:35:00+09:00")
            h.press("day_closed", {"date": M1, "state": "closed"})
            r1 = h.run_obj(M1, "r1")
            self.assertTrue(r1["cancelled"])
            self.assertEqual(r1["phase"], "late")
            self.assertEqual(_needs(r1), {"give", "ask_driver"})

            # Pasted alone does not settle inside the 20m window.
            h.at(f"{M1}T15:37:00+09:00")
            iid = h.give(M1, "r1", entries=[])
            self.assertEqual(_needs(h.run_obj(M1, "r1")), {"ask_driver"})

            # Driver knowing the cancellation settles it.
            h.at(f"{M1}T15:38:00+09:00")
            h.knows(iid, "r1")
            self.assertEqual(_needs(h.run_obj(M1, "r1")), set())

        def _check_on_road(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M1}T15:55:00+09:00")
            h.press("day_closed", {"date": M1, "state": "closed"})
            r1 = h.run_obj(M1, "r1")
            self.assertTrue(r1["cancelled"])
            self.assertEqual(r1["phase"], "gone")
            self.assertFalse(r1["missed"])
            self.assertEqual(h.van_gone(M1, "r1"), [])
            self.assertEqual(_needs(r1), {"give", "ask_driver"})

        self._run_both(_check_late)
        self._run_both(_check_on_road)

    def test_closed_day_opened_has_none_give_for_child_quiet_for_empty(self) -> None:
        """14c: closed day opened by a press -> has None, give for r1 (with child), quiet for r2 (empty)."""
        def _check_holiday(h: _Harness) -> None:
            # M1 told normally; M2 is a public holiday (closed) opened by a press.
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M2}T10:00:00+09:00")
            op = h.press("day_closed", {"date": M2, "state": "open"}, was="closed")
            self.assertTrue(op["undo"])
            r1 = h.run_obj(M2, "r1")
            r2 = h.run_obj(M2, "r2")
            self.assertIsNotNone(r1)
            self.assertIsNotNone(r2)
            self.assertIsNone(r1["has"])
            self.assertEqual(_needs(r1), {"give"})
            self.assertIsNone(r2["has"])
            self.assertEqual(_needs(r2), set())

            # Once told today on M2, r1 becomes quiet.
            h.at(f"{M2}T10:05:00+09:00")
            h.give(M2, "r1")
            self.assertEqual(_needs(h.run_obj(M2, "r1")), set())

        def _check_undecided(h: _Harness) -> None:
            # A driver takes a public holiday for free: opened, it asks once.
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M2}T10:00:00+09:00")
            h.press("day_closed", {"date": M2, "state": "open"}, was="undecided")
            r1 = h.run_obj(M2, "r1")
            self.assertIsNone(r1["has"])
            self.assertEqual(_needs(r1), {"give"})

        self._run_both(_check_holiday, closed_days=[{"date": M2, "kind": "public_holiday", "state": "closed"}])
        self._run_both(_check_undecided, closed_days=[{"date": M2, "kind": "public_holiday", "state": "undecided"}])

    def test_closing_undone_and_opening_undone(self) -> None:
        """14c/14e: undo of closing leaves day as if never closed; undo of opening restores closed."""
        def _check_undo_close(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M2}T10:00:00+09:00")
            cl = h.press("day_closed", {"date": M2, "state": "closed"})
            self.assertTrue(cl["undo"])
            self.assertEqual(h.day(M2)["runs"], [])

            h.at(f"{M2}T10:05:00+09:00")
            h.press("undo", {"press": cl["press"]})
            d = h.day(M2)
            self.assertIsNone(d["closed"])
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            self.assertIsNotNone(r1["has"])
            self.assertEqual(_needs(r1), set())

        def _check_undo_open_and_order(h: _Harness) -> None:
            h.at(f"{M2}T10:00:00+09:00")
            op = h.press("day_closed", {"date": M2, "state": "open"}, was="closed")
            self.assertTrue(op["undo"])
            self.assertEqual(_needs(h.run_obj(M2, "r1")), {"give"})

            h.at(f"{M2}T10:05:00+09:00")
            h.press("undo", {"press": op["press"]})
            d = h.day(M2)
            self.assertEqual(d["closed"], {"date": M2, "kind": "public_holiday", "state": "closed"})
            self.assertEqual(d["runs"], [])
            self.assertEqual(d["attention"], [])

        def _check_undo_refused_if_later(h: _Harness) -> None:
            h.at(f"{M2}T10:00:00+09:00")
            cl = h.press("day_closed", {"date": M2, "state": "closed"})
            h.at(f"{M2}T10:05:00+09:00")
            op = h.press("day_closed", {"date": M2, "state": "open"}, was="closed")
            # Undoing the earlier closing while a later opening stands is refused.
            au = h.press("undo", {"press": cl["press"]}, expect="refused")
            self.assertEqual(au["code"], "changed_since")
            # Undoing the later opening restores closed.
            h.press("undo", {"press": op["press"]})
            self.assertEqual(h.day(M2)["closed"]["state"], "closed")

        self._run_both(_check_undo_close)
        self._run_both(_check_undo_open_and_order, closed_days=[{"date": M2, "kind": "public_holiday", "state": "closed"}])
        self._run_both(_check_undo_refused_if_later)

    def test_miss_and_van_gone_with_closed_and_opened_days(self) -> None:
        """14e: miss compares against state at departure; van_gone ignores undone closing (Point 7)."""
        def _check_miss_closed_before_departure(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M1}T13:00:00+09:00")
            h.press("day_closed", {"date": M1, "state": "closed"})
            # Read after 15:50 departure without telling driver -> missed=True; not late (closed at 13:00 < 15:30).
            h.at(f"{M1}T16:00:00+09:00")
            r1 = h.run_obj(M1, "r1")
            self.assertTrue(r1["missed"])
            self.assertEqual(_needs(r1), {"give"})

        def _check_no_miss_when_told_before_departure(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M1}T13:00:00+09:00")
            h.press("day_closed", {"date": M1, "state": "closed"})
            h.at(f"{M1}T13:05:00+09:00")
            h.give(M1, "r1", entries=[])
            h.at(f"{M1}T16:00:00+09:00")
            r1 = h.run_obj(M1, "r1")
            self.assertFalse(r1["missed"])
            self.assertEqual(_needs(r1), set())

        def _check_van_gone_opened_after_departure(h: _Harness) -> None:
            # Prior Monday was told; M2 is a public holiday opened at 15:55 (after r1 leaves at 15:50).
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M2}T15:55:00+09:00")
            h.press("day_closed", {"date": M2, "state": "open"}, was="closed")
            r1 = h.run_obj(M2, "r1")
            self.assertFalse(r1["missed"])
            self.assertEqual(h.van_gone(M2, "r1"), ["k1"])
            self.assertEqual(_needs(r1), {"give", "ask_driver"})

            # Driver knows r1 after opening -> clears van_gone and ask_driver.
            h.at(f"{M2}T15:56:00+09:00")
            iid = h.hand(M2, "r1")
            h.knows(iid, "r1")
            self.assertEqual(h.van_gone(M2, "r1"), [])
            self.assertEqual(_needs(h.run_obj(M2, "r1")), set())

        def _check_undone_closing_point7_vs_point8(h: _Harness) -> None:
            # Given at 12:00, closed at 15:40, undone at 15:55 (after 15:50 departure).
            # Miss (Point 8) sees day as closed at 15:50 -> missed=True.
            # van_gone (Point 7) ignores undone closing -> k1 was on list at 15:50 -> van_gone=[].
            h.at(f"{M1}T12:00:00+09:00")
            h.give(M1, "r1")
            h.at(f"{M1}T15:40:00+09:00")
            cl = h.press("day_closed", {"date": M1, "state": "closed"})
            h.at(f"{M1}T15:55:00+09:00")
            h.press("undo", {"press": cl["press"]})
            r1 = h.run_obj(M1, "r1")
            self.assertTrue(r1["missed"])
            self.assertEqual(h.van_gone(M1, "r1"), [])

        self._run_both(_check_miss_closed_before_departure)
        self._run_both(_check_no_miss_when_told_before_departure)
        self._run_both(_check_van_gone_opened_after_departure, closed_days=[{"date": M2, "kind": "public_holiday", "state": "closed"}])
        self._run_both(_check_undone_closing_point7_vs_point8)


class LookBackAndJoinTests(_BothServices):
    """What the random weeks found: looks back that forgot a press, and the ride of two joined numbers."""

    def test_enrolment_ended_late_or_after_departure(self) -> None:
        """Rules 7 and 8: an ending pressed at 15:35 for yesterday had not happened at 15:30."""
        def _check_late(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.knows(h.give(M1, "r1"), "r1")
            h.at(f"{M1}T15:35:00+09:00")
            h.press("enrolment_end", {"enrolment": "e1", "left": "2027-01-31", "reason": "moved"})
            r1 = h.run_obj(M1, "r1")
            self.assertEqual(r1["entries"], [])
            self.assertIn("ask_driver", r1["needs"])

        def _check_after(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.knows(h.give(M1, "r1"), "r1")
            h.at(f"{M1}T16:00:00+09:00")
            h.press("enrolment_end", {"enrolment": "e1", "left": "2027-01-31", "reason": "moved"})
            self.assertFalse(h.run_obj(M1, "r1")["missed"])

        self._run_both(_check_late)
        self._run_both(_check_after)

    def test_joined_child_keeps_its_own_stop(self) -> None:
        """Rule 18a: a press that names no stop carries on the stop of the kept number."""
        def _check(h: _Harness) -> None:
            h.press(
                "ride_set",
                {"children": ["k9", "k1"], "way": "home", "mode": "run", "run": "r2", "scope": "from_date",
                 "date": M2, "weekdays": ["mon"], "receive": {"kind": "alone"}},
                was=[
                    {"child": "k9", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}},
                    {"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                ],
            )
            h.press("same_child", {"keep": "k1", "merge": "k9", "decided": True})
            h.at(f"{M2}T11:00:00+09:00")
            h.press(
                "ride_set",
                {"children": ["k1"], "way": "home", "mode": "run", "run": "r1", "scope": "from_date",
                 "date": M2, "weekdays": ["mon"]},
                was=[{"child": "k1", "mode": "run", "run": "r2", "stop": "st1", "receive": {"kind": "alone"}}],
            )
            (entry,) = h.run_obj(M2, "r1")["entries"]
            self.assertEqual((entry["child"], entry["stop"]["id"]), ("k1", "st1"))

        self._run_both(
            _check,
            more_children=[
                {"child": "k9", "label": "Kid One", "tell": "two", "birth_year": 2019, "preschool": False, "provisional": True}
            ],
        )

    def test_press_for_two_children_that_asks_about_one(self) -> None:
        """Rule 8: the look back also plays what such a press wrote for the other child."""
        def _check(h: _Harness) -> None:
            h.press(
                "ride_set",
                {"children": ["k1"], "way": "home", "mode": "fetched", "scope": "from_date", "date": M2, "weekdays": ["mon"]},
                was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
            )
            h.at(f"{M2}T11:46:00+09:00")
            h.press(
                "ride_set",
                {"children": ["k2", "k1"], "way": "home", "mode": "self", "scope": "today", "date": M2},
                was=[
                    {"child": "k2", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                    {"child": "k1", "mode": "fetched", "run": None, "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                ],
                expect="choose",
            )
            h.at(f"{M2}T13:05:00+09:00")
            h.press(
                "ride_set",
                {"children": ["k1"], "way": "home", "mode": "run", "run": "r2", "scope": "from_date", "date": M2, "weekdays": ["mon"]},
                was=[{"child": "k1", "mode": "fetched", "run": None, "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
            )
            h.at(f"{M2}T17:06:00+09:00")
            h.press("child_absent", {"child": "k2", "date": M2}, was="none")
            r2 = h.run_obj(M2, "r2")
            self.assertEqual(r2["entries"], [])
            self.assertNotIn("ask_driver", r2["needs"])

        self._run_both(_check)


if __name__ == "__main__":
    unittest.main()
