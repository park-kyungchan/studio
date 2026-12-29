"""Pure functions for the Studio van schedule rules (no mutable state).

Implements day lists, driver-has state, late-window list comparison, run needs,
attention warnings, ready lists, weekday confirmation previews, enrolment
previews, and rule proposals directly from the design specification.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

CONTRACT_VERSION = 2
KST = timezone(timedelta(hours=9))
WEEKDAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SHUT_ACTIONS: frozenset[str] = frozenset({
    "period_open", "period_close", "period_again",
    "enrolment_set", "enrolment_end",
    "person_set", "short_name_set",
    "stop", "go_on",
    "device_ok", "device_off",
    "child_delete",
})
HOST_PRESS_ACTIONS: frozenset[str] = frozenset({
    "enrolment_set", "enrolment_end",
    "period_open", "period_close", "period_again",
    "person_set",
})
CONFIRM_PART_ORDER: tuple[str, ...] = (
    "only_today",
    "not_known",
    "new_from_corrections",
    "rest",
)


def parse_ts(value: str) -> datetime:
    """Parse an RFC 3339 timestamp string into a timezone-aware datetime."""
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt


def format_ts(dt: datetime) -> str:
    """Format a datetime as an RFC 3339 timestamp in Korean time (+09:00)."""
    return dt.astimezone(KST).replace(microsecond=0).isoformat()


def has_control_char(obj: Any, *, allow_lf: bool = False) -> bool:
    """Return True if any string key or value contains U+0000..U+001F or U+007F.

    Line feed (U+000A) is allowed only when allow_lf=True (for list_handed.text).
    """
    if isinstance(obj, str):
        return any(
            (ord(ch) < 0x20 and not (allow_lf and ch == "\n")) or ord(ch) == 0x7F
            for ch in obj
        )
    if isinstance(obj, dict):
        return any(has_control_char(k) or has_control_char(v) for k, v in obj.items())
    if isinstance(obj, list):
        return any(has_control_char(v) for v in obj)
    return False


def request_has_control_char(base_path: str, req_body: Any) -> bool:
    """Check one POST body for control chars, allowing LF only in list_handed.text."""
    if (
        base_path == "/api/press"
        and isinstance(req_body, dict)
        and req_body.get("action") == "list_handed"
        and isinstance(req_body.get("input"), dict)
    ):
        for k, v in req_body.items():
            if has_control_char(k):
                return True
            if k == "input":
                for ik, iv in v.items():
                    if has_control_char(ik):
                        return True
                    if has_control_char(iv, allow_lf=(ik == "text" and isinstance(iv, str))):
                        return True
            elif has_control_char(v):
                return True
        return False
    return has_control_char(req_body)


def true_moment(pressed_at: str, clock_off: int) -> datetime:
    """Return the true server moment of a press: pressed_at + clock_off seconds."""
    return parse_ts(pressed_at) + timedelta(seconds=clock_off)


def to_kst_date(dt: datetime) -> str:
    """Return YYYY-MM-DD in Korean time for a datetime."""
    return dt.astimezone(KST).date().isoformat()


def date_add_days(date_str: str, days: int) -> str:
    """Return YYYY-MM-DD shifted by the given number of days."""
    return (date.fromisoformat(date_str) + timedelta(days=days)).isoformat()


def weekday_of(date_str: str) -> str:
    """Return the contract weekday name (mon..sun) for YYYY-MM-DD."""
    return WEEKDAYS[date.fromisoformat(date_str).weekday()]


def at_kst_minute(date_str: str, hhmm: str) -> datetime:
    """Combine YYYY-MM-DD and HH:MM into a KST datetime."""
    d = date.fromisoformat(date_str)
    hh, mm = hhmm.split(":")
    return datetime.combine(d, time(int(hh), int(mm)), tzinfo=KST)


def in_date_range(target: str, start: str, end: str | None) -> bool:
    """Return True if start <= target <= end (None means open-ended)."""
    if target < start:
        return False
    if end is not None and target > end:
        return False
    return True


def spans_overlap(
    start_a: str,
    end_a: str | None,
    start_b: str,
    end_b: str | None,
) -> bool:
    """Return True if two inclusive date spans overlap (None means unbounded)."""
    if end_a is not None and start_b > end_a:
        return False
    if end_b is not None and start_a > end_b:
        return False
    return True


def resolve_alias(child_id: str, aliases: dict[str, str] | None) -> str:
    """Follow same_child alias chains to the kept child identifier."""
    if not aliases:
        return child_id
    seen: set[str] = set()
    curr = child_id
    while curr in aliases and curr not in seen:
        seen.add(curr)
        curr = aliases[curr]
    return curr


def _rec_to_input_value(rec: dict[str, Any] | None) -> dict[str, Any]:
    if not rec:
        return {"kind": "not_known"}
    if rec.get("kind") == "call":
        who = rec.get("who")
        return {"kind": "call", "who": who["id"] if isinstance(who, dict) else who}
    return {"kind": rec["kind"]}


def pressed_presence_for_child(
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    child_id: str,
    date_str: str,
    aliases: dict[str, str] | None = None,
) -> str:
    """Return 'absent', 'came', or 'none' matching was_presence."""
    cid = resolve_alias(child_id, aliases) if aliases else child_id
    c_arrivals = [
        ar
        for ar in arrivals
        if ar["date"] == date_str and (resolve_alias(ar["child"], aliases) if aliases else ar["child"]) == cid
    ]
    c_arrivals.sort(key=lambda a: (a["at"], a["seq"]))
    undone = {a["arrival_press"] for a in c_arrivals if a["kind"] == "came_undo"}
    active_came = [a for a in c_arrivals if a["kind"] == "came" and a["press"] not in undone]

    c_pres = [
        ch
        for ch in day_changes
        if ch["date"] == date_str
        and (resolve_alias(ch["child"], aliases) if aliases else ch["child"]) == cid
        and ch["aspect"] == "presence"
    ]
    c_pres.sort(key=lambda c: (c["at"], c["seq"]))
    c_pres = _cancel_undone_day_changes(c_pres, aliases=aliases)
    latest_pres = c_pres[-1] if c_pres else None

    if active_came and (latest_pres is None or active_came[-1]["at"] >= latest_pres["at"]):
        return "came"
    if latest_pres is not None:
        return "absent" if latest_pres["value"] == "absent" else "none"
    return "none"


def live_choice_current(
    choice: dict[str, Any],
    *,
    child_states: dict[str, dict[str, Any]],
    usual_rides: list[dict[str, Any]],
    period_id: str | None,
    date_str: str,
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
    ride_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] | None = None,
    children_by_id: dict[str, dict[str, Any]] | None = None,
) -> Any:
    """Compute what currently holds for an open choice (never trusts stored snapshot)."""
    raw_cid = choice.get("child")
    if raw_cid is None:
        return choice.get("current")
    cid = resolve_alias(raw_cid, aliases) if aliases else raw_cid
    aspect = choice["aspect"]
    way = choice.get("way")
    scope = choice.get("scope") or "today"
    wd = choice.get("weekday")

    if aspect == "presence":
        return pressed_presence_for_child(day_changes, arrivals, cid, date_str, aliases)

    if aspect == "tell":
        if children_by_id is not None:
            c = children_by_id.get(cid)
            raw_t = c.get("tell") if c is not None else None
            return raw_t if (isinstance(raw_t, str) and raw_t != "") else None
        return choice.get("current")

    if scope == "from_date" and wd is not None:
        ur = (
            _active_usual_ride(usual_rides, period_id, wd, way, cid, date_str, ride_index)
            if period_id is not None and way is not None
            else None
        )
        if aspect == "receiver":
            return _rec_to_input_value(ur["receive"]) if ur is not None else {"kind": "not_known"}
        if aspect == "stop":
            return ur["stop"] if ur is not None else None
        out: dict[str, Any] = {
            "mode": ur["mode"] if ur is not None else "none",
            "run": ur["run"] if ur is not None else None,
        }
        mine = choice.get("mine") if isinstance(choice.get("mine"), dict) else {}
        cur = choice.get("current") if isinstance(choice.get("current"), dict) else {}
        if "stop" in mine or "stop" in cur:
            out["stop"] = ur["stop"] if ur is not None else None
        if "receive" in mine or "receive" in cur:
            out["receive"] = _rec_to_input_value(ur["receive"]) if ur is not None else {"kind": "not_known"}
        if "at" in mine or "at" in cur:
            out["at"] = ur.get("at") if ur is not None else None
        return out

    st = child_states.get(cid)
    wkey = "way_home" if way == "home" else "way_in"
    wstate = st[wkey] if st is not None else None
    if aspect == "receiver":
        return _rec_to_input_value(wstate["receive"]) if wstate is not None else {"kind": "not_known"}
    if aspect == "stop":
        return wstate["stop"] if wstate is not None else None
    disp = (st["home"] if way == "home" else st["in"]) if st is not None else {"mode": "none", "run": None}
    out = {"mode": disp["mode"], "run": disp["run"]}
    mine = choice.get("mine") if isinstance(choice.get("mine"), dict) else {}
    cur = choice.get("current") if isinstance(choice.get("current"), dict) else {}
    if "stop" in mine or "stop" in cur:
        out["stop"] = wstate["stop"] if wstate is not None else None
    if "receive" in mine or "receive" in cur:
        out["receive"] = _rec_to_input_value(wstate["receive"]) if wstate is not None else {"kind": "not_known"}
    if "at" in mine or "at" in cur:
        out["at"] = wstate.get("at") if wstate is not None else None
    return out


def same_queue_writer(
    writer: dict[str, Any] | None,
    cur_device: str | None,
    online: bool,
    cur_saw: dict[str, Any] | None,
) -> bool:
    """True when the newest decision on a field came from the same offline device queue."""
    if online or writer is None or not cur_device:
        return False
    if writer.get("device") != cur_device:
        return False
    if writer.get("line", True):
        return False
    if (
        cur_saw is not None
        and writer.get("saw_gen") is not None
        and writer.get("saw_day") is not None
    ):
        return (
            writer.get("saw_gen") == cur_saw.get("gen")
            and writer.get("saw_day") == cur_saw.get("day")
        )
    return True


def other_writer_after_saw(
    writer: dict[str, Any] | None,
    cur_device: str | None,
    cur_saw: dict[str, Any] | None,
    target_date: str | None,
) -> bool:
    """True when another device wrote after cur_saw (or versions cannot be compared)."""
    if (
        writer is None
        or not cur_device
        or writer.get("device") is None
        or writer.get("device") == cur_device
    ):
        return False
    w_gen = writer.get("gen")
    w_day = writer.get("day")
    w_ver = writer.get("day_version")
    if (
        cur_saw is not None
        and cur_saw.get("gen") is not None
        and cur_saw.get("day") is not None
        and w_gen is not None
        and w_ver is not None
        and target_date is not None
        and w_day == target_date
    ):
        s_gen = int(cur_saw["gen"])
        s_day = int(cur_saw["day"])
        if s_gen < int(w_gen):
            return True
        if s_gen == int(w_gen) and s_day < int(w_ver):
            return True
        return False
    return True


def offline_overwrite_decision(
    *,
    online: bool,
    cur_val: Any,
    was_val: Any,
    want_val: Any,
    writer: dict[str, Any] | None,
    cur_device: str | None,
    cur_saw: dict[str, Any] | None = None,
    target_date: str | None = None,
    was_complete: bool = True,
    can_noop: bool = True,
    partial_diff: bool = False,
) -> str:
    """Return 'apply', 'noop', or 'refuse' for an offline-capable overwrite press.

    When online is True, always returns 'apply'. For offline presses (online=False):
    a) When can_noop and cur_val == want_val: 'noop' (done, nothing written).
    b) When was_complete and cur_val == was_val: 'apply'.
    c) When the last effective writer is this same device in the same queue: 'apply'.
    d) When was_complete (and cur_val != was_val): 'refuse', whatever the times or writer.
    e) When was does not cover everything (was_complete=False): 'refuse' if partial_diff
       or if another device wrote after the version named by cur_saw; where the two
       versions cannot be compared, 'refuse' as well: nothing shows that it was seen.
    """
    if online:
        return "apply"
    if can_noop and cur_val == want_val:
        return "noop"
    if was_complete and cur_val == was_val:
        return "apply"
    if same_queue_writer(writer, cur_device, online, cur_saw):
        return "apply"
    if was_complete:
        return "refuse"
    if partial_diff:
        return "refuse"
    if other_writer_after_saw(writer, cur_device, cur_saw, target_date):
        return "refuse"
    return "apply"


def _writer_from_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if row.get("device") is None:
        return None
    return {
        "device": row.get("device"),
        "line": bool(row.get("line", True)),
        "saw_gen": row.get("saw_gen"),
        "saw_day": row.get("saw_day"),
        "gen": row.get("gen"),
        "day": row.get("write_day") or row.get("date"),
        "day_version": row.get("day_version"),
    }


def enrolment_end_rides_cutoff(
    enrolments: list[dict[str, Any]],
    child_id_set: frozenset[str],
    ended_enrolment_id: str,
    new_left: str,
) -> str | None:
    """Return day after latest last day across child's enrolments, or None if another stays open."""
    latest = new_left
    for e in enrolments:
        if e["enrolment"] == ended_enrolment_id or e["child"] not in child_id_set:
            continue
        e_left = e.get("left")
        if e_left is None:
            return None
        if e_left > latest:
            latest = e_left
    return date_add_days(latest, 1)


def issue_van_for_run(issue: dict[str, Any], run_id: str) -> str | None:
    """Return the van recorded in issue's own runs list for run_id, or None."""
    rt = _issue_run_meta(issue, run_id)
    return rt["van"] if rt is not None else None


def issue_touched_by_other_press(issue: dict[str, Any], creator_press_id: str) -> bool:
    """True when another standing press gave this issue or confirmed it as known."""
    if any(k.get("_press") != creator_press_id for k in (issue.get("known") or ())):
        return True
    if issue.get("has_other_given"):
        return True
    g_presses = issue.get("given_presses")
    if g_presses is not None:
        return any(g.get("_press") != creator_press_id for g in g_presses)
    return issue.get("given_at") is not None


