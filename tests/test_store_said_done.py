"""Black-box randomized and reviewer-sequence tests for H36/H40 ("said = done").

Knows nothing of the database tables or internal helpers: talks to the service
only through HTTP-style requests (GET /api/day, GET /api/usual, POST /api/press)
and through the real Unix-socket door (studio.web) for sequence A.

Checks:
  1. Reviewer sequences A, B, C, D, 2a, and 2b directly (2a/2b on both services).
  2. 3,000 randomized 25-step sequences on FakeService (printed seed).
  3. 150 randomized 25-step sequences on StoreService / real PG 17 (printed seed).
  4. Deletion shut (child_delete, host word-delete one-line not_open, restore skips delete lines).
"""

from __future__ import annotations

import copy
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from studio import db
from studio.fake.service import Service as FakeService
from studio.rules import SHUT_ACTIONS, format_ts, parse_ts, same_queue_writer, to_kst_date, weekday_of
from studio.service import StoreService, has_control_char
from studio.web import create_app_server
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

KST = timezone(timedelta(hours=9))
ORIGIN = "https://academy.example.test"

# Deterministic default seed; override with SAID_DONE_SEED env var to replay any run.
DEFAULT_SEED = 400201
DEFAULT_FAKE_SEQUENCES = 3000
DEFAULT_REAL_SEQUENCES = 150


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = int(raw)
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value}")
    return value

MON_DATE = "2027-02-08"
MON_NEXT1 = "2027-02-15"
MON_NEXT2 = "2027-02-22"
TUE_DATE = "2027-02-09"
WED_DATE = "2027-02-10"
WED_NEXT1 = "2027-02-17"
WED_NEXT2 = "2027-02-24"
THU_DATE = "2027-02-11"

WEEKDAY_DATES: dict[str, list[str]] = {
    "mon": [MON_DATE, MON_NEXT1, MON_NEXT2],
    "tue": [TUE_DATE],
    "wed": [WED_DATE, WED_NEXT1, WED_NEXT2],
    "thu": [THU_DATE],
}
ALL_CHECK_DATES = [MON_DATE, MON_NEXT1, MON_NEXT2, TUE_DATE, WED_DATE, WED_NEXT1, WED_NEXT2, THU_DATE]

CHILDREN = ["c01", "c02", "c03", "c04", "c05"]
VANS = ["v1", "v2", "v3", "v4"]
STOPS = ["s1", "s2", "s3"]
WEEKDAYS = ["mon", "tue", "wed", "thu"]
RUNS_BY_WD_WAY: dict[tuple[str, str], list[str]] = {
    ("mon", "in"): ["m_in1", "m_in2"],
    ("mon", "home"): ["m_h1", "m_h2"],
    ("tue", "in"): ["t_in1", "t_in2"],
    ("tue", "home"): ["t_h1", "t_h2"],
    ("wed", "in"): ["w_in1", "w_in2"],
    ("wed", "home"): ["w_h1", "w_h2"],
    ("thu", "in"): ["r_in1", "r_in2"],
    ("thu", "home"): ["r_h1", "r_h2"],
}
DEVICES = ["pc", "phone", "phone2"]


def _build_academy() -> dict[str, Any]:
    children = [
        {"child": cid, "label": f"Child{i}", "tell": None, "birth_year": 2019 + (i % 3), "preschool": False, "provisional": False}
        for i, cid in enumerate(CHILDREN, 1)
    ]
    guardians = [
        {"person": f"g0{i}", "label": f"Parent{i}", "phone": f"010-0000-000{i}"}
        for i in range(1, 7)
    ]
    child_guardians = []
    for i, cid in enumerate(CHILDREN, 1):
        child_guardians.append({"child": cid, "person": f"g0{i}", "relation": "mother", "is_contact": True, "may_call": True})
        child_guardians.append({"child": cid, "person": "g06", "relation": "aunt", "is_contact": False, "may_call": True})
    places = [
        {"place": "s1", "label": "Stop1"},
        {"place": "s2", "label": "Stop2"},
        {"place": "s3", "label": "Stop3"},
    ]
    vehicles = [
        {"van": f"v{i}", "number": f"01가 000{i}", "seats": 12}
        for i in range(1, 5)
    ]
    periods = [
        {
            "period": "term-2027-1",
            "title": "2027-1",
            "active": True,
            "copied_from": None,
            "spans": [{"from": "2027-02-01", "to": None}],
        }
    ]
    # Monday home runs leave at 14:15 and end at 14:30 so 40-minute offline queues cross from upcoming -> gone -> over.
    runs = [
        {"period": "term-2027-1", "weekday": "mon", "run": "m_in1", "van": "v1", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "mon", "run": "m_in2", "van": "v2", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "mon", "run": "m_h1", "van": "v3", "way": "home", "leaves": "14:15", "ends": "14:30", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "mon", "run": "m_h2", "van": "v4", "way": "home", "leaves": "14:15", "ends": "14:30", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "tue", "run": "t_in1", "van": "v1", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "tue", "run": "t_in2", "van": "v2", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "tue", "run": "t_h1", "van": "v3", "way": "home", "leaves": "17:00", "ends": "17:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "tue", "run": "t_h2", "van": "v4", "way": "home", "leaves": "17:00", "ends": "17:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "wed", "run": "w_in1", "van": "v1", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "wed", "run": "w_in2", "van": "v2", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "wed", "run": "w_h1", "van": "v3", "way": "home", "leaves": "17:00", "ends": "17:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "wed", "run": "w_h2", "van": "v4", "way": "home", "leaves": "17:00", "ends": "17:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "thu", "run": "r_in1", "van": "v1", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "thu", "run": "r_in2", "van": "v2", "way": "in", "leaves": "13:00", "ends": "13:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "thu", "run": "r_h1", "van": "v3", "way": "home", "leaves": "17:00", "ends": "17:20", "from": "2027-02-01", "to": None},
        {"period": "term-2027-1", "weekday": "thu", "run": "r_h2", "van": "v4", "way": "home", "leaves": "17:00", "ends": "17:20", "from": "2027-02-01", "to": None},
    ]
    enrolments = [
        {
            "enrolment": f"e0{i}",
            "child": cid,
            "subject": "music",
            "joined": "2027-02-01",
            "left": None,
            "leave_reason": None,
            "terms": [{"from": "2027-02-01", "to": None, "times_per_week": 4, "weekdays": ["mon", "tue", "wed", "thu"]}],
        }
        for i, cid in enumerate(CHILDREN, 1)
    ]
    usual_rides = []
    for i, cid in enumerate(CHILDREN, 1):
        stop = STOPS[(i - 1) % len(STOPS)]
        for wd in WEEKDAYS:
            in_r = RUNS_BY_WD_WAY[(wd, "in")][(i - 1) % 2]
            hm_r = RUNS_BY_WD_WAY[(wd, "home")][(i - 1) % 2]
            usual_rides.append({
                "period": "term-2027-1", "child": cid, "weekday": wd, "way": "in",
                "mode": "run", "run": in_r, "stop": stop,
                "receive": {"kind": "call", "who": {"id": f"g0{i}", "label": f"Parent{i}", "relation": "mother"}, "source": "table"},
                "source": "table", "from": "2027-02-01", "to": None,
            })
            usual_rides.append({
                "period": "term-2027-1", "child": cid, "weekday": wd, "way": "home",
                "mode": "run", "run": hm_r, "stop": stop,
                "receive": {"kind": "call", "who": {"id": f"g0{i}", "label": f"Parent{i}", "relation": "mother"}, "source": "table"},
                "source": "table", "from": "2027-02-01", "to": None,
            })
    return {
        "contract": 2,
        "persons": [
            {"person": "u01", "label": "Head", "role": "head"},
            {"person": "u02", "label": "Keeper", "role": "keeper"},
        ],
        "devices": [
            {"device": "pc", "kind": "pc", "state": "approved", "last_seen": None},
            {"device": "phone", "kind": "phone", "state": "approved", "last_seen": None},
            {"device": "phone2", "kind": "phone", "state": "approved", "last_seen": None},
        ],
        "vehicles": vehicles,
        "places": places,
        "guardians": guardians,
        "children": children,
        "child_guardians": child_guardians,
        "short_names": [],
        "periods": periods,
        "runs": runs,
        "enrolments": enrolments,
        "usual_rides": usual_rides,
        "closed_days": [],
        "weekday_states": [
            {"weekday": "mon", "in": "draft", "home": "draft"},
            {"weekday": "tue", "in": "draft", "home": "draft"},
            {"weekday": "wed", "in": "draft", "home": "draft"},
            {"weekday": "thu", "in": "draft", "home": "draft"},
        ],
    }


def _make_press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    pressed_at: str,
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


def _rec_in(rec: dict[str, Any] | None) -> dict[str, Any]:
    if not rec:
        return {"kind": "not_known"}
    if rec.get("kind") == "call":
        who = rec.get("who")
        return {"kind": "call", "who": who["id"] if isinstance(who, dict) else who}
    return {"kind": rec["kind"]}


def _rec_eq(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return _rec_in(a) == _rec_in(b)


def _norm_pres(p: str | None) -> str:
    if p == "absent":
        return "absent"
    if p == "came":
        return "came"
    return "none"


def _was_ride_from_child(cid: str, cobj: dict[str, Any], way: str) -> dict[str, Any]:
    return {
        "child": cid,
        "mode": cobj[way]["mode"],
        "run": cobj[way]["run"],
        "stop": cobj["stop"]["id"] if cobj.get("stop") else None,
        "receive": _rec_in(cobj.get("receive")),
    }


def _was_ride_from_usual(cid: str, ur: dict[str, Any]) -> dict[str, Any]:
    return {
        "child": cid,
        "mode": ur["mode"],
        "run": ur["run"],
        "stop": ur["stop"],
        "receive": _rec_in(ur.get("receive")),
    }


def _child_map(day_ans: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["child"]: c for c in day_ans["children"]}


def _norm_day_for_cmp(day_ans: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": day_ans["version"],
        "children": [
            {
                "child": c["child"],
                "tell": c["tell"],
                "presence": c["presence"],
                "in": c["in"],
                "home": c["home"],
                "stop": c["stop"]["id"] if c.get("stop") else None,
                "receive": _rec_in(c.get("receive")),
            }
            for c in day_ans["children"]
        ],
        "choices": day_ans["choices"],
        "runs": [
            {
                "run": r["run"],
                "entries": [
                    {
                        "child": e["child"],
                        "stop": e["stop"]["id"] if e.get("stop") else None,
                        "receive": _rec_in(e.get("receive")),
                    }
                    for e in r["entries"]
                ],
            }
            for r in day_ans["runs"]
        ],
    }


def _usual_map(usual_ans: dict[str, Any], *, on_date: str = MON_DATE) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for ur in usual_ans.get("rides") or []:
        fr = ur.get("from") or "0001-01-01"
        to = ur.get("to")
        if fr <= on_date and (to is None or on_date <= to):
            out[(ur["child"], ur["way"])] = {
                "mode": ur["mode"],
                "run": ur.get("run"),
                "stop": ur["stop"]["id"] if isinstance(ur.get("stop"), dict) else ur.get("stop"),
                "receive": _rec_in(ur.get("receive")),
            }
    return out


def _snapshot_all(svc: Any, devices: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[tuple[str, str], dict[str, Any]]]]:
    days: dict[str, dict[str, Any]] = {}
    ref_dev = devices[0]
    for ds in ALL_CHECK_DATES:
        st, ans = svc.request(ref_dev, "GET", f"/api/day/{ds}", None, role="head")
        assert st == 200, f"GET /api/day/{ds} failed: {st} {ans}"
        norm = _norm_day_for_cmp(ans)
        for dev in devices[1:]:
            st2, ans2 = svc.request(dev, "GET", f"/api/day/{ds}", None, role="head")
            assert st2 == 200, f"GET /api/day/{ds} on {dev} failed: {st2} {ans2}"
            assert norm == _norm_day_for_cmp(ans2), f"device disagreement on {ds}: {ref_dev} vs {dev}"
        days[ds] = ans
    usuals: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for wd in WEEKDAYS:
        st, uans = svc.request(ref_dev, "GET", f"/api/usual/term-2027-1/{wd}", None, role="head")
        assert st == 200, f"GET /api/usual/term-2027-1/{wd} failed: {st} {uans}"
        usuals[wd] = _usual_map(uans)
    return days, usuals


def _unix_http(
    sock_path: Path,
    method: str,
    target: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(sock_path))
    try:
        hdrs = [("Host", "localhost"), ("Connection", "close")]
        if headers:
            hdrs.extend(headers)
        if body:
            hdrs.append(("Content-Length", str(len(body))))
        req = f"{method} {target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
        s.sendall(req.encode("latin-1") + body)
        buf = bytearray()
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
        head, _, rest = bytes(buf).partition(b"\r\n\r\n")
        head_lines = head.decode("latin-1").split("\r\n")
        status = int(head_lines[0].split(" ", 2)[1])
        resp_hdrs: dict[str, str] = {}
        for ln in head_lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                resp_hdrs[k.strip().lower()] = v.strip()
        return status, resp_hdrs, rest
    finally:
        s.close()


def _live_choice_val(
    ch: dict[str, Any],
    ds: str,
    days: dict[str, dict[str, Any]],
    usuals: dict[str, dict[tuple[str, str], dict[str, Any]]],
    choice_meta: dict[tuple[str, str | None, str | None, str | None], tuple[str, str | None]],
) -> Any:
    """Compute what currently holds for an open choice from public day/usual reads."""
    cid = ch["child"]
    way = ch["way"]
    aspect = ch["aspect"]
    key = (ch["press"], cid, aspect, ch.get("weekday"))
    scope, wd = choice_meta.get(key, ("from_date", ch["weekday"]) if ch.get("weekday") else ("today", None))
    if wd is None and ch.get("weekday") is not None:
        wd = ch["weekday"]
    if aspect == "presence":
        cm = _child_map(days[ds])
        return _norm_pres(cm[cid]["presence"])
    if aspect == "tell":
        cm = _child_map(days[ds])
        return cm[cid]["tell"]
    if scope == "from_date" and wd is not None:
        ur = usuals[wd].get((cid, way))
        if aspect == "receiver":
            return _rec_in(ur["receive"]) if ur else {"kind": "not_known"}
        if aspect == "stop":
            return ur["stop"] if ur else None
        out: dict[str, Any] = {
            "mode": ur["mode"] if ur else "none",
            "run": ur["run"] if ur else None,
        }
        cur = ch.get("current") or {}
        if isinstance(cur, dict):
            if "stop" in cur:
                out["stop"] = ur["stop"] if ur else None
            if "receive" in cur:
                out["receive"] = _rec_in(ur["receive"]) if ur else {"kind": "not_known"}
        return out
    cm = _child_map(days[ds])
    cobj = cm[cid]
    if aspect == "receiver":
        return _rec_in(cobj["receive"]) if way == "home" else None
    if aspect == "stop":
        return (cobj["stop"]["id"] if cobj.get("stop") else None) if way == "home" else None
    out = dict(cobj[way])
    cur = ch.get("current") or {}
    if isinstance(cur, dict) and way == "home":
        if "stop" in cur:
            out["stop"] = cobj["stop"]["id"] if cobj.get("stop") else None
        if "receive" in cur:
            out["receive"] = _rec_in(cobj.get("receive"))
    return out


def _assert_strip_shows_current(
    days: dict[str, dict[str, Any]],
    usuals: dict[str, dict[tuple[str, str], dict[str, Any]]],
    choice_meta: dict[tuple[str, str | None, str | None, str | None], tuple[str, str | None]],
    *,
    ctx: str,
) -> None:
    """Invariant 2: what the strip offers as 'now' is what holds."""
    for ds in ALL_CHECK_DATES:
        for ch in days[ds]["choices"]:
            meta_k = (ch["press"], ch["child"], ch["aspect"], ch.get("weekday"))
            sc = choice_meta.get(meta_k, ("from_date" if ch.get("weekday") else "today", ch.get("weekday")))[0]
            if ch["way"] == "in" and ch["aspect"] in ("receiver", "stop") and sc == "today":
                continue
            if ch["way"] == "in" and isinstance(ch.get("current"), dict) and ("stop" in ch["current"] or "receive" in ch["current"]) and sc == "today":
                continue
            live = _live_choice_val(ch, ds, days, usuals, choice_meta)
            assert ch["current"] == live, (
                f"{ctx}: strip shows stale 'now' for choice {meta_k} ({ch['way']}): "
                f"strip={ch['current']}, holds={live}"
            )


def _check_press_matches_state(
    press: dict[str, Any],
    days_after: dict[str, dict[str, Any]],
    usuals_after: dict[str, dict[tuple[str, str], dict[str, Any]]],
    *,
    ctx: str,
) -> None:
    """Assert that what a press asked for now holds in day/usual reads."""
    action = press["action"]
    inp = press["input"]
    if action == "child_absent":
        cm = _child_map(days_after[inp["date"]])
        assert cm[inp["child"]]["presence"] == "absent", f"{ctx}: expected absent for {inp['child']}, got {cm[inp['child']]['presence']}"
    elif action == "child_tell":
        cm = _child_map(days_after[MON_DATE])
        assert cm[inp["child"]]["tell"] == inp["tell"], f"{ctx}: expected tell={inp['tell']!r} for {inp['child']}, got {cm[inp['child']]['tell']!r}"
    elif action == "child_back":
        cm = _child_map(days_after[inp["date"]])
        assert cm[inp["child"]]["presence"] != "absent", f"{ctx}: expected not absent for {inp['child']}, got {cm[inp['child']]['presence']}"
    elif action == "ride_set":
        ds = inp["date"]
        way = inp["way"]
        want_ride = {"mode": inp["mode"], "run": inp.get("run")}
        if inp["scope"] == "today":
            cm = _child_map(days_after[ds])
            for cid in inp["children"]:
                got = cm[cid][way]
                assert got == want_ride, f"{ctx}: today ride mismatch for {cid}.{way}: want {want_ride}, got {got}"
                if way == "home" and "stop" in inp:
                    got_stop = cm[cid]["stop"]["id"] if cm[cid]["stop"] else None
                    assert got_stop == inp["stop"], f"{ctx}: today stop mismatch for {cid}: want {inp['stop']}, got {got_stop}"
                if way == "home" and "receive" in inp:
                    assert _rec_eq(cm[cid]["receive"], inp["receive"]), f"{ctx}: today receive mismatch for {cid}: want {inp['receive']}, got {cm[cid]['receive']}"
        else:
            for wd in inp["weekdays"]:
                for cid in inp["children"]:
                    ur = usuals_after[wd].get((cid, way))
                    if want_ride["mode"] == "none":
                        assert ur is not None and ur["mode"] == "none", f"{ctx}: usual {wd} {cid}.{way} expected none, got {ur}"
                    else:
                        assert ur is not None and ur["mode"] == want_ride["mode"] and ur["run"] == want_ride["run"], (
                            f"{ctx}: usual {wd} {cid}.{way} want {want_ride}, got {ur}"
                        )
                    if "stop" in inp and ur is not None:
                        assert ur["stop"] == inp["stop"], f"{ctx}: usual {wd} {cid}.{way} stop want {inp['stop']}, got {ur['stop']}"
                    if "receive" in inp and ur is not None:
                        assert _rec_eq(ur["receive"], inp["receive"]), f"{ctx}: usual {wd} {cid}.{way} receive want {inp['receive']}, got {ur['receive']}"
    elif action == "receiver_set":
        ds = inp["date"]
        cid = inp["child"]
        way = inp["way"]
        want_rec = inp["receive"]
        if inp["scope"] == "today":
            if way == "home":
                cm = _child_map(days_after[ds])
                got_rec = cm[cid]["receive"]
                assert _rec_eq(got_rec, want_rec), f"{ctx}: today receive mismatch for {cid}: want {want_rec}, got {got_rec}"
        else:
            for wd in inp["weekdays"]:
                ur = usuals_after[wd].get((cid, way))
                assert ur is not None and _rec_eq(ur["receive"], want_rec), (
                    f"{ctx}: usual {wd} {cid}.{way} receive want {want_rec}, got {ur}"
                )
    elif action == "stop_set":
        ds = inp["date"]
        cid = inp["child"]
        way = inp["way"]
        want_stop = inp["stop"]
        if inp["scope"] == "today":
            if way == "home":
                cm = _child_map(days_after[ds])
                got_stop = cm[cid]["stop"]["id"] if cm[cid]["stop"] else None
                assert got_stop == want_stop, f"{ctx}: today stop mismatch for {cid}: want {want_stop}, got {got_stop}"
        else:
            for wd in inp["weekdays"]:
                ur = usuals_after[wd].get((cid, way))
                assert ur is not None and ur["stop"] == want_stop, (
                    f"{ctx}: usual {wd} {cid}.{way} stop want {want_stop}, got {ur}"
                )


def _fields_written_by_press(press: dict[str, Any]) -> list[tuple[tuple[Any, ...], Any, Any]]:
    """Return list of (field_key, was_val, new_val) that a press touches (for home/usual invariant tracking)."""
    act = press["action"]
    inp = press["input"]
    was = press.get("was")
    out: list[tuple[tuple[Any, ...], Any, Any]] = []
    if act in ("child_absent", "child_back"):
        target = "absent" if act == "child_absent" else "none"
        out.append((("today", inp["date"], inp["child"], "presence"), was, target))
    elif act == "child_tell":
        out.append((("tell", inp["child"]), was, inp["tell"]))
    elif act == "ride_set":
        way = inp["way"]
        ds = inp["date"]
        was_by = {w["child"]: w for w in (was or [])}
        new_ride = {"mode": inp["mode"], "run": inp.get("run")}
        if inp["scope"] == "today":
            for cid in inp["children"]:
                w = was_by.get(cid)
                w_ride = {"mode": w["mode"], "run": w["run"]} if w else None
                out.append((("today", ds, cid, way, "ride"), w_ride, new_ride))
                if way == "home":
                    if "stop" in inp:
                        out.append((("today", ds, cid, way, "stop"), w["stop"] if w else None, inp["stop"]))
                    if "receive" in inp:
                        out.append((("today", ds, cid, way, "receive"), _rec_in(w["receive"]) if w else None, _rec_in(inp["receive"])))
        else:
            for wd in inp["weekdays"]:
                for cid in inp["children"]:
                    w = was_by.get(cid)
                    w_ride = {"mode": w["mode"], "run": w["run"]} if w else None
                    out.append((("usual", wd, cid, way, "ride"), w_ride, new_ride))
                    if "stop" in inp:
                        out.append((("usual", wd, cid, way, "stop"), w["stop"] if w else None, inp["stop"]))
                    if "receive" in inp:
                        out.append((("usual", wd, cid, way, "receive"), _rec_in(w["receive"]) if w else None, _rec_in(inp["receive"])))
    elif act == "receiver_set":
        way = inp["way"]
        ds = inp["date"]
        cid = inp["child"]
        new_r = _rec_in(inp["receive"])
        was_r = _rec_in(was)
        if inp["scope"] == "today":
            if way == "home":
                out.append((("today", ds, cid, way, "receive"), was_r, new_r))
        else:
            for wd in inp["weekdays"]:
                out.append((("usual", wd, cid, way, "receive"), was_r, new_r))
    elif act == "stop_set":
        way = inp["way"]
        ds = inp["date"]
        cid = inp["child"]
        if inp["scope"] == "today":
            if way == "home":
                out.append((("today", ds, cid, way, "stop"), was, inp["stop"]))
        else:
            for wd in inp["weekdays"]:
                out.append((("usual", wd, cid, way, "stop"), was, inp["stop"]))
    return out


def _read_field(
    fkey: tuple[Any, ...],
    days: dict[str, dict[str, Any]],
    usuals: dict[str, dict[tuple[str, str], dict[str, Any]]],
) -> Any:
    if fkey[0] == "tell":
        cobj = _child_map(days[MON_DATE])[fkey[1]]
        return cobj["tell"]
    if fkey[0] == "today":
        _, ds, cid = fkey[0:3]
        cobj = _child_map(days[ds])[cid]
        if fkey[3] == "presence":
            return _norm_pres(cobj["presence"])
        way, fld = fkey[3], fkey[4]
        if fld == "ride":
            return dict(cobj[way])
        if fld == "stop":
            return cobj["stop"]["id"] if cobj.get("stop") else None
        if fld == "receive":
            return _rec_in(cobj.get("receive"))
    else:
        _, wd, cid, way, fld = fkey
        ur = usuals[wd].get((cid, way))
        if fld == "ride":
            return {"mode": ur["mode"], "run": ur["run"]} if ur else {"mode": "none", "run": None}
        if fld == "stop":
            return ur["stop"] if ur else None
        if fld == "receive":
            return _rec_in(ur["receive"]) if ur else {"kind": "not_known"}
    return None


_SHARED_ACADEMY = _build_academy()


def _fake_chunk_worker(args: tuple[int, int, int, int]) -> dict[str, int]:
    from studio.contract.check import load_schema

    seed, start_idx, end_idx, steps_per_seq = args
    svc = FakeService(schema=load_schema(), open_all_actions=True)
    svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]

    def _mk() -> tuple[FakeService, Any]:
        svc.reset(copy.deepcopy(_SHARED_ACADEMY), "2027-02-08T14:00:00+09:00")
        return svc, svc.at

    return _run_random_sequences(
        num_sequences=end_idx - start_idx,
        steps_per_seq=steps_per_seq,
        seed=seed,
        start_seq=start_idx,
        make_env=_mk,
    )


