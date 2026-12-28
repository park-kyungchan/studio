"""DB-free tests for shut actions, no_way_in, ride_not_shown, ways, and vanish (FakeService).

Covers:
1. All 12 actions the page does not send answer refused/not_open by default on FakeService;
   open_all_actions=True unlocks them for tests.
2. Hard attention `no_way_in` when a ride to the academy names a cancelled or missing run,
   cleared by setting another way, marking absent, or pressing came.
3. Independent raw-row hard attention `ride_not_shown` (unit test mocking day-state helper).
4. All 5 scenarios from counsel-cut/ways.py on FakeService.
5. Randomized vanish sequences with `was` comparison ON and TWO devices (dev_ph, dev_pc):
   1,600 open (21 page presses) + 1,600 all actions -> 0 violations.
"""

from __future__ import annotations

import copy
import random
import unittest
from typing import Any
from unittest import mock

from studio.fake.service import Service as FakeService
from studio.rules import (
    SHUT_ACTIONS,
    _check_ride_not_shown,
)

DAYS = ["2027-01-25", "2027-01-27", "2027-02-01", "2027-02-03", "2027-02-08"]
WD = {
    "2027-01-25": "mon",
    "2027-01-27": "wed",
    "2027-02-01": "mon",
    "2027-02-03": "wed",
    "2027-02-08": "mon",
}


