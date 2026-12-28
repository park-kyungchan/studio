"""Tests for studio/contract/cases/*.json and studio/contract/play.py."""

from __future__ import annotations

import datetime
import json
import os
import re
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from studio.contract.check import load_schema, validate
from studio.contract.play import (
    CONTRACT_DIR,
    DEFAULT_CASES_DIR,
    HttpAdapter,
    check_assertions,
    format_result,
    load_case_files,
    play_case,
    resolve_path,
)

PHONE_RE = re.compile(r"\b0\d{1,3}-\d{3,4}-\d{4}\b")


def _find_case(case_id: str) -> dict[str, Any]:
    for case in load_case_files(DEFAULT_CASES_DIR):
        if case["id"] == case_id:
            return case
    raise KeyError(f"case not found: {case_id}")


class _MinimalStandIn:
    """Tiny scriptable stand-in supporting reset/at/request/restore/host."""

    def __init__(self, handler, host_handler=None):
        self._handler = handler
        self._host_handler = host_handler
        self.academy: dict[str, Any] | None = None
        self.now: str = ""
        self.gen: int = 1
        self.press_seen: dict[str, dict[str, Any]] = {}
        self.absent_today: dict[str, set[str]] = {}
        self.told_state: dict[str, str] = {}
        self.has_excluded: dict[str, set[str]] = {}
        self.last_issue: dict[str, str] = {}

    def reset(self, academy: dict[str, Any], now: str) -> None:
        self.academy = academy
        self.now = now
        self.gen = 1
        self.press_seen = {}
        self.absent_today = {}
        self.told_state = {}
        self.has_excluded = {}
        self.last_issue = {}

    def at(self, time: str) -> None:
        self.now = time

    def restore(self, time: str) -> dict[str, Any]:
        self.gen += 1
        self.now = time
        return {"gen": self.gen}

    def host(self, act: dict[str, Any]) -> Any:
        if self._host_handler is not None:
            return self._host_handler(self, act)
        return {"ok": True}

    def request(self, device: str, method: str, path: str, body: Any = None) -> Any:
        return self._handler(self, device, method, path, body)


def _day_payload(state: _MinimalStandIn, date: str, *, include_c01_next_week: bool = True, c17_presence: str = "expected") -> dict[str, Any]:
    assert state.academy is not None
    weekday = {
        "2027-01-04": "mon",
        "2027-01-11": "mon",
        "2027-01-18": "mon",
        "2027-02-01": "mon",
        "2027-02-08": "mon",
        "2027-02-15": "mon",
        "2027-01-13": "wed",
        "2027-01-20": "wed",
        "2027-02-10": "wed",
    }.get(date, "mon")
    absent = state.absent_today.get(date, set())
    if not include_c01_next_week and date == "2027-02-15":
        absent = absent | {"c01"}

    runs = []
    for r in state.academy["runs"]:
        if r["period"] != "term-2027-1" or r["weekday"] != weekday:
            continue
        rid = r["run"]
        entries = []
        has_entries = []
        excl = state.has_excluded.get(rid, set())
        for ride in state.academy["usual_rides"]:
            if ride["period"] == "term-2027-1" and ride["weekday"] == weekday and ride["run"] == rid:
                cid = ride["child"]
                entry = {
                    "child": cid,
                    "stop": {"id": ride["stop"], "label": "정류장"} if ride["stop"] else None,
                    "receive": ride["receive"],
                    "source": ride["source"],
                    "fresh": False,
                }
                if cid not in absent:
                    entries.append(entry)
                if cid not in excl:
                    has_entries.append(entry)
        needs = ["give"] if any(e["child"] not in {h["child"] for h in has_entries} for e in entries) or any(
            h["child"] not in {e["child"] for e in entries} for h in has_entries
        ) else []
        told = None
        if rid in state.told_state:
            told = {
                "issue": state.last_issue.get(rid, "is_01"),
                "state": state.told_state[rid],
                "time": state.now,
            }
        has = None
        if rid in state.last_issue or rid in ("mon-r04", "mon-r10"):
            has = {
                "issue": state.last_issue.get(rid, "seed"),
                "van": r["van"],
                "leaves": r["leaves"],
                "entries": has_entries,
                "time": state.now,
                "from_date": "2027-02-08" if state.has_excluded.get(rid) else "2027-02-01",
            }
        runs.append(
            {
                "run": rid,
                "van": r["van"],
                "way": r["way"],
                "leaves": r["leaves"],
                "ends": r["ends"],
                "cancelled": False,
                "missed": False,
                "state": "usual",
                "phase": "open",
                "version": 1,
                "entries": entries,
                "needs": needs,
                "proposal": None,
                "told": told,
                "has": has,
                "ready_snapshot": None,
            }
        )

    children = []
    for c in state.academy["children"]:
        cid = c["child"]
        pres = "absent" if cid in absent else (c17_presence if cid == "c17" else "expected")
        children.append(
            {
                "child": cid,
                "label": c["label"],
                "tell": c["tell"],
                "presence": pres,
                "came_at": None,
                "came_press": None,
                "in": {"mode": "run", "run": "mon-r04" if cid == "c01" else None},
                "home": {"mode": "run", "run": "mon-r10" if cid == "c01" else None},
                "stop": {"id": "pl01", "label": "정류장"},
                "receive": {"kind": "alone", "source": "table"},
                "today_only": [],
                "fresh": False,
                "attention": [],
                "provisional": c["provisional"],
            }
        )

    return {
        "contract": 2,
        "date": date,
        "weekday": weekday,
        "period": "term-2027-1",
        "closed": None,
        "plan": {"in": "usual", "home": "usual"},
        "gen": state.gen,
        "version": 1,
        "runs": runs,
        "children": children,
        "attention": [],
        "issues": [],
        "proposals": [],
        "choices": [],
        "ready_now": _ready_payload(state)["runs"],
        "presses": [],
        "unknown_self_count": 0,
    }