def _cancel_undone_day_changes(
    day_changes: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Drop (press, undo_press) pairs for the same (child, aspect, way) so undo leaves no trace (Rule 5)."""
    by_key: dict[tuple[str, str, str | None], list[int]] = {}
    drop: set[int] = set()
    for i, ch in enumerate(day_changes):
        cid = resolve_alias(ch["child"], aliases) if aliases else ch["child"]
        key = (cid, ch["aspect"], ch.get("way"))
        if ch.get("press_action") == "undo" and ch.get("undo_of"):
            target_pid = ch["undo_of"]
            stack = by_key.get(key)
            if stack:
                for pos in range(len(stack) - 1, -1, -1):
                    j = stack[pos]
                    if day_changes[j].get("press") == target_pid:
                        drop.add(j)
                        drop.add(i)
                        del stack[pos]
                        break
        else:
            by_key.setdefault(key, []).append(i)
    if not drop:
        return day_changes
    return [ch for i, ch in enumerate(day_changes) if i not in drop]


def _kept_off_run_for_day(
    cid: str, run_id: str, way: str, date_str: str,
    day_changes: list[dict[str, Any]], arrivals: list[dict[str, Any]], aliases: dict[str, str] | None = None,
) -> bool:
    cids, way_aspect = child_ids(cid, aliases), ("way_in" if way == "in" else "way_home")
    c_changes = sorted(
        (c for c in day_changes if c["date"] == date_str and c["child"] in cids),
        key=lambda c: (c["at"], c["seq"]),
    )
    c_changes = _cancel_undone_day_changes(c_changes, aliases=aliases)
    last_way, absent_at = None, None
    for ch in c_changes:
        if ch["aspect"] == "presence":
            absent_at = ch["at"] if ch["value"] == "absent" else None
        elif ch["aspect"] == way_aspect:
            last_way = ch
    c_arrs = [a for a in arrivals if a["date"] == date_str and a["child"] in cids]
    undone = {a["arrival_press"] for a in c_arrs if a["kind"] == "came_undo"}
    has_came = any(a["kind"] == "came" and a["press"] not in undone for a in c_arrs)
    if absent_at is not None and (not has_came or (way == "in" and (last_way is None or last_way["at"] <= absent_at))):
        return True
    if last_way is not None:
        val = last_way.get("value") or {}
        if val.get("mode") != "run" or val.get("run") != run_id:
            return True
    return False


def compute_issue_teaches_for_run(
    *, usual_view: dict[str, Any] | None, told_run: dict[str, Any], told_entries: list[dict[str, Any]],
    date_str: str, periods: list[dict[str, Any]], usual_runs: list[dict[str, Any]],
    run_day_overrides: list[dict[str, Any]], day_changes: list[dict[str, Any]], arrivals: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
    day_closed: bool = False,
) -> dict[str, Any] | None:
    """Return what this single issue teaches about its run, fixed at creation time (DESIGN 4.4)."""
    # Point 14d: what is told on a closed day teaches nothing for the next week.
    if day_closed:
        return None
    rid = told_run["run"]
    told_for_run = [e for e in told_entries if e.get("run") == rid]
    if usual_view is None:
        # Point 10d: a run not in the usual of D's period and with no active override on D
        # that is told with an empty list teaches that the run is gone.
        has_active_override = any(
            ov["date"] == date_str and ov["run"] == rid and not ov.get("undone")
            for ov in run_day_overrides
        )
        if not has_active_override and not told_for_run:
            return {
                "run": rid,
                "van": told_run["van"],
                "way": told_run.get("way") or "home",
                "leaves": told_run["leaves"],
                "ends": told_run.get("ends"),
                "usual_pair": True,
                "entries": [],
                "keep": [],
                "gone": True,
            }
        return None
    rid = usual_view["run"]
    ovs = sorted((ov for ov in run_day_overrides if ov["date"] == date_str and ov["run"] == rid and not ov.get("undone")), key=lambda ov: (ov["at"], ov["seq"]))
    if ovs and ovs[-1]["kind"] == "cancelled":
        return None
    usual_pair = told_run["van"] == usual_view["van"] and told_run["leaves"] == usual_view["leaves"]
    van, leaves = (usual_view["van"], usual_view["leaves"]) if usual_pair else (told_run["van"], told_run["leaves"])
    # Another time or van for that day only: the end of the usual does not belong to it (None: 20 minutes).
    ends = usual_view.get("ends") if usual_pair else told_run.get("ends")
    p = period_for_date(periods, date_str)
    rinfo = _day_runs_for_date(p["period"] if p is not None else None, weekday_of(date_str), usual_runs, [], date_str, None).get(rid)
    way = rinfo["way"] if rinfo is not None else (usual_view.get("way") or told_run.get("way") or "home")
    told_keys = {_entry_key({**e, "child": resolve_alias(e["child"], aliases)}) for e in told_for_run}
    told_cids = {resolve_alias(e["child"], aliases) for e in told_for_run}
    usual_cids, entries, keep_cids = set(), [], set()
    for ue in usual_view["entries"]:
        cid = resolve_alias(ue["child"], aliases)
        usual_cids.add(cid)
        if _entry_key({**ue, "child": cid}) in told_keys:
            entries.append(ue)
        else:
            keep_cids.add(cid)
    for cid in told_cids:
        if cid not in usual_cids:
            keep_cids.add(cid)
    active_changes = _cancel_undone_day_changes(
        sorted((c for c in day_changes if c["date"] == date_str), key=lambda c: (c["at"], c["seq"])),
        aliases=aliases,
    )
    day_cids = {resolve_alias(c["child"], aliases) for c in active_changes}
    day_cids.update(resolve_alias(a["child"], aliases) for a in arrivals if a["date"] == date_str)
    for cid in day_cids:
        if cid not in usual_cids and cid not in keep_cids and _kept_off_run_for_day(cid, rid, way, date_str, active_changes, arrivals, aliases):
            keep_cids.add(cid)
    return {
        "run": rid,
        "van": van,
        "way": way,
        "leaves": leaves,
        "ends": ends,
        "usual_pair": usual_pair,
        "entries": entries,
        "keep": sorted(keep_cids),
    }


def _candidate_field_value(row: dict[str, Any], field: str) -> Any:
    if field == "presence":
        if row.get("kind") == "came":
            return "came"
        return "absent" if row.get("value") == "absent" else "none"
    val = row.get("value")
    if field == "ride":
        return {"mode": val.get("mode"), "run": val.get("run")} if isinstance(val, dict) else val
    if field == "stop":
        if row.get("aspect") == "stop":
            return val
        return val.get("stop") if isinstance(val, dict) else None
    if field == "receive":
        raw = val if row.get("aspect") == "receiver" else (val.get("receive") if isinstance(val, dict) else None)
        return _rec_to_input_value(raw) if isinstance(raw, dict) else {"kind": "not_known"}
    if field == "at":
        return val.get("at") if isinstance(val, dict) else None
    return val


def _effective_field_history(
    candidates: list[tuple[datetime, int, dict[str, Any]]],
    field: str,
) -> list[tuple[datetime, int, dict[str, Any]]]:
    """Fold undo entries that restored the exact prior value back onto that prior press."""
    stack: list[tuple[datetime, int, dict[str, Any]]] = []
    for item in sorted(candidates, key=lambda x: (x[0], x[1])):
        _, _, row = item
        undo_of = row.get("undo_of")
        if undo_of and row.get("press_action") == "undo":
            if stack and stack[-1][2].get("press") == undo_of:
                if len(stack) == 1:
                    stack.pop()
                    continue
                val = _candidate_field_value(row, field)
                prev_val = _candidate_field_value(stack[-2][2], field)
                if val == prev_val or (
                    field == "presence"
                    and val in ("none", "came")
                    and prev_val in ("none", "came")
                ):
                    stack.pop()
                    continue
        stack.append(item)
    return stack


def newest_field_writer(
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    date_str: str,
    child_id: str,
    way: str | None,
    field: str,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Return writer metadata of the newest decision that established the current value for one field."""
    cid = resolve_alias(child_id, aliases) if aliases else child_id
    candidates: list[tuple[datetime, int, dict[str, Any]]] = []
    if field == "presence":
        c_arrivals = [
            ar
            for ar in arrivals
            if ar["date"] == date_str
            and (resolve_alias(ar["child"], aliases) if aliases else ar["child"]) == cid
        ]
        undone = {a["arrival_press"] for a in c_arrivals if a["kind"] == "came_undo"}
        for a in c_arrivals:
            if a["kind"] == "came" and a["press"] not in undone:
                candidates.append((a["at"], int(a.get("seq", 0)), a))
        for ch in day_changes:
            if (
                ch["date"] == date_str
                and (resolve_alias(ch["child"], aliases) if aliases else ch["child"]) == cid
                and ch["aspect"] == "presence"
            ):
                candidates.append((ch["at"], int(ch.get("seq", 0)), ch))
    else:
        way_aspect = "way_in" if way == "in" else "way_home"
        for ch in day_changes:
            if ch["date"] != date_str:
                continue
            if (resolve_alias(ch["child"], aliases) if aliases else ch["child"]) != cid:
                continue
            asp = ch["aspect"]
            val = ch.get("value")
            match = False
            if field == "ride":
                match = asp == way_aspect
            elif field == "stop":
                match = (asp == "stop" and ch.get("way", "home") == way) or (
                    asp == way_aspect and isinstance(val, dict) and "stop" in val
                )
            elif field == "receive":
                match = (asp == "receiver" and ch.get("way", "home") == way) or (
                    asp == way_aspect and isinstance(val, dict) and "receive" in val
                )
            elif field == "at":
                match = asp == way_aspect and isinstance(val, dict) and "at" in val
            if match:
                candidates.append((ch["at"], int(ch.get("seq", 0)), ch))
    if not candidates:
        return None
    effective = _effective_field_history(candidates, field)
    if not effective:
        return None
    # Walk backwards so a no-op press that echoed an already-set value cannot launder ownership.
    last_val = _candidate_field_value(effective[-1][2], field)
    owner_row = effective[-1][2]
    for _, _, row in reversed(effective[:-1]):
        if _candidate_field_value(row, field) == last_val:
            owner_row = row
        else:
            break
    return _writer_from_row(owner_row)


def usual_ride_field_writer(
    existing_ride: dict[str, Any] | None,
    field: str,
) -> dict[str, Any] | None:
    """Return writer metadata if existing usual ride's last press wrote the named field."""
    if existing_ride is None:
        return None
    pa = existing_ride.get("press_action")
    pi = existing_ride.get("press_input") or {}
    if pa is None:
        return None
    match = False
    if field == "ride":
        match = pa == "ride_set"
    elif field == "stop":
        match = pa == "stop_set" or (pa == "ride_set" and "stop" in pi)
    elif field == "receive":
        match = pa == "receiver_set" or (pa == "ride_set" and "receive" in pi)
    elif field == "at":
        match = pa == "ride_set" and "at" in pi
    if not match:
        return None
    return _writer_from_row(existing_ride)


def _change_touches_field(
    ch: dict[str, Any],
    way: str | None,
    field: str,
) -> bool:
    asp = ch["aspect"]
    val = ch.get("value")
    way_aspect = "way_in" if way == "in" else "way_home"
    if field == "presence":
        return asp == "presence"
    if field == "ride":
        return asp == way_aspect
    if field == "stop":
        return (asp == "stop" and ch.get("way", "home") == way) or (
            asp == way_aspect and isinstance(val, dict) and "stop" in val
        )
    if field == "receive":
        return (asp == "receiver" and ch.get("way", "home") == way) or (
            asp == way_aspect and isinstance(val, dict) and "receive" in val
        )
    if field == "at":
        return asp == way_aspect and isinstance(val, dict) and "at" in val
    return False


def later_field_decisions(
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    date_str: str,
    child_id: str,
    way: str | None,
    field: str,
    target_press: str,
    target_eff: datetime,
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return every effective decision on one field written after target_press, whatever action made it."""
    cids = child_ids(child_id, aliases)
    all_entries: list[tuple[datetime, int, dict[str, Any]]] = []
    for ch in day_changes:
        if ch["date"] != date_str or ch["child"] not in cids:
            continue
        if not _change_touches_field(ch, way, field):
            continue
        all_entries.append((ch["at"], int(ch.get("seq", 0)), ch))
    if field == "presence":
        c_arrs = [ar for ar in arrivals if ar["date"] == date_str and ar["child"] in cids]
        undone = {a["arrival_press"] for a in c_arrs if a["kind"] == "came_undo"}
        for a in c_arrs:
            if a["kind"] == "came" and a["press"] not in undone:
                all_entries.append((a["at"], int(a.get("seq", 0)), a))
    effective = _effective_field_history(all_entries, field)
    target_idxs = [i for i, (_, _, row) in enumerate(effective) if row.get("press") == target_press]
    if target_idxs:
        cut_idx = target_idxs[-1]
        return [row for _, _, row in effective[cut_idx + 1 :]]
    return [row for at_dt, _seq_i, row in effective if at_dt >= target_eff]


def resolve_child_day_states(
    *,
    date_str: str,
    period_id: str | None,
    weekday: str,
    now_dt: datetime,
    cutoff_ts: datetime | None,
    children: list[dict[str, Any]],
    deleted_children: set[str],
    usual_runs: list[dict[str, Any]],
    run_day_overrides: list[dict[str, Any]],
    usual_rides: list[dict[str, Any]],
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    enrolments: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    fresh_rides: dict[tuple[str, str, str, str], datetime],
    reference_today: str | None = None,
    aliases: dict[str, str] | None = None,
    ride_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] | None = None,
    enrolments_by_child: dict[str, list[dict[str, Any]]] | None = None,
    changes_by_child: dict[str, list[dict[str, Any]]] | None = None,
    arrivals_by_child: dict[str, list[dict[str, Any]]] | None = None,
    runs_map: dict[str, dict[str, Any]] | None = None,
    only_children: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Single shared resolver for child day states (used by day reads, closed days, and press checks)."""
    eff_runs = (
        runs_map
        if runs_map is not None
        else _day_runs_for_date(period_id, weekday, usual_runs, run_day_overrides, date_str, cutoff_ts)
    )
    eff_ride_idx = ride_index if ride_index is not None else _build_ride_index(usual_rides, aliases)
    eff_changes_by_child = changes_by_child
    if eff_changes_by_child is None and aliases:
        eff_changes_by_child = {}
        for ch in day_changes:
            if ch["date"] != date_str:
                continue
            rc = resolve_alias(ch["child"], aliases)
            eff_changes_by_child.setdefault(rc, []).append(
                dict(ch, child=rc, _orig_child=ch["child"]) if rc != ch["child"] else ch
            )
    out: dict[str, dict[str, Any]] = {}
    for c_rec in children:
        cid = c_rec["child"]
        if cid in deleted_children or (aliases and cid in aliases):
            continue
        if only_children is not None and cid not in only_children:
            continue
        st = _resolve_child_day_state(
            cid,
            date_str,
            period_id,
            weekday,
            now_dt,
            cutoff_ts,
            usual_rides,
            day_changes,
            arrivals,
            enrolments,
            places_by_id,
            guardians_by_id,
            link_map,
            eff_runs,
            fresh_rides,
            reference_today=reference_today,
            is_provisional=bool(c_rec.get("provisional")),
            ride_index=eff_ride_idx,
            enrolments_by_child=enrolments_by_child,
            changes_by_child=eff_changes_by_child,
            arrivals_by_child=arrivals_by_child,
        )
        if st is not None:
            out[cid] = st
    return out


def _format_day_choice(
    c: dict[str, Any],
    *,
    child_states: dict[str, dict[str, Any]],
    usual_rides: list[dict[str, Any]],
    period_id: str | None,
    date_str: str,
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    aliases: dict[str, str] | None,
    ride_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] | None,
    children_by_id: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "press": c["press"],
        "child": resolve_alias(c["child"], aliases) if c["child"] is not None else None,
        "way": c["way"],
        "aspect": c["aspect"],
        "mine": c["mine"],
        "current": live_choice_current(
            c,
            child_states=child_states,
            usual_rides=usual_rides,
            period_id=period_id,
            date_str=date_str,
            day_changes=day_changes,
            arrivals=arrivals,
            aliases=aliases,
            ride_index=ride_index,
            children_by_id=children_by_id,
        ),
        "since": c["since"],
    }
    if c.get("weekday") is not None:
        item["weekday"] = c["weekday"]
    return item


def child_ids(child_id: str, aliases: dict[str, str] | None) -> frozenset[str]:
    """Return the canonical child id and every merged alias that resolves to it."""
    root = resolve_alias(child_id, aliases)
    if not aliases:
        return frozenset({root})
    ids = {child_id, root}
    for merged in aliases:
        if resolve_alias(merged, aliases) == root:
            ids.add(merged)
    return frozenset(ids)


def period_for_date(periods: list[dict[str, Any]], date_str: str) -> dict[str, Any] | None:
    """Find the period whose span covers date_str, or None."""
    for period in periods:
        for span in period["spans"]:
            if in_date_range(date_str, span["from"], span["to"]):
                return period
    return None


def compute_run_phase(
    date_str: str,
    leaves: str,
    ends: str | None,
    now_dt: datetime,
    *,
    way: str,
    late_minutes: int = 20,
    ready_minutes: int = 10,
) -> str:
    """Return open, late, ready, gone, or over for a run at now_dt.

    Per design 4.5, the 10-minute ready phase applies to the way home only.
    """
    leave_dt = at_kst_minute(date_str, leaves)
    end_dt = at_kst_minute(date_str, ends) if ends is not None else leave_dt + timedelta(minutes=20)
    if now_dt >= end_dt:
        return "over"
    if now_dt >= leave_dt:
        return "gone"
    if way == "home" and now_dt >= leave_dt - timedelta(minutes=ready_minutes):
        return "ready"
    if now_dt >= leave_dt - timedelta(minutes=late_minutes):
        return "late"
    return "open"


def _guardian_link_map(
    child_guardians: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    links: dict[tuple[str, str], dict[str, Any]] = {}
    for cg in child_guardians:
        cid = resolve_alias(cg["child"], aliases)
        key = (cid, cg["person"])
        # Prefer direct link on the kept child over an aliased one.
        if key not in links or cg["child"] == cid:
            links[key] = cg
    return links


def _is_not_called_receiver(
    child_id: str,
    receive: dict[str, Any],
    link_map: dict[tuple[str, str], dict[str, Any]],
) -> bool:
    if receive.get("kind") != "call":
        return False
    who = receive.get("who")
    who_id = who["id"] if isinstance(who, dict) else who
    link = link_map.get((child_id, who_id))
    return link is not None and not link["may_call"]


def _expand_receiver(
    child_id: str,
    receive: dict[str, Any],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    *,
    source: str | None = None,
) -> dict[str, Any]:
    """Expand a receiver_input or receiver dict into full contract receiver shape."""
    kind = receive["kind"]
    src = source if source is not None else receive.get("source", "manual")
    if kind == "call":
        who = receive["who"]
        who_id = who["id"] if isinstance(who, dict) else who
        g = guardians_by_id.get(who_id)
        link = link_map.get((child_id, who_id))
        label = g["label"] if g is not None else (who.get("label") if isinstance(who, dict) else None)
        relation = (
            link["relation"]
            if link is not None
            else (who.get("relation") if isinstance(who, dict) else "other")
        )
        return {
            "kind": "call",
            "who": {"id": who_id, "label": label, "relation": relation},
            "source": src,
        }
    return {"kind": kind, "source": src}


def _receiver_key(receive: dict[str, Any]) -> tuple[str, str | None]:
    if receive["kind"] == "call":
        who = receive["who"]
        return ("call", who["id"] if isinstance(who, dict) else who)
    return (receive["kind"], None)


def _mask_not_called_receiver(
    child_id: str,
    receive: dict[str, Any],
    link_map: dict[tuple[str, str], dict[str, Any]],
) -> dict[str, Any]:
    """Mask a receiver marked not to be called as not_known for computed run entries only (never told lists)."""
    if _is_not_called_receiver(child_id, receive, link_map):
        return {"kind": "not_known", "source": receive.get("source", "manual")}
    return receive


def _entry_key(entry: dict[str, Any]) -> tuple[str, str | None, tuple[str, str | None], str | None]:
    stop = entry["stop"]
    stop_id = stop["id"] if isinstance(stop, dict) else stop
    return (entry["child"], stop_id, _receiver_key(entry["receive"]), entry.get("at"))


def _entry_sort_key(
    key: tuple[str, str | None, tuple[str, str | None], str | None]
) -> tuple[str, tuple[bool, str], tuple[str, tuple[bool, str]], tuple[bool, str]]:
    """Total-order sort key for _entry_key values when stop, receiver who, or at may be None (Point 18d)."""
    child, stop_id, (rec_kind, rec_who), at = key
    return (
        child,
        (stop_id is not None, stop_id or ""),
        (rec_kind, (rec_who is not None, rec_who or "")),
        (at is not None, at or ""),
    )


def _issue_has_duplicate_child(
    entries: list[dict[str, Any]],
    run_id: str | None,
    deleted_children: set[str],
    aliases: dict[str, str] | None,
) -> bool:
    """True when two or more non-deleted entries in the issue resolve to the same child (Point 18b)."""
    if not aliases:
        return False
    seen: set[str] = set()
    for e in entries:
        if run_id is not None and e.get("run") != run_id:
            continue
        cid = resolve_alias(e["child"], aliases)
        if cid in deleted_children:
            continue
        if cid in seen:
            return True
        seen.add(cid)
    return False


def entries_differ(
    computed_entries: list[dict[str, Any]],
    computed_leaves: str,
    has: dict[str, Any] | None,
    *,
    computed_van: str | None = None,
    cancelled: bool = False,
    date_str: str | None = None,
) -> bool:
    """Return True if the computed list differs from what the driver has."""
    if has is None:
        return True if cancelled else len(computed_entries) > 0
    if has.get("_dup_children"):
        return True
    if cancelled:
        if "from_date" in has:
            return not (
                date_str is not None and has["from_date"] == date_str and len(has["entries"]) == 0
            )
        return not (has.get("cancelled") is True and len(has["entries"]) == 0)
    if has.get("cancelled"):
        return True
    if computed_van is not None and has.get("van") != computed_van:
        return True
    if has["leaves"] != computed_leaves:
        return True
    comp_set = sorted((_entry_key(e) for e in computed_entries), key=_entry_sort_key)
    has_set = sorted((_entry_key(e) for e in has["entries"]), key=_entry_sort_key)
    return comp_set != has_set


def compute_run_needs(
    *,
    has_differs: bool,
    copy_state: str,
    late: bool,
    settled: bool,
    phase: str,
    van_gone: bool,
    usual_changed: bool = False,
) -> list[str]:
    """Return table-of-telling needs from list comparisons and phase only (design 4.4)."""
    if phase == "over":
        return ["ask_driver"] if (van_gone and not settled) else []
    needs: list[str] = []
    if has_differs:
        if copy_state == "fits":
            if phase != "open":
                needs.append("confirm_pasted")
        else:
            needs.append("give")
            if usual_changed:
                needs.append("usual_changed")
    elif copy_state == "stale":
        needs.append("confirm_pasted")
    if phase != "open" and late and not settled:
        needs.append("ask_driver")
    return needs


def _issue_sort_key(issue: dict[str, Any]) -> tuple[datetime, int]:
    """Order issues by creation time (handed_at, else creator known.at, else given_at, else earliest known.at), then arrival."""
    handed = issue.get("handed_at")
    if handed is not None:
        return (parse_ts(handed), issue.get("_seq", 0))
    iid = issue.get("issue")
    known = issue.get("known") or ()
    creator_k = next((k for k in known if iid is not None and k.get("_press") == iid), None)
    if creator_k is not None:
        return (parse_ts(creator_k["at"]), issue.get("_seq", 0))
    if issue.get("given_at") is not None:
        return (parse_ts(issue["given_at"]), issue.get("_seq", 0))
    if known:
        return (min(parse_ts(k["at"]) for k in known), issue.get("_seq", 0))
    return (datetime.min.replace(tzinfo=KST), issue.get("_seq", 0))


def _issue_known_for_van(issue: dict[str, Any], van_id: str) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_ts: datetime | None = None
    for k in issue.get("known", []):
        if k["van"] == van_id:
            kt = parse_ts(k["at"])
            if best_ts is None or kt >= best_ts:
                best = k
                best_ts = kt
    return best


def _issue_run_meta(issue: dict[str, Any], run_id: str) -> dict[str, str] | None:
    for rt in issue["runs"]:
        if rt["run"] == run_id:
            return rt
    return None


def _child_van_gone_known_after(
    child_id: str,
    run_id: str,
    van_id: str,
    date_str: str,
    since_dt: datetime,
    issues: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
    *,
    on_list_at: Any = None,
) -> bool:
    """Return True if a non-withdrawn issue on date_str with (run_id, child_id) is known by van_id at >= since_dt.

    A moment at which the child was not on the list (its period was closed then) does not count.
    """
    for iss in issues:
        if iss["date"] != date_str or iss.get("withdrawn_at") is not None:
            continue
        if _issue_run_meta(iss, run_id) is None:
            continue
        if not any(
            e["run"] == run_id and resolve_alias(e["child"], aliases) == child_id
            for e in iss["entries"]
        ):
            continue
        known_k = _issue_known_for_van(iss, van_id)
        if known_k is None or parse_ts(known_k["at"]) < since_dt:
            continue
        if on_list_at is None or on_list_at(parse_ts(known_k["at"])):
            return True
    return False


def _issue_to_run_entries(
    issue: dict[str, Any],
    run_id: str,
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build run_entry snapshots for what was told (never masks receivers marked not to be called).

    When two entries resolve to the same child under aliases, show the child once using
    the kept number's entry (Point 18b).
    """
    by_child: dict[str, dict[str, Any]] = {}
    is_kept: dict[str, bool] = {}
    for e in issue["entries"]:
        if e["run"] != run_id:
            continue
        raw_cid = e["child"]
        cid = resolve_alias(raw_cid, aliases)
        if cid in deleted_children:
            continue
        kept_here = raw_cid == cid
        if cid in by_child and (is_kept[cid] or not kept_here):
            continue
        stop_id = e["stop"]
        stop_obj = (
            {"id": stop_id, "label": places_by_id[stop_id]["label"]}
            if stop_id is not None and stop_id in places_by_id
            else ({"id": stop_id, "label": stop_id} if stop_id is not None else None)
        )
        rec = _expand_receiver(cid, e["receive"], guardians_by_id, link_map, source="manual")
        item: dict[str, Any] = {
            "child": cid,
            "stop": stop_obj,
            "receive": rec,
            "source": "manual",
            "fresh": False,
        }
        if e.get("at") is not None:
            item["at"] = e["at"]
        by_child[cid] = item
        is_kept[cid] = kept_here
    return list(by_child.values())


def _build_has_from_issue(
    iss: dict[str, Any],
    run_id: str,
    fallback_van: str,
    known_k: dict[str, Any] | None,
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    rt = _issue_run_meta(iss, run_id)
    leaves = rt["leaves"] if rt is not None else "00:00"
    van = rt["van"] if rt is not None else fallback_van
    t_val = known_k["at"] if known_k is not None else (iss["given_at"] or iss["handed_at"])
    has_obj: dict[str, Any] = {
        "issue": iss["issue"],
        "van": van,
        "leaves": leaves,
        "entries": _issue_to_run_entries(
            iss, run_id, places_by_id, guardians_by_id, link_map, deleted_children, aliases
        ),
        "time": t_val,
        "from_date": iss["date"],
    }
    if _issue_has_duplicate_child(iss["entries"], run_id, deleted_children, aliases):
        has_obj["_dup_children"] = True
    return has_obj


def _build_has_from_usual_snapshot(
    iss: dict[str, Any],
    usual_snap: dict[str, Any],
    known_k: dict[str, Any] | None,
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build run_has from the usual list captured when an earlier issue was created (never masks)."""
    t_val = known_k["at"] if known_k is not None else (iss["given_at"] or iss["handed_at"])
    by_child: dict[str, dict[str, Any]] = {}
    is_kept: dict[str, bool] = {}
    for e in usual_snap["entries"]:
        raw_cid = e["child"]
        cid = resolve_alias(raw_cid, aliases)
        if cid in deleted_children:
            continue
        kept_here = raw_cid == cid
        if cid in by_child and (is_kept[cid] or not kept_here):
            continue
        stop = e["stop"]
        stop_id = stop["id"] if isinstance(stop, dict) else stop
        stop_obj = (
            {"id": stop_id, "label": places_by_id[stop_id]["label"]}
            if stop_id is not None and stop_id in places_by_id
            else ({"id": stop_id, "label": stop_id} if stop_id is not None else None)
        )
        rec = _expand_receiver(cid, e["receive"], guardians_by_id, link_map, source=e.get("source", "manual"))
        item: dict[str, Any] = {
            "child": cid,
            "stop": stop_obj,
            "receive": rec,
            "source": e.get("source", "manual"),
            "fresh": False,
        }
        if e.get("at") is not None:
            item["at"] = e["at"]
        by_child[cid] = item
        is_kept[cid] = kept_here
    has_obj: dict[str, Any] = {
        "issue": iss["issue"],
        "van": usual_snap["van"],
        "leaves": usual_snap["leaves"],
        "entries": list(by_child.values()),
        "time": t_val,
        "from_date": iss["date"],
    }
    if _issue_has_duplicate_child(usual_snap["entries"], None, deleted_children, aliases):
        has_obj["_dup_children"] = True
    return has_obj


def _issue_first_told_at(issue: dict[str, Any], van_id: str) -> datetime | None:
    """Return the first press timestamp that made issue given or known for van_id."""
    times: list[datetime] = []
    if issue.get("given_at") is not None:
        times.append(parse_ts(issue["given_at"]))
    known_times = [parse_ts(k["at"]) for k in issue.get("known", []) if k["van"] == van_id]
    if known_times:
        times.append(min(known_times))
    return min(times) if times else None


def _list_differs_from_has(
    computed_entries: list[dict[str, Any]],
    computed_leaves: str,
    has: dict[str, Any] | None,
    old_has: dict[str, Any] | None,
    *,
    computed_van: str | None = None,
    cancelled: bool = False,
    date_str: str | None = None,
) -> bool:
    """Compare computed list against what the driver has, honoring Point 10c old_has."""
    if has is None and old_has is not None:
        return bool(computed_entries) or bool(old_has.get("entries"))
    return entries_differ(
        computed_entries,
        computed_leaves,
        has,
        computed_van=computed_van,
        cancelled=cancelled,
        date_str=date_str,
    )


def _issue_teaches_for_run(iss: dict[str, Any], run_id: str) -> bool:
    """Return True if issue teaches something about run_id (passes over cancelled-today and extra runs)."""
    if "usual_runs" not in iss:
        return True
    return (iss.get("usual_runs") or {}).get(run_id) is not None


def _split_teaching_by_period(
    earlier_sorted: list[tuple[dict[str, Any], dict[str, Any] | None]],
    period_id: str | None,
    periods: list[dict[str, Any]],
    run_id: str,
) -> tuple[
    list[tuple[dict[str, Any], dict[str, Any] | None]],
    list[tuple[dict[str, Any], dict[str, Any] | None]],
]:
    """Split earlier teaching tellings into (current-period unbroken tail, last-stretch old list)."""
    teaching: list[tuple[dict[str, Any], dict[str, Any] | None, str | None]] = []
    for iss, known_k in earlier_sorted:
        if not _issue_teaches_for_run(iss, run_id):
            continue
        p = period_for_date(periods, iss["date"])
        iss_pid = p["period"] if p is not None else None
        teaching.append((iss, known_k, iss_pid))
    if not teaching:
        return [], []
    if period_id is not None:
        tail_start = len(teaching)
        while tail_start > 0 and teaching[tail_start - 1][2] == period_id:
            tail_start -= 1
        if tail_start < len(teaching):
            return [(iss, k) for iss, k, _ in teaching[tail_start:]], []
    prev_pid = teaching[-1][2]
    if prev_pid is None:
        return [], [(teaching[-1][0], teaching[-1][1])]
    prev_start = len(teaching)
    while prev_start > 0 and teaching[prev_start - 1][2] == prev_pid:
        prev_start -= 1
    return [], [(iss, k) for iss, k, _ in teaching[prev_start:]]


def _fold_told_usual_runs(
    tellings: list[tuple[dict[str, Any], dict[str, Any] | None]],
    run_id: str,
    aliases: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None] | None:
    """Fold per-issue teaching records in creation order (Rule 3 & 4)."""
    van: str | None = None
    way: str | None = None
    leaves: str | None = None
    ends: str | None = None
    by_child: dict[str, list[dict[str, Any]]] = {}
    last_iss: dict[str, Any] | None = None
    last_k: dict[str, Any] | None = None
    has_state = False

    for iss, known_k in tellings:
        if "usual_runs" not in iss:
            meta = _issue_run_meta(iss, run_id) or {}
            van = meta.get("van") or van
            way = meta.get("way") or way
            leaves = meta.get("leaves") or leaves
            if "ends" in meta:
                ends = meta.get("ends")
            by_child = {}
            for e in iss.get("entries", []):
                if e.get("run") == run_id:
                    by_child.setdefault(resolve_alias(e["child"], aliases), []).append(e)
            has_state = True
            last_iss = iss
            last_k = known_k
            continue
        teaches = (iss.get("usual_runs") or {}).get(run_id)
        if teaches is None:
            continue
        if teaches.get("usual_pair", True) or not has_state:
            van = teaches["van"]
            leaves = teaches["leaves"]
            if teaches.get("way"):
                way = teaches["way"]
            if "ends" in teaches:
                ends = teaches.get("ends")
        elif way is None and teaches.get("way"):
            way = teaches["way"]
        keep_set = {resolve_alias(cid, aliases) for cid in (teaches.get("keep") or ())}
        new_by_child: dict[str, list[dict[str, Any]]] = {}
        shown_cids: set[str] = set()
        for e in teaches.get("entries") or ():
            cid = resolve_alias(e["child"], aliases)
            shown_cids.add(cid)
            new_by_child.setdefault(cid, []).append(e)
        for cid, prev_es in by_child.items():
            if cid not in shown_cids and cid in keep_set:
                new_by_child[cid] = prev_es
        by_child = new_by_child
        has_state = True
        last_iss = iss
        last_k = known_k

    if not has_state or last_iss is None or van is None or leaves is None:
        return None
    return (
        {
            "run": run_id,
            "van": van,
            "way": way or "home",
            "leaves": leaves,
            "ends": ends,
            "entries": [e for es in by_child.values() for e in es],
        },
        last_iss,
        last_k,
    )


def _compute_has_and_old_from_eligible(
    today_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]],
    earlier_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]],
    run_id: str,
    van_id: str,
    period_id: str | None,
    periods: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Return (has, old_has, folded_snap) from eligible today and earlier issues (Point 10)."""
    if today_eligible:
        today_eligible = sorted(today_eligible, key=lambda pair: _issue_sort_key(pair[0]))
        best_iss, best_k = today_eligible[-1]
        return (
            _build_has_from_issue(
                best_iss, run_id, van_id, best_k, places_by_id, guardians_by_id, link_map, deleted_children, aliases
            ),
            None,
            None,
        )
    if not earlier_eligible:
        return None, None, None
    earlier_sorted = sorted(earlier_eligible, key=lambda pair: (pair[0]["date"], _issue_sort_key(pair[0])))
    tail, prev_stretch = _split_teaching_by_period(earlier_sorted, period_id, periods, run_id)
    if tail:
        folded = _fold_told_usual_runs(tail, run_id, aliases)
        if folded is None:
            return None, None, None
        usual_snap, last_iss, last_k = folded
        return (
            _build_has_from_usual_snapshot(
                last_iss, usual_snap, last_k, places_by_id, guardians_by_id, link_map, deleted_children, aliases
            ),
            None,
            usual_snap,
        )
    if prev_stretch:
        folded = _fold_told_usual_runs(prev_stretch, run_id, aliases)
        if folded is None:
            return None, None, None
        usual_snap, last_iss, last_k = folded
        return (
            None,
            _build_has_from_usual_snapshot(
                last_iss, usual_snap, last_k, places_by_id, guardians_by_id, link_map, deleted_children, aliases
            ),
            usual_snap,
        )
    return None, None, None


def _compute_has_from_eligible(
    today_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]],
    earlier_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]],
    run_id: str,
    van_id: str,
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Build run_has from eligible today and earlier issues using creation order and read-time fold."""
    if today_eligible:
        today_eligible = sorted(today_eligible, key=lambda pair: _issue_sort_key(pair[0]))
        best_iss, best_k = today_eligible[-1]
        return _build_has_from_issue(
            best_iss, run_id, van_id, best_k, places_by_id, guardians_by_id, link_map, deleted_children, aliases
        )
    if not earlier_eligible:
        return None
    earlier_sorted = sorted(earlier_eligible, key=lambda pair: (pair[0]["date"], _issue_sort_key(pair[0])))
    folded = _fold_told_usual_runs(earlier_sorted, run_id, aliases)
    if folded is None:
        return None
    usual_snap, last_iss, last_k = folded
    return _build_has_from_usual_snapshot(
        last_iss, usual_snap, last_k, places_by_id, guardians_by_id, link_map, deleted_children, aliases
    )


