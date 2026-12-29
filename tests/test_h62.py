"""H62a tests: point 10 (change of period), closed-day undo, and period change inside last 20 min.

Covers all ten rows of the point 10 table, the closed-day undo refusal for a held list,
and period changes (open/close/again) inside the last 20 minutes — each on BOTH the
invented service (FakeService) and the real PostgreSQL service (StoreService), checking
both GET /api/day and the presses' own answers (runs deltas / refusals).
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

# Mondays in 2027
M1 = "2027-02-01"
M2 = "2027-02-08"
M3 = "2027-02-15"
M4 = "2027-02-22"
M5 = "2027-03-01"


def _make_academy() -> dict[str, Any]:
    return {
        "contract": 2,
        "persons": [{"person": "acc_h", "label": "원장", "role": "head"}],
        "devices": [{"device": "dev_ph", "kind": "phone", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"}],
        "periods": [
            {
                "period": "term",
                "title": "Term",
                "spans": [{"from": "2027-01-01", "to": None}],
                "active": True,
                "copied_from": None,
            }
        ],
        "closed_days": [],
        "vehicles": [
            {"van": "va", "number": "01가0001", "seats": 10},
            {"van": "vb", "number": "01가0002", "seats": 10},
        ],
        "places": [
            {"place": "st1", "label": "Stop 1"},
            {"place": "st2", "label": "Stop 2"},
        ],
        "guardians": [
            {"person": "g1", "label": "Guardian 1", "phone": "010-0000-0001"},
            {"person": "g2", "label": "Guardian 2", "phone": "010-0000-0002"},
            {"person": "g3", "label": "Guardian 3", "phone": "010-0000-0003"},
        ],
        "children": [
            {"child": "k1", "label": "Kid One", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k2", "label": "Kid Two", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k3", "label": "Kid Three", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
        ],
        "child_guardians": [
            {"child": "k1", "person": "g1", "relation": "mother", "is_contact": True, "may_call": True},
            {"child": "k2", "person": "g2", "relation": "mother", "is_contact": True, "may_call": True},
            {"child": "k3", "person": "g3", "relation": "mother", "is_contact": True, "may_call": True},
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
            {
                "enrolment": "e3",
                "child": "k3",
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
            }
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
                "source": "table",
                "from": "2027-01-01",
                "to": None,
            },
            {
                "period": "term",
                "child": "k2",
                "weekday": "mon",
                "way": "home",
                "mode": "run",
                "run": "r1",
                "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g2", "label": "Guardian 2", "relation": "mother"}, "source": "table"},
                "source": "table",
                "from": "2027-01-01",
                "to": None,
            },
        ],
        "weekday_states": [
            {"weekday": "mon", "in": "usual", "home": "usual"},
        ],
        "short_names": [],
    }


def _filtered_needs(run_obj: dict[str, Any]) -> set[str]:
    return set(run_obj["needs"]) - EXCLUDED_NEEDS


class _Harness:
    def __init__(self, kind: str, svc: Any, cluster: Cluster | None = None) -> None:
        self.kind = kind
        self.svc = svc
        self.cluster = cluster
        self.device = "dev_ph"
        self.now = f"{M1}T12:00:00+09:00"
        self._seq = 0
        self._iss_seq = 0
        self.at(self.now)

    def at(self, ts: str) -> None:
        self.now = ts
        if self.kind == "fake":
            self.svc.at(ts)
        else:
            assert self.cluster is not None
            self.cluster.set_clock(ts)

    def press(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        pressed_at: str | None = None,
        expect: str | None = "done",
    ) -> dict[str, Any]:
        self._seq += 1
        pid = press_id or f"p_{self._seq:04d}"
        ts = pressed_at or self.now
        body = {
            "press": pid,
            "action": action,
            "input": inp,
            "saw": {"gen": 1, "day": 0},
            "was": was,
            "proposal": None,
            "line": True,
            "pressed_at": ts,
            "clock_off": 0,
        }
        st, ans = self.svc.request(self.device, "POST", "/api/press", body, contract="2")
        if st != 200:
            raise AssertionError(f"{self.kind} {action} HTTP {st}: {ans}")
        if expect is not None and ans.get("result") != expect:
            raise AssertionError(f"{self.kind} {action} expected {expect!r}, got {ans}")
        return ans

    def day(self, date_str: str) -> dict[str, Any]:
        st, d = self.svc.request(self.device, "GET", f"/api/day/{date_str}", None, contract="2")
        if st != 200:
            raise AssertionError(f"{self.kind} GET /api/day/{date_str} HTTP {st}: {d}")
        return d

    def run_obj(self, date_str: str, run_id: str) -> dict[str, Any] | None:
        for r in self.day(date_str)["runs"]:
            if r["run"] == run_id:
                return r
        return None

    def _entry_inputs_for(self, run_obj: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for e in run_obj["entries"]:
            rec = e["receive"]
            rec_in = {"kind": "call", "who": rec["who"]["id"]} if rec["kind"] == "call" else {"kind": rec["kind"]}
            item: dict[str, Any] = {
                "child": e["child"],
                "run": run_obj["run"],
                "stop": e["stop"]["id"] if e["stop"] else None,
                "receive": rec_in,
            }
            if e.get("at") is not None:
                item["at"] = e["at"]
            out.append(item)
        return out

    def hand_and_give(
        self,
        date_str: str,
        run_id: str,
        *,
        give: bool = True,
        issue_id: str | None = None,
    ) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
        r = self.run_obj(date_str, run_id)
        if r is None:
            raise AssertionError(f"{self.kind} run {run_id} missing on {date_str}")
        self._iss_seq += 1
        iid = issue_id or f"iss_{self._iss_seq:04d}"
        runs_in = [{"run": r["run"], "van": r["van"], "leaves": r["leaves"]}]
        entries_in = self._entry_inputs_for(r)
        ah = self.press(
            "list_handed",
            {"issue": iid, "date": date_str, "runs": runs_in, "entries": entries_in, "text": f"{run_id} {date_str}"},
        )
        ag = None
        if give:
            ag = self.press("list_given", {"issues": [iid]})
        return iid, ah, ag

    def give_without_text(self, date_str: str, run_id: str) -> dict[str, Any]:
        r = self.run_obj(date_str, run_id)
        if r is None:
            raise AssertionError(f"{self.kind} run {run_id} missing on {date_str}")
        runs_in = [{"run": r["run"], "van": r["van"], "leaves": r["leaves"]}]
        entries_in = self._entry_inputs_for(r)
        return self.press("list_given", {"date": date_str, "runs": runs_in, "entries": entries_in})

    def open_period(
        self,
        period_id: str,
        from_day: str,
        to_day: str | None,
        *,
        copy_runs_from: str | None = None,
    ) -> None:
        self.press(
            "period_open",
            {"period": period_id, "title": period_id, "from": from_day, "to": to_day, "copy_runs_from": copy_runs_from},
        )

    def close_period(self, period_id: str, to_day: str) -> None:
        self.press("period_close", {"period": period_id, "to": to_day})

    def again_period(self, period_id: str, from_day: str, to_day: str | None) -> None:
        self.press("period_again", {"period": period_id, "from": from_day, "to": to_day})

    def set_ride_from(
        self,
        date_str: str,
        child: str,
        run_id: str,
        *,
        stop: str = "st1",
        who: str = "g3",
    ) -> None:
        self.press(
            "ride_set",
            {
                "children": [child],
                "way": "home",
                "mode": "run",
                "run": run_id,
                "stop": stop,
                "receive": {"kind": "call", "who": who},
                "scope": "from_date",
                "date": date_str,
                "weekdays": ["mon"],
            },
            was=[{"child": child, "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
        )


def _setup_term_vac_term(h: _Harness, *, vac_leaves: str = "14:00", vac_ride_k3: bool = True) -> None:
    """Common setup: M1 term told (k1, k2 at 15:50); vac M2..2027-02-14; term again from M3."""
    h.at(f"{M1}T12:00:00+09:00")
    h.hand_and_give(M1, "r1", give=True)
    h.at(f"{M1}T18:00:00+09:00")
    h.close_period("term", "2027-02-07")
    h.open_period("vac", M2, "2027-02-14", copy_runs_from="term")
    if vac_leaves != "15:50":
        h.press(
            "run_set",
            {"run": "r1", "kind": "usual", "van": "va", "way": "home", "leaves": vac_leaves, "ends": "14:20", "date": M2, "period": "vac", "weekday": "mon"},
        )
    if vac_ride_k3:
        h.set_ride_from(M2, "k3", "r1", who="g3")
    h.again_period("term", M3, None)


def _ans_run(ans: dict[str, Any], run_id: str) -> dict[str, Any] | None:
    for r in ans.get("runs") or []:
        if r["run"] == run_id:
            return r
    return None


class H62Tests(unittest.TestCase):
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

    def _run_both(self, fn: Any) -> None:
        for kind in ("fake", "real"):
            with self.subTest(service=kind):
                acad = _make_academy()
                if kind == "fake":
                    svc = FakeService(copy.deepcopy(acad), f"{M1}T12:00:00+09:00", open_all_actions=True)
                    h = _Harness("fake", svc)
                    fn(h)
                else:
                    self.cluster.set_clock(f"{M1}T12:00:00+09:00")
                    load_academy(self.admin_dsn, copy.deepcopy(acad), clear=True)
                    self.cluster.set_actions_open(SHUT_ACTIONS, True)
                    svc = StoreService(self.svc_dsn, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
                    try:
                        h = _Harness("real", svc, self.cluster)
                        fn(h)
                    finally:
                        svc.close()

    def test_row_01_term_vac_told_term_again(self) -> None:
        def _check(h: _Harness) -> None:
            _setup_term_vac_term(h, vac_leaves="14:00", vac_ride_k3=True)
            h.at(f"{M2}T12:00:00+09:00")
            h.hand_and_give(M2, "r1", give=True)

            # First Monday of resumed term: give, has None, no usual_changed
            h.at(f"{M3}T12:00:00+09:00")
            r = h.run_obj(M3, "r1")
            assert r is not None
            self.assertEqual(_filtered_needs(r), {"give"})
            self.assertIsNone(r["has"])

            # After it is given: quiet (also verified in press answer)
            _, _, ag = h.hand_and_give(M3, "r1", give=True)
            assert ag is not None
            ar = _ans_run(ag, "r1")
            assert ar is not None
            self.assertEqual(_filtered_needs(ar), set())
            self.assertEqual(_filtered_needs(h.run_obj(M3, "r1")), set())  # type: ignore[arg-type]

            # Next Monday: quiet
            h.at(f"{M4}T12:00:00+09:00")
            r4 = h.run_obj(M4, "r1")
            assert r4 is not None
            self.assertEqual(_filtered_needs(r4), set())
            self.assertIsNotNone(r4["has"])

        self._run_both(_check)

    def test_row_02_term_vac_not_told_term_again_quiet(self) -> None:
        def _check(h: _Harness) -> None:
            _setup_term_vac_term(h, vac_leaves="14:00", vac_ride_k3=True)
            h.at(f"{M3}T12:00:00+09:00")
            r = h.run_obj(M3, "r1")
            assert r is not None
            self.assertEqual(_filtered_needs(r), set())
            self.assertIsNotNone(r["has"])

        self._run_both(_check)

    def test_row_03_term_vac_only_cancelled_today_given_term_again_quiet(self) -> None:
        def _check(h: _Harness) -> None:
            _setup_term_vac_term(h, vac_leaves="14:00", vac_ride_k3=True)
            h.at(f"{M2}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r1", "kind": "cancelled", "van": "va", "way": "home", "leaves": "14:00", "ends": "14:20", "date": M2},
            )
            h.hand_and_give(M2, "r1", give=True)

            h.at(f"{M3}T12:00:00+09:00")
            r = h.run_obj(M3, "r1")
            assert r is not None
            self.assertEqual(_filtered_needs(r), set())
            self.assertIsNotNone(r["has"])

        self._run_both(_check)

    def test_row_04_term_list_then_vac_empty_run_gives_empty(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, None, copy_runs_from="term")

            h.at(f"{M2}T12:00:00+09:00")
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertEqual(r2["entries"], [])
            self.assertIsNone(r2["has"])
            self.assertEqual(_filtered_needs(r2), {"give"})

            # Given: quiet in press answer and GET /api/day
            _, _, ag = h.hand_and_give(M2, "r1", give=True)
            assert ag is not None
            ar = _ans_run(ag, "r1")
            assert ar is not None
            self.assertEqual(_filtered_needs(ar), set())
            self.assertEqual(_filtered_needs(h.run_obj(M2, "r1")), set())  # type: ignore[arg-type]

            # Next Monday: quiet
            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertEqual(_filtered_needs(r3), set())

        self._run_both(_check)

    def test_row_05_vac_without_r1_stands_cancelled_then_gone(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, None, copy_runs_from=None)

            # First Monday: r1 stands cancelled with last known van/way/times, has None, give
            h.at(f"{M2}T12:00:00+09:00")
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertTrue(r2["cancelled"])
            self.assertEqual(r2["van"], "va")
            self.assertEqual(r2["way"], "home")
            self.assertEqual(r2["leaves"], "15:50")
            self.assertEqual(r2["ends"], "16:10")
            self.assertEqual(r2["entries"], [])
            self.assertIsNone(r2["has"])
            self.assertEqual(_filtered_needs(r2), {"give"})

            # Given: quiet in press answer and GET /api/day
            _, _, ag = h.hand_and_give(M2, "r1", give=True)
            assert ag is not None
            ar = _ans_run(ag, "r1")
            assert ar is not None
            self.assertEqual(_filtered_needs(ar), set())
            r2_after = h.run_obj(M2, "r1")
            assert r2_after is not None
            self.assertEqual(_filtered_needs(r2_after), set())

            # Next Monday: r1 does not stand
            h.at(f"{M3}T12:00:00+09:00")
            self.assertIsNone(h.run_obj(M3, "r1"))

        self._run_both(_check)

    def test_row_06_term_closed_no_period_follows(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")

            # Next Monday in no period: r1 stands cancelled and asks give
            h.at(f"{M2}T12:00:00+09:00")
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertTrue(r2["cancelled"])
            self.assertEqual(r2["van"], "va")
            self.assertEqual(r2["way"], "home")
            self.assertEqual(r2["leaves"], "15:50")
            self.assertIsNone(r2["has"])
            self.assertEqual(_filtered_needs(r2), {"give"})

            # Given: quiet in press answer, next Monday does not stand
            _, _, ag = h.hand_and_give(M2, "r1", give=True)
            assert ag is not None
            ar = _ans_run(ag, "r1")
            assert ar is not None
            self.assertEqual(_filtered_needs(ar), set())
            h.at(f"{M3}T12:00:00+09:00")
            self.assertIsNone(h.run_obj(M3, "r1"))

        self._run_both(_check)

    def test_row_07_vac_list_equals_term_still_gives_once_and_misses_if_left(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, None, copy_runs_from="term")
            h.set_ride_from(M2, "k1", "r1", who="g1")
            h.set_ride_from(M2, "k2", "r1", who="g2")

            h.at(f"{M2}T12:00:00+09:00")
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertIsNone(r2["has"])
            self.assertEqual(_filtered_needs(r2), {"give"})

            # If van leaves without telling, it counts as a miss
            h.at(f"{M2}T15:55:00+09:00")
            r2_gone = h.run_obj(M2, "r1")
            assert r2_gone is not None
            self.assertTrue(r2_gone["missed"])

            # Next Monday still gives until told once in vacation
            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertEqual(_filtered_needs(r3), {"give"})
            _, _, ag = h.hand_and_give(M3, "r1", give=True)
            assert ag is not None
            self.assertEqual(_filtered_needs(_ans_run(ag, "r1")), set())  # type: ignore[arg-type]

            # Monday after that: quiet
            h.at(f"{M4}T12:00:00+09:00")
            r4 = h.run_obj(M4, "r1")
            assert r4 is not None
            self.assertEqual(_filtered_needs(r4), set())

        self._run_both(_check)

    def test_row_08_term_vac_term_first_monday_k1_absent_next_monday_gives(self) -> None:
        def _check(h: _Harness) -> None:
            _setup_term_vac_term(h, vac_leaves="14:00", vac_ride_k3=True)
            h.at(f"{M2}T12:00:00+09:00")
            h.hand_and_give(M2, "r1", give=True)

            h.at(f"{M3}T12:00:00+09:00")
            h.press("child_absent", {"child": "k1", "date": M3}, was="none")
            _, _, ag = h.hand_and_give(M3, "r1", give=True)
            assert ag is not None
            self.assertEqual(_filtered_needs(_ans_run(ag, "r1")), set())  # type: ignore[arg-type]

            # Monday after: k1 is not known in the new term stretch -> give!
            h.at(f"{M4}T12:00:00+09:00")
            r4 = h.run_obj(M4, "r1")
            assert r4 is not None
            self.assertEqual(_filtered_needs(r4), {"give", "usual_changed"})
            has_cids = {e["child"] for e in r4["has"]["entries"]} if r4["has"] else set()
            self.assertEqual(has_cids, {"k2"})

        self._run_both(_check)

    def test_row_09_vac_cancel_today_then_empty_still_gives(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, None, copy_runs_from="term")

            # First Monday of vacation: cancel r1 for today and give
            h.at(f"{M2}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r1", "kind": "cancelled", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "date": M2},
            )
            _, _, ag = h.hand_and_give(M2, "r1", give=True)
            assert ag is not None
            self.assertEqual(_filtered_needs(_ans_run(ag, "r1")), set())  # type: ignore[arg-type]

            # Monday after: nobody rides r1, still goes by old list -> give!
            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertEqual(r3["entries"], [])
            self.assertIsNone(r3["has"])
            self.assertEqual(_filtered_needs(r3), {"give"})

        self._run_both(_check)

    def test_row_10_extra_run_never_stands_or_asks_in_vac(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r_extra", "kind": "extra_run", "van": "vb", "way": "home", "leaves": "16:30", "ends": "16:50", "date": M1},
            )
            h.press(
                "ride_set",
                {
                    "children": ["k3"],
                    "way": "home",
                    "mode": "run",
                    "run": "r_extra",
                    "stop": "st1",
                    "receive": {"kind": "call", "who": "g3"},
                    "scope": "today",
                    "date": M1,
                },
                was=[{"child": "k3", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )
            _, _, ag = h.hand_and_give(M1, "r_extra", give=True)
            assert ag is not None
            self.assertEqual(_filtered_needs(_ans_run(ag, "r_extra")), set())  # type: ignore[arg-type]

            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, None, copy_runs_from="term")

            h.at(f"{M2}T12:00:00+09:00")
            self.assertIsNone(h.run_obj(M2, "r_extra"))

        self._run_both(_check)

    def test_closed_day_undo_new_run_with_held_list_refused(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            ar = h.press(
                "run_set",
                {"run": "r_new", "kind": "extra_run", "van": "vb", "way": "home", "leaves": "16:30", "ends": "16:50", "date": M1},
                press_id="p_new_run",
            )
            self.assertEqual(ar["result"], "done")
            h.press(
                "ride_set",
                {
                    "children": ["k3"],
                    "way": "home",
                    "mode": "run",
                    "run": "r_new",
                    "stop": "st1",
                    "receive": {"kind": "call", "who": "g3"},
                    "scope": "today",
                    "date": M1,
                },
                was=[{"child": "k3", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )
            h.hand_and_give(M1, "r_new", give=True)
            # Close the day, then remove k3 from the run? Actually even just with held list on closed day!
            h.press("day_closed", {"date": M1, "state": "closed"})
            au = h.press("undo", {"press": "p_new_run"}, expect="refused")
            self.assertEqual(au["code"], "changed_since")

        self._run_both(_check)

    def test_period_changed_inside_last_20_minutes_asks_give_and_ask_driver(self) -> None:
        def _check(h: _Harness) -> None:
            # Tell term list on M1
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)

            # On M2 at 15:40 (inside 20 min before 15:50), close term and open vac without r1
            h.at(f"{M2}T15:40:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, None, copy_runs_from=None)

            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertTrue(r2["cancelled"])
            self.assertIsNone(r2["has"])
            self.assertEqual(_filtered_needs(r2), {"give", "ask_driver"})

            # Giving on M2 still leaves ask_driver until driver confirms knowing? Wait:
            # after list_given, not settled yet -> ask_driver remains.
            _, _, ag = h.hand_and_give(M2, "r1", give=True)
            assert ag is not None
            ar = _ans_run(ag, "r1")
            assert ar is not None
            self.assertEqual(_filtered_needs(ar), {"ask_driver"})

        self._run_both(_check)

    def test_point11_two_mondays_in_no_period_still_asks(self) -> None:
        def _check(h: _Harness) -> None:
            # Copy r1 on M2 while term still covers M2, close term so M2 is in no period,
            # then give that copied list on M2. On M3 (also in no period), tail MUST be empty
            # (point 11): has is None, old list from M2 still counts, r1 stands cancelled and asks give.
            h.at(f"{M2}T12:00:00+09:00")
            iid, _, _ = h.hand_and_give(M2, "r1", give=False)
            h.at(f"{M2}T12:05:00+09:00")
            h.close_period("term", "2027-02-07")
            h.at(f"{M2}T12:06:00+09:00")
            h.press("list_given", {"issues": [iid]})

            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertTrue(r3["cancelled"])
            self.assertIsNone(r3["has"])
            self.assertEqual(_filtered_needs(r3), {"give"})

        self._run_both(_check)

    def test_point12_extra_run_teaches_nothing_and_does_not_break_stretch(self) -> None:
        def _check(h: _Harness) -> None:
            # Part 1: extra run with k3 given on M1; same extra run added empty on M2 asks nothing.
            h.at(f"{M1}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r_extra", "kind": "extra_run", "van": "vb", "way": "home", "leaves": "16:30", "ends": "16:50", "date": M1},
            )
            h.press(
                "ride_set",
                {
                    "children": ["k3"], "way": "home", "mode": "run", "run": "r_extra",
                    "stop": "st1", "receive": {"kind": "call", "who": "g3"},
                    "scope": "today", "date": M1,
                },
                was=[{"child": "k3", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )
            h.hand_and_give(M1, "r_extra", give=True)

            # Part 2: r1 told in term on M1; in vac without r1, r1 added as extra_run and given on M2;
            # on M3 (term again), vac's extra_run telling did not break term's stretch -> quiet.
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")
            h.open_period("vac", M2, "2027-02-14", copy_runs_from=None)
            h.again_period("term", M3, None)

            h.at(f"{M2}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r_extra", "kind": "extra_run", "van": "vb", "way": "home", "leaves": "16:30", "ends": "16:50", "date": M2},
            )
            re2 = h.run_obj(M2, "r_extra")
            assert re2 is not None
            self.assertEqual(re2["entries"], [])
            self.assertIsNone(re2["has"])
            self.assertEqual(_filtered_needs(re2), set())

            h.press(
                "run_set",
                {"run": "r1", "kind": "extra_run", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "date": M2},
            )
            h.hand_and_give(M2, "r1", give=True)

            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertIsNotNone(r3["has"])
            self.assertEqual(_filtered_needs(r3), set())

        self._run_both(_check)

    def test_point13_override_in_closed_period_empty_not_cancelled(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M1}T18:00:00+09:00")
            h.close_period("term", "2027-02-07")

            h.at(f"{M2}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r1", "kind": "time_today", "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10", "date": M2},
            )
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertFalse(r2["cancelled"])
            self.assertEqual(r2["entries"], [])
            self.assertIsNone(r2["has"])
            self.assertEqual(_filtered_needs(r2), {"give"})

            # Giving r1 empty on M2 (no usual) settles M2, but teaches nothing (point 12/13).
            _, _, ag = h.hand_and_give(M2, "r1", give=True)
            assert ag is not None
            self.assertEqual(_filtered_needs(_ans_run(ag, "r1")), set())  # type: ignore[arg-type]

            # On M3 (still no period), M1's old list still counts -> r1 stands cancelled and asks give.
            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertTrue(r3["cancelled"])
            self.assertIsNone(r3["has"])
            self.assertEqual(_filtered_needs(r3), {"give"})

        self._run_both(_check)

    def test_list_handed_copied_after_period_change_then_period_again(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M2}T12:00:00+09:00")
            h.close_period("term", "2027-02-07")

            # After period closed, r1 stands cancelled; copy empty text -> fits, quiet before 15:30.
            r2_before = h.run_obj(M2, "r1")
            assert r2_before is not None
            self.assertTrue(r2_before["cancelled"])
            self.assertEqual(_filtered_needs(r2_before), {"give"})

            iid, _, _ = h.hand_and_give(M2, "r1", give=False)
            r2_copied = h.run_obj(M2, "r1")
            assert r2_copied is not None
            self.assertEqual(_filtered_needs(r2_copied), set())

            # Reopen term on M2 before giving the copied empty text -> has equals computed (from M1),
            # copied empty text no longer fits -> confirm_pasted (table of telling).
            h.at(f"{M2}T12:05:00+09:00")
            h.again_period("term", M2, None)
            r2_again = h.run_obj(M2, "r1")
            assert r2_again is not None
            self.assertFalse(r2_again["cancelled"])
            self.assertEqual(_filtered_needs(r2_again), {"confirm_pasted"})

            # Give the stale empty text -> still asks give today, and next Monday teaches gone (empty).
            h.press("list_given", {"issues": [iid]})
            r2_after = h.run_obj(M2, "r1")
            assert r2_after is not None
            self.assertEqual(_filtered_needs(r2_after), {"give"})
            h.at(f"{M3}T12:00:00+09:00")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertEqual(_filtered_needs(r3), {"give", "usual_changed"})
            self.assertEqual(r3["has"]["entries"], [])

        self._run_both(_check)

    def test_list_handed_copied_before_period_change_no_prior_telling(self) -> None:
        def _check(h: _Harness) -> None:
            # No telling on M1. Copy r1 on M2 while term covers M2, close term, then give copied list on M2.
            h.at(f"{M2}T12:00:00+09:00")
            iid, _, _ = h.hand_and_give(M2, "r1", give=False)
            h.at(f"{M2}T12:05:00+09:00")
            h.close_period("term", "2027-02-07")
            self.assertIsNone(h.run_obj(M2, "r1"))

            h.at(f"{M2}T12:06:00+09:00")
            ag = h.press("list_given", {"issues": [iid]})
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertTrue(r2["cancelled"])
            self.assertIsNotNone(r2["has"])
            self.assertEqual({e["child"] for e in r2["has"]["entries"]}, {"k1", "k2"})
            self.assertEqual(_filtered_needs(r2), {"give"})
            # Press answer delta also includes r1.
            ar = _ans_run(ag, "r1")
            assert ar is not None
            self.assertEqual(_filtered_needs(ar), {"give"})

        self._run_both(_check)

    def test_gone_run_told_today_not_missed_after_departure(self) -> None:
        def _check(h: _Harness) -> None:
            h.at(f"{M1}T12:00:00+09:00")
            h.hand_and_give(M1, "r1", give=True)
            h.at(f"{M2}T12:00:00+09:00")
            h.close_period("term", "2027-02-07")
            r2 = h.run_obj(M2, "r1")
            assert r2 is not None
            self.assertTrue(r2["cancelled"])
            h.hand_and_give(M2, "r1", give=True)

            # After departure time (15:50), telling the driver r1 is cancelled means NO miss.
            h.at(f"{M2}T16:00:00+09:00")
            r2_after = h.run_obj(M2, "r1")
            assert r2_after is not None
            self.assertFalse(r2_after["missed"])
            self.assertEqual(_filtered_needs(r2_after), set())

        self._run_both(_check)

    def test_two_vans_each_know_different_list_then_run_gone(self) -> None:
        def _check(h: _Harness) -> None:
            # M1: r1 on va with k1, k2 -> driver_knows (NOT given) for va.
            h.at(f"{M1}T12:00:00+09:00")
            iid1, _, _ = h.hand_and_give(M1, "r1", give=False)
            h.press("driver_knows", {"issue": iid1, "run": "r1", "how": "i_called"})

            # M2: r1 usual moved to vb -> driver_knows (NOT given) for vb.
            h.at(f"{M2}T12:00:00+09:00")
            h.press(
                "run_set",
                {"run": "r1", "kind": "usual", "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10", "date": M2, "period": "term", "weekday": "mon"},
            )
            iid2, _, _ = h.hand_and_give(M2, "r1", give=False)
            h.press("driver_knows", {"issue": iid2, "run": "r1", "how": "i_called"})

            # M3: term closed; one line for r1 can only show ONE van (vb). va is not asked until vb is cleared.
            h.at(f"{M3}T12:00:00+09:00")
            h.close_period("term", "2027-02-14")
            r3 = h.run_obj(M3, "r1")
            assert r3 is not None
            self.assertTrue(r3["cancelled"])
            self.assertEqual(r3["van"], "vb")
            self.assertEqual(_filtered_needs(r3), {"give"})

            # Clearing only vb (via driver_knows, NOT list_given) reveals va still holding its old list.
            iid3, _, _ = h.hand_and_give(M3, "r1", give=False)
            h.press("driver_knows", {"issue": iid3, "run": "r1", "how": "i_called"})
            r3_after = h.run_obj(M3, "r1")
            assert r3_after is not None
            self.assertEqual(_filtered_needs(r3_after), set())

            h.at(f"{M4}T12:00:00+09:00")
            r4 = h.run_obj(M4, "r1")
            assert r4 is not None
            self.assertTrue(r4["cancelled"])
            self.assertEqual(r4["van"], "va")
            self.assertEqual(_filtered_needs(r4), {"give"})

        self._run_both(_check)


if __name__ == "__main__":
    unittest.main()