def _make_base_academy() -> dict[str, Any]:
    return {
        "contract": 2,
        "persons": [
            {"person": "acc_h", "label": "Head", "role": "head"},
            {"person": "acc_k", "label": "Keeper", "role": "keeper"},
        ],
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
        "vehicles": [
            {"van": "va", "number": "01가0001", "seats": 10},
            {"van": "vb", "number": "01가0002", "seats": 10},
        ],
        "places": [
            {"place": "st1", "label": "Stop 1"},
            {"place": "st2", "label": "Stop 2"},
        ],
        "guardians": [{"person": "g1", "label": "Guardian 1", "phone": "010-0000-0001"}],
        "children": [
            {"child": "k1", "label": "Kid One", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k2", "label": "Kid Two", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k3", "label": "Kid Three", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
            {"child": "k4", "label": "Kid Four", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
        ],
        "child_guardians": [
            {"child": "k1", "person": "g1", "relation": "mother", "is_contact": True, "may_call": True},
        ],
        "enrolments": [
            {
                "enrolment": "e1", "child": "k1", "subject": "music",
                "joined": "2027-01-01", "left": None, "leave_reason": None,
                "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 2, "weekdays": ["mon", "wed"]}],
            },
            {
                "enrolment": "e2", "child": "k2", "subject": "music",
                "joined": "2027-02-01", "left": None, "leave_reason": None,
                "terms": [{"from": "2027-02-01", "to": None, "times_per_week": 2, "weekdays": ["mon", "wed"]}],
            },
            {
                "enrolment": "e3", "child": "k3", "subject": "music",
                "joined": "2027-01-01", "left": None, "leave_reason": None,
                "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 2, "weekdays": ["mon", "wed"]}],
            },
        ],
        "runs": [
            {"period": "term", "weekday": "mon", "run": "r_mon", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-01-01", "to": None},
            {"period": "term", "weekday": "mon", "run": "r_mon2", "van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "from": "2027-01-01", "to": None},
            {"period": "term", "weekday": "wed", "run": "r_wed", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-01-01", "to": None},
            {"period": "term", "weekday": "mon", "run": "i_mon", "van": "va", "way": "in", "leaves": "13:50", "ends": "14:10", "from": "2027-01-01", "to": None},
            {"period": "term", "weekday": "wed", "run": "i_wed", "van": "va", "way": "in", "leaves": "13:50", "ends": "14:10", "from": "2027-01-01", "to": None},
        ],
        "usual_rides": [
            {
                "period": "term", "child": "k1", "weekday": "mon", "way": "home",
                "mode": "run", "run": "r_mon", "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "Guardian 1", "relation": "mother"}, "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k1", "weekday": "wed", "way": "home",
                "mode": "run", "run": "r_wed", "stop": "st1",
                "receive": {"kind": "call", "who": {"id": "g1", "label": "Guardian 1", "relation": "mother"}, "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k1", "weekday": "wed", "way": "in",
                "mode": "run", "run": "i_wed", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k3", "weekday": "mon", "way": "home",
                "mode": "run", "run": "r_mon", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k3", "weekday": "wed", "way": "home",
                "mode": "run", "run": "r_wed", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k3", "weekday": "mon", "way": "in",
                "mode": "run", "run": "i_mon", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k3", "weekday": "wed", "way": "in",
                "mode": "run", "run": "i_wed", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k4", "weekday": "mon", "way": "home",
                "mode": "run", "run": "r_mon", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k4", "weekday": "wed", "way": "home",
                "mode": "run", "run": "r_wed", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k4", "weekday": "mon", "way": "in",
                "mode": "run", "run": "i_mon", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
            },
            {
                "period": "term", "child": "k4", "weekday": "wed", "way": "in",
                "mode": "run", "run": "i_wed", "stop": "st1",
                "receive": {"kind": "alone", "source": "table"},
                "from": "2027-01-01", "to": None, "source": "table",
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
    role: str | None = None,
) -> dict[str, Any]:
    kw: dict[str, Any] = {"contract": "2"}
    if role is not None:
        kw["role"] = role
    st, ans = svc.request(
        device,
        "POST",
        "/api/press",
        _env_body(pid, action, inp, pressed_at=pressed_at, line=line, was=was, saw=saw),
        **kw,
    )
    assert st == 200, f"{pid} ({action}) HTTP {st}: {ans}"
    return ans


def _get_day(svc: Any, date_str: str, device: str = "dev_ph") -> dict[str, Any]:
    st, day = svc.request(device, "GET", f"/api/day/{date_str}", None, contract="2")
    assert st == 200, f"GET day {date_str} HTTP {st}: {day}"
    return day


def _shut_sample_payloads() -> list[tuple[str, dict[str, Any], Any, str]]:
    return [
        ("period_open", {"period": "vac", "title": "Vac", "from": "2027-06-01", "to": None, "copy_runs_from": "term"}, None, "head"),
        ("period_close", {"period": "term", "to": "2027-05-31"}, None, "head"),
        ("period_again", {"period": "term", "from": "2027-07-01", "to": None}, None, "head"),
        ("enrolment_set", {"enrolment": "e_s", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": "2027-02-01", "preview": False}, None, "head"),
        ("enrolment_end", {"enrolment": "e1", "left": "2027-02-01", "reason": "other"}, None, "head"),
        (
            "person_set",
            {"child": "k1", "person": "g1", "label": "G1", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": True},
            {"label": "Guardian 1", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": True},
            "head",
        ),
        ("short_name_set", {"short_name": "sn1", "word": "one", "child": "k1"}, None, "head"),
        ("stop", {"level": "all", "reason": "incident"}, False, "keeper"),
        ("go_on", {"level": "all", "reason": "incident"}, True, "keeper"),
        ("device_ok", {"device": "dev_ph"}, "waiting", "keeper"),
        ("device_off", {"device": "dev_ph"}, "approved", "head"),
        ("child_delete", {"child": "k1"}, None, "keeper"),
    ]


def _check_vanish_invariants(
    svc: Any,
    academy_state: dict[str, Any],
    aliases: dict[str, str],
    *,
    label: str,
) -> tuple[int, list[str]]:
    """Return (days_checked, violations) across DAYS using raw rows."""
    violations: list[str] = []
    checked = 0
    for d in DAYS:
        x = _get_day(svc, d)
        if x["closed"] and x["closed"].get("state") == "closed":
            continue
        per = {
            p["period"]
            for p in academy_state["periods"]
            if any(sp["from"] <= d and (sp["to"] is None or d <= sp["to"]) for sp in p["spans"])
        }
        kids = {c["child"]: c for c in x["children"]}
        checked += 1
        for ride in academy_state["usual_rides"]:
            if ride["mode"] not in ("run", "self", "fetched"):
                continue
            if ride["period"] not in per or ride["weekday"] != WD[d]:
                continue
            if not (ride["from"] <= d and (ride["to"] is None or d <= ride["to"])):
                continue
            c = ride["child"]
            seen_a: set[str] = set()
            while c in aliases and c not in seen_a:
                seen_a.add(c)
                c = aliases[c]
            att = [y for y in x["attention"] if y.get("child") == c]
            if c not in kids:
                violations.append(f"{label} {d} {c}: standing ride, child missing from day")
                continue
            kd = kids[c]
            if kd["presence"] == "absent":
                continue
            f = "in" if ride["way"] == "in" else "home"
            if f == "in" and kd["presence"] == "came":
                continue
            if kd[f]["mode"] == "none" and not att:
                violations.append(f"{label} {d} {c}: way {f} is none, nothing says so")
            elif kd[f]["mode"] == "run":
                if not any(z["run"] == kd[f]["run"] and c in {e["child"] for e in z["entries"]} for z in x["runs"]):
                    violations.append(f"{label} {d} {c}: way {f} names run {kd[f]['run']} whose list lacks child")
    return checked, violations


def _build_was_from_day(
    day_obj: dict[str, Any],
    action: str,
    inp: dict[str, Any],
) -> Any:
    kids = {c["child"]: c for c in day_obj["children"]}
    runs = {r["run"]: r for r in day_obj["runs"]}
    if action in ("child_absent", "child_back"):
        kd = kids.get(inp["child"])
        if kd is None:
            return "none"
        return "absent" if kd["presence"] == "absent" else ("came" if kd["presence"] == "came" else "none")
    if action == "ride_set":
        out = []
        way = inp["way"]
        for cid in inp["children"]:
            kd = kids.get(cid)
            if kd is None:
                out.append({"child": cid, "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}})
            else:
                w = kd[way]
                rec = kd["receive"]
                rec_in = {"kind": "call", "who": rec["who"]["id"]} if rec["kind"] == "call" else {"kind": rec["kind"]}
                out.append({
                    "child": cid,
                    "mode": w["mode"],
                    "run": w.get("run"),
                    "stop": kd["stop"]["id"] if kd.get("stop") else None,
                    "receive": rec_in,
                })
        return out
    if action == "run_set":
        r = runs.get(inp["run"])
        if r is None:
            return None
        return {
            "van": r["van"],
            "way": r["way"],
            "leaves": r["leaves"],
            "ends": r["ends"],
            "cancelled": r["cancelled"],
        }
    return None


def _pick_random_action(
    rng: random.Random,
    state: dict[str, Any],
    allow: set[str] | None,
) -> tuple[str, dict[str, Any]] | None:
    kids = ["k1", "k2", "k3", "k4"] + (["n1"] if state["new"] else [])
    d = rng.choice(DAYS)
    c = rng.choice(kids)
    wd = WD[d]
    w = rng.choice(["in", "home"])
    r_map = {"mon": {"in": ["i_mon"], "home": ["r_mon", "r_mon2"]}, "wed": {"in": ["i_wed"], "home": ["r_wed"]}}[wd]
    l_map = {
        "r_mon": ("va", "15:50", "16:10"),
        "r_wed": ("va", "15:50", "16:10"),
        "r_mon2": ("vb", "16:50", "17:10"),
        "i_mon": ("va", "13:50", "14:10"),
        "i_wed": ("va", "13:50", "14:10"),
    }
    pool = [
        "child_absent", "child_back", "ride_set", "ride_set", "ride_set",
        "run_set", "run_set", "day_closed", "child_new", "same_child",
        "came", "undo", "undo",
        "enrolment_set", "enrolment_end", "period_close", "period_again", "period_open",
    ]
    k = rng.choice(pool)
    if allow is not None and k not in allow:
        return None
    if k in ("child_absent", "child_back", "came"):
        return k, {"child": c, "date": d}
    if k == "ride_set":
        mode = rng.choice(["run", "run", "run", "self", "fetched"])
        inp: dict[str, Any] = {
            "children": [c],
            "way": w,
            "mode": mode,
            "run": rng.choice(r_map[w]) if mode == "run" else None,
            "scope": rng.choice(["today", "from_date"]),
            "date": d,
        }
        if inp["scope"] == "from_date":
            inp["weekdays"] = [wd]
        return k, inp
    if k == "run_set":
        run_id = rng.choice(r_map[w])
        v, l, e = l_map[run_id]
        kind = rng.choice(["time_today", "cancelled", "cancelled", "usual"])
        inp = {
            "run": run_id,
            "kind": kind,
            "date": d,
            "van": rng.choice([v, v, "vb"]),
            "way": w,
            "leaves": rng.choice([l, l, "15:20"]),
            "ends": None,
        }
        if kind == "usual":
            inp["period"] = "term"
            inp["weekday"] = wd
        return k, inp
    if k == "day_closed":
        return k, {"date": d, "state": rng.choice(["closed", "open", "open"])}
    if k == "child_new":
        if state["new"]:
            return None
        state["new"] = True
        return k, {"child": "n1", "label": "Kid Two", "tell": None, "birth_year": None, "preschool": False}
    if k == "same_child":
        if not state["new"]:
            return None
        return k, {"keep": rng.choice(["k2", "k1"]), "merge": "n1", "decided": True}
    if k == "undo":
        return (k, {"press": rng.choice(state["done"])}) if state["done"] else None
    if k == "enrolment_set":
        return k, {
            "enrolment": {"n1": "en"}.get(c, "e" + c[1]),
            "child": c,
            "subject": "music",
            "times_per_week": 1,
            "weekdays": rng.choice([["mon"], ["wed"], ["mon", "wed"], None]),
            "from": d,
            "preview": False,
        }
    if k == "enrolment_end":
        return k, {"enrolment": rng.choice(["e1", "e2", "e3"]), "left": d, "reason": "other"}
    if k == "period_close":
        return k, {"period": "term", "to": d}
    if k == "period_open":
        return k, {"period": "vac", "title": "V", "from": d, "to": None, "copy_runs_from": "term"}
    if k == "period_again":
        return k, {"period": "term", "from": d, "to": None}
    return None


class WaysAndVanishFakeTests(unittest.TestCase):
    def _make_fake(
        self,
        *,
        academy: dict[str, Any] | None = None,
        now: str = "2027-01-25T10:00:00+09:00",
        open_all_actions: bool = False,
    ) -> FakeService:
        ac = copy.deepcopy(academy if academy is not None else _make_base_academy())
        svc = FakeService(open_all_actions=open_all_actions)
        svc.reset(ac, now)
        return svc

    def test_1_shut_actions_refused_by_default_on_fake(self) -> None:
        svc = self._make_fake(open_all_actions=False)
        payloads = _shut_sample_payloads()
        self.assertEqual({p[0] for p in payloads}, set(SHUT_ACTIONS))
        for action, inp, was, _role in payloads:
            ans = _press(svc, f"ps_{action}", action, inp, was=was)
            self.assertEqual(ans["result"], "refused", f"fake {action}: {ans}")
            self.assertEqual(ans["code"], "not_open", f"fake {action}: {ans}")
        # Normal page press still works.
        ok_ans = _press(svc, "p_ok_abs", "child_absent", {"child": "k1", "date": "2027-01-25"}, was="none")
        self.assertEqual(ok_ans["result"], "done", ok_ans)

        # open_all_actions=True unlocks the shut actions (no not_open refusal).
        svc_open = self._make_fake(open_all_actions=True)
        es_ans = _press(
            svc_open,
            "po_es",
            "enrolment_set",
            {"enrolment": "e_s", "child": "k1", "subject": "art", "times_per_week": 1, "weekdays": ["mon"], "from": "2027-02-01", "preview": False},
        )
        self.assertEqual(es_ans["result"], "done", es_ans)

    def test_2_no_way_in_raised_and_cleared_on_fake(self) -> None:
        svc = self._make_fake(open_all_actions=False)
        ans = _press(
            svc, "p_cancel_in", "run_set",
            {"run": "i_wed", "kind": "cancelled", "date": "2027-01-27", "van": "va", "way": "in", "leaves": "13:50", "ends": "14:10"},
            was={"van": "va", "way": "in", "leaves": "13:50", "ends": "14:10", "cancelled": False},
        )
        self.assertEqual(ans["result"], "done", ans)
        d = _get_day(svc, "2027-01-27")
        nwi = [a for a in d["attention"] if a["code"] == "no_way_in" and a["kind"] == "hard"]
        self.assertEqual({a["child"] for a in nwi}, {"k1", "k3", "k4"}, d["attention"])
        self.assertTrue(all(a["run"] == "i_wed" for a in nwi))
        self.assertFalse(any(a["code"] == "ride_not_shown" for a in d["attention"]), d["attention"])

        a_self = _press(
            svc, "p_self", "ride_set",
            {"children": ["k1"], "way": "in", "mode": "self", "run": None, "scope": "today", "date": "2027-01-27"},
            was=[{"child": "k1", "mode": "none", "run": None, "stop": "st1", "receive": {"kind": "alone"}}],
        )
        self.assertEqual(a_self["result"], "done", a_self)
        a_abs = _press(svc, "p_abs", "child_absent", {"child": "k3", "date": "2027-01-27"}, was="none")
        self.assertEqual(a_abs["result"], "done", a_abs)
        a_came = _press(svc, "p_came", "came", {"child": "k4", "date": "2027-01-27"}, was=None)
        self.assertEqual(a_came["result"], "done", a_came)

        d2 = _get_day(svc, "2027-01-27")
        self.assertFalse(any(a["code"] in ("no_way_in", "ride_not_shown") for a in d2["attention"]), d2["attention"])

    def test_3_ride_not_shown_independent_check(self) -> None:
        periods = [{"period": "term", "spans": [{"from": "2027-01-01", "to": None}]}]
        rides = [
            {"period": "term", "child": "k1", "weekday": "wed", "way": "home", "mode": "run", "run": "r_wed", "from": "2027-01-01", "to": None},
            {"period": "term", "child": "k2", "weekday": "wed", "way": "home", "mode": "run", "run": "r_wed", "from": "2027-01-01", "to": None},
        ]
        with mock.patch("studio.rules._resolve_child_day_state", side_effect=AssertionError("must not be called")):
            flagged = _check_ride_not_shown(
                date_str="2027-01-27",
                periods=periods,
                closed=None,
                usual_rides=rides,
                day_changes=[],
                deleted_children=set(),
                aliases=None,
                run_objs=[{"run": "r_wed", "entries": [{"child": "k2"}]}],
                day_children=[{"child": "k2", "presence": "expected", "in": {"mode": "none", "run": None}, "home": {"mode": "run", "run": "r_wed"}}],
                existing_attention=[],
            )
        self.assertEqual(flagged, ["k1"])

        self.assertEqual(
            _check_ride_not_shown(
                date_str="2027-01-27",
                periods=periods,
                closed={"date": "2027-01-27", "kind": "own", "state": "closed"},
                usual_rides=rides,
                day_changes=[],
                deleted_children=set(),
                aliases=None,
                run_objs=[],
                day_children=[],
                existing_attention=[],
            ),
            [],
        )

    def test_4_ways_all_five_on_fake(self) -> None:
        def _check_visible(svc: FakeService, d: str, c: str) -> None:
            x = _get_day(svc, d)
            on = [r["run"] for r in x["runs"] for e in r["entries"] if e["child"] == c]
            att = [a for a in x["attention"] if a.get("child") == c and a.get("kind") == "hard"]
            self.assertTrue(on or att, f"fake {d} {c} unseen: runs={on} att={att}")

        # Way 1: trial lesson
        s = self._make_fake(open_all_actions=True)
        _press(s, "p1", "child_new", {"child": "kn", "label": "Trial", "tell": None, "birth_year": None, "preschool": False})
        _press(s, "p2", "ride_set", {"children": ["kn"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-27", "weekdays": ["wed"]}, was=[{"child": "kn", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
        _press(s, "p3", "enrolment_set", {"enrolment": "en", "child": "kn", "subject": "music", "times_per_week": 1, "weekdays": ["wed"], "from": "2027-02-01", "preview": False})
        _check_visible(s, "2027-01-27", "kn")
        _check_visible(s, "2027-02-03", "kn")

        # Way 2: start moved earlier
        s = self._make_fake(open_all_actions=True)
        _press(s, "p1", "enrolment_set", {"enrolment": "e2", "child": "k2", "subject": "music", "times_per_week": 2, "weekdays": ["mon", "wed"], "from": "2027-01-25", "preview": False})
        _press(s, "p2", "ride_set", {"children": ["k2"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-25", "weekdays": ["wed"]}, was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
        _check_visible(s, "2027-01-27", "k2")
        _check_visible(s, "2027-02-03", "k2")

        # Way 3: returning child
        s = self._make_fake(open_all_actions=True)
        _press(s, "p1", "enrolment_end", {"enrolment": "e1", "left": "2027-01-25", "reason": "other"})
        _press(s, "p2", "ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-27", "weekdays": ["wed"]}, was=[{"child": "k1", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
        _check_visible(s, "2027-01-27", "k1")

        # Way 4: page-only same_child
        s = self._make_fake(open_all_actions=False)
        _press(s, "p1", "child_new", {"child": "kn", "label": "Kid Two", "tell": None, "birth_year": None, "preschool": False})
        _press(s, "p2", "ride_set", {"children": ["kn"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-27", "weekdays": ["wed"]}, was=[{"child": "kn", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
        _press(s, "p3", "same_child", {"keep": "k2", "merge": "kn", "decided": True})
        _check_visible(s, "2027-01-27", "k2")

        # Way 5: way-in cancelled (page-only)
        s = self._make_fake(open_all_actions=False)
        _press(s, "p1", "run_set", {"run": "i_wed", "kind": "cancelled", "date": "2027-01-27", "van": "va", "way": "in", "leaves": "13:50", "ends": "14:10"}, was={"van": "va", "way": "in", "leaves": "13:50", "ends": "14:10", "cancelled": False})
        x = _get_day(s, "2027-01-27")
        self.assertTrue(any(a["code"] == "no_way_in" and a["child"] == "k1" for a in x["attention"]), x["attention"])

    def _run_vanish_fake_batch(
        self,
        *,
        count: int,
        seed0: int,
        open_all_actions: bool,
    ) -> list[str]:
        allow = None if open_all_actions else {
            "child_absent", "child_back", "ride_set", "run_set", "day_closed",
            "child_new", "same_child", "came", "undo",
        }
        violations: list[str] = []
        for q in range(count):
            rng = random.Random(seed0 * 100000 + q)
            svc = self._make_fake(open_all_actions=open_all_actions)
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
            state: dict[str, Any] = {"new": False, "done": []}
            last_days: dict[str, dict[str, Any]] = {}
            for t in range(rng.randint(2, 8)):
                picked = _pick_random_action(rng, state, allow)
                if not picked:
                    continue
                act, inp = picked
                dev = "dev_ph" if rng.random() < 0.6 else "dev_pc"
                line_ok = rng.random() < 0.85
                if act in ("day_closed", "same_child", "period_open", "period_close", "period_again"):
                    line_ok = True
                if act == "ride_set" and inp.get("mode") == "run" and inp.get("run") is None:
                    continue
                d_key = inp.get("date") or inp.get("from") or inp.get("left") or "2027-01-25"
                if d_key not in last_days or rng.random() < 0.7:
                    last_days[d_key] = _get_day(svc, d_key, device=dev)
                d_seen = last_days[d_key]
                was = _build_was_from_day(d_seen, act, inp)
                saw = {"gen": d_seen["gen"], "day": d_seen["version"]}
                st, ans = svc.request(
                    dev,
                    "POST",
                    "/api/press",
                    _env_body(
                        f"p{t}", act, inp,
                        pressed_at=f"2027-01-25T10:{t:02d}:00+09:00",
                        line=line_ok,
                        was=was,
                        saw=saw,
                    ),
                    contract="2",
                )
                if st != 200:
                    if st == 400 and ans.get("code") == "invalid_input":
                        continue
                    violations.append(f"fake q={q} t={t} {act} HTTP {st}: {ans}")
                    break
                if ans.get("result") == "done":
                    state["done"].append(f"p{t}")
            _checked, vs = _check_vanish_invariants(svc, svc._academy, svc._aliases, label=f"fake(all={open_all_actions},q={q})")
            if vs:
                violations.extend(vs[:3])
                if len(violations) >= 10:
                    break
        return violations

    def test_5_vanish_fake_1600_open_and_1600_all_with_was_on(self) -> None:
        v_open = self._run_vanish_fake_batch(count=1600, seed0=20271227, open_all_actions=False)
        self.assertEqual(v_open, [], f"fake open vanish violations: {v_open[:5]}")
        v_all = self._run_vanish_fake_batch(count=1600, seed0=20271228, open_all_actions=True)
        self.assertEqual(v_all, [], f"fake all vanish violations: {v_all[:5]}")

    def test_6_same_child_remerge_refused_and_preserves_list(self) -> None:
        svc = self._make_fake(open_all_actions=False)
        self.assertEqual(
            _press(svc, "p_cn", "child_new", {"child": "kn", "label": "Kid New", "tell": None, "birth_year": None, "preschool": False})["result"],
            "done",
        )
        self.assertEqual(
            _press(
                svc, "p_rs", "ride_set",
                {"children": ["kn"], "way": "home", "mode": "run", "run": "r_mon2", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-25", "weekdays": ["mon"]},
                was=[{"child": "kn", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )["result"],
            "done",
        )
        self.assertEqual(
            _press(svc, "p_sc1", "same_child", {"keep": "k2", "merge": "kn", "decided": True})["result"],
            "done",
        )
        d1 = _get_day(svc, "2027-01-25")
        r_mon2_1 = {e["child"] for r in d1["runs"] if r["run"] == "r_mon2" for e in r["entries"]}
        self.assertIn("k2", r_mon2_1, r_mon2_1)

        stale = _press(
            svc, "p_sc_stale", "same_child",
            {"keep": "k3", "merge": "kn", "decided": True},
            device="dev_pc",
        )
        self.assertEqual((stale.get("result"), stale.get("code")), ("refused", "changed_since"), stale)

        d2 = _get_day(svc, "2027-01-25")
        r_mon2_2 = {e["child"] for r in d2["runs"] if r["run"] == "r_mon2" for e in r["entries"]}
        self.assertIn("k2", r_mon2_2, r_mon2_2)
        self.assertNotIn("k3", r_mon2_2, r_mon2_2)

        rep = _press(svc, "p_sc_rep", "same_child", {"keep": "k2", "merge": "kn", "decided": True})
        self.assertEqual(rep.get("result"), "done", rep)

        cyc = _press(svc, "p_sc_cyc", "same_child", {"keep": "kn", "merge": "k2", "decided": True})
        self.assertEqual((cyc.get("result"), cyc.get("code")), ("refused", "invalid_input"), cyc)

    def test_7_same_child_future_ride_from_date_no_overlap(self) -> None:
        svc = self._make_fake(open_all_actions=False)
        a_fut = _press(
            svc, "p_fut", "ride_set",
            {"children": ["k2"], "way": "home", "mode": "run", "run": "r_mon2", "stop": "st2", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-02-15", "weekdays": ["mon"]},
            was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
        )
        self.assertEqual(a_fut.get("result"), "done", a_fut)
        a_sc = _press(svc, "p_sc", "same_child", {"keep": "k2", "merge": "k4", "decided": True})
        self.assertEqual(a_sc.get("result"), "done", a_sc)
        a_mid = _press(
            svc, "p_mid", "ride_set",
            {"children": ["k2"], "way": "home", "mode": "self", "run": None, "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]},
            was=[{"child": "k2", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "alone"}}],
        )
        self.assertEqual(a_mid.get("result"), "done", a_mid)

        mon_rides = [
            r for r in svc._academy["usual_rides"]
            if r["period"] == "term" and r["weekday"] == "mon" and r["way"] == "home"
        ]
        k2_spans = sorted((r["from"], r["to"]) for r in mon_rides if r["child"] == "k2")
        k4_spans = sorted((r["from"], r["to"]) for r in mon_rides if r["child"] == "k4")
        self.assertEqual(k2_spans, [("2027-02-08", "2027-02-14"), ("2027-02-15", None)], mon_rides)
        self.assertEqual(k4_spans, [("2027-01-01", "2027-02-07")], mon_rides)

        d_feb01 = _get_day(svc, "2027-02-01")
        self.assertIn("k2", {e["child"] for r in d_feb01["runs"] if r["run"] == "r_mon" for e in r["entries"]})
        d_feb08 = _get_day(svc, "2027-02-08")
        self.assertNotIn("k2", {e["child"] for r in d_feb08["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})
        k2_feb08 = next(c for c in d_feb08["children"] if c["child"] == "k2")
        self.assertEqual(k2_feb08["home"]["mode"], "self", k2_feb08)
        d_feb15 = _get_day(svc, "2027-02-15")
        self.assertIn("k2", {e["child"] for r in d_feb15["runs"] if r["run"] == "r_mon2" for e in r["entries"]})

        # Standalone (no same_child): future wed ride followed by earlier wed ride.
        svc2 = self._make_fake(open_all_actions=False)
        self.assertEqual(
            _press(
                svc2, "p_wed_fut", "ride_set",
                {"children": ["k2"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-02-17", "weekdays": ["wed"]},
                was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ).get("result"),
            "done",
        )
        self.assertEqual(
            _press(
                svc2, "p_wed_mid", "ride_set",
                {"children": ["k2"], "way": "home", "mode": "self", "run": None, "scope": "from_date", "date": "2027-02-10", "weekdays": ["wed"]},
                was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ).get("result"),
            "done",
        )
        wed_k2_spans = sorted(
            (r["from"], r["to"]) for r in svc2._academy["usual_rides"]
            if r["period"] == "term" and r["weekday"] == "wed" and r["way"] == "home" and r["child"] == "k2"
        )
        self.assertEqual(wed_k2_spans, [("2027-02-10", "2027-02-16"), ("2027-02-17", None)], wed_k2_spans)
        d_feb10 = _get_day(svc2, "2027-02-10")
        k2_feb10 = next(c for c in d_feb10["children"] if c["child"] == "k2")
        self.assertEqual(k2_feb10["home"]["mode"], "self", k2_feb10)
        d_feb17 = _get_day(svc2, "2027-02-17")
        self.assertIn("k2", {e["child"] for r in d_feb17["runs"] if r["run"] == "r_wed" for e in r["entries"]})

    def test_8_child_tell_offline_same_device_queue_both_done(self) -> None:
        svc = self._make_fake(open_all_actions=False)
        d0 = _get_day(svc, "2027-01-25")
        saw = {"gen": d0["gen"], "day": d0["version"]}
        a1 = _press(
            svc, "p_ct1", "child_tell",
            {"child": "k1", "tell": "Q1"},
            device="dev_ph", line=False, was=None, saw=saw,
            pressed_at="2027-01-25T09:50:00+09:00",
        )
        self.assertEqual(a1.get("result"), "done", a1)
        a2 = _press(
            svc, "p_ct2", "child_tell",
            {"child": "k1", "tell": "Q2"},
            device="dev_ph", line=False, was=None, saw=saw,
            pressed_at="2027-01-25T09:51:00+09:00",
        )
        self.assertEqual(a2.get("result"), "done", a2)
        d1 = _get_day(svc, "2027-01-25")
        k1_d1 = next(c for c in d1["children"] if c["child"] == "k1")
        self.assertEqual(k1_d1["tell"], "Q2", k1_d1)
        self.assertEqual(d1["choices"], [], d1["choices"])

        a3 = _press(
            svc, "p_ct3", "child_tell",
            {"child": "k1", "tell": "Q3"},
            device="dev_pc", line=False, was=None, saw=saw,
            pressed_at="2027-01-25T09:52:00+09:00",
        )
        self.assertEqual(a3.get("result"), "choose", a3)
        self.assertEqual(
            a3["conflicts"][0],
            {"child": "k1", "way": None, "aspect": "tell", "mine": "Q3", "current": "Q2"},
            a3,
        )

    def test_9_partial_undo_does_not_reundo_child_over_later_from_date(self) -> None:
        p1_was = [
            {"child": "k1", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
            {"child": "k3", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "alone"}},
        ]
        k3_was = [{"child": "k3", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "alone"}}]

        # Case 1 (6-press online second undo from seed=4148407927 seq=228):
        svc = self._make_fake(open_all_actions=False)
        self.assertEqual(
            _press(
                svc, "p1", "ride_set",
                {"children": ["k1", "k3"], "date": "2027-01-25", "way": "home", "mode": "run", "run": "r_mon2", "scope": "today", "receive": {"kind": "alone"}},
                device="dev_pc", line=True, was=p1_was, pressed_at="2027-01-25T14:00:00+09:00",
            ).get("result"),
            "done",
        )
        self.assertEqual(
            _press(
                svc, "p2", "receiver_set",
                {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "not_known"}, "scope": "today"},
                device="dev_pc", line=True, was={"kind": "alone"}, pressed_at="2027-01-25T14:01:00+09:00",
            ).get("result"),
            "done",
        )
        a3 = _press(
            svc, "p3", "undo", {"press": "p1"},
            device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:02:00+09:00",
        )
        self.assertEqual(a3.get("result"), "choose", a3)
        self.assertEqual(
            _press(
                svc, "p4", "undo", {"press": "p2"},
                device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:03:00+09:00",
            ).get("result"),
            "done",
        )
        self.assertEqual(
            _press(
                svc, "p5", "ride_set",
                {"children": ["k3"], "date": "2027-01-25", "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": ["mon"]},
                device="dev_pc", line=True, was=k3_was, pressed_at="2027-01-25T14:04:00+09:00",
            ).get("result"),
            "done",
        )
        d5 = _get_day(svc, "2027-01-25")
        self.assertEqual(next(c for c in d5["children"] if c["child"] == "k3")["home"]["mode"], "self", d5)
        self.assertNotIn("k3", {e["child"] for r in d5["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})

        a6 = _press(
            svc, "p6", "undo", {"press": "p1"},
            device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:05:00+09:00",
        )
        self.assertEqual(a6.get("result"), "done", a6)
        d6 = _get_day(svc, "2027-01-25")
        self.assertEqual(next(c for c in d6["children"] if c["child"] == "k3")["home"]["mode"], "self", d6)
        self.assertNotIn("k3", {e["child"] for r in d6["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})
        self.assertIn("k1", {e["child"] for r in d6["runs"] if r["run"] == "r_mon" for e in r["entries"]})

        a7 = _press(
            svc, "p7", "undo", {"press": "p1"},
            device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:06:00+09:00",
        )
        self.assertEqual((a7.get("result"), a7.get("code")), ("refused", "changed_since"), a7)

        # Part 13: picking "mine" on open choice p3 after p1 was already undone must restore r_mon.
        k1_was = [{"child": "k1", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}]
        a8 = _press(
            svc, "p8", "ride_set",
            {"children": ["k1"], "date": "2027-01-25", "way": "home", "mode": "self", "run": None, "scope": "today"},
            device="dev_pc", line=True, was=k1_was, pressed_at="2027-01-25T14:07:00+09:00",
        )
        self.assertEqual(a8["result"], "done", a8)
        q = next(
            c for c in _get_day(svc, "2027-01-25")["choices"]
            if c["press"] == "p3" and c["child"] == "k1"
        )
        self.assertEqual((q["mine"]["run"], q["current"]["mode"]), ("r_mon", "self"))
        a9 = _press(
            svc, "p9", "choice_set",
            {"press": "p3", "child": "k1", "aspect": "way_home", "pick": "mine"},
            device="dev_pc", line=True, was=q["current"], pressed_at="2027-01-25T14:08:00+09:00",
        )
        self.assertEqual(a9["result"], "done", a9)
        d9 = _get_day(svc, "2027-01-25")
        self.assertIn("k1", {e["child"] for r in d9["runs"] if r["run"] == "r_mon" for e in r["entries"]})

        # Case 2 (5-press offline second undo without p4):
        svc2 = self._make_fake(open_all_actions=False)
        for pid, dev, line, act, inp, was, ts in (
            ("p1", "dev_pc", True, "ride_set", {"children": ["k1", "k3"], "date": "2027-01-25", "way": "home", "mode": "run", "run": "r_mon2", "scope": "today", "receive": {"kind": "alone"}}, p1_was, "2027-01-25T14:00:00+09:00"),
            ("p2", "dev_pc", True, "receiver_set", {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "not_known"}, "scope": "today"}, {"kind": "alone"}, "2027-01-25T14:01:00+09:00"),
            ("p3", "dev_ph", False, "undo", {"press": "p1"}, None, "2027-01-25T14:02:00+09:00"),
            ("p5", "dev_pc", True, "ride_set", {"children": ["k3"], "date": "2027-01-25", "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": ["mon"]}, k3_was, "2027-01-25T14:04:00+09:00"),
        ):
            _press(svc2, pid, act, inp, device=dev, line=line, was=was, pressed_at=ts)
        a6_off = _press(
            svc2, "p6_off", "undo", {"press": "p1"},
            device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:05:00+09:00",
        )
        self.assertEqual(a6_off.get("result"), "choose", a6_off)
        self.assertEqual({c["child"] for c in a6_off["conflicts"]}, {"k1"}, a6_off)
        d6_off = _get_day(svc2, "2027-01-25")
        self.assertEqual(next(c for c in d6_off["children"] if c["child"] == "k3")["home"]["mode"], "self", d6_off)
        self.assertNotIn("k3", {e["child"] for r in d6_off["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})

    def test_10_choice_set_mine_replays_already_undone_undo_all_aspects(self) -> None:
        # 1) child_absent / presence
        svc_p = self._make_fake(open_all_actions=False)
        self.assertEqual(_press(svc_p, "p1", "child_absent", {"child": "k1", "date": "2027-01-25"}, device="dev_pc", line=True, was="none", pressed_at="2027-01-25T14:00:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_p, "p2", "child_back", {"child": "k1", "date": "2027-01-25"}, device="dev_pc", line=True, was="absent", pressed_at="2027-01-25T14:01:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_p, "p3", "undo", {"press": "p1"}, device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:02:00+09:00")["result"], "choose")
        self.assertEqual(_press(svc_p, "p4", "undo", {"press": "p2"}, device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:03:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_p, "p5", "undo", {"press": "p1"}, device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:04:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_p, "p6", "child_absent", {"child": "k1", "date": "2027-01-25"}, device="dev_pc", line=True, was="none", pressed_at="2027-01-25T14:05:00+09:00")["result"], "done")
        qp = next(c for c in _get_day(svc_p, "2027-01-25")["choices"] if c["press"] == "p3" and c["child"] == "k1")
        self.assertEqual((qp["mine"], qp["current"]), ("none", "absent"))
        ap = _press(svc_p, "p7", "choice_set", {"press": "p3", "child": "k1", "aspect": "presence", "pick": "mine"}, device="dev_pc", line=True, was=qp["current"], pressed_at="2027-01-25T14:06:00+09:00")
        self.assertEqual(ap["result"], "done", ap)
        dp = _get_day(svc_p, "2027-01-25")
        self.assertIn("k1", {e["child"] for r in dp["runs"] if r["run"] == "r_mon" for e in r["entries"]})

        # 2) receiver_set / receiver
        svc_r = self._make_fake(open_all_actions=False)
        self.assertEqual(_press(svc_r, "p1", "receiver_set", {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, device="dev_pc", line=True, was={"kind": "call", "who": "g1"}, pressed_at="2027-01-25T14:00:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_r, "p2", "receiver_set", {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "not_known"}, "scope": "today"}, device="dev_pc", line=True, was={"kind": "alone"}, pressed_at="2027-01-25T14:01:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_r, "p3", "undo", {"press": "p1"}, device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:02:00+09:00")["result"], "choose")
        self.assertEqual(_press(svc_r, "p4", "undo", {"press": "p2"}, device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:03:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_r, "p5", "undo", {"press": "p1"}, device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:04:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_r, "p6", "receiver_set", {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, device="dev_pc", line=True, was={"kind": "call", "who": "g1"}, pressed_at="2027-01-25T14:05:00+09:00")["result"], "done")
        qr = next(c for c in _get_day(svc_r, "2027-01-25")["choices"] if c["press"] == "p3" and c["child"] == "k1")
        self.assertEqual((qr["mine"]["kind"], qr["current"]["kind"]), ("call", "alone"))
        ar = _press(svc_r, "p7", "choice_set", {"press": "p3", "child": "k1", "aspect": "receiver", "pick": "mine"}, device="dev_pc", line=True, was=qr["current"], pressed_at="2027-01-25T14:06:00+09:00")
        self.assertEqual(ar["result"], "done", ar)
        dr = _get_day(svc_r, "2027-01-25")
        k1_r = next(c for c in dr["children"] if c["child"] == "k1")
        self.assertEqual(k1_r["receive"]["kind"], "call", k1_r)
        self.assertEqual(k1_r["receive"]["who"]["id"], "g1", k1_r)

        # 3) stop_set / stop
        svc_s = self._make_fake(open_all_actions=False)
        self.assertEqual(_press(svc_s, "p1", "stop_set", {"child": "k1", "date": "2027-01-25", "way": "home", "stop": "st2", "scope": "today"}, device="dev_pc", line=True, was="st1", pressed_at="2027-01-25T14:00:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_s, "p2", "stop_set", {"child": "k1", "date": "2027-01-25", "way": "home", "stop": None, "scope": "today"}, device="dev_pc", line=True, was="st2", pressed_at="2027-01-25T14:01:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_s, "p3", "undo", {"press": "p1"}, device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:02:00+09:00")["result"], "choose")
        self.assertEqual(_press(svc_s, "p4", "undo", {"press": "p2"}, device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:03:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_s, "p5", "undo", {"press": "p1"}, device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:04:00+09:00")["result"], "done")
        self.assertEqual(_press(svc_s, "p6", "stop_set", {"child": "k1", "date": "2027-01-25", "way": "home", "stop": "st2", "scope": "today"}, device="dev_pc", line=True, was="st1", pressed_at="2027-01-25T14:05:00+09:00")["result"], "done")
        qs = next(c for c in _get_day(svc_s, "2027-01-25")["choices"] if c["press"] == "p3" and c["child"] == "k1")
        self.assertEqual((qs["mine"], qs["current"]), ("st1", "st2"))
        as_ = _press(svc_s, "p7", "choice_set", {"press": "p3", "child": "k1", "aspect": "stop", "pick": "mine"}, device="dev_pc", line=True, was=qs["current"], pressed_at="2027-01-25T14:06:00+09:00")
        self.assertEqual(as_["result"], "done", as_)
        ds = _get_day(svc_s, "2027-01-25")
        k1_s = next(c for c in ds["children"] if c["child"] == "k1")
        self.assertEqual(k1_s["stop"]["id"], "st1", k1_s)


if __name__ == "__main__":
    unittest.main()
