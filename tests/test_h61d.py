"""H61d proof tests: points 7, 8, and 9 in the oracle alone and on both services."""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_table import EXCLUDED_NEEDS
from tests.test_weeks_at_random import MONDAYS, _make_tracker, _make_weeks_academy

D1 = MONDAYS[0]  # 2027-02-01
D3 = MONDAYS[2]  # 2027-02-15
# r1 leaves at 15:50, ends at 16:10, cutoff is 15:30.


def _play_p8_absent_given_undone_late(tr: Any) -> None:
    """Point 8 example 1: k1 absent at noon, list given without k1, absence undone at 15:40."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D3}, was="none", press_id="p_abs")
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_abs"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:41:00+09:00")


def _play_p8_absent_given_undone_after_leave(tr: Any) -> None:
    """Point 8 example 2: absent by mistake, given so, van left (15:50), then undone (16:00): no miss."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D3}, was="none", press_id="p_abs")
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T16:00:00+09:00")
    tr.send("undo", {"press": "p_abs"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:11:00+09:00")


def _play_p8_cancelled_given_undone_late(tr: Any) -> None:
    """Point 8 with a cancelled run: cancelled at noon, given, undone at 15:40."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "cancelled", "date": D3, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_cancel",
    )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_cancel"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:41:00+09:00")


def _play_p8_cancelled_given_undone_after_leave(tr: Any) -> None:
    """Point 8 with a cancelled run: cancelled at noon, given, van left (15:50), undone at 16:00: no miss."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "cancelled", "date": D3, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_cancel",
    )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T16:00:00+09:00")
    tr.send("undo", {"press": "p_cancel"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:11:00+09:00")


def _play_p8_from_date_ride_given_undone_late(tr: Any) -> None:
    """Point 8 with a from_date ride_set undone at 15:40 (inside last 20 min)."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send(
        "ride_set",
        {"children": ["k1"], "way": "home", "mode": "self", "scope": "from_date", "date": D3, "weekdays": ["mon"]},
        was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}],
        press_id="p_ride_fd",
    )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_ride_fd"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:41:00+09:00")


def _play_p8_from_date_ride_given_undone_after_leave(tr: Any) -> None:
    """Point 8 with a from_date ride_set given, van left (15:50), undone at 16:00: no miss, no van_gone."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send(
        "ride_set",
        {"children": ["k1"], "way": "home", "mode": "self", "scope": "from_date", "date": D3, "weekdays": ["mon"]},
        was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}],
        press_id="p_ride_fd",
    )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T16:00:00+09:00")
    tr.send("undo", {"press": "p_ride_fd"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:11:00+09:00")


def _play_p8_came_undone_late(tr: Any) -> None:
    """Point 8 with came undone at 15:40: k1 absent at 12:00, came at 12:05, given, came undone at 15:40."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D3}, was="none", press_id="p_abs")
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    tr.send("came", {"child": "k1", "date": D3}, press_id="p_came")
    tr.set_date(D3, f"{D3}T12:10:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_came"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:41:00+09:00")


def _play_p8_from_date_usual_run_given_undone_late(tr: Any) -> None:
    """Point 8 with a from_date run_set (usual) undone at 15:40."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "usual", "date": D3, "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10", "period": "p1", "weekday": "mon"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_run_fd",
    )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_run_fd"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:41:00+09:00")


