"""Fault-injection tests proving studio/contract/cases/*.json catches faults a..x (minus g) and s1..s9.

Each fault is injected by a small Service subclass or by replacing one function
in studio.fake.rules / studio.fake.service (never via any switch in product code).
The helper plays ONLY the named case and requires the exact step and path.
"""

from __future__ import annotations

import copy
import unittest
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Iterator

import studio.rules as rules
import studio.fake.service as service_mod
from studio.contract.check import load_schema
from studio.contract.play import load_case_files, play_case
from studio.fake.service import Service


@contextmanager
def _patch_attr(obj: Any, name: str, replacement: Any) -> Iterator[None]:
    orig = getattr(obj, name)
    setattr(obj, name, replacement)
    try:
        yield
    finally:
        setattr(obj, name, orig)


class FaultCatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = load_schema()
        cls.cases = load_case_files()
        cls.cases_by_id = {c["id"]: c for c in cls.cases}
        cls._baseline_ok: dict[str, bool] = {}

    def _assert_fault_caught(
        self,
        fault_label: str,
        named_case: str,
        expected_step: int,
        expected_path: str,
        make_service: Callable[[], Service],
        patch_ctx: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        """Verify named_case passes without the fault, then fails at expected_step/path with it."""
        case = self.cases_by_id[named_case]
        if named_case not in self._baseline_ok:
            base_res = play_case(self._plain(), case, schema=self.schema)
            self._baseline_ok[named_case] = bool(base_res["ok"])
            self.assertTrue(
                base_res["ok"],
                f"baseline {named_case} FAILED without fault {fault_label}: step {base_res.get('step')} ({base_res.get('path')} {base_res.get('code')})",
            )
        else:
            self.assertTrue(self._baseline_ok[named_case], f"baseline {named_case} is not green")

        svc = make_service()
        if patch_ctx is not None:
            with patch_ctx():
                res = play_case(svc, case, schema=self.schema)
        else:
            res = play_case(svc, case, schema=self.schema)

        self.assertFalse(
            res["ok"],
            f"fault {fault_label} was NOT caught by {named_case}",
        )
        self.assertNotEqual(
            res.get("code"),
            "http_status:500",
            f"fault {fault_label} in {named_case} failed with http_status:500",
        )
        self.assertEqual(
            res["step"],
            expected_step,
            f"fault {fault_label} in {named_case} failed at step {res['step']} ({res['path']} {res['code']}), expected {expected_step}",
        )
        self.assertEqual(
            res["path"],
            expected_path,
            f"fault {fault_label} in {named_case} step {res['step']} failed at path {res['path']} ({res['code']}), expected {expected_path}",
        )
        return res

    def _plain(self) -> Service:
        return Service(schema=self.schema, open_all_actions=True)

    def test_fault_a_copied_list_counts_as_told(self) -> None:
        class FaultyService(Service):
            def _act_list_handed(self, pid, inp, online, press_ts, actor):
                ans, meta = super()._act_list_handed(pid, inp, online, press_ts, actor)
                if ans["result"] == "done":
                    for iss in self._issues:
                        if iss["issue"] == inp["issue"]:
                            iss["given_at"] = rules.format_ts(press_ts)
                return ans, meta

        self._assert_fault_caught(
            "a",
            "m16_1_happy",
            2,
            "$.runs[?run=mon-r04].told.state",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_b_given_closes_late_change(self) -> None:
        orig = rules._resolve_run_has_state

        def patched(
            run_id, van_id, date_str, period_id, weekday, issues, periods,
            places_by_id, guardians_by_id, link_map, deleted_children, **kwargs,
        ):
            has, told, last_known_has, last_known_at, old_has = orig(
                run_id, van_id, date_str, period_id, weekday, issues, periods,
                places_by_id, guardians_by_id, link_map, deleted_children, **kwargs,
            )
            if has is not None:
                h_ts = rules.parse_ts(has["time"])
                if last_known_at is None or h_ts > last_known_at:
                    return has, told, has, h_ts, old_has
            return has, told, last_known_has, last_known_at, old_has

        self._assert_fault_caught(
            "b",
            "c9_late_call_1655",
            3,
            "$.runs[?run=mon-r14].needs",
            self._plain,
            lambda: _patch_attr(rules, "_resolve_run_has_state", patched),
        )

    def test_fault_c_one_driver_answer_for_other_van(self) -> None:
        def patched(issue: dict[str, Any], van_id: str) -> dict[str, Any] | None:
            known = issue.get("known", [])
            return known[-1] if known else None

        self._assert_fault_caught(
            "c",
            "two_runs_two_vans_one_text",
            5,
            "$.runs[?run=mon-r11].told.state",
            self._plain,
            lambda: _patch_attr(rules, "_issue_known_for_van", patched),
        )

    def test_fault_d_run_asks_after_over(self) -> None:
        orig = rules.compute_run_phase

        def patched(*args, **kwargs):
            p = orig(*args, **kwargs)
            return "late" if p == "over" else p

        self._assert_fault_caught(
            "d",
            "m16_1_never_pasted",
            4,
            "$.runs[?run=mon-r04].needs",
            self._plain,
            lambda: _patch_attr(rules, "compute_run_phase", patched),
        )

    def test_fault_e_not_called_person_stands_as_receiver(self) -> None:
        self._assert_fault_caught(
            "e",
            "c10_grandmother_new_not_called",
            3,
            "$.runs[?run=mon-r14].entries[?child=c16].receive.kind",
            self._plain,
            lambda: _patch_attr(
                rules, "_mask_not_called_receiver", lambda child_id, receive, link_map: receive
            ),
        )

    def test_fault_f_not_arrived_before_arrivals_used(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                saved = self._arrivals_used
                self._arrivals_used = True
                try:
                    return super()._compute_day_snapshot(date_str, now_dt)
                finally:
                    self._arrivals_used = saved

        self._assert_fault_caught(
            "f",
            "no_not_arrived_before_arrivals_used",
            0,
            "$.children[?child=c01].attention",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_h_arrival_time_instead_of_press_time(self) -> None:
        class FaultyService(Service):
            def _process_press_internal(self, device_id, role, body, recorded_at, *, record):
                b = copy.deepcopy(body)
                b["pressed_at"] = rules.format_ts(recorded_at)
                b["clock_off"] = 0
                return super()._process_press_internal(
                    device_id, role, b, recorded_at, record=record
                )

        self._assert_fault_caught(
            "h",
            "came_1525_arrives_2010_and_undo",
            3,
            "$.children[?child=c01].came_at",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_i_clock_off_ignored(self) -> None:
        self._assert_fault_caught(
            "i",
            "clock_off_changes_order",
            7,
            "$.runs[?run=mon-r14].has.issue",
            self._plain,
            lambda: _patch_attr(
                service_mod, "true_moment", lambda pressed_at, clock_off: rules.parse_ts(pressed_at)
            ),
        )

    def test_fault_j_restore_gives_cut_off_device_back(self) -> None:
        class FaultyService(Service):
            def restore(self, target_time: str):
                self._must_not_undo_cut_offs.clear()
                return super().restore(target_time)

        self._assert_fault_caught(
            "j",
            "cutoff_then_restore",
            3,
            "$.devices[?device=phone].state",
            lambda: FaultyService(schema=self.schema, open_all_actions=True),
        )

    def test_fault_k_waiting_device_may_write(self) -> None:
        class FaultyService(Service):
            def _dispatch(self, device_id, method, base_path, query, body, role):
                if method == "POST" and base_path == "/api/press":
                    dev = self._find_device(device_id)
                    if dev is not None and dev["state"] == "waiting":
                        eff_role = role if role is not None else "head"
                        ans = self._process_press_internal(
                            device_id, eff_role, body, self._current_now(), record=True
                        )
                        return 200, ans
                return super()._dispatch(device_id, method, base_path, query, body, role)

        self._assert_fault_caught(
            "k",
            "waiting_device_cannot_write",
            1,
            "$.result",
            lambda: FaultyService(schema=self.schema, open_all_actions=True),
        )

    def test_fault_l_pc_stays_approved_after_restore(self) -> None:
        class FaultyService(Service):
            def restore(self, target_time: str):
                res = super().restore(target_time)
                pc = self._find_device("pc")
                if pc is not None:
                    pc["state"] = "approved"
                return res

        self._assert_fault_caught(
            "l",
            "cutoff_and_waiting_after_restore",
            5,
            "$",
            lambda: FaultyService(schema=self.schema, open_all_actions=True),
        )

    def test_fault_m_period_runs_through_holidays(self) -> None:
        def patched(periods: list[dict[str, Any]], date_str: str) -> dict[str, Any] | None:
            return periods[0] if periods else None

        self._assert_fault_caught(
            "m",
            "holiday_day_no_term_rides",
            0,
            "$.period",
            self._plain,
            lambda: _patch_attr(rules, "period_for_date", patched),
        )

    def test_fault_n1_same_child_joins_without_press(self) -> None:
        class FaultyService(Service):
            def _act_same_child(self, pid, inp, recorded_at):
                forced = dict(inp)
                forced["decided"] = True
                return super()._act_same_child(pid, forced, recorded_at)

        self._assert_fault_caught(
            "n1",
            "same_child_phone_pc_no_auto_join",
            9,
            "$.result",
            lambda: FaultyService(schema=self.schema, open_all_actions=True),
        )

    def test_fault_n2_same_child_done_joins_nothing(self) -> None:
        class FaultyService(Service):
            def _act_same_child(self, pid, inp, recorded_at):
                if not inp["decided"]:
                    return {"press": pid, "result": "refused", "code": "decision_required"}, {}
                return {
                    "press": pid,
                    "result": "done",
                    "scope": "from_date",
                    "day": 0,
                    "runs": [],
                    "undo": False,
                }, {}

        self._assert_fault_caught(
            "n2",
            "same_child_phone_pc_no_auto_join",
            12,
            "$.children[?child=c_ph_dup]",
            lambda: FaultyService(schema=self.schema, open_all_actions=True),
        )

    def test_fault_o_offline_overwrites_without_choice(self) -> None:
        class FaultyService(Service):
            def _act_receiver_set(self, pid, inp, was, online, press_ts, recorded_at):
                if inp["scope"] == "today":
                    before = self._compute_day_snapshot(inp["date"])
                    cid = self._resolve_alias(inp["child"])
                    cs = next((c for c in before["children"] if c["child"] == cid), None)
                    if cs is not None:
                        was = service_mod._receiver_to_input(cs["receive"])
                return super()._act_receiver_set(pid, inp, was, online, press_ts, recorded_at)

        self._assert_fault_caught(
            "o",
            "m16_2_case_a_pc_choose",
            1,
            "$.result",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_p_all_children_wait_on_one_conflict(self) -> None:
        class FaultyService(Service):
            def _act_ride_set(self, pid, inp, was, online, press_ts, recorded_at):
                ans, meta = super()._act_ride_set(pid, inp, was, online, press_ts, recorded_at)
                if ans["result"] == "choose":
                    self._day_changes = [ch for ch in self._day_changes if ch["press"] != pid]
                    ans["runs"] = []
                return ans, meta

        self._assert_fault_caught(
            "p",
            "choice_stays_and_partial_conflict",
            4,
            "$.children[?child=c03].home.run",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_q_ride_set_without_stop_receive_empties_them(self) -> None:
        class FaultyService(Service):
            def _act_ride_set(self, pid, inp, was, online, press_ts, recorded_at):
                patched_inp = dict(inp)
                if "stop" not in patched_inp:
                    patched_inp["stop"] = None
                if "receive" not in patched_inp:
                    patched_inp["receive"] = {"kind": "not_known"}
                return super()._act_ride_set(pid, patched_inp, was, online, press_ts, recorded_at)

        self._assert_fault_caught(
            "q",
            "row6_over_capacity",
            1,
            "$.children[?child=c02].stop.id",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_r_moved_departure_time_asks_nothing(self) -> None:
        def patched(computed_entries, computed_leaves, has, *, computed_van=None, cancelled=False, date_str=None):
            if has is None:
                return True if cancelled else len(computed_entries) > 0
            if cancelled:
                if date_str is not None and has["from_date"] == date_str and len(has["entries"]) == 0:
                    return False
                return True
            comp_set = sorted(rules._entry_key(e) for e in computed_entries)
            has_set = sorted(rules._entry_key(e) for e in has["entries"])
            return comp_set != has_set

        self._assert_fault_caught(
            "r",
            "run_moved_into_late_line",
            1,
            "$.runs[?run=mon-r14].needs",
            self._plain,
            lambda: _patch_attr(rules, "entries_differ", patched),
        )

    def test_fault_s_weekday_confirm_ignores_digest(self) -> None:
        class FaultyService(Service):
            def _act_weekday_confirm(self, pid, inp, press_ts):
                if not inp["preview"]:
                    prev_inp = dict(inp)
                    prev_inp["preview"] = True
                    prev_inp["digest"] = None
                    prev_ans, _ = super()._act_weekday_confirm(pid, prev_inp, press_ts)
                    if prev_ans["result"] == "done":
                        forced = dict(inp)
                        forced["digest"] = prev_ans["preview"]["digest"]
                        return super()._act_weekday_confirm(pid, forced, press_ts)
                return super()._act_weekday_confirm(pid, inp, press_ts)

        self._assert_fault_caught(
            "s",
            "two_confirmations_one_day",
            4,
            "$.result",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_t_today_change_reaches_next_week(self) -> None:
        class FaultyService(Service):
            def _apply_action(self, *, pid, action, inp, was, online, press_ts, recorded_at, actor, saw):
                ans, meta = super()._apply_action(
                    pid=pid, action=action, inp=inp, was=was, online=online,
                    press_ts=press_ts, recorded_at=recorded_at, actor=actor, saw=saw,
                )
                if action == "child_absent" and ans["result"] == "done":
                    self._day_changes.append(
                        {
                            "seq": self._next_seq(),
                            "press": pid,
                            "date": rules.date_add_days(inp["date"], 7),
                            "child": self._resolve_alias(inp["child"]),
                            "aspect": "presence",
                            "value": "absent",
                            "at": press_ts,
                            "who_said": inp.get("who_said"),
                        }
                    )
                return ans, meta

        self._assert_fault_caught(
            "t",
            "m16_1_happy",
            7,
            "$.children[?child=c01].presence",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_u_held_always_in_database(self) -> None:
        class FaultyService(Service):
            def _dispatch(self, device_id, method, base_path, query, body, role):
                if method == "POST" and base_path == "/api/held":
                    dev, _, err = self._auth_device(device_id, role)
                    if err is not None:
                        return err
                    return 200, {
                        "contract": 2,
                        "held": [{"press": p, "state": "in_database"} for p in body["presses"]],
                    }
                return super()._dispatch(device_id, method, base_path, query, body, role)

        self._assert_fault_caught(
            "u",
            "held_in_database_and_in_copy",
            1,
            "$.held[?press=p_h_unsent].state",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_v_press_sent_twice_counts_twice(self) -> None:
        class FaultyService(Service):
            def _process_press_internal(self, device_id, role, body, recorded_at, *, record):
                pid = body["press"]
                existing = self._press_records.get(pid)
                if existing is not None and service_mod._json_value_equal(
                    existing["canonical"], service_mod._canonical_press_content(body)
                ):
                    self._press_records.pop(pid, None)
                return super()._process_press_internal(
                    device_id, role, body, recorded_at, record=record
                )

        self._assert_fault_caught(
            "v",
            "p2_replay_and_press_conflict",
            1,
            "$.result",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_w_day_hides_hard_warnings(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                day["attention"] = [a for a in day["attention"] if a["kind"] != "hard"]
                return day

        self._assert_fault_caught(
            "w",
            "row1_no_way_home_does_not_block",
            2,
            "$.attention[?code=no_way_home].kind",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_x_repeated_press_accepted_with_other_content(self) -> None:
        class FaultyService(Service):
            def _process_press_internal(self, device_id, role, body, recorded_at, *, record):
                pid = body["press"]
                existing = self._press_records.get(pid)
                if existing is not None and not service_mod._json_value_equal(
                    existing["canonical"], service_mod._canonical_press_content(body)
                ):
                    self._press_records.pop(pid, None)
                return super()._process_press_internal(
                    device_id, role, body, recorded_at, record=record
                )

        self._assert_fault_caught(
            "x",
            "p2_replay_and_press_conflict",
            2,
            "$.result",
            lambda: FaultyService(schema=self.schema),
        )

    # --- Nine survivor faults from the reading of the whole ---

    def test_fault_s1_today_stop_becomes_usual(self) -> None:
        class FaultyService(Service):
            def _act_stop_set(self, pid, inp, was, online, press_ts, recorded_at):
                forced = dict(inp)
                if forced["scope"] == "today":
                    forced["scope"] = "from_date"
                    forced["weekdays"] = ["mon"]
                return super()._act_stop_set(pid, forced, was, online, press_ts, recorded_at)

        self._assert_fault_caught(
            "s1",
            "today_beside_holiday_and_from_date",
            3,
            "$.runs[?run=mon-r08].entries[?child=c02].stop.id",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s2_moved_child_stays_on_old_van(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                if date_str == "2027-01-11":
                    r11 = next((r for r in day["runs"] if r["run"] == "mon-r11"), None)
                    if r11 is not None and not any(e["child"] == "c05" for e in r11["entries"]):
                        r11["entries"].append(
                            {
                                "child": "c05",
                                "stop": {"id": "pl05", "label": "솔빛아파트 후문"},
                                "receive": {"kind": "alone", "source": "table"},
                                "source": "table",
                                "fresh": False,
                            }
                        )
                return day

        self._assert_fault_caught(
            "s2",
            "ready_list_window_and_changes",
            7,
            "$.runs[?run=mon-r11].entries[*].child",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s3_changed_stop_not_a_difference(self) -> None:
        orig = rules.entries_differ

        def patched(computed_entries, computed_leaves, has, *, computed_van=None, cancelled=False, date_str=None):
            stripped = [dict(e, stop=None) for e in computed_entries]
            if has is not None:
                has = dict(has, entries=[dict(e, stop=None) for e in has["entries"]])
            return orig(stripped, computed_leaves, has, computed_van=computed_van, cancelled=cancelled, date_str=date_str)

        self._assert_fault_caught(
            "s3",
            "f07b_from_now_on_late_asks",
            0,
            "$.runs[?run=mon-r14].needs",
            self._plain,
            lambda: _patch_attr(rules, "entries_differ", patched),
        )

    def test_fault_s4_late_stop_change_asks_nothing(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                for r in day["runs"]:
                    if r["run"] == "mon-r14":
                        r["needs"] = [n for n in r["needs"] if n != "ask_driver"]
                return day

        self._assert_fault_caught(
            "s4",
            "f07b_from_now_on_late_asks",
            0,
            "$.runs[?run=mon-r14].needs",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s5_late_receiver_change_asks_nothing(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                for r in day["runs"]:
                    if r["run"] == "mon-r10":
                        r["needs"] = [n for n in r["needs"] if n != "ask_driver"]
                return day

        self._assert_fault_caught(
            "s5",
            "f01_change_after_departure_asks",
            2,
            "$.runs[?run=mon-r10].needs",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s6_late_pickup_change_asks_nothing(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                for r in day["runs"]:
                    if r["way"] == "in":
                        r["needs"] = [n for n in r["needs"] if n != "ask_driver"]
                return day

        self._assert_fault_caught(
            "s6",
            "f01_change_after_departure_asks",
            0,
            "$.runs[?run=mon-r04].needs",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s7_ready_list_hides_added_child(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                for rr in day.get("ready_now", []):
                    rr["changed_since"] = [
                        ch for ch in rr["changed_since"] if ch["change"] != "in"
                    ]
                return day

        self._assert_fault_caught(
            "s7",
            "ready_list_window_and_changes",
            7,
            "$.ready_now[?run=mon-r10].changed_since[?child=c05].change",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s8_comes_after_all_forgets_today_stop(self) -> None:
        class FaultyService(Service):
            def _act_presence(self, pid, action, inp, was, online, press_ts, recorded_at):
                ans, meta = super()._act_presence(pid, action, inp, was, online, press_ts, recorded_at)
                if action == "child_back" and ans["result"] == "done":
                    cid = self._resolve_alias(inp["child"])
                    self._day_changes = [
                        ch
                        for ch in self._day_changes
                        if not (ch["date"] == inp["date"] and ch["child"] == cid and ch["aspect"] == "stop")
                    ]
                return ans, meta

        self._assert_fault_caught(
            "s8",
            "m16_1_called_again_1355",
            6,
            "$.runs[?run=mon-r10].entries[?child=c01].stop.id",
            lambda: FaultyService(schema=self.schema),
        )

    def test_fault_s9_undo_of_ride_stop_receiver_does_nothing(self) -> None:
        class FaultyService(Service):
            def _act_undo(self, pid, inp, online, press_ts):
                rec = self._press_records.get(inp["press"])
                if rec is not None and rec["action"] in ("ride_set", "stop_set", "receiver_set"):
                    return {
                        "press": pid,
                        "result": "done",
                        "scope": "today",
                        "day": self._day_versions.get(rec["input"]["date"], 0),
                        "runs": [],
                        "undo": False,
                    }, {}
                return super()._act_undo(pid, inp, online, press_ts)

        self._assert_fault_caught(
            "s9",
            "f08_undo_built_and_refused",
            7,
            "$.runs[?run=mon-r10].entries[?child=c01].stop.id",
            lambda: FaultyService(schema=self.schema, open_all_actions=True),
        )

    def test_fault_van_gone_fades_at_end(self) -> None:
        class FaultyService(Service):
            def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None):
                day = super()._compute_day_snapshot(date_str, now_dt)
                over_runs = {r["run"] for r in day["runs"] if r["phase"] == "over"}
                if over_runs:
                    dropped_children = {
                        a["child"]
                        for a in day["attention"]
                        if a["code"] == "van_gone" and a["run"] in over_runs and a["child"] is not None
                    }
                    day["attention"] = [
                        a
                        for a in day["attention"]
                        if not (a["code"] == "van_gone" and a["run"] in over_runs)
                    ]
                    for ch in day["children"]:
                        if ch["child"] in dropped_children:
                            ch["attention"] = [c for c in ch["attention"] if c != "van_gone"]
                    for r in day["runs"]:
                        if r["run"] in over_runs:
                            r["needs"] = [n for n in r["needs"] if n != "ask_driver"]
                return day

        self._assert_fault_caught(
            "van_gone_fades",
            "van_gone_stands_after_end",
            2,
            "$.children[?child=c05].attention",
            lambda: FaultyService(schema=self.schema),
        )


if __name__ == "__main__":
    unittest.main()