def closed_state_at(
    *,
    initial_state: str | None,
    events: list[dict[str, Any]] | None,
    target_dt: datetime | None,
    exclude_undone: bool = False,
) -> str | None:
    """Return 'closed', 'open', 'undecided', or None as the day stood at target_dt (Point 14e).

    When exclude_undone=False (late, ready, miss), consider events pressed <= target_dt
    that were not undone by <= target_dt (Point 8).
    When exclude_undone=True (van_gone), ignore events undone by now (Point 7).
    """
    state = initial_state
    if not events:
        return state
    for ev in events:
        if target_dt is not None and ev["at"] > target_dt:
            continue
        if ev.get("undone"):
            if exclude_undone:
                continue
            undone_at = ev.get("undone_at")
            if target_dt is None or (undone_at is not None and undone_at <= target_dt):
                continue
        state = ev["state"]
    return state


def was_opened_from_closed(
    *,
    initial_state: str | None,
    events: list[dict[str, Any]] | None,
    target_dt: datetime | None = None,
    exclude_undone: bool = False,
) -> bool:
    """True when an active press opened a day that was closed or an undecided holiday (Point 14c)."""
    if not events:
        return False
    state = initial_state
    opened_from_closed = False
    for ev in events:
        if target_dt is not None and ev["at"] > target_dt:
            continue
        if ev.get("undone"):
            if exclude_undone:
                continue
            undone_at = ev.get("undone_at")
            if target_dt is None or (undone_at is not None and undone_at <= target_dt):
                continue
        prev = state
        state = ev["state"]
        if state == "open" and prev in ("closed", "undecided"):
            opened_from_closed = True
        elif state == "closed":
            opened_from_closed = False
    return state == "open" and opened_from_closed