def _play_p7_and_p8_absent_not_given_undone_after_leave(tr: Any) -> None:
    """Absent at noon (not given), van left (15:50), undone at 16:00: missed=True (point 8), van_gone=[] (point 7)."""
    tr.set_date(D1, f"{D1}T10:00:00+09:00")
    rm1, ents1 = tr.issue_entries_input(["r1"], date_str=D1)
    tr.send("list_given", {"date": D1, "runs": rm1, "entries": ents1, "without_text": True})
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D3}, was="none", press_id="p_abs")
    tr.set_date(D3, f"{D3}T16:00:00+09:00")
    tr.send("undo", {"press": "p_abs"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:11:00+09:00")


def _play_p9_earlier_issue_marked_known_today_does_not_settle(tr: Any) -> None:
    """Point 9: earlier day issue i1 ([k2]) marked known today after today's i2 ([k1,k2]) was given does not settle."""
    tr.set_date(D1, f"{D1}T10:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D1}, was="none")
    tr.set_date(D1, f"{D1}T10:05:00+09:00")
    rm1, ents1 = tr.issue_entries_input(["r1"], date_str=D1)
    tr.send("list_handed", {"issue": "iss_d1", "date": D1, "runs": rm1, "entries": ents1, "text": "d1"})

    tr.set_date(D3, f"{D3}T10:00:00+09:00")
    rm3, ents3 = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm3, "entries": ents3, "without_text": True})
    tr.set_date(D3, f"{D3}T15:35:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D3}, was="none")
    tr.set_date(D3, f"{D3}T15:36:00+09:00")
    tr.send("driver_knows", {"issue": "iss_d1", "run": "r1", "how": "i_called"})
    tr.set_date(D3, f"{D3}T15:37:00+09:00")


def _play_h61e_cancelled_given_undone_between_cutoff_and_departure(tr: Any, *, look_at: str = "15:55") -> None:
    """H61e Task 1: run cancelled in the morning, given so, undone between cutoff (15:30) and departure (15:50)."""
    tr.set_date(D3, f"{D3}T09:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "cancelled", "date": D3, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_cancel",
    )
    tr.set_date(D3, f"{D3}T09:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_cancel"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T{look_at}:00+09:00")


def _play_h61e_van_change_given_undone_between_cutoff_and_departure(tr: Any) -> None:
    """H61e Task 1 variant: run van changed in morning, given so, undone between cutoff and departure."""
    tr.set_date(D3, f"{D3}T09:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "time_today", "date": D3, "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_van",
    )
    tr.set_date(D3, f"{D3}T09:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:40:00+09:00")
    tr.send("undo", {"press": "p_van"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:55:00+09:00")


def _play_h61e_from_date_usual_run_given_undone_after_leave(tr: Any) -> None:
    """H61e: from_date usual run changed, given so, van left (15:50), undone at 16:00: no miss, no van_gone."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "usual", "date": D3, "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10", "period": "p1", "weekday": "mon"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_run_fd",
    )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T16:00:00+09:00")
    tr.send("undo", {"press": "p_run_fd"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:11:00+09:00")


def _play_h61e_before_cutoff_undo(tr: Any, kind: str) -> None:
    """H61e: change made at 12:00, given at 12:05, undone at 15:20 (before cutoff 15:30)."""
    tr.set_date(D3, f"{D3}T12:00:00+09:00")
    if kind == "child":
        tr.send("child_absent", {"child": "k1", "date": D3}, was="none", press_id="p_bc")
    elif kind == "run_today":
        tr.send(
            "run_set",
            {"run": "r1", "kind": "cancelled", "date": D3, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"},
            was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
            press_id="p_bc",
        )
    elif kind == "usual_ride":
        tr.send(
            "ride_set",
            {"children": ["k1"], "way": "home", "mode": "self", "scope": "from_date", "date": D3, "weekdays": ["mon"]},
            was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}],
            press_id="p_bc",
        )
    elif kind == "usual_run":
        tr.send(
            "run_set",
            {"run": "r1", "kind": "usual", "date": D3, "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10", "period": "p1", "weekday": "mon"},
            was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
            press_id="p_bc",
        )
    tr.set_date(D3, f"{D3}T12:05:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str=D3)
    tr.send("list_given", {"date": D3, "runs": rm, "entries": ents, "without_text": True})
    tr.set_date(D3, f"{D3}T15:20:00+09:00")
    tr.send("undo", {"press": "p_bc"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T15:35:00+09:00")


def _play_p7_run_cancelled_before_undone_after_end(tr: Any) -> None:
    tr.set_date(D3, f"{D3}T15:00:00+09:00")
    tr.send(
        "run_set",
        {"run": "r1", "kind": "cancelled", "date": D3, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"},
        was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False},
        press_id="p_cancel",
    )
    tr.set_date(D3, f"{D3}T16:20:00+09:00")
    tr.send("undo", {"press": "p_cancel"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:21:00+09:00")


def _play_p7_child_absent_before_undone_after_end(tr: Any) -> None:
    tr.set_date(D3, f"{D3}T15:00:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": D3}, was="none", press_id="p_abs")
    tr.set_date(D3, f"{D3}T16:20:00+09:00")
    tr.send("undo", {"press": "p_abs"}, press_id="p_undo")
    tr.set_date(D3, f"{D3}T16:21:00+09:00")


class Point789OracleTests(unittest.TestCase):
    """Named tests for points 7, 8, and 9 in the pure oracle alone (no service)."""

    def _oracle_needs(self, play: Any) -> set[str]:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        play(tr)
        exp_needs, _ = tr.expected_on(tr.now_dt, D3)["r1"]
        return exp_needs

    def test_point8_absent_given_undone_inside_late_window(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_absent_given_undone_late), {"give", "ask_driver"})

    def test_point8_absent_given_undone_after_leave_no_miss(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_absent_given_undone_after_leave), set())

    def test_point8_cancelled_given_undone_inside_late_window(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_cancelled_given_undone_late), {"give", "ask_driver"})

    def test_point8_cancelled_given_undone_after_leave_no_miss(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_cancelled_given_undone_after_leave), set())

    def test_point8_from_date_ride_given_undone_inside_late_window(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_from_date_ride_given_undone_late), {"give", "ask_driver"})

    def test_point8_from_date_ride_given_undone_after_leave_no_miss(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_from_date_ride_given_undone_after_leave), set())

    def test_point8_came_undone_inside_late_window(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_came_undone_late), {"give", "ask_driver"})

    def test_point8_from_date_usual_run_given_undone_inside_late_window(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p8_from_date_usual_run_given_undone_late), {"give", "ask_driver"})

    def test_point9_earlier_issue_marked_known_today_does_not_settle(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p9_earlier_issue_marked_known_today_does_not_settle), {"give", "ask_driver"})

    def test_point7_run_cancelled_before_undone_after_end(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p7_run_cancelled_before_undone_after_end), set())

    def test_point7_child_absent_before_undone_after_end(self) -> None:
        self.assertEqual(self._oracle_needs(_play_p7_child_absent_before_undone_after_end), set())


class Point789ServicesTests(unittest.TestCase):
    """Named tests for points 7, 8, and 9 on BOTH services (fake and real PostgreSQL)."""

    def _for_both(self, check: Any) -> None:
        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                tr, close = _make_tracker(_make_weeks_academy(3), service_kind=service_kind, start_date=MONDAYS[0])
                try:
                    check(service_kind, tr)
                finally:
                    close()

    def _r1_state(self, tr: Any, date_str: str = D3) -> tuple[set[str], bool, list[dict[str, Any]]]:
        st, d = tr.svc.request("dev_ph", "GET", f"/api/day/{date_str}", None, role="head")
        self.assertEqual(st, 200, d)
        r1 = next(r for r in d["runs"] if r["run"] == "r1")
        vgs = [a for a in d["attention"] if a["code"] == "van_gone"]
        return set(r1["needs"]) - EXCLUDED_NEEDS, bool(r1["missed"]), vgs

    def test_point8_absent_given_undone_inside_late_window(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_absent_given_undone_late(tr)
            needs, _missed, _vgs = self._r1_state(tr)
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_point8_absent_given_undone_after_leave_no_miss(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_absent_given_undone_after_leave(tr)
            needs, missed, vgs = self._r1_state(tr)
            self.assertFalse(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, set())

        self._for_both(_check)

    def test_point8_cancelled_given_undone_inside_late_window(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_cancelled_given_undone_late(tr)
            needs, _missed, _vgs = self._r1_state(tr)
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_point8_cancelled_given_undone_after_leave_no_miss(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_cancelled_given_undone_after_leave(tr)
            needs, missed, vgs = self._r1_state(tr)
            self.assertFalse(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, set())

        self._for_both(_check)

    def test_point8_from_date_ride_given_undone_inside_late_window(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_from_date_ride_given_undone_late(tr)
            needs, _missed, _vgs = self._r1_state(tr)
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_point8_from_date_ride_given_undone_after_leave_no_miss(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_from_date_ride_given_undone_after_leave(tr)
            needs, missed, vgs = self._r1_state(tr)
            self.assertFalse(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, set())

        self._for_both(_check)

    def test_point8_came_undone_inside_late_window(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_came_undone_late(tr)
            needs, _missed, _vgs = self._r1_state(tr)
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_point8_from_date_usual_run_given_undone_inside_late_window(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p8_from_date_usual_run_given_undone_late(tr)
            needs, _missed, _vgs = self._r1_state(tr)
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_point7_and_8_absent_not_given_undone_after_leave(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p7_and_p8_absent_not_given_undone_after_leave(tr)
            needs, missed, vgs = self._r1_state(tr)
            self.assertTrue(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, set())

        self._for_both(_check)

    def test_point9_earlier_issue_marked_known_today_does_not_settle(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p9_earlier_issue_marked_known_today_does_not_settle(tr)
            needs, _missed, _vgs = self._r1_state(tr)
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_point7_run_cancelled_before_undone_after_end(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p7_run_cancelled_before_undone_after_end(tr)
            needs, _missed, vgs = self._r1_state(tr)
            self.assertEqual(needs, set())
            self.assertEqual(vgs, [])

        self._for_both(_check)

    def test_point7_child_absent_before_undone_after_end(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_p7_child_absent_before_undone_after_end(tr)
            needs, _missed, vgs = self._r1_state(tr)
            self.assertEqual(needs, set())
            self.assertEqual(vgs, [])

        self._for_both(_check)

    def test_h61e_cancelled_given_undone_between_cutoff_and_departure_is_missed(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_h61e_cancelled_given_undone_between_cutoff_and_departure(tr, look_at="15:55")
            needs, missed, vgs = self._r1_state(tr)
            self.assertTrue(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, {"give", "ask_driver"})
            tr.set_date(D3, f"{D3}T16:15:00+09:00")
            needs2, missed2, vgs2 = self._r1_state(tr)
            self.assertTrue(missed2)
            self.assertEqual(vgs2, [])
            self.assertEqual(needs2, set())

        self._for_both(_check)

    def test_h61e_van_change_given_undone_between_cutoff_and_departure_is_missed(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_h61e_van_change_given_undone_between_cutoff_and_departure(tr)
            needs, missed, vgs = self._r1_state(tr)
            self.assertTrue(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, {"give", "ask_driver"})

        self._for_both(_check)

    def test_h61e_from_date_usual_run_given_undone_after_leave_no_miss(self) -> None:
        def _check(_sk: str, tr: Any) -> None:
            _play_h61e_from_date_usual_run_given_undone_after_leave(tr)
            needs, missed, vgs = self._r1_state(tr)
            self.assertFalse(missed)
            self.assertEqual(vgs, [])
            self.assertEqual(needs, set())

        self._for_both(_check)

    def test_h61e_before_cutoff_undo_not_late_but_missed_if_unresent(self) -> None:
        for kind in ("child", "run_today", "usual_ride", "usual_run"):
            with self.subTest(kind=kind):
                def _check(_sk: str, tr: Any, _k: str = kind) -> None:
                    _play_h61e_before_cutoff_undo(tr, _k)
                    needs, missed, vgs = self._r1_state(tr)
                    self.assertEqual(needs, {"give"})
                    self.assertFalse(missed)
                    self.assertEqual(vgs, [])
                    tr.set_date(D3, f"{D3}T15:55:00+09:00")
                    needs2, missed2, vgs2 = self._r1_state(tr)
                    self.assertEqual(needs2, {"give"})
                    self.assertTrue(missed2)
                    self.assertEqual(vgs2, [])

                self._for_both(_check)

    def test_h61e_same_child_after_departure_no_miss(self) -> None:
        from tests.test_table import _make_academy

        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                acad = _make_academy(include_k_dup_on_r1=True)
                tr, close = _make_tracker(acad, service_kind=service_kind, start_date="2027-02-08")
                try:
                    tr.set_date("2027-02-08", "2027-02-08T12:00:00+09:00")
                    rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-08")
                    tr.send("list_given", {"date": "2027-02-08", "runs": rm, "entries": ents, "without_text": True})
                    tr.set_date("2027-02-08", "2027-02-08T15:55:00+09:00")
                    tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True})
                    needs, missed, vgs = self._r1_state(tr, date_str="2027-02-08")
                    self.assertFalse(missed)
                    self.assertEqual(vgs, [])
                    self.assertEqual(needs, {"give", "ask_driver"})
                finally:
                    close()


if __name__ == "__main__":
    unittest.main()