def _ready_payload(state: _MinimalStandIn) -> dict[str, Any]:
    assert state.academy is not None
    absent = state.absent_today.get("2027-02-08", set())
    children = [
        {"child": ride["child"], "label": "아이", "tell": None}
        for ride in state.academy["usual_rides"]
        if ride["period"] == "term-2027-1" and ride["weekday"] == "mon" and ride["run"] == "mon-r10" and ride["child"] not in absent
    ]
    return {
        "contract": 2,
        "as_of": state.now,
        "date": "2027-02-08",
        "gen": state.gen,
        "runs": [
            {
                "run": "mon-r10",
                "van": "v2",
                "number": "12가 3402",
                "leaves": "15:50",
                "phase": "ready",
                "ready_at": state.now,
                "children": children,
                "changed_since": [],
            }
        ],
    }


class CaseSuiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = load_schema()
        cls.case_files = sorted(DEFAULT_CASES_DIR.glob("*.json"))
        cls.cases = load_case_files(DEFAULT_CASES_DIR)

    def test_all_case_files_valid_and_unique_ids(self) -> None:
        self.assertGreaterEqual(len(self.case_files), 9)
        seen_ids: set[str] = set()
        for fp in self.case_files:
            raw = fp.read_text(encoding="utf-8")
            for phone in PHONE_RE.findall(raw):
                self.assertRegex(phone, r"^010-0000-[0-9]{4}$", f"non-invented phone in {fp.name}")
            doc = json.loads(raw)
            if fp.name == "text.json":
                self.assertEqual(validate(doc, "#/$defs/text_case_file", schema=self.schema), [], fp.name)
                for case in doc["cases"]:
                    self.assertNotIn(case["id"], seen_ids, f"duplicate case id {case['id']}")
                    seen_ids.add(case["id"])
                continue
            self.assertEqual(validate(doc, "#/$defs/case_file", schema=self.schema), [], fp.name)
            for case in doc["cases"]:
                self.assertNotIn(case["id"], seen_ids, f"duplicate case id {case['id']}")
                seen_ids.add(case["id"])
                academy_path = CONTRACT_DIR / case["start"]["academy"]
                self.assertTrue(academy_path.is_file(), f"missing academy {academy_path}")

    def test_every_action_and_result_covered(self) -> None:
        expected_actions = {
            self.schema["$defs"][b["$ref"].split("/")[-1]]["properties"]["action"]["const"]
            for b in self.schema["$defs"]["press"]["oneOf"]
        }
        expected_results = set(self.schema["$defs"]["press_result"]["enum"])

        seen_actions: set[str] = set()
        seen_results: set[str] = set()

        for case in self.cases:
            for seed in case["start"]["presses"]:
                seen_actions.add(seed["press"]["action"])
            for step in case["steps"]:
                if step["kind"] == "request" and isinstance(step.get("body"), dict) and "action" in step["body"]:
                    seen_actions.add(step["body"]["action"])
                for assertion in step.get("expect", []):
                    if assertion["path"] == "$.result":
                        if "eq" in assertion:
                            seen_results.add(assertion["eq"])
                        elif "one_of" in assertion:
                            seen_results.update(assertion["one_of"])

        self.assertEqual(sorted(expected_actions - seen_actions), [])
        self.assertEqual(sorted(expected_results - seen_results), [])

    def test_unique_run_ids_no_clock_back_and_valid_dates(self) -> None:
        academy = json.loads((CONTRACT_DIR / "invented" / "academy.json").read_text(encoding="utf-8"))
        run_ids = [r["run"] for r in academy["runs"]]
        self.assertEqual(len(run_ids), len(set(run_ids)), "duplicate run id in academy.json")

        bare_run_re = re.compile(r"^(?:r(?:0[1-9]|1[0-8])|wr0[1-6])$")
        date_re = re.compile(r"2027-\d{2}-\d{2}")
        term_children_by_wd: dict[str, set[str]] = {}
        for ride in academy["usual_rides"]:
            if ride["period"] == "term-2027-1":
                term_children_by_wd.setdefault(ride["weekday"], set()).add(ride["child"])
        known_children = {c["child"] for c in academy["children"]}

        def walk_strings(node: Any) -> list[str]:
            if isinstance(node, str):
                return [node]
            if isinstance(node, list):
                out: list[str] = []
                for x in node:
                    out.extend(walk_strings(x))
                return out
            if isinstance(node, dict):
                out = []
                for k, v in node.items():
                    if k in ("run", "path"):
                        out.extend(walk_strings(v))
                    elif isinstance(v, (dict, list)):
                        out.extend(walk_strings(v))
                return out
            return []

        for case in self.cases:
            cid = case["id"]
            with self.subTest(case=cid):
                prev = datetime.datetime.fromisoformat(case["start"]["time"])
                for idx, step in enumerate(case["steps"]):
                    cur = datetime.datetime.fromisoformat(step["at"])
                    self.assertGreaterEqual(cur, prev, f"{cid}[{idx}] clock went back")
                    prev = cur

                for s in walk_strings(case):
                    self.assertIsNone(bare_run_re.match(s), f"{cid} uses non-unique run id {s}")

                raw = json.dumps(case)
                for ds in set(date_re.findall(raw)):
                    d = datetime.date.fromisoformat(ds)
                    self.assertLess(d.weekday(), 5, f"{cid} uses weekend date {ds}")
                    if cid != "holiday_day_no_term_rides":
                        self.assertFalse(
                            datetime.date(2027, 1, 18) <= d <= datetime.date(2027, 1, 29),
                            f"{cid} collides with winter holidays on {ds}",
                        )

                # Every known child named in a term-day press rides/is enrolled on that weekday
                for src in [s["press"] for s in case["start"]["presses"]] + [
                    st["body"] for st in case["steps"]
                    if st["kind"] == "request" and isinstance(st.get("body"), dict) and "action" in st["body"]
                ]:
                    inp = src["input"]
                    if "date" in inp and src["action"] in ("child_absent", "child_back", "receiver_set", "stop_set"):
                        ds = inp["date"]
                        if "2027-01-18" <= ds <= "2027-01-29" or ds in ("2027-03-01", "2027-05-05"):
                            continue
                        wd = datetime.date.fromisoformat(ds).strftime("%a").lower()
                        ch = inp.get("child")
                        if ch in known_children:
                            self.assertIn(ch, term_children_by_wd.get(wd, set()), f"{cid}: {ch} does not come on {wd} ({ds})")

    def test_all_handed_over_lists_equal_computed(self) -> None:
        academy = json.loads((CONTRACT_DIR / "invented" / "academy.json").read_text(encoding="utf-8"))
        not_called_base = {(lk["child"], lk["person"]) for lk in academy["child_guardians"] if not lk["may_call"]}
        # Only presses whose case explicitly tests refusing a wrong/stale list
        intentional_diffs = {"p47st_01", "p42r4_hand_not_called"}

        def period_for(date_str: str) -> str | None:
            for p in academy["periods"]:
                for sp in p["spans"]:
                    if sp["from"] <= date_str and (sp["to"] is None or date_str <= sp["to"]):
                        return p["period"]
            return None

        def norm_recv(r: dict[str, Any]) -> tuple[str, str | None]:
            if r["kind"] == "call":
                who = r["who"]["id"] if isinstance(r["who"], dict) else r["who"]
                return ("call", who)
            return (r["kind"], None)

        def true_ts(press: dict[str, Any]) -> datetime.datetime:
            raw = datetime.datetime.fromisoformat(press["pressed_at"])
            return raw + datetime.timedelta(seconds=press.get("clock_off", 0))

        def compute_list(
            date_str: str,
            run_ids: set[str],
            absent: set[str],
            moved: dict[str, str],
            recv_ov: dict[str, dict[str, Any]],
            stop_ov: dict[str, str | None],
            not_called: set[tuple[str, str]],
        ) -> dict[tuple[str, str], tuple[str | None, tuple[str, str | None]]]:
            period = period_for(date_str)
            wd = datetime.date.fromisoformat(date_str).strftime("%a").lower()
            out: dict[tuple[str, str], tuple[str | None, tuple[str, str | None]]] = {}
            for ride in academy["usual_rides"]:
                if ride["period"] != period or ride["weekday"] != wd or ride["mode"] != "run":
                    continue
                cid = ride["child"]
                if cid in absent:
                    continue
                target_run = moved[cid] if (ride["way"] == "home" and cid in moved) else ride["run"]
                if target_run not in run_ids:
                    continue
                recv = norm_recv(recv_ov[cid]) if (ride["way"] == "home" and cid in recv_ov) else norm_recv(ride["receive"])
                if recv[0] == "call" and (cid, recv[1]) in not_called:
                    recv = ("not_known", None)
                stop = stop_ov[cid] if (ride["way"] == "home" and cid in stop_ov) else ride["stop"]
                out[(target_run, cid)] = (stop, recv)
            for cid, target_run in moved.items():
                if cid in absent or target_run not in run_ids:
                    continue
                if (target_run, cid) in out:
                    continue
                recv = norm_recv(recv_ov[cid]) if cid in recv_ov else ("not_known", None)
                if recv[0] == "call" and (cid, recv[1]) in not_called:
                    recv = ("not_known", None)
                stop = stop_ov.get(cid)
                out[(target_run, cid)] = (stop, recv)
            return out

        for case in self.cases:
            cid = case["id"]
            with self.subTest(case=cid):
                presses: list[dict[str, Any]] = [s["press"] for s in case["start"]["presses"]]
                seen_ids: set[str] = {p["press"] for p in presses}
                for st in case["steps"]:
                    if st["kind"] == "request" and isinstance(st.get("body"), dict) and "action" in st["body"]:
                        p = st["body"]
                        if p["press"] in seen_ids:
                            continue
                        seen_ids.add(p["press"])
                        presses.append(p)

                # Sort by true press time so late-arriving offline presses are judged at their own time
                ordered = sorted(presses, key=true_ts)
                absent: dict[str, set[str]] = {}
                moved: dict[str, dict[str, str]] = {}
                recv_ov: dict[str, dict[str, dict[str, Any]]] = {}
                stop_ov: dict[str, dict[str, str | None]] = {}
                not_called = set(not_called_base)

                by_id = {p["press"]: p for p in ordered}
                for p in ordered:
                    act = p["action"]
                    inp = p["input"]
                    if act == "undo":
                        tgt = by_id.get(inp["press"])
                        if tgt:
                            ta = tgt["action"]
                            ti = tgt["input"]
                            if ta == "child_absent":
                                absent.setdefault(ti["date"], set()).discard(ti["child"])
                            elif ta == "stop_set" and ti.get("scope") == "today" and ti["way"] == "home":
                                stop_ov.setdefault(ti["date"], {})[ti["child"]] = tgt["was"]
                            elif ta == "receiver_set" and ti.get("scope") == "today" and ti["way"] == "home":
                                recv_ov.setdefault(ti["date"], {})[ti["child"]] = tgt["was"]
                            elif ta == "ride_set" and ti.get("scope") == "today" and ti["way"] == "home":
                                for w in (tgt.get("was") or []):
                                    ch = w["child"]
                                    if w["mode"] == "run" and w["run"]:
                                        moved.setdefault(ti["date"], {})[ch] = w["run"]
                                    else:
                                        moved.setdefault(ti["date"], {}).pop(ch, None)
                                    stop_ov.setdefault(ti["date"], {})[ch] = w["stop"]
                                    recv_ov.setdefault(ti["date"], {})[ch] = w["receive"]
                        continue
                    if act == "child_absent":
                        absent.setdefault(inp["date"], set()).add(inp["child"])
                    elif act == "child_back":
                        absent.setdefault(inp["date"], set()).discard(inp["child"])
                    elif act == "ride_set" and inp.get("scope") == "today" and inp["way"] == "home" and inp["mode"] == "run":
                        for ch in inp["children"]:
                            moved.setdefault(inp["date"], {})[ch] = inp["run"]
                            if "stop" in inp:
                                stop_ov.setdefault(inp["date"], {})[ch] = inp["stop"]
                            if "receive" in inp:
                                recv_ov.setdefault(inp["date"], {})[ch] = inp["receive"]
                    elif act == "receiver_set" and inp.get("scope") == "today" and inp["way"] == "home":
                        recv_ov.setdefault(inp["date"], {})[inp["child"]] = inp["receive"]
                    elif act == "stop_set" and inp.get("scope") == "today" and inp["way"] == "home":
                        stop_ov.setdefault(inp["date"], {})[inp["child"]] = inp["stop"]
                    elif act == "person_set" and inp.get("child"):
                        pair = (inp["child"], inp["person"])
                        if inp["may_call"]:
                            not_called.discard(pair)
                        else:
                            not_called.add(pair)
                    elif act in ("list_handed", "list_given", "driver_knows") and "entries" in inp:
                        if p["press"] in intentional_diffs:
                            continue
                        dt = inp["date"]
                        rids = {rt["run"] for rt in inp["runs"]}
                        expected = compute_list(
                            dt, rids,
                            absent.get(dt, set()),
                            moved.get(dt, {}),
                            recv_ov.get(dt, {}),
                            stop_ov.get(dt, {}),
                            not_called,
                        )
                        actual = {(e["run"], e["child"]): (e["stop"], norm_recv(e["receive"])) for e in inp["entries"]}
                        self.assertEqual(actual, expected, f"{cid} press {p['press']} list mismatch")

    def test_required_scenarios_present(self) -> None:
        ids = {c["id"] for c in self.cases}
        for required in (
            "m16_1_happy",
            "m16_1_never_pasted",
            "m16_1_called_again_1355",
            "m16_2_case_a",
            "m16_2_case_a_pc_choose",
            "m16_2_case_b",
            "c9_late_call_1655",
            "c10_grandmother_new_not_called",
            "r2_c2_late_window_2001_1959",
            "run_moved_into_late_line",
            "copied_never_pasted_week_later",
            "issue_1506_arrives_after_1510",
            "unmarked_aunt",
            "three_modes_term_holidays_term",
            "two_confirmations_one_day",
            "today_beside_holiday_and_from_date",
            "from_now_on_wed_leaves_mon_today",
            "row1_no_way_home_does_not_block",
            "row2_absent_then_came",
            "row3_receiver_unknown_does_not_block",
            "row4_receiver_not_called_clears",
            "row6_soft_run_overlap_and_place_new",
            "row6_not_arrived_for_van",
            "row6_over_capacity",
            "two_of_one_name",
            "same_child_phone_pc_no_auto_join",
            "enrolment_5_5_five_to_three",
            "not_pressed_never_becomes_absent",
            "came_1525_arrives_2010_and_undo",
            "p2_replay_and_press_conflict",
            "p3_offline_deleted_child_is_gone",
            "p4_fact_waits_for_missing_issue",
            "p6_p7_restore_gen_and_undo",
            "cutoff_then_restore",
            "phone_offline_pc_presses_then_restore",
            "keeper_cannot_decide",
            "no_not_arrived_before_arrivals_used",
            "run_moved_and_cancelled",
            "two_runs_two_vans_one_text",
            "clock_off_changes_order",
            "ready_list_window_and_changes",
            "online_absent_after_came_and_run_over",
            "undo_after_handed_asks_again",
            "quiet_after_copy_until_20min",
            "late_change_cancels_out",
            "held_in_database_and_in_copy",
            "offline_already_new_value_is_done",
            "cutoff_and_waiting_after_restore",
            "later_during_stop_all",
            "choice_stays_and_partial_conflict",
            "head_device_and_delete_rights",
            "holiday_day_no_term_rides",
            "f01_change_after_departure_asks",
            "f02_move_to_departed_van",
            "f03_bar_after_given_keeps_told",
            "f04_not_called_person_fetched_child",
            "f06_van_change_notifies_both",
            "f07a_answer_older_text_stays_open",
            "f07b_from_now_on_late_asks",
            "f08_undo_built_and_refused",
            "f10_usual_run_from_date",
            "f11_same_name_hard_warning",
            "f15a_absent_after_left_no_miss",
            "f15b_closed_and_undecided_holiday",
            "copy_twice_unconfirmed_both_runs",
            "undo_between_copy_and_paste",
            "undo_between_copy_and_paste_sent",
        ):
            self.assertIn(required, ids)

    def test_player_catches_five_wrong_stand_ins(self) -> None:
        def bug_left_on_one_run(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            if path == "/api/press" and body["action"] == "child_absent":
                return {
                    "press": body["press"],
                    "result": "done",
                    "scope": "today",
                    "day": 2,
                    "runs": [
                        {"run": "mon-r04", "version": 2, "out": ["c01"], "in": [], "needs": ["give"]},
                        {"run": "mon-r10", "version": 2, "out": [], "in": [], "needs": []},
                    ],
                    "undo": True,
                }
            return {"press": body["press"], "result": "done", "scope": "today", "day": 2, "runs": [], "undo": True}

        res1 = play_case(_MinimalStandIn(bug_left_on_one_run), _find_case("m16_1_happy"), schema=self.schema)
        self.assertFalse(res1["ok"])
        self.assertEqual(res1["step"], 0)
        self.assertIn("mon-r10", res1["path"])
        self.assertNotIn("누리", format_result(res1))

        def bug_next_week_touched(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            if path == "/api/press":
                act = body["action"]
                if act == "child_absent":
                    s.absent_today.setdefault(body["input"]["date"], set()).add(body["input"]["child"])
                    return {
                        "press": body["press"],
                        "result": "done",
                        "scope": "today",
                        "day": 2,
                        "runs": [
                            {"run": "mon-r04", "version": 2, "out": ["c01"], "in": [], "needs": ["give"]},
                            {"run": "mon-r10", "version": 2, "out": ["c01"], "in": [], "needs": ["give"]},
                        ],
                        "undo": True,
                    }
                if act == "list_handed":
                    for rt in body["input"]["runs"]:
                        s.told_state[rt["run"]] = "handed_over"
                        s.last_issue[rt["run"]] = body["input"]["issue"]
                elif act == "list_given" and "issues" in body["input"]:
                    for rid in ("mon-r04", "mon-r10"):
                        s.told_state[rid] = "given"
                        s.has_excluded[rid] = {"c01"}
                elif act == "driver_knows":
                    for rid in ("mon-r04", "mon-r10"):
                        s.told_state[rid] = "known"
                return {"press": body["press"], "result": "done", "scope": "today", "day": 2, "runs": [], "undo": True}
            if path == "/api/day/2027-01-11":
                return _ready_payload(s)
            if path.startswith("/api/day/"):
                return _day_payload(s, path.split("/")[-1], include_c01_next_week=False)
            return {}

        res2 = play_case(_MinimalStandIn(bug_next_week_touched), _find_case("m16_1_happy"), schema=self.schema)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["step"], 7)
        self.assertEqual(res2["path"], "$.children[?child=c01].presence")

        def bug_copied_is_told(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            if path == "/api/press":
                act = body["action"]
                if act == "child_absent":
                    s.absent_today.setdefault(body["input"]["date"], set()).add(body["input"]["child"])
                    return {
                        "press": body["press"],
                        "result": "done",
                        "scope": "today",
                        "day": 2,
                        "runs": [
                            {"run": "mon-r04", "version": 2, "out": ["c01"], "in": [], "needs": ["give"]},
                            {"run": "mon-r10", "version": 2, "out": ["c01"], "in": [], "needs": ["give"]},
                        ],
                        "undo": True,
                    }
                if act == "list_handed":
                    for rt in body["input"]["runs"]:
                        s.told_state[rt["run"]] = "given"
                        s.has_excluded[rt["run"]] = {"c01"}
                return {"press": body["press"], "result": "done", "scope": "today", "day": 2, "runs": [], "undo": True}
            if path.startswith("/api/day/"):
                return _day_payload(s, path.split("/")[-1])
            return {}

        res3 = play_case(_MinimalStandIn(bug_copied_is_told), _find_case("m16_1_happy"), schema=self.schema)
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["step"], 2)
        self.assertEqual(res3["path"], "$.runs[?run=mon-r04].told.state")

        def bug_not_pressed_absent(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            return _day_payload(s, path.split("/")[-1], c17_presence="absent")

        res4 = play_case(_MinimalStandIn(bug_not_pressed_absent), _find_case("not_pressed_never_becomes_absent"), schema=self.schema)
        self.assertFalse(res4["ok"])
        self.assertEqual(res4["step"], 0)
        self.assertEqual(res4["path"], "$.children[?child=c17].presence")

        def bug_press_twice(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            return {"press": body["press"], "result": "done", "scope": "today", "day": len(s.press_seen) + 1, "runs": [], "undo": True}

        res5 = play_case(_MinimalStandIn(bug_press_twice), _find_case("p2_replay_and_press_conflict"), schema=self.schema)
        self.assertFalse(res5["ok"])
        self.assertEqual(res5["step"], 1)
        self.assertEqual(res5["path"], "$.result")

    # --- Player repair tests (findings 4, 11, 13, 18, 26, 28) ---

    def test_finding_04_player_save_put_and_var(self) -> None:
        seen_digest: list[str] = []
        seen_changes_path: list[str] = []

        def handler(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            if path == "/api/press":
                if body["input"]["preview"]:
                    return {
                        "press": body["press"], "result": "done", "scope": "today", "day": 1, "runs": [], "undo": False,
                        "preview": {"digest": "real_digest_99", "items": []},
                    }
                seen_digest.append(body["input"]["digest"])
                return {"press": body["press"], "result": "done", "scope": "from_date", "day": 2, "runs": [], "undo": True}
            if path.startswith("/api/changes"):
                seen_changes_path.append(path)
                return {"contract": 2, "gen": 3, "date": "2027-01-15", "after": 2, "version": 2, "changed": False, "day": None}
            return {}

        case = {
            "id": "t_save_put",
            "means": "save and put digest and query vars",
            "design": {"section": "3.2"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-15", "time": "2027-01-15T10:00:00+09:00", "presses": []},
            "steps": [
                {
                    "at": "2027-01-15T10:01:00+09:00", "device": "pc", "kind": "request", "method": "POST", "path": "/api/press",
                    "body": {
                        "press": "p_prev", "action": "weekday_confirm",
                        "input": {"period": "term-2027-1", "weekday": "fri", "ways": ["home"], "first_day": "2027-01-15", "moves": [], "preview": True, "digest": None},
                        "saw": {"gen": 3, "day": 0}, "was": None, "proposal": None, "line": True, "pressed_at": "2027-01-15T10:01:00+09:00", "clock_off": 0,
                    },
                    "save": [{"name": "dg", "path": "$.preview.digest"}, {"name": "dnum", "path": "$.day"}],
                    "expect": [{"path": "$.result", "eq": "done"}],
                },
                {
                    "at": "2027-01-15T10:02:00+09:00", "device": "pc", "kind": "request", "method": "POST", "path": "/api/press",
                    "body": {
                        "press": "p_conf", "action": "weekday_confirm",
                        "input": {"period": "term-2027-1", "weekday": "fri", "ways": ["home"], "first_day": "2027-01-15", "moves": [], "preview": False, "digest": "placeholder"},
                        "saw": {"gen": 3, "day": 0}, "was": {"in": "draft", "home": "draft"}, "proposal": None, "line": True, "pressed_at": "2027-01-15T10:02:00+09:00", "clock_off": 0,
                    },
                    "put": [{"to": "$.input.digest", "from": "dg"}, {"to": "$.saw.day", "from": "dnum"}],
                    "save": [{"name": "d2", "path": "$.day"}],
                    "expect": [{"path": "$.result", "eq": "done"}, {"path": "$.day", "ne": {"$var": "dnum"}}],
                },
                {
                    "at": "2027-01-15T10:03:00+09:00", "device": "pc", "kind": "look",
                    "path": "/api/changes?date=2027-01-15&gen=3&after={d2}",
                    "expect": [{"path": "$.after", "eq": {"$var": "d2"}}],
                },
            ],
        }
        res = play_case(_MinimalStandIn(handler), case, schema=self.schema)
        self.assertTrue(res["ok"], res)
        self.assertEqual(seen_digest, ["real_digest_99"])
        self.assertEqual(seen_changes_path, ["/api/changes?date=2027-01-15&gen=3&after=2"])

    def test_finding_11_player_host_step(self) -> None:
        acts: list[dict[str, Any]] = []

        def host_handler(s: _MinimalStandIn, act: dict[str, Any]):
            acts.append(act)
            return {"ok": True, "device": act.get("device")}

        case = {
            "id": "t_host",
            "means": "host step approves device",
            "design": {"section": "13.2"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-11", "time": "2027-01-11T12:00:00+09:00", "presses": []},
            "steps": [
                {"at": "2027-01-11T12:01:00+09:00", "kind": "host", "act": {"kind": "approve_device", "device": "pc"}, "expect": [{"path": "$.ok", "eq": True}]},
                {"at": "2027-01-11T12:02:00+09:00", "kind": "host", "act": {"kind": "word", "action": "child_delete", "target": "c45"}, "expect": [{"path": "$.ok", "eq": True}]},
            ],
        }
        res = play_case(_MinimalStandIn(lambda *a: {}, host_handler), case, schema=self.schema)
        self.assertTrue(res["ok"], res)
        self.assertEqual(acts, [{"kind": "approve_device", "device": "pc"}, {"kind": "word", "action": "child_delete", "target": "c45"}])

    def test_finding_13_player_compares_moments(self) -> None:
        def handler(s: _MinimalStandIn, dev: str, method: str, path: str, body: Any):
            return {"contract": 2, "person": {"person": "u01", "label": "원장"}, "device": {"device": "phone", "kind": "phone", "state": "approved"}, "role": "head", "now": "2027-01-11T06:25:00+00:00", "generation": 1, "practice": False, "late_minutes": 20, "ready_minutes": 10, "stop": None}

        case = {
            "id": "t_moments",
            "means": "UTC equals KST moment",
            "design": {"section": "7"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-11", "time": "2027-01-11T15:25:00+09:00", "presses": []},
            "steps": [{"at": "2027-01-11T15:25:00+09:00", "device": "phone", "kind": "look", "path": "/api/session", "expect": [{"path": "$.now", "eq": "2027-01-11T15:25:00+09:00"}]}],
        }
        res = play_case(_MinimalStandIn(handler), case, schema=self.schema)
        self.assertTrue(res["ok"], res)

    def test_finding_18_player_validates_error_answer(self) -> None:
        case = {
            "id": "t_err_ans",
            "means": "refused GET must match error_answer",
            "design": {"section": "15.2"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-11", "time": "2027-01-11T12:00:00+09:00", "presses": []},
            "steps": [{"at": "2027-01-11T12:00:00+09:00", "device": "pc", "kind": "look", "path": "/api/session", "http_status": 403, "expect": [{"path": "$.code", "eq": "device_not_approved"}]}],
        }
        res_bad = play_case(_MinimalStandIn(lambda *a: (403, {"error": "bad"})), case, schema=self.schema)
        self.assertFalse(res_bad["ok"])
        self.assertTrue(res_bad["code"].startswith("answer_schema:"))
        res_ok = play_case(_MinimalStandIn(lambda *a: (403, {"contract": 2, "code": "device_not_approved"})), case, schema=self.schema)
        self.assertTrue(res_ok["ok"], res_ok)

    def test_finding_26_player_refuses_clock_back(self) -> None:
        case = {
            "id": "t_clock_back",
            "means": "clock cannot go backward",
            "design": {"section": "4.7"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-11", "time": "2027-01-11T15:10:00+09:00", "presses": []},
            "steps": [{"at": "2027-01-11T15:06:00+09:00", "device": "phone", "kind": "look", "path": "/api/session", "expect": []}],
        }
        res = play_case(_MinimalStandIn(lambda *a: {}), case, schema=self.schema)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "clock_back")

    def test_finding_28_player_missing_path_and_seed_refusal(self) -> None:
        payload = {"contract": 2, "date": "2027-01-11", "weekday": "mon", "period": "term-2027-1", "closed": None, "plan": {"in": "usual", "home": "usual"}, "gen": 1, "version": 1, "runs": [], "children": [], "attention": [], "issues": [], "proposals": [], "choices": [], "ready_now": [], "presses": [], "unknown_self_count": 0}
        case_ne = {
            "id": "t_missing_ne",
            "means": "ne fails on missing path",
            "design": {"section": "15.2"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-11", "time": "2027-01-11T15:40:00+09:00", "presses": []},
            "steps": [{"at": "2027-01-11T15:40:00+09:00", "device": "phone", "kind": "look", "path": "/api/day/2027-01-11", "expect": [{"path": "$.runs[?run=r10].phase", "ne": "over"}]}],
        }
        res_ne = play_case(_MinimalStandIn(lambda *a: payload), case_ne, schema=self.schema)
        self.assertFalse(res_ne["ok"])
        self.assertEqual(res_ne["code"], "missing")

        case_nc = {
            "id": "t_missing_nc",
            "means": "not_contains fails on missing path",
            "design": {"section": "15.2"},
            "start": {"academy": "invented/academy.json", "date": "2027-01-11", "time": "2027-01-11T15:40:00+09:00", "presses": []},
            "steps": [{"at": "2027-01-11T15:40:00+09:00", "device": "phone", "kind": "look", "path": "/api/day/2027-01-11", "expect": [{"path": "$.runs[?run=r10].children[*].child", "not_contains": "c01"}]}],
        }
        res_nc = play_case(_MinimalStandIn(lambda *a: payload), case_nc, schema=self.schema)
        self.assertFalse(res_nc["ok"])
        self.assertEqual(res_nc["code"], "missing")

        case_seed = {
            "id": "t_seed_refused",
            "means": "seed press must return done",
            "design": {"section": "15.2"},
            "start": {
                "academy": "invented/academy.json",
                "date": "2027-01-11",
                "time": "2027-01-11T12:00:00+09:00",
                "presses": [
                    {
                        "device": "phone",
                        "press": {
                            "press": "seed1", "action": "child_absent", "input": {"child": "c01", "date": "2027-01-11"},
                            "saw": {"gen": 1, "day": 0}, "was": "none", "proposal": None, "line": True, "pressed_at": "2027-01-11T12:00:00+09:00", "clock_off": 0,
                        },
                    }
                ],
            },
            "steps": [{"at": "2027-01-11T12:01:00+09:00", "device": "phone", "kind": "look", "path": "/api/day/2027-01-11", "expect": []}],
        }
        res_seed = play_case(_MinimalStandIn(lambda *a: {"press": "seed1", "result": "refused", "code": "invalid_input"}), case_seed, schema=self.schema)
        self.assertFalse(res_seed["ok"])
        self.assertEqual(res_seed["step"], -1)
        self.assertEqual(res_seed["code"], "eq")

    def test_wildcard_missing_field_fails_on_non_empty_list(self) -> None:
        non_empty = {"children": [{"child": "c01"}, {"child": "c02"}]}
        self.assertEqual(resolve_path(non_empty, "$.children[*].chld"), (False, None))
        self.assertEqual(
            check_assertions(non_empty, [{"path": "$.children[*].chld", "not_contains": "c01"}]),
            [{"path": "$.children[*].chld", "code": "missing"}],
        )
        self.assertEqual(
            check_assertions(non_empty, [{"path": "$.children[*].chld", "exists": True}]),
            [{"path": "$.children[*].chld", "code": "exists"}],
        )

        empty = {"children": []}
        self.assertEqual(resolve_path(empty, "$.children[*].chld"), (True, []))
        self.assertEqual(
            check_assertions(empty, [{"path": "$.children[*].chld", "not_contains": "c01"}]),
            [],
        )
        self.assertEqual(
            check_assertions(empty, [{"path": "$.children[*].chld", "exists": True}]),
            [],
        )

    def test_http_adapter_refuses_non_loopback_hosts(self) -> None:
        for bad_url in (
            "http://localhost:8000",
            "http://0.0.0.0:8000",
            "http://[::1]:8000",
            "http://127.0.0.2:8000",
            "https://example.com:443",
            "http://user:pass@127.0.0.1:8000",
            "ftp://127.0.0.1:21",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    HttpAdapter(bad_url)

        seen: list[tuple[str, str, str | None, str | None, str | None]] = []

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                seen.append(("POST", self.path, self.headers.get("X-Device"), self.headers.get("X-Role"), self.headers.get("X-Contract")))
                payload = json.dumps({"ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                seen.append(("GET", self.path, self.headers.get("X-Device"), self.headers.get("X-Role"), self.headers.get("X-Contract")))
                payload = json.dumps({"contract": 2, "date": "2027-01-11", "weekday": "mon", "period": "term-2027-1", "closed": None, "plan": {"in": "usual", "home": "usual"}, "gen": 1, "version": 1, "runs": [], "children": [], "attention": [], "issues": [], "proposals": [], "choices": [], "ready_now": [], "presses": [], "unknown_self_count": 0}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        saved_env = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
        try:
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
            os.environ["http_proxy"] = "http://127.0.0.1:9"
            os.environ.pop("NO_PROXY", None)
            os.environ.pop("no_proxy", None)
            adapter = HttpAdapter(f"http://127.0.0.1:{port}")
            adapter.reset({"contract": 2}, "2027-01-11T12:00:00+09:00")
            adapter.at("2027-01-11T15:40:00+09:00")
            adapter.host({"kind": "approve_device", "device": "pc"})
            status, body = adapter.request("phone", "GET", "/api/day/2027-01-11", None)
            self.assertEqual(status, 200)
            self.assertEqual(body["contract"], 2)
            adapter.restore("2027-01-11T12:00:00+09:00")
            self.assertEqual(
                [p for _, p, _, _, _ in seen],
                ["/test/reset", "/test/at", "/test/host", "/api/day/2027-01-11", "/test/restore"],
            )
            self.assertEqual(seen[3][2], "phone")
            self.assertEqual(seen[3][4], "2")
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            server.shutdown()
            server.server_close()

    def test_http_adapter_refuses_redirects(self) -> None:
        target_hits: list[str] = []

        class _TargetHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                target_hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        target = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
        target_port = target.server_address[1]
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()

        class _RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                loc = (
                    f"http://127.0.0.1:{target_port}/leaked"
                    if self.path == "/api/day/2027-01-11"
                    else "http://example.com/"
                )
                self.send_response(302)
                self.send_header("Location", loc)
                self.send_header("Content-Length", "0")
                self.end_headers()

        redir = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir.server_address[1]
        redir_thread = threading.Thread(target=redir.serve_forever, daemon=True)
        redir_thread.start()
        try:
            adapter = HttpAdapter(f"http://127.0.0.1:{redir_port}")
            status_ext, body_ext = adapter.request("phone", "GET", "/api/session", None, role="head", contract="2")
            self.assertEqual(status_ext, 302)
            self.assertIsNone(body_ext)
            status_loc, body_loc = adapter.request("phone", "GET", "/api/day/2027-01-11", None, role="head", contract="2")
            self.assertEqual(status_loc, 302)
            self.assertIsNone(body_loc)
            self.assertEqual(target_hits, [])
        finally:
            redir.shutdown()
            redir.server_close()
            target.shutdown()
            target.server_close()

    def test_h57_player_fails_on_queued_presses_at_end(self) -> None:
        case = {
            "id": "h57_queued_left",
            "means": "queued press left unplayed at case end",
            "design": {"section": "15.2"},
            "start": {
                "academy": "invented/academy.json",
                "date": "2027-01-11",
                "time": "2027-01-11T12:00:00+09:00",
                "presses": [],
            },
            "steps": [
                {"at": "2027-01-11T12:01:00+09:00", "device": "phone", "kind": "offline"},
                {
                    "at": "2027-01-11T12:02:00+09:00",
                    "device": "phone",
                    "kind": "request",
                    "method": "POST",
                    "path": "/api/press",
                    "body": {
                        "press": "h57_q1",
                        "action": "child_absent",
                        "input": {"child": "c01", "date": "2027-01-11"},
                        "saw": {"gen": 1, "day": 0},
                        "was": "none",
                        "proposal": None,
                        "line": False,
                        "pressed_at": "2027-01-11T12:02:00+09:00",
                        "clock_off": 0,
                    },
                    "expect": [],
                },
            ],
        }
        res = play_case(_MinimalStandIn(lambda *a: {"press": "h57_q1", "result": "done"}), case, schema=self.schema)
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], 1)
        self.assertEqual(res["path"], "$.outbox")
        self.assertEqual(res["code"], "queued_left")


if __name__ == "__main__":
    unittest.main()