def _find_closed_day_runs(
    *,
    date_str: str,
    issues: list[dict[str, Any]],
    base_runs_map: dict[str, dict[str, Any]],
    as_of: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Point 14a: runs on a closed day with a today telling holding a child, or an unanswered copy.

    With as_of, as it stood at that moment (Point 14e).
    """
    def _by_then(ts: Any) -> bool:
        return ts is not None and (as_of is None or parse_ts(ts) <= as_of)

    today_active = [
        iss
        for iss in issues
        if iss["date"] == date_str and not _by_then(iss.get("withdrawn_at"))
    ]
    if not today_active:
        return {}
    today_active.sort(key=_issue_sort_key)
    qualifying: dict[str, dict[str, Any]] = {}
    for iss in today_active:
        for rt in iss.get("runs") or ():
            rid = rt["run"]
            r_van = rt["van"]
            is_told = _by_then(iss.get("given_at")) or any(
                k["van"] == r_van and _by_then(k["at"]) for k in iss.get("known", ())
            )
            has_child = any(e.get("run") == rid for e in (iss.get("entries") or ()))
            is_unanswered_copy = (not is_told) and _by_then(iss.get("handed_at"))
            if (is_told and has_child) or is_unanswered_copy:
                teaches = (iss.get("usual_runs") or {}).get(rid) if "usual_runs" in iss else None
                base_r = base_runs_map.get(rid)
                way_t = (
                    (teaches.get("way") if isinstance(teaches, dict) else None)
                    or (base_r["way"] if base_r is not None else None)
                    or "home"
                )
                if isinstance(teaches, dict) and teaches.get("ends"):
                    ends_t = teaches["ends"]
                elif (
                    base_r is not None
                    and base_r["van"] == r_van
                    and base_r["leaves"] == rt["leaves"]
                    and base_r.get("ends")
                ):
                    ends_t = base_r["ends"]
                else:
                    ends_t = (at_kst_minute(date_str, rt["leaves"]) + timedelta(minutes=20)).strftime("%H:%M")
                qualifying[rid] = {
                    "run": rid,
                    "van": r_van,
                    "way": way_t,
                    "leaves": rt["leaves"],
                    "ends": ends_t,
                    "cancelled": True,
                }
    return qualifying


def _latest_has_and_old_before(
    run_id: str,
    van_id: str,
    date_str: str,
    period_id: str | None,
    weekday: str,
    issues: list[dict[str, Any]],
    periods: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None,
    before_dt: datetime,
    *,
    skip_earlier: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return (has, old_has) for run_id/van_id from tellings strictly before before_dt (Point 10)."""
    today_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    earlier_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for iss in issues:
        if iss.get("withdrawn_at") is not None or _issue_run_meta(iss, run_id) is None:
            continue
        if iss["date"] > date_str:
            continue
        t_dt = _issue_first_told_at(iss, van_id)
        if t_dt is None or t_dt >= before_dt:
            continue
        known_k = _issue_known_for_van(iss, van_id)
        if iss["date"] == date_str:
            today_eligible.append((iss, known_k))
        elif not skip_earlier:
            if weekday_of(iss["date"]) != weekday:
                continue
            earlier_eligible.append((iss, known_k))
    has, old_has, _ = _compute_has_and_old_from_eligible(
        today_eligible, earlier_eligible, run_id, van_id, period_id, periods,
        places_by_id, guardians_by_id, link_map, deleted_children, aliases,
    )
    return has, old_has


def _latest_eligible_issue_before(
    run_id: str,
    van_id: str,
    date_str: str,
    period_id: str | None,
    weekday: str,
    issues: list[dict[str, Any]],
    periods: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None,
    before_dt: datetime,
) -> dict[str, Any] | None:
    """Return what the driver had for run_id/van_id from tellings strictly before before_dt."""
    has, _ = _latest_has_and_old_before(
        run_id, van_id, date_str, period_id, weekday, issues, periods,
        places_by_id, guardians_by_id, link_map, deleted_children, aliases, before_dt,
    )
    return has


def _resolve_run_has_state(
    run_id: str,
    van_id: str,
    date_str: str,
    period_id: str | None,
    weekday: str,
    issues: list[dict[str, Any]],
    periods: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    *,
    aliases: dict[str, str] | None = None,
    skip_earlier: bool = False,
) -> tuple[
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
    datetime | None,
    dict[str, Any] | None,
]:
    """Compute (run_has, run_told, last_known_has, last_known_at, old_has) per DESIGN 4.4 & Point 10."""
    active_issues = [iss for iss in issues if iss.get("withdrawn_at") is None]
    today_issues = [
        iss for iss in active_issues if iss["date"] == date_str and _issue_run_meta(iss, run_id) is not None
    ]
    today_issues.sort(key=_issue_sort_key)

    told: dict[str, Any] | None = None
    if today_issues:
        latest = today_issues[-1]
        known_k = _issue_known_for_van(latest, van_id)
        if known_k is not None:
            told = {"issue": latest["issue"], "state": "known", "time": known_k["at"]}
        elif latest["given_at"] is not None:
            told = {"issue": latest["issue"], "state": "given", "time": latest["given_at"]}
        elif latest["handed_at"] is not None:
            told = {"issue": latest["issue"], "state": "handed_over", "time": latest["handed_at"]}

    today_eligible = []
    for iss in today_issues:
        known_k = _issue_known_for_van(iss, van_id)
        if iss["given_at"] is not None or known_k is not None:
            today_eligible.append((iss, known_k))

    earlier_eligible: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    if not today_eligible and not skip_earlier:
        for iss in active_issues:
            if iss["date"] >= date_str:
                continue
            if weekday_of(iss["date"]) != weekday:
                continue
            if _issue_run_meta(iss, run_id) is None:
                continue
            known_k = _issue_known_for_van(iss, van_id)
            if iss["given_at"] is not None or known_k is not None:
                earlier_eligible.append((iss, known_k))

    has, old_has, _ = _compute_has_and_old_from_eligible(
        today_eligible, earlier_eligible, run_id, van_id, period_id, periods,
        places_by_id, guardians_by_id, link_map, deleted_children, aliases,
    )

    last_known_has: dict[str, Any] | None = None
    last_known_at: datetime | None = None
    today_known = [
        (iss, _issue_known_for_van(iss, van_id))
        for iss in today_issues
        if _issue_known_for_van(iss, van_id) is not None
    ]
    if today_known:
        today_known.sort(key=lambda pair: parse_ts(pair[1]["at"]))
        best_iss, best_k = today_known[-1]
        assert best_k is not None
        last_known_has = _build_has_from_issue(
            best_iss, run_id, van_id, best_k, places_by_id, guardians_by_id, link_map, deleted_children, aliases
        )
        last_known_at = parse_ts(best_k["at"])
    elif has is not None and has["from_date"] < date_str:
        last_known_has = has
        last_known_at = parse_ts(has["time"])

    return has, told, last_known_has, last_known_at, old_has


def _find_gone_runs_for_date(
    *,
    existing_runs: dict[str, dict[str, Any]],
    date_str: str,
    period_id: str | None,
    weekday: str,
    issues: list[dict[str, Any]],
    periods: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None,
) -> dict[str, dict[str, Any]]:
    """Point 10d: runs not standing on date_str whose prior fold (b or c) still holds a child."""
    active_earlier = [
        iss
        for iss in issues
        if iss.get("withdrawn_at") is None
        and iss["date"] < date_str
        and weekday_of(iss["date"]) == weekday
    ]
    if not active_earlier:
        return {}
    active_earlier.sort(key=lambda iss: (iss["date"], _issue_sort_key(iss)))

    # Collect candidate (run_id -> vans in reverse recency order) from teaching tellings.
    vans_by_run: dict[str, list[str]] = {}
    for iss in reversed(active_earlier):
        for rt in iss.get("runs", ()):
            rid = rt["run"]
            if rid in existing_runs:
                continue
            if not _issue_teaches_for_run(iss, rid):
                continue
            teaches = (iss.get("usual_runs") or {}).get(rid) if "usual_runs" in iss else None
            iss_van = (
                teaches["van"]
                if isinstance(teaches, dict) and teaches.get("van")
                else rt.get("van")
            )
            if not iss_van:
                continue
            if iss.get("given_at") is None and _issue_known_for_van(iss, iss_van) is None:
                continue
            lst = vans_by_run.setdefault(rid, [])
            if iss_van not in lst:
                lst.append(iss_van)

    out: dict[str, dict[str, Any]] = {}
    for rid, candidate_vans in vans_by_run.items():
        for van_id in candidate_vans:
            earlier_eligible = [
                (iss, _issue_known_for_van(iss, van_id))
                for iss in active_earlier
                if _issue_run_meta(iss, rid) is not None
                and (iss.get("given_at") is not None or _issue_known_for_van(iss, van_id) is not None)
            ]
            has, old_has, snap = _compute_has_and_old_from_eligible(
                [], earlier_eligible, rid, van_id, period_id, periods,
                places_by_id, guardians_by_id, link_map, deleted_children, aliases,
            )
            goes_by = has if has is not None else old_has
            # A driver last told that the run goes with another van goes by no list of it.
            if goes_by is not None and len(goes_by["entries"]) > 0 and snap is not None and snap["van"] == van_id:
                out[rid] = {
                    "run": rid,
                    "van": snap["van"],
                    "way": snap.get("way") or "home",
                    "leaves": snap["leaves"],
                    "ends": snap.get("ends"),
                    "cancelled": True,
                }
                break
    return out


def _child_is_enrolled_on(
    child_id: str,
    date_str: str,
    enrolments: list[dict[str, Any]],
    enrolments_by_child: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[bool, set[str], bool]:
    """Return (is_enrolled, known_weekdays, has_unknown_weekdays_term) for child on date_str."""
    enrolled = False
    known_wds: set[str] = set()
    unknown_wd = False
    pool = enrolments_by_child.get(child_id, ()) if enrolments_by_child is not None else enrolments
    for en in pool:
        if en["child"] != child_id:
            continue
        if not in_date_range(date_str, en["joined"], en["left"]):
            continue
        for term in en["terms"]:
            if in_date_range(date_str, term["from"], term["to"]):
                enrolled = True
                if term["weekdays"] is None:
                    unknown_wd = True
                else:
                    known_wds.update(term["weekdays"])
    return enrolled, known_wds, unknown_wd


def _active_usual_ride(
    usual_rides: list[dict[str, Any]],
    period_id: str | None,
    weekday: str,
    way: str,
    child_id: str,
    date_str: str,
    ride_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    if period_id is None:
        return None
    if ride_index is not None:
        pool = ride_index.get((period_id, weekday, way, child_id), [])
    else:
        pool = [
            r
            for r in usual_rides
            if r["period"] == period_id
            and r["weekday"] == weekday
            and r["way"] == way
            and r["child"] == child_id
        ]
    return standing_usual_ride(pool, child_id, date_str)


def standing_usual_ride(rides: list[dict[str, Any]], child_id: str, date_str: str) -> dict[str, Any] | None:
    """The ride that counts on a date among the rides of one child, one way and one weekday.

    Of two joined numbers the kept child's own ride counts (H61 rule 18a), as in `_active_usual_ride`.
    """
    best: dict[str, Any] | None = None
    best_key: tuple[bool, str] | None = None
    for r in rides:
        if in_date_range(date_str, r["from"], r["to"]):
            r_key = (r["child"] == child_id, r["from"])
            if best_key is None or r_key >= best_key:
                best = r
                best_key = r_key
    return best


def _build_ride_index(
    usual_rides: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
) -> dict[tuple[str, str, str, str], list[dict[str, Any]]]:
    idx: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for r in usual_rides:
        cid = resolve_alias(r["child"], aliases)
        key = (r["period"], r["weekday"], r["way"], cid)
        idx.setdefault(key, []).append(r)
    return idx


def run_change_leaves_rides_without_run(
    *,
    rides: list[dict[str, Any]],
    period_id: str,
    weekday: str,
    run_id: str,
    prev_runs: list[dict[str, Any]],
) -> bool:
    """Return True if any active usual ride on (period, weekday, run) is not covered by prev_runs."""
    for r in rides:
        if r["period"] != period_id or r["weekday"] != weekday or r["mode"] != "run" or r["run"] != run_id:
            continue
        r_from, r_to = r["from"], r.get("to")
        if r_to is not None and r_to < r_from:
            continue
        ivs = sorted(
            (pr["from"], pr.get("to"))
            for pr in prev_runs
            if pr["period"] == period_id and pr["weekday"] == weekday and pr["run"] == run_id and pr["way"] == r["way"]
        )
        covered = False
        cur_s: str | None = None
        cur_e: str | None = None
        for s, e in ivs:
            if e is not None and e < s:
                continue
            if cur_s is None:
                cur_s, cur_e = s, e
            elif cur_e is None or s <= date_add_days(cur_e, 1):
                cur_e = None if (cur_e is None or e is None) else max(cur_e, e)
            else:
                cur_s, cur_e = s, e
            if cur_s <= r_from and (cur_e is None or (r_to is not None and cur_e >= r_to)):
                covered = True
                break
        if not covered:
            return True
    return False


def run_missing_for_ride(before_day: dict[str, Any], after_day: dict[str, Any], run_id: str) -> bool:
    """Return True if run_id leaves after_day while a child rides it or a non-empty list is held/handed."""
    before_run = next((r for r in before_day["runs"] if r["run"] == run_id), None)
    after_run = next((r for r in after_day["runs"] if r["run"] == run_id), None)
    if after_run is not None:
        # A run synthesized as cancelled solely because a list was told (10d/10e)
        # still counts as having left after_day when undoing its creation.
        if not (after_run.get("cancelled") and before_run is not None and not before_run.get("cancelled")):
            return False
    if any(
        (c["in"]["mode"] == "run" and c["in"]["run"] == run_id)
        or (c["home"]["mode"] == "run" and c["home"]["run"] == run_id)
        for c in before_day["children"]
    ):
        return True
    r = before_run
    if r is None:
        return False
    has = r.get("has")
    if has is not None and has.get("entries"):
        return True
    has_time = parse_ts(has["time"]) if has is not None else None
    return any(
        iss.get("withdrawn_at") is None
        and iss.get("handed_at") is not None
        and iss.get("given_at") is None
        and _issue_known_for_van(iss, r["van"]) is None
        and (has_time is None or parse_ts(iss["handed_at"]) > has_time)
        and any(e["run"] == run_id for e in iss.get("entries", ()))
        for iss in before_day.get("issues", ())
    )


def _day_runs_for_date(
    period_id: str | None,
    weekday: str,
    usual_runs: list[dict[str, Any]],
    run_day_overrides: list[dict[str, Any]],
    date_str: str,
    cutoff_ts: datetime | None,
    *,
    exclude_undone: bool = True,
) -> dict[str, dict[str, Any]]:
    """Build the map of run_id -> run definition for date_str with dated usual runs and overrides."""
    runs: dict[str, dict[str, Any]] = {}
    if period_id is not None:
        best_from: dict[str, str] = {}
        for ur in usual_runs:
            if ur["period"] != period_id or ur["weekday"] != weekday:
                continue
            r_from = ur.get("from", "0001-01-01")
            r_to = ur.get("to")
            if not in_date_range(date_str, r_from, r_to):
                continue
            rid = ur["run"]
            if rid not in best_from or r_from >= best_from[rid]:
                best_from[rid] = r_from
                runs[rid] = {
                    "run": rid,
                    "van": ur["van"],
                    "way": ur["way"],
                    "leaves": ur["leaves"],
                    "ends": ur["ends"],
                    "cancelled": False,
                }
    if cutoff_ts is not None and not exclude_undone:
        overrides = [
            ov
            for ov in run_day_overrides
            if ov["date"] == date_str
            and ov["at"] <= cutoff_ts
            and (
                not ov.get("undone")
                or (ov.get("undone_at") is not None and ov["undone_at"] > cutoff_ts)
            )
        ]
    else:
        overrides = [ov for ov in run_day_overrides if ov["date"] == date_str and not ov.get("undone")]
        if cutoff_ts is not None:
            overrides = [ov for ov in overrides if ov["at"] <= cutoff_ts]
    overrides.sort(key=lambda ov: (ov["at"], ov["seq"]))
    for ov in overrides:
        rid = ov["run"]
        kind = ov["kind"]
        runs[rid] = {
            "run": rid,
            "van": ov["van"],
            "way": ov["way"],
            "leaves": ov["leaves"],
            "ends": ov["ends"],
            "cancelled": kind == "cancelled",
        }
    return runs


def _resolve_child_day_state(
    child_id: str,
    date_str: str,
    period_id: str | None,
    weekday: str,
    now_dt: datetime,
    cutoff_ts: datetime | None,
    usual_rides: list[dict[str, Any]],
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    enrolments: list[dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    runs_map: dict[str, dict[str, Any]],
    fresh_rides: dict[tuple[str, str, str, str], datetime],
    reference_today: str | None = None,
    is_provisional: bool = False,
    ride_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] | None = None,
    enrolments_by_child: dict[str, list[dict[str, Any]]] | None = None,
    changes_by_child: dict[str, list[dict[str, Any]]] | None = None,
    arrivals_by_child: dict[str, list[dict[str, Any]]] | None = None,
    exclude_undone: bool = False,
) -> dict[str, Any] | None:
    """Compute one child's resolved day state (or None if not part of this day)."""
    enrolled, known_wds, _ = _child_is_enrolled_on(child_id, date_str, enrolments, enrolments_by_child)
    has_any_enrolment = (
        bool(enrolments_by_child.get(child_id))
        if enrolments_by_child is not None
        else any(en["child"] == child_id for en in enrolments)
    )
    usual_in = _active_usual_ride(usual_rides, period_id, weekday, "in", child_id, date_str, ride_index)
    usual_home = _active_usual_ride(usual_rides, period_id, weekday, "home", child_id, date_str, ride_index)

    raw_changes = (
        changes_by_child.get(child_id, [])
        if changes_by_child is not None
        else [ch for ch in day_changes if ch["date"] == date_str and ch["child"] == child_id]
    )
    # Rule 7 vs Rule 8: only van_gone drops presses undone after cutoff_ts.
    if exclude_undone:
        c_changes = sorted(raw_changes, key=lambda ch: (ch["at"], ch["seq"]))
        c_changes = _cancel_undone_day_changes(c_changes)
        if cutoff_ts is not None:
            c_changes = [ch for ch in c_changes if ch["at"] <= cutoff_ts]
    else:
        c_changes = [ch for ch in raw_changes if cutoff_ts is None or ch["at"] <= cutoff_ts]
        c_changes.sort(key=lambda ch: (ch["at"], ch["seq"]))
        c_changes = _cancel_undone_day_changes(c_changes)

    # Point 18a: for two changes of the same aspect on one day, the kept child's own holds;
    # the merged child's counts only where the kept child has none.
    kept_aspects = {
        (ch["aspect"], ch.get("way"))
        for ch in c_changes
        if ch.get("_orig_child", ch["child"]) == child_id
    }
    if kept_aspects and any(ch.get("_orig_child", ch["child"]) != child_id for ch in c_changes):
        c_changes = [
            ch
            for ch in c_changes
            if ch.get("_orig_child", ch["child"]) == child_id
            or (ch["aspect"], ch.get("way")) not in kept_aspects
        ]

    raw_arrivals = (
        arrivals_by_child.get(child_id, [])
        if arrivals_by_child is not None
        else [ar for ar in arrivals if ar["date"] == date_str and ar["child"] == child_id]
    )
    if exclude_undone:
        # Rule 7 (van_gone only): an undo of `came` by now leaves the child as if `came` was never pressed.
        explicit_undone_came = {
            ar["undo_of"] for ar in raw_arrivals if ar.get("press_action") == "undo" and ar.get("undo_of")
        }
        c_arrivals = [
            ar
            for ar in raw_arrivals
            if (cutoff_ts is None or ar["at"] <= cutoff_ts)
            and ar.get("press") not in explicit_undone_came
            and ar.get("undo_of") not in explicit_undone_came
        ]
    else:
        # Rule 8: every other look back sees only undos made at or before cutoff_ts.
        in_window_arrivals = [ar for ar in raw_arrivals if cutoff_ts is None or ar["at"] <= cutoff_ts]
        explicit_undone_came = {
            ar["undo_of"] for ar in in_window_arrivals if ar.get("press_action") == "undo" and ar.get("undo_of")
        }
        c_arrivals = [
            ar
            for ar in in_window_arrivals
            if ar.get("press") not in explicit_undone_came
            and ar.get("undo_of") not in explicit_undone_came
        ]
    c_arrivals.sort(key=lambda ar: (ar["at"], ar["seq"]))
    undone_arrival_ids = {ar["arrival_press"] for ar in c_arrivals if ar["kind"] == "came_undo"}
    active_came = [ar for ar in c_arrivals if ar["kind"] == "came" and ar["press"] not in undone_arrival_ids]
    latest_came = active_came[-1] if active_came else None

    has_ride_on_day = (usual_in is not None) or (usual_home is not None)
    has_standing_ride = (
        (usual_in is not None and usual_in["mode"] != "none")
        or (usual_home is not None and usual_home["mode"] != "none")
    )
    has_wd_enrolment = weekday in known_wds
    has_day_activity = bool(c_changes) or (latest_came is not None)

    if not (enrolled or has_standing_ride or has_day_activity or is_provisional or not has_any_enrolment):
        return None

    def _init_way(ur: dict[str, Any] | None) -> dict[str, Any]:
        if ur is None:
            return {
                "mode": "none",
                "run": None,
                "stop": None,
                "receive": {"kind": "not_known", "source": "none"},
                "source": "none",
                "fresh": False,
                "changed_at": None,
                "at": None,
            }
        fresh = period_id is not None and (period_id, weekday, ur["way"], child_id) in fresh_rides
        return {
            "mode": ur["mode"],
            "run": ur["run"],
            "stop": ur["stop"],
            "receive": _expand_receiver(child_id, ur["receive"], guardians_by_id, link_map),
            "source": ur["source"],
            "fresh": fresh,
            "changed_at": None,
            "at": ur.get("at"),
        }

    way_in = _init_way(usual_in)
    way_home = _init_way(usual_home)

    pressed_absent = False
    absent_at: datetime | None = None
    today_only: set[str] = set()

    for ch in c_changes:
        aspect = ch["aspect"]
        if aspect == "presence":
            if ch["value"] == "absent":
                pressed_absent = True
                absent_at = ch["at"]
            else:
                pressed_absent = False
                absent_at = None
            today_only.add("presence")
        elif aspect in ("way_in", "way_home"):
            target = way_in if aspect == "way_in" else way_home
            val = ch["value"]
            target["mode"] = val["mode"]
            target["run"] = val.get("run")
            if "stop" in val:
                target["stop"] = val["stop"]
            if "receive" in val:
                target["receive"] = _expand_receiver(
                    child_id, val["receive"], guardians_by_id, link_map, source="today_correction"
                )
            if "at" in val:
                target["at"] = val["at"]
            target["source"] = "today_correction"
            target["fresh"] = False
            target["changed_at"] = ch["at"]
            today_only.add(aspect)
        elif aspect == "receiver":
            target = way_home if ch.get("way", "home") == "home" else way_in
            target["receive"] = _expand_receiver(
                child_id, ch["value"], guardians_by_id, link_map, source="today_correction"
            )
            target["changed_at"] = ch["at"]
            today_only.add("receiver")
        elif aspect == "stop":
            target = way_home if ch.get("way", "home") == "home" else way_in
            target["stop"] = ch["value"]
            target["changed_at"] = ch["at"]
            today_only.add("stop")

    here_but_absent = False
    if pressed_absent and latest_came is not None:
        here_but_absent = True
        presence = "came"
        effective_absent = False
        effective_in_absent = True
        if way_in["changed_at"] is not None and absent_at is not None and way_in["changed_at"] > absent_at:
            effective_in_absent = False
    elif pressed_absent:
        presence = "absent"
        effective_absent = True
        effective_in_absent = True
    elif latest_came is not None:
        presence = "came"
        effective_absent = False
        effective_in_absent = False
    else:
        effective_absent = False
        effective_in_absent = False
        in_run_info = runs_map.get(way_in["run"]) if way_in["mode"] == "run" and way_in["run"] else None
        today_ref = reference_today if reference_today is not None else to_kst_date(now_dt)
        if in_run_info is not None and not in_run_info["cancelled"]:
            in_phase = compute_run_phase(
                date_str, in_run_info["leaves"], in_run_info["ends"], now_dt, way="in"
            )
            if in_phase == "gone":
                presence = "on_the_way"
            elif in_phase == "over":
                presence = "not_known_yet"
            else:
                presence = "expected"
        elif date_str < today_ref and (has_ride_on_day or has_wd_enrolment):
            presence = "not_known_yet"
        else:
            presence = "expected"

    in_cancelled = (
        way_in["mode"] == "run"
        and way_in["run"] is not None
        and (way_in["run"] not in runs_map or runs_map[way_in["run"]]["cancelled"])
    )
    home_cancelled = (
        way_home["mode"] == "run"
        and way_home["run"] is not None
        and (way_home["run"] not in runs_map or runs_map[way_home["run"]]["cancelled"])
    )

    display_in = {"mode": "none", "run": None} if in_cancelled else {"mode": way_in["mode"], "run": way_in["run"]}
    display_home = {"mode": "none", "run": None} if home_cancelled else {"mode": way_home["mode"], "run": way_home["run"]}

    active_in_run = None if (effective_in_absent or in_cancelled or display_in["mode"] != "run") else display_in["run"]
    active_home_run = None if (effective_absent or home_cancelled or display_home["mode"] != "run") else display_home["run"]

    stop_id = way_home["stop"]
    stop_obj = (
        {"id": stop_id, "label": places_by_id[stop_id]["label"]}
        if stop_id is not None and stop_id in places_by_id
        else None
    )

    return {
        "child": child_id,
        "presence": presence,
        "came_at": format_ts(latest_came["at"]) if latest_came is not None else None,
        "came_press": latest_came["press"] if latest_came is not None else None,
        "in": display_in,
        "home": display_home,
        "way_in": way_in,
        "way_home": way_home,
        "active_in_run": active_in_run,
        "active_home_run": active_home_run,
        "stop": stop_obj,
        "receive": way_home["receive"],
        "today_only": sorted(today_only),
        "fresh": bool(way_in["fresh"] or way_home["fresh"]),
        "here_but_absent": here_but_absent,
        "effective_absent": effective_absent,
        "effective_in_absent": effective_in_absent,
        "in_cancelled": in_cancelled,
        "expected_today": has_ride_on_day or has_wd_enrolment or has_day_activity,
    }


def compute_usual_run_view(
    *,
    run_id: str,
    date_str: str,
    academy: dict[str, Any],
    usual_runs: list[dict[str, Any]],
    usual_rides: list[dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None = None,
    mask_not_called: bool = True,
) -> dict[str, Any] | None:
    """Compute the usual list of run_id on date_str without exceptions or overrides."""
    period = period_for_date(academy["periods"], date_str)
    period_id = period["period"] if period is not None else None
    if period_id is None:
        return None
    weekday = weekday_of(date_str)
    runs_map = _day_runs_for_date(period_id, weekday, usual_runs, [], date_str, None)
    rinfo = runs_map.get(run_id)
    if rinfo is None:
        return None
    way = rinfo["way"]
    guardians_by_id = {g["person"]: g for g in academy["guardians"]}
    places_by_id = {p["place"]: p for p in academy["places"]}
    link_map = _guardian_link_map(academy["child_guardians"], aliases)
    ride_index = _build_ride_index(usual_rides, aliases)
    entries: list[dict[str, Any]] = []
    for c in sorted(academy["children"], key=lambda x: x["child"]):
        cid = c["child"]
        if cid in deleted_children or (aliases and cid in aliases):
            continue
        ur = _active_usual_ride(usual_rides, period_id, weekday, way, cid, date_str, ride_index)
        if ur is None or ur["mode"] != "run" or ur["run"] != run_id:
            continue
        stop_id = ur["stop"]
        stop_obj = (
            {"id": stop_id, "label": places_by_id[stop_id]["label"]}
            if stop_id is not None and stop_id in places_by_id
            else None
        )
        rec = _expand_receiver(cid, ur["receive"], guardians_by_id, link_map)
        if mask_not_called and way == "home":
            rec = _mask_not_called_receiver(cid, rec, link_map)
        item: dict[str, Any] = {
            "child": cid,
            "stop": stop_obj,
            "receive": rec,
            "source": ur["source"],
            "fresh": False,
        }
        if ur.get("at") is not None:
            item["at"] = ur["at"]
        entries.append(item)
    return {
        "run": run_id,
        "van": rinfo["van"],
        "way": rinfo["way"],
        "leaves": rinfo["leaves"],
        "ends": rinfo["ends"],
        "entries": entries,
    }


def _compute_run_entries_from_states(
    run_info: dict[str, Any],
    child_states: dict[str, dict[str, Any]],
    link_map: dict[tuple[str, str], dict[str, Any]],
    places_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Pure function: list(run, day) from resolved child states (masks not-called receivers on way home)."""
    if run_info["cancelled"]:
        return []
    rid = run_info["run"]
    way = run_info["way"]
    entries: list[dict[str, Any]] = []
    for cid in sorted(child_states.keys()):
        st = child_states[cid]
        if way == "in" and st["active_in_run"] == rid:
            w = st["way_in"]
        elif way == "home" and st["active_home_run"] == rid:
            w = st["way_home"]
        else:
            continue
        stop_id = w["stop"]
        stop_obj = (
            {"id": stop_id, "label": places_by_id[stop_id]["label"]}
            if stop_id is not None and stop_id in places_by_id
            else None
        )
        receive = _mask_not_called_receiver(cid, w["receive"], link_map) if way == "home" else w["receive"]
        entry: dict[str, Any] = {
            "child": cid,
            "stop": stop_obj,
            "receive": receive,
            "source": w["source"],
            "fresh": w["fresh"],
        }
        if w.get("at") is not None:
            entry["at"] = w["at"]
        entries.append(entry)
    return entries


def _build_ready_run(
    run_info: dict[str, Any],
    van_number: str,
    ready_at_dt: datetime,
    phase: str,
    snapshot_entries: list[dict[str, Any]],
    current_entries: list[dict[str, Any]],
    children_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    snap_ids = [e["child"] for e in snapshot_entries]
    curr_ids = [e["child"] for e in current_entries]
    snap_set = set(snap_ids)
    curr_set = set(curr_ids)

    changed_since: list[dict[str, Any]] = []
    for cid in snap_ids:
        if cid not in curr_set and cid in children_by_id:
            c = children_by_id[cid]
            changed_since.append({"child": cid, "label": c["label"], "tell": c["tell"], "change": "out"})
    for cid in curr_ids:
        if cid not in snap_set and cid in children_by_id:
            c = children_by_id[cid]
            changed_since.append({"child": cid, "label": c["label"], "tell": c["tell"], "change": "in"})

    return {
        "run": run_info["run"],
        "van": run_info["van"],
        "number": van_number,
        "leaves": run_info["leaves"],
        "phase": phase,
        "ready_at": format_ts(ready_at_dt),
        "children": [
            {
                "child": e["child"],
                "label": children_by_id[e["child"]]["label"],
                "tell": children_by_id[e["child"]]["tell"],
            }
            for e in snapshot_entries
            if e["child"] in children_by_id
        ],
        "changed_since": changed_since,
    }


def compute_same_child_proposals(
    children: list[dict[str, Any]],
    guardians_by_id: dict[str, dict[str, Any]],
    child_guardians: list[dict[str, Any]],
    deleted_children: set[str],
    now_dt: datetime,
    *,
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Propose same_child/1 when name AND guardian phone both agree with exactly one child."""
    phones_by_child: dict[str, set[str]] = {}
    for cg in child_guardians:
        cid = resolve_alias(cg["child"], aliases)
        g = guardians_by_id.get(cg["person"])
        if g is not None and g["phone"]:
            phones_by_child.setdefault(cid, set()).add(g["phone"])

    active = [
        c
        for c in children
        if c["child"] not in deleted_children and (not aliases or c["child"] not in aliases)
    ]
    proposals: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for c1 in active:
        if not c1["provisional"]:
            continue
        p1 = phones_by_child.get(c1["child"], set())
        if not p1:
            continue
        matches = [
            c2
            for c2 in active
            if c2["child"] != c1["child"]
            and c2["label"] == c1["label"]
            and (p1 & phones_by_child.get(c2["child"], set()))
        ]
        if len(matches) == 1:
            other = matches[0]
            pair = tuple(sorted((c1["child"], other["child"])))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            proposals.append(
                {
                    "proposal": f"prop_sc_{pair[0]}_{pair[1]}",
                    "kind": "same_child",
                    "child": c1["child"],
                    "other_child": other["child"],
                    "created_at": format_ts(now_dt),
                    "outcome": None,
                }
            )
    return proposals


def compute_day(
    *,
    date_str: str,
    now_dt: datetime,
    gen: int,
    version: int,
    academy: dict[str, Any],
    day_changes: list[dict[str, Any]],
    run_day_overrides: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    issues: list[dict[str, Any]],
    choices: list[dict[str, Any]],
    weekday_states: dict[tuple[str, str], dict[str, str]],
    usual_rides: list[dict[str, Any]],
    usual_runs: list[dict[str, Any]],
    enrolments: list[dict[str, Any]],
    deleted_children: set[str],
    fresh_rides: dict[tuple[str, str, str, str], datetime],
    late_minutes: int = 20,
    ready_minutes: int = 10,
    reference_today: str | None = None,
    arrivals_used: bool = False,
    aliases: dict[str, str] | None = None,
    alias_times: dict[str, datetime] | None = None,
    day_presses: list[dict[str, Any]] | None = None,
    snapshot_at_fn: Any = None,
    periods_at_fn: Any = None,
    cutoff_ts: datetime | None = None,
    closed_day_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute the full day_answer purely from facts and plan rows."""
    weekday = weekday_of(date_str)
    periods = academy["periods"]
    period = period_for_date(periods, date_str)
    period_id = period["period"] if period is not None else None

    closed = None
    for cd in academy["closed_days"]:
        if cd["date"] == date_str:
            closed = dict(cd)
            break

    if closed_day_events:
        initial_closed_state: str | None = closed_day_events[0].get("prev_state")
    else:
        initial_closed_state = closed["state"] if closed is not None else None
    is_closed_now = closed is not None and closed["state"] == "closed"
    opened_from_closed = (
        False
        if is_closed_now
        else was_opened_from_closed(
            initial_state=initial_closed_state,
            events=closed_day_events,
            target_dt=None,
        )
    )

    plan = {"in": "draft", "home": "draft"}
    if period_id is not None and (period_id, weekday) in weekday_states:
        ws = weekday_states[(period_id, weekday)]
        plan = {"in": ws["in"], "home": ws["home"]}

    # Filter day's issues (strip internal fields like _seq, withdrawn_at, _press)
    day_issues: list[dict[str, Any]] = []
    for iss in issues:
        if iss["date"] != date_str or iss.get("withdrawn_at") is not None:
            continue
        day_issues.append(
            {
                "issue": iss["issue"],
                "runs": iss["runs"],
                "date": iss["date"],
                "entries": iss["entries"],
                "text": iss["text"],
                "handed_at": iss["handed_at"],
                "given_at": iss["given_at"],
                "known": [
                    {"van": k["van"], "at": k["at"], "how": k["how"]}
                    for k in iss["known"]
                ],
                "by": iss["by"],
                "out": iss["out"],
                "in": iss["in"],
            }
        )

    open_choices_raw = [c for c in choices if c["date"] == date_str and not c["settled"]]
    children_by_id = {
        c["child"]: c
        for c in academy["children"]
        if c["child"] not in deleted_children and (not aliases or c["child"] not in aliases)
    }
    guardians_by_id = {g["person"]: g for g in academy["guardians"]}
    places_by_id = {p["place"]: p for p in academy["places"]}
    vehicles_by_id = {v["van"]: v for v in academy["vehicles"]}
    link_map = _guardian_link_map(academy["child_guardians"], aliases)

    eff_cutoff = cutoff_ts
    ride_index = _build_ride_index(usual_rides, aliases)
    enrolments_by_child: dict[str, list[dict[str, Any]]] = {}
    for en in enrolments:
        cid = resolve_alias(en["child"], aliases)
        enrolments_by_child.setdefault(cid, []).append(
            dict(en, child=cid) if cid != en["child"] else en
        )
    raw_today_changes = sorted(
        (
            dict(ch, child=resolve_alias(ch["child"], aliases), _orig_child=ch["child"])
            if resolve_alias(ch["child"], aliases) != ch["child"]
            else ch
            for ch in day_changes
            if ch["date"] == date_str and (eff_cutoff is None or ch["at"] <= eff_cutoff)
        ),
        key=lambda ch: (ch["at"], ch["seq"]),
    )
    raw_changes_by_child: dict[str, list[dict[str, Any]]] = {}
    for item in raw_today_changes:
        raw_changes_by_child.setdefault(item["child"], []).append(item)
    today_changes = _cancel_undone_day_changes(raw_today_changes, aliases=aliases)
    changes_by_child: dict[str, list[dict[str, Any]]] = {}
    for item in today_changes:
        changes_by_child.setdefault(item["child"], []).append(item)
    raw_today_arrivals = [
        dict(ar, child=resolve_alias(ar["child"], aliases))
        if resolve_alias(ar["child"], aliases) != ar["child"]
        else ar
        for ar in arrivals
        if ar["date"] == date_str and (eff_cutoff is None or ar["at"] <= eff_cutoff)
    ]
    raw_arrivals_by_child: dict[str, list[dict[str, Any]]] = {}
    for item in raw_today_arrivals:
        raw_arrivals_by_child.setdefault(item["child"], []).append(item)
    explicit_undone_came = {
        ar["undo_of"] for ar in raw_today_arrivals if ar.get("press_action") == "undo" and ar.get("undo_of")
    }
    arrivals_by_child: dict[str, list[dict[str, Any]]] = {}
    today_arrivals: list[dict[str, Any]] = []
    for item in raw_today_arrivals:
        if item.get("press") in explicit_undone_came or item.get("undo_of") in explicit_undone_came:
            continue
        today_arrivals.append(item)
        arrivals_by_child.setdefault(item["child"], []).append(item)

    runs_map = _day_runs_for_date(
        period_id, weekday, usual_runs, run_day_overrides, date_str, eff_cutoff
    )

    # Confirmed closed day: nobody is expected (DESIGN 3.1).
    # Point 14a/b: runs with a today telling holding a child, or an unanswered copy,
    # still stand as cancelled and ask by the table; otherwise nothing stands or asks.
    base_runs_map = runs_map
    closed_day_runs: dict[str, dict[str, Any]] = (
        _find_closed_day_runs(date_str=date_str, issues=issues, base_runs_map=base_runs_map)
        if is_closed_now
        else {}
    )
    if is_closed_now:
        wanted_cids = {
            resolve_alias(c["child"], aliases)
            for c in open_choices_raw
            if c.get("child") is not None
        }
        closed_states = resolve_child_day_states(
            date_str=date_str,
            period_id=period_id,
            weekday=weekday,
            now_dt=now_dt,
            cutoff_ts=eff_cutoff,
            children=[children_by_id[k] for k in sorted(children_by_id.keys())],
            deleted_children=deleted_children,
            usual_runs=usual_runs,
            run_day_overrides=run_day_overrides,
            usual_rides=usual_rides,
            day_changes=today_changes,
            arrivals=today_arrivals,
            enrolments=enrolments,
            places_by_id=places_by_id,
            guardians_by_id=guardians_by_id,
            link_map=link_map,
            fresh_rides=fresh_rides,
            reference_today=reference_today,
            aliases=aliases,
            ride_index=ride_index,
            enrolments_by_child=enrolments_by_child,
            changes_by_child=changes_by_child,
            arrivals_by_child=arrivals_by_child,
            runs_map=runs_map,
            only_children=wanted_cids,
        )
        day_choices = [
            _format_day_choice(
                c,
                child_states=closed_states,
                usual_rides=usual_rides,
                period_id=period_id,
                date_str=date_str,
                day_changes=today_changes,
                arrivals=today_arrivals,
                aliases=aliases,
                ride_index=ride_index,
                children_by_id=children_by_id,
            )
            for c in open_choices_raw
        ]
        if not closed_day_runs:
            return {
                "contract": CONTRACT_VERSION,
                "date": date_str,
                "weekday": weekday,
                "period": period_id,
                "closed": closed,
                "plan": plan,
                "gen": gen,
                "version": version,
                "runs": [],
                "children": [],
                "attention": [],
                "issues": day_issues,
                "proposals": [],
                "choices": day_choices,
                "unknown_self_count": 0,
                "ready_now": [],
                "presses": list(day_presses) if day_presses is not None else [],
            }

    today_overrides = [ov for ov in run_day_overrides if ov["date"] == date_str and (eff_cutoff is None or ov["at"] <= eff_cutoff)]

    if is_closed_now:
        child_states = {}
        day_arrivals_used = False
    else:
        child_states = resolve_child_day_states(
            date_str=date_str,
            period_id=period_id,
            weekday=weekday,
            now_dt=now_dt,
            cutoff_ts=eff_cutoff,
            children=[children_by_id[k] for k in sorted(children_by_id.keys())],
            deleted_children=deleted_children,
            usual_runs=usual_runs,
            run_day_overrides=run_day_overrides,
            usual_rides=usual_rides,
            day_changes=today_changes,
            arrivals=today_arrivals,
            enrolments=enrolments,
            places_by_id=places_by_id,
            guardians_by_id=guardians_by_id,
            link_map=link_map,
            fresh_rides=fresh_rides,
            reference_today=reference_today,
            aliases=aliases,
            ride_index=ride_index,
            enrolments_by_child=enrolments_by_child,
            changes_by_child=changes_by_child,
            arrivals_by_child=arrivals_by_child,
            runs_map=runs_map,
        )

        day_choices = [
            _format_day_choice(
                c,
                child_states=child_states,
                usual_rides=usual_rides,
                period_id=period_id,
                date_str=date_str,
                day_changes=today_changes,
                arrivals=today_arrivals,
                aliases=aliases,
                ride_index=ride_index,
                children_by_id=children_by_id,
            )
            for c in open_choices_raw
        ]

        day_arrivals_used = arrivals_used or bool(today_arrivals)

    # Cache historical run views computed via snapshot_at_fn (keyed by cutoff datetime and exclude_undone)
    snap_cache: dict[tuple[datetime, bool], dict[str, dict[str, Any]]] = {}

    def _run_views_at(target_dt: datetime, *, exclude_undone: bool = False) -> dict[str, dict[str, Any]]:
        ckey = (target_dt, exclude_undone)
        cached = snap_cache.get(ckey)
        if cached is not None:
            return cached
        # Point 14e: every look back sees the day as it stood then (closed -> no standing runs).
        if (closed_day_events or initial_closed_state is not None) and (
            closed_state_at(
                initial_state=initial_closed_state,
                events=closed_day_events,
                target_dt=target_dt,
                exclude_undone=exclude_undone,
            )
            == "closed"
        ):
            snap_cache[ckey] = {}
            return {}
        if snapshot_at_fn is not None:
            views = snapshot_at_fn(date_str, target_dt, exclude_undone=exclude_undone)
        else:
            s_runs_map = _day_runs_for_date(
                period_id, weekday, usual_runs, today_overrides, date_str, target_dt, exclude_undone=exclude_undone
            )
            s_states: dict[str, dict[str, Any]] = {}
            for cid in sorted(children_by_id.keys()):
                sst = _resolve_child_day_state(
                    cid,
                    date_str,
                    period_id,
                    weekday,
                    target_dt,
                    target_dt,
                    usual_rides,
                    raw_today_changes,
                    raw_today_arrivals,
                    enrolments,
                    places_by_id,
                    guardians_by_id,
                    link_map,
                    s_runs_map,
                    fresh_rides,
                    reference_today=reference_today,
                    is_provisional=bool(children_by_id[cid]["provisional"]),
                    ride_index=ride_index,
                    enrolments_by_child=enrolments_by_child,
                    changes_by_child=raw_changes_by_child,
                    arrivals_by_child=raw_arrivals_by_child,
                    exclude_undone=exclude_undone,
                )
                if sst is not None:
                    s_states[cid] = sst
            views = {}
            for srid, srinfo in s_runs_map.items():
                views[srid] = {
                    "run": srid,
                    "van": srinfo["van"],
                    "way": srinfo["way"],
                    "leaves": srinfo["leaves"],
                    "ends": srinfo["ends"],
                    "cancelled": srinfo["cancelled"],
                    "entries": _compute_run_entries_from_states(
                        srinfo, s_states, link_map, places_by_id
                    ),
                }
        snap_cache[ckey] = views
        return views

    def _run_view_at(rid: str, target_dt: datetime, fallback_way: str, *, exclude_undone: bool = False) -> dict[str, Any]:
        views = _run_views_at(target_dt, exclude_undone=exclude_undone)
        return views.get(
            rid,
            {
                "run": rid,
                "van": "",
                "way": fallback_way,
                "leaves": "00:00",
                "ends": None,
                "cancelled": False,
                "entries": [],
            },
        )

    if is_closed_now:
        runs_map = closed_day_runs
    else:
        # Point 10d: include runs that do not stand on date_str when what the driver goes by
        # from earlier days still holds a child.
        gone_runs = _find_gone_runs_for_date(
            existing_runs=runs_map,
            date_str=date_str,
            period_id=period_id,
            weekday=weekday,
            issues=issues,
            periods=periods,
            places_by_id=places_by_id,
            guardians_by_id=guardians_by_id,
            link_map=link_map,
            deleted_children=deleted_children,
            aliases=aliases,
        )
        if gone_runs:
            runs_map = dict(runs_map)
            runs_map.update(gone_runs)

        # Point 10e: include any run told today (e.g. a list_handed copied before a period change
        # and given/known afterwards) even if it has no prior telling from earlier days.
        for iss in issues:
            if iss.get("withdrawn_at") is not None or iss["date"] != date_str:
                continue
            for rt in iss.get("runs", ()):
                rid = rt["run"]
                if rid in runs_map:
                    continue
                r_van = rt["van"]
                if iss.get("given_at") is None and _issue_known_for_van(iss, r_van) is None:
                    continue
                teaches = (iss.get("usual_runs") or {}).get(rid) if "usual_runs" in iss else None
                way_t = teaches.get("way") if isinstance(teaches, dict) else None
                ends_t = teaches.get("ends") if isinstance(teaches, dict) else None
                if not ends_t:
                    ends_t = (at_kst_minute(date_str, rt["leaves"]) + timedelta(minutes=20)).strftime("%H:%M")
                runs_map = dict(runs_map)
                runs_map[rid] = {
                    "run": rid,
                    "van": r_van,
                    "way": way_t or "home",
                    "leaves": rt["leaves"],
                    "ends": ends_t,
                    "cancelled": True,
                }

    # Compute runs
    run_objs: list[dict[str, Any]] = []
    ready_now: list[dict[str, Any]] = []
    child_home_run_phases: dict[str, str] = {}
    van_gone_pairs: list[tuple[str, str]] = []

    for rid in sorted(runs_map.keys(), key=lambda r: (runs_map[r]["leaves"], r)):
        rinfo = runs_map[rid]
        way = rinfo["way"]
        van_id = rinfo["van"]
        van_obj = vehicles_by_id.get(van_id, {"van": van_id, "number": van_id, "seats": None})
        phase = compute_run_phase(
            date_str,
            rinfo["leaves"],
            rinfo["ends"],
            now_dt,
            way=way,
            late_minutes=late_minutes,
            ready_minutes=ready_minutes,
        )
        entries = _compute_run_entries_from_states(rinfo, child_states, link_map, places_by_id)
        if way == "home":
            for e in entries:
                child_home_run_phases[e["child"]] = phase

        has, told, last_known_has, last_known_at, old_has = _resolve_run_has_state(
            rid,
            van_id,
            date_str,
            period_id,
            weekday,
            issues,
            periods,
            places_by_id,
            guardians_by_id,
            link_map,
            deleted_children,
            aliases=aliases,
            skip_earlier=opened_from_closed,
        )
        has_time_dt = parse_ts(has["time"]) if has is not None else None
        for e in entries:
            if e["fresh"] and period_id is not None:
                conf_dt = fresh_rides.get((period_id, weekday, way, e["child"]))
                if conf_dt is not None and has_time_dt is not None and has_time_dt >= conf_dt:
                    e["fresh"] = False

        def _differs_from(target: dict[str, Any] | None) -> bool:
            return entries_differ(
                entries,
                rinfo["leaves"],
                target,
                computed_van=van_id,
                cancelled=rinfo["cancelled"],
                date_str=date_str,
            )

        if opened_from_closed and has is None:
            # Point 14c: driver takes an opened closed day for a holiday; empty runs stay quiet.
            differs = len(entries) > 0
        else:
            differs = _list_differs_from_has(
                entries,
                rinfo["leaves"],
                has,
                old_has,
                computed_van=van_id,
                cancelled=rinfo["cancelled"],
                date_str=date_str,
            )
        leave_dt = at_kst_minute(date_str, rinfo["leaves"])
        late_window_start = leave_dt - timedelta(minutes=late_minutes)

        computed_at_cutoff = _run_views_at(late_window_start).get(rid)
        closed_at_cutoff = (
            closed_state_at(
                initial_state=initial_closed_state,
                events=closed_day_events,
                target_dt=late_window_start,
                exclude_undone=False,
            )
            if (closed_day_events or initial_closed_state is not None)
            else None
        )
        given_before_cutoff, _old_before_cutoff = _latest_has_and_old_before(
            rid, van_id, date_str, period_id, weekday, issues, periods,
            places_by_id, guardians_by_id, link_map, deleted_children, aliases,
            late_window_start,
            skip_earlier=opened_from_closed or (closed_at_cutoff == "closed" and not is_closed_now),
        )
        told_since = [
            (ft, _build_has_from_issue(
                iss, rid, van_id, _issue_known_for_van(iss, van_id),
                places_by_id, guardians_by_id, link_map, deleted_children, aliases,
            ))
            for iss in issues
            if iss["date"] == date_str
            and iss.get("withdrawn_at") is None
            and _issue_run_meta(iss, rid) is not None
            and (ft := _issue_first_told_at(iss, van_id)) is not None
            and ft >= late_window_start
        ]
        today_other_told_at = [
            ft
            for iss in issues
            if iss["date"] == date_str
            and iss.get("withdrawn_at") is None
            and _issue_run_meta(iss, rid) is not None
            and (ft := _issue_first_told_at(iss, van_id)) is not None
            and _differs_from(_build_has_from_issue(
                iss, rid, van_id, _issue_known_for_van(iss, van_id),
                places_by_id, guardians_by_id, link_map, deleted_children, aliases,
            ))
        ]
        other_told_at = [ft for ft, text in told_since if _differs_from(text)]
        changed_since_cutoff = (
            len(entries) > 0 if computed_at_cutoff is None else _differs_from(computed_at_cutoff)
        )
        late = changed_since_cutoff or bool(other_told_at)
        # What he was known to know holds only until he is told something else (on any day, before or after cutoff).
        settled = (
            last_known_has is not None
            and not _differs_from(last_known_has)
            and not any(ft > last_known_at for ft in today_other_told_at)
        ) or (
            given_before_cutoff is not None and not _differs_from(given_before_cutoff) and not told_since
        )

        copy_state = "none"
        if told is not None and told["state"] == "handed_over":
            told_iss = next(
                (iss for iss in issues if iss["issue"] == told["issue"] and iss.get("withdrawn_at") is None),
                None,
            )
            if told_iss is not None:
                handed_view = _build_has_from_issue(
                    told_iss, rid, van_id, None, places_by_id, guardians_by_id, link_map, deleted_children, aliases
                )
                copy_state = "stale" if _differs_from(handed_view) else "fits"

        # Ready snapshot (homeward only, at leaves - ready_minutes)
        ready_snapshot = None
        ready_at_dt = leave_dt - timedelta(minutes=ready_minutes)
        if way == "home" and not rinfo["cancelled"] and now_dt >= ready_at_dt:
            snap_entries = _run_view_at(rid, ready_at_dt, way)["entries"]
            ready_snapshot = _build_ready_run(
                rinfo,
                van_obj["number"],
                ready_at_dt,
                phase,
                snap_entries,
                entries,
                children_by_id,
            )
            if phase == "ready":
                ready_now.append(ready_snapshot)

        # Missed and van_gone compare against the moment the van actually left.
        missed = False
        run_van_gone_children: list[str] = []
        if phase in ("gone", "over"):
            leave_check_dt = leave_dt - timedelta(microseconds=1)
            views_at_leave = _run_views_at(leave_check_dt)
            if aliases and alias_times is not None:
                aliases_at_leave: dict[str, str] | None = {
                    m: k
                    for m, k in aliases.items()
                    if alias_times.get(m) is not None and alias_times[m] < leave_dt
                } or None
            else:
                aliases_at_leave = aliases
            lv_in_snap = views_at_leave.get(rid)
            # The period of a look back is the one in force at that moment.
            periods_at_leave = periods_at_fn(leave_check_dt) if periods_at_fn is not None else periods
            period_at_leave = period_for_date(periods_at_leave, date_str)
            period_id_at_leave = period_at_leave["period"] if period_at_leave is not None else None
            van_at_leave = (lv_in_snap["van"] if lv_in_snap is not None else "") or van_id
            closed_at_leave = "closed" == closed_state_at(
                initial_state=initial_closed_state,
                events=closed_day_events,
                target_dt=leave_check_dt,
            )
            closed_then = (
                _find_closed_day_runs(
                    date_str=date_str, issues=issues, base_runs_map=base_runs_map, as_of=leave_check_dt
                ).get(rid)
                if closed_at_leave
                else None
            )
            if closed_then is not None:
                van_at_leave = closed_then["van"]
            elif lv_in_snap is None:
                # Point 10d at that moment: the van whose driver still went by the run that was gone.
                gone_then = _find_gone_runs_for_date(
                    existing_runs=views_at_leave,
                    date_str=date_str,
                    period_id=period_id_at_leave,
                    weekday=weekday,
                    issues=[
                        iss
                        for iss in issues
                        if any(
                            parse_ts(t) < leave_dt
                            for t in (iss.get("given_at"), *(k["at"] for k in iss.get("known", ())))
                            if t is not None
                        )
                    ],
                    periods=periods_at_leave,
                    places_by_id=places_by_id,
                    guardians_by_id=guardians_by_id,
                    link_map=link_map,
                    deleted_children=deleted_children,
                    aliases=aliases_at_leave,
                ).get(rid)
                if gone_then is not None:
                    van_at_leave = gone_then["van"]
            has_at_leave, old_has_at_leave = _latest_has_and_old_before(
                rid,
                van_at_leave,
                date_str,
                period_id_at_leave,
                weekday,
                issues,
                periods_at_leave,
                places_by_id,
                guardians_by_id,
                link_map,
                deleted_children,
                aliases_at_leave,
                leave_dt,
                # Points 14b and 14c: on a day that stood closed and quiet, or was opened by a
                # press, the lists of earlier days bring nobody.
                skip_earlier=(closed_at_leave and closed_then is None)
                or was_opened_from_closed(
                    initial_state=initial_closed_state,
                    events=closed_day_events,
                    target_dt=leave_check_dt,
                ),
            )
            if closed_then is not None:
                # Point 14a: it stood as cancelled when the van left.
                missed = _list_differs_from_has(
                    [],
                    closed_then["leaves"],
                    has_at_leave,
                    old_has_at_leave,
                    computed_van=van_at_leave,
                    cancelled=True,
                    date_str=date_str,
                )
            elif lv_in_snap is None:
                # It did not stand when the van left: a miss if what he went by held a child.
                went_by = has_at_leave if has_at_leave is not None else old_has_at_leave
                missed = went_by is not None and len(went_by["entries"]) > 0
            else:
                missed = _list_differs_from_has(
                    lv_in_snap["entries"],
                    lv_in_snap["leaves"],
                    has_at_leave,
                    old_has_at_leave,
                    computed_van=lv_in_snap["van"] or van_id,
                    cancelled=lv_in_snap["cancelled"],
                    date_str=date_str,
                )
            if not rinfo["cancelled"]:
                # Rule 7: for van_gone alone, a press undone by now does not count at departure.
                # Point 18c: a merged number on the list at departure counts as the kept child.
                van_gone_leave_view = _run_view_at(rid, leave_check_dt, way, exclude_undone=True)
                at_leave_ids = {resolve_alias(e["child"], aliases) for e in van_gone_leave_view["entries"]}
                way_aspect = "way_in" if way == "in" else "way_home"
                for e in entries:
                    cid = e["child"]
                    if cid in at_leave_ids:
                        continue
                    put_on_times = [
                        ch["at"]
                        for ch in changes_by_child.get(cid, ())
                        if ch["at"] >= leave_dt and ch["aspect"] in (way_aspect, "presence")
                    ]
                    if way == "home":
                        put_on_times.extend(
                            ar["at"]
                            for ar in arrivals_by_child.get(cid, ())
                            if ar["at"] >= leave_dt and ar["kind"] == "came"
                        )
                    since_dt = max(put_on_times) if put_on_times else leave_dt
                    if not _child_van_gone_known_after(
                        cid, rid, van_id, date_str, since_dt, issues, aliases,
                        on_list_at=lambda t, c=cid, r=rid, w=way: any(
                            resolve_alias(x["child"], aliases) == c for x in _run_view_at(r, t, w, exclude_undone=True)["entries"]
                        ),
                    ):
                        run_van_gone_children.append(cid)
                        van_gone_pairs.append((cid, rid))

        usual_changed = False
        if has is not None and has["from_date"] < date_str:
            usual_view_now = compute_usual_run_view(
                run_id=rid,
                date_str=date_str,
                academy=academy,
                usual_runs=usual_runs,
                usual_rides=usual_rides,
                deleted_children=deleted_children,
                aliases=aliases,
                mask_not_called=True,
            )
            if usual_view_now is None:
                usual_changed = len(has["entries"]) > 0
            else:
                usual_changed = entries_differ(
                    usual_view_now["entries"],
                    usual_view_now["leaves"],
                    has,
                    computed_van=usual_view_now["van"],
                    cancelled=False,
                    date_str=date_str,
                )

        needs = compute_run_needs(
            has_differs=differs,
            copy_state=copy_state,
            late=late,
            settled=settled,
            phase=phase,
            van_gone=bool(run_van_gone_children),
            usual_changed=usual_changed,
        )
        if phase != "over":
            if phase == "ready":
                needs.append("ready_now")
                if ready_snapshot is not None and ready_snapshot["changed_since"]:
                    needs.append("changed_after_ready")
            if way == "home":
                if any(
                    e["receive"]["kind"] == "not_known"
                    and not _is_not_called_receiver(e["child"], child_states[e["child"]]["receive"], link_map)
                    for e in entries
                    if e["child"] in child_states
                ):
                    needs.append("receiver_unknown")
                if any(
                    _is_not_called_receiver(e["child"], child_states[e["child"]]["receive"], link_map)
                    for e in entries
                    if e["child"] in child_states
                ):
                    needs.append("receiver_not_called")

        run_ver = 1 + sum(
            1
            for ov in today_overrides
            if ov["run"] == rid
        ) + sum(
            1
            for ch in today_changes
            if ch["child"] in {e["child"] for e in entries}
        ) + sum(
            1 for iss in issues if iss["date"] == date_str and iss.get("withdrawn_at") is None and _issue_run_meta(iss, rid) is not None
        )

        run_proposal = None
        if plan[way] == "draft":
            run_proposal = {
                "proposal": f"prop_hd_{rid}_{date_str}",
                "kind": "home_draft",
                "run": rid,
                "date": date_str,
                "created_at": format_ts(at_kst_minute(date_str, "08:00")),
                "outcome": None,
            }

        run_objs.append(
            {
                "run": rid,
                "van": van_id,
                "way": way,
                "leaves": rinfo["leaves"],
                "ends": rinfo["ends"],
                "cancelled": rinfo["cancelled"],
                "missed": missed,
                "state": plan[way],
                "phase": phase,
                "version": run_ver,
                "entries": entries,
                "needs": needs,
                "proposal": run_proposal,
                "told": told,
                "has": ({k: v for k, v in has.items() if k != "_dup_children"} if has is not None else None),
                "ready_snapshot": ready_snapshot,
            }
        )

    # Attention items (hard first, soft second)
    hard_attention: list[dict[str, Any]] = []
    soft_attention: list[dict[str, Any]] = []
    child_att_codes: dict[str, list[str]] = {cid: [] for cid in child_states}

    def _add_att(code: str, kind: str, cid: str | None, rid: str | None) -> None:
        item = {"code": code, "kind": kind, "child": cid, "run": rid}
        if kind == "hard":
            hard_attention.append(item)
        else:
            soft_attention.append(item)
        if cid is not None and cid in child_att_codes and code not in child_att_codes[cid]:
            child_att_codes[cid].append(code)

    for cid in sorted(child_states.keys()):
        st = child_states[cid]
        if st["here_but_absent"]:
            _add_att("here_but_absent", "hard", cid, st["active_home_run"])
        if not st["effective_absent"] and (st["expected_today"] or st["presence"] == "came"):
            if st["home"]["mode"] == "none":
                _add_att("no_way_home", "hard", cid, None)
        if (
            st["in_cancelled"]
            and not st["effective_absent"]
            and not st["effective_in_absent"]
            and st["presence"] != "came"
        ):
            _add_att("no_way_in", "hard", cid, st["way_in"]["run"])
        # receiver_not_called and receiver_unknown concern the way home by van only.
        if not st["effective_absent"] and st["active_home_run"] is not None:
            if _is_not_called_receiver(cid, st["receive"], link_map):
                _add_att("receiver_not_called", "hard", cid, st["active_home_run"])
            elif st["receive"]["kind"] == "not_known":
                _add_att("receiver_unknown", "hard", cid, st["active_home_run"])
        if not st["effective_absent"] and st["active_home_run"] is not None:
            if (
                day_arrivals_used
                and st["presence"] not in ("came", "absent")
                and child_home_run_phases.get(cid) == "ready"
            ):
                _add_att("not_arrived_for_van", "soft", cid, st["active_home_run"])

    for cid, rid in van_gone_pairs:
        _add_att("van_gone", "hard", cid, rid)

    # Hard: same_name when two or more children on one day share a name without a tell word.
    by_label: dict[str, list[str]] = {}
    for cid in sorted(child_states.keys()):
        label = children_by_id[cid]["label"].strip()
        by_label.setdefault(label, []).append(cid)
    for label, cids in sorted(by_label.items()):
        without_tell = [
            cid
            for cid in cids
            if not (children_by_id[cid]["tell"] and children_by_id[cid]["tell"].strip())
        ]
        if len(without_tell) >= 2:
            for cid in without_tell:
                st = child_states[cid]
                _add_att("same_name", "hard", cid, st["active_home_run"] or st["active_in_run"])

    # Soft: over_capacity
    for robj in run_objs:
        if robj["cancelled"]:
            continue
        van_obj = vehicles_by_id.get(robj["van"])
        if van_obj is not None and van_obj["seats"] is not None:
            if len(robj["entries"]) > van_obj["seats"]:
                _add_att("over_capacity", "soft", None, robj["run"])

    # Soft: run_overlap
    runs_by_van: dict[str, list[dict[str, Any]]] = {}
    for robj in run_objs:
        if not robj["cancelled"]:
            runs_by_van.setdefault(robj["van"], []).append(robj)
    for _, vruns in sorted(runs_by_van.items()):
        vruns_sorted = sorted(vruns, key=lambda r: (r["leaves"], r["run"]))
        for i in range(len(vruns_sorted) - 1):
            a = vruns_sorted[i]
            b = vruns_sorted[i + 1]
            if a["ends"] is not None and a["ends"] > b["leaves"]:
                _add_att("run_overlap", "soft", None, a["run"])
                _add_att("run_overlap", "soft", None, b["run"])

    day_children: list[dict[str, Any]] = []
    for cid in sorted(child_states.keys()):
        st = child_states[cid]
        c_rec = children_by_id[cid]
        day_children.append(
            {
                "child": cid,
                "label": c_rec["label"],
                "tell": c_rec["tell"],
                "presence": st["presence"],
                "came_at": st["came_at"],
                "came_press": st["came_press"],
                "in": st["in"],
                "home": st["home"],
                "stop": st["stop"],
                "receive": st["receive"],
                "today_only": st["today_only"],
                "fresh": st["fresh"],
                "attention": child_att_codes[cid],
                "provisional": c_rec["provisional"],
            }
        )

    proposals: list[dict[str, Any]] = []
    if not is_closed_now:
        proposals.extend(
            compute_same_child_proposals(
                academy["children"],
                guardians_by_id,
                academy["child_guardians"],
                deleted_children,
                now_dt,
                aliases=aliases,
            )
        )
        for robj in run_objs:
            if robj["proposal"] is not None:
                proposals.append(robj["proposal"])

    unknown_self_count = 0
    if not is_closed_now:
        ridden_children = {
            resolve_alias(r["child"], aliases)
            for r in usual_rides
            if period_id is not None and r["period"] == period_id and in_date_range(date_str, r["from"], r["to"])
        }
        for cid in children_by_id:
            if cid in ridden_children:
                continue
            enrolled, _, unknown_wd = _child_is_enrolled_on(cid, date_str, enrolments, enrolments_by_child)
            if enrolled and unknown_wd:
                unknown_self_count += 1

    if not is_closed_now:
        missed_cids = _check_ride_not_shown(
            date_str=date_str,
            periods=periods,
            closed=closed,
            usual_rides=usual_rides,
            day_changes=raw_today_changes,
            deleted_children=deleted_children,
            aliases=aliases,
            run_objs=run_objs,
            day_children=day_children,
            existing_attention=hard_attention + soft_attention,
        )
        if missed_cids:
            kids_by_id_out = {c["child"]: c for c in day_children}
            for cid in missed_cids:
                hard_attention.append({"code": "ride_not_shown", "kind": "hard", "child": cid, "run": None})
                if cid in kids_by_id_out and "ride_not_shown" not in kids_by_id_out[cid]["attention"]:
                    kids_by_id_out[cid]["attention"].append("ride_not_shown")

    return {
        "contract": CONTRACT_VERSION,
        "date": date_str,
        "weekday": weekday,
        "period": period_id,
        "closed": closed,
        "plan": plan,
        "gen": gen,
        "version": version,
        "runs": run_objs,
        "children": day_children,
        "attention": hard_attention + soft_attention,
        "issues": day_issues,
        "proposals": proposals,
        "choices": day_choices,
        "unknown_self_count": unknown_self_count,
        "ready_now": ready_now,
        "presses": list(day_presses) if day_presses is not None else [],
    }


def _check_ride_not_shown(
    *,
    date_str: str,
    periods: list[dict[str, Any]],
    closed: dict[str, Any] | None,
    usual_rides: list[dict[str, Any]],
    day_changes: list[dict[str, Any]],
    deleted_children: set[str],
    aliases: dict[str, str] | None,
    run_objs: list[dict[str, Any]],
    day_children: list[dict[str, Any]],
    existing_attention: list[dict[str, Any]],
) -> list[str]:
    """Independent raw-row check: flag any child with a standing ride who is unseen on the day answer.

    Intentionally does NOT call _resolve_child_day_state, _day_runs_for_date,
    _active_usual_ride, _child_is_enrolled_on, or _compute_run_entries_from_states.
    """
    if closed is not None and closed.get("state") == "closed":
        return []
    active_periods: set[str] = set()
    for p in periods:
        for sp in p.get("spans") or ():
            s_from = sp.get("from")
            s_to = sp.get("to")
            if s_from is not None and s_from <= date_str and (s_to is None or date_str <= s_to):
                active_periods.add(p["period"])
                break
    if not active_periods:
        return []

    wd_names = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    wd = wd_names[date.fromisoformat(date_str).weekday()]

    def _alias(cid: str) -> str:
        cur = cid
        seen: set[str] = set()
        if aliases:
            while cur in aliases and cur not in seen:
                seen.add(cur)
                cur = aliases[cur]
        return cur

    # Independently check raw presence day_changes for children absent from day_children.
    raw_ch = [ch for ch in day_changes if ch.get("date") == date_str and ch.get("aspect") == "presence"]
    raw_ch.sort(key=lambda ch: (ch.get("at") or datetime.min.replace(tzinfo=timezone.utc), ch.get("seq", 0)))
    undone_presses: set[str] = set()
    for ch in raw_ch:
        if ch.get("press_action") == "undo" and ch.get("undo_of"):
            undone_presses.add(ch["undo_of"])
    raw_absent: set[str] = set()
    for ch in raw_ch:
        pid_c = ch.get("press")
        if pid_c in undone_presses or ch.get("undo_of") in undone_presses:
            continue
        cid_c = _alias(ch["child"])
        if ch.get("value") == "absent":
            raw_absent.add(cid_c)
        else:
            raw_absent.discard(cid_c)

    runs_entries_by_id = {r["run"]: {e["child"] for e in r["entries"]} for r in run_objs}
    kids_by_id = {c["child"]: c for c in day_children}
    warned_by_child_way: dict[tuple[str, str], bool] = {}
    for att in existing_attention:
        ac = att.get("child")
        code = att.get("code")
        if not ac:
            continue
        if code == "no_way_home":
            warned_by_child_way[(ac, "home")] = True
        elif code == "no_way_in":
            warned_by_child_way[(ac, "in")] = True
        elif code == "here_but_absent":
            warned_by_child_way[(ac, "in")] = True
            warned_by_child_way[(ac, "home")] = True

    flagged: set[str] = set()
    for ride in usual_rides:
        if ride.get("mode") not in ("run", "self", "fetched"):
            continue
        if ride.get("period") not in active_periods:
            continue
        if ride.get("weekday") != wd:
            continue
        r_from = ride.get("from")
        r_to = ride.get("to")
        if r_from is None or r_from > date_str or (r_to is not None and date_str > r_to):
            continue
        cid = _alias(ride["child"])
        if cid in deleted_children:
            continue
        way = ride.get("way")
        if way not in ("in", "home"):
            continue
        if warned_by_child_way.get((cid, way)):
            continue
        if cid not in kids_by_id:
            if cid not in raw_absent:
                flagged.add(cid)
            continue
        kd = kids_by_id[cid]
        if kd.get("presence") == "absent":
            continue
        if way == "in" and kd.get("presence") == "came":
            continue
        w_info = kd.get(way) or {}
        mode = w_info.get("mode")
        if mode in ("self", "fetched"):
            continue
        if mode == "run":
            if cid not in runs_entries_by_id.get(w_info.get("run"), ()):
                flagged.add(cid)
        else:
            flagged.add(cid)
    return sorted(flagged)


def compute_usual(
    *,
    period_id: str,
    weekday: str,
    academy: dict[str, Any],
    usual_runs: list[dict[str, Any]],
    usual_rides: list[dict[str, Any]],
    weekday_states: dict[tuple[str, str], dict[str, str]],
    enrolments: list[dict[str, Any]],
    deleted_children: set[str],
    ref_date: str | None = None,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute GET /api/usual/{period}/{weekday}."""
    ws = weekday_states.get((period_id, weekday), {"in": "draft", "home": "draft"})
    runs = [
        r
        for r in usual_runs
        if r["period"] == period_id
        and r["weekday"] == weekday
        and (ref_date is None or r.get("to") is None or r["to"] >= ref_date)
    ]
    _INTERNAL_RIDE_KEYS = ("press_action", "press_input", "device", "line", "saw_gen", "saw_day", "press_id", "seq")
    rides = [
        {k: v for k, v in r.items() if k not in _INTERNAL_RIDE_KEYS}
        for r in usual_rides
        if r["period"] == period_id
        and r["weekday"] == weekday
        and resolve_alias(r["child"], aliases) not in deleted_children
        and (ref_date is None or r["to"] is None or r["to"] >= ref_date)
    ]
    ridden_in_period = {
        resolve_alias(r["child"], aliases)
        for r in usual_rides
        if r["period"] == period_id and resolve_alias(r["child"], aliases) not in deleted_children
    }
    enrolled_children = {resolve_alias(en["child"], aliases) for en in enrolments if en["left"] is None}
    unassigned = [
        {"child": c["child"], "label": c["label"], "tell": c["tell"]}
        for c in academy["children"]
        if c["child"] not in deleted_children
        and (not aliases or c["child"] not in aliases)
        and c["child"] in enrolled_children
        and c["child"] not in ridden_in_period
    ]
    return {
        "contract": CONTRACT_VERSION,
        "period": period_id,
        "weekday": weekday,
        "state": {"in": ws["in"], "home": ws["home"]},
        "runs": runs,
        "rides": rides,
        "unassigned_children": unassigned,
    }


def compute_confirm_preview(
    *,
    period_id: str,
    weekday: str,
    ways: list[str],
    first_day: str,
    moves: list[dict[str, Any]],
    academy: dict[str, Any],
    usual_rides: list[dict[str, Any]],
    usual_runs: list[dict[str, Any]],
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    run_day_overrides: list[dict[str, Any]],
    enrolments: list[dict[str, Any]],
    deleted_children: set[str],
    now_dt: datetime,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute weekday_confirm preview and its deterministic digest (design 3.2)."""
    guardians_by_id = {g["person"]: g for g in academy["guardians"]}
    link_map = _guardian_link_map(academy["child_guardians"], aliases)
    places_by_id = {p["place"]: p for p in academy["places"]}
    runs_map = _day_runs_for_date(
        period_id, weekday, usual_runs, run_day_overrides, first_day, now_dt
    )
    ride_index = _build_ride_index(usual_rides, aliases)
    enrolments_by_child: dict[str, list[dict[str, Any]]] = {}
    for en in enrolments:
        cid = resolve_alias(en["child"], aliases)
        enrolments_by_child.setdefault(cid, []).append(dict(en, child=cid) if cid != en["child"] else en)
    changes_by_child: dict[str, list[dict[str, Any]]] = {}
    for ch in day_changes:
        if ch["date"] == first_day:
            cid = resolve_alias(ch["child"], aliases)
            changes_by_child.setdefault(cid, []).append(
                dict(ch, child=cid, _orig_child=ch["child"]) if cid != ch["child"] else ch
            )
    arrivals_by_child: dict[str, list[dict[str, Any]]] = {}
    for ar in arrivals:
        if ar["date"] == first_day:
            cid = resolve_alias(ar["child"], aliases)
            arrivals_by_child.setdefault(cid, []).append(dict(ar, child=cid) if cid != ar["child"] else ar)
    move_map = {(resolve_alias(m["child"], aliases), m["way"]): m["to"] for m in moves}

    def _to_preview_val(
        mode: str,
        run_id: str | None,
        stop_id: str | None,
        receive: dict[str, Any],
    ) -> dict[str, Any]:
        return {"mode": mode, "run": run_id, "stop": stop_id, "receive": receive}

    items: list[dict[str, Any]] = []
    at_by_item: list[dict[str, Any]] = []
    for c in sorted(academy["children"], key=lambda x: x["child"]):
        cid = c["child"]
        if cid in deleted_children or (aliases and cid in aliases):
            continue
        enrolled, known_wds, _ = _child_is_enrolled_on(cid, first_day, enrolments, enrolments_by_child)
        st = _resolve_child_day_state(
            cid,
            first_day,
            period_id,
            weekday,
            now_dt,
            now_dt,
            usual_rides,
            day_changes,
            arrivals,
            enrolments,
            places_by_id,
            guardians_by_id,
            link_map,
            runs_map,
            {},
            ride_index=ride_index,
            enrolments_by_child=enrolments_by_child,
            changes_by_child=changes_by_child,
            arrivals_by_child=arrivals_by_child,
        )
        for way in ways:
            ur = _active_usual_ride(usual_rides, period_id, weekday, way, cid, first_day, ride_index)
            if ur is None and not (
                st is not None
                and (
                    (way == "in" and (st["way_in"]["mode"] != "none" or "way_in" in st["today_only"]))
                    or (way == "home" and (st["way_home"]["mode"] != "none" or "way_home" in st["today_only"]))
                    or (weekday in known_wds and enrolled)
                )
            ):
                if (cid, way) not in move_map:
                    continue

            usual_val = (
                _to_preview_val(
                    ur["mode"],
                    ur["run"],
                    ur["stop"],
                    _expand_receiver(cid, ur["receive"], guardians_by_id, link_map),
                )
                if ur is not None
                else None
            )

            w_state = (st["way_in"] if way == "in" else st["way_home"]) if st is not None else None
            today_val = None
            source = ur["source"] if ur is not None else "none"
            if st is not None and w_state is not None:
                if w_state["mode"] != "none" and not st["effective_absent"]:
                    today_val = _to_preview_val(
                        w_state["mode"],
                        w_state["run"],
                        w_state["stop"],
                        w_state["receive"],
                    )
                source = w_state["source"]

            aspect_key = "way_in" if way == "in" else "way_home"
            is_only_today = False
            is_not_known = False
            is_new_corr = False
            if st is not None:
                if st["effective_absent"]:
                    is_only_today = True
                elif w_state is not None and ur is not None:
                    has_today_change = (
                        aspect_key in st["today_only"]
                        or "receiver" in st["today_only"]
                        or "stop" in st["today_only"]
                    )
                    if w_state["mode"] in ("self", "fetched") and w_state["mode"] != ur["mode"]:
                        is_only_today = True
                    elif (
                        has_today_change
                        and w_state["mode"] != "none"
                        and (
                            w_state["mode"] != ur["mode"]
                            or w_state["run"] != ur["run"]
                            or w_state["stop"] != ur["stop"]
                            or _receiver_key(w_state["receive"]) != _receiver_key(ur["receive"])
                            or w_state.get("at") != ur.get("at")
                        )
                    ):
                        is_only_today = True
                elif ur is None and w_state is not None and aspect_key in st["today_only"] and w_state["mode"] == "run":
                    is_new_corr = True

                if w_state is None or w_state["mode"] == "none":
                    is_not_known = True
                elif way == "home" and w_state["receive"]["kind"] == "not_known":
                    is_not_known = True
                elif ur is not None and ur.get("please_look"):
                    is_not_known = True
                elif way == "home" and ur is None and "receiver" in st["today_only"]:
                    is_not_known = True
                elif way == "home" and ur is not None and w_state["mode"] == "run" and _is_not_called_receiver(cid, w_state["receive"], link_map):
                    is_not_known = True

            move_to = move_map.get((cid, way))
            if move_to == "leave_out":
                continue
            elif move_to == "only_today":
                part = "only_today"
            elif move_to == "not_known":
                part = "not_known"
            elif move_to == "usual":
                part = "new_from_corrections"
            elif is_only_today:
                part = "only_today"
            elif is_not_known:
                part = "not_known"
            elif is_new_corr:
                part = "new_from_corrections"
            else:
                part = "rest"

            items.append(
                {
                    "part": part,
                    "child": cid,
                    "way": way,
                    "today": today_val,
                    "usual": usual_val,
                    "source": source,
                }
            )
            at_by_item.append(
                {
                    "child": cid,
                    "way": way,
                    "today_at": w_state.get("at") if today_val is not None and w_state is not None else None,
                    "usual_at": ur.get("at") if ur is not None else None,
                }
            )

    part_rank = {p: i for i, p in enumerate(CONFIRM_PART_ORDER)}
    items.sort(key=lambda it: (part_rank[it["part"]], it["child"], it["way"]))
    at_by_item.sort(key=lambda it: (it["child"], it["way"]))

    digest_payload = json.dumps(
        {
            "period": period_id,
            "weekday": weekday,
            "ways": sorted(ways),
            "first_day": first_day,
            "moves": sorted(moves, key=lambda m: (m["child"], m["way"], m["to"])),
            "items": items,
            "at_by_item": at_by_item,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(digest_payload).hexdigest()[:32]
    return {"digest": digest, "items": items}


def compute_enrolment_preview(
    *,
    enrolment_id: str,
    child_id: str,
    times_per_week: int,
    weekdays: list[str] | None,
    from_date: str,
    enrolments: list[dict[str, Any]],
    usual_rides: list[dict[str, Any]],
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute enrolment_preview showing usual rides ended by dropping weekdays (design 5.5)."""
    resolved_cid = resolve_alias(child_id, aliases)
    existing = next((en for en in enrolments if en["enrolment"] == enrolment_id), None)
    old_wds: set[str] = set()
    if existing is not None:
        for term in existing["terms"]:
            if (term["to"] is None or term["to"] >= from_date) and term["weekdays"] is not None:
                old_wds.update(term["weekdays"])
    kept_by_other: set[str] = set()
    for en in enrolments:
        if en["enrolment"] == enrolment_id:
            continue
        if resolve_alias(en["child"], aliases) != resolved_cid:
            continue
        en_left = en.get("left")
        if en_left is not None and en_left < from_date:
            continue
        for term in en["terms"]:
            if en_left is not None and term["from"] > en_left:
                continue
            if term["to"] is not None and term["to"] < from_date:
                continue
            if term["weekdays"] is not None:
                kept_by_other.update(term["weekdays"])
    dropped = ((old_wds - set(weekdays)) - kept_by_other) if weekdays is not None else set()

    ends: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for r in usual_rides:
        if resolve_alias(r["child"], aliases) != resolved_cid:
            continue
        if r["weekday"] not in dropped:
            continue
        if r["to"] is not None and r["to"] < from_date:
            continue
        key = (r["weekday"], r["way"], r["run"])
        if key not in seen:
            seen.add(key)
            ends.append({"weekday": r["weekday"], "way": r["way"], "run": r["run"]})
    ends.sort(key=lambda e: (WEEKDAYS.index(e["weekday"]), e["way"], e["run"] or ""))

    return {
        "from": from_date,
        "times_per_week": times_per_week,
        "weekdays": weekdays,
        "ends": ends,
    }


def compute_keep(
    *,
    today_date: str,
    now_dt: datetime,
    gen: int,
    academy: dict[str, Any],
    day_fn: Any,
    usual_fn: Any,
    deleted_children: set[str],
    late_minutes: int = 20,
    ready_minutes: int = 10,
    aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute GET /api/keep with today and next 3 lesson days, guardians, and places."""
    closed_dates = {
        cd["date"] for cd in academy["closed_days"] if cd.get("state") == "closed"
    }
    periods = academy["periods"]
    days: list[dict[str, Any]] = [day_fn(today_date)]
    offset = 1
    while len(days) < 4 and offset <= 30:
        cand = date_add_days(today_date, offset)
        offset += 1
        if cand in closed_dates:
            continue
        wd = weekday_of(cand)
        p = period_for_date(periods, cand)
        if p is None or wd in ("sat", "sun"):
            continue
        days.append(day_fn(cand))

    guardians_by_id = {g["person"]: g for g in academy["guardians"]}
    links_by_child: dict[str, list[dict[str, Any]]] = {}
    for cg in academy["child_guardians"]:
        cid = resolve_alias(cg["child"], aliases)
        links_by_child.setdefault(cid, []).append(cg)

    keep_children: list[dict[str, Any]] = []
    for c in academy["children"]:
        cid = c["child"]
        if cid in deleted_children or (aliases and cid in aliases):
            continue
        gs = []
        for cg in links_by_child.get(cid, []):
            g = guardians_by_id.get(cg["person"])
            if g is None:
                continue
            gs.append(
                {
                    "person": g["person"],
                    "label": g["label"],
                    "relation": cg["relation"],
                    "phone": g["phone"],
                    "is_contact": cg["is_contact"],
                    "may_call": cg["may_call"],
                }
            )
        keep_children.append(
            {
                "child": cid,
                "label": c["label"],
                "tell": c["tell"],
                "provisional": c["provisional"],
                "guardians": gs,
            }
        )

    active_period = period_for_date(periods, today_date)
    usual_list: list[dict[str, Any]] = []
    if active_period is not None:
        pid = active_period["period"]
        for wd in ("mon", "tue", "wed", "thu", "fri"):
            usual_list.append(usual_fn(pid, wd))

    return {
        "contract": CONTRACT_VERSION,
        "generated_at": format_ts(now_dt),
        "valid_until": date_add_days(today_date, 4),
        "gen": gen,
        "late_minutes": late_minutes,
        "ready_minutes": ready_minutes,
        "days": days,
        "children": keep_children,
        "places": list(academy["places"]),
        "vehicles": list(academy["vehicles"]),
        "periods": list(periods),
        "usual": usual_list,
    }
