"""Tests for studio/fake (rules, Service, and HTTP server).

Written directly from the design specification using small invented data
and running 16.1 and 16.2 case A over real loopback HTTP.
"""

from __future__ import annotations

import copy
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from studio.contract.check import load_schema, validate
from studio.contract.play import format_result, load_case_files, play_case
from studio.fake.__main__ import create_server
from studio.rules import (
    KST,
    SHUT_ACTIONS,
    compute_confirm_preview,
    compute_day,
    compute_enrolment_preview,
    _resolve_run_has_state,
    compute_run_phase,
    compute_same_child_proposals,
    entries_differ,
    parse_ts,
    period_for_date,
    true_moment,
)
from studio.fake.service import Service

ACADEMY_PATH = (
    Path(__file__).resolve().parent.parent
    / "studio"
    / "contract"
    / "invented"
    / "academy.json"
)


def _mini_academy() -> dict[str, Any]:
    """Tiny invented academy completely independent of academy.json."""
    return {
        "contract": 2,
        "persons": [
            {"person": "acc_h", "label": "원장", "role": "head"},
            {"person": "acc_k", "label": "관리자", "role": "keeper"},
        ],
        "devices": [
            {"device": "dev_ph", "kind": "phone", "state": "approved", "last_seen": "2027-02-01T12:00:00+09:00"},
            {"device": "dev_pc", "kind": "pc", "state": "approved", "last_seen": "2027-02-01T12:00:00+09:00"},
        ],
        "periods": [
            {
                "period": "p_term",
                "title": "spring-term",
                "spans": [{"from": "2027-02-01", "to": None}],
                "active": True,
                "copied_from": None,
            }
        ],
        "closed_days": [{"date": "2027-03-01", "kind": "public_holiday", "state": "closed"}],
        "vehicles": [
            {"van": "va", "number": "01가 1001", "seats": 2},
            {"van": "vb", "number": "01가 1002", "seats": 4},
        ],
        "places": [
            {"place": "st1", "label": "솔밭초 정문"},
            {"place": "st2", "label": "나무아파트 앞"},
        ],
        "guardians": [
            {"person": "g1", "label": "민수 어머니", "phone": "010-0000-1001"},
            {"person": "g1_aunt", "label": "민수 이모", "phone": "010-0000-1002"},
            {"person": "g1_bar", "label": "제한 친인척", "phone": "010-0000-1003"},
            {"person": "g2", "label": "지우 할머니", "phone": "010-0000-1004"},
            {"person": "g3", "label": None, "phone": "010-0000-1005"},
        ],
        "children": [
            {"child": "k1", "label": "민수", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False},
            {"child": "k2", "label": "지우", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k3", "label": "하윤", "tell": None, "birth_year": 2020, "preschool": True, "provisional": False},
        ],
        "child_guardians": [
            {"child": "k1", "person": "g1", "relation": "mother", "is_contact": True, "may_call": True},
            {"child": "k1", "person": "g1_aunt", "relation": "aunt", "is_contact": False, "may_call": True},
            {"child": "k1", "person": "g1_bar", "relation": "other", "is_contact": False, "may_call": False},
            {"child": "k2", "person": "g2", "relation": "grandmother", "is_contact": True, "may_call": True},
            {"child": "k3", "person": "g3", "relation": "mother", "is_contact": True, "may_call": True},
        ],
        "enrolments": [
            {
                "enrolment": "e1", "child": "k1", "subject": "music", "joined": "2027-02-01",
                "left": None, "leave_reason": None,
                "terms": [{"from": "2027-02-01", "to": None, "times_per_week": 3, "weekdays": ["mon", "wed", "fri"]}],
            },
            {
                "enrolment": "e2", "child": "k2", "subject": "art", "joined": "2027-02-01",
                "left": None, "leave_reason": None,
                "terms": [{"from": "2027-02-01", "to": None, "times_per_week": 2, "weekdays": ["mon", "wed"]}],
            },
            {
                "enrolment": "e3", "child": "k3", "subject": "music", "joined": "2027-02-01",
                "left": None, "leave_reason": None,
                "terms": [{"from": "2027-02-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
            },
        ],
        "short_names": [],
        "runs": [
            {"period": "p_term", "weekday": "mon", "run": "rx_in", "van": "va", "way": "in", "leaves": "14:10", "ends": "14:30", "from": "2027-02-01", "to": None},
            {"period": "p_term", "weekday": "mon", "run": "rx_home", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-02-01", "to": None},
            {"period": "p_term", "weekday": "mon", "run": "ry_home", "van": "vb", "way": "home", "leaves": "16:20", "ends": "16:40", "from": "2027-02-01", "to": None},
            {"period": "p_term", "weekday": "wed", "run": "rw_home", "van": "va", "way": "home", "leaves": "15:15", "ends": "15:35", "from": "2027-02-01", "to": None},
            {"period": "p_term", "weekday": "wed", "run": "rw2_home", "van": "vb", "way": "home", "leaves": "16:15", "ends": "16:35", "from": "2027-02-01", "to": None},
        ],
        "weekday_states": [
            {"weekday": "mon", "in": "usual", "home": "usual"},
            {"weekday": "wed", "in": "usual", "home": "usual"},
            {"weekday": "fri", "in": "draft", "home": "draft"},
        ],
        "usual_rides": [
            {
                "period": "p_term", "child": "k1", "weekday": "mon", "way": "in",
                "mode": "run", "run": "rx_in", "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
                "from": "2027-02-01", "to": None, "source": "table",
            },
            {
                "period": "p_term", "child": "k1", "weekday": "mon", "way": "home",
                "mode": "run", "run": "rx_home", "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
                "from": "2027-02-01", "to": None, "source": "table",
            },
            {
                "period": "p_term", "child": "k2", "weekday": "mon", "way": "home",
                "mode": "run", "run": "rx_home", "stop": "st2",
                "receive": {"kind": "call", "who": {"id": "g2", "label": "지우 할머니", "relation": "grandmother"}, "source": "table"},
                "from": "2027-02-01", "to": None, "source": "table",
            },
            {
                "period": "p_term", "child": "k2", "weekday": "wed", "way": "home",
                "mode": "run", "run": "rw_home", "stop": "st2",
                "receive": {"kind": "call", "who": {"id": "g2", "label": "지우 할머니", "relation": "grandmother"}, "source": "table"},
                "from": "2027-02-01", "to": None, "source": "table",
            },
            {
                "period": "p_term", "child": "k1", "weekday": "wed", "way": "home",
                "mode": "run", "run": "rw2_home", "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
                "from": "2027-02-01", "to": None, "source": "table",
            },
        ],
    }


def _press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    line: bool = True,
    pressed_at: str = "2027-02-08T12:40:00+09:00",
    clock_off: int = 0,
    gen: int = 1,
    day: int = 0,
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


def _http(
    base_url: str,
    method: str,
    path: str,
    body: Any = None,
    *,
    device: str | None = None,
    role: str | None = None,
    contract: str | None = "2",
    timeout: float = 10.0,
) -> tuple[int, Any]:
    headers: dict[str, str] = {"Accept": "application/json"}
    if device is not None:
        headers["X-Device"] = device
    if role is not None:
        headers["X-Role"] = role
    if contract is not None:
        headers["X-Contract"] = contract
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class PureRulesTests(unittest.TestCase):
    """Test every pure rule in studio/fake/rules.py with small invented data."""

    def test_run_phase_boundaries_and_way_in_no_ready(self) -> None:
        d = "2027-02-08"
        # Way home: open -> late -> ready -> gone -> over
        self.assertEqual(compute_run_phase(d, "15:50", "16:10", parse_ts("2027-02-08T15:29:59+09:00"), way="home"), "open")
        self.assertEqual(compute_run_phase(d, "15:50", "16:10", parse_ts("2027-02-08T15:30:00+09:00"), way="home"), "late")
        self.assertEqual(compute_run_phase(d, "15:50", "16:10", parse_ts("2027-02-08T15:39:59+09:00"), way="home"), "late")
        self.assertEqual(compute_run_phase(d, "15:50", "16:10", parse_ts("2027-02-08T15:40:00+09:00"), way="home"), "ready")
        self.assertEqual(compute_run_phase(d, "15:50", "16:10", parse_ts("2027-02-08T15:50:00+09:00"), way="home"), "gone")
        self.assertEqual(compute_run_phase(d, "15:50", "16:10", parse_ts("2027-02-08T16:10:00+09:00"), way="home"), "over")
        # Way in: 10 minutes before departure stays 'late', never 'ready' (4.5)
        self.assertEqual(compute_run_phase(d, "14:10", "14:30", parse_ts("2027-02-08T14:05:00+09:00"), way="in"), "late")

    def test_true_moment_clock_off(self) -> None:
        # clock_off = server - device; true time = pressed_at + clock_off
        tm = true_moment("2027-02-08T15:00:10+09:00", -10)
        self.assertEqual(tm, parse_ts("2027-02-08T15:00:00+09:00"))

    def test_list_of_run_and_not_called_receiver_masking(self) -> None:
        acad = _mini_academy()
        day_changes = [
            {
                "seq": 1, "press": "p1", "date": "2027-02-08", "child": "k1",
                "way": "home", "aspect": "receiver",
                "value": {"kind": "call", "who": "g1_bar"},
                "at": parse_ts("2027-02-08T12:00:00+09:00"),
            }
        ]
        day = compute_day(
            date_str="2027-02-08",
            now_dt=parse_ts("2027-02-08T12:30:00+09:00"),
            gen=1, version=1, academy=acad, day_changes=day_changes,
            run_day_overrides=[], arrivals=[], issues=[], choices=[],
            weekday_states={("p_term", "mon"): {"in": "usual", "home": "usual"}},
            usual_rides=acad["usual_rides"], usual_runs=acad["runs"],
            enrolments=acad["enrolments"], deleted_children=set(), fresh_rides={},
        )
        self.assertEqual(validate(day, "#/$defs/day_answer"), [])
        k1 = next(c for c in day["children"] if c["child"] == "k1")
        # day_child STILL names the not-called person with receiver_not_called attention
        self.assertEqual(k1["receive"]["kind"], "call")
        self.assertEqual(k1["receive"]["who"]["id"], "g1_bar")
        self.assertIn("receiver_not_called", k1["attention"])
        # run_entry MASKS not-called receiver as not_known
        r_home = next(r for r in day["runs"] if r["run"] == "rx_home")
        k1_entry = next(e for e in r_home["entries"] if e["child"] == "k1")
        self.assertEqual(k1_entry["receive"]["kind"], "not_known")
        self.assertIn("receiver_not_called", r_home["needs"])
        # k3 is enrolled on mon with no home ride -> hard attention no_way_home
        k3 = next(c for c in day["children"] if c["child"] == "k3")
        self.assertIn("no_way_home", k3["attention"])
        self.assertEqual(day["attention"][0]["kind"], "hard")

    def test_driver_has_uses_press_time_not_arrival_order(self) -> None:
        acad = _mini_academy()
        places = {p["place"]: p for p in acad["places"]}
        guardians = {g["person"]: g for g in acad["guardians"]}
        links = {(cg["child"], cg["person"]): cg for cg in acad["child_guardians"]}
        # Issue pressed at 15:10 arrived BEFORE issue pressed at 15:06
        iss_1510 = {
            "_seq": 1, "issue": "is_1510", "date": "2027-02-08",
            "runs": [{"run": "rx_home", "van": "va", "leaves": "15:50"}],
            "entries": [{"child": "k2", "run": "rx_home", "stop": "st2", "receive": {"kind": "call", "who": "g2"}}],
            "text": "late", "handed_at": "2027-02-08T15:10:00+09:00",
            "given_at": "2027-02-08T15:10:05+09:00", "known": [], "by": "acc_h", "out": [], "in": [],
        }
        iss_1506 = {
            "_seq": 2, "issue": "is_1506", "date": "2027-02-08",
            "runs": [{"run": "rx_home", "van": "va", "leaves": "15:50"}],
            "entries": [{"child": "k1", "run": "rx_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
            "text": "early", "handed_at": "2027-02-08T15:06:00+09:00",
            "given_at": "2027-02-08T15:06:05+09:00", "known": [], "by": "acc_h", "out": [], "in": [],
        }
        has, told, _, _, _ = _resolve_run_has_state(
            "rx_home", "va", "2027-02-08", "p_term", "mon",
            [iss_1510, iss_1506], acad["periods"], places, guardians, links, set(),
        )
        self.assertIsNotNone(has)
        self.assertIsNotNone(told)
        self.assertEqual(has["issue"], "is_1510")
        self.assertEqual(told["issue"], "is_1510")

    def test_attention_over_capacity_and_run_overlap(self) -> None:
        acad = _mini_academy()
        acad["vehicles"][0]["seats"] = 1  # va holds 1 seat, rx_home has k1 and k2
        acad["runs"].append(
            {"period": "p_term", "weekday": "mon", "run": "rz_home", "van": "va", "way": "home", "leaves": "16:00", "ends": "16:20", "from": "2027-02-01", "to": None}
        )
        day = compute_day(
            date_str="2027-02-08",
            now_dt=parse_ts("2027-02-08T12:00:00+09:00"),
            gen=1, version=1, academy=acad, day_changes=[],
            run_day_overrides=[], arrivals=[], issues=[], choices=[],
            weekday_states={("p_term", "mon"): {"in": "usual", "home": "usual"}},
            usual_rides=acad["usual_rides"], usual_runs=acad["runs"],
            enrolments=acad["enrolments"], deleted_children=set(), fresh_rides={},
        )
        codes = {(a["code"], a["run"]) for a in day["attention"] if a["kind"] == "soft"}
        self.assertIn(("over_capacity", "rx_home"), codes)
        self.assertIn(("run_overlap", "rx_home"), codes)
        self.assertIn(("run_overlap", "rz_home"), codes)

    def test_ready_list_identical_and_tracks_changed_since(self) -> None:
        acad = _mini_academy()
        # k1 marked absent at 15:45 (AFTER ready_at 15:40 for 15:50 run)
        day_changes = [
            {
                "seq": 1, "press": "p_late", "date": "2027-02-08", "child": "k1",
                "aspect": "presence", "value": "absent",
                "at": parse_ts("2027-02-08T15:45:00+09:00"),
            }
        ]
        now_dt = parse_ts("2027-02-08T15:46:00+09:00")
        day = compute_day(
            date_str="2027-02-08", now_dt=now_dt, gen=1, version=1,
            academy=acad, day_changes=day_changes, run_day_overrides=[],
            arrivals=[], issues=[], choices=[],
            weekday_states={("p_term", "mon"): {"in": "usual", "home": "usual"}},
            usual_rides=acad["usual_rides"], usual_runs=acad["runs"],
            enrolments=acad["enrolments"], deleted_children=set(), fresh_rides={},
        )
        self.assertEqual(validate(day, "#/$defs/day_answer"), [])
        self.assertEqual(len(day["ready_now"]), 1)
        snap = day["ready_now"][0]
        r_home = next(r for r in day["runs"] if r["run"] == "rx_home")
        self.assertEqual(snap, r_home["ready_snapshot"])
        # At 15:40 k1 and k2 were on the ready list; k1 is now in changed_since as 'out'
        self.assertEqual({c["child"] for c in snap["children"]}, {"k1", "k2"})
        self.assertEqual(snap["changed_since"][0]["child"], "k1")
        self.assertEqual(snap["changed_since"][0]["change"], "out")
        self.assertIn("changed_after_ready", r_home["needs"])

    def test_confirm_preview_order_and_enrolment_preview(self) -> None:
        acad = _mini_academy()
        day_changes = [
            {
                "seq": 1, "press": "p_ab", "date": "2027-02-08", "child": "k1",
                "aspect": "presence", "value": "absent",
                "at": parse_ts("2027-02-08T12:00:00+09:00"),
            }
        ]
        prev = compute_confirm_preview(
            period_id="p_term", weekday="mon", ways=["home"], first_day="2027-02-08",
            moves=[], academy=acad, usual_rides=acad["usual_rides"], usual_runs=acad["runs"],
            day_changes=day_changes, arrivals=[], run_day_overrides=[],
            enrolments=acad["enrolments"], deleted_children=set(),
            now_dt=parse_ts("2027-02-08T12:10:00+09:00"),
        )
        parts = [it["part"] for it in prev["items"]]
        self.assertEqual(parts[0], "only_today")
        self.assertIn("not_known", parts)
        self.assertIn("rest", parts)
        self.assertEqual(parts.index("only_today"), 0)
        self.assertLess(parts.index("not_known"), parts.index("rest"))

        en_prev = compute_enrolment_preview(
            enrolment_id="e1", child_id="k1", times_per_week=1,
            weekdays=["wed"], from_date="2027-02-15",
            enrolments=acad["enrolments"], usual_rides=acad["usual_rides"],
        )
        self.assertEqual({e["weekday"] for e in en_prev["ends"]}, {"mon"})

    def test_same_child_proposals(self) -> None:
        acad = _mini_academy()
        # same_child: matching name AND phone -> proposed; name only -> NOT proposed
        acad["children"].append(
            {"child": "k_dup", "label": "민수", "tell": None, "birth_year": 2018, "preschool": False, "provisional": True}
        )
        acad["children"].append(
            {"child": "k_name_only", "label": "지우", "tell": None, "birth_year": 2019, "preschool": False, "provisional": True}
        )
        acad["guardians"].append({"person": "g_dup", "label": "민수 어머니", "phone": "010-0000-1001"})
        acad["child_guardians"].append(
            {"child": "k_dup", "person": "g_dup", "relation": "mother", "is_contact": True, "may_call": True}
        )
        sc = compute_same_child_proposals(
            acad["children"], {g["person"]: g for g in acad["guardians"]},
            acad["child_guardians"], set(), parse_ts("2027-02-08T15:00:00+09:00"),
        )
        self.assertEqual(len(sc), 1)
        self.assertEqual({sc[0]["child"], sc[0]["other_child"]}, {"k1", "k_dup"})

    def test_provisional_unenrolled_child_visible_without_no_way_home(self) -> None:
        svc = Service(_mini_academy(), "2027-02-08T12:00:00+09:00")
        st, ans = svc.request("dev_ph", "POST", "/api/press", _press(
            "pn_new", "child_new",
            {"child": "k_new", "label": "새친구", "tell": None, "birth_year": 2020, "preschool": True},
        ))
        self.assertEqual(st, 200)
        self.assertEqual(ans["result"], "done")
        st, day = svc.request("dev_ph", "GET", "/api/day/2027-02-08")
        self.assertEqual(st, 200)
        c = next(x for x in day["children"] if x["child"] == "k_new")
        self.assertTrue(c["provisional"])
        self.assertNotIn("no_way_home", c["attention"])

    def test_schema_guard_returns_500_without_value(self) -> None:
        svc = Service(_mini_academy(), "2027-02-08T12:00:00+09:00")
        bad = {"contract": 2, "person": {"person": "u1", "label": "비밀이름"}, "role": "bad_role"}
        status, err = svc._validate_outgoing(200, "#/$defs/session_answer", bad)
        self.assertEqual(status, 500)
        self.assertIn("path", err)
        self.assertIn("code", err)
        self.assertNotIn("비밀이름", json.dumps(err, ensure_ascii=False))
        self.assertNotIn("bad_role", json.dumps(err, ensure_ascii=False))

    def test_late_change_pasted_does_not_close_ask_driver(self) -> None:
        svc = Service(_mini_academy(), "2027-02-08T12:00:00+09:00")
        # Seed driver has last Monday's lists
        svc.request("dev_ph", "POST", "/api/press", _press(
            "s1", "list_given",
            {
                "date": "2027-02-01",
                "runs": [{"run": "rx_home", "van": "va", "leaves": "15:50"}],
                "entries": [
                    {"child": "k1", "run": "rx_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                    {"child": "k2", "run": "rx_home", "stop": "st2", "receive": {"kind": "call", "who": "g2"}},
                ],
                "without_text": True,
            },
            pressed_at="2027-02-01T12:00:00+09:00",
        ))
        # Move to 15:35 (inside 20-minute window for 15:50 run)
        svc.at("2027-02-08T15:35:00+09:00")
        svc.request("dev_ph", "POST", "/api/press", _press(
            "c1", "receiver_set",
            {"child": "k1", "way": "home", "receive": {"kind": "call", "who": "g1_aunt"}, "scope": "today", "date": "2027-02-08"},
            was={"kind": "call", "who": "g1"},
            pressed_at="2027-02-08T15:35:00+09:00",
        ))
        # Hand over and paste (without driver_knows)
        svc.request("dev_ph", "POST", "/api/press", _press(
            "h1", "list_handed",
            {
                "issue": "iss_late",
                "date": "2027-02-08",
                "runs": [{"run": "rx_home", "van": "va", "leaves": "15:50"}],
                "entries": [
                    {"child": "k1", "run": "rx_home", "stop": "st1", "receive": {"kind": "call", "who": "g1_aunt"}},
                    {"child": "k2", "run": "rx_home", "stop": "st2", "receive": {"kind": "call", "who": "g2"}},
                ],
                "text": "오늘만 민수 이모",
            },
            pressed_at="2027-02-08T15:35:10+09:00",
        ))
        svc.request("dev_ph", "POST", "/api/press", _press(
            "g_1", "list_given", {"issues": ["iss_late"]}, pressed_at="2027-02-08T15:35:20+09:00"
        ))
        _, day = svc.request("dev_ph", "GET", "/api/day/2027-02-08")
        r_home = next(r for r in day["runs"] if r["run"] == "rx_home")
        self.assertNotIn("give", r_home["needs"])
        self.assertNotIn("confirm_pasted", r_home["needs"])
        # Design 4.5: "Pasted" does NOT close ask_driver!
        self.assertIn("ask_driver", r_home["needs"])

        # driver_knows closes ask_driver
        svc.request("dev_ph", "POST", "/api/press", _press(
            "dk1", "driver_knows", {"issue": "iss_late", "run": "rx_home", "how": "i_called"},
            pressed_at="2027-02-08T15:36:00+09:00",
        ))
        _, day2 = svc.request("dev_ph", "GET", "/api/day/2027-02-08")
        r_home2 = next(r for r in day2["runs"] if r["run"] == "rx_home")
        self.assertNotIn("ask_driver", r_home2["needs"])


class HttpIntegrationTests(unittest.TestCase):
    """Real HTTP tests: 16.1, 16.2 case A, two devices, long-poll, and refusals."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.service = create_server(
            0,
            now="2027-02-08T12:00:00+09:00",
            long_poll_timeout=2.0,
            open_all_actions=True,
        )
        cls.service._deletion_open = True
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()
        cls.server.shutdown()
        cls.server.server_close()

    def test_default_server_refuses_all_shut_actions_over_http(self) -> None:
        srv, svc = create_server(
            0,
            now="2027-02-08T12:00:00+09:00",
            academy=_mini_academy(),
            long_poll_timeout=0.2,
        )
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            url = f"http://127.0.0.1:{port}"
            payloads = [
                ("period_open", {"period": "vac", "title": "Vac", "from": "2027-06-01", "to": None, "copy_runs_from": "p_term"}, None, "head"),
                ("period_close", {"period": "p_term", "to": "2027-05-31"}, None, "head"),
                ("period_again", {"period": "p_term", "from": "2027-07-01", "to": None}, None, "head"),
                ("enrolment_set", {"enrolment": "e_s", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": "2027-02-01", "preview": False}, None, "head"),
                ("enrolment_end", {"enrolment": "e1", "left": "2027-02-01", "reason": "other"}, None, "head"),
                (
                    "person_set",
                    {"child": "k1", "person": "g1", "label": "민수 어머니", "phone": "010-0000-1001", "relation": "mother", "is_contact": True, "may_call": True},
                    {"label": "민수 어머니", "phone": "010-0000-1001", "relation": "mother", "is_contact": True, "may_call": True},
                    "head",
                ),
                ("short_name_set", {"short_name": "sn1", "word": "one", "child": "k1"}, None, "head"),
                ("stop", {"level": "all", "reason": "incident"}, False, "keeper"),
                ("go_on", {"level": "all", "reason": "incident"}, True, "keeper"),
                ("device_ok", {"device": "dev_ph"}, "waiting", "keeper"),
                ("device_off", {"device": "dev_ph"}, "approved", "head"),
                ("child_delete", {"child": "k1"}, None, "keeper"),
            ]
            self.assertEqual({p[0] for p in payloads}, set(SHUT_ACTIONS))
            for action, inp, was, role in payloads:
                st, body = _http(
                    url,
                    "POST",
                    "/api/press",
                    _press(f"srv_shut_{action}", action, inp, was=was),
                    device="dev_pc",
                    role=role,
                )
                self.assertEqual(st, 200, f"{action}: {body}")
                self.assertEqual(body.get("result"), "refused", f"{action}: {body}")
                self.assertEqual(body.get("code"), "not_open", f"{action}: {body}")

            # Open page action still succeeds over HTTP on default server.
            st, ok_body = _http(
                url,
                "POST",
                "/api/press",
                _press("srv_open_abs", "child_absent", {"child": "k1", "date": "2027-02-08"}, was="none"),
                device="dev_ph",
            )
            self.assertEqual(st, 200, ok_body)
            self.assertEqual(ok_body.get("result"), "done", ok_body)
        finally:
            svc.close()
            srv.shutdown()
            srv.server_close()

    def test_refuses_non_loopback_and_bad_contract(self) -> None:
        with self.assertRaises(ValueError):
            create_server(0, host="0.0.0.0")
        with self.assertRaises(ValueError):
            create_server(0, academy={"contract": 99})

        bad_acad = _mini_academy()
        bad_acad["contract"] = 1
        st, body = _http(self.base_url, "POST", "/test/reset", {"academy": bad_acad, "now": "2027-02-08T12:00:00+09:00"})
        self.assertEqual(st, 400)
        self.assertEqual(body["code"], "version_mismatch")

    def test_day_16_1_over_http(self) -> None:
        acad = _mini_academy()
        st, _ = _http(self.base_url, "POST", "/test/reset", {"academy": acad, "now": "2027-02-08T12:40:00+09:00"})
        self.assertEqual(st, 200)

        # Seed last Monday's given lists (usual)
        st, ans = _http(
            self.base_url, "POST", "/api/press",
            _press(
                "seed_mon", "list_given",
                {
                    "date": "2027-02-01",
                    "runs": [{"run": "rx_in", "van": "va", "leaves": "14:10"}, {"run": "rx_home", "van": "va", "leaves": "15:50"}],
                    "entries": [
                        {"child": "k1", "run": "rx_in", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                        {"child": "k1", "run": "rx_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                        {"child": "k2", "run": "rx_home", "stop": "st2", "receive": {"kind": "call", "who": "g2"}},
                    ],
                    "without_text": True,
                },
                pressed_at="2027-02-01T12:00:00+09:00",
            ),
            device="dev_ph",
        )
        self.assertEqual(st, 200)
        self.assertEqual(ans["result"], "done")

        # 12:40: k1 absent -> leaves both rx_in and rx_home, both need give
        st, ans = _http(
            self.base_url, "POST", "/api/press",
            _press("p_abs", "child_absent", {"child": "k1", "date": "2027-02-08"}, was="none", pressed_at="2027-02-08T12:40:00+09:00"),
            device="dev_ph",
        )
        self.assertEqual(ans["result"], "done")
        self.assertEqual(ans["scope"], "today")
        r_map = {r["run"]: r for r in ans["runs"]}
        self.assertEqual(r_map["rx_in"]["out"], ["k1"])
        self.assertEqual(r_map["rx_home"]["out"], ["k1"])
        self.assertIn("give", r_map["rx_in"]["needs"])
        self.assertIn("give", r_map["rx_home"]["needs"])

        # 12:41: handed over -> still only handed_over, not given
        st, ans = _http(
            self.base_url, "POST", "/api/press",
            _press(
                "p_hand", "list_handed",
                {
                    "issue": "is_161", "date": "2027-02-08",
                    "runs": [{"run": "rx_in", "van": "va", "leaves": "14:10"}, {"run": "rx_home", "van": "va", "leaves": "15:50"}],
                    "entries": [{"child": "k2", "run": "rx_home", "stop": "st2", "receive": {"kind": "call", "who": "g2"}}],
                    "text": "오늘만 / 빠짐: 민수",
                },
                pressed_at="2027-02-08T12:41:00+09:00",
            ),
            device="dev_ph",
        )
        self.assertEqual(ans["result"], "done")

        # Driver answered -> known for BOTH runs (same van va)
        _http(
            self.base_url, "POST", "/api/press",
            _press("p_dk", "driver_knows", {"issue": "is_161", "run": "rx_in", "how": "he_answered"}, pressed_at="2027-02-08T12:42:00+09:00"),
            device="dev_ph",
        )
        _, day = _http(self.base_url, "GET", "/api/day/2027-02-08", device="dev_ph")
        for rid in ("rx_in", "rx_home"):
            r = next(x for x in day["runs"] if x["run"] == rid)
            self.assertEqual(r["told"]["state"], "known")
            self.assertEqual(r["needs"], [])

        # 15:40: ready list in day.ready_now matches ready_snapshot and excludes k1
        _http(self.base_url, "POST", "/test/at", {"time": "2027-02-08T15:40:00+09:00"})
        _, day_phone = _http(self.base_url, "GET", "/api/day/2027-02-08", device="dev_ph")
        r_home = next(x for x in day_phone["runs"] if x["run"] == "rx_home")
        self.assertEqual(day_phone["ready_now"], [r_home["ready_snapshot"]])
        self.assertNotIn("k1", [c["child"] for c in day_phone["ready_now"][0]["children"]])
        k1 = next(c for c in day_phone["children"] if c["child"] == "k1")
        self.assertEqual(k1["presence"], "absent")

        # Next Monday (2027-02-15): k1 is back on both runs; usual is unchanged so both are quiet
        _, next_mon = _http(self.base_url, "GET", "/api/day/2027-02-15", device="dev_ph")
        for rid in ("rx_in", "rx_home"):
            r = next(x for x in next_mon["runs"] if x["run"] == rid)
            self.assertIn("k1", [e["child"] for e in r["entries"]])
            self.assertEqual(r["needs"], [])

    def test_offline_16_2_case_a_over_http(self) -> None:
        acad = _mini_academy()
        _http(self.base_url, "POST", "/test/reset", {"academy": acad, "now": "2027-02-10T14:58:00+09:00"})
        # Seed last Wednesday's given lists
        _http(
            self.base_url, "POST", "/api/press",
            _press(
                "s_wed", "list_given",
                {
                    "date": "2027-02-03",
                    "runs": [{"run": "rw_home", "van": "va", "leaves": "15:15"}, {"run": "rw2_home", "van": "vb", "leaves": "16:15"}],
                    "entries": [
                        {"child": "k2", "run": "rw_home", "stop": "st2", "receive": {"kind": "call", "who": "g2"}},
                        {"child": "k1", "run": "rw2_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
                    ],
                    "without_text": True,
                },
                pressed_at="2027-02-03T12:00:00+09:00",
            ),
            device="dev_ph",
        )
        # Reconnect at 20:00 and upload offline queue from 15:06..15:40
        _http(self.base_url, "POST", "/test/at", {"time": "2027-02-10T20:00:00+09:00"})
        queue = [
            _press(
                "off_1", "receiver_set",
                {"child": "k2", "way": "home", "receive": {"kind": "call", "who": "g1_aunt"}, "scope": "today", "date": "2027-02-10"},
                was={"kind": "call", "who": "g2"}, line=False, pressed_at="2027-02-10T15:06:00+09:00",
            ),
            _press(
                "off_2", "list_handed",
                {
                    "issue": "is_off1", "date": "2027-02-10",
                    "runs": [{"run": "rw_home", "van": "va", "leaves": "15:15"}],
                    "entries": [{"child": "k2", "run": "rw_home", "stop": "st2", "receive": {"kind": "call", "who": "g1_aunt"}}],
                    "text": "오늘만 지우 이모",
                },
                line=False, pressed_at="2027-02-10T15:06:30+09:00",
            ),
            _press(
                "off_3", "driver_knows",
                {"issue": "is_off1", "run": "rw_home", "how": "i_called"},
                line=False, pressed_at="2027-02-10T15:07:00+09:00",
            ),
            _press(
                "off_4", "child_absent",
                {"child": "k1", "date": "2027-02-10"},
                was="none", line=False, pressed_at="2027-02-10T15:40:00+09:00",
            ),
        ]
        # Ask held first -> all unknown
        _, held = _http(
            self.base_url, "POST", "/api/held",
            {"presses": [q["press"] for q in queue]}, device="dev_ph",
        )
        self.assertTrue(all(h["state"] == "unknown" for h in held["held"]))
        # Send in order -> all done, nothing refused even though runs are long over
        for q in queue:
            st, ans = _http(self.base_url, "POST", "/api/press", q, device="dev_ph")
            self.assertEqual(st, 200)
            self.assertEqual(ans["result"], "done")
        # Next Wednesday (2027-02-17): k2 receiver is grandmother (g2) again, usual unchanged so rw_home is quiet
        _, next_wed = _http(self.base_url, "GET", "/api/day/2027-02-17", device="dev_ph")
        k2 = next(c for c in next_wed["children"] if c["child"] == "k2")
        self.assertEqual(k2["receive"]["who"]["id"], "g2")
        rw = next(r for r in next_wed["runs"] if r["run"] == "rw_home")
        self.assertEqual(rw["needs"], [])

    def test_two_devices_at_once_and_long_poll(self) -> None:
        _http(self.base_url, "POST", "/test/reset", {"academy": _mini_academy(), "now": "2027-02-08T12:00:00+09:00"})

        # Concurrent presses from phone and pc
        results: dict[str, Any] = {}

        def send_press(name: str, dev: str, body: dict[str, Any]) -> None:
            st, ans = _http(self.base_url, "POST", "/api/press", body, device=dev)
            results[name] = (st, ans)

        t1 = threading.Thread(
            target=send_press,
            args=("ph", "dev_ph", _press("race_ph", "child_absent", {"child": "k1", "date": "2027-02-08"}, was="none")),
        )
        t2 = threading.Thread(
            target=send_press,
            args=("pc", "dev_pc", _press("race_pc", "child_absent", {"child": "k2", "date": "2027-02-08"}, was="none")),
        )
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(results["ph"][0], 200)
        self.assertEqual(results["pc"][0], 200)
        self.assertEqual(results["ph"][1]["result"], "done")
        self.assertEqual(results["pc"][1]["result"], "done")

        # Held-open /api/changes wakes immediately on a press
        _, day_now = _http(self.base_url, "GET", "/api/day/2027-02-08", device="dev_ph")
        cur_ver = day_now["version"]
        poll_box: dict[str, Any] = {}

        def waiter() -> None:
            t0 = time.monotonic()
            st, body = _http(
                self.base_url, "GET",
                f"/api/changes?date=2027-02-08&gen=1&after={cur_ver}",
                device="dev_pc", timeout=5.0,
            )
            poll_box["res"] = (st, body, time.monotonic() - t0)

        wt = threading.Thread(target=waiter)
        wt.start()
        time.sleep(0.15)
        _http(
            self.base_url, "POST", "/api/press",
            _press("wake_1", "child_absent", {"child": "k3", "date": "2027-02-08"}, was="none"),
            device="dev_ph",
        )
        wt.join(timeout=5)
        st, body, elapsed = poll_box["res"]
        self.assertEqual(st, 200)
        self.assertTrue(body["changed"])
        self.assertGreater(body["version"], cur_ver)
        self.assertLess(elapsed, 1.5)

        # Gen mismatch returns at once
        t0 = time.monotonic()
        st, gm = _http(
            self.base_url, "GET",
            f"/api/changes?date=2027-02-08&gen=99&after={body['version']}",
            device="dev_pc",
        )
        self.assertEqual(st, 200)
        self.assertTrue(gm["changed"])
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_refusals_keeper_restore_and_stop(self) -> None:
        _http(self.base_url, "POST", "/test/reset", {"academy": _mini_academy(), "now": "2027-02-08T12:00:00+09:00"})

        # Missing X-Device -> 401
        st, body = _http(self.base_url, "GET", "/api/session", device=None)
        self.assertEqual(st, 401)
        self.assertEqual(body["code"], "unauthenticated")

        # Unknown X-Device -> 401
        st, body = _http(self.base_url, "GET", "/api/session", device="no_such")
        self.assertEqual(st, 401)
        self.assertEqual(body["code"], "unauthenticated")

        # Keeper cannot make academy decisions
        st, body = _http(
            self.base_url, "POST", "/api/press",
            _press("kp_1", "child_absent", {"child": "k1", "date": "2027-02-08"}, was="none"),
            device="dev_pc", role="keeper",
        )
        self.assertEqual(st, 200)
        self.assertEqual(body["result"], "refused")
        self.assertEqual(body["code"], "role_denied")

        # child_delete without host word -> host_word_required
        st, body = _http(
            self.base_url, "POST", "/api/press",
            _press("del_no", "child_delete", {"child": "k3"}, was=None),
            device="dev_pc", role="keeper",
        )
        self.assertEqual(body["result"], "refused")
        self.assertEqual(body["code"], "host_word_required")

        # stop(all) -> academy press answers later, then go_on lifts it
        st, _ = _http(
            self.base_url, "POST", "/api/press",
            _press("st_all", "stop", {"level": "all", "reason": "incident"}, was=False),
            device="dev_pc", role="keeper",
        )
        self.assertEqual(st, 200)
        st, lat = _http(
            self.base_url, "POST", "/api/press",
            _press("during_stop", "child_absent", {"child": "k1", "date": "2027-02-08"}, was="none"),
            device="dev_ph",
        )
        self.assertEqual(lat["result"], "later")
        self.assertEqual(lat["reason"], "incident")
        _http(
            self.base_url, "POST", "/api/press",
            _press("go_all", "go_on", {"level": "all", "reason": "incident"}, was=True),
            device="dev_pc", role="keeper",
        )
        st, after_go = _http(
            self.base_url, "POST", "/api/press",
            _press("during_stop", "child_absent", {"child": "k1", "date": "2027-02-08"}, was="none"),
            device="dev_ph",
        )
        self.assertEqual(after_go["result"], "done")

        # Cut off device stays cut off after restore; approved device becomes waiting
        _http(
            self.base_url, "POST", "/api/press",
            _press("off_ph", "device_off", {"device": "dev_ph"}, was="approved"),
            device="dev_pc", role="head",
        )
        st, rest = _http(self.base_url, "POST", "/test/restore", {"time": "2027-02-08T12:00:00+09:00"})
        self.assertEqual(st, 200)
        self.assertEqual(rest["gen"], 2)
        st, b_ph = _http(self.base_url, "GET", "/api/session", device="dev_ph")
        self.assertEqual(st, 403)
        self.assertEqual(b_ph["code"], "device_cut_off")
        st, b_pc = _http(self.base_url, "GET", "/api/session", device="dev_pc")
        self.assertEqual(st, 403)
        self.assertEqual(b_pc["code"], "device_not_approved")

    def test_server_live_clock_and_real_academy_smoke(self) -> None:
        raw_acad = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        srv, svc = create_server(0, now="2027-01-11T12:00:00+09:00", academy=raw_acad, long_poll_timeout=0.2)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            url = f"http://127.0.0.1:{port}"
            st, s1 = _http(url, "GET", "/api/session", device="phone")
            self.assertEqual(st, 200)
            st, d1 = _http(url, "GET", "/api/day/2027-01-11", device="phone")
            self.assertEqual(st, 200)
            self.assertEqual(validate(d1, "#/$defs/day_answer"), [])
            st, k1 = _http(url, "GET", "/api/keep", device="phone")
            self.assertEqual(st, 200)
            self.assertEqual(validate(k1, "#/$defs/keep_answer"), [])
            st, p1 = _http(url, "GET", "/api/periods", device="phone")
            self.assertEqual(st, 200)
            st, u1 = _http(url, "GET", "/api/usual/term-2027-1/mon", device="phone")
            self.assertEqual(st, 200)
            st, dv = _http(url, "GET", "/api/devices", device="phone")
            self.assertEqual(st, 200)
            st, en = _http(url, "GET", "/api/enrolments", device="phone")
            self.assertEqual(st, 200)
            # Check /test/at stops live clock advancement
            _http(url, "POST", "/test/at", {"time": "2027-01-11T14:00:00+09:00"})
            time.sleep(0.05)
            _, s2 = _http(url, "GET", "/api/session", device="phone")
            self.assertEqual(s2["now"], "2027-01-11T14:00:00+09:00")
        finally:
            svc.close()
            srv.shutdown()
            srv.server_close()

    def test_all_contract_cases_pass(self) -> None:
        schema = load_schema()
        cases = load_case_files()
        svc = Service(schema=schema, deletion_open=True, open_all_actions=True)
        failures = []
        for case in cases:
            res = play_case(svc, case, schema=schema)
            if not res["ok"]:
                failures.append(format_result(res))
        self.assertEqual(failures, [], "\n".join(failures))


class Round4RulesTests(unittest.TestCase):
    """The 20 deciding cases after round 4."""

    MON_0 = "2027-01-11"  # 4 weeks before MON_4
    MON_1 = "2027-01-18"
    MON_2 = "2027-01-25"
    MON_3 = "2027-02-01"
    MON_4 = "2027-02-08"
    MON_5 = "2027-02-15"
    MON_6 = "2027-02-22"

    def _r4_academy(self, *, mon_confirmed: bool = True, fetched_child: bool = False) -> dict[str, Any]:
        acad = _mini_academy()
        acad["contract"] = 2
        # Single usual Monday home run r_home with k1 (g1) and k2 (g2)
        acad["runs"] = [
            {
                "period": "p1", "weekday": "mon", "run": "r_home", "van": "va",
                "way": "home", "leaves": "15:50", "ends": "16:10",
                "from": "2027-01-01", "to": None,
            },
            {
                "period": "p1", "weekday": "mon", "run": "r_alt", "van": "vb",
                "way": "home", "leaves": "16:20", "ends": "16:40",
                "from": "2027-01-01", "to": None,
            },
        ]
        acad["usual_rides"] = [
            {
                "period": "p1", "child": "k1", "weekday": "mon", "way": "home",
                "mode": "fetched" if fetched_child else "run",
                "run": None if fetched_child else "r_home",
                "stop": None if fetched_child else "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "p1", "child": "k2", "weekday": "mon", "way": "home",
                "mode": "run", "run": "r_home", "stop": "st2",
                "receive": {"kind": "call", "who": {"id": "g2", "label": "지우 할머니", "relation": "grandmother"}, "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
        ]
        acad["enrolments"] = [
            en for en in acad["enrolments"] if en["child"] in ("k1", "k2")
        ]
        for en in acad["enrolments"]:
            en["joined"] = "2027-01-01"
            en["terms"] = [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}]
        st = "usual" if mon_confirmed else "draft"
        acad["weekday_states"] = [
            {"weekday": "mon", "in": st, "home": st},
            {"weekday": "tue", "in": "draft", "home": "draft"},
            {"weekday": "wed", "in": "draft", "home": "draft"},
            {"weekday": "thu", "in": "draft", "home": "draft"},
            {"weekday": "fri", "in": "draft", "home": "draft"},
        ]
        acad["periods"] = [
            {
                "period": "p1", "title": "term",
                "spans": [{"from": "2027-01-01", "to": None}],
                "active": True, "copied_from": None,
            }
        ]
        acad["closed_days"] = []
        return acad

    def _new_svc(self, now_date: str, clock: str = "12:00", *, tell_usual: bool = True, fetched_child: bool = False) -> tuple[Service, list[int]]:
        acad = self._r4_academy(fetched_child=fetched_child)
        svc = Service(acad, f"{now_date}T{clock}:00+09:00", open_all_actions=True)
        seq = [0]
        if tell_usual:
            self._tell_run(svc, seq, now_date, "12:00", "r_home", give=True)
        return svc, seq

    def _press(self, svc: Service, seq: list[int], action: str, inp: dict[str, Any], date_str: str, clock: str, was: Any = None, *, press_id: str | None = None) -> dict[str, Any]:
        seq[0] += 1
        pid = press_id or f"r4_{seq[0]}"
        ts = f"{date_str}T{clock}:00+09:00"
        svc.at(ts)
        st, ans = svc.request("dev_ph", "POST", "/api/press", _press(pid, action, inp, was=was, pressed_at=ts), contract="2")
        self.assertEqual(st, 200, ans)
        return ans

    def _day_run(self, svc: Service, date_str: str, clock: str = "12:00", run_id: str = "r_home") -> dict[str, Any]:
        svc.at(f"{date_str}T{clock}:00+09:00")
        st, day = svc.request("dev_ph", "GET", f"/api/day/{date_str}", None, contract="2")
        self.assertEqual(st, 200, day)
        return next(r for r in day["runs"] if r["run"] == run_id)

    def _entries_input(self, run_view: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for e in run_view["entries"]:
            rec: dict[str, Any] = {"kind": e["receive"]["kind"]}
            if rec["kind"] == "call":
                rec["who"] = e["receive"]["who"]["id"]
            out.append({
                "child": e["child"],
                "run": run_view["run"],
                "stop": e["stop"]["id"] if e["stop"] else None,
                "receive": rec,
            })
        return out

    def _tell_run(self, svc: Service, seq: list[int], date_str: str, clock: str, run_id: str = "r_home", *, give: bool = True) -> str:
        rv = self._day_run(svc, date_str, clock, run_id)
        seq[0] += 1
        iss_id = f"iss_{seq[0]}"
        ans = self._press(
            svc, seq, "list_handed",
            {
                "issue": iss_id, "date": date_str,
                "runs": [{"run": run_id, "van": rv["van"], "leaves": rv["leaves"]}],
                "entries": self._entries_input(rv),
                "text": "list",
            },
            date_str, clock,
        )
        self.assertEqual(ans["result"], "done", ans)
        if give:
            ans2 = self._press(svc, seq, "list_given", {"issues": [iss_id]}, date_str, clock)
            self.assertEqual(ans2["result"], "done", ans2)
        return iss_id

    def test_01_quiet_all_day_four_weeks_after_usual_told(self) -> None:
        svc, _ = self._new_svc(self.MON_0, tell_usual=True)
        for clock in ("12:00", "15:35", "15:55", "16:20"):
            self.assertEqual(self._day_run(svc, self.MON_4, clock)["needs"], [])

    def test_02_exception_last_monday_today_no_change_is_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(svc, seq, "child_absent", {"child": "k1", "date": self.MON_3}, self.MON_3, "12:10", "none")
        self._tell_run(svc, seq, self.MON_3, "12:15", give=True)
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00")["needs"], [])

    def test_03_exception_last_monday_and_same_exception_today_gives(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(svc, seq, "child_absent", {"child": "k1", "date": self.MON_3}, self.MON_3, "12:10", "none")
        self._tell_run(svc, seq, self.MON_3, "12:15", give=True)
        self._press(svc, seq, "child_absent", {"child": "k1", "date": self.MON_4}, self.MON_4, "12:10", "none")
        self.assertIn("give", self._day_run(svc, self.MON_4, "12:15")["needs"])

    def test_04_copied_never_pasted_last_monday_today_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_0, tell_usual=True)
        self._press(svc, seq, "child_absent", {"child": "k1", "date": self.MON_3}, self.MON_3, "12:10", "none")
        self._tell_run(svc, seq, self.MON_3, "12:15", give=False)
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00")["needs"], [])

    def test_05_from_now_on_after_given_last_monday_gives_usual_changed(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        ans = self._press(
            svc, seq, "ride_set",
            {
                "children": ["k1"], "way": "home", "mode": "run", "run": "r_alt",
                "stop": "st1", "receive": {"kind": "call", "who": "g1"},
                "scope": "from_date", "date": self.MON_3, "weekdays": ["mon"],
            },
            self.MON_3, "12:30",
            [{"child": "k1", "mode": "run", "run": "r_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
        )
        self.assertEqual(ans["result"], "done", ans)
        needs = self._day_run(svc, self.MON_4, "12:00")["needs"]
        self.assertIn("give", needs)
        self.assertIn("usual_changed", needs)

    def test_06_from_now_on_then_given_today_is_quiet_and_next_monday_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(
            svc, seq, "ride_set",
            {
                "children": ["k1"], "way": "home", "mode": "run", "run": "r_alt",
                "stop": "st1", "receive": {"kind": "call", "who": "g1"},
                "scope": "from_date", "date": self.MON_3, "weekdays": ["mon"],
            },
            self.MON_3, "12:30",
            [{"child": "k1", "mode": "run", "run": "r_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
        )
        self._tell_run(svc, seq, self.MON_4, "12:15", "r_home", give=True)
        self.assertEqual(self._day_run(svc, self.MON_4, "12:20", "r_home")["needs"], [])
        self.assertEqual(self._day_run(svc, self.MON_5, "12:00", "r_home")["needs"], [])

    def test_07_from_now_on_then_copied_only_today_next_monday_usual_changed(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(
            svc, seq, "ride_set",
            {
                "children": ["k1"], "way": "home", "mode": "run", "run": "r_alt",
                "stop": "st1", "receive": {"kind": "call", "who": "g1"},
                "scope": "from_date", "date": self.MON_3, "weekdays": ["mon"],
            },
            self.MON_3, "12:30",
            [{"child": "k1", "mode": "run", "run": "r_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
        )
        self._tell_run(svc, seq, self.MON_4, "12:15", "r_home", give=False)
        self.assertEqual(self._day_run(svc, self.MON_4, "12:20", "r_home")["needs"], [])
        self.assertIn("confirm_pasted", self._day_run(svc, self.MON_4, "15:35", "r_home")["needs"])
        next_needs = self._day_run(svc, self.MON_5, "12:00", "r_home")["needs"]
        self.assertIn("give", next_needs)
        self.assertIn("usual_changed", next_needs)

    def test_08_from_now_on_two_weeks_ahead(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(
            svc, seq, "ride_set",
            {
                "children": ["k1"], "way": "home", "mode": "run", "run": "r_alt",
                "stop": "st1", "receive": {"kind": "call", "who": "g1"},
                "scope": "from_date", "date": self.MON_5, "weekdays": ["mon"],
            },
            self.MON_3, "12:30",
            [{"child": "k1", "mode": "run", "run": "r_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
        )
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"], [])
        needs_2w = self._day_run(svc, self.MON_5, "12:00", "r_home")["needs"]
        self.assertIn("give", needs_2w)
        self.assertIn("usual_changed", needs_2w)

    def test_09_from_now_on_undone_before_the_day_is_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        ans = self._press(
            svc, seq, "ride_set",
            {
                "children": ["k1"], "way": "home", "mode": "run", "run": "r_alt",
                "stop": "st1", "receive": {"kind": "call", "who": "g1"},
                "scope": "from_date", "date": self.MON_4, "weekdays": ["mon"],
            },
            self.MON_3, "12:30",
            [{"child": "k1", "mode": "run", "run": "r_home", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}],
            press_id="p_fno_undo",
        )
        self.assertEqual(ans["result"], "done", ans)
        self.assertTrue(ans.get("undo"), ans)
        undo_ans = self._press(svc, seq, "undo", {"press": "p_fno_undo"}, self.MON_3, "12:35")
        self.assertEqual(undo_ans["result"], "done", undo_ans)
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"], [])

    def test_10_usual_never_told_gives(self) -> None:
        svc, _ = self._new_svc(self.MON_4, tell_usual=False)
        needs = self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"]
        self.assertIn("give", needs)
        self.assertNotIn("usual_changed", needs)

    def test_11_usual_confirmed_they_know_this_without_text_is_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=False)
        rv = self._day_run(svc, self.MON_3, "12:00", "r_home")
        ans = self._press(
            svc, seq, "list_given",
            {
                "date": self.MON_3,
                "runs": [{"run": "r_home", "van": rv["van"], "leaves": rv["leaves"]}],
                "entries": self._entries_input(rv),
                "without_text": True,
            },
            self.MON_3, "12:05",
        )
        self.assertEqual(ans["result"], "done", ans)
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"], [])

    def test_12_change_today_then_undone_nothing_copied_is_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(
            svc, seq, "child_absent", {"child": "k1", "date": self.MON_4},
            self.MON_4, "12:10", "none", press_id="p_tmp_abs",
        )
        self._press(svc, seq, "undo", {"press": "p_tmp_abs"}, self.MON_4, "12:15")
        self.assertEqual(self._day_run(svc, self.MON_4, "12:20", "r_home")["needs"], [])

    def test_13_person_marked_not_to_be_called_today(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        ans = self._press(
            svc, seq, "person_set",
            {
                "person": "g1", "label": "민수 어머니", "phone": "010-0000-0001",
                "child": "k1", "relation": "mother", "is_contact": True, "may_call": False,
            },
            self.MON_4, "12:10",
            {"label": "민수 어머니", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": True},
        )
        self.assertEqual(ans["result"], "done", ans)
        rv = self._day_run(svc, self.MON_4, "12:15", "r_home")
        self.assertIn("give", rv["needs"])
        self.assertIn("receiver_not_called", rv["needs"])
        k1_entry = next(e for e in rv["entries"] if e["child"] == "k1")
        self.assertEqual(k1_entry["receive"]["kind"], "not_known")

    def test_14_not_called_person_for_fetched_child_raises_no_warning(self) -> None:
        svc, seq = self._new_svc(self.MON_4, tell_usual=False, fetched_child=True)
        self._press(
            svc, seq, "person_set",
            {
                "person": "g1", "label": "민수 어머니", "phone": "010-0000-0001",
                "child": "k1", "relation": "mother", "is_contact": True, "may_call": False,
            },
            self.MON_4, "12:10",
            {"label": "민수 어머니", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": True},
        )
        svc.at(f"{self.MON_4}T12:15:00+09:00")
        _, day = svc.request("dev_ph", "GET", f"/api/day/{self.MON_4}", None, contract="2")
        k1 = next(c for c in day["children"] if c["child"] == "k1")
        self.assertEqual(k1["home"]["mode"], "fetched")
        self.assertNotIn("receiver_not_called", k1["attention"])
        self.assertFalse(any(a["code"] == "receiver_not_called" for a in day["attention"]))

    def test_15_new_period_opens_never_told_gives(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(svc, seq, "period_close", {"period": "p1", "to": "2027-02-07"}, self.MON_3, "18:00")
        self._press(
            svc, seq, "period_open",
            {"period": "p2", "title": "winter", "from": "2027-02-08", "to": None, "copy_runs_from": "p1"},
            self.MON_3, "18:05",
        )
        self._press(
            svc, seq, "ride_set",
            {
                "children": ["k1"], "way": "home", "mode": "run", "run": "r_home",
                "stop": "st1", "receive": {"kind": "call", "who": "g1"},
                "scope": "from_date", "date": self.MON_4, "weekdays": ["mon"],
            },
            self.MON_3, "18:10",
            [{"child": "k1", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
        )
        needs = self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"]
        self.assertIn("give", needs)
        self.assertNotIn("usual_changed", needs)

    def test_16_term_taken_up_again_after_holidays_is_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_0, tell_usual=True)
        self._press(svc, seq, "period_close", {"period": "p1", "to": "2027-01-17"}, self.MON_0, "18:00")
        self._press(
            svc, seq, "period_open",
            {"period": "p_hol", "title": "winter", "from": "2027-01-18", "to": "2027-02-07", "copy_runs_from": "p1"},
            self.MON_0, "18:05",
        )
        self._press(
            svc, seq, "period_again",
            {"period": "p1", "from": "2027-02-08", "to": None},
            self.MON_0, "18:10",
        )
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"], [])

    def test_17_public_holiday_last_monday_week_before_told_is_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_2, tell_usual=True)
        self._press(svc, seq, "day_closed", {"date": self.MON_3, "state": "closed"}, self.MON_2, "18:00")
        self.assertEqual(self._day_run(svc, self.MON_4, "12:00", "r_home")["needs"], [])

    def test_18_run_cancelled_today_gives_next_monday_quiet(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        self._press(
            svc, seq, "run_set",
            {"run": "r_home", "kind": "cancelled", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "date": self.MON_4},
            self.MON_4, "12:10",
        )
        self.assertIn("give", self._day_run(svc, self.MON_4, "12:15", "r_home")["needs"])
        self._tell_run(svc, seq, self.MON_4, "12:20", "r_home", give=True)
        self.assertEqual(self._day_run(svc, self.MON_5, "12:00", "r_home")["needs"], [])

    def test_19_duplicate_press_counts_once_and_restore_bumps_generation(self) -> None:
        svc, seq = self._new_svc(self.MON_3, tell_usual=True)
        body = _press("p_dup_r4", "child_absent", {"child": "k1", "date": self.MON_4}, was="none", pressed_at=f"{self.MON_4}T12:10:00+09:00")
        svc.at(f"{self.MON_4}T12:10:00+09:00")
        _, a1 = svc.request("dev_ph", "POST", "/api/press", body, contract="2")
        _, a2 = svc.request("dev_ph", "POST", "/api/press", body, contract="2")
        self.assertEqual(a1["result"], "done")
        self.assertEqual(a2["result"], "already")
        self._press(svc, seq, "child_absent", {"child": "k2", "date": self.MON_4}, self.MON_4, "12:20", "none")
        rest = svc.restore(f"{self.MON_4}T12:15:00+09:00")
        self.assertEqual(rest["gen"], 2)
        svc.host({"kind": "approve_device", "device": "dev_ph"})
        svc.at(f"{self.MON_4}T12:25:00+09:00")
        _, day = svc.request("dev_ph", "GET", f"/api/day/{self.MON_4}", None, contract="2")
        self.assertEqual(day["gen"], 2)
        by_id = {c["child"]: c["presence"] for c in day["children"]}
        self.assertEqual(by_id["k1"], "absent")
        self.assertEqual(by_id["k2"], "expected")

    def test_20_older_contract_version_refused(self) -> None:
        svc, _ = self._new_svc(self.MON_4, tell_usual=False)
        st, body = svc.request("dev_ph", "GET", "/api/session", None, contract="1")
        self.assertEqual(st, 400)
        self.assertEqual(body["code"], "version_mismatch")


class WeekdayConfirmTests(unittest.TestCase):
    """Tests for weekday_confirm preserving pickup minutes and today-only changes."""

    def _new_academy_svc(self, now: str) -> Service:
        acad = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        return Service(acad, now)

    def _confirm(
        self,
        svc: Service,
        pid: str,
        weekday: str,
        ways: list[str],
        first_day: str,
        *,
        preview: bool,
        digest: str | None,
        moves: list[dict[str, Any]] | None = None,
        pressed_at: str,
    ) -> dict[str, Any]:
        st, body = svc.request(
            "pc",
            "POST",
            "/api/press",
            _press(
                pid,
                "weekday_confirm",
                {
                    "period": "term-2027-1",
                    "weekday": weekday,
                    "ways": ways,
                    "first_day": first_day,
                    "moves": moves or [],
                    "preview": preview,
                    "digest": digest,
                },
                pressed_at=pressed_at,
                day=0,
            ),
            role="head",
        )
        self.assertEqual(st, 200, body)
        return body

    def _run_ats(self, svc: Service, date_str: str, run_id: str) -> dict[str, str | None]:
        st, day = svc.request("pc", "GET", f"/api/day/{date_str}", None, role="head")
        self.assertEqual(st, 200, day)
        run = next(r for r in day["runs"] if r["run"] == run_id)
        return {e["child"]: e.get("at") for e in run["entries"]}

    def test_weekday_confirm_preserves_pickup_minutes(self) -> None:
        svc = self._new_academy_svc("2027-01-11T12:00:00+09:00")
        before = self._run_ats(svc, "2027-01-12", "tue-r01")
        self.assertEqual(before.get("c09"), "13:38")
        self.assertEqual(before.get("c11"), "13:30")

        prev = self._confirm(
            svc, "p_tue_prev", "tue", ["in"], "2027-01-12",
            preview=True, digest=None, pressed_at="2027-01-11T12:00:00+09:00",
        )
        self.assertEqual(prev["result"], "done", prev)
        conf = self._confirm(
            svc, "p_tue_conf", "tue", ["in"], "2027-01-12",
            preview=False, digest=prev["preview"]["digest"], pressed_at="2027-01-11T12:01:00+09:00",
        )
        self.assertEqual(conf["result"], "done", conf)

        same_day = self._run_ats(svc, "2027-01-12", "tue-r01")
        # 2027-01-18..29 is winter-2027; next term-2027-1 Tuesday is 2027-02-02.
        next_week = self._run_ats(svc, "2027-02-02", "tue-r01")
        self.assertEqual(same_day.get("c09"), "13:38")
        self.assertEqual(same_day.get("c11"), "13:30")
        self.assertEqual(next_week.get("c09"), "13:38")
        self.assertEqual(next_week.get("c11"), "13:30")

        st, usual = svc.request("pc", "GET", "/api/usual/term-2027-1/tue", None, role="head")
        self.assertEqual(st, 200, usual)
        usual_ats = {
            r["child"]: r.get("at")
            for r in usual["rides"]
            if r["way"] == "in" and r["child"] in ("c09", "c11")
        }
        self.assertEqual(usual_ats, {"c09": "13:38", "c11": "13:30"})

    def test_weekday_confirm_today_only_at_change_stays_only_today_and_digest_tracks_at(self) -> None:
        svc = self._new_academy_svc("2027-01-12T10:00:00+09:00")
        prev_before = self._confirm(
            svc, "p_at_prev0", "tue", ["in"], "2027-01-12",
            preview=True, digest=None, pressed_at="2027-01-12T10:00:00+09:00",
        )
        st, ch_at = svc.request(
            "pc",
            "POST",
            "/api/press",
            _press(
                "p_at_today",
                "ride_set",
                {
                    "children": ["c09"],
                    "way": "in",
                    "mode": "run",
                    "run": "tue-r01",
                    "at": "13:45",
                    "scope": "today",
                    "date": "2027-01-12",
                },
                was=[{
                    "child": "c09",
                    "mode": "run",
                    "run": "tue-r01",
                    "stop": "pl09",
                    "receive": {"kind": "call", "who": "p09"},
                    "at": "13:38",
                }],
                pressed_at="2027-01-12T10:01:00+09:00",
            ),
            role="head",
        )
        self.assertEqual(st, 200, ch_at)
        self.assertEqual(ch_at["result"], "done", ch_at)

        prev_after = self._confirm(
            svc, "p_at_prev1", "tue", ["in"], "2027-01-12",
            preview=True, digest=None, pressed_at="2027-01-12T10:02:00+09:00",
        )
        self.assertNotEqual(prev_before["preview"]["digest"], prev_after["preview"]["digest"])
        c09_item = next(
            it for it in prev_after["preview"]["items"]
            if it["child"] == "c09" and it["way"] == "in"
        )
        self.assertEqual(c09_item["part"], "only_today", c09_item)

        conf = self._confirm(
            svc, "p_at_conf", "tue", ["in"], "2027-01-12",
            preview=False, digest=prev_after["preview"]["digest"], pressed_at="2027-01-12T10:03:00+09:00",
        )
        self.assertEqual(conf["result"], "done", conf)
        # Default confirm keeps usual pickup minute (13:38) on the next term Tuesday.
        self.assertEqual(self._run_ats(svc, "2027-02-02", "tue-r01").get("c09"), "13:38")

    def test_weekday_confirm_today_only_differences_stay_only_today(self) -> None:
        # 1) fetched usual overridden by a one-day van ride (c17 Mon home: fetched -> mon-r10)
        svc = self._new_academy_svc("2027-01-11T10:00:00+09:00")
        st, r1 = svc.request(
            "pc", "POST", "/api/press",
            _press(
                "p_c17_today", "ride_set",
                {
                    "children": ["c17"], "way": "home", "mode": "run", "run": "mon-r10",
                    "scope": "today", "date": "2027-01-11",
                },
                was=[{"child": "c17", "mode": "fetched", "run": None, "stop": None, "receive": {"kind": "call", "who": "p17"}}],
                pressed_at="2027-01-11T10:01:00+09:00",
            ),
            role="head",
        )
        self.assertEqual((st, r1["result"]), (200, "done"), r1)

        # 2) receiver changed inside ride_set with same run (c09 Mon home: call p09 -> alone)
        st, r2 = svc.request(
            "pc", "POST", "/api/press",
            _press(
                "p_c09_rec_today", "ride_set",
                {
                    "children": ["c09"], "way": "home", "mode": "run", "run": "mon-r17",
                    "receive": {"kind": "alone"}, "scope": "today", "date": "2027-01-11",
                },
                was=[{"child": "c09", "mode": "run", "run": "mon-r17", "stop": "pl09", "receive": {"kind": "call", "who": "p09"}}],
                pressed_at="2027-01-11T10:02:00+09:00",
            ),
            role="head",
        )
        self.assertEqual((st, r2["result"]), (200, "done"), r2)

        # 3) stop changed on way="in" via stop_set (c09 Mon in: pl09 -> pl01)
        st, r3 = svc.request(
            "pc", "POST", "/api/press",
            _press(
                "p_c09_stop_in", "stop_set",
                {"child": "c09", "way": "in", "stop": "pl01", "scope": "today", "date": "2027-01-11"},
                was="pl09",
                pressed_at="2027-01-11T10:03:00+09:00",
            ),
            role="head",
        )
        self.assertEqual((st, r3["result"]), (200, "done"), r3)

        prev = self._confirm(
            svc, "p_mon_prev", "mon", ["in", "home"], "2027-01-11",
            preview=True, digest=None, pressed_at="2027-01-11T10:04:00+09:00",
        )
        by_key = {(it["child"], it["way"]): it for it in prev["preview"]["items"]}
        self.assertEqual(by_key[("c17", "home")]["part"], "only_today", by_key[("c17", "home")])
        self.assertEqual(by_key[("c09", "home")]["part"], "only_today", by_key[("c09", "home")])
        self.assertEqual(by_key[("c09", "in")]["part"], "only_today", by_key[("c09", "in")])

        conf = self._confirm(
            svc, "p_mon_conf", "mon", ["in", "home"], "2027-01-11",
            preview=False, digest=prev["preview"]["digest"], pressed_at="2027-01-11T10:05:00+09:00",
        )
        self.assertEqual(conf["result"], "done", conf)

        # 2027-01-18..29 is winter-2027; next term-2027-1 Monday is 2027-02-01.
        st, next_mon = svc.request("pc", "GET", "/api/day/2027-02-01", None, role="head")
        self.assertEqual(st, 200, next_mon)
        c17_next = next(c for c in next_mon["children"] if c["child"] == "c17")
        c09_next = next(c for c in next_mon["children"] if c["child"] == "c09")
        self.assertEqual(c17_next["home"]["mode"], "fetched", c17_next)
        self.assertEqual(c09_next["receive"]["kind"], "call", c09_next)
        self.assertEqual(c09_next["receive"]["who"]["id"], "p09", c09_next)
        in_run = next(r for r in next_mon["runs"] if r["run"] == "mon-r01")
        c09_in_entry = next(e for e in in_run["entries"] if e["child"] == "c09")
        self.assertEqual(c09_in_entry["stop"]["id"], "pl09", c09_in_entry)

        # 4) stop changed inside ride_set with same run (c09 Mon in: pl09 -> pl01)
        svc2 = self._new_academy_svc("2027-01-11T10:00:00+09:00")
        st, r4 = svc2.request(
            "pc", "POST", "/api/press",
            _press(
                "p_c09_stop_ride", "ride_set",
                {
                    "children": ["c09"], "way": "in", "mode": "run", "run": "mon-r01",
                    "stop": "pl01", "scope": "today", "date": "2027-01-11",
                },
                was=[{"child": "c09", "mode": "run", "run": "mon-r01", "stop": "pl09", "receive": {"kind": "call", "who": "p09"}}],
                pressed_at="2027-01-11T10:01:00+09:00",
            ),
            role="head",
        )
        self.assertEqual((st, r4["result"]), (200, "done"), r4)
        prev2 = self._confirm(
            svc2, "p_mon_prev2", "mon", ["in"], "2027-01-11",
            preview=True, digest=None, pressed_at="2027-01-11T10:02:00+09:00",
        )
        c09_in2 = next(it for it in prev2["preview"]["items"] if it["child"] == "c09" and it["way"] == "in")
        self.assertEqual(c09_in2["part"], "only_today", c09_in2)
        conf2 = self._confirm(
            svc2, "p_mon_conf2", "mon", ["in"], "2027-01-11",
            preview=False, digest=prev2["preview"]["digest"], pressed_at="2027-01-11T10:03:00+09:00",
        )
        self.assertEqual(conf2["result"], "done", conf2)
        st, next_mon2 = svc2.request("pc", "GET", "/api/day/2027-02-01", None, role="head")
        self.assertEqual(st, 200, next_mon2)
        in_run2 = next(r for r in next_mon2["runs"] if r["run"] == "mon-r01")
        c09_in_entry2 = next(e for e in in_run2["entries"] if e["child"] == "c09")
        self.assertEqual(c09_in_entry2["stop"]["id"], "pl09", c09_in_entry2)

    def test_weekday_confirm_preview_keeps_kept_child_change_after_same_child(self) -> None:
        # Point 18a: compute_confirm_preview must track _orig_child so a kept child's
        # earlier today change holds over a merged provisional duplicate's later change.
        cases = (
            ("in", "mon-r01", "mon-r02", {"stop": "pl01"}),
            ("home", "mon-r07", "mon-r08", {"stop": "pl01", "receive": {"kind": "call", "who": "p19"}}),
        )
        for way, run_a, run_b, extra in cases:
            with self.subTest(way=way):
                date_str = "2027-01-11"
                svc = self._new_academy_svc(f"{date_str}T10:00:00+09:00")
                # Confirm c19 has no usual ride on Monday for this way.
                st, usual = svc.request("pc", "GET", "/api/usual/term-2027-1/mon", None, role="head")
                self.assertEqual(st, 200, usual)
                self.assertFalse(
                    any(r["child"] == "c19" and r["way"] == way for r in usual["rides"]),
                    f"c19 should have no usual {way} ride on mon",
                )

                # (a) At 10:00 ride_set for today puts c19 on run A.
                st, r_a = svc.request(
                    "pc", "POST", "/api/press",
                    _press(
                        f"p_ca_{way}", "ride_set",
                        {"children": ["c19"], "way": way, "mode": "run", "run": run_a, "scope": "today", "date": date_str, **extra},
                        was=[{"child": "c19", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
                        pressed_at=f"{date_str}T10:00:00+09:00",
                    ),
                    role="head",
                )
                self.assertEqual((st, r_a["result"]), (200, "done"), r_a)

                # (b) Provisional duplicate c_dup is created, then at 10:05 ride_set puts it on run B.
                st, r_new = svc.request(
                    "pc", "POST", "/api/press",
                    _press(
                        f"p_new_{way}", "child_new",
                        {"child": "c_dup", "label": "아름", "tell": None, "birth_year": 2017, "preschool": False},
                        pressed_at=f"{date_str}T10:02:00+09:00",
                    ),
                    role="head",
                )
                self.assertEqual((st, r_new["result"]), (200, "done"), r_new)
                st, r_b = svc.request(
                    "pc", "POST", "/api/press",
                    _press(
                        f"p_cb_{way}", "ride_set",
                        {"children": ["c_dup"], "way": way, "mode": "run", "run": run_b, "scope": "today", "date": date_str, **extra},
                        was=[{"child": "c_dup", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
                        pressed_at=f"{date_str}T10:05:00+09:00",
                    ),
                    role="head",
                )
                self.assertEqual((st, r_b["result"]), (200, "done"), r_b)

                # (c) same_child joins c_dup into c19; verify day list shows run A.
                st, r_sc = svc.request(
                    "pc", "POST", "/api/press",
                    _press(
                        f"p_sc_{way}", "same_child",
                        {"keep": "c19", "merge": "c_dup", "decided": True},
                        pressed_at=f"{date_str}T10:06:00+09:00",
                    ),
                    role="head",
                )
                self.assertEqual((st, r_sc["result"]), (200, "done"), r_sc)
                st, day = svc.request("pc", "GET", f"/api/day/{date_str}", None, role="head")
                self.assertEqual(st, 200, day)
                c19_day = next(c for c in day["children"] if c["child"] == "c19")
                self.assertEqual(c19_day[way]["run"], run_a, c19_day)
                run_a_children = {e["child"] for r in day["runs"] if r["run"] == run_a for e in r["entries"]}
                run_b_children = {e["child"] for r in day["runs"] if r["run"] == run_b for e in r["entries"]}
                self.assertIn("c19", run_a_children)
                self.assertNotIn("c19", run_b_children)

                # (d) Preview weekday_confirm with first_day=date; preview.today.run must match day.run (run A).
                prev = self._confirm(
                    svc, f"p_prev_{way}", "mon", [way], date_str,
                    preview=True, digest=None, pressed_at=f"{date_str}T10:07:00+09:00",
                )
                self.assertEqual(prev["result"], "done", prev)
                c19_item = next(
                    it for it in prev["preview"]["items"]
                    if it["child"] == "c19" and it["way"] == way
                )
                self.assertEqual(c19_item["today"]["run"], c19_day[way]["run"], c19_item)
                self.assertEqual(c19_item["today"]["run"], run_a, c19_item)


if __name__ == "__main__":
    unittest.main()
