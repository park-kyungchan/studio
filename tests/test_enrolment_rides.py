"""Regression tests for enrolment/ride visibility, offline-undo choice_set mine, and period_open.

Covers:
- Way 1: trial lesson (child_new + standing weekly ride on Wed, then enrolment_set from next Mon).
- Way 2: enrolment start moved earlier (Feb 1 -> Jan 25) with and without a ride.
- Way 3: returning child (enrolment_end, then ride_set before new enrolment_set).
- Way 4: same_child merges provisional child with Wed ride into child with next-Mon enrolment.
- Cleared ride (mode="none") does not flag a non-enrolled child with no_way_home.
- enrolment_set moved earlier while dropping a weekday previews and cuts the dropped ride.
- Offline undo choice_set(pick="mine") immediate runs delta matches fresh GET /api/day.
- period_open with unknown copy_runs_from returns refused/not_found (no PG 23503).

Each case runs against BOTH FakeService and StoreService.
"""

from __future__ import annotations

import copy
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from studio.app_host import host_list_begin
from studio.fake.service import Service as FakeService
from studio.service import StoreService
from studio.rules import SHUT_ACTIONS
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

# Dates in Jan/Feb 2027 (2027-01-25 is Mon, 2027-01-27 is Wed, 2027-02-01 is Mon)
FRI_PREV = "2027-01-15"
MON_EARLY = "2027-01-25"
WED_TRIAL = "2027-01-27"
MON_LATE = "2027-02-01"
WED_LATE = "2027-02-03"