def _run_random_sequences(
    *,
    num_sequences: int,
    steps_per_seq: int,
    seed: int,
    make_env: Any,
    start_seq: int = 0,
) -> dict[str, int]:
    """Run num_sequences random scenarios with offline queues up to 6 presses and 40 min lag."""
    counts: dict[str, int] = {
        "done": 0,
        "choose": 0,
        "refused": 0,
        "run_over": 0,
        "stale": 0,
        "already": 0,
        "choice_mine": 0,
        "choice_current": 0,
        "choice_reasked": 0,
        "choice_without_wd": 0,
        "weekday_needed": 0,
        "offline_flushed": 0,
        "list_handed_lf": 0,
        "weekday_confirm": 0,
        "late_meta_done": 0,
        "late_meta_refused": 0,
    }
    base_ts = datetime(2027, 2, 8, 14, 0, 0, tzinfo=KST)

    for seq_idx in range(start_seq, start_seq + num_sequences):
        rng = random.Random((seed << 16) ^ seq_idx)
        num_devs = rng.choice((2, 3))
        devs = DEVICES[:num_devs]
        clock_err = {d: rng.randint(-300, 300) for d in devs}
        svc, set_clock = make_env()
        server_now = base_ts
        set_clock(format_ts(server_now))

        sent_presses: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        undoable_presses: list[str] = []
        # press_id -> (orig_press_body, scope, weekday_or_None)
        waiting_choices: dict[tuple[str, str | None, str | None, str | None], tuple[dict[str, Any], str, str | None]] = {}
        choice_meta: dict[tuple[str, str | None, str | None, str | None], tuple[str, str | None]] = {}
        # Ground truth per-field last writer: field_key -> (device, value, seq_no, press_id)
        last_writer: dict[tuple[Any, ...], tuple[str, Any, int, str]] = {}
        # Per-press info for undo checking: pid -> written_seq_by_field
        press_written_seq: dict[str, dict[tuple[Any, ...], int]] = {}
        # Per-field write stack so undo restores the prior un-undone writer
        write_stack: dict[tuple[Any, ...], list[tuple[str, Any, int, str]]] = {}
        undone_pids: set[str] = set()
        write_seq = 0
        # Offline device state: dev -> list of queued press bodies (up to 6)
        offline_queues: dict[str, list[dict[str, Any]]] = {d: [] for d in devs}
        offline_since: dict[str, datetime | None] = {d: None for d in devs}
        # Track last writer for H48/H52 meta actions (by version/saw, no clock condition).
        def _mw_rec(dev_id: str, val: Any, day_s: str | None, day_ver: int | None, is_line: bool, saw_g: int, saw_d: int) -> dict[str, Any]:
            return {
                "device": dev_id,
                "val": copy.deepcopy(val),
                "day": day_s,
                "day_version": day_ver,
                "line": is_line,
                "saw_gen": saw_g,
                "saw_day": saw_d,
            }

        last_meta_writer: dict[tuple[Any, ...], dict[str, Any]] = {
            ("usual_run", "term-2027-1", "thu", "r_h2"): _mw_rec("seed", {"van": "v4", "way": "home", "leaves": "17:00", "ends": "17:20", "cancelled": False}, None, None, True, 1, 0),
            ("run_day", THU_DATE, "r_h2"): _mw_rec("seed", {"van": "v4", "way": "home", "leaves": "17:00", "ends": "17:20", "cancelled": False}, None, None, True, 1, 0),
            ("guardian", "g05"): _mw_rec("seed", {"label": "Parent5", "phone": "010-0000-0005"}, None, None, True, 1, 0),
            ("child_guardian", "c05", "g05"): _mw_rec("seed", {"relation": "mother", "is_contact": True, "may_call": True}, None, None, True, 1, 0),
            ("enrolment_terms", "e05"): _mw_rec("seed", {"times_per_week": 4, "weekdays": ["mon", "thu", "tue", "wed"]}, None, None, True, 1, 0),
            ("enrolment", "e05"): _mw_rec("seed", {"times_per_week": 4, "weekdays": ["mon", "thu", "tue", "wed"]}, None, None, True, 1, 0),
        }
        run_set_meta_by_pid: dict[str, tuple[tuple[Any, ...], str, Any]] = {}
        run_day_stack: list[tuple[str, dict[str, Any]]] = []
        live_day_ver: dict[str, int] = {}
        dev_saw_day: dict[str, dict[str, int]] = {d: {} for d in devs}
        last_en_end_val: dict[str, Any] = {}
        dev_meta_was: dict[str, dict[tuple[Any, ...], Any]] = {d: {} for d in devs}
        META_ACTIONS = ("run_set", "day_closed", "person_new", "person_set", "short_name_set", "enrolment_set", "enrolment_end")

        before_days, before_usuals = _snapshot_all(svc, devs)
        dev_cache_days = {d: copy.deepcopy(before_days) for d in devs}
        dev_cache_usuals = {d: copy.deepcopy(before_usuals) for d in devs}

        def _choice_key(pid_c: str, cid_c: str | None, asp_c: str | None, wd_c: str | None) -> tuple[str, str | None, str | None, str | None]:
            return (pid_c, cid_c, asp_c, wd_c)

        def _all_open_choices(days_snap: dict[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
            return [(ds_c, c) for ds_c in ALL_CHECK_DATES for c in days_snap[ds_c]["choices"]]

        def _record_write(fkey: tuple[Any, ...], dev_w: str, val_w: Any, pid_w: str) -> int:
            nonlocal write_seq
            write_seq += 1
            entry = (dev_w, val_w, write_seq, pid_w)
            last_writer[fkey] = entry
            write_stack.setdefault(fkey, []).append(entry)
            return write_seq

        def _active_last_writer(fkey: tuple[Any, ...]) -> tuple[str, Any, int, str] | None:
            st_l = write_stack.get(fkey) or []
            for entry in reversed(st_l):
                if entry[3] not in undone_pids:
                    return entry
            return None

        def _deliver(dev: str, body: dict[str, Any], ctx: str, *, from_queue: bool) -> None:
            nonlocal before_days, before_usuals, write_seq
            pid = body["press"]
            kind = body["action"]
            st, ans = svc.request(dev, "POST", "/api/press", body, role="head")
            assert st == 200, f"{ctx} {kind} HTTP {st}: {ans}"
            after_days, after_usuals = _snapshot_all(svc, devs)
            res = ans["result"]

            if kind == "choice_set":
                t_inp_cs = body["input"]
                target_pid = t_inp_cs["press"]
                omit_wd = "weekday" not in t_inp_cs
                open_same_pca = [
                    (ds_c, c)
                    for ds_c, c in _all_open_choices(before_days)
                    if c["press"] == target_pid
                    and c.get("child") == t_inp_cs.get("child")
                    and c.get("aspect") == t_inp_cs.get("aspect")
                ]
                if omit_wd and len(open_same_pca) == 1:
                    eff_wd_cs = open_same_pca[0][1].get("weekday")
                else:
                    eff_wd_cs = t_inp_cs.get("weekday")
                t_key = _choice_key(target_pid, t_inp_cs.get("child"), t_inp_cs.get("aspect"), eff_wd_cs)
                pick = t_inp_cs["pick"]
                orig_info = waiting_choices.get(t_key)
                if omit_wd and len(open_same_pca) > 1:
                    assert res == "refused" and ans.get("code") == "weekday_needed", (
                        f"{ctx} ambiguous choice_set without weekday was not refused weekday_needed: {ans}"
                    )
                    assert after_usuals == before_usuals, f"{ctx} weekday_needed changed usual!"
                    for ds_c in ALL_CHECK_DATES:
                        assert _norm_day_for_cmp(after_days[ds_c])["children"] == _norm_day_for_cmp(before_days[ds_c])["children"], (
                            f"{ctx} weekday_needed changed children on {ds_c}"
                        )
                    assert sorted(_choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in _all_open_choices(after_days)) == sorted(
                        _choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in _all_open_choices(before_days)
                    ), f"{ctx} weekday_needed altered open choices!"
                    counts["weekday_needed"] += 1
                    counts["refused"] += 1
                    before_days, before_usuals = after_days, after_usuals
                    sent_presses.append((dev, body, ans))
                    return
                siblings_before = [
                    (ds_c, c)
                    for ds_c, c in _all_open_choices(before_days)
                    if _choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) != t_key
                ]
                siblings_after = [
                    (ds_c, c)
                    for ds_c, c in _all_open_choices(after_days)
                    if _choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) != t_key
                    and c["press"] != pid
                ]
                if res == "done":
                    assert orig_info is not None, f"{ctx} choice_set done for unknown {t_key}"
                    orig_body, o_scope, o_wd = orig_info
                    # Targeted choice must be closed.
                    assert not any(
                        _choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) == t_key
                        for _, c in _all_open_choices(after_days)
                    ), f"{ctx} choice_set({pick}) left {t_key} open"
                    # Rule 2: answering one choice NEVER closes another!
                    sib_keys_b = sorted(_choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in siblings_before)
                    sib_keys_a = sorted(_choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in siblings_after)
                    assert sib_keys_b == sib_keys_a, (
                        f"{ctx} choice_set({pick}) on {t_key} closed/changed sibling choices: before={sib_keys_b}, after={sib_keys_a}"
                    )
                    if pick == "current":
                        assert after_usuals == before_usuals, f"{ctx} choice_set(current) changed usual!"
                        for ds_c in ALL_CHECK_DATES:
                            assert _norm_day_for_cmp(after_days[ds_c])["children"] == _norm_day_for_cmp(before_days[ds_c])["children"], (
                                f"{ctx} choice_set(current) changed children on {ds_c}"
                            )
                        counts["choice_current"] += 1
                    else:
                        # Narrow original body to only the targeted child/weekday for checking!
                        narrow = copy.deepcopy(orig_body)
                        t_cid_cs = t_inp_cs.get("child")
                        if narrow["action"] == "ride_set":
                            if t_cid_cs is not None:
                                narrow["input"]["children"] = [t_cid_cs]
                            if o_scope == "from_date" and o_wd is not None:
                                narrow["input"]["weekdays"] = [o_wd]
                        elif narrow["action"] in ("receiver_set", "stop_set") and o_scope == "from_date" and o_wd is not None:
                            narrow["input"]["weekdays"] = [o_wd]
                        # Rule 2: no sibling weekday or child may be modified by choice_set(mine)!
                        allowed_fkeys = {fk for fk, _, _ in _fields_written_by_press(narrow)}
                        if orig_body["action"] != "undo":
                            for fk, _, _ in _fields_written_by_press(orig_body):
                                if fk not in allowed_fkeys:
                                    assert _read_field(fk, before_days, before_usuals) == _read_field(fk, after_days, after_usuals), (
                                        f"{ctx} choice_set(mine) on {t_key} overwrote sibling field {fk}!"
                                    )
                        ch_orig = next(
                            (
                                c for _, c in _all_open_choices(before_days)
                                if _choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) == t_key
                            ),
                            None,
                        )
                        seen_now = body.get("was")
                        expected_live = _live_choice_val(ch_orig, MON_DATE, before_days, before_usuals, choice_meta) if ch_orig is not None else None
                        if orig_body["action"] != "undo":
                            for fkey, _w_v, _new_v in _fields_written_by_press(narrow):
                                prev_w = last_writer.get(fkey)
                                old_v = _read_field(fkey, before_days, before_usuals)
                                after_v = _read_field(fkey, after_days, after_usuals)
                                if prev_w is not None and prev_w[0] != dev and old_v != after_v and ch_orig is not None:
                                    assert seen_now == expected_live, (
                                        f"{ctx} Invariant 1 violated by choice_set(mine) {pid}: "
                                        f"other device {prev_w[0]} value {old_v} disappeared, "
                                        f"person saw {seen_now}, held {expected_live}"
                                    )
                                if old_v != after_v:
                                    _record_write(fkey, dev, after_v, pid)
                            _check_press_matches_state(narrow, after_days, after_usuals, ctx=f"{ctx} choice_set(mine) {pid}")
                        else:
                            # Record undo writes
                            for fkey in press_written_seq.get(orig_body["input"]["press"], {}):
                                old_v = _read_field(fkey, before_days, before_usuals)
                                after_v = _read_field(fkey, after_days, after_usuals)
                                if old_v != after_v:
                                    _record_write(fkey, dev, after_v, pid)
                        counts["choice_mine"] += 1
                    waiting_choices.pop(t_key, None)
                    counts["done"] += 1
                elif res == "choose":
                    # Targeted old choice must be closed, siblings stay open, exactly one new open choice for pid!
                    assert not any(
                        _choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) == t_key
                        for _, c in _all_open_choices(after_days)
                    ), f"{ctx} re-asked choice_set {pid} left old {t_key} open"
                    sib_keys_b = sorted(_choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in siblings_before)
                    sib_keys_a = sorted(_choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in siblings_after)
                    assert sib_keys_b == sib_keys_a, (
                        f"{ctx} re-asked choice_set {pid} changed sibling choices: before={sib_keys_b}, after={sib_keys_a}"
                    )
                    open_new = [
                        (ds_c, c)
                        for ds_c, c in _all_open_choices(after_days)
                        if c["press"] == pid
                    ]
                    assert len(open_new) == 1, f"{ctx} choice_set choose expected 1 open choice for {pid}, got {open_new}"
                    # Nothing written!
                    assert after_usuals == before_usuals, f"{ctx} re-asked choice_set changed usual!"
                    for ds_c in ALL_CHECK_DATES:
                        assert _norm_day_for_cmp(after_days[ds_c])["children"] == _norm_day_for_cmp(before_days[ds_c])["children"], (
                            f"{ctx} re-asked choice_set changed children on {ds_c}"
                        )
                    nc = open_new[0][1]
                    n_key = _choice_key(pid, nc.get("child"), nc.get("aspect"), nc.get("weekday"))
                    if orig_info is not None:
                        waiting_choices[n_key] = orig_info
                        choice_meta[n_key] = (orig_info[1], orig_info[2])
                    waiting_choices.pop(t_key, None)
                    counts["choice_reasked"] += 1
                    counts["choose"] += 1
                elif res == "refused":
                    assert after_usuals == before_usuals, f"{ctx} refused choice_set changed usual!"
                    for ds_c in ALL_CHECK_DATES:
                        assert _norm_day_for_cmp(after_days[ds_c])["children"] == _norm_day_for_cmp(before_days[ds_c])["children"], (
                            f"{ctx} refused choice_set changed children on {ds_c}"
                        )
                    if ans.get("code") == "run_over":
                        counts["run_over"] += 1
                    counts["refused"] += 1
                else:
                    raise AssertionError(f"{ctx} choice_set unexpected: {ans}")
                _assert_strip_shows_current(after_days, after_usuals, choice_meta, ctx=f"{ctx} after {kind} {pid}")
                before_days, before_usuals = after_days, after_usuals
                sent_presses.append((dev, body, ans))
                return

            if kind == "undo":
                t_pid = body["input"]["press"]
                t_wseq = press_written_seq.get(t_pid) or {}
                t_rs_meta = run_set_meta_by_pid.get(t_pid)
                if res == "done":
                    if t_rs_meta is not None:
                        rs_mk, rs_date, rs_prev = t_rs_meta
                        rs_dv = ans.get("day")
                        if isinstance(rs_dv, int):
                            live_day_ver[rs_date] = max(live_day_ver.get(rs_date, 0), rs_dv)
                        if rs_mk[0] == "run_day":
                            run_day_stack[:] = [e for e in run_day_stack if e[0] != t_pid]
                            if run_day_stack:
                                last_meta_writer[rs_mk] = run_day_stack[-1][1]
                            else:
                                last_meta_writer[rs_mk] = copy.deepcopy(
                                    last_meta_writer[("usual_run", "term-2027-1", "thu", "r_h2")]
                                )
                        else:
                            last_meta_writer[rs_mk] = _mw_rec(
                                dev, rs_prev, rs_date, rs_dv, bool(body["line"]), body["saw"]["gen"], body["saw"]["day"]
                            )
                            if not run_day_stack:
                                last_meta_writer[("run_day", THU_DATE, "r_h2")] = copy.deepcopy(last_meta_writer[rs_mk])
                        undone_pids.add(t_pid)
                        run_set_meta_by_pid.pop(t_pid, None)
                        if t_pid in undoable_presses:
                            undoable_presses.remove(t_pid)
                        counts["done"] += 1
                        before_days, before_usuals = after_days, after_usuals
                        sent_presses.append((dev, body, ans))
                        return
                    # Rule 1: undo must NOT silently overwrite an un-undone newer decision on ANY field written by t_pid!
                    for fkey, t_seq in t_wseq.items():
                        prev_w = _active_last_writer(fkey)
                        old_v = _read_field(fkey, before_days, before_usuals)
                        after_v = _read_field(fkey, after_days, after_usuals)
                        if prev_w is not None and prev_w[2] > t_seq and prev_w[0] != dev and old_v != after_v:
                            raise AssertionError(
                                f"{ctx} Rule 1 violated by undo {pid} (queue={from_queue}) of {t_pid}: "
                                f"field {fkey} had newer press by {prev_w[0]} (seq {prev_w[2]} > {t_seq}, val {old_v} -> {after_v})!"
                            )
                    undone_pids.add(t_pid)
                    for fkey in t_wseq:
                        top_w = _active_last_writer(fkey)
                        if top_w is not None:
                            last_writer[fkey] = top_w
                        else:
                            last_writer.pop(fkey, None)
                    if t_pid in undoable_presses:
                        undoable_presses.remove(t_pid)
                    counts["done"] += 1
                elif res == "refused":
                    assert after_usuals == before_usuals, f"{ctx} refused undo changed usual"
                    for ds_c in ALL_CHECK_DATES:
                        assert _norm_day_for_cmp(after_days[ds_c])["children"] == _norm_day_for_cmp(before_days[ds_c])["children"], (
                            f"{ctx} refused undo changed children on {ds_c}"
                        )
                    counts["refused"] += 1
                elif res == "choose":
                    open_for_p = [
                        (ds_c, c)
                        for ds_c, c in _all_open_choices(after_days)
                        if c["press"] == pid
                    ]
                    assert len(open_for_p) == len(ans["conflicts"]), (
                        f"{ctx} undo choose expected {len(ans['conflicts'])} open choices, got {len(open_for_p)}"
                    )
                    # Record partial undo writes (for multi-child undo)
                    for fkey in t_wseq:
                        old_v = _read_field(fkey, before_days, before_usuals)
                        after_v = _read_field(fkey, after_days, after_usuals)
                        if old_v != after_v:
                            _record_write(fkey, dev, after_v, pid)
                    orig_rec_u = next((b for _, b, _ in sent_presses if b["press"] == t_pid), None)
                    for _, ch_u in open_for_p:
                        if orig_rec_u is not None and orig_rec_u["action"] == "ride_set" and orig_rec_u["input"]["scope"] == "today":
                            mine_u = ch_u["mine"]
                            cur_u = ch_u["current"]
                            for opt_k in ("stop", "receive", "at"):
                                if opt_k in orig_rec_u["input"]:
                                    assert opt_k in mine_u and opt_k in cur_u, (
                                        f"{ctx} undo choose missing field {opt_k!r}: mine={mine_u}, current={cur_u}"
                                    )
                        ck_u = _choice_key(pid, ch_u.get("child"), ch_u.get("aspect"), ch_u.get("weekday"))
                        waiting_choices[ck_u] = (body, "today", None)
                        choice_meta[ck_u] = ("today", None)
                    counts["choose"] += 1
                else:
                    raise AssertionError(f"{ctx} undo unexpected: {ans}")
                _assert_strip_shows_current(after_days, after_usuals, choice_meta, ctx=f"{ctx} after {kind} {pid}")
                before_days, before_usuals = after_days, after_usuals
                sent_presses.append((dev, body, ans))
                return

            if kind in META_ACTIONS:
                inp_m = body["input"]
                today_s = to_kst_date(server_now)
                if kind == "person_new":
                    assert res == "done", f"{ctx} person_new unexpected result: {ans}"
                    dv_ans = ans.get("day")
                    if isinstance(dv_ans, int):
                        live_day_ver[today_s] = max(live_day_ver.get(today_s, 0), dv_ans)
                    if inp_m.get("child") is not None and inp_m.get("relation") is not None:
                        lk_key_pn = ("child_guardian", inp_m["child"], inp_m["person"])
                        if lk_key_pn not in last_meta_writer:
                            last_meta_writer[lk_key_pn] = _mw_rec(
                                dev,
                                {"relation": inp_m["relation"], "is_contact": bool(inp_m["is_contact"]), "may_call": bool(inp_m["may_call"])},
                                today_s, dv_ans, bool(body["line"]), body["saw"]["gen"], body["saw"]["day"],
                            )
                    counts["late_meta_done" if not body["line"] else "done"] += 1
                    before_days, before_usuals = after_days, after_usuals
                    sent_presses.append((dev, body, ans))
                    return
                if kind == "run_set":
                    target_date_m = inp_m["date"]
                    mkeys = [
                        (
                            ("usual_run", inp_m["period"], inp_m["weekday"], inp_m["run"])
                            if inp_m["kind"] == "usual"
                            else ("run_day", inp_m["date"], inp_m["run"]),
                            {"van": inp_m["van"], "way": inp_m["way"], "leaves": inp_m["leaves"], "ends": inp_m["ends"], "cancelled": inp_m["kind"] == "cancelled"},
                            body.get("was"),
                            True,
                        )
                    ]
                elif kind == "day_closed":
                    target_date_m = inp_m["date"]
                    mkeys = [(("day_closed", inp_m["date"]), inp_m["state"], body.get("was"), True)]
                elif kind == "person_set":
                    target_date_m = today_s
                    mkeys = [
                        (("guardian", inp_m["person"]), {"label": inp_m["label"], "phone": inp_m["phone"]}, {"label": body["was"]["label"], "phone": body["was"]["phone"]}, True),
                        (("child_guardian", inp_m["child"], inp_m["person"]), {"relation": inp_m["relation"], "is_contact": inp_m["is_contact"], "may_call": inp_m["may_call"]}, {"relation": body["was"]["relation"], "is_contact": body["was"]["is_contact"], "may_call": body["was"]["may_call"]}, True),
                    ]
                elif kind == "short_name_set":
                    target_date_m = today_s
                    cur_sn_m = last_meta_writer.get(("short_name", inp_m["short_name"]))
                    mkeys = [(("short_name", inp_m["short_name"]), {"word": inp_m["word"], "child": inp_m["child"]}, body.get("was"), cur_sn_m is None)]
                elif kind == "enrolment_set":
                    target_date_m = inp_m["from"]
                    en_ended = inp_m["enrolment"] in last_en_end_val
                    et_mk = ("enrolment", inp_m["enrolment"]) if en_ended else ("enrolment_terms", inp_m["enrolment"])
                    was_et_m = (
                        {"times_per_week": body["was"]["times_per_week"], "weekdays": sorted(body["was"]["weekdays"])}
                        if isinstance(body.get("was"), dict) and body["was"].get("weekdays") is not None
                        else body.get("was")
                    )
                    mkeys = [(et_mk, {"times_per_week": inp_m["times_per_week"], "weekdays": sorted(inp_m["weekdays"])}, was_et_m, not en_ended)]
                else:  # enrolment_end
                    target_date_m = inp_m["left"]
                    mkeys = [(("enrolment_end", inp_m["enrolment"]), {"left": inp_m["left"], "reason": inp_m["reason"]}, body.get("was"), False)]
                if res == "done":
                    if not body["line"]:
                        for mk, want_v, was_v, is_complete in mkeys:
                            pw = last_meta_writer.get(mk)
                            if pw is None:
                                continue
                            if pw["val"] == want_v:
                                continue
                            if is_complete and pw["val"] == was_v:
                                continue
                            if same_queue_writer(pw, dev, False, body["saw"]):
                                continue
                            if is_complete:
                                raise AssertionError(
                                    f"{ctx} H52 {kind} {pid} silently overwrote {mk}: prev={pw} saw={body['saw']} was={was_v} want={want_v}"
                                )
                            if kind == "short_name_set":
                                if was_v != pw["val"]["child"]:
                                    raise AssertionError(
                                        f"{ctx} H52 short_name_set {pid} overwrote changed child: prev={pw} was={was_v} want={want_v}"
                                    )
                            elif kind == "enrolment_end":
                                if was_v != pw["val"]["left"]:
                                    raise AssertionError(
                                        f"{ctx} H52 enrolment_end {pid} overwrote changed left: prev={pw} was={was_v} want={want_v}"
                                    )
                            elif kind == "enrolment_set":
                                cur_et_w = last_meta_writer.get(("enrolment_terms", inp_m["enrolment"]))
                                if cur_et_w is not None and cur_et_w["val"] != was_v:
                                    raise AssertionError(
                                        f"{ctx} H52 enrolment_set {pid} overwrote changed terms: prev={cur_et_w} was={was_v} want={want_v}"
                                    )
                            if (
                                pw["device"] != dev
                                and pw["day"] == target_date_m
                                and pw["day_version"] is not None
                                and body["saw"]["day"] < pw["day_version"]
                            ):
                                raise AssertionError(
                                    f"{ctx} H52 {kind} {pid} overwrote unseen {mk}: prev={pw} saw={body['saw']} was={was_v} want={want_v}"
                                )
                    dv_ans = ans.get("day")
                    if isinstance(dv_ans, int):
                        live_day_ver[target_date_m] = max(live_day_ver.get(target_date_m, 0), dv_ans)
                    if kind == "run_set" and ans.get("undo"):
                        mk_r, _, _, _ = mkeys[0]
                        prev_w_r = last_meta_writer.get(mk_r)
                        run_set_meta_by_pid[pid] = (mk_r, target_date_m, copy.deepcopy(prev_w_r["val"]) if prev_w_r is not None else None)
                        undoable_presses.append(pid)
                    if kind == "enrolment_end":
                        last_en_end_val[inp_m["enrolment"]] = {"left": inp_m["left"], "reason": inp_m["reason"]}
                        last_meta_writer[("enrolment", inp_m["enrolment"])] = _mw_rec(
                            dev, {"left": inp_m["left"], "reason": inp_m["reason"]}, target_date_m, dv_ans, bool(body["line"]), body["saw"]["gen"], body["saw"]["day"]
                        )
                    elif kind == "enrolment_set":
                        et_prev = last_meta_writer.get(("enrolment_terms", inp_m["enrolment"]))
                        want_et_m = {"times_per_week": inp_m["times_per_week"], "weekdays": sorted(inp_m["weekdays"])}
                        if et_prev is None or et_prev["val"] != want_et_m or (inp_m["enrolment"] in last_en_end_val):
                            rec_et = _mw_rec(dev, want_et_m, target_date_m, dv_ans, bool(body["line"]), body["saw"]["gen"], body["saw"]["day"])
                            last_meta_writer[("enrolment_terms", inp_m["enrolment"])] = rec_et
                            last_meta_writer[("enrolment", inp_m["enrolment"])] = rec_et
                    for mk, want_v, _, _ in mkeys:
                        if mk in (("enrolment_terms", inp_m.get("enrolment")), ("enrolment", inp_m.get("enrolment"))):
                            continue
                        pw = last_meta_writer.get(mk)
                        if (kind == "run_set" and ans.get("undo")) or pw is None or pw["val"] != want_v:
                            rec_m = _mw_rec(
                                dev, want_v, target_date_m, dv_ans, bool(body["line"]), body["saw"]["gen"], body["saw"]["day"]
                            )
                            last_meta_writer[mk] = rec_m
                            if kind == "run_set" and ans.get("undo"):
                                if mk[0] == "run_day":
                                    run_day_stack.append((pid, rec_m))
                                elif mk[0] == "usual_run" and not run_day_stack:
                                    last_meta_writer[("run_day", THU_DATE, "r_h2")] = copy.deepcopy(rec_m)
                    counts["late_meta_done" if not body["line"] else "done"] += 1
                elif res == "refused":
                    allowed_codes = ("changed_since", "not_open") if kind in ("enrolment_set", "enrolment_end") else ("changed_since",)
                    assert ans.get("code") in allowed_codes, f"{ctx} {kind} unexpected refusal: {ans}"
                    assert after_usuals == before_usuals, f"{ctx} {kind} refused changed usual!"
                    for ds_c in ALL_CHECK_DATES:
                        assert _norm_day_for_cmp(after_days[ds_c]) == _norm_day_for_cmp(before_days[ds_c]), (
                            f"{ctx} {kind} refused changed {ds_c}!"
                        )
                    counts["late_meta_refused" if not body["line"] else "refused"] += 1
                else:
                    raise AssertionError(f"{ctx} {kind} unexpected result: {ans}")
                before_days, before_usuals = after_days, after_usuals
                sent_presses.append((dev, body, ans))
                return

            if kind == "list_handed":
                if res == "done":
                    counts["done"] += 1
                    counts["list_handed_lf"] += 1
                elif res in ("stale", "refused"):
                    counts[res] += 1
                else:
                    raise AssertionError(f"{ctx} list_handed unexpected: {ans}")
                assert after_usuals == before_usuals, f"{ctx} list_handed changed usual!"
                before_days, before_usuals = after_days, after_usuals
                sent_presses.append((dev, body, ans))
                return

            if res == "done":
                p_wseq: dict[tuple[Any, ...], int] = {}
                # Invariant 1: no value set by another device disappeared without a question!
                for fkey, was_v, _new_v in _fields_written_by_press(body):
                    old_v = _read_field(fkey, before_days, before_usuals)
                    after_v = _read_field(fkey, after_days, after_usuals)
                    prev_w = last_writer.get(fkey)
                    if prev_w is not None and prev_w[0] != dev and old_v != after_v:
                        if (was_v is not None or fkey[0] == "tell") and old_v != was_v:
                            raise AssertionError(
                                f"{ctx} Invariant 1 violated by {kind} {pid} (queue={from_queue}): "
                                f"field {fkey} held {old_v} (by {prev_w[0]}), press had was={was_v}, "
                                f"changed to {after_v} without asking!"
                            )
                    if old_v != after_v:
                        p_wseq[fkey] = _record_write(fkey, dev, after_v, pid)
                    else:
                        write_seq += 1
                        p_wseq[fkey] = write_seq
                press_written_seq[pid] = p_wseq
                # For omitted fields on ride_set, confirm newer values stayed.
                if kind == "ride_set" and body["input"]["scope"] == "today" and body["input"]["way"] == "home":
                    ds_r = body["input"]["date"]
                    for cid_r in body["input"]["children"]:
                        if "stop" not in body["input"]:
                            assert _read_field(("today", ds_r, cid_r, "home", "stop"), before_days, before_usuals) == _read_field(("today", ds_r, cid_r, "home", "stop"), after_days, after_usuals), (
                                f"{ctx} ride_set omitted stop but changed it for {cid_r}!"
                            )
                        if "receive" not in body["input"]:
                            assert _read_field(("today", ds_r, cid_r, "home", "receive"), before_days, before_usuals) == _read_field(("today", ds_r, cid_r, "home", "receive"), after_days, after_usuals), (
                                f"{ctx} ride_set omitted receive but changed it for {cid_r}!"
                            )
                _check_press_matches_state(body, after_days, after_usuals, ctx=f"{ctx} {kind} done")
                if body["input"].get("scope") != "from_date":
                    assert after_usuals == before_usuals, f"{ctx} {kind} (today) changed usual!"
                if ans.get("undo"):
                    undoable_presses.append(pid)
                counts["done"] += 1

            elif res == "choose":
                # Partial choose may still apply non-conflicting children/weekdays; record those actual writes.
                for fkey, _was_v, _new_v in _fields_written_by_press(body):
                    old_v = _read_field(fkey, before_days, before_usuals)
                    after_v = _read_field(fkey, after_days, after_usuals)
                    if old_v != after_v:
                        _record_write(fkey, dev, after_v, pid)
                open_for_p = [
                    (ds_c, c)
                    for ds_c, c in _all_open_choices(after_days)
                    if c["press"] == pid
                ]
                # New invariant (Rule 2): exactly one open question for each conflict!
                assert len(open_for_p) == len(ans["conflicts"]), (
                    f"{ctx} {kind} choose expected {len(ans['conflicts'])} open choices (1 per conflict), "
                    f"got {len(open_for_p)}: conflicts={ans['conflicts']} open={open_for_p}"
                )
                ch_scope = body["input"].get("scope", "today") if kind in ("ride_set", "receiver_set", "stop_set") else "today"
                # Every conflict on from_date must carry its weekday, and match an open choice.
                open_keys = {_choice_key(c["press"], c.get("child"), c.get("aspect"), c.get("weekday")) for _, c in open_for_p}
                conf_keys = {_choice_key(pid, cf.get("child"), cf.get("aspect"), cf.get("weekday")) for cf in ans["conflicts"]}
                if ch_scope == "from_date":
                    for cf in ans["conflicts"]:
                        assert cf.get("weekday") in (body["input"].get("weekdays") or []), (
                            f"{ctx} {kind} from_date conflict missing weekday: {cf}"
                        )
                assert open_keys == conf_keys, (
                    f"{ctx} {kind} choose open choice keys {open_keys} != conflict keys {conf_keys}"
                )
                conf_child_wds: set[tuple[str | None, str | None]] = set()
                for _, ch_obj in open_for_p:
                    ch_wd = ch_obj.get("weekday")
                    ck = _choice_key(pid, ch_obj.get("child"), ch_obj.get("aspect"), ch_wd)
                    waiting_choices[ck] = (body, ch_scope, ch_wd)
                    choice_meta[ck] = (ch_scope, ch_wd)
                    conf_child_wds.add((ch_obj.get("child"), ch_wd))
                if kind == "ride_set" and body["input"]["scope"] == "today":
                    way_c = body["input"]["way"]
                    for _, ch_obj in open_for_p:
                        ch_child = ch_obj["child"]
                        assert _child_map(after_days[MON_DATE])[ch_child][way_c] == _child_map(before_days[MON_DATE])[ch_child][way_c], (
                            f"{ctx} ride_set choose changed conflicting child {ch_child}!"
                        )
                        if way_c == "home":
                            assert _child_map(after_days[MON_DATE])[ch_child]["receive"] == _child_map(before_days[MON_DATE])[ch_child]["receive"], (
                                f"{ctx} ride_set choose changed receive for conflicting child {ch_child}!"
                            )
                            assert _child_map(after_days[MON_DATE])[ch_child]["stop"] == _child_map(before_days[MON_DATE])[ch_child]["stop"], (
                                f"{ctx} ride_set choose changed stop for conflicting child {ch_child}!"
                            )
                elif kind == "ride_set" and ch_scope == "from_date":
                    way_c = body["input"]["way"]
                    for wd_c in body["input"]["weekdays"]:
                        for cid_c in body["input"]["children"]:
                            if (cid_c, wd_c) in conf_child_wds:
                                assert after_usuals[wd_c].get((cid_c, way_c)) == before_usuals[wd_c].get((cid_c, way_c)), (
                                    f"{ctx} ride_set from_date choose changed conflicting ({cid_c}, {wd_c})!"
                                )
                elif kind in ("receiver_set", "stop_set") and ch_scope == "today" and body["input"]["way"] == "home":
                    assert _norm_day_for_cmp(after_days[MON_DATE])["children"] == _norm_day_for_cmp(before_days[MON_DATE])["children"], (
                        f"{ctx} {kind} choose changed child before choice!"
                    )
                elif kind in ("receiver_set", "stop_set") and ch_scope == "from_date":
                    way_c = body["input"]["way"]
                    cid_c = body["input"]["child"]
                    for wd_c in body["input"]["weekdays"]:
                        if (cid_c, wd_c) in conf_child_wds:
                            assert after_usuals[wd_c].get((cid_c, way_c)) == before_usuals[wd_c].get((cid_c, way_c)), (
                                f"{ctx} {kind} from_date choose changed conflicting ({cid_c}, {wd_c})!"
                            )
                elif kind in ("child_absent", "child_back"):
                    cid_c = body["input"]["child"]
                    assert _child_map(after_days[MON_DATE])[cid_c]["presence"] == _child_map(before_days[MON_DATE])[cid_c]["presence"], (
                        f"{ctx} {kind} choose changed presence before choice!"
                    )
                elif kind == "child_tell":
                    cid_c = body["input"]["child"]
                    assert _child_map(after_days[MON_DATE])[cid_c]["tell"] == _child_map(before_days[MON_DATE])[cid_c]["tell"], (
                        f"{ctx} child_tell choose changed tell before choice!"
                    )
                counts["choose"] += 1

            elif res in ("refused", "stale"):
                assert after_usuals == before_usuals, f"{ctx} {kind} {res} changed usual!"
                for ds_c in ALL_CHECK_DATES:
                    assert _norm_day_for_cmp(after_days[ds_c]) == _norm_day_for_cmp(before_days[ds_c]), (
                        f"{ctx} {kind} {res} changed {ds_c}!"
                    )
                if ans.get("code") == "run_over":
                    counts["run_over"] += 1
                counts[res] += 1
            else:
                raise AssertionError(f"{ctx} {kind} unexpected result: {ans}")

            _assert_strip_shows_current(after_days, after_usuals, choice_meta, ctx=f"{ctx} after {kind} {pid}")
            before_days, before_usuals = after_days, after_usuals
            sent_presses.append((dev, body, ans))

        def _flush_queue(dev: str, ctx_base: str) -> None:
            q = offline_queues[dev]
            if not q:
                return
            offline_queues[dev] = []
            offline_since[dev] = None
            for idx_q, qbody in enumerate(q):
                counts["offline_flushed"] += 1
                _deliver(dev, qbody, f"{ctx_base}[q{idx_q}]", from_queue=True)
            dev_cache_days[dev] = copy.deepcopy(before_days)
            dev_cache_usuals[dev] = copy.deepcopy(before_usuals)
            dev_meta_was[dev] = {k: copy.deepcopy(v["val"]) for k, v in last_meta_writer.items()}
            dev_saw_day[dev] = dict(live_day_ver)

        for step_idx in range(steps_per_seq):
            # Advance clock: sometimes small, sometimes larger (up to ~40 min across offline periods).
            if any(offline_queues[d] for d in devs) and rng.random() < 0.35:
                delta_s = rng.randint(60, 480)
            else:
                delta_s = rng.randint(2, 45)
            server_now = server_now + timedelta(seconds=delta_s)
            set_clock(format_ts(server_now))
            dev = rng.choice(devs)
            ctx = f"seed={seed} seq={seq_idx} step={step_idx} dev={dev} now={format_ts(server_now)} err={clock_err[dev]}"

            # Flush queue if device has been offline long enough, queue is full (6), or randomly reconnects.
            q_len = len(offline_queues[dev])
            if q_len > 0:
                age_s = (server_now - (offline_since[dev] or server_now)).total_seconds()
                if q_len >= 6 or age_s >= 2400 or rng.random() < 0.35:
                    _flush_queue(dev, ctx)
                    continue

            # Decide whether this press is queued offline (phone/phone2 can queue up to 6 presses).
            go_offline = (dev != "pc") and (q_len > 0 or rng.random() < 0.35) and q_len < 6
            line = not go_offline
            dev_pressed_at = format_ts(server_now + timedelta(seconds=clock_err[dev]))

            # Online devices refresh their view before pressing; offline devices keep their stale cached view.
            if line and rng.random() < 0.7:
                dev_cache_days[dev] = copy.deepcopy(before_days)
                dev_cache_usuals[dev] = copy.deepcopy(before_usuals)
                dev_meta_was[dev] = {k: copy.deepcopy(v["val"]) for k, v in last_meta_writer.items()}
                dev_saw_day[dev] = dict(live_day_ver)

            choices_pool = [
                "ride_set", "ride_set", "ride_set", "ride_set",
                "receiver_set", "receiver_set",
                "stop_set", "stop_set",
                "child_absent", "child_back",
                "child_tell",
                "list_handed",
                "run_set", "day_closed", "person_new", "person_set", "short_name_set", "enrolment_set", "enrolment_end",
            ]
            if undoable_presses:
                choices_pool.extend(["undo", "undo", "undo"])
            if waiting_choices:
                choices_pool.extend(["choice_set", "choice_set", "choice_set", "choice_set"])
            if line and sent_presses:
                choices_pool.append("resend")

            kind = rng.choice(choices_pool)
            pid = f"s{seq_idx}_{step_idx}"

            if kind == "resend":
                orig_dev, orig_body, orig_ans = rng.choice(sent_presses)
                resend_body = copy.deepcopy(orig_body)
                if orig_body["action"] != "weekday_confirm":
                    resend_body["line"] = rng.choice((True, False))
                st, ans = svc.request(orig_dev, "POST", "/api/press", resend_body, role="head")
                assert st == 200 and ans["result"] == "already", f"{ctx} resend: got {st} {ans}"
                assert ans["first"] == orig_ans, f"{ctx} resend first mismatch: {ans['first']} != {orig_ans}"
                counts["already"] += 1
                continue

            if kind == "list_handed":
                ds = MON_DATE
                r_obj = before_days[ds]["runs"][0]
                entries = [
                    {"run": r_obj["run"], "child": e["child"], "stop": e["stop"]["id"] if e.get("stop") else None, "receive": _rec_in(e.get("receive"))}
                    for e in r_obj["entries"]
                ]
                body = _make_press(
                    pid, "list_handed",
                    {"issue": f"iss_{pid}", "date": ds, "runs": [{"run": r_obj["run"], "van": r_obj["van"], "leaves": r_obj["leaves"]}], "entries": entries, "text": "Van list\nChild1 Stop1"},
                    pressed_at=dev_pressed_at, line=line,
                )
            elif kind == "choice_set":
                t_key = rng.choice(list(waiting_choices.keys()))
                found_ch = next(
                    (
                        ch for _, ch in _all_open_choices(before_days)
                        if _choice_key(ch["press"], ch.get("child"), ch.get("aspect"), ch.get("weekday")) == t_key
                    ),
                    None,
                )
                if found_ch is None:
                    continue
                pick = rng.choice(("mine", "current"))
                # Pass what the device saw as "now" (may be stale if queued offline).
                seen_current = copy.deepcopy(found_ch["current"])
                cs_inp: dict[str, Any] = {
                    "press": found_ch["press"],
                    "child": found_ch["child"],
                    "aspect": found_ch["aspect"],
                    "pick": pick,
                }
                # Answer as a page would: with weekday, and once in a while without.
                if found_ch.get("weekday") is not None:
                    if rng.random() < 0.15:
                        counts["choice_without_wd"] += 1
                    else:
                        cs_inp["weekday"] = found_ch["weekday"]
                body = _make_press(pid, "choice_set", cs_inp, was=seen_current, pressed_at=dev_pressed_at, line=line)
            elif kind == "undo":
                target_pid = rng.choice(undoable_presses)
                body = _make_press(pid, "undo", {"press": target_pid}, pressed_at=dev_pressed_at, line=line)
            elif kind in ("child_absent", "child_back"):
                ds = MON_DATE
                cid = rng.choice(CHILDREN)
                seen_pres = _norm_pres(_child_map(dev_cache_days[dev][ds])[cid]["presence"])
                body = _make_press(pid, kind, {"child": cid, "date": ds}, was=seen_pres, pressed_at=dev_pressed_at, line=line)
            elif kind == "ride_set":
                wd = rng.choice(WEEKDAYS)
                ds = MON_DATE
                way = rng.choice(("home", "home", "in"))
                scope = rng.choice(("today", "today", "from_date"))
                cids = rng.sample(CHILDREN, k=1 if rng.random() < 0.75 else 2)
                mode = rng.choice(("run", "self", "fetched"))
                if scope == "today":
                    run_id = rng.choice(RUNS_BY_WD_WAY[(weekday_of(ds), way)]) if mode == "run" else None
                    inp: dict[str, Any] = {"children": cids, "date": ds, "way": way, "mode": mode, "run": run_id, "scope": "today"}
                    cm_seen = _child_map(dev_cache_days[dev][ds])
                    was_val = [_was_ride_from_child(c, cm_seen[c], way) for c in cids]
                else:
                    sel_wds = [wd] if mode == "run" else sorted(rng.sample(WEEKDAYS, k=rng.choice((2, 3, 4))))
                    run_id = rng.choice(RUNS_BY_WD_WAY[(wd, way)]) if mode == "run" else None
                    inp = {"children": cids, "date": ds, "way": way, "mode": mode, "run": run_id, "scope": "from_date", "weekdays": sel_wds}
                    u_seen = dev_cache_usuals[dev][sel_wds[0]]
                    was_val = [_was_ride_from_usual(c, u_seen[(c, way)]) for c in cids]
                # Rides frequently carry receiver (including child's own guardian!) and/or stop.
                if way == "home" and rng.random() < 0.55:
                    cid0 = cids[0]
                    own_g = f"g0{CHILDREN.index(cid0) + 1}"
                    inp["receive"] = rng.choice([{"kind": "call", "who": own_g}, {"kind": "call", "who": "g06"}, {"kind": "alone"}])
                if way == "home" and rng.random() < 0.45:
                    inp["stop"] = rng.choice(STOPS)
                body = _make_press(pid, "ride_set", inp, was=was_val, pressed_at=dev_pressed_at, line=line)
            elif kind == "receiver_set":
                ds = MON_DATE
                cid = rng.choice(CHILDREN)
                way = rng.choice(("home", "home", "in"))
                scope = rng.choice(("today", "today", "from_date"))
                own_g = f"g0{CHILDREN.index(cid) + 1}"
                new_rec = rng.choice([{"kind": "alone"}, {"kind": "not_known"}, {"kind": "call", "who": "g06"}, {"kind": "call", "who": own_g}])
                if scope == "today":
                    inp = {"child": cid, "date": ds, "way": way, "receive": new_rec, "scope": "today"}
                    cm_seen = _child_map(dev_cache_days[dev][ds])
                    was_val = _rec_in(cm_seen[cid]["receive"]) if way == "home" else _rec_in(dev_cache_usuals[dev]["mon"].get((cid, way), {}).get("receive"))
                else:
                    sel_wds = sorted(rng.sample(WEEKDAYS, k=rng.choice((2, 3, 4))))
                    inp = {"child": cid, "date": ds, "way": way, "receive": new_rec, "scope": "from_date", "weekdays": sel_wds}
                    was_val = _rec_in(dev_cache_usuals[dev][sel_wds[0]][(cid, way)]["receive"])
                body = _make_press(pid, "receiver_set", inp, was=was_val, pressed_at=dev_pressed_at, line=line)

            # ---- child_tell ----
            elif kind == "child_tell":
                cid = rng.choice(CHILDREN)
                cm_seen = _child_map(dev_cache_days[dev][MON_DATE])
                was_val = cm_seen[cid]["tell"]
                new_tell = rng.choice((None, "1반", "2반", "피아노"))
                body = _make_press(pid, "child_tell", {"child": cid, "tell": new_tell}, was=was_val, pressed_at=dev_pressed_at, line=line)

            elif kind == "run_set":
                r_kind = rng.choice(("time_today", "cancelled", "usual"))
                lv, en_t = rng.choice((("17:00", "17:20"), ("17:10", "17:30"), ("17:15", "17:35")))
                van_r = rng.choice(("v3", "v4"))
                def_r = {"van": "v4", "way": "home", "leaves": "17:00", "ends": "17:20", "cancelled": False}
                if r_kind == "usual":
                    was_val = dev_meta_was[dev].get(("usual_run", "term-2027-1", "thu", "r_h2"), def_r)
                    inp = {"run": "r_h2", "kind": "usual", "date": THU_DATE, "period": "term-2027-1", "weekday": "thu", "van": van_r, "way": "home", "leaves": lv, "ends": en_t}
                else:
                    was_val = dev_meta_was[dev].get(("run_day", THU_DATE, "r_h2"), def_r)
                    inp = {"run": "r_h2", "kind": r_kind, "date": THU_DATE, "van": van_r, "way": "home", "leaves": lv, "ends": en_t}
                body = _make_press(pid, "run_set", inp, was=was_val, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get(THU_DATE, 0))

            elif kind == "day_closed":
                was_val = dev_meta_was[dev].get(("day_closed", "2027-05-05"))
                body = _make_press(pid, "day_closed", {"date": "2027-05-05", "state": rng.choice(("closed", "open"))}, was=was_val, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get("2027-05-05", 0))

            elif kind == "person_new":
                pn_child = rng.choice((None, "c05", "c04"))
                pn_lbl = rng.choice(("Parent5", "Parent5-A", "Parent5-B"))
                pn_phone = rng.choice(("010-0000-0005", "010-0000-0055", "010-0000-0056"))
                inp_pn = {
                    "person": "g05",
                    "label": pn_lbl,
                    "phone": pn_phone,
                    "child": pn_child,
                    "relation": "mother" if pn_child is not None else None,
                    "is_contact": True,
                    "may_call": rng.choice((True, False)),
                }
                body = _make_press(
                    pid, "person_new", inp_pn,
                    was=None, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get(to_kst_date(server_now), 0),
                )

            elif kind == "person_set":
                g_was = dev_meta_was[dev].get(("guardian", "g05"), {"label": "Parent5", "phone": "010-0000-0005"})
                lk_was = dev_meta_was[dev].get(("child_guardian", "c05", "g05"), {"relation": "mother", "is_contact": True, "may_call": True})
                was_val = {**g_was, **lk_was}
                body = _make_press(
                    pid, "person_set",
                    {"person": "g05", "label": rng.choice(("Parent5", "Parent5-A", "Parent5-B")), "phone": rng.choice(("010-0000-0005", "010-0000-0055", "010-0000-0056")), "child": "c05", "relation": "mother", "is_contact": True, "may_call": rng.choice((True, False))},
                    was=was_val, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get(to_kst_date(server_now), 0),
                )

            elif kind == "short_name_set":
                sn_cur = dev_meta_was[dev].get(("short_name", "sn_rnd"))
                was_val = sn_cur["child"] if isinstance(sn_cur, dict) else None
                body = _make_press(
                    pid, "short_name_set",
                    {"short_name": "sn_rnd", "word": rng.choice(("별명1", "별명2")), "child": rng.choice(("c04", "c05"))},
                    was=was_val, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get(to_kst_date(server_now), 0),
                )

            elif kind == "enrolment_set":
                et_cur = dev_meta_was[dev].get(("enrolment_terms", "e05"))
                was_val = et_cur if isinstance(et_cur, dict) and "times_per_week" in et_cur else {"times_per_week": 4, "weekdays": ["mon", "tue", "wed", "thu"]}
                wds_e = rng.choice((["mon", "wed"], ["tue", "thu"], ["mon", "tue", "wed", "thu"]))
                body = _make_press(
                    pid, "enrolment_set",
                    {"enrolment": "e05", "child": "c05", "subject": "music", "times_per_week": len(wds_e), "weekdays": wds_e, "from": "2027-03-01", "preview": False},
                    was=was_val, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get("2027-03-01", 0),
                )

            elif kind == "enrolment_end":
                ee_cur = dev_meta_was[dev].get(("enrolment_end", "e05"))
                was_val = ee_cur["left"] if isinstance(ee_cur, dict) and "left" in ee_cur else None
                left_e = rng.choice(("2027-03-15", "2027-03-20"))
                body = _make_press(
                    pid, "enrolment_end",
                    {"enrolment": "e05", "left": left_e, "reason": rng.choice(("moved", "other"))},
                    was=was_val, pressed_at=dev_pressed_at, line=line, day=dev_saw_day[dev].get(left_e, 0),
                )

            else:  # stop_set
                ds = MON_DATE
                cid = rng.choice(CHILDREN)
                way = rng.choice(("home", "home", "in"))
                scope = rng.choice(("today", "today", "from_date"))
                new_stop = rng.choice(STOPS + [None])
                if scope == "today":
                    inp = {"child": cid, "date": ds, "way": way, "stop": new_stop, "scope": "today"}
                    cm_seen = _child_map(dev_cache_days[dev][ds])
                    was_val = (cm_seen[cid]["stop"]["id"] if cm_seen[cid]["stop"] else None) if way == "home" else dev_cache_usuals[dev]["mon"][(cid, way)]["stop"]
                else:
                    sel_wds = sorted(rng.sample(WEEKDAYS, k=rng.choice((2, 3, 4))))
                    inp = {"child": cid, "date": ds, "way": way, "stop": new_stop, "scope": "from_date", "weekdays": sel_wds}
                    was_val = dev_cache_usuals[dev][sel_wds[0]][(cid, way)]["stop"]
                body = _make_press(pid, "stop_set", inp, was=was_val, pressed_at=dev_pressed_at, line=line)

            if go_offline:
                if offline_since[dev] is None:
                    offline_since[dev] = server_now
                offline_queues[dev].append(body)
                # Update device's optimistic cache if it's a ride/receiver/stop/presence press.
                if kind == "ride_set" and body["input"]["scope"] == "today" and body["input"]["way"] == "home":
                    for cid_u in body["input"]["children"]:
                        cobj_u = _child_map(dev_cache_days[dev][MON_DATE])[cid_u]
                        cobj_u["home"] = {"mode": body["input"]["mode"], "run": body["input"].get("run")}
                        if "stop" in body["input"]:
                            sid_u = body["input"]["stop"]
                            cobj_u["stop"] = {"id": sid_u, "label": sid_u} if sid_u else None
                        if "receive" in body["input"]:
                            cobj_u["receive"] = body["input"]["receive"]
                elif kind == "receiver_set" and body["input"]["scope"] == "today" and body["input"]["way"] == "home":
                    _child_map(dev_cache_days[dev][MON_DATE])[body["input"]["child"]]["receive"] = body["input"]["receive"]
                elif kind == "stop_set" and body["input"]["scope"] == "today" and body["input"]["way"] == "home":
                    sid_u = body["input"]["stop"]
                    _child_map(dev_cache_days[dev][MON_DATE])[body["input"]["child"]]["stop"] = {"id": sid_u, "label": sid_u} if sid_u else None
                continue

            _deliver(dev, body, ctx, from_queue=False)

        # Flush any remaining offline queues up to 40 minutes later!
        for dev in devs:
            if offline_queues[dev]:
                server_now = server_now + timedelta(seconds=rng.randint(120, 600))
                set_clock(format_ts(server_now))
                _flush_queue(dev, f"seed={seed} seq={seq_idx} final_flush dev={dev} now={format_ts(server_now)}")

        # Exercise chains of 2 to 4 undos on one device (today & from_date),
        # with and without a press of another device in between.
        if len(devs) >= 2 and rng.random() < 0.25:
            server_now = server_now + timedelta(seconds=30)
            set_clock(format_ts(server_now))
            chain_dev = devs[0]
            other_dev = devs[1]
            chain_scope = rng.choice(("today", "from_date"))
            chain_len = rng.randint(2, 4)
            c_id_ch = rng.choice(CHILDREN)
            wd_ch = weekday_of(MON_DATE)
            other_pos = rng.choice([None, rng.randint(0, chain_len - 1)])
            other_same_field = rng.choice((True, False)) if other_pos is not None else False
            ch_ctx = f"seed={seed} seq={seq_idx} undo_chain scope={chain_scope} len={chain_len} other={other_pos}/{other_same_field}"

            def _snap_chain() -> tuple[dict[str, Any], dict[tuple[str, str], dict[str, Any]]]:
                _, d_ch = svc.request(chain_dev, "GET", f"/api/day/{MON_DATE}", None, role="head")
                _, u_ch = svc.request(chain_dev, "GET", f"/api/usual/term-2027-1/{wd_ch}", None, role="head")
                return d_ch, _usual_map(u_ch)

            ch_day, ch_usual = _snap_chain()
            ch_pids: list[tuple[str, str]] = []  # (pid, field_tag)
            ch_other_touched: set[str] = set()
            ts_ch = server_now
            for ci in range(chain_len):
                ts_ch = ts_ch + timedelta(seconds=5)
                set_clock(format_ts(ts_ch))
                p_ch = f"uc_{seq_idx}_{ci}"
                if ci == 0:
                    mode_c = rng.choice(("run", "self", "fetched"))
                    run_c = rng.choice(RUNS_BY_WD_WAY[(wd_ch, "home")]) if mode_c == "run" else None
                    if chain_scope == "today":
                        cm_c = _child_map(ch_day)[c_id_ch]
                        was_c = [_was_ride_from_child(c_id_ch, cm_c, "home")]
                        inp_c: dict[str, Any] = {
                            "children": [c_id_ch], "date": MON_DATE, "way": "home",
                            "mode": mode_c, "run": run_c, "scope": "today",
                            "receive": {"kind": "call", "who": "g01"},
                        }
                    else:
                        u_c = ch_usual[(c_id_ch, "home")]
                        was_c = [{"child": c_id_ch, "mode": u_c["mode"], "run": u_c["run"], "stop": u_c["stop"], "receive": _rec_in(u_c["receive"])}]
                        inp_c = {
                            "children": [c_id_ch], "date": MON_DATE, "way": "home",
                            "mode": mode_c, "run": run_c, "scope": "from_date", "weekdays": [wd_ch],
                            "receive": {"kind": "call", "who": "g01"},
                        }
                    b_ch = _make_press(p_ch, "ride_set", inp_c, was=was_c, pressed_at=format_ts(ts_ch), line=True)
                    ftag = "ride_receive"
                elif ci % 2 == 1:
                    rec_pick = {"kind": "alone"} if ci == 1 else {"kind": "not_known"}
                    if chain_scope == "today":
                        cur_r = _rec_in(_child_map(ch_day)[c_id_ch].get("receive"))
                        inp_c = {"child": c_id_ch, "date": MON_DATE, "way": "home", "receive": rec_pick, "scope": "today"}
                    else:
                        u_c = ch_usual[(c_id_ch, "home")]
                        cur_r = _rec_in(u_c["receive"])
                        inp_c = {"child": c_id_ch, "date": MON_DATE, "way": "home", "receive": rec_pick, "scope": "from_date", "weekdays": [wd_ch]}
                    b_ch = _make_press(p_ch, "receiver_set", inp_c, was=cur_r, pressed_at=format_ts(ts_ch), line=True)
                    ftag = "receive"
                else:
                    if chain_scope == "today":
                        cm_c = _child_map(ch_day)[c_id_ch]
                        was_c = [_was_ride_from_child(c_id_ch, cm_c, "home")]
                        inp_c = {"children": [c_id_ch], "date": MON_DATE, "way": "home", "mode": "self", "run": None, "scope": "today"}
                    else:
                        u_c = ch_usual[(c_id_ch, "home")]
                        was_c = [{"child": c_id_ch, "mode": u_c["mode"], "run": u_c["run"]}]
                        inp_c = {"children": [c_id_ch], "date": MON_DATE, "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": [wd_ch]}
                    b_ch = _make_press(p_ch, "ride_set", inp_c, was=was_c, pressed_at=format_ts(ts_ch), line=True)
                    ftag = "ride"
                st_c, ans_c = svc.request(chain_dev, "POST", "/api/press", b_ch, role="head")
                if st_c == 200 and ans_c["result"] == "done" and ans_c.get("undo"):
                    ch_pids.append((p_ch, ftag))
                    ch_day, ch_usual = _snap_chain()
                if other_pos == ci and ch_pids:
                    ts_ch = ts_ch + timedelta(seconds=5)
                    set_clock(format_ts(ts_ch))
                    p_oth = f"uc_oth_{seq_idx}_{ci}"
                    if other_same_field:
                        if chain_scope == "today":
                            cur_ro = _rec_in(_child_map(ch_day)[c_id_ch].get("receive"))
                            rec_o = {"kind": "alone"} if cur_ro != {"kind": "alone"} else {"kind": "not_known"}
                            inp_o = {"child": c_id_ch, "date": MON_DATE, "way": "home", "receive": rec_o, "scope": "today"}
                        else:
                            u_o = ch_usual[(c_id_ch, "home")]
                            cur_ro = _rec_in(u_o["receive"])
                            rec_o = {"kind": "alone"} if cur_ro != {"kind": "alone"} else {"kind": "not_known"}
                            inp_o = {"child": c_id_ch, "date": MON_DATE, "way": "home", "receive": rec_o, "scope": "from_date", "weekdays": [wd_ch]}
                        b_o = _make_press(p_oth, "receiver_set", inp_o, was=cur_ro, pressed_at=format_ts(ts_ch), line=True)
                        st_o, ans_o = svc.request(other_dev, "POST", "/api/press", b_o, role="head")
                        if st_o == 200 and ans_o["result"] == "done":
                            # Every press pushed so far that touches "receive" is blocked from undo!
                            for prev_p, prev_tag in ch_pids:
                                if "receive" in prev_tag:
                                    ch_other_touched.add(prev_p)
                            ch_day, ch_usual = _snap_chain()
                    else:
                        # Different field: stop_set (only for a child/field not touched by ride/receiver chain).
                        if chain_scope == "today":
                            cur_s = _child_map(ch_day)[c_id_ch].get("stop")
                            cur_sid = cur_s["id"] if isinstance(cur_s, dict) else None
                            new_sid = "s2" if cur_sid != "s2" else "s1"
                            inp_o = {"child": c_id_ch, "date": MON_DATE, "way": "home", "stop": new_sid, "scope": "today"}
                        else:
                            u_o = ch_usual[(c_id_ch, "home")]
                            cur_sid = u_o.get("stop")
                            new_sid = "s2" if cur_sid != "s2" else "s1"
                            inp_o = {"child": c_id_ch, "date": MON_DATE, "way": "home", "stop": new_sid, "scope": "from_date", "weekdays": [wd_ch]}
                        b_o = _make_press(p_oth, "stop_set", inp_o, was=cur_sid, pressed_at=format_ts(ts_ch), line=True)
                        st_o, ans_o = svc.request(other_dev, "POST", "/api/press", b_o, role="head")
                        if st_o == 200 and ans_o["result"] == "done":
                            if chain_scope == "from_date":
                                # On from_date, stop_set writes a new usual_ride row over the same key, so prior rows changed.
                                for prev_p, _ in ch_pids:
                                    ch_other_touched.add(prev_p)
                            ch_day, ch_usual = _snap_chain()

            # Now undo the chain in reverse order on chain_dev!
            for idx_rev, (u_target, u_tag) in enumerate(reversed(ch_pids)):
                ts_ch = ts_ch + timedelta(seconds=5)
                set_clock(format_ts(ts_ch))
                # For today, if a newer press on the same field was NOT undone (because blocked by other_dev),
                # earlier presses on that field are also blocked.
                must_refuse = (u_target in ch_other_touched)
                if not must_refuse and chain_scope == "today":
                    # If any later press still blocked touches the same field, must refuse.
                    later_blocked = [p_b for p_b, t_b in ch_pids[len(ch_pids) - idx_rev :] if p_b in ch_other_touched]
                    if later_blocked:
                        if any((u_tag == "ride_receive") or (t_b == "ride_receive") or (t_b == u_tag) for _, t_b in ch_pids[len(ch_pids) - idx_rev :] if _ in ch_other_touched):
                            must_refuse = True
                if not must_refuse and chain_scope == "from_date":
                    if any(p_b in ch_other_touched for p_b, _ in ch_pids[len(ch_pids) - idx_rev :]):
                        must_refuse = True
                before_u_day, before_u_usual = ch_day, ch_usual
                st_u, ans_u = svc.request(chain_dev, "POST", "/api/press", _make_press(f"ucu_{seq_idx}_{idx_rev}", "undo", {"press": u_target}, pressed_at=format_ts(ts_ch), line=True), role="head")
                assert st_u == 200, f"{ch_ctx} undo {u_target} HTTP {st_u}: {ans_u}"
                after_u_day, after_u_usual = _snap_chain()
                if must_refuse:
                    assert ans_u["result"] == "refused" and ans_u.get("code") == "changed_since", (
                        f"{ch_ctx} undo {u_target} should be refused changed_since (other_touched={ch_other_touched}): {ans_u}"
                    )
                    assert after_u_usual == before_u_usual, f"{ch_ctx} refused undo changed usuals"
                    assert _norm_day_for_cmp(after_u_day)["children"] == _norm_day_for_cmp(before_u_day)["children"], (
                        f"{ch_ctx} refused undo changed children"
                    )
                    ch_other_touched.add(u_target)
                    counts["refused"] += 1
                else:
                    assert ans_u["result"] == "done", (
                        f"{ch_ctx} undo {u_target} unexpectedly failed (other_touched={ch_other_touched}): {ans_u}"
                    )
                    counts["done"] += 1
                ch_day, ch_usual = after_u_day, after_u_usual
            server_now = ts_ch

    return counts


class StoreSaidDoneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seed = int(os.environ.get("SAID_DONE_SEED", str(DEFAULT_SEED)))
        cls.fake_sequences = _env_positive_int("SAID_DONE_FAKE_SEQUENCES", DEFAULT_FAKE_SEQUENCES)
        cls.real_sequences = _env_positive_int("SAID_DONE_REAL_SEQUENCES", DEFAULT_REAL_SEQUENCES)
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.tmp = Path(tempfile.mkdtemp(prefix="sd-"))
        cls.mnu = cls.tmp / "must_not_undo.jsonl"
        cls.static_dir = cls.tmp / "static"
        cls.static_dir.mkdir()
        (cls.static_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.cluster.stop()

    def _fresh_real(self) -> tuple[StoreService, Any]:
        from studio.app_host import host_list_begin

        if self.mnu.exists():
            self.mnu.unlink()
        host_list_begin(self.mnu)
        academy = _build_academy()
        load_academy(self.admin_dsn, academy, clear=True)
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.person(id) VALUES ('__pc_fixture__') ON CONFLICT (id) DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'head') ON CONFLICT DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'keeper') ON CONFLICT DO NOTHING")
            conn.execute("UPDATE app.device SET person_id = '__pc_fixture__' WHERE id IN ('pc', 'phone', 'phone2')")
        self.cluster.set_actions_open(SHUT_ACTIONS - {"child_delete"}, True)
        self.cluster.set_deletion_open(False)
        svc = StoreService(self.svc_dsn, must_not_undo_path=self.mnu, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
        return svc, self.cluster.set_clock

    def _fresh_fake(self) -> tuple[FakeService, Any]:
        academy = _build_academy()
        svc = FakeService(academy=academy, now="2027-02-08T14:00:00+09:00", open_all_actions=True)
        return svc, svc.at

    def _both_services(self) -> list[tuple[str, Any, Any, bool]]:
        fsvc, fclk = self._fresh_fake()
        rsvc, rclk = self._fresh_real()
        return [("fake", fsvc, fclk, False), ("real", rsvc, rclk, True)]

    def _wr(self, cid: str, mode: str, run: str | None, stop: str | None = "s1", receive: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return [{"child": cid, "mode": mode, "run": run, "stop": stop, "receive": receive or {"kind": "call", "who": "g01"}}]

    # ---- Reviewer sequences A to D ----

    def test_01_sequence_a_list_handed_line_feed_through_http(self) -> None:
        from studio.app_host import host_device_approve, host_login_add

        svc, set_clock = self._fresh_real()
        svc.close()
        set_clock("2027-02-08T14:00:00+09:00")
        host_login_add(self.admin_dsn, "head@example.test", "u01", "head")
        sock_dir = Path(tempfile.mkdtemp(prefix="sd-sock-", dir="/tmp"))
        sock_path = sock_dir / "a.sock"
        srv = create_app_server(
            socket_path=sock_path,
            static_dir=self.static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            must_not_undo_path=self.mnu,
        )
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            st, hdrs, raw = _unix_http(
                sock_path, "POST", "/api/devices/register",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Origin", ORIGIN), ("Content-Type", "application/json")],
                body=b'{"kind":"phone"}',
            )
            self.assertEqual(st, 200, raw)
            tok = hdrs["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            dev_num = json.loads(raw)["device_num"]
            host_device_approve(self.admin_dsn, str(dev_num), must_not_undo_path=self.mnu)

            def _post_press(body_obj: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                st_r, _, raw_r = _unix_http(
                    sock_path, "POST", "/api/press",
                    headers=[
                        ("Tailscale-User-Login", "head@example.test"),
                        ("Cookie", f"studio_dev={tok}"),
                        ("Origin", ORIGIN),
                        ("Content-Type", "application/json"),
                    ],
                    body=json.dumps(body_obj).encode("utf-8"),
                )
                return st_r, json.loads(raw_r)

            st_d, _, raw_d = _unix_http(
                sock_path, "GET", f"/api/day/{MON_DATE}",
                headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
            )
            self.assertEqual(st_d, 200)
            r0 = json.loads(raw_d)["runs"][0]
            entries_a = [
                {"run": r0["run"], "child": e["child"], "stop": e["stop"]["id"] if e.get("stop") else None, "receive": _rec_in(e.get("receive"))}
                for e in r0["entries"]
            ]
            st_a, ans_a = _post_press(
                _make_press("seq_a_lf", "list_handed", {"issue": "iss_a_lf", "date": MON_DATE, "runs": [{"run": r0["run"], "van": r0["van"], "leaves": r0["leaves"]}], "entries": entries_a, "text": "Line 1\nLine 2"}, pressed_at="2027-02-08T14:00:00+09:00")
            )
            self.assertEqual(st_a, 200, f"sequence A failed: {st_a} {ans_a}")
            self.assertEqual(ans_a["result"], "done", ans_a)

            for bad in ("\x00", "\r", "\t", "\x07", "\x1f", "\x7f"):
                st_b, ans_b = _post_press(
                    _make_press(f"seq_a_bad_{ord(bad)}", "list_handed", {"issue": f"iss_a_b_{ord(bad)}", "date": MON_DATE, "runs": [{"run": r0["run"], "van": r0["van"], "leaves": r0["leaves"]}], "entries": [], "text": f"A{bad}B"}, pressed_at="2027-02-08T14:00:01+09:00")
                )
                self.assertEqual(st_b, 400, f"control char {bad!r} not refused: {st_b} {ans_b}")

            st_c, ans_c = _post_press(
                _make_press("seq_a_lf_child", "child_new", {"child": "c_lf", "label": "A\nB", "tell": None, "birth_year": 2020, "preschool": False}, pressed_at="2027-02-08T14:00:02+09:00")
            )
            self.assertEqual(st_c, 400, f"LF not refused in child_new.label: {st_c} {ans_c}")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=5)
            shutil.rmtree(sock_dir, ignore_errors=True)

    def test_02_sequence_b_mine_on_from_date_and_other_weekday(self) -> None:
        svc, set_clock = self._fresh_real()
        try:
            set_clock("2027-02-08T14:00:00+09:00")
            _, a1 = svc.request("pc", "POST", "/api/press", _make_press("b1", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:00:00+09:00"), role="head")
            self.assertEqual(a1["result"], "done", a1)
            _, a2 = svc.request("pc", "POST", "/api/press", _make_press("b2", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h2", "scope": "today"}, was=self._wr("c01", "fetched", None), pressed_at="2027-02-08T14:00:10+09:00"), role="head")
            self.assertEqual(a2["result"], "done", a2)
            _, a3 = svc.request("pc", "POST", "/api/press", _make_press("b3", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h2", "scope": "from_date", "weekdays": ["mon"]}, was=self._wr("c01", "fetched", None), pressed_at="2027-02-08T14:00:20+09:00"), role="head")
            self.assertEqual(a3["result"], "choose", a3)
            _, a4 = svc.request("pc", "POST", "/api/press", _make_press("b4", "choice_set", {"press": "b3", "child": "c01", "aspect": "way_home", "pick": "mine"}, was=a3["conflicts"][0]["current"], pressed_at="2027-02-08T14:00:30+09:00"), role="head")
            self.assertEqual(a4["result"], "done", a4)
            _, next_mon = svc.request("pc", "GET", f"/api/day/{MON_NEXT1}", None, role="head")
            self.assertEqual(_child_map(next_mon)["c01"]["home"], {"mode": "run", "run": "m_h2"}, "sequence B1: next Monday still old van!")

            _, b5 = svc.request("pc", "POST", "/api/press", _make_press("b5", "ride_set", {"children": ["c02"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "from_date", "weekdays": ["wed"]}, was=self._wr("c02", "self", None, "s2", {"kind": "call", "who": "g02"}), pressed_at="2027-02-08T14:01:00+09:00"), role="head")
            self.assertEqual(b5["result"], "choose", b5)
            _, b6 = svc.request("pc", "POST", "/api/press", _make_press("b6", "choice_set", {"press": "b5", "child": "c02", "aspect": "way_home", "pick": "mine"}, was=b5["conflicts"][0]["current"], pressed_at="2027-02-08T14:01:10+09:00"), role="head")
            self.assertEqual(b6["result"], "done", b6)
            _, mon = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
            _, wed = svc.request("pc", "GET", f"/api/day/{WED_DATE}", None, role="head")
            self.assertEqual(_child_map(mon)["c02"]["home"], {"mode": "run", "run": "m_h2"}, "sequence B2: Monday changed by Wednesday press!")
            self.assertEqual(_child_map(wed)["c02"]["home"], {"mode": "fetched", "run": None}, "sequence B2: Wednesday unchanged!")

            _, b7 = svc.request("pc", "POST", "/api/press", _make_press("b7", "receiver_set", {"child": "c03", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "from_date", "weekdays": ["mon", "wed"]}, was={"kind": "not_known"}, pressed_at="2027-02-08T14:02:00+09:00"), role="head")
            self.assertEqual(b7["result"], "choose", b7)
            self.assertEqual(len(b7["conflicts"]), 2, b7)
            _, mon_ch = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
            open_b7 = [c for c in mon_ch["choices"] if c["press"] == "b7"]
            self.assertEqual(len(open_b7), 2, f"sequence B3: expected 2 open choices (mon, wed), got {open_b7}")
            self.assertEqual({c.get("weekday") for c in open_b7}, {"mon", "wed"}, open_b7)
            # Answering Monday settles only Monday; Wednesday stays open and unchanged.
            cf_mon = next(cf for cf in b7["conflicts"] if cf.get("weekday") == "mon")
            cf_wed = next(cf for cf in b7["conflicts"] if cf.get("weekday") == "wed")
            _, b8_m = svc.request("pc", "POST", "/api/press", _make_press("b8_m", "choice_set", {"press": "b7", "child": "c03", "aspect": "receiver", "weekday": "mon", "pick": "mine"}, was=cf_mon["current"], pressed_at="2027-02-08T14:02:10+09:00"), role="head")
            self.assertEqual(b8_m["result"], "done", b8_m)
            _, u_m = svc.request("pc", "GET", "/api/usual/term-2027-1/mon", None, role="head")
            _, u_w = svc.request("pc", "GET", "/api/usual/term-2027-1/wed", None, role="head")
            self.assertEqual(_usual_map(u_m)[("c03", "home")]["receive"], {"kind": "alone"})
            self.assertNotEqual(_usual_map(u_w)[("c03", "home")]["receive"], {"kind": "alone"})
            _, b8_w = svc.request("pc", "POST", "/api/press", _make_press("b8_w", "choice_set", {"press": "b7", "child": "c03", "aspect": "receiver", "weekday": "wed", "pick": "mine"}, was=cf_wed["current"], pressed_at="2027-02-08T14:02:20+09:00"), role="head")
            self.assertEqual(b8_w["result"], "done", b8_w)
            _, u_w2 = svc.request("pc", "GET", "/api/usual/term-2027-1/wed", None, role="head")
            self.assertEqual(_usual_map(u_w2)[("c03", "home")]["receive"], {"kind": "alone"})
        finally:
            svc.close()

    def test_03_sequence_c_slow_clock_choice_and_after_undo(self) -> None:
        svc, set_clock = self._fresh_real()
        try:
            set_clock("2027-02-08T14:10:00+09:00")
            _, c1 = svc.request("pc", "POST", "/api/press", _make_press("c1", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h2", "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:10:00+09:00"), role="head")
            self.assertEqual(c1["result"], "done", c1)
            set_clock("2027-02-08T14:12:00+09:00")
            _, c2 = svc.request("phone", "POST", "/api/press", _make_press("c2", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:08:00+09:00", line=False), role="head")
            self.assertEqual(c2["result"], "choose", c2)
            _, c3 = svc.request("phone", "POST", "/api/press", _make_press("c3", "choice_set", {"press": "c2", "child": "c01", "aspect": "way_home", "pick": "mine"}, was=c2["conflicts"][0]["current"], pressed_at="2027-02-08T14:08:10+09:00"), role="head")
            self.assertEqual(c3["result"], "done", c3)
            _, d = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
            self.assertEqual(_child_map(d)["c01"]["home"], {"mode": "fetched", "run": None}, "sequence C1: slow phone choice lost!")

            set_clock("2027-02-08T14:10:00+09:00")
            _, r1 = svc.request("pc", "POST", "/api/press", _make_press("r1", "ride_set", {"children": ["c02"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h1", "scope": "today"}, was=self._wr("c02", "run", "m_h2", "s2", {"kind": "call", "who": "g02"}), pressed_at="2027-02-08T14:10:00+09:00"), role="head")
            self.assertEqual(r1["result"], "done", r1)
            set_clock("2027-02-08T14:10:05+09:00")
            _, r2 = svc.request("pc", "POST", "/api/press", _make_press("r2", "undo", {"press": "r1"}, pressed_at="2027-02-08T14:10:05+09:00"), role="head")
            self.assertEqual(r2["result"], "done", r2)
            set_clock("2027-02-08T14:10:10+09:00")
            _, r3 = svc.request("phone", "POST", "/api/press", _make_press("r3", "receiver_set", {"child": "c02", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, was={"kind": "call", "who": "g02"}, pressed_at="2027-02-08T14:06:10+09:00"), role="head")
            self.assertEqual(r3["result"], "done", r3)
            _, d2 = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
            self.assertEqual(_rec_in(_child_map(d2)["c02"]["receive"]), {"kind": "alone"}, "sequence C2: slow phone receiver overwritten by older ride undo!")
        finally:
            svc.close()

    def test_04_sequence_d_weekday_confirm_sees_bumped_press(self) -> None:
        svc, set_clock = self._fresh_real()
        try:
            set_clock("2027-02-08T14:10:00+09:00")
            _, p1 = svc.request("pc", "POST", "/api/press", _make_press("d1", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h2", "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:10:00+09:00"), role="head")
            self.assertEqual(p1["result"], "done", p1)
            set_clock("2027-02-08T14:12:00+09:00")
            _, p2 = svc.request("phone", "POST", "/api/press", _make_press("d2", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "today"}, was=self._wr("c01", "run", "m_h2"), pressed_at="2027-02-08T14:08:00+09:00"), role="head")
            self.assertEqual(p2["result"], "done", p2)
            _, p3 = svc.request("phone", "POST", "/api/press", _make_press("d3", "weekday_confirm", {"period": "term-2027-1", "weekday": "mon", "ways": ["home"], "first_day": MON_DATE, "moves": [], "preview": True, "digest": None}, pressed_at="2027-02-08T14:08:05+09:00"), role="head")
            self.assertEqual(p3["result"], "done", p3)
            item = next(it for it in p3["preview"]["items"] if it["child"] == "c01" and it["way"] == "home")
            self.assertEqual(item["today"]["mode"], "fetched", f"sequence D: bumped press hidden in preview: {item}")
        finally:
            svc.close()

    # ---- Reviewer sequences 2a and 2b (exact, on BOTH services) ----

    def test_04b_sequence_2a_old_mine_strip_and_run_over(self) -> None:
        for name, svc, set_clock, closable in self._both_services():
            with self.subTest(service=name):
                try:
                    # Part 1: PC sets m_h2, offline phone's "fetched" becomes a choice showing m_h2.
                    set_clock("2027-02-08T14:00:00+09:00")
                    _, pc1 = svc.request("pc", "POST", "/api/press", _make_press("s2a_pc1", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h2", "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:00:00+09:00"), role="head")
                    self.assertEqual(pc1["result"], "done", pc1)

                    set_clock("2027-02-08T14:02:00+09:00")
                    _, ph1 = svc.request("phone", "POST", "/api/press", _make_press("s2a_ph1", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:01:00+09:00", line=False), role="head")
                    self.assertEqual(ph1["result"], "choose", ph1)
                    self.assertEqual(ph1["conflicts"][0]["current"], {"mode": "run", "run": "m_h2"})

                    # At 14:10 PC puts c01 back on m_h1.
                    set_clock("2027-02-08T14:10:00+09:00")
                    _, pc2 = svc.request("pc", "POST", "/api/press", _make_press("s2a_pc2", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h1", "scope": "today"}, was=self._wr("c01", "run", "m_h2"), pressed_at="2027-02-08T14:10:00+09:00"), role="head")
                    self.assertEqual(pc2["result"], "done", pc2)

                    # Strip MUST offer m_h1 as "now", NOT stale m_h2.
                    _, d_mid = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    ch_mid = next(c for c in d_mid["choices"] if c["press"] == "s2a_ph1")
                    self.assertEqual(ch_mid["current"], {"mode": "run", "run": "m_h1"}, f"{name}: strip still offered stale m_h2!")

                    # At 14:20 phone reconnects and sends its choice_set(mine) carrying stale m_h2.
                    set_clock("2027-02-08T14:20:00+09:00")
                    _, cs1 = svc.request("phone", "POST", "/api/press", _make_press("s2a_cs1", "choice_set", {"press": "s2a_ph1", "child": "c01", "aspect": "way_home", "pick": "mine"}, was={"mode": "run", "run": "m_h2"}, pressed_at="2027-02-08T14:05:00+09:00", line=False), role="head")
                    self.assertEqual(cs1["result"], "choose", f"{name}: old mine beat newer decision: {cs1}")
                    self.assertEqual(cs1["conflicts"][0]["current"], {"mode": "run", "run": "m_h1"}, cs1)

                    _, d_after = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertEqual(_child_map(d_after)["c01"]["home"], {"mode": "run", "run": "m_h1"}, f"{name}: m_h1 lost!")
                    self.assertFalse(any(c["press"] == "s2a_ph1" for c in d_after["choices"]), f"{name}: old choice stayed open!")
                    new_chs = [c for c in d_after["choices"] if c["press"] == "s2a_cs1"]
                    self.assertEqual(len(new_chs), 1, f"{name}: expected 1 new open choice, got {new_chs}")
                    self.assertEqual(new_chs[0]["current"], {"mode": "run", "run": "m_h1"})

                    # Answering the re-asked choice with the real current m_h1 succeeds.
                    _, cs2 = svc.request("phone", "POST", "/api/press", _make_press("s2a_cs2", "choice_set", {"press": "s2a_cs1", "child": "c01", "aspect": "way_home", "pick": "mine"}, was={"mode": "run", "run": "m_h1"}, pressed_at="2027-02-08T14:20:05+09:00", line=True), role="head")
                    self.assertEqual(cs2["result"], "done", cs2)
                    _, d_final = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertEqual(_child_map(d_final)["c01"]["home"], {"mode": "fetched", "run": None})
                    self.assertFalse(any(c["press"] == "s2a_cs1" for c in d_final["choices"]))

                    # Part 2: "mine" refuses a run that is over (m_in1 ended at 13:20).
                    _, ro_pc = svc.request("pc", "POST", "/api/press", _make_press("s2a_ro_pc", "ride_set", {"children": ["c02"], "date": MON_DATE, "way": "in", "mode": "self", "run": None, "scope": "today"}, was=self._wr("c02", "run", "m_in2", "s2", {"kind": "call", "who": "g02"}), pressed_at="2027-02-08T14:20:10+09:00"), role="head")
                    self.assertEqual(ro_pc["result"], "done", ro_pc)
                    _, ro_ph = svc.request("phone", "POST", "/api/press", _make_press("s2a_ro_ph", "ride_set", {"children": ["c02"], "date": MON_DATE, "way": "in", "mode": "run", "run": "m_in1", "scope": "today"}, was=self._wr("c02", "run", "m_in2", "s2", {"kind": "call", "who": "g02"}), pressed_at="2027-02-08T13:05:00+09:00", line=False), role="head")
                    self.assertEqual(ro_ph["result"], "choose", ro_ph)
                    _, ro_cs = svc.request("phone", "POST", "/api/press", _make_press("s2a_ro_cs", "choice_set", {"press": "s2a_ro_ph", "child": "c02", "aspect": "way_in", "pick": "mine"}, was={"mode": "self", "run": None}, pressed_at="2027-02-08T14:20:15+09:00", line=True), role="head")
                    self.assertEqual((ro_cs["result"], ro_cs.get("code")), ("refused", "run_over"), f"{name}: mine accepted run_over: {ro_cs}")
                finally:
                    if closable:
                        svc.close()

    def test_04c_sequence_2b_old_ride_with_receiver_meets_newer_receiver(self) -> None:
        for name, svc, set_clock, closable in self._both_services():
            with self.subTest(service=name):
                try:
                    # Offline at 14:00 phone says "fetched" carrying mother (g01), then back on m_h1 at 14:01.
                    # At 14:05 PC sets receiver to "alone".
                    set_clock("2027-02-08T14:05:00+09:00")
                    _, pc1 = svc.request("pc", "POST", "/api/press", _make_press("s2b_pc1", "receiver_set", {"child": "c01", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, was={"kind": "call", "who": "g01"}, pressed_at="2027-02-08T14:05:00+09:00"), role="head")
                    self.assertEqual(pc1["result"], "done", pc1)

                    set_clock("2027-02-08T14:10:00+09:00")
                    _, ph1 = svc.request("phone", "POST", "/api/press", _make_press("s2b_ph1", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "receive": {"kind": "call", "who": "g01"}, "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:00:00+09:00", line=False), role="head")
                    self.assertEqual(ph1["result"], "choose", f"{name}: ride carrying old receiver beat newer alone: {ph1}")
                    self.assertEqual(ph1["conflicts"][0]["current"].get("receive"), {"kind": "alone"}, ph1)

                    _, ph2 = svc.request("phone", "POST", "/api/press", _make_press("s2b_ph2", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h1", "scope": "today"}, was=self._wr("c01", "fetched", None), pressed_at="2027-02-08T14:01:00+09:00", line=False), role="head")
                    self.assertEqual(ph2["result"], "done", ph2)

                    _, d = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertEqual(_rec_in(_child_map(d)["c01"]["receive"]), {"kind": "alone"}, f"{name}: driver would call mother instead of alone!")
                    self.assertEqual(_child_map(d)["c01"]["home"], {"mode": "run", "run": "m_h1"})
                finally:
                    if closable:
                        svc.close()

    # ---- Fourth look section 2a, 2b, and Rule 3 (exact, on BOTH services) ----

    def test_04d_fourth_look_2a_undo_and_receiver_both_services(self) -> None:
        for online in (True, False):
            for name, svc, set_clock, closable in self._both_services():
                with self.subTest(service=name, online=online):
                    try:
                        # 2a: phone says fetched with mother (g01); PC sets alone; phone presses undo.
                        set_clock("2027-02-08T14:00:00+09:00")
                        _, ph1 = svc.request("phone", "POST", "/api/press", _make_press(f"f2a_ph1_{online}", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "receive": {"kind": "call", "who": "g01"}, "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:00:00+09:00"), role="head")
                        self.assertEqual(ph1["result"], "done", ph1)
                        set_clock("2027-02-08T14:01:00+09:00")
                        _, pc1 = svc.request("pc", "POST", "/api/press", _make_press(f"f2a_pc1_{online}", "receiver_set", {"child": "c01", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, was={"kind": "call", "who": "g01"}, pressed_at="2027-02-08T14:01:00+09:00"), role="head")
                        self.assertEqual(pc1["result"], "done", pc1)
                        set_clock("2027-02-08T14:02:00+09:00")
                        _, u1 = svc.request("phone", "POST", "/api/press", _make_press(f"f2a_u1_{online}", "undo", {"press": f"f2a_ph1_{online}"}, pressed_at="2027-02-08T14:02:00+09:00", line=online), role="head")
                        self.assertNotEqual(u1["result"], "done", f"{name} online={online}: undo overwrote newer alone! {u1}")
                        _, d1 = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                        self.assertEqual(_rec_in(_child_map(d1)["c01"]["receive"]), {"kind": "alone"}, f"{name} online={online}: alone was lost!")
                        if not online:
                            self.assertEqual(u1["result"], "choose", u1)
                            cf = u1["conflicts"][0]
                            self.assertEqual(cf["mine"], {"mode": "run", "run": "m_h1", "receive": {"kind": "call", "who": "g01"}}, cf)
                            self.assertEqual(cf["current"], {"mode": "fetched", "run": None, "receive": {"kind": "alone"}}, cf)
                            # Picking "current" changes nothing.
                            _, cs = svc.request("phone", "POST", "/api/press", _make_press(f"f2a_cs_{online}", "choice_set", {"press": f"f2a_u1_{online}", "child": "c01", "aspect": "way_home", "pick": "current"}, was=cf["current"], pressed_at="2027-02-08T14:02:10+09:00"), role="head")
                            self.assertEqual(cs["result"], "done", cs)
                            _, d1b = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                            self.assertEqual(_rec_in(_child_map(d1b)["c01"]["receive"]), {"kind": "alone"})
                            self.assertEqual(_child_map(d1b)["c01"]["home"], {"mode": "fetched", "run": None})

                        # Reverse: phone sets receiver_set(alone); PC sends ride_set carrying g06; phone presses undo.
                        set_clock("2027-02-08T14:03:00+09:00")
                        _, ph2 = svc.request("phone", "POST", "/api/press", _make_press(f"f2ar_ph2_{online}", "receiver_set", {"child": "c02", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "today"}, was={"kind": "call", "who": "g02"}, pressed_at="2027-02-08T14:03:00+09:00"), role="head")
                        self.assertEqual(ph2["result"], "done", ph2)
                        set_clock("2027-02-08T14:04:00+09:00")
                        _, pc2 = svc.request("pc", "POST", "/api/press", _make_press(f"f2ar_pc2_{online}", "ride_set", {"children": ["c02"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "receive": {"kind": "call", "who": "g06"}, "scope": "today"}, was=self._wr("c02", "run", "m_h2", "s2", {"kind": "alone"}), pressed_at="2027-02-08T14:04:00+09:00"), role="head")
                        self.assertEqual(pc2["result"], "done", pc2)
                        set_clock("2027-02-08T14:05:00+09:00")
                        _, u2 = svc.request("phone", "POST", "/api/press", _make_press(f"f2ar_u2_{online}", "undo", {"press": f"f2ar_ph2_{online}"}, pressed_at="2027-02-08T14:05:00+09:00", line=online), role="head")
                        self.assertNotEqual(u2["result"], "done", f"{name} online={online}: receiver undo overwrote newer ride receiver! {u2}")
                        _, d2 = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                        self.assertEqual(_rec_in(_child_map(d2)["c02"]["receive"]), {"kind": "call", "who": "g06"})
                        if not online:
                            self.assertEqual(u2["result"], "choose", u2)
                            self.assertEqual(u2["conflicts"][0]["mine"], {"kind": "call", "who": "g02"})
                            self.assertEqual(u2["conflicts"][0]["current"], {"kind": "call", "who": "g06"})

                        # Reverse for stop: phone sets stop_set(s2); PC sends ride_set carrying s3; phone presses undo.
                        set_clock("2027-02-08T14:06:00+09:00")
                        _, ph3 = svc.request("phone", "POST", "/api/press", _make_press(f"f2as_ph3_{online}", "stop_set", {"child": "c03", "date": MON_DATE, "way": "home", "stop": "s2", "scope": "today"}, was="s3", pressed_at="2027-02-08T14:06:00+09:00"), role="head")
                        self.assertEqual(ph3["result"], "done", ph3)
                        set_clock("2027-02-08T14:07:00+09:00")
                        _, pc3 = svc.request("pc", "POST", "/api/press", _make_press(f"f2as_pc3_{online}", "ride_set", {"children": ["c03"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "stop": "s3", "scope": "today"}, was=self._wr("c03", "run", "m_h1", "s2", {"kind": "call", "who": "g03"}), pressed_at="2027-02-08T14:07:00+09:00"), role="head")
                        self.assertEqual(pc3["result"], "done", pc3)
                        set_clock("2027-02-08T14:08:00+09:00")
                        _, u3 = svc.request("phone", "POST", "/api/press", _make_press(f"f2as_u3_{online}", "undo", {"press": f"f2as_ph3_{online}"}, pressed_at="2027-02-08T14:08:00+09:00", line=online), role="head")
                        self.assertNotEqual(u3["result"], "done", f"{name} online={online}: stop undo overwrote newer ride stop! {u3}")
                        _, d3 = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                        self.assertEqual(_child_map(d3)["c03"]["stop"]["id"], "s3")
                    finally:
                        if closable:
                            svc.close()

    def test_04e_fourth_look_2b_from_date_per_weekday_both_services(self) -> None:
        for name, svc, set_clock, closable in self._both_services():
            with self.subTest(service=name):
                try:
                    set_clock("2027-02-08T14:00:00+09:00")
                    # PC changes Monday and Wednesday usual rides for c01; Tuesday and Thursday remain m/t/w/r_h1.
                    _, pc_m = svc.request("pc", "POST", "/api/press", _make_press("f2b_pcm", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "run", "run": "m_h2", "scope": "from_date", "weekdays": ["mon"]}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:00:00+09:00"), role="head")
                    self.assertEqual(pc_m["result"], "done", pc_m)
                    _, pc_w = svc.request("pc", "POST", "/api/press", _make_press("f2b_pcw", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": ["wed"]}, was=self._wr("c01", "run", "w_h1"), pressed_at="2027-02-08T14:00:05+09:00"), role="head")
                    self.assertEqual(pc_w["result"], "done", pc_w)

                    # Phone sends from_date over mon, tue, wed, thu with stale was (h1).
                    _, ph = svc.request("phone", "POST", "/api/press", _make_press("f2b_ph", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "from_date", "weekdays": ["mon", "tue", "wed", "thu"]}, was=self._wr("c01", "run", "t_h1"), pressed_at="2027-02-08T14:00:10+09:00", line=False), role="head")
                    # At least mon, wed (and tue/thu if run id differed) conflict; check mon and wed specifically.
                    self.assertEqual(ph["result"], "choose", ph)
                    by_wd = {cf.get("weekday"): cf for cf in ph["conflicts"]}
                    self.assertIn("mon", by_wd, ph)
                    self.assertIn("wed", by_wd, ph)
                    self.assertEqual(by_wd["mon"]["current"], {"mode": "run", "run": "m_h2"})
                    self.assertEqual(by_wd["wed"]["current"], {"mode": "self", "run": None})

                    _, d_ch = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    open_ph = [c for c in d_ch["choices"] if c["press"] == "f2b_ph"]
                    self.assertEqual(len(open_ph), len(ph["conflicts"]), f"{name}: expected 1 open choice per conflict: {open_ph}")
                    self.assertEqual({c.get("weekday") for c in open_ph}, set(by_wd.keys()))

                    # Answer mon with "mine" -> ONLY mon changes, wed stays self and stays open!
                    _, cs_m = svc.request("phone", "POST", "/api/press", _make_press("f2b_csm", "choice_set", {"press": "f2b_ph", "child": "c01", "aspect": "way_home", "weekday": "mon", "pick": "mine"}, was={"mode": "run", "run": "m_h2"}, pressed_at="2027-02-08T14:00:20+09:00"), role="head")
                    self.assertEqual(cs_m["result"], "done", cs_m)
                    _, um = svc.request("pc", "GET", "/api/usual/term-2027-1/mon", None, role="head")
                    _, uw = svc.request("pc", "GET", "/api/usual/term-2027-1/wed", None, role="head")
                    self.assertEqual(_usual_map(um)[("c01", "home")]["mode"], "fetched")
                    self.assertEqual(_usual_map(uw)[("c01", "home")]["mode"], "self", f"{name}: Wednesday overwritten unseen!")

                    _, d_mid = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertTrue(any(c["press"] == "f2b_ph" and c.get("weekday") == "wed" for c in d_mid["choices"]), f"{name}: wed choice was closed!")

                    # Answer wed with "current" -> wed stays self and closes.
                    _, cs_w = svc.request("phone", "POST", "/api/press", _make_press("f2b_csw", "choice_set", {"press": "f2b_ph", "child": "c01", "aspect": "way_home", "weekday": "wed", "pick": "current"}, was={"mode": "self", "run": None}, pressed_at="2027-02-08T14:00:30+09:00"), role="head")
                    self.assertEqual(cs_w["result"], "done", cs_w)
                    _, uw2 = svc.request("pc", "GET", "/api/usual/term-2027-1/wed", None, role="head")
                    self.assertEqual(_usual_map(uw2)[("c01", "home")]["mode"], "self")

                    # Same check for receiver_set over mon and wed (mon conflicts, tue succeeds, wed conflicts).
                    _, pc_rm = svc.request("pc", "POST", "/api/press", _make_press("f2b_rm", "receiver_set", {"child": "c02", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "from_date", "weekdays": ["mon"]}, was={"kind": "call", "who": "g02"}, pressed_at="2027-02-08T14:01:00+09:00"), role="head")
                    _, pc_rw = svc.request("pc", "POST", "/api/press", _make_press("f2b_rw", "receiver_set", {"child": "c02", "date": MON_DATE, "way": "home", "receive": {"kind": "not_known"}, "scope": "from_date", "weekdays": ["wed"]}, was={"kind": "call", "who": "g02"}, pressed_at="2027-02-08T14:01:05+09:00"), role="head")
                    self.assertEqual(pc_rm["result"], "done")
                    self.assertEqual(pc_rw["result"], "done")
                    _, ph_r = svc.request("phone", "POST", "/api/press", _make_press("f2b_phr", "receiver_set", {"child": "c02", "date": MON_DATE, "way": "home", "receive": {"kind": "call", "who": "g06"}, "scope": "from_date", "weekdays": ["mon", "tue", "wed"]}, was={"kind": "call", "who": "g02"}, pressed_at="2027-02-08T14:01:10+09:00"), role="head")
                    self.assertEqual(ph_r["result"], "choose", ph_r)
                    self.assertEqual({cf.get("weekday") for cf in ph_r["conflicts"]}, {"mon", "wed"})
                    _, ut_r = svc.request("pc", "GET", "/api/usual/term-2027-1/tue", None, role="head")
                    self.assertEqual(_usual_map(ut_r)[("c02", "home")]["receive"], {"kind": "call", "who": "g06"}, f"{name}: non-conflicting tue not applied!")

                    # Same check for stop_set over mon, tue, wed (mon and wed conflict, tue succeeds).
                    _, pc_sm = svc.request("pc", "POST", "/api/press", _make_press("f2b_sm", "stop_set", {"child": "c03", "date": MON_DATE, "way": "home", "stop": "s2", "scope": "from_date", "weekdays": ["mon"]}, was="s3", pressed_at="2027-02-08T14:02:00+09:00"), role="head")
                    _, pc_sw = svc.request("pc", "POST", "/api/press", _make_press("f2b_sw", "stop_set", {"child": "c03", "date": MON_DATE, "way": "home", "stop": "s1", "scope": "from_date", "weekdays": ["wed"]}, was="s3", pressed_at="2027-02-08T14:02:05+09:00"), role="head")
                    self.assertEqual(pc_sm["result"], "done")
                    self.assertEqual(pc_sw["result"], "done")
                    _, ph_s = svc.request("phone", "POST", "/api/press", _make_press("f2b_phs", "stop_set", {"child": "c03", "date": MON_DATE, "way": "home", "stop": None, "scope": "from_date", "weekdays": ["mon", "tue", "wed"]}, was="s3", pressed_at="2027-02-08T14:02:10+09:00"), role="head")
                    self.assertEqual(ph_s["result"], "choose", ph_s)
                    self.assertEqual({cf.get("weekday") for cf in ph_s["conflicts"]}, {"mon", "wed"})
                    _, ut_s = svc.request("pc", "GET", "/api/usual/term-2027-1/tue", None, role="head")
                    self.assertIsNone(_usual_map(ut_s)[("c03", "home")]["stop"])
                finally:
                    if closable:
                        svc.close()

    def test_04f_closed_day_cancelled_run_choice_both_services(self) -> None:
        for name, svc, set_clock, closable in self._both_services():
            with self.subTest(service=name):
                try:
                    set_clock("2027-02-08T14:00:00+09:00")
                    # Cancel m_h1 on MON_DATE, then offline phone conflicts on c01 (whose ride was m_h1).
                    _, cr = svc.request("pc", "POST", "/api/press", _make_press("f3_cancel", "run_set", {"run": "m_h1", "kind": "cancelled", "date": MON_DATE, "van": "v3", "way": "home", "leaves": "14:15", "ends": "14:30"}, pressed_at="2027-02-08T14:00:00+09:00"), role="head")
                    self.assertEqual(cr["result"], "done", cr)
                    _, ph = svc.request("phone", "POST", "/api/press", _make_press("f3_ph", "ride_set", {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "today"}, was=self._wr("c01", "run", "m_h1"), pressed_at="2027-02-08T14:00:05+09:00", line=False), role="head")
                    self.assertEqual(ph["result"], "choose", ph)
                    # Close the day.
                    _, cl = svc.request("pc", "POST", "/api/press", _make_press("f3_close", "day_closed", {"date": MON_DATE, "state": "closed"}, pressed_at="2027-02-08T14:00:10+09:00"), role="head")
                    self.assertEqual(cl["result"], "done", cl)
                    # What the closed day shows as "current" MUST match what choice_set sees (never loop forever!).
                    _, d_closed = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    ch = next(c for c in d_closed["choices"] if c["press"] == "f3_ph")
                    self.assertEqual(ch["current"], {"mode": "none", "run": None}, f"{name}: closed day strip disagreed with cancelled run!")
                    # Picking "mine" refuses not_found (closed day, no van leaves) instead of re-asking forever.
                    _, cs_m = svc.request("pc", "POST", "/api/press", _make_press("f3_csm", "choice_set", {"press": "f3_ph", "child": "c01", "aspect": "way_home", "pick": "mine"}, was=ch["current"], pressed_at="2027-02-08T14:00:20+09:00"), role="head")
                    self.assertEqual((cs_m["result"], cs_m.get("code")), ("refused", "not_found"), f"{name}: choice on closed day looped or accepted! strip={ch['current']}, ans={cs_m}")
                    # Picking "current" closes the choice cleanly!
                    _, cs_c = svc.request("pc", "POST", "/api/press", _make_press("f3_csc", "choice_set", {"press": "f3_ph", "child": "c01", "aspect": "way_home", "pick": "current"}, was=ch["current"], pressed_at="2027-02-08T14:00:25+09:00"), role="head")
                    self.assertEqual(cs_c["result"], "done", f"{name}: choice(current) on closed day did not settle! strip={ch['current']}, ans={cs_c}")
                    _, d_after = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertFalse(any(c["press"] == "f3_ph" for c in d_after["choices"]))
                finally:
                    if closable:
                        svc.close()

    # ---- H46 #3 & #4: ambiguous choice_set refusal & chained undos on both services ----

    def test_04g_ambiguous_choice_set_without_weekday_both_services(self) -> None:
        for name, make_env, closable in (
            ("fake", self._fresh_fake, False),
            ("real", self._fresh_real, True),
        ):
            with self.subTest(service=name):
                svc, set_clock = make_env()
                try:
                    set_clock("2027-02-08T14:00:00+09:00")
                    _, d0 = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    _, u0 = svc.request("pc", "GET", f"/api/usual/{MON_DATE}", None, role="head")
                    # Phone goes offline and sets from_date self for mon & wed while PC sets fetched on both.
                    _, pc_m = svc.request("pc", "POST", "/api/press", _make_press(
                        "amb_pcm", "ride_set",
                        {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "from_date", "weekdays": ["mon"]},
                        was=self._wr("c01", "run", "m_h1"),
                        pressed_at="2027-02-08T14:00:10+09:00",
                    ), role="head")
                    self.assertEqual(pc_m["result"], "done", pc_m)
                    _, pc_w = svc.request("pc", "POST", "/api/press", _make_press(
                        "amb_pcw", "ride_set",
                        {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "fetched", "run": None, "scope": "from_date", "weekdays": ["wed"]},
                        was=self._wr("c01", "run", "w_h1"),
                        pressed_at="2027-02-08T14:00:12+09:00",
                    ), role="head")
                    self.assertEqual(pc_w["result"], "done", pc_w)
                    _, ph1 = svc.request("phone", "POST", "/api/press", _make_press(
                        "amb_ph", "ride_set",
                        {"children": ["c01"], "date": MON_DATE, "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": ["mon", "wed"]},
                        was=self._wr("c01", "run", "m_h1"),
                        pressed_at="2027-02-08T14:00:05+09:00", line=False,
                    ), role="head")
                    self.assertEqual(ph1["result"], "choose", ph1)
                    self.assertEqual(len(ph1["conflicts"]), 2, ph1)

                    _, before_u = svc.request("pc", "GET", "/api/usual/term-2027-1/mon", None, role="head")
                    _, before_d = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    # Answering without weekday while 2 open questions match MUST be refused weekday_needed.
                    _, amb_ans = svc.request("phone", "POST", "/api/press", _make_press(
                        "amb_cs", "choice_set",
                        {"press": "amb_ph", "child": "c01", "aspect": "way_home", "pick": "mine"},
                        was={"mode": "fetched", "run": None},
                        pressed_at="2027-02-08T14:00:20+09:00",
                    ), role="head")
                    self.assertEqual((amb_ans["result"], amb_ans.get("code")), ("refused", "weekday_needed"), amb_ans)
                    _, after_u = svc.request("pc", "GET", "/api/usual/term-2027-1/mon", None, role="head")
                    _, after_d = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertEqual(_usual_map(after_u), _usual_map(before_u))
                    self.assertEqual(len([c for c in after_d["choices"] if c["press"] == "amb_ph"]), 2)

                    # Answer mon WITH weekday -> succeeds, only mon changes, wed stays open!
                    _, cs_m = svc.request("phone", "POST", "/api/press", _make_press(
                        "amb_csm", "choice_set",
                        {"press": "amb_ph", "child": "c01", "aspect": "way_home", "weekday": "mon", "pick": "mine"},
                        was={"mode": "fetched", "run": None},
                        pressed_at="2027-02-08T14:00:30+09:00",
                    ), role="head")
                    self.assertEqual(cs_m["result"], "done", cs_m)

                    # Now ONLY wed is open -> answering WITHOUT weekday still works as before!
                    _, cs_w = svc.request("phone", "POST", "/api/press", _make_press(
                        "amb_csw", "choice_set",
                        {"press": "amb_ph", "child": "c01", "aspect": "way_home", "pick": "current"},
                        was={"mode": "fetched", "run": None},
                        pressed_at="2027-02-08T14:00:40+09:00",
                    ), role="head")
                    self.assertEqual(cs_w["result"], "done", cs_w)
                    _, final_d = svc.request("pc", "GET", f"/api/day/{MON_DATE}", None, role="head")
                    self.assertFalse(any(c["press"] == "amb_ph" for c in final_d["choices"]))
                finally:
                    if closable:
                        svc.close()

    def test_04h_chained_undos_on_one_device_both_services(self) -> None:
        for name, make_env, closable in (
            ("fake", self._fresh_fake, False),
            ("real", self._fresh_real, True),
        ):
            for scope in ("today", "from_date"):
                with self.subTest(service=name, scope=scope):
                    svc, set_clock = make_env()
                    try:
                        set_clock("2027-02-08T14:00:00+09:00")
                        _, d0 = svc.request("phone", "GET", f"/api/day/{MON_DATE}", None, role="head")
                        _, u0 = svc.request("phone", "GET", "/api/usual/term-2027-1/mon", None, role="head")
                        c0_before = _child_map(d0)["c01"]
                        u0_before = _usual_map(u0)[("c01", "home")]

                        # 1. Ride (with receive) -> receiver -> undo(receiver) -> undo(ride) on one device.
                        if scope == "today":
                            was_r1 = [_was_ride_from_child("c01", c0_before, "home")]
                            inp_r1 = {
                                "children": ["c01"], "date": MON_DATE, "way": "home",
                                "mode": "self", "run": None, "scope": "today",
                                "receive": {"kind": "call", "who": "g01"},
                            }
                            inp_rv1 = {"child": "c01", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "today"}
                            was_rv1 = {"kind": "call", "who": "g01"}
                        else:
                            was_r1 = [{"child": "c01", "mode": u0_before["mode"], "run": u0_before["run"], "stop": u0_before["stop"], "receive": _rec_in(u0_before["receive"])}]
                            inp_r1 = {
                                "children": ["c01"], "date": MON_DATE, "way": "home",
                                "mode": "self", "run": None, "scope": "from_date", "weekdays": ["mon"],
                                "receive": {"kind": "call", "who": "g01"},
                            }
                            inp_rv1 = {"child": "c01", "date": MON_DATE, "way": "home", "receive": {"kind": "alone"}, "scope": "from_date", "weekdays": ["mon"]}
                            was_rv1 = {"kind": "call", "who": "g01"}

                        _, p1 = svc.request("phone", "POST", "/api/press", _make_press("cu1", "ride_set", inp_r1, was=was_r1, pressed_at="2027-02-08T14:00:05+09:00"), role="head")
                        self.assertEqual(p1["result"], "done", p1)
                        _, p2 = svc.request("phone", "POST", "/api/press", _make_press("cu2", "receiver_set", inp_rv1, was=was_rv1, pressed_at="2027-02-08T14:00:10+09:00"), role="head")
                        self.assertEqual(p2["result"], "done", p2)
                        _, u2 = svc.request("phone", "POST", "/api/press", _make_press("cu_u2", "undo", {"press": "cu2"}, pressed_at="2027-02-08T14:00:15+09:00"), role="head")
                        self.assertEqual(u2["result"], "done", u2)
                        _, u1 = svc.request("phone", "POST", "/api/press", _make_press("cu_u1", "undo", {"press": "cu1"}, pressed_at="2027-02-08T14:00:20+09:00"), role="head")
                        self.assertEqual(u1["result"], "done", u1)

                        if scope == "today":
                            _, d_after = svc.request("phone", "GET", f"/api/day/{MON_DATE}", None, role="head")
                            c_after = _child_map(d_after)["c01"]
                            self.assertEqual(c_after["home"], c0_before["home"])
                            self.assertEqual(_rec_in(c_after["receive"]), _rec_in(c0_before["receive"]))
                        else:
                            _, u_after = svc.request("phone", "GET", "/api/usual/term-2027-1/mon", None, role="head")
                            ur_after = _usual_map(u_after)[("c01", "home")]
                            self.assertEqual((ur_after["mode"], ur_after["run"]), (u0_before["mode"], u0_before["run"]))
                            self.assertEqual(_rec_in(ur_after["receive"]), _rec_in(u0_before["receive"]))

                        # 2. Another device writes receiver in between -> undo of p1 MUST be refused changed_since.
                        _, p1b = svc.request("phone", "POST", "/api/press", _make_press("cub1", "ride_set", inp_r1, was=was_r1, pressed_at="2027-02-08T14:01:00+09:00"), role="head")
                        self.assertEqual(p1b["result"], "done", p1b)
                        _, pc_rv = svc.request("pc", "POST", "/api/press", _make_press("cub_pc", "receiver_set", inp_rv1, was=was_rv1, pressed_at="2027-02-08T14:01:05+09:00"), role="head")
                        self.assertEqual(pc_rv["result"], "done", pc_rv)
                        _, u_ref = svc.request("phone", "POST", "/api/press", _make_press("cub_u1", "undo", {"press": "cub1"}, pressed_at="2027-02-08T14:01:10+09:00"), role="head")
                        self.assertEqual((u_ref["result"], u_ref.get("code")), ("refused", "changed_since"), u_ref)
                    finally:
                        if closable:
                            svc.close()

    # ---- Rule 4: deletion shut ----

    def test_05_deletion_shut_both_services(self) -> None:
        svc, set_clock = self._fresh_real()
        try:
            set_clock("2027-02-08T14:00:00+09:00")
            st, ans = svc.request("pc", "POST", "/api/press", _make_press("del1", "child_delete", {"child": "c01"}, pressed_at="2027-02-08T14:00:00+09:00"), role="keeper")
            self.assertEqual(st, 200)
            self.assertEqual(ans["result"], "refused", ans)
            self.assertEqual(ans["code"], "not_open", ans)

            # word-delete CLI answers not_open in one line instead of a traceback.
            env = dict(os.environ)
            env["DATABASE_URL"] = self.admin_dsn
            env["STUDIO_MUST_NOT_UNDO"] = str(self.mnu)
            proc = subprocess.run(
                [sys.executable, "-m", "studio", "app", "word-delete", "c01"],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr + proc.stdout, (proc.stdout, proc.stderr))
            lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, (proc.stdout, proc.stderr))
            self.assertEqual(json.loads(lines[0]).get("code"), "not_open", lines[0])

            # restore-begins skips delete lines in the outside list when deletion_open is false.
            from studio.app_host import host_restore_begins
            from studio.undo_list import append_must_not_undo
            append_must_not_undo(self.mnu, {"kind": "delete", "child": "c01", "at": "2027-02-08T14:00:00+09:00"})
            host_restore_begins(self.admin_dsn, must_not_undo_path=self.mnu)
            with db.connect(self.admin_dsn) as conn:
                del_at = conn.one("SELECT deleted_at FROM app.child WHERE id = 'c01'")[0]
            self.assertIsNone(del_at, "host_restore_begins carried out delete line while deletion_open is false!")
        finally:
            svc.close()

        fsvc, _ = self._fresh_fake()
        fst, fans = fsvc.request("pc", "POST", "/api/press", _make_press("del1", "child_delete", {"child": "c01"}, pressed_at="2027-02-08T14:00:00+09:00"), role="keeper")
        self.assertEqual(fst, 200)
        self.assertEqual(fans["result"], "refused", fans)
        self.assertEqual(fans["code"], "not_open", fans)
        hst, hans = fsvc.host({"kind": "word", "action": "child_delete", "target": "c01"})
        self.assertEqual(hans.get("code"), "not_open", (hst, hans))

    # ---- Randomized black-box suites ----

    def test_06_random_fake_3000_sequences(self) -> None:
        total = self.fake_sequences
        print(f"[said_done] fake {total}x25 seed={self.seed}", flush=True)
        workers = min(8, os.cpu_count() or 1)
        chunk = (total + workers - 1) // workers
        tasks = [(self.seed, i, min(i + chunk, total), 25) for i in range(0, total, chunk)]
        merged: dict[str, int] = {}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for part in pool.map(_fake_chunk_worker, tasks):
                for k, v in part.items():
                    merged[k] = merged.get(k, 0) + v
        print(f"[said_done] fake counts={merged}", flush=True)

    def test_07_random_real_150_sequences(self) -> None:
        total = self.real_sequences
        print(f"[said_done] real {total}x25 seed={self.seed}", flush=True)
        prev_svc: StoreService | None = None

        def _mk() -> tuple[StoreService, Any]:
            nonlocal prev_svc
            if prev_svc is not None:
                prev_svc.close()
            svc, set_clock = self._fresh_real()
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
            prev_svc = svc
            return svc, set_clock

        try:
            counts = _run_random_sequences(num_sequences=total, steps_per_seq=25, seed=self.seed, make_env=_mk)
            print(f"[said_done] real counts={counts}", flush=True)
        finally:
            if prev_svc is not None:
                prev_svc.close()


if __name__ == "__main__":
    unittest.main()