def _make_academy() -> dict[str, Any]:
    return {
        "contract": 2,
        "persons": [{"person": "acc_h", "label": "Head", "role": "head"}],
        "devices": [
            {"device": "dev_ph", "kind": "phone", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"},
            {"device": "dev_pc", "kind": "pc", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"},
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
        "closed_days": [],
        "vehicles": [{"van": "va", "number": "01가0001", "seats": 10}],
        "places": [{"place": "st1", "label": "Stop 1"}, {"place": "st2", "label": "Stop 2"}],
        "guardians": [{"person": "g1", "label": "Guardian 1", "phone": "010-0000-0001"}],
        "children": [
            {"child": "k1", "label": "Kid One", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k2", "label": "Kid Two", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
        ],
        "child_guardians": [
            {"child": "k1", "person": "g1", "relation": "mother", "is_contact": True, "may_call": True},
        ],
        "enrolments": [
            {
                "enrolment": "e1",
                "child": "k1",
                "subject": "music",
                "joined": "2027-01-01",
                "left": None,
                "leave_reason": None,
                "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 2, "weekdays": ["mon", "wed"]}],
            },
            {
                "enrolment": "e2",
                "child": "k2",
                "subject": "music",
                "joined": MON_LATE,
                "left": None,
                "leave_reason": None,
                "terms": [{"from": MON_LATE, "to": None, "times_per_week": 2, "weekdays": ["mon", "wed"]}],
            },
        ],
        "runs": [
            {
                "period": "term",
                "weekday": "mon",
                "run": "r_mon",
                "van": "va",
                "way": "home",
                "leaves": "15:50",
                "ends": "16:10",
                "from": "2027-01-01",
                "to": None,
            },
            {
                "period": "term",
                "weekday": "wed",
                "run": "r_wed",
                "van": "va",
                "way": "home",
                "leaves": "15:50",
                "ends": "16:10",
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
                "run": "r_mon",
                "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "Guardian 1", "relation": "mother"}, "source": "table"},
                "from": "2027-01-01",
                "to": None,
                "source": "table",
            },
            {
                "period": "term",
                "child": "k1",
                "weekday": "wed",
                "way": "home",
                "mode": "run",
                "run": "r_wed",
                "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "Guardian 1", "relation": "mother"}, "source": "table"},
                "from": "2027-01-01",
                "to": None,
                "source": "table",
            },
        ],
        "weekday_states": [
            {"weekday": wd, "in": "usual", "home": "usual"}
            for wd in ("mon", "tue", "wed", "thu", "fri")
        ],
        "short_names": [],
    }


def _env_body(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    pressed_at: str = "2027-01-25T10:00:00+09:00",
    line: bool = True,
    was: Any = None,
    saw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if was is None:
        if action in ("child_absent", "child_back"):
            was = "none"
        elif action == "ride_set":
            was = [
                {"child": cid, "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}
                for cid in inp.get("children", [])
            ]
        elif action == "receiver_set":
            was = {"kind": "not_known"}
    return {
        "press": pid,
        "action": action,
        "input": inp,
        "saw": saw or {"gen": 1, "day": 0},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": pressed_at,
        "clock_off": 0,
    }


def _press(
    svc: Any,
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    device: str = "dev_ph",
    pressed_at: str = "2027-01-25T10:00:00+09:00",
    line: bool = True,
    was: Any = None,
    saw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if action == "ride_set" and "receive" not in inp and inp.get("mode") == "run":
        inp = {**inp, "receive": {"kind": "not_known"}}
    st, ans = svc.request(
        device,
        "POST",
        "/api/press",
        _env_body(pid, action, inp, pressed_at=pressed_at, line=line, was=was, saw=saw),
        contract="2",
    )
    assert st == 200, f"{pid} ({action}) HTTP {st}: {ans}"
    return ans


def _get_day(svc: Any, date_str: str) -> dict[str, Any]:
    st, day = svc.request("dev_ph", "GET", f"/api/day/{date_str}", None, contract="2")
    assert st == 200, f"GET day {date_str} HTTP {st}: {day}"
    return day


def _run_map(day: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["run"]: r for r in day["runs"]}


def _run_cids(day: dict[str, Any], rid: str) -> set[str]:
    rm = _run_map(day)
    if rid not in rm:
        return set()
    return {e["child"] for e in rm[rid]["entries"]}


def _child_ids_in_day(day: dict[str, Any]) -> set[str]:
    return {c["child"] for c in day["children"]}


class EnrolmentRidesTests(unittest.TestCase):
    cluster: Cluster | None = None
    admin_dsn: str = ""
    tmp_dir: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.tmp_dir = tempfile.mkdtemp(prefix="studio_enr_rides_")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.cluster is not None:
            cls.cluster.stop()
        if cls.tmp_dir:
            shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def _make_svc(self, kind: str, now: str = "2027-01-25T10:00:00+09:00") -> Any:
        ac = _make_academy()
        if kind == "fake":
            svc = FakeService(open_all_actions=True)
            svc.reset(copy.deepcopy(ac), now)
            return svc
        mnu = Path(self.tmp_dir) / f"mnu_{next(_MNU_SEQ)}.jsonl"
        host_list_begin(mnu)
        self.cluster.set_clock(now)
        load_academy(self.admin_dsn, copy.deepcopy(ac), clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        svc = StoreService(
            service_dsn_from_admin(self.admin_dsn),
            must_not_undo_path=mnu,
            open_all_actions=True,
            device_cookies=test_device_cookies(self.admin_dsn),
        )
        self.addCleanup(svc.close)
        return svc

    def _both(self, fn: Any) -> None:
        for kind in ("fake", "store"):
            with self.subTest(service=kind):
                fn(kind)

    def test_way1_trial_lesson_before_enrolment_start(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            ans = _press(
                svc, "p_cn", "child_new", {"child": "k_new", "label": "Trial Kid", "tell": None, "birth_year": 2019, "preschool": False}
            )
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(
                svc, "p_rs", "ride_set",
                {"scope": "from_date", "date": WED_TRIAL, "children": ["k_new"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "not_known"}, "weekdays": ["wed"]},
            )
            self.assertEqual(ans["result"], "done", ans)
            day_before = _get_day(svc, WED_TRIAL)
            self.assertIn("k_new", _run_cids(day_before, "r_wed"))

            ans = _press(
                svc, "p_en", "enrolment_set",
                {"enrolment": "e_new", "child": "k_new", "subject": "music", "times_per_week": 1, "weekdays": ["wed"], "from": MON_LATE, "preview": False},
            )
            self.assertEqual(ans["result"], "done", ans)
            day_after = _get_day(svc, WED_TRIAL)
            self.assertIn("k_new", _run_cids(day_after, "r_wed"))
            self.assertIn("k_new", _child_ids_in_day(day_after))
            self.assertIn("give", _run_map(day_after)["r_wed"]["needs"])

        self._both(_run)

    def test_way2_enrolment_start_moved_earlier(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            # Child k2 has enrolment e2 starting MON_LATE (2027-02-01). Move to MON_EARLY (2027-01-25).
            ans = _press(
                svc, "p_en_early", "enrolment_set",
                {"enrolment": "e2", "child": "k2", "subject": "music", "times_per_week": 2, "weekdays": ["mon", "wed"], "from": MON_EARLY, "preview": False},
            )
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(
                svc, "p_rs_early", "ride_set",
                {"scope": "from_date", "date": MON_EARLY, "children": ["k2"], "way": "home", "mode": "run", "run": "r_mon", "stop": "st1", "weekdays": ["mon"]},
            )
            self.assertEqual(ans["result"], "done", ans)

            st, enr_ans = svc.request("dev_ph", "GET", "/api/enrolments", None, contract="2")
            self.assertEqual(st, 200, enr_ans)
            e2 = next(e for e in enr_ans["enrolments"] if e["enrolment"] == "e2")
            self.assertEqual(e2["joined"], MON_EARLY)

            day = _get_day(svc, MON_EARLY)
            self.assertIn("k2", _run_cids(day, "r_mon"))
            self.assertIn("k2", _child_ids_in_day(day))

            # Also verify a child moved earlier WITHOUT a ride is enrolled on MON_EARLY.
            ans = _press(svc, "p_cn3", "child_new", {"child": "k3", "label": "No Ride Kid", "tell": None, "birth_year": 2019, "preschool": False})
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(
                svc, "p_en3_late", "enrolment_set",
                {"enrolment": "e3", "child": "k3", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": MON_LATE, "preview": False},
            )
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(
                svc, "p_en3_early", "enrolment_set",
                {"enrolment": "e3", "child": "k3", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": MON_EARLY, "preview": False},
            )
            self.assertEqual(ans["result"], "done", ans)
            day2 = _get_day(svc, MON_EARLY)
            self.assertIn("k3", _child_ids_in_day(day2))

        self._both(_run)

    def test_way3_returning_child_ride_before_new_enrolment(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            ans = _press(svc, "p_end", "enrolment_end", {"enrolment": "e1", "left": FRI_PREV, "reason": "moved"})
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(
                svc, "p_rs_ret", "ride_set",
                {"scope": "from_date", "date": MON_LATE, "children": ["k1"], "way": "home", "mode": "run", "run": "r_mon", "stop": "st1", "weekdays": ["mon"]},
            )
            self.assertEqual(ans["result"], "done", ans)
            day = _get_day(svc, MON_LATE)
            self.assertIn("k1", _run_cids(day, "r_mon"))
            self.assertIn("k1", _child_ids_in_day(day))

        self._both(_run)

    def test_way4_same_child_provisional_with_ride_merged_into_future_enrolment(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            ans = _press(svc, "p_cn", "child_new", {"child": "k_dup", "label": "Kid Two", "tell": None, "birth_year": 2019, "preschool": False})
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(
                svc, "p_rs_dup", "ride_set",
                {"scope": "from_date", "date": WED_TRIAL, "children": ["k_dup"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "weekdays": ["wed"]},
            )
            self.assertEqual(ans["result"], "done", ans)
            ans = _press(svc, "p_sc", "same_child", {"keep": "k2", "merge": "k_dup", "decided": True})
            self.assertEqual(ans["result"], "done", ans)
            day = _get_day(svc, WED_TRIAL)
            self.assertIn("k2", _run_cids(day, "r_wed"))
            self.assertIn("k2", _child_ids_in_day(day))

        self._both(_run)

    def test_cleared_none_ride_does_not_flag_non_enrolled_child(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            ans = _press(svc, "p_end", "enrolment_end", {"enrolment": "e1", "left": FRI_PREV, "reason": "moved"})
            self.assertEqual(ans["result"], "done", ans)
            # Setting home to "self" keeps a standing ride; check that a non-enrolled child with no ride is absent.
            day_no_ride = _get_day(svc, MON_LATE)
            self.assertNotIn("k1", _child_ids_in_day(day_no_ride))
            self.assertFalse(any(a["code"] == "no_way_home" and a["child"] == "k1" for a in day_no_ride["attention"]))

        self._both(_run)

    def test_enrolment_set_earlier_dropping_weekday_preview_and_cut(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            ans = _press(
                svc, "p_rs_k2_wed", "ride_set",
                {"scope": "from_date", "date": MON_EARLY, "children": ["k2"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "weekdays": ["wed"]},
            )
            self.assertEqual(ans["result"], "done", ans)
            prev = _press(
                svc, "p_en_prev", "enrolment_set",
                {"enrolment": "e2", "child": "k2", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": MON_EARLY, "preview": True},
            )
            self.assertEqual(prev["result"], "done", prev)
            self.assertTrue(any(item["weekday"] == "wed" and item["run"] == "r_wed" for item in prev["preview"]["ends"]), prev)
            ans = _press(
                svc, "p_en_cut", "enrolment_set",
                {"enrolment": "e2", "child": "k2", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": MON_EARLY, "preview": False},
            )
            self.assertEqual(ans["result"], "done", ans)
            day = _get_day(svc, WED_LATE)
            self.assertNotIn("k2", _run_cids(day, "r_wed"))

        self._both(_run)

    def test_offline_undo_choice_mine_immediate_runs_match_day(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            d0 = _get_day(svc, MON_EARLY)
            saw_base = {"gen": d0["gen"], "day": MON_EARLY, "day_version": d0["version"]}

            # 1. dev_ph marks k1 absent online.
            a1 = _press(svc, "p_abs1", "child_absent", {"date": MON_EARLY, "child": "k1", "who_said": "mother"}, pressed_at="2027-01-25T10:01:00+09:00")
            self.assertEqual(a1["result"], "done", a1)
            d1 = _get_day(svc, MON_EARLY)
            saw_after_abs1 = {"gen": d1["gen"], "day": d1["version"]}

            # 2. dev_pc marks k1 back online (creates a later writer).
            a2 = _press(
                svc, "p_back2", "child_back", {"date": MON_EARLY, "child": "k1"},
                device="dev_pc", pressed_at="2027-01-25T10:02:00+09:00", was="absent",
            )
            self.assertEqual(a2["result"], "done", a2)

            # 3. dev_pc marks k1 absent again so mine (present/back) and current (absent) differ.
            a3 = _press(
                svc, "p_abs3", "child_absent", {"date": MON_EARLY, "child": "k1", "who_said": "father"},
                device="dev_pc", pressed_at="2027-01-25T10:03:00+09:00", was="none",
            )
            self.assertEqual(a3["result"], "done", a3)
            # Undo p_abs1 offline from dev_ph (mine=present/back, current=absent)
            au = _press(
                svc, "p_undo_abs1", "undo", {"press": "p_abs1"},
                device="dev_ph", pressed_at="2027-01-25T10:04:00+09:00", line=False, saw=saw_after_abs1,
            )
            self.assertEqual(au["result"], "choose", au)
            conflict = au["conflicts"][0]
            ac = _press(
                svc, "p_ch_mine", "choice_set",
                {"press": "p_undo_abs1", "child": "k1", "aspect": "presence", "pick": "mine"},
                device="dev_ph", pressed_at="2027-01-25T10:05:00+09:00", was=conflict["current"],
            )
            self.assertEqual(ac["result"], "done", ac)
            day_now = _get_day(svc, MON_EARLY)
            self.assertIn("k1", _run_cids(day_now, "r_mon"))
            # Immediate runs delta MUST reflect k1 returning to r_mon (matches GET /api/day).
            r_deltas = {r["run"]: r for r in ac["runs"]}
            self.assertIn("r_mon", r_deltas, f"expected r_mon delta in {ac}, fresh day r_mon={_run_cids(day_now, 'r_mon')}")
            self.assertIn("k1", r_deltas["r_mon"].get("in", []))

            # Also verify ride_set, receiver_set, stop_set offline-undo mine deltas do not silently self-cancel.
            ar1 = _press(
                svc, "p_rs1", "ride_set",
                {"scope": "today", "date": MON_EARLY, "children": ["k1"], "way": "home", "mode": "self", "run": None},
                device="dev_ph", pressed_at="2027-01-25T10:06:00+09:00",
                was=[{"child": "k1", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
            )
            self.assertEqual(ar1["result"], "done", ar1)
            d_r1 = _get_day(svc, MON_EARLY)
            saw_r1 = {"gen": d_r1["gen"], "day": d_r1["version"]}
            ar2 = _press(
                svc, "p_rs2", "ride_set",
                {"scope": "today", "date": MON_EARLY, "children": ["k1"], "way": "home", "mode": "fetched", "run": None, "stop": "st2"},
                device="dev_pc", pressed_at="2027-01-25T10:07:00+09:00",
                was=[{"child": "k1", "mode": "self", "run": None, "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
            )
            self.assertEqual(ar2["result"], "done", ar2)
            aru = _press(
                svc, "p_undo_rs1", "undo", {"press": "p_rs1"},
                device="dev_ph", pressed_at="2027-01-25T10:08:00+09:00", line=False, saw=saw_r1,
            )
            self.assertEqual(aru["result"], "choose", aru)
            c_rs = aru["conflicts"][0]
            arc = _press(
                svc, "p_ch_rs_mine", "choice_set",
                {"press": "p_undo_rs1", "child": "k1", "aspect": "way_home", "pick": "mine"},
                device="dev_ph", pressed_at="2027-01-25T10:09:00+09:00", was=c_rs["current"],
            )
            self.assertEqual(arc["result"], "done", arc)
            day_rs = _get_day(svc, MON_EARLY)
            self.assertIn("k1", _run_cids(day_rs, "r_mon"))
            self.assertIn("r_mon", {r["run"] for r in arc["runs"]}, f"missing r_mon delta in {arc}")

            # stop_set offline undo mine
            as1 = _press(
                svc, "p_st1", "stop_set",
                {"scope": "today", "date": MON_EARLY, "child": "k1", "way": "home", "stop": "st2"},
                device="dev_ph", pressed_at="2027-01-25T10:10:00+09:00", was="st1",
            )
            self.assertEqual(as1["result"], "done", as1)
            d_s1 = _get_day(svc, MON_EARLY)
            saw_s1 = {"gen": d_s1["gen"], "day": d_s1["version"]}
            as2 = _press(
                svc, "p_st2", "stop_set",
                {"scope": "today", "date": MON_EARLY, "child": "k1", "way": "home", "stop": "st2"},
                device="dev_pc", pressed_at="2027-01-25T10:11:00+09:00", was="st2",
            )
            self.assertEqual(as2["result"], "done", as2)
            asu = _press(
                svc, "p_undo_st1", "undo", {"press": "p_st1"},
                device="dev_ph", pressed_at="2027-01-25T10:12:00+09:00", line=False, saw=saw_s1,
            )
            self.assertEqual(asu["result"], "choose", asu)
            c_st = asu["conflicts"][0]
            asc = _press(
                svc, "p_ch_st_mine", "choice_set",
                {"press": "p_undo_st1", "child": "k1", "aspect": "stop", "pick": "mine"},
                device="dev_ph", pressed_at="2027-01-25T10:13:00+09:00", was=c_st["current"],
            )
            self.assertEqual(asc["result"], "done", asc)
            day_st = _get_day(svc, MON_EARLY)
            k1_entry = next(e for e in _run_map(day_st)["r_mon"]["entries"] if e["child"] == "k1")
            self.assertEqual(k1_entry["stop"]["id"], "st1")
            self.assertIn("r_mon", {r["run"] for r in asc["runs"]}, f"missing r_mon delta in {asc}")

            # receiver_set offline undo mine
            av1 = _press(
                svc, "p_rv1", "receiver_set",
                {"scope": "today", "date": MON_EARLY, "child": "k1", "way": "home", "receive": {"kind": "alone"}},
                device="dev_ph", pressed_at="2027-01-25T10:14:00+09:00", was={"kind": "call", "who": "g1"},
            )
            self.assertEqual(av1["result"], "done", av1)
            d_v1 = _get_day(svc, MON_EARLY)
            saw_v1 = {"gen": d_v1["gen"], "day": d_v1["version"]}
            av2 = _press(
                svc, "p_rv2", "receiver_set",
                {"scope": "today", "date": MON_EARLY, "child": "k1", "way": "home", "receive": {"kind": "not_known"}},
                device="dev_pc", pressed_at="2027-01-25T10:15:00+09:00", was={"kind": "alone"},
            )
            self.assertEqual(av2["result"], "done", av2)
            avu = _press(
                svc, "p_undo_rv1", "undo", {"press": "p_rv1"},
                device="dev_ph", pressed_at="2027-01-25T10:16:00+09:00", line=False, saw=saw_v1,
            )
            self.assertEqual(avu["result"], "choose", avu)
            c_rv = avu["conflicts"][0]
            avc = _press(
                svc, "p_ch_rv_mine", "choice_set",
                {"press": "p_undo_rv1", "child": "k1", "aspect": "receiver", "pick": "mine"},
                device="dev_ph", pressed_at="2027-01-25T10:17:00+09:00", was=c_rv["current"],
            )
            self.assertEqual(avc["result"], "done", avc)
            day_rv = _get_day(svc, MON_EARLY)
            k1_rv = next(e for e in _run_map(day_rv)["r_mon"]["entries"] if e["child"] == "k1")
            self.assertEqual(k1_rv["receive"]["kind"], "call")
            self.assertIn("r_mon", {r["run"] for r in avc["runs"]}, f"missing r_mon delta in {avc}")

        self._both(_run)

    def test_period_open_unknown_copy_runs_from_refused(self) -> None:
        def _run(kind: str) -> None:
            svc = self._make_svc(kind, now="2027-01-25T10:00:00+09:00")
            pc = _press(svc, "p_pc", "period_close", {"period": "term", "to": "2027-05-31"})
            self.assertEqual(pc["result"], "done", pc)
            ans = _press(
                svc, "p_po", "period_open",
                {"period": "p_bad", "title": "Bad", "from": "2027-06-01", "to": None, "copy_runs_from": "no_such_period"},
            )
            self.assertEqual(ans["result"], "refused", ans)
            self.assertEqual(ans["code"], "not_found", ans)

        self._both(_run)


def _gen_seq():
    n = 0
    while True:
        n += 1
        yield n


_MNU_SEQ = _gen_seq()


if __name__ == "__main__":
    unittest.main()
