"""Pure translation between PostgreSQL app rows and studio.rules structures (H30)."""

from __future__ import annotations

import copy
from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any

from studio.rules import (
    CONTRACT_VERSION,
    WEEKDAYS,
    _build_ride_index,
    _compute_run_entries_from_states,
    _day_runs_for_date,
    _expand_receiver,
    _guardian_link_map,
    _resolve_child_day_state,
    child_ids,
    compute_issue_teaches_for_run,
    compute_confirm_preview,
    compute_day,
    compute_enrolment_preview,
    compute_keep,
    compute_usual,
    compute_usual_run_view,
    date_add_days,
    enrolment_end_rides_cutoff,
    entries_differ,
    format_ts,
    in_date_range,
    issue_touched_by_other_press,
    issue_van_for_run,
    live_choice_current,
    later_field_decisions,
    newest_field_writer,
    offline_overwrite_decision,
    other_writer_after_saw,
    parse_ts,
    period_for_date,
    pressed_presence_for_child,
    resolve_alias,
    resolve_child_day_states,
    run_change_leaves_rides_without_run,
    run_missing_for_ride,
    same_queue_writer,
    standing_usual_ride,
    to_kst_date,
    usual_ride_field_writer,
    weekday_of,
)

FIVE_ACTIONS: frozenset[str] = frozenset(
    {"child_absent", "child_back", "list_handed", "list_given", "driver_knows"}
)

H30_ACTIONS: frozenset[str] = FIVE_ACTIONS | frozenset(
    {
        "ride_set",
        "receiver_set",
        "stop_set",
        "weekday_confirm",
        "list_withdrawn",
        "run_set",
        "day_closed",
        "period_open",
        "period_close",
        "period_again",
        "enrolment_set",
        "enrolment_end",
        "came",
        "came_undo",
        "undo",
        "choice_set",
    }
)

H32_ACTIONS: frozenset[str] = H30_ACTIONS | frozenset(
    {
        "child_new",
        "child_tell",
        "person_new",
        "person_set",
        "place_new",
        "short_name_set",
        "same_child",
        "stop",
        "go_on",
        "device_ok",
        "device_off",
        "child_delete",
    }
)

RULES_VERSION = f"rules-v{CONTRACT_VERSION}"


def _norm_ts_str(val: str | None) -> str | None:
    if val is None:
        return None
    return format_ts(parse_ts(val))


def _active_runs_from_snapshot(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    runs = snapshot.get("usual_runs")
    if runs is not None:
        return runs
    return [
        r
        for r in (snapshot.get("usual_runs_history") or [])
        if r.get("superseded_at") in (None, "infinity")
    ]


def _active_rides_from_snapshot(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    rides = snapshot.get("usual_rides")
    if rides is not None:
        return rides
    return [
        r
        for r in (snapshot.get("usual_rides_history") or [])
        if r.get("superseded_at") in (None, "infinity")
    ]


def _norm_entry(e: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "child": e["child"],
        "run": e["run"],
        "stop": e["stop"],
        "receive": dict(e["receive"]),
    }
    if e.get("at") is not None:
        out["at"] = e["at"]
    return out


def _norm_usual_ride(r: dict[str, Any]) -> dict[str, Any]:
    rec = r["receive"]
    out: dict[str, Any] = {
        "period": r["period"],
        "child": r["child"],
        "weekday": r["weekday"],
        "way": r["way"],
        "mode": r["mode"],
        "run": r["run"],
        "stop": r["stop"],
        "receive": dict(rec) if isinstance(rec, dict) else rec,
        "source": r["source"],
        "from": r["from"],
        "to": r["to"],
    }
    if r.get("at") is not None:
        out["at"] = r["at"]
    if r.get("please_look"):
        out["please_look"] = True
    if r.get("seq") is not None:
        out["seq"] = int(r["seq"])
    if r.get("press_id") is not None:
        out["press_id"] = r["press_id"]
    if r.get("fresh_at") is not None:
        out["fresh_at"] = r["fresh_at"]
    if r.get("valid_from_at") is not None:
        out["valid_from_at"] = r["valid_from_at"]
    if r.get("superseded_at") is not None:
        out["superseded_at"] = r["superseded_at"]
    return out


def _strip_ride_internal(r: dict[str, Any]) -> dict[str, Any]:
    rec = r["receive"]
    out = {
        "period": r["period"],
        "child": r["child"],
        "weekday": r["weekday"],
        "way": r["way"],
        "mode": r["mode"],
        "run": r["run"],
        "stop": r["stop"],
        "receive": dict(rec) if isinstance(rec, dict) else rec,
        "from": r["from"],
        "to": r["to"],
        "source": r["source"],
    }
    if r.get("at") is not None:
        out["at"] = r["at"]
    if r.get("please_look"):
        out["please_look"] = True
    return out


def _ride_with_press_id(r: dict[str, Any], *, fallback_pid: str | None = None) -> dict[str, Any]:
    out = _strip_ride_internal(r)
    out["press_id"] = r["press_id"] if "press_id" in r else fallback_pid
    return out


def _strip_run_internal(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "period": r["period"],
        "weekday": r["weekday"],
        "run": r["run"],
        "van": r["van"],
        "way": r["way"],
        "leaves": r["leaves"],
        "ends": r.get("ends"),
        "from": r["from"],
        "to": r.get("to"),
    }


def _strip_enrolment_internal(e: dict[str, Any]) -> dict[str, Any]:
    return {
        "enrolment": e["enrolment"],
        "child": e["child"],
        "subject": e["subject"],
        "joined": e["joined"],
        "left": e["left"],
        "leave_reason": e["leave_reason"],
        "terms": [
            {
                "from": t["from"],
                "to": t["to"],
                "times_per_week": t["times_per_week"],
                "weekdays": list(t["weekdays"]) if t["weekdays"] is not None else None,
            }
            for t in (e.get("terms") or [])
        ],
    }


def _norm_issue(raw: dict[str, Any]) -> dict[str, Any]:
    known_list = []
    for k in raw.get("known") or []:
        known_list.append(
            {
                "van": k["van"],
                "at": _norm_ts_str(k["at"]),
                "how": k["how"],
                "_press": k.get("_press"),
            }
        )
    return {
        "_seq": int(raw.get("seq", 0)),
        "issue": raw["issue"],
        "runs": raw["runs"],
        "date": raw["date"],
        "entries": [_norm_entry(e) for e in (raw.get("entries") or [])],
        "text": raw.get("text"),
        "handed_at": _norm_ts_str(raw.get("handed_at")),
        "given_at": _norm_ts_str(raw.get("given_at")),
        "withdrawn_at": _norm_ts_str(raw.get("withdrawn_at")),
        "known": known_list,
        "by": raw["by"],
        "out": raw.get("out") or [],
        "in": raw.get("in") or [],
        "usual_runs": raw.get("usual_runs") or {},
    }


def _receiver_eq(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    if a is None or b is None:
        return a is b
    if a.get("kind") != b.get("kind"):
        return False
    if a.get("kind") == "call":
        aw = a.get("who")
        bw = b.get("who")
        aid = aw["id"] if isinstance(aw, dict) else aw
        bid = bw["id"] if isinstance(bw, dict) else bw
        return aid == bid
    return True


def _receiver_to_input(rec: dict[str, Any]) -> dict[str, Any]:
    if rec.get("kind") == "call":
        who = rec.get("who")
        return {"kind": "call", "who": who["id"] if isinstance(who, dict) else who}
    return {"kind": rec["kind"]}


def _receiver_to_row(rec: dict[str, Any], default_source: str = "manual") -> dict[str, Any]:
    if rec.get("kind") == "call":
        who = rec.get("who")
        who_id = who["id"] if isinstance(who, dict) else who
        return {"kind": "call", "who": who_id, "source": rec.get("source", default_source)}
    return {"kind": rec["kind"], "source": rec.get("source", default_source)}


def _json_value_equal(a: Any, b: Any) -> bool:
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_value_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_value_equal(x, y) for x, y in zip(a, b))
    return a == b


def _fast_copy_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    rec = out.get("receive")
    if isinstance(rec, dict):
        out["receive"] = dict(rec)
    wds = out.get("weekdays")
    if isinstance(wds, list):
        out["weekdays"] = list(wds)
    return out


def _split_dated_rows_bitemporal(
    rows: list[dict[str, Any]],
    match_fn: Any,
    start_date: str,
    new_row: dict[str, Any] | None,
) -> tuple[list[int], list[dict[str, Any]]]:
    """Compute (supersede_seqs, insert_rows) without overwriting or overlapping.

    Handles all three positions:
      1. start_date == existing.from_day -> replace existing row (supersede old, insert new).
      2. existing.from_day < start_date <= existing.to_day (or open) -> end old day before, insert new.
      3. start_date < future existing.from_day -> cap new row's to_day at (min future from_day - 1).
    """
    supersede_seqs: list[int] = []
    insert_rows: list[dict[str, Any]] = []
    inserted = False
    min_future_from: str | None = None
    cap_to: str | None = None
    capped_cover_to: str | None = None
    if new_row is not None:
        owner = new_row.get("child")
        has_owner_cover = False
        has_any_cover = False
        base_cover_to: str | None = None
        for row in rows:
            if not match_fn(row):
                continue
            r_from = row["from"]
            r_to = row["to"]
            is_owner = owner is None or row.get("child") == owner
            if in_date_range(start_date, r_from, r_to):
                if is_owner and not has_owner_cover:
                    base_cover_to = r_to
                    has_owner_cover = True
                elif not has_owner_cover and not has_any_cover:
                    base_cover_to = r_to
                has_any_cover = True
            elif r_from > start_date and is_owner:
                if min_future_from is None or r_from < min_future_from:
                    min_future_from = r_from
        cap_to = date_add_days(min_future_from, -1) if min_future_from is not None else None
        capped_cover_to = (
            cap_to
            if (cap_to is not None and (base_cover_to is None or cap_to < base_cover_to))
            else base_cover_to
        )

    for row in rows:
        if not match_fn(row):
            continue
        r_from = row["from"]
        r_to = row["to"]
        if not in_date_range(start_date, r_from, r_to):
            if r_from > start_date and new_row is None:
                supersede_seqs.append(int(row["seq"]))
            continue

        supersede_seqs.append(int(row["seq"]))
        if r_from == start_date:
            if new_row is not None and not inserted:
                nr = _fast_copy_row(new_row)
                nr["from"] = start_date
                nr["to"] = capped_cover_to
                insert_rows.append(nr)
                inserted = True
        else:
            prev = _fast_copy_row(row)
            prev["to"] = date_add_days(start_date, -1)
            prev.pop("seq", None)
            prev.pop("press_id", None)
            prev.pop("valid_from_at", None)
            prev.pop("superseded_at", None)
            insert_rows.append(prev)
            if new_row is not None and not inserted:
                nr = _fast_copy_row(new_row)
                nr["from"] = start_date
                nr["to"] = capped_cover_to
                insert_rows.append(nr)
                inserted = True

    if new_row is not None and not inserted:
        nr = _fast_copy_row(new_row)
        nr["from"] = start_date
        base_to = new_row.get("to")
        nr["to"] = (
            cap_to
            if (cap_to is not None and (base_to is None or cap_to < base_to))
            else base_to
        )
        insert_rows.append(nr)

    return supersede_seqs, insert_rows


def _filter_bitemporal(rows: list[dict[str, Any]], as_of: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        vf_raw = r.get("valid_from_at")
        if vf_raw == "-infinity" or vf_raw is None:
            vf_ok = True
        else:
            vf_ok = parse_ts(vf_raw) <= as_of
        sup_raw = r.get("superseded_at")
        if sup_raw is None or sup_raw == "infinity":
            sup_ok = True
        else:
            sup_ok = parse_ts(sup_raw) > as_of
        if vf_ok and sup_ok:
            out.append(r)
    return out


def rows_to_day_inputs(snapshot: dict[str, Any], *, as_of: datetime | None = None) -> dict[str, Any]:
    """Convert the JSONB payload from api.read('day', ...) into compute_day arguments."""
    if as_of is not None and snapshot.get("usual_runs_history") is not None:
        raw_runs = _filter_bitemporal(snapshot.get("usual_runs_history") or [], as_of)
    else:
        raw_runs = _active_runs_from_snapshot(snapshot)

    if as_of is not None and snapshot.get("usual_rides_history") is not None:
        raw_rides = _filter_bitemporal(snapshot.get("usual_rides_history") or [], as_of)
    else:
        raw_rides = _active_rides_from_snapshot(snapshot)

    norm_rides = [_norm_usual_ride(r) for r in raw_rides]
    clean_rides = [_strip_ride_internal(r) for r in norm_rides]
    clean_runs = [_strip_run_internal(r) for r in raw_runs]
    clean_enrolments = [_strip_enrolment_internal(e) for e in (snapshot.get("enrolments") or [])]

    academy: dict[str, Any] = {
        "periods": list(snapshot.get("periods") or []),
        "closed_days": list(snapshot.get("closed_days") or []),
        "vehicles": list(snapshot.get("vehicles") or []),
        "places": list(snapshot.get("places") or []),
        "guardians": list(snapshot.get("guardians") or []),
        "children": list(snapshot.get("children") or []),
        "child_guardians": list(snapshot.get("child_guardians") or []),
        "runs": clean_runs,
        "usual_rides": clean_rides,
        "enrolments": clean_enrolments,
    }

    weekday_states: dict[tuple[str, str], dict[str, str]] = {}
    for ws in snapshot.get("weekday_states") or []:
        key = (ws["period"], ws["weekday"])
        entry = weekday_states.setdefault(key, {"in": "draft", "home": "draft"})
        entry[ws["way"]] = ws["state"]

    day_changes: list[dict[str, Any]] = []
    for ch in snapshot.get("day_changes") or []:
        item: dict[str, Any] = {
            "seq": int(ch["seq"]),
            "press": ch["press"],
            "date": ch["date"],
            "child": ch["child"],
            "aspect": ch["aspect"],
            "value": ch["value"],
            "at": parse_ts(ch["at"]),
            "who_said": ch.get("who_said"),
        }
        if ch.get("way") is not None:
            item["way"] = ch["way"]
        if ch.get("device") is not None:
            item["device"] = ch["device"]
            item["line"] = bool(ch.get("line", True))
            item["saw_gen"] = ch.get("saw_gen")
            item["saw_day"] = ch.get("saw_day")
            item["gen"] = ch.get("gen")
            item["write_day"] = ch.get("write_day")
            item["day_version"] = ch.get("day_version")
        if ch.get("press_action") is not None:
            item["press_action"] = ch["press_action"]
        if ch.get("undo_of") is not None:
            item["undo_of"] = ch["undo_of"]
        day_changes.append(item)

    run_day_overrides: list[dict[str, Any]] = []
    for rd in snapshot.get("run_days") or []:
        rd_item: dict[str, Any] = {
            "seq": int(rd["seq"]),
            "press": rd.get("press"),
            "date": rd["date"],
            "run": rd["run"],
            "kind": rd["kind"],
            "van": rd["van"],
            "way": rd["way"],
            "leaves": rd["leaves"],
            "ends": rd.get("ends"),
            "at": parse_ts(rd["at"]),
            "undone": bool(rd.get("undone")),
        }
        if rd.get("undone_at") is not None:
            rd_item["undone_at"] = parse_ts(rd["undone_at"])
        run_day_overrides.append(rd_item)

    arrivals: list[dict[str, Any]] = []
    for ar in snapshot.get("arrivals") or []:
        a_item: dict[str, Any] = {
            "seq": int(ar["seq"]),
            "press": ar["press"],
            "kind": ar["kind"],
            "child": ar["child"],
            "date": ar["date"],
            "at": parse_ts(ar["at"]),
        }
        if ar.get("arrival_press") is not None:
            a_item["arrival_press"] = ar["arrival_press"]
        if ar.get("press_action") is not None:
            a_item["press_action"] = ar["press_action"]
        if ar.get("undo_of") is not None:
            a_item["undo_of"] = ar["undo_of"]
        if ar.get("device") is not None:
            a_item["device"] = ar["device"]
            a_item["line"] = bool(ar.get("line", True))
            a_item["saw_gen"] = ar.get("saw_gen")
            a_item["saw_day"] = ar.get("saw_day")
            a_item["gen"] = ar.get("gen")
            a_item["write_day"] = ar.get("write_day")
            a_item["day_version"] = ar.get("day_version")
        arrivals.append(a_item)

    choices: list[dict[str, Any]] = []
    for oc in snapshot.get("choices") or []:
        choices.append(
            {
                "press": oc["press"],
                "orig_press_id": oc.get("orig_press_id") or oc["press"],
                "date": oc["date"],
                "child": oc.get("child"),
                "way": oc.get("way"),
                "aspect": oc["aspect"],
                "scope": oc.get("scope") or "today",
                "weekday": oc.get("weekday"),
                "mine": oc.get("mine"),
                "current": oc.get("current"),
                "since": _norm_ts_str(oc.get("since")),
                "settled": bool(oc.get("settled")),
            }
        )

    aliases_snap = dict(snapshot.get("aliases") or {}) or None
    fresh_rides: dict[tuple[str, str, str, str], datetime] = {}
    for r in norm_rides:
        fa = r.get("fresh_at")
        if fa is not None:
            fresh_rides[(r["period"], r["weekday"], r["way"], resolve_alias(r["child"], aliases_snap))] = parse_ts(fa)

    issues = [_norm_issue(raw) for raw in (snapshot.get("issues") or [])]

    day_presses: list[dict[str, Any]] = []
    for p in snapshot.get("presses") or []:
        day_presses.append(
            {
                "press": p["press"],
                "action": p["action"],
                "children": list(p.get("children") or []),
                "pressed_at": _norm_ts_str(p["pressed_at"]),
                "undone": bool(p.get("undone")),
                "undo": bool(p.get("undo")),
            }
        )

    closed_day_events: list[dict[str, Any]] = []
    for ev in snapshot.get("closed_day_events") or []:
        closed_day_events.append(
            {
                "press": ev["press"],
                "state": ev["state"],
                "prev_state": ev.get("prev_state"),
                "had_row": bool(ev.get("had_row", True)),
                "at": parse_ts(ev["at"]),
                "seq": int(ev.get("seq", 0)),
                "undone": bool(ev.get("undone")),
                "undone_at": parse_ts(ev["undone_at"]) if ev.get("undone_at") is not None else None,
            }
        )
    closed_day_events.sort(key=lambda e: (e["at"], e["seq"]))

    return {
        "date_str": snapshot["date"],
        "gen": int(snapshot.get("generation", 1)),
        "version": int(snapshot.get("day_version", 0)),
        "academy": academy,
        "day_changes": day_changes,
        "run_day_overrides": run_day_overrides,
        "arrivals": arrivals,
        "issues": issues,
        "choices": choices,
        "weekday_states": weekday_states,
        "usual_rides": academy["usual_rides"],
        "usual_runs": academy["runs"],
        "enrolments": clean_enrolments,
        "deleted_children": set(snapshot.get("deleted_children") or []),
        "fresh_rides": fresh_rides,
        "day_presses": day_presses,
        "closed_day_events": closed_day_events,
    }


def _make_snapshot_at_fn(snapshot: dict[str, Any], reference_today: str) -> Any:
    """Build snapshot_at_fn directly from bitemporal DB rows (no press replay)."""
    runs_hist = snapshot.get("usual_runs_history")
    rides_hist = snapshot.get("usual_rides_history")
    if runs_hist is None or rides_hist is None:
        return None

    date_str = snapshot["date"]
    period_id = snapshot.get("period_id")
    base_periods: list[dict[str, Any]] = list(snapshot.get("periods") or [])
    period_changes_raw = snapshot.get("period_changes") or []
    period_changes = sorted(
        (
            {
                "action": pc["action"],
                "period": pc["period"],
                "from": pc.get("from"),
                "to": pc.get("to"),
                "prev_to": pc.get("prev_to"),
                "at": parse_ts(pc["at"]),
                "seq": int(pc.get("seq", 0)),
            }
            for pc in period_changes_raw
        ),
        key=lambda x: (x["at"], x["seq"]),
        reverse=True,
    )
    period_boundaries = sorted({pc["at"] for pc in period_changes})
    periods_cache: dict[int, list[dict[str, Any]]] = {}

    def _periods_at(target_dt: datetime) -> list[dict[str, Any]]:
        if not period_changes or target_dt >= period_boundaries[-1]:
            return base_periods
        pb = bisect_right(period_boundaries, target_dt)
        if pb in periods_cache:
            return periods_cache[pb]
        s_periods = copy.deepcopy(base_periods)
        by_id = {p["period"]: p for p in s_periods}
        for pc in period_changes:
            if pc["at"] <= target_dt:
                break
            p_obj = by_id.get(pc["period"])
            if p_obj is None:
                continue
            spans = p_obj.get("spans") or []
            if pc["action"] in ("period_open", "period_again"):
                for idx in range(len(spans) - 1, -1, -1):
                    if spans[idx].get("from") == pc["from"] and spans[idx].get("to") == pc["to"]:
                        del spans[idx]
                        break
            elif pc["action"] == "period_close" and spans:
                spans[-1]["to"] = pc["prev_to"]
        periods_cache[pb] = s_periods
        return s_periods

    def _period_id_at(target_dt: datetime) -> str | None:
        if not period_changes or target_dt >= period_boundaries[-1]:
            return period_id
        p_then = period_for_date(_periods_at(target_dt), date_str)
        return p_then["period"] if p_then is not None else None

    weekday = weekday_of(date_str)
    aliases: dict[str, str] = dict(snapshot.get("aliases") or {})
    alias_times_raw = snapshot.get("alias_times") or {}
    alias_times: dict[str, datetime] = {
        m: parse_ts(v) for m, v in alias_times_raw.items() if m in aliases and v is not None
    }
    alias_boundaries = sorted(alias_times.values())
    places_by_id = {p["place"]: p for p in (snapshot.get("places") or [])}
    guardians_by_id = {g["person"]: g for g in (snapshot.get("guardians") or [])}
    base_links = list(snapshot.get("child_guardians") or [])
    link_map = _guardian_link_map(base_links, aliases or None)
    cg_hist_raw = snapshot.get("child_guardians_history") or []
    cg_hist_parsed = [
        (
            None if h.get("valid_from_at") in (None, "-infinity") else parse_ts(h["valid_from_at"]),
            resolve_alias(h["child"], aliases) if aliases else h["child"],
            h["person"],
            {"child": h["child"], "person": h["person"], "relation": h["relation"], "is_contact": bool(h["is_contact"]), "may_call": bool(h["may_call"])},
        )
        for h in cg_hist_raw
    ]
    cg_hist_boundaries = sorted({vf for vf, _, _, _ in cg_hist_parsed if vf is not None})
    cg_link_cache: dict[int, dict[tuple[str, str], dict[str, Any]]] = {}

    def _link_map_at(target_dt: datetime) -> dict[tuple[str, str], dict[str, Any]]:
        if not cg_hist_parsed:
            return link_map
        cb = bisect_right(cg_hist_boundaries, target_dt)
        cached = cg_link_cache.get(cb)
        if cached is not None:
            return cached
        lm = dict(link_map)
        for vf, cid, pid, entry in cg_hist_parsed:
            if vf is None or vf <= target_dt:
                lm[(cid, pid)] = entry
        cg_link_cache[cb] = lm
        return lm
    deleted_children = set(snapshot.get("deleted_children") or [])
    children_by_id = {
        c["child"]: c
        for c in (snapshot.get("children") or [])
        if c["child"] not in deleted_children and c["child"] not in aliases
    }
    clean_enrolments = [_strip_enrolment_internal(e) for e in (snapshot.get("enrolments") or [])]

    all_changes: list[dict[str, Any]] = []
    for ch in snapshot.get("day_changes") or []:
        rc = resolve_alias(ch["child"], aliases) if aliases else ch["child"]
        item = {
            "seq": int(ch["seq"]),
            "press": ch["press"],
            "date": ch["date"],
            "child": rc,
            "aspect": ch["aspect"],
            "value": ch["value"],
            "at": parse_ts(ch["at"]),
            "who_said": ch.get("who_said"),
        }
        if rc != ch["child"]:
            item["_orig_child"] = ch["child"]
        if ch.get("way") is not None:
            item["way"] = ch["way"]
        if ch.get("press_action") is not None:
            item["press_action"] = ch["press_action"]
        if ch.get("undo_of") is not None:
            item["undo_of"] = ch["undo_of"]
        all_changes.append(item)

    all_overrides: list[dict[str, Any]] = []
    for rd in snapshot.get("run_days") or []:
        rd_item = {
            "seq": int(rd["seq"]),
            "press": rd.get("press"),
            "date": rd["date"],
            "run": rd["run"],
            "kind": rd["kind"],
            "van": rd["van"],
            "way": rd["way"],
            "leaves": rd["leaves"],
            "ends": rd.get("ends"),
            "at": parse_ts(rd["at"]),
            "undone": bool(rd.get("undone")),
        }
        if rd.get("undone_at") is not None:
            rd_item["undone_at"] = parse_ts(rd["undone_at"])
        all_overrides.append(rd_item)

    all_arrivals: list[dict[str, Any]] = []
    for ar in snapshot.get("arrivals") or []:
        a_item = {
            "seq": int(ar["seq"]),
            "press": ar["press"],
            "kind": ar["kind"],
            "child": resolve_alias(ar["child"], aliases) if aliases else ar["child"],
            "date": ar["date"],
            "at": parse_ts(ar["at"]),
        }
        if ar.get("arrival_press") is not None:
            a_item["arrival_press"] = ar["arrival_press"]
        if ar.get("press_action") is not None:
            a_item["press_action"] = ar["press_action"]
        if ar.get("undo_of") is not None:
            a_item["undo_of"] = ar["undo_of"]
        all_arrivals.append(a_item)

    def _by_child(rows: list[dict[str, Any]], alias_map: dict[str, str] | None) -> dict[str, list[dict[str, Any]]]:
        by_child: dict[str, list[dict[str, Any]]] = {}
        for en in rows:
            ec = resolve_alias(en["child"], alias_map) if alias_map else en["child"]
            by_child.setdefault(ec, []).append(dict(en, child=ec) if ec != en["child"] else en)
        return by_child

    # Point 8: an enrolment that was set or ended after a moment stood otherwise at that moment.
    # Its terms carry the whole of it: an end cuts them at the last day.
    term_hist = [
        (
            None if t["valid_from_at"] in (None, "-infinity") else parse_ts(t["valid_from_at"]),
            None if t.get("superseded_at") in (None, "infinity") else parse_ts(t["superseded_at"]),
            t,
        )
        for t in (snapshot.get("enrolment_terms_history") or [])
    ]
    term_boundaries = sorted({x for vf, sup, _ in term_hist for x in (vf, sup) if x is not None})
    enrolments_cache: dict[int, tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]] = {}

    def _enrolments_at(target_dt: datetime) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        eb = bisect_right(term_boundaries, target_dt)
        cached = enrolments_cache.get(eb)
        if cached is not None:
            return cached
        rows = clean_enrolments
        if eb < len(term_boundaries):
            changed = {t["enrolment"] for vf, sup, t in term_hist if any(x is not None and x > target_dt for x in (vf, sup))}
            in_hist = {int(t["seq"]) for _vf, _sup, t in term_hist}
            rows = []
            for raw, clean in zip(snapshot.get("enrolments") or [], clean_enrolments, strict=True):
                if raw["enrolment"] not in changed:
                    rows.append(clean)
                    continue
                terms = [t for t in (raw.get("terms") or []) if int(t["seq"]) not in in_hist] + [
                    t
                    for vf, sup, t in term_hist
                    if t["enrolment"] == raw["enrolment"]
                    and (vf is None or vf <= target_dt)
                    and (sup is None or sup > target_dt)
                ]
                rows.append(_strip_enrolment_internal(dict(raw, left=None, leave_reason=None, terms=terms)))
        out = (rows, _by_child(rows, aliases or None))
        enrolments_cache[eb] = out
        return out

    changes_by_child: dict[str, list[dict[str, Any]]] = {}
    for ch in all_changes:
        changes_by_child.setdefault(ch["child"], []).append(ch)
    arrivals_by_child: dict[str, list[dict[str, Any]]] = {}
    for ar in all_arrivals:
        arrivals_by_child.setdefault(ar["child"], []).append(ar)

    def _parse_bitemporal_raw(
        rows: list[dict[str, Any]],
    ) -> list[tuple[datetime | None, datetime | None, dict[str, Any]]]:
        return [
            (
                None if r.get("valid_from_at") in (None, "-infinity") else parse_ts(r["valid_from_at"]),
                None if r.get("superseded_at") in (None, "infinity") else parse_ts(r["superseded_at"]),
                r,
            )
            for r in rows
        ]

    def _filter_undone_bitemporal(rows: list[dict[str, Any]], key_fn: Any) -> list[tuple[datetime | None, datetime | None, dict[str, Any]]]:
        """Rule 7 (van_gone only): drop undone usual_run/usual_ride rows and close the gap in prior/restored rows."""
        undone_ids = {
            r["undo_of"]
            for r in rows
            if r.get("press_action") == "undo" and r.get("undo_of")
        }
        has_undone_flag = any(r.get("undone_by_undo") for r in rows)
        if not undone_ids and not has_undone_flag:
            return _parse_bitemporal_raw(rows)
        # Track each undone (key, start_vf) -> end_sup so the prior row extends across the undone interval.
        extend_map: dict[tuple[Any, datetime], datetime] = {}
        kept_rows: list[tuple[Any, datetime | None, datetime | None, dict[str, Any]]] = []
        for r in rows:
            pid_r = r.get("press_id")
            vf = None if r.get("valid_from_at") in (None, "-infinity") else parse_ts(r["valid_from_at"])
            sup = None if r.get("superseded_at") in (None, "infinity") else parse_ts(r["superseded_at"])
            k = key_fn(r)
            if bool(r.get("undone_by_undo")) or (pid_r is not None and pid_r in undone_ids):
                if vf is not None and sup is not None:
                    prev_end = extend_map.get((k, vf))
                    if prev_end is None or sup > prev_end:
                        extend_map[(k, vf)] = sup
                continue
            kept_rows.append((k, vf, sup, r))

        # Apply extensions (handling chained undone presses on the same key).
        extended_keys: set[tuple[Any, datetime]] = set()
        out_with_keys: list[tuple[Any, datetime | None, datetime | None, dict[str, Any]]] = []
        for k, vf, sup, r in kept_rows:
            cur_sup = sup
            while cur_sup is not None and (k, cur_sup) in extend_map:
                nxt = extend_map[(k, cur_sup)]
                if nxt <= cur_sup:
                    break
                extended_keys.add((k, cur_sup))
                cur_sup = nxt
            out_with_keys.append((k, vf, cur_sup, r))

        # Fallback if a prior row was outside v_hist_cutoff: pull the restored row back to the undone start.
        pull_map: dict[tuple[Any, datetime], datetime] = {
            (k, end_dt): start_dt
            for (k, start_dt), end_dt in extend_map.items()
            if (k, start_dt) not in extended_keys
        }
        out: list[tuple[datetime | None, datetime | None, dict[str, Any]]] = []
        for k, vf, sup, r in out_with_keys:
            cur_vf = vf
            if cur_vf is not None and (k, cur_vf) in pull_map:
                cur_vf = pull_map[(k, cur_vf)]
            out.append((cur_vf, sup, r))
        return out

    def _build_hist_mode(exclude_undone: bool) -> dict[str, Any]:
        if exclude_undone:
            rp_raw = _filter_undone_bitemporal(runs_hist, lambda r: (r["period"], r["weekday"], r["run"]))
            dp_raw = _filter_undone_bitemporal(
                rides_hist,
                lambda r: (r["period"], r["weekday"], r["way"], resolve_alias(r["child"], aliases) if aliases else r["child"]),
            )
        else:
            rp_raw = _parse_bitemporal_raw(runs_hist)
            dp_raw = _parse_bitemporal_raw(rides_hist)
        runs_parsed = [(vf, sup, _strip_run_internal(r)) for vf, sup, r in rp_raw]
        rides_parsed = [
            (
                vf,
                sup,
                _strip_ride_internal(_norm_usual_ride(r)),
                (r["period"], r["weekday"], r["way"], resolve_alias(r["child"], aliases) if aliases else r["child"], parse_ts(r["fresh_at"])) if r.get("fresh_at") is not None else None,
            )
            for vf, sup, r in dp_raw
        ]
        return {
            "runs_parsed": runs_parsed,
            "rides_parsed": rides_parsed,
            "runs_boundaries": sorted({t for vf, sup, _ in runs_parsed for t in (vf, sup) if t is not None}),
            "rides_boundaries": sorted({t for vf, sup, _, _ in rides_parsed for t in (vf, sup) if t is not None}),
            "hist_cache": {},
            "views_cache": {},
            "prev_state": [None],
        }

    mode_cache: dict[bool, dict[str, Any]] = {}
    ov_ts = sorted(
        t
        for ov in all_overrides
        for t in (ov["at"], ov.get("undone_at"))
        if t is not None
    )
    ch_ts = sorted(ch["at"] for ch in all_changes)
    ar_ts = sorted(ar["at"] for ar in all_arrivals)
    sorted_child_ids = sorted(children_by_id.keys())

    def _snap_with_aliases_at(
        target_dt: datetime,
        mc: dict[str, Any],
        cur_aliases: dict[str, str] | None,
        *,
        exclude_undone: bool,
    ) -> dict[str, dict[str, Any]]:
        """Slow path when at least one same_child alias happened strictly after target_dt."""
        s_runs = [
            row
            for vf, sup, row in mc["runs_parsed"]
            if (vf is None or vf <= target_dt) and (sup is None or sup > target_dt)
        ]
        s_rides: list[dict[str, Any]] = []
        s_fresh: dict[tuple[str, str, str, str], datetime] = {}
        raw_rides_src = (
            _filter_undone_bitemporal(
                rides_hist,
                lambda r: (r["period"], r["weekday"], r["way"], resolve_alias(r["child"], cur_aliases) if cur_aliases else r["child"]),
            )
            if exclude_undone
            else _parse_bitemporal_raw(rides_hist)
        )
        for vf, sup, r in raw_rides_src:
            if (vf is None or vf <= target_dt) and (sup is None or sup > target_dt):
                s_rides.append(_strip_ride_internal(_norm_usual_ride(r)))
                if r.get("fresh_at") is not None:
                    rc = resolve_alias(r["child"], cur_aliases) if cur_aliases else r["child"]
                    s_fresh[(r["period"], r["weekday"], r["way"], rc)] = parse_ts(r["fresh_at"])
        s_ride_index = _build_ride_index(s_rides, cur_aliases)
        raw_ch = [
            {
                "seq": int(ch["seq"]),
                "press": ch["press"],
                "date": ch["date"],
                "child": resolve_alias(ch["child"], cur_aliases) if cur_aliases else ch["child"],
                "aspect": ch["aspect"],
                "value": ch["value"],
                "at": parse_ts(ch["at"]),
                "who_said": ch.get("who_said"),
                **({"_orig_child": ch["child"]} if cur_aliases and resolve_alias(ch["child"], cur_aliases) != ch["child"] else {}),
                **({"way": ch["way"]} if ch.get("way") is not None else {}),
                **({"press_action": ch["press_action"]} if ch.get("press_action") is not None else {}),
                **({"undo_of": ch["undo_of"]} if ch.get("undo_of") is not None else {}),
            }
            for ch in (snapshot.get("day_changes") or [])
        ]
        raw_ar = [
            {
                "seq": int(ar["seq"]),
                "press": ar["press"],
                "kind": ar["kind"],
                "child": resolve_alias(ar["child"], cur_aliases) if cur_aliases else ar["child"],
                "date": ar["date"],
                "at": parse_ts(ar["at"]),
                **({"arrival_press": ar["arrival_press"]} if ar.get("arrival_press") is not None else {}),
                **({"press_action": ar["press_action"]} if ar.get("press_action") is not None else {}),
                **({"undo_of": ar["undo_of"]} if ar.get("undo_of") is not None else {}),
            }
            for ar in (snapshot.get("arrivals") or [])
        ]
        s_enrolments = _enrolments_at(target_dt)[0]
        en_by_c = _by_child(s_enrolments, cur_aliases)
        ch_by_c: dict[str, list[dict[str, Any]]] = {}
        for ch in raw_ch:
            ch_by_c.setdefault(ch["child"], []).append(ch)
        ar_by_c: dict[str, list[dict[str, Any]]] = {}
        for ar in raw_ar:
            ar_by_c.setdefault(ar["child"], []).append(ar)
        lm = _guardian_link_map(base_links, cur_aliases)
        for vf, _cid_res, pid, entry in cg_hist_parsed:
            if vf is None or vf <= target_dt:
                ec = resolve_alias(entry["child"], cur_aliases) if cur_aliases else entry["child"]
                lm[(ec, pid)] = entry
        s_period_id = _period_id_at(target_dt)
        s_runs_map = _day_runs_for_date(
            s_period_id, weekday, s_runs, all_overrides, date_str, target_dt, exclude_undone=exclude_undone
        )
        c_by_id = {
            c["child"]: c
            for c in (snapshot.get("children") or [])
            if c["child"] not in deleted_children and (not cur_aliases or c["child"] not in cur_aliases)
        }
        s_states: dict[str, dict[str, Any]] = {}
        for cid in sorted(c_by_id.keys()):
            st = _resolve_child_day_state(
                cid,
                date_str,
                s_period_id,
                weekday,
                target_dt,
                target_dt,
                s_rides,
                raw_ch,
                raw_ar,
                s_enrolments,
                places_by_id,
                guardians_by_id,
                lm,
                s_runs_map,
                s_fresh,
                reference_today=reference_today,
                is_provisional=bool(c_by_id[cid]["provisional"]),
                ride_index=s_ride_index,
                enrolments_by_child=en_by_c,
                changes_by_child=ch_by_c,
                arrivals_by_child=ar_by_c,
                exclude_undone=exclude_undone,
            )
            if st is not None:
                s_states[cid] = st
        views: dict[str, dict[str, Any]] = {}
        for rid, rinfo in s_runs_map.items():
            views[rid] = {
                "run": rid,
                "van": rinfo["van"],
                "way": rinfo["way"],
                "leaves": rinfo["leaves"],
                "ends": rinfo["ends"],
                "cancelled": bool(rinfo["cancelled"]),
                "entries": _compute_run_entries_from_states(rinfo, s_states, lm, places_by_id),
            }
        return views

    def _snap(d_str: str, target_dt: datetime, *, exclude_undone: bool = False) -> dict[str, dict[str, Any]]:
        if d_str != date_str:
            return {}
        mc = mode_cache.get(exclude_undone)
        if mc is None:
            mc = _build_hist_mode(exclude_undone)
            mode_cache[exclude_undone] = mc
        if alias_boundaries and target_dt < alias_boundaries[-1]:
            cur_aliases = {
                m: k for m, k in aliases.items() if m in alias_times and alias_times[m] <= target_dt
            } or None
            return _snap_with_aliases_at(target_dt, mc, cur_aliases, exclude_undone=exclude_undone)
        runs_hist_parsed = mc["runs_parsed"]
        rides_hist_parsed = mc["rides_parsed"]
        runs_boundaries = mc["runs_boundaries"]
        rides_boundaries = mc["rides_boundaries"]
        hist_cache = mc["hist_cache"]
        views_cache = mc["views_cache"]
        prev_state = mc["prev_state"]
        pb = bisect_right(period_boundaries, target_dt) if period_boundaries else 0
        rb = bisect_right(runs_boundaries, target_dt)
        db = bisect_right(rides_boundaries, target_dt)
        ob = bisect_right(ov_ts, target_dt)
        cb = bisect_right(ch_ts, target_dt)
        ab = bisect_right(ar_ts, target_dt)
        eb = bisect_right(term_boundaries, target_dt)
        vkey = (pb, rb, db, eb, ob, cb, ab, bisect_right(cg_hist_boundaries, target_dt) if cg_hist_parsed else 0)
        cached_views = views_cache.get(vkey)
        if cached_views is not None:
            return cached_views
        s_period_id = _period_id_at(target_dt)
        cur_link_map = _link_map_at(target_dt)
        s_enrolments, s_enrolments_by_child = _enrolments_at(target_dt)

        hkey = (pb, rb, db)
        cached_hist = hist_cache.get(hkey)
        if cached_hist is not None:
            s_runs, s_rides, s_fresh, s_ride_index = cached_hist
        else:
            s_runs = [
                row
                for vf, sup, row in runs_hist_parsed
                if (vf is None or vf <= target_dt) and (sup is None or sup > target_dt)
            ]
            s_rides = []
            s_fresh = {}
            for vf, sup, row, fr in rides_hist_parsed:
                if (vf is None or vf <= target_dt) and (sup is None or sup > target_dt):
                    s_rides.append(row)
                    if fr is not None:
                        s_fresh[(fr[0], fr[1], fr[2], fr[3])] = fr[4]
            s_ride_index = _build_ride_index(s_rides, aliases or None)
            hist_cache[hkey] = (s_runs, s_rides, s_fresh, s_ride_index)

        ps = prev_state[0]
        base_key = (pb, rb, db, eb, ob, bisect_right(cg_hist_boundaries, target_dt) if cg_hist_parsed else 0)
        if ps is not None and ps[0] == base_key:
            lo_dt = ps[1] if ps[1] <= target_dt else target_dt
            hi_dt = target_dt if ps[1] <= target_dt else ps[1]
            dirty_cids = {
                ch["child"]
                for ch in all_changes
                if lo_dt < ch["at"] <= hi_dt
            } | {
                ar["child"]
                for ar in all_arrivals
                if lo_dt < ar["at"] <= hi_dt
            }
            s_runs_map = ps[3]
            s_states = dict(ps[2])
            for cid in dirty_cids:
                if cid not in children_by_id:
                    continue
                st = _resolve_child_day_state(
                    cid,
                    date_str,
                    s_period_id,
                    weekday,
                    target_dt,
                    target_dt,
                    s_rides,
                    all_changes,
                    all_arrivals,
                    s_enrolments,
                    places_by_id,
                    guardians_by_id,
                    cur_link_map,
                    s_runs_map,
                    s_fresh,
                    reference_today=reference_today,
                    is_provisional=bool(children_by_id[cid]["provisional"]),
                    ride_index=s_ride_index,
                    enrolments_by_child=s_enrolments_by_child,
                    changes_by_child=changes_by_child,
                    arrivals_by_child=arrivals_by_child,
                    exclude_undone=exclude_undone,
                )
                if st is not None:
                    s_states[cid] = st
                else:
                    s_states.pop(cid, None)
        else:
            s_runs_map = _day_runs_for_date(s_period_id, weekday, s_runs, all_overrides, date_str, target_dt, exclude_undone=exclude_undone)
            s_states = {}
            for cid in sorted_child_ids:
                st = _resolve_child_day_state(
                    cid,
                    date_str,
                    s_period_id,
                    weekday,
                    target_dt,
                    target_dt,
                    s_rides,
                    all_changes,
                    all_arrivals,
                    s_enrolments,
                    places_by_id,
                    guardians_by_id,
                    cur_link_map,
                    s_runs_map,
                    s_fresh,
                    reference_today=reference_today,
                    is_provisional=bool(children_by_id[cid]["provisional"]),
                    ride_index=s_ride_index,
                    enrolments_by_child=s_enrolments_by_child,
                    changes_by_child=changes_by_child,
                    arrivals_by_child=arrivals_by_child,
                    exclude_undone=exclude_undone,
                )
                if st is not None:
                    s_states[cid] = st

        prev_state[0] = (base_key, target_dt, s_states, s_runs_map)
        views: dict[str, dict[str, Any]] = {}
        for rid, rinfo in s_runs_map.items():
            ents = _compute_run_entries_from_states(
                rinfo,
                s_states,
                cur_link_map,
                places_by_id,
            )
            views[rid] = {
                "run": rid,
                "van": rinfo["van"],
                "way": rinfo["way"],
                "leaves": rinfo["leaves"],
                "ends": rinfo["ends"],
                "cancelled": bool(rinfo["cancelled"]),
                "entries": ents,
            }
        views_cache[vkey] = views
        return views

    _snap.periods_at = _periods_at  # type: ignore[attr-defined]
    return _snap


def compute_day_from_snapshot(
    snapshot: dict[str, Any],
    now_dt: datetime,
    *,
    late_minutes: int = 20,
    ready_minutes: int = 10,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Run studio.rules.compute_day over a DB day snapshot."""
    inp = rows_to_day_inputs(snapshot, as_of=as_of)
    ref_today = to_kst_date(now_dt)
    snap_fn = _make_snapshot_at_fn(snapshot, ref_today) if as_of is None else None
    arrivals_used = bool(snapshot.get("arrivals_used"))
    aliases = dict(snapshot.get("aliases") or {}) or None
    alias_times_raw = snapshot.get("alias_times") or {}
    alias_times = (
        {m: parse_ts(v) for m, v in alias_times_raw.items() if v is not None}
        if alias_times_raw
        else None
    )
    return compute_day(
        now_dt=now_dt,
        late_minutes=late_minutes,
        ready_minutes=ready_minutes,
        reference_today=ref_today,
        arrivals_used=arrivals_used,
        aliases=aliases,
        alias_times=alias_times,
        snapshot_at_fn=snap_fn,
        periods_at_fn=getattr(snap_fn, "periods_at", None),
        cutoff_ts=as_of,
        **inp,
    )


def compute_usual_from_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    now_dt = parse_ts(snapshot["now"])
    academy = {
        "periods": snapshot.get("periods") or [],
        "children": snapshot.get("children") or [],
        "places": snapshot.get("places") or [],
        "guardians": snapshot.get("guardians") or [],
        "child_guardians": snapshot.get("child_guardians") or [],
        "vehicles": snapshot.get("vehicles") or [],
    }
    ws_map: dict[tuple[str, str], dict[str, str]] = {}
    for ws in snapshot.get("weekday_states") or []:
        entry = ws_map.setdefault((ws["period"], ws["weekday"]), {"in": "draft", "home": "draft"})
        entry[ws["way"]] = ws["state"]
    aliases = dict(snapshot.get("aliases") or {}) or None
    guardians_by_id = {g["person"]: g for g in (snapshot.get("guardians") or [])}
    link_map = _guardian_link_map(snapshot.get("child_guardians") or [], aliases)
    runs = [_strip_run_internal(r) for r in (snapshot.get("usual_runs") or [])]
    rides = []
    for r in snapshot.get("usual_rides") or []:
        rr = _strip_ride_internal(_norm_usual_ride(r))
        rr["receive"] = _expand_receiver(rr["child"], rr["receive"], guardians_by_id, link_map)
        rides.append(rr)
    enrolments = [_strip_enrolment_internal(e) for e in (snapshot.get("enrolments") or [])]
    return compute_usual(
        period_id=snapshot["period"],
        weekday=snapshot["weekday"],
        academy=academy,
        usual_runs=runs,
        usual_rides=rides,
        weekday_states=ws_map,
        enrolments=enrolments,
        deleted_children=set(snapshot.get("deleted_children") or []),
        ref_date=to_kst_date(now_dt),
        aliases=aliases,
    )


def compute_keep_from_snapshot(
    snapshot: dict[str, Any],
    *,
    late_minutes: int = 20,
    ready_minutes: int = 10,
    _ignore_was: bool = False,
) -> dict[str, Any]:
    now_dt = parse_ts(snapshot["now"])
    today_str = snapshot["today"]
    day_snaps = {s["date"]: s for s in (snapshot.get("day_snapshots") or [])}
    academy = {
        "periods": snapshot.get("periods") or [],
        "closed_days": snapshot.get("closed_days") or [],
        "vehicles": snapshot.get("vehicles") or [],
        "places": snapshot.get("places") or [],
        "guardians": snapshot.get("guardians") or [],
        "children": snapshot.get("children") or [],
        "child_guardians": snapshot.get("child_guardians") or [],
    }
    ws_map: dict[tuple[str, str], dict[str, str]] = {}
    for ws in snapshot.get("weekday_states") or []:
        entry = ws_map.setdefault((ws["period"], ws["weekday"]), {"in": "draft", "home": "draft"})
        entry[ws["way"]] = ws["state"]
    aliases = dict(snapshot.get("aliases") or {}) or None
    guardians_by_id = {g["person"]: g for g in (snapshot.get("guardians") or [])}
    link_map = _guardian_link_map(snapshot.get("child_guardians") or [], aliases)
    runs = [_strip_run_internal(r) for r in (snapshot.get("usual_runs") or [])]
    rides = []
    for r in snapshot.get("usual_rides") or []:
        rr = _strip_ride_internal(_norm_usual_ride(r))
        rr["receive"] = _expand_receiver(rr["child"], rr["receive"], guardians_by_id, link_map)
        rides.append(rr)
    enrolments = [_strip_enrolment_internal(e) for e in (snapshot.get("enrolments") or [])]
    deleted = set(snapshot.get("deleted_children") or [])

    def _day_fn(d: str) -> dict[str, Any]:
        s = day_snaps[d]
        return compute_day_from_snapshot(s, now_dt, late_minutes=late_minutes, ready_minutes=ready_minutes)

    def _usual_fn(pid: str, wd: str) -> dict[str, Any]:
        return compute_usual(
            period_id=pid,
            weekday=wd,
            academy=academy,
            usual_runs=runs,
            usual_rides=rides,
            weekday_states=ws_map,
            enrolments=enrolments,
            deleted_children=deleted,
            ref_date=today_str,
            aliases=aliases,
        )

    return compute_keep(
        today_date=today_str,
        now_dt=now_dt,
        gen=int(snapshot.get("generation", 1)),
        academy=academy,
        day_fn=_day_fn,
        usual_fn=_usual_fn,
        deleted_children=deleted,
        late_minutes=late_minutes,
        ready_minutes=ready_minutes,
        aliases=aliases,
    )


def build_day_record_payload(day_obj: dict[str, Any], *, day_version: int) -> dict[str, Any]:
    """Build a PII-free frozen day_record payload (IDs only; no labels/phones/places/texts)."""
    runs_out: list[dict[str, Any]] = []
    misses: list[dict[str, Any]] = []
    for r in day_obj.get("runs") or []:
        ents = []
        for e in r.get("entries") or []:
            stop = e.get("stop")
            stop_id = stop["id"] if isinstance(stop, dict) else stop
            rec = e["receive"]
            if rec["kind"] == "call":
                who = rec["who"]
                who_id = who["id"] if isinstance(who, dict) else who
                rec_out: dict[str, Any] = {"kind": "call", "who": who_id, "source": rec.get("source", "table")}
            else:
                rec_out = {"kind": rec["kind"], "source": rec.get("source", "table")}
            item: dict[str, Any] = {"child": e["child"], "stop": stop_id, "receive": rec_out}
            if e.get("at") is not None:
                item["at"] = e["at"]
            ents.append(item)
        r_out = {
            "run": r["run"],
            "van": r["van"],
            "way": r["way"],
            "leaves": r["leaves"],
            "ends": r.get("ends"),
            "state": r["state"],
            "phase": r["phase"],
            "cancelled": bool(r.get("cancelled")),
            "missed": bool(r.get("missed")),
            "needs": list(r.get("needs") or []),
            "entries": ents,
        }
        runs_out.append(r_out)
        if r.get("missed"):
            misses.append({"run": r["run"], "van": r["van"], "leaves": r["leaves"]})
    return {
        "day": day_obj["date"],
        "day_version": day_version,
        "rules_version": RULES_VERSION,
        "snapshot": {
            "date": day_obj["date"],
            "plan": copy.deepcopy(day_obj.get("plan")),
            "closed": copy.deepcopy(day_obj.get("closed")),
            "runs": runs_out,
        },
        "misses": misses,
    }


def hydrate_day_record(record: dict[str, Any], academy_snap: dict[str, Any]) -> dict[str, Any]:
    """Attach labels from P tables onto a frozen day_record snapshot for reading."""
    children_by_id = {c["child"]: c for c in (academy_snap.get("children") or [])}
    places_by_id = {p["place"]: p for p in (academy_snap.get("places") or [])}
    guardians_by_id = {g["person"]: g for g in (academy_snap.get("guardians") or [])}
    link_map = _guardian_link_map(academy_snap.get("child_guardians") or [])

    snap = copy.deepcopy(record["snapshot"])
    for r in snap.get("runs") or []:
        for e in r.get("entries") or []:
            cid = e["child"]
            c = children_by_id.get(cid)
            if c is not None:
                e["label"] = c["label"]
                e["tell"] = c.get("tell")
            sid = e.get("stop")
            if sid is not None and sid in places_by_id:
                e["stop"] = {"id": sid, "label": places_by_id[sid]["label"]}
            rec = e.get("receive") or {}
            if rec.get("kind") == "call" and rec.get("who") in guardians_by_id:
                wid = rec["who"]
                g = guardians_by_id[wid]
                lk = link_map.get((cid, wid))
                rec["who"] = {
                    "id": wid,
                    "label": g.get("label"),
                    "relation": lk["relation"] if lk else "other",
                }
    return {
        "day": record["day"],
        "version": record["version"],
        "day_version": record["day_version"],
        "rules_version": record["rules_version"],
        "misses": copy.deepcopy(record.get("misses") or []),
        "frozen_at": record["frozen_at"],
        "trigger_press_id": record.get("trigger_press_id"),
        "runs": snap.get("runs") or [],
        "plan": snap.get("plan"),
        "closed": snap.get("closed"),
    }


def _run_deltas(before_day: dict[str, Any], after_day: dict[str, Any]) -> list[dict[str, Any]]:
    b_map = {r["run"]: r for r in before_day["runs"]}
    a_map = {r["run"]: r for r in after_day["runs"]}
    deltas: list[dict[str, Any]] = []
    for rid in sorted(set(b_map.keys()) | set(a_map.keys())):
        br = b_map.get(rid)
        ar = a_map.get(rid)
        b_ids = {e["child"] for e in br["entries"]} if br else set()
        a_ids = {e["child"] for e in ar["entries"]} if ar else set()
        out_ids = sorted(b_ids - a_ids)
        in_ids = sorted(a_ids - b_ids)
        changed = (
            br is None
            or ar is None
            or bool(out_ids)
            or bool(in_ids)
            or br["van"] != ar["van"]
            or br["needs"] != ar["needs"]
            or br["leaves"] != ar["leaves"]
            or br["cancelled"] != ar["cancelled"]
            or br["told"] != ar["told"]
            or br["has"] != ar["has"]
            or br["entries"] != ar["entries"]
        )
        if changed and ar is not None:
            deltas.append(
                {
                    "run": rid,
                    "version": ar["version"],
                    "out": out_ids,
                    "in": in_ids,
                    "needs": ar["needs"],
                }
            )
    return deltas


def _current_pressed_presence(
    day_changes: list[dict[str, Any]],
    arrivals: list[dict[str, Any]],
    child_id: str,
    date_str: str,
    aliases: dict[str, str] | None = None,
) -> str:
    cid = resolve_alias(child_id, aliases) if aliases else child_id
    c_arrivals = [ar for ar in arrivals if ar["date"] == date_str and (resolve_alias(ar["child"], aliases) if aliases else ar["child"]) == cid]
    c_arrivals.sort(key=lambda a: (a["at"], a["seq"]))
    undone = {a["arrival_press"] for a in c_arrivals if a["kind"] == "came_undo"}
    active_came = [a for a in c_arrivals if a["kind"] == "came" and a["press"] not in undone]

    c_pres = [
        ch
        for ch in day_changes
        if ch["date"] == date_str and (resolve_alias(ch["child"], aliases) if aliases else ch["child"]) == cid and ch["aspect"] == "presence"
    ]
    c_pres.sort(key=lambda c: (c["at"], c["seq"]))
    latest_pres = c_pres[-1] if c_pres else None

    if active_came and (latest_pres is None or active_came[-1]["at"] >= latest_pres["at"]):
        return "came"
    if latest_pres is not None:
        return "absent" if latest_pres["value"] == "absent" else "none"
    return "none"


def _compute_issue_diffs(
    before_day: dict[str, Any],
    runs_list: list[dict[str, str]],
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    r_map = {r["run"]: r for r in before_day["runs"]}
    out_items: list[dict[str, str]] = []
    in_items: list[dict[str, str]] = []
    for rt in runs_list:
        rid = rt["run"]
        r_obj = r_map.get(rid)
        has_ids = {e["child"] for e in r_obj["has"]["entries"]} if (r_obj and r_obj["has"]) else set()
        ent_ids = {e["child"] for e in entries if e["run"] == rid}
        for cid in sorted(has_ids - ent_ids):
            out_items.append({"run": rid, "child": cid})
        for cid in sorted(ent_ids - has_ids):
            in_items.append({"run": rid, "child": cid})
    return out_items, in_items


def _strip_usual_run_pii(view: dict[str, Any] | None) -> dict[str, Any] | None:
    if view is None:
        return None
    entries: list[dict[str, Any]] = []
    for e in view.get("entries") or []:
        stop = e.get("stop")
        stop_id = stop["id"] if isinstance(stop, dict) else stop
        rec = e["receive"]
        if rec["kind"] == "call":
            who = rec["who"]
            who_id = who["id"] if isinstance(who, dict) else who
            rec_out: dict[str, Any] = {"kind": "call", "who": who_id, "source": rec.get("source", "table")}
        else:
            rec_out = {"kind": rec["kind"], "source": rec.get("source", "table")}
        item: dict[str, Any] = {
            "child": e["child"],
            "stop": stop_id,
            "receive": rec_out,
            "source": e.get("source", "table"),
        }
        if e.get("at") is not None:
            item["at"] = e["at"]
        entries.append(item)
    out: dict[str, Any] = {
        "run": view["run"],
        "van": view["van"],
        "leaves": view["leaves"],
        "entries": entries,
    }
    if "usual_pair" in view:
        out["usual_pair"] = bool(view["usual_pair"])
    if "keep" in view:
        out["keep"] = list(view["keep"])
    if "way" in view:
        out["way"] = view["way"]
    if "ends" in view:
        out["ends"] = view["ends"]
    if view.get("gone"):
        out["gone"] = True
    return out


def _capture_usual_runs(
    inp_state: dict[str, Any],
    date_str: str,
    runs_list: list[dict[str, str]],
    told_entries: list[dict[str, Any]] | None = None,
    aliases: dict[str, str] | None = None,
) -> dict[str, dict[str, Any] | None]:
    day_is_closed = any(
        cd["date"] == date_str and cd.get("state") == "closed"
        for cd in inp_state["academy"]["closed_days"]
    )
    captured: dict[str, dict[str, Any] | None] = {}
    for rt in runs_list:
        rid = rt["run"]
        view = compute_usual_run_view(
            run_id=rid,
            date_str=date_str,
            academy=inp_state["academy"],
            usual_runs=inp_state["usual_runs"],
            usual_rides=inp_state["usual_rides"],
            deleted_children=inp_state["deleted_children"],
            aliases=aliases,
            mask_not_called=True,
        )
        if told_entries is not None:
            view = compute_issue_teaches_for_run(
                usual_view=view, told_run=rt, told_entries=told_entries,
                date_str=date_str, periods=inp_state["academy"]["periods"], usual_runs=inp_state["usual_runs"],
                run_day_overrides=inp_state["run_day_overrides"], day_changes=inp_state["day_changes"],
                arrivals=inp_state["arrivals"], aliases=aliases,
                day_closed=day_is_closed,
            )
        captured[rid] = _strip_usual_run_pii(view)
    return captured


def _van_for_run(before_day: dict[str, Any], inp_state: dict[str, Any], run_id: str, date_str: str) -> str | None:
    for r in before_day["runs"]:
        if r["run"] == run_id:
            return r["van"]
    for ur in inp_state["usual_runs"]:
        if ur["run"] == run_id and in_date_range(date_str, ur.get("from", "0001-01-01"), ur.get("to")):
            return ur["van"]
    return None


def _find_issue_in_snapshots(days_map: dict[str, dict[str, Any]], issue_id: str) -> tuple[str, dict[str, Any]] | None:
    for ds, snap in days_map.items():
        for raw in snap.get("issues") or []:
            if raw["issue"] == issue_id:
                return ds, raw
    return None


def _clone_state_for_after(inp_state: dict[str, Any]) -> dict[str, Any]:
    """Shallow-clone inp_state so mutations for after_day never touch inp_state or deep-copy static academy data."""
    after = dict(inp_state)
    after["version"] = inp_state["version"] + 1
    after["academy"] = dict(inp_state["academy"])
    after["academy"]["closed_days"] = [dict(cd) for cd in inp_state["academy"]["closed_days"]]
    after["closed_day_events"] = [dict(ev) for ev in (inp_state.get("closed_day_events") or [])]
    after["day_changes"] = list(inp_state["day_changes"])
    after["run_day_overrides"] = list(inp_state["run_day_overrides"])
    after["arrivals"] = list(inp_state["arrivals"])
    after["issues"] = [dict(iss, known=list(iss["known"])) for iss in inp_state["issues"]]
    after["choices"] = list(inp_state["choices"])
    after["weekday_states"] = {k: dict(v) for k, v in inp_state["weekday_states"].items()}
    after["usual_rides"] = list(inp_state["usual_rides"])
    after["usual_runs"] = list(inp_state["usual_runs"])
    after["academy"]["usual_rides"] = after["usual_rides"]
    after["academy"]["runs"] = after["usual_runs"]
    return after


def _apply_from_date_snapshot(
    inp_state: dict[str, Any],
    *,
    period_id: str | None,
    weekday: str,
    date_str: str,
    new_rows_for_key: list[dict[str, Any]],
    match_fn: Any,
) -> dict[str, Any]:
    """Build an after_state snapshot reflecting usual_ride edits on date_str."""
    after = copy.deepcopy(inp_state)
    kept = [r for r in after["usual_rides"] if not match_fn(r)]
    kept.extend([_strip_ride_internal(r) for r in new_rows_for_key])
    after["usual_rides"] = kept
    after["academy"]["usual_rides"] = kept
    return after


def judge_and_build_rows(
    press: dict[str, Any],
    begin_res: dict[str, Any],
    *,
    late_minutes: int = 20,
    ready_minutes: int = 10,
    _ignore_was: bool = False,
    _only_child: str | None = None,
) -> dict[str, Any]:
    """Purely judge any H30 action against begin_res and build api.commit p_rows."""
    pid = press["press"]
    action = press["action"]
    inp = press["input"]
    was = press.get("was")
    online = bool(press.get("line", True))
    cur_device: str | None = begin_res.get("device")
    cur_saw: dict[str, Any] | None = press.get("saw")
    actor = begin_res["person_id"]
    received_at_dt = parse_ts(begin_res["received_at"])
    eff_dt = parse_ts(begin_res["effective_at"])
    days_map: dict[str, dict[str, Any]] = begin_res.get("days") or {}
    extra: dict[str, Any] = begin_res.get("extra") or {}

    def _other_wrote_field_after_saw(inp_state: dict[str, Any], date_str: str, cid: str, way: str | None, field: str, aliases: dict[str, str] | None) -> bool:
        if online:
            return False
        w = newest_field_writer(inp_state["day_changes"], inp_state["arrivals"], date_str, cid, way, field, aliases)
        return not same_queue_writer(w, cur_device, online, cur_saw) and other_writer_after_saw(w, cur_device, cur_saw, date_str)

    def _is_same_queue_day(inp_state: dict[str, Any], date_str: str, cid: str, way: str | None, field: str, aliases: dict[str, str] | None) -> bool:
        w = newest_field_writer(inp_state["day_changes"], inp_state["arrivals"], date_str, cid, way, field, aliases)
        return same_queue_writer(w, cur_device, online, cur_saw)

    def _child_states_for(inp_state: dict[str, Any], date_str: str, aliases: dict[str, str] | None) -> dict[str, dict[str, Any]]:
        acad = inp_state["academy"]
        period_obj = period_for_date(acad["periods"], date_str)
        pid_d = period_obj["period"] if period_obj is not None else None
        wd_d = weekday_of(date_str)
        return resolve_child_day_states(
            date_str=date_str,
            period_id=pid_d,
            weekday=wd_d,
            now_dt=received_at_dt,
            cutoff_ts=None,
            children=acad["children"],
            deleted_children=inp_state["deleted_children"],
            usual_runs=inp_state["usual_runs"],
            run_day_overrides=inp_state["run_day_overrides"],
            usual_rides=inp_state["usual_rides"],
            day_changes=inp_state["day_changes"],
            arrivals=inp_state["arrivals"],
            enrolments=inp_state["enrolments"],
            places_by_id={p["place"]: p for p in acad["places"]},
            guardians_by_id={g["person"]: g for g in acad["guardians"]},
            link_map=_guardian_link_map(acad["child_guardians"], aliases),
            fresh_rides=inp_state["fresh_rides"],
            reference_today=to_kst_date(received_at_dt),
            aliases=aliases,
        )

    def _is_closed_day(day_obj: dict[str, Any]) -> bool:
        cl = day_obj.get("closed")
        return cl is not None and cl.get("state") == "closed"

    def _stop_exists(inp_state: dict[str, Any], stop_id: str | None) -> bool:
        if stop_id is None:
            return True
        return any(p["place"] == stop_id for p in inp_state["academy"]["places"])

    def _pack(rows: dict[str, Any], answer: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        out = dict(rows)
        if "day_version" in out and isinstance(out["day_version"], list):
            dv_items = []
            for item in out["day_version"]:
                if isinstance(item, dict) and "expected_day_version" not in item:
                    d_str = item.get("day")
                    snap_d = days_map.get(d_str) if isinstance(d_str, str) else None
                    if snap_d is not None and "day_version" in snap_d:
                        item = dict(item, expected_day_version=int(snap_d["day_version"]))
                dv_items.append(item)
            out["day_version"] = dv_items
        if "day_record" in out and isinstance(out["day_record"], list):
            dr_items = []
            for item in out["day_record"]:
                if isinstance(item, dict) and "expected_day_version" not in item:
                    d_str = item.get("day")
                    snap_d = days_map.get(d_str) if isinstance(d_str, str) else None
                    if snap_d is not None and "day_version" in snap_d:
                        item = dict(item, expected_day_version=int(snap_d["day_version"]))
                dr_items.append(item)
            out["day_record"] = dr_items
        out["_answer"] = answer
        out["_meta"] = meta
        return out

    def _aliases_for_day(date_str: str) -> dict[str, str] | None:
        snap = days_map.get(date_str)
        if snap and snap.get("aliases"):
            return dict(snap["aliases"])
        return None

    def _eval_day(
        inp_state: dict[str, Any],
        now_dt: datetime,
        *,
        arrivals_used: bool = False,
        snap_fn: Any = None,
    ) -> dict[str, Any]:
        return compute_day(
            now_dt=now_dt,
            late_minutes=late_minutes,
            ready_minutes=ready_minutes,
            reference_today=to_kst_date(now_dt),
            arrivals_used=arrivals_used,
            aliases=_aliases_for_day(inp_state["date_str"]),
            snapshot_at_fn=snap_fn,
            periods_at_fn=getattr(snap_fn, "periods_at", None),
            **inp_state,
        )

    def _bump_eff(
        state: dict[str, Any],
        date_str: str,
        *,
        cids: list[str] | set[str] | None = None,
        run_id: str | None = None,
    ) -> datetime:
        """Match app._next_effective_at so after_state/runs/day_record use the bumped time."""
        max_eff = eff_dt
        if cids is not None:
            cid_set = set(cids)
            for ch in state["day_changes"]:
                if ch["date"] == date_str and ch["child"] in cid_set:
                    cand = ch["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
            for ar in state["arrivals"]:
                if ar["date"] == date_str and ar["child"] in cid_set:
                    cand = ar["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
        if run_id is not None:
            for ov in state["run_day_overrides"]:
                if ov["date"] == date_str and ov["run"] == run_id and not ov.get("undone"):
                    cand = ov["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
        return max_eff

    def _maybe_append_day_record(
        rows: dict[str, Any], date_str: str, after_day: dict[str, Any], day_version: int
    ) -> None:
        snap = days_map.get(date_str)
        if snap and snap.get("has_day_record"):
            rows.setdefault("day_record", []).append(
                build_day_record_payload(after_day, day_version=day_version)
            )

    snap_fn_cache: dict[str, Any] = {}

    def _snap_fn_for(date_str: str) -> Any:
        if date_str in snap_fn_cache:
            return snap_fn_cache[date_str]
        snap = days_map.get(date_str)
        fn = _make_snapshot_at_fn(snap, to_kst_date(received_at_dt)) if snap is not None else None
        snap_fn_cache[date_str] = fn
        return fn

    # ---- day_freeze (internal) ----
    if action == "day_freeze":
        date_str = inp["date"]
        snap = days_map[date_str]
        day_obj = compute_day_from_snapshot(
            snap, received_at_dt, late_minutes=late_minutes, ready_minutes=ready_minutes
        )
        dr_payload = build_day_record_payload(day_obj, day_version=int(snap.get("day_version", 0)))
        return _pack({"day_record": [dr_payload]}, {"day": date_str}, {"date": date_str})

    # ---- child_absent / child_back ----
    if action in ("child_absent", "child_back"):
        date_str = inp["date"]
        aliases = _aliases_for_day(date_str)
        cid = resolve_alias(inp["child"], aliases)
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        if cid in inp_state["deleted_children"]:
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": inp_state["version"]}, {"date": date_str})
        if not any(c["child"] == cid for c in inp_state["academy"]["children"]):
            if online:
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": inp_state["version"]}, {"date": date_str})

        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        if online and _is_closed_day(before_day):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        cur_pres = _current_pressed_presence(inp_state["day_changes"], inp_state["arrivals"], cid, date_str, aliases)
        new_val = "absent" if action == "child_absent" else "back"
        target_state = "absent" if action == "child_absent" else "none"

        if not _ignore_was and cur_pres == was and cur_pres != target_state and _other_wrote_field_after_saw(inp_state, date_str, cid, None, "presence", aliases):
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        if not _ignore_was and cur_pres != was and cur_pres != target_state and not _is_same_queue_day(inp_state, date_str, cid, None, "presence", aliases):
            ans = {
                "press": pid,
                "result": "choose",
                "day": inp_state["version"] + 1,
                "conflicts": [
                    {
                        "child": cid,
                        "way": None,
                        "aspect": "presence",
                        "mine": target_state,
                        "current": cur_pres,
                    }
                ],
                "kept": "driver_last_told",
                "runs": [],
            }
            return _pack(
                {
                    "open_choice": [
                        {
                            "day": date_str,
                            "child": cid,
                            "way": None,
                            "aspect": "presence",
                            "scope": "today",
                            "weekday": None,
                            "mine": target_state,
                            "current": cur_pres,
                        }
                    ],
                    "day_version": [{"day": date_str}],
                },
                ans,
                {"date": date_str, "child": cid, "aspect": "presence"},
            )

        after_state = dict(inp_state)
        after_state["version"] = inp_state["version"] + 1
        after_state["day_changes"] = list(inp_state["day_changes"])
        max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
        eff_use = _bump_eff(after_state, date_str, cids=child_ids(cid, aliases))
        after_state["day_changes"].append(
            {
                "seq": max_seq + 1,
                "press": pid,
                "date": date_str,
                "child": cid,
                "aspect": "presence",
                "value": new_val,
                "at": eff_use,
                "who_said": inp.get("who_said"),
            }
        )
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        ans = {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": after_state["version"],
            "runs": _run_deltas(before_day, after_day),
            "undo": True,
        }
        rows: dict[str, Any] = {
            "day_change": [
                {
                    "day": date_str,
                    "child": cid,
                    "aspect": "presence",
                    "way": None,
                    "value": new_val,
                    "who_said": inp.get("who_said"),
                }
            ],
            "day_version": [{"day": date_str}],
        }
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        return _pack(rows, ans, {"date": date_str, "child": cid, "aspect": "presence", "prev_value": cur_pres})

    # ---- ride_set ----
    if action == "ride_set":
        date_str = inp["date"]
        way = inp["way"]
        mode = inp["mode"]
        run_id = inp.get("run")
        scope = inp["scope"]
        aspect = "way_in" if way == "in" else "way_home"
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))

        if online and scope == "today" and _is_closed_day(before_day):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        if online and "stop" in inp and not _stop_exists(inp_state, inp.get("stop")):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        if scope == "today" and mode == "run" and run_id is not None:
            target_run = next((r for r in before_day["runs"] if r["run"] == run_id), None)
            if target_run is None or target_run.get("way") != way or (online and target_run.get("cancelled")):
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            if online and target_run["phase"] == "over":
                return _pack({}, {"press": pid, "result": "refused", "code": "run_over"}, {})

        was_by_child = {w["child"]: w for w in (was or [])}
        conflicts: list[dict[str, Any]] = []
        applied_children: list[str] = []
        day_change_rows: list[dict[str, Any]] = []
        open_choice_rows: list[dict[str, Any]] = []
        usual_supersede: list[dict[str, Any]] = []
        usual_insert: list[dict[str, Any]] = []
        usual_edits_meta: list[dict[str, Any]] = []
        after_state = _clone_state_for_after(inp_state)
        gone_child: str | None = None

        period_id = extra.get("period_id")
        period_rides = copy.deepcopy(extra.get("usual_rides_for_period") or [])
        wd_today = weekday_of(date_str)
        if scope == "from_date":
            if period_id is None:
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            if mode == "run" and run_id is not None:
                period_runs = extra.get("usual_runs_for_period") or []
                for wd in inp["weekdays"]:
                    if not any(
                        r["period"] == period_id
                        and r["weekday"] == wd
                        and r["run"] == run_id
                        and r["way"] == way
                        and in_date_range(date_str, r.get("from", "0001-01-01"), r.get("to"))
                        for r in period_runs
                    ):
                        return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})

        aliases_rs = _aliases_for_day(date_str) or (dict(extra.get("aliases") or {}) or None)
        cstates_rs = _child_states_for(inp_state, date_str, aliases_rs) if scope == "today" else {}
        for raw_cid in inp["children"]:
            cid = resolve_alias(raw_cid, aliases_rs)
            cids = child_ids(cid, aliases_rs)
            if cid in inp_state["deleted_children"] or not any(c["child"] == cid for c in inp_state["academy"]["children"]):
                gone_child = cid
                continue

            child_snap = next((c for c in before_day["children"] if c["child"] == cid), None)
            cur_ride = child_snap[way] if child_snap is not None else {"mode": "none", "run": None}
            new_ride = {"mode": mode, "run": run_id}
            w_entry = was_by_child.get(raw_cid) or was_by_child.get(cid)

            if scope == "today":
                val_obj: dict[str, Any] = {"mode": mode, "run": run_id}
                if "stop" in inp:
                    val_obj["stop"] = inp["stop"]
                if "receive" in inp:
                    val_obj["receive"] = inp["receive"]
                if "at" in inp:
                    val_obj["at"] = inp["at"]

                if not _ignore_was and w_entry is not None:
                    w_ride = {"mode": w_entry["mode"], "run": w_entry["run"]}
                    c_st = cstates_rs.get(cid)
                    w_state = c_st["way_home" if way == "home" else "way_in"] if c_st is not None else None
                    cur_stop_rs = w_state["stop"] if w_state is not None else None
                    cur_rec_rs = _receiver_to_input(w_state["receive"]) if w_state is not None else {"kind": "not_known"}
                    cur_at_rs = w_state.get("at") if w_state is not None else None
                    if not _json_value_equal(cur_ride, new_ride) and _json_value_equal(cur_ride, w_ride) and _other_wrote_field_after_saw(inp_state, date_str, cid, way, "ride", aliases_rs):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                    if "stop" in inp and cur_stop_rs != inp["stop"] and cur_stop_rs == w_entry.get("stop") and _other_wrote_field_after_saw(inp_state, date_str, cid, way, "stop", aliases_rs):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                    if "receive" in inp and not _receiver_eq(cur_rec_rs, inp["receive"]) and _receiver_eq(cur_rec_rs, w_entry.get("receive")) and _other_wrote_field_after_saw(inp_state, date_str, cid, way, "receive", aliases_rs):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                    if "at" in inp and cur_at_rs != inp["at"] and cur_at_rs == w_entry.get("at") and _other_wrote_field_after_saw(inp_state, date_str, cid, way, "at", aliases_rs):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                    has_conflict = (
                        not _json_value_equal(cur_ride, w_ride)
                        and not _json_value_equal(cur_ride, new_ride)
                        and not _is_same_queue_day(inp_state, date_str, cid, way, "ride", aliases_rs)
                    )
                    if not has_conflict and "stop" in inp:
                        if cur_stop_rs != w_entry.get("stop") and cur_stop_rs != inp["stop"] and not _is_same_queue_day(inp_state, date_str, cid, way, "stop", aliases_rs):
                            has_conflict = True
                    if not has_conflict and "receive" in inp:
                        if not _receiver_eq(cur_rec_rs, w_entry.get("receive")) and not _receiver_eq(cur_rec_rs, inp["receive"]) and not _is_same_queue_day(inp_state, date_str, cid, way, "receive", aliases_rs):
                            has_conflict = True
                    if not has_conflict and "at" in inp:
                        if cur_at_rs != w_entry.get("at") and cur_at_rs != inp["at"] and not _is_same_queue_day(inp_state, date_str, cid, way, "at", aliases_rs):
                            has_conflict = True
                    if has_conflict:
                        mine_c = copy.deepcopy(val_obj)
                        cur_c: dict[str, Any] = {"mode": cur_ride["mode"], "run": cur_ride["run"]}
                        if "stop" in inp:
                            cur_c["stop"] = cur_stop_rs
                        if "receive" in inp:
                            cur_c["receive"] = copy.deepcopy(cur_rec_rs)
                        if "at" in inp:
                            cur_c["at"] = cur_at_rs
                        open_choice_rows.append(
                            {
                                "day": date_str,
                                "child": cid,
                                "way": way,
                                "aspect": aspect,
                                "scope": "today",
                                "weekday": None,
                                "mine": mine_c,
                                "current": cur_c,
                            }
                        )
                        conflicts.append(
                            {
                                "child": cid,
                                "way": way,
                                "aspect": aspect,
                                "mine": mine_c,
                                "current": cur_c,
                            }
                        )
                        continue

                day_change_rows.append(
                    {
                        "day": date_str,
                        "child": cid,
                        "aspect": aspect,
                        "way": None,
                        "value": val_obj,
                        "who_said": inp.get("who_said"),
                    }
                )
                max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
                after_state["day_changes"].append(
                    {
                        "seq": max_seq + 1,
                        "press": pid,
                        "date": date_str,
                        "child": cid,
                        "aspect": aspect,
                        "value": val_obj,
                        "at": _bump_eff(after_state, date_str, cids=cids),
                        "who_said": inp.get("who_said"),
                    }
                )
                applied_children.append(cid)
            else:
                for wd in inp["weekdays"]:
                    def _match_r(r: dict[str, Any], _p=period_id, _cs=cids, _w=wd, _way=way) -> bool:
                        return r["period"] == _p and r["child"] in _cs and r["weekday"] == _w and r["way"] == _way

                    existing_for_key = [r for r in period_rides if _match_r(r)]
                    existing_ride = standing_usual_ride(existing_for_key, cid, date_str)
                    # H34 Finding 3: for from_date, `was` is the usual value she saw for (child, way, weekday).
                    cur_usual_ride = (
                        {"mode": existing_ride["mode"], "run": existing_ride["run"]}
                        if existing_ride is not None
                        else {"mode": "none", "run": None}
                    )
                    cur_usual_stop_r = existing_ride["stop"] if existing_ride is not None else None
                    cur_usual_rec_r = _receiver_to_input(existing_ride["receive"]) if existing_ride is not None else {"kind": "not_known"}
                    cur_usual_at_r = existing_ride.get("at") if existing_ride is not None else None
                    if not _ignore_was and w_entry is not None:
                        w_ride = {"mode": w_entry["mode"], "run": w_entry["run"]}
                        has_u_conflict = (
                            not _json_value_equal(cur_usual_ride, w_ride)
                            and not _json_value_equal(cur_usual_ride, new_ride)
                            and not same_queue_writer(usual_ride_field_writer(existing_ride, "ride"), cur_device, online, cur_saw)
                        )
                        if not has_u_conflict and "stop" in inp:
                            if cur_usual_stop_r != w_entry.get("stop") and cur_usual_stop_r != inp["stop"] and not same_queue_writer(usual_ride_field_writer(existing_ride, "stop"), cur_device, online, cur_saw):
                                has_u_conflict = True
                        if not has_u_conflict and "receive" in inp:
                            if not _receiver_eq(cur_usual_rec_r, w_entry.get("receive")) and not _receiver_eq(cur_usual_rec_r, inp["receive"]) and not same_queue_writer(usual_ride_field_writer(existing_ride, "receive"), cur_device, online, cur_saw):
                                has_u_conflict = True
                        if not has_u_conflict and "at" in inp:
                            if cur_usual_at_r != w_entry.get("at") and cur_usual_at_r != inp["at"] and not same_queue_writer(usual_ride_field_writer(existing_ride, "at"), cur_device, online, cur_saw):
                                has_u_conflict = True
                        if has_u_conflict:
                            mine_uc: dict[str, Any] = {"mode": mode, "run": run_id}
                            cur_uc: dict[str, Any] = {"mode": cur_usual_ride["mode"], "run": cur_usual_ride["run"]}
                            if "stop" in inp:
                                mine_uc["stop"] = inp["stop"]
                                cur_uc["stop"] = cur_usual_stop_r
                            if "receive" in inp:
                                mine_uc["receive"] = copy.deepcopy(inp["receive"])
                                cur_uc["receive"] = copy.deepcopy(cur_usual_rec_r)
                            if "at" in inp:
                                mine_uc["at"] = inp["at"]
                                cur_uc["at"] = cur_usual_at_r
                            open_choice_rows.append(
                                {
                                    "day": date_str,
                                    "child": cid,
                                    "way": way,
                                    "aspect": aspect,
                                    "scope": "from_date",
                                    "weekday": wd,
                                    "mine": mine_uc,
                                    "current": cur_uc,
                                }
                            )
                            conflicts.append(
                                {
                                    "child": cid,
                                    "way": way,
                                    "aspect": aspect,
                                    "weekday": wd,
                                    "mine": mine_uc,
                                    "current": cur_uc,
                                }
                            )
                            continue
                    new_stop = inp["stop"] if "stop" in inp else (existing_ride["stop"] if existing_ride else None)
                    if "receive" in inp:
                        new_rec = _receiver_to_row(inp["receive"], "manual")
                    elif existing_ride is not None:
                        new_rec = _receiver_to_row(existing_ride["receive"], "table")
                    else:
                        new_rec = {"kind": "not_known", "source": "none"}

                    new_row: dict[str, Any] = {
                        "period": period_id,
                        "child": cid,
                        "weekday": wd,
                        "way": way,
                        "mode": mode,
                        "run": run_id,
                        "stop": new_stop,
                        "receive": new_rec,
                        "from": date_str,
                        "to": None,
                        "source": "manual",
                    }
                    if "at" in inp:
                        new_row["at"] = inp["at"]
                    elif existing_ride and existing_ride.get("at") is not None:
                        new_row["at"] = existing_ride["at"]

                    sup_seqs, ins_rows = _split_dated_rows_bitemporal(period_rides, _match_r, date_str, new_row)
                    usual_supersede.extend({"seq": s} for s in sup_seqs)
                    usual_insert.extend(ins_rows)

                    # Compute updated active rows for this key (for meta/undo and after_state)
                    after_key = [r for r in existing_for_key if int(r["seq"]) not in set(sup_seqs)] + ins_rows
                    usual_edits_meta.append(
                        {
                            "key": [period_id, cid, wd, way],
                            "prev": [_ride_with_press_id(r) for r in existing_for_key],
                            "after": [_ride_with_press_id(r, fallback_pid=pid) for r in after_key],
                        }
                    )
                    if wd == wd_today:
                        after_state["usual_rides"] = [
                            r for r in after_state["usual_rides"] if not _match_r(r)
                        ] + [_strip_ride_internal(r) for r in after_key]
                        after_state["academy"]["usual_rides"] = after_state["usual_rides"]
                applied_children.append(cid)

        if gone_child is not None and not applied_children and not conflicts:
            return _pack({}, {"press": pid, "result": "gone", "child": gone_child, "day": inp_state["version"]}, {})

        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        deltas = _run_deltas(before_day, after_day)

        rows = {"day_version": [{"day": date_str}]}
        if day_change_rows:
            rows["day_change"] = day_change_rows
        if open_choice_rows:
            rows["open_choice"] = open_choice_rows
        if usual_supersede:
            rows["usual_ride_supersede"] = usual_supersede
        if usual_insert:
            rows["usual_ride"] = usual_insert
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])

        if conflicts:
            ans = {
                "press": pid,
                "result": "choose",
                "day": after_state["version"],
                "conflicts": conflicts,
                "kept": "driver_last_told",
                "runs": deltas,
            }
            return _pack(rows, ans, {"date": date_str, "children": applied_children, "aspect": aspect, "scope": scope})

        ans = {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": after_state["version"],
            "runs": deltas,
            "undo": True,
        }
        meta_out: dict[str, Any] = {"date": date_str, "children": applied_children, "aspect": aspect, "scope": scope}
        if scope == "from_date":
            meta_out["usual_edits"] = usual_edits_meta
        return _pack(rows, ans, meta_out)

    # ---- receiver_set ----
    if action == "receiver_set":
        date_str = inp["date"]
        cid = resolve_alias(inp["child"], _aliases_for_day(date_str))
        way = inp["way"]
        scope = inp["scope"]
        new_rec = inp["receive"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        if cid in inp_state["deleted_children"] or not any(c["child"] == cid for c in inp_state["academy"]["children"]):
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": inp_state["version"]}, {})

        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        after_state = _clone_state_for_after(inp_state)
        rows = {"day_version": [{"day": date_str}]}
        meta_out = {"date": date_str, "child": cid, "aspect": "receiver", "scope": scope}

        if scope == "today":
            if online and _is_closed_day(before_day):
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            cstates_rv = _child_states_for(inp_state, date_str, _aliases_for_day(date_str))
            c_st_rv = cstates_rv.get(cid)
            w_st_rv = c_st_rv["way_home" if way == "home" else "way_in"] if c_st_rv is not None else None
            cur_rec_in = _receiver_to_input(w_st_rv["receive"]) if w_st_rv is not None else {"kind": "not_known"}
            if not _ignore_was and _receiver_eq(cur_rec_in, was) and not _receiver_eq(cur_rec_in, new_rec) and _other_wrote_field_after_saw(inp_state, date_str, cid, way, "receive", _aliases_for_day(date_str)):
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
            if (
                not _ignore_was
                and not _receiver_eq(cur_rec_in, was)
                and not _receiver_eq(cur_rec_in, new_rec)
                and not _is_same_queue_day(inp_state, date_str, cid, way, "receive", _aliases_for_day(date_str))
            ):
                ans = {
                    "press": pid,
                    "result": "choose",
                    "day": after_state["version"],
                    "conflicts": [
                        {
                            "child": cid,
                            "way": way,
                            "aspect": "receiver",
                            "mine": copy.deepcopy(new_rec),
                            "current": copy.deepcopy(cur_rec_in),
                        }
                    ],
                    "kept": "driver_last_told",
                    "runs": [],
                }
                rows["open_choice"] = [
                    {
                        "day": date_str,
                        "child": cid,
                        "way": way,
                        "aspect": "receiver",
                        "scope": "today",
                        "weekday": None,
                        "mine": copy.deepcopy(new_rec),
                        "current": copy.deepcopy(cur_rec_in),
                    }
                ]
                return _pack(rows, ans, {"date": date_str, "child": cid, "aspect": "receiver"})

            rows["day_change"] = [
                {
                    "day": date_str,
                    "child": cid,
                    "aspect": "receiver",
                    "way": way,
                    "value": copy.deepcopy(new_rec),
                    "who_said": inp.get("who_said"),
                }
            ]
            max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
            after_state["day_changes"].append(
                {
                    "seq": max_seq + 1,
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "way": way,
                    "aspect": "receiver",
                    "value": copy.deepcopy(new_rec),
                    "at": _bump_eff(after_state, date_str, cids=child_ids(cid, _aliases_for_day(date_str))),
                    "who_said": inp.get("who_said"),
                }
            )
        else:
            period_id = extra.get("period_id")
            if period_id is None:
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            period_rides = copy.deepcopy(extra.get("usual_rides_for_period") or [])
            aliases_rv = _aliases_for_day(date_str) or (dict(extra.get("aliases") or {}) or None)
            cids_rv = child_ids(cid, aliases_rv)
            wds = inp.get("weekdays") or [weekday_of(date_str)]
            for wd in wds:
                if not any(
                    r["period"] == period_id
                    and r["child"] in cids_rv
                    and r["weekday"] == wd
                    and r["way"] == way
                    and in_date_range(date_str, r["from"], r["to"])
                    for r in period_rides
                ):
                    return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            wd_today = weekday_of(date_str)
            sup_all: list[dict[str, Any]] = []
            ins_all: list[dict[str, Any]] = []
            edits_meta: list[dict[str, Any]] = []
            conflicts_rv: list[dict[str, Any]] = []
            open_choices_rv: list[dict[str, Any]] = []
            for wd in wds:
                def _match_rv(r: dict[str, Any], _p=period_id, _cs=cids_rv, _w=wd, _way=way) -> bool:
                    return r["period"] == _p and r["child"] in _cs and r["weekday"] == _w and r["way"] == _way

                existing_for_key = [r for r in period_rides if _match_rv(r)]
                existing_ride = standing_usual_ride(existing_for_key, cid, date_str)
                # H34 Finding 3: for from_date, `was` is the usual value she saw for (child, way, weekday).
                cur_usual_rec = _receiver_to_input(existing_ride["receive"]) if existing_ride is not None else {"kind": "not_known"}
                if (
                    not _ignore_was
                    and not _receiver_eq(cur_usual_rec, was)
                    and not _receiver_eq(cur_usual_rec, new_rec)
                    and not same_queue_writer(usual_ride_field_writer(existing_ride, "receive"), cur_device, online, cur_saw)
                ):
                    conflicts_rv.append(
                        {
                            "child": cid,
                            "way": way,
                            "aspect": "receiver",
                            "weekday": wd,
                            "mine": copy.deepcopy(new_rec),
                            "current": copy.deepcopy(cur_usual_rec),
                        }
                    )
                    open_choices_rv.append(
                        {
                            "day": date_str,
                            "child": cid,
                            "way": way,
                            "aspect": "receiver",
                            "scope": "from_date",
                            "weekday": wd,
                            "mine": copy.deepcopy(new_rec),
                            "current": copy.deepcopy(cur_usual_rec),
                        }
                    )
                    continue
                if existing_ride is not None:
                    updated = _strip_ride_internal(existing_ride)
                    updated["receive"] = _receiver_to_row(new_rec, "manual")
                    updated["source"] = "manual"
                    sup_seqs, ins_rows = _split_dated_rows_bitemporal(period_rides, _match_rv, date_str, updated)
                    sup_all.extend({"seq": s} for s in sup_seqs)
                    ins_all.extend(ins_rows)
                    after_key = [r for r in existing_for_key if int(r["seq"]) not in set(sup_seqs)] + ins_rows
                    if wd == wd_today:
                        after_state["usual_rides"] = [
                            r for r in after_state["usual_rides"] if not _match_rv(r)
                        ] + [_strip_ride_internal(r) for r in after_key]
                        after_state["academy"]["usual_rides"] = after_state["usual_rides"]
                else:
                    after_key = existing_for_key
                edits_meta.append(
                    {
                        "key": [period_id, cid, wd, way],
                        "prev": [_ride_with_press_id(r) for r in existing_for_key],
                        "after": [_ride_with_press_id(r, fallback_pid=pid) for r in after_key],
                    }
                )
            if sup_all:
                rows["usual_ride_supersede"] = sup_all
            if ins_all:
                rows["usual_ride"] = ins_all
            if open_choices_rv:
                rows["open_choice"] = open_choices_rv
                after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
                _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
                return _pack(
                    rows,
                    {
                        "press": pid,
                        "result": "choose",
                        "day": after_state["version"],
                        "conflicts": conflicts_rv,
                        "kept": "driver_last_told",
                        "runs": _run_deltas(before_day, after_day),
                    },
                    meta_out,
                )
            meta_out["usual_edits"] = edits_meta

        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        ans = {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": after_state["version"],
            "runs": _run_deltas(before_day, after_day),
            "undo": True,
        }
        return _pack(rows, ans, meta_out)

    # ---- stop_set ----
    if action == "stop_set":
        date_str = inp["date"]
        cid = resolve_alias(inp["child"], _aliases_for_day(date_str))
        way = inp["way"]
        scope = inp["scope"]
        new_stop = inp["stop"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        if cid in inp_state["deleted_children"] or not any(c["child"] == cid for c in inp_state["academy"]["children"]):
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": inp_state["version"]}, {})

        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        after_state = _clone_state_for_after(inp_state)
        rows = {"day_version": [{"day": date_str}]}
        meta_out = {"date": date_str, "child": cid, "aspect": "stop", "scope": scope}

        if online and not _stop_exists(inp_state, new_stop):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        if scope == "today":
            if online and _is_closed_day(before_day):
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            cstates_st = _child_states_for(inp_state, date_str, _aliases_for_day(date_str))
            c_st_st = cstates_st.get(cid)
            w_st_st = c_st_st["way_home" if way == "home" else "way_in"] if c_st_st is not None else None
            cur_stop = w_st_st["stop"] if w_st_st is not None else None
            if not _ignore_was and cur_stop == was and cur_stop != new_stop and _other_wrote_field_after_saw(inp_state, date_str, cid, way, "stop", _aliases_for_day(date_str)):
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
            if (
                not _ignore_was
                and cur_stop != was
                and cur_stop != new_stop
                and not _is_same_queue_day(inp_state, date_str, cid, way, "stop", _aliases_for_day(date_str))
            ):
                ans = {
                    "press": pid,
                    "result": "choose",
                    "day": after_state["version"],
                    "conflicts": [
                        {
                            "child": cid,
                            "way": way,
                            "aspect": "stop",
                            "mine": new_stop,
                            "current": cur_stop,
                        }
                    ],
                    "kept": "driver_last_told",
                    "runs": [],
                }
                rows["open_choice"] = [
                    {
                        "day": date_str,
                        "child": cid,
                        "way": way,
                        "aspect": "stop",
                        "scope": "today",
                        "weekday": None,
                        "mine": new_stop,
                        "current": cur_stop,
                    }
                ]
                return _pack(rows, ans, {"date": date_str, "child": cid, "aspect": "stop"})

            rows["day_change"] = [
                {
                    "day": date_str,
                    "child": cid,
                    "aspect": "stop",
                    "way": way,
                    "value": new_stop,
                    "who_said": inp.get("who_said"),
                }
            ]
            max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
            after_state["day_changes"].append(
                {
                    "seq": max_seq + 1,
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "way": way,
                    "aspect": "stop",
                    "value": new_stop,
                    "at": _bump_eff(after_state, date_str, cids=child_ids(cid, _aliases_for_day(date_str))),
                    "who_said": inp.get("who_said"),
                }
            )
        else:
            period_id = extra.get("period_id")
            if period_id is None:
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            period_rides = copy.deepcopy(extra.get("usual_rides_for_period") or [])
            aliases_st = _aliases_for_day(date_str) or (dict(extra.get("aliases") or {}) or None)
            cids_st = child_ids(cid, aliases_st)
            wds = inp.get("weekdays") or [weekday_of(date_str)]
            for wd in wds:
                if not any(
                    r["period"] == period_id
                    and r["child"] in cids_st
                    and r["weekday"] == wd
                    and r["way"] == way
                    and in_date_range(date_str, r["from"], r["to"])
                    for r in period_rides
                ):
                    return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            wd_today = weekday_of(date_str)
            sup_all = []
            ins_all = []
            edits_meta = []
            conflicts_st: list[dict[str, Any]] = []
            open_choices_st: list[dict[str, Any]] = []
            for wd in wds:
                def _match_st(r: dict[str, Any], _p=period_id, _cs=cids_st, _w=wd, _way=way) -> bool:
                    return r["period"] == _p and r["child"] in _cs and r["weekday"] == _w and r["way"] == _way

                existing_for_key = [r for r in period_rides if _match_st(r)]
                existing_ride = standing_usual_ride(existing_for_key, cid, date_str)
                # H34 Finding 3: for from_date, `was` is the usual value she saw for (child, way, weekday).
                cur_usual_stop = existing_ride["stop"] if existing_ride is not None else None
                if (
                    not _ignore_was
                    and cur_usual_stop != was
                    and cur_usual_stop != new_stop
                    and not same_queue_writer(usual_ride_field_writer(existing_ride, "stop"), cur_device, online, cur_saw)
                ):
                    conflicts_st.append(
                        {
                            "child": cid,
                            "way": way,
                            "aspect": "stop",
                            "weekday": wd,
                            "mine": new_stop,
                            "current": cur_usual_stop,
                        }
                    )
                    open_choices_st.append(
                        {
                            "day": date_str,
                            "child": cid,
                            "way": way,
                            "aspect": "stop",
                            "scope": "from_date",
                            "weekday": wd,
                            "mine": new_stop,
                            "current": cur_usual_stop,
                        }
                    )
                    continue
                if existing_ride is not None:
                    updated = _strip_ride_internal(existing_ride)
                    updated["stop"] = new_stop
                    updated["source"] = "manual"
                    sup_seqs, ins_rows = _split_dated_rows_bitemporal(period_rides, _match_st, date_str, updated)
                    sup_all.extend({"seq": s} for s in sup_seqs)
                    ins_all.extend(ins_rows)
                    after_key = [r for r in existing_for_key if int(r["seq"]) not in set(sup_seqs)] + ins_rows
                    if wd == wd_today:
                        after_state["usual_rides"] = [
                            r for r in after_state["usual_rides"] if not _match_st(r)
                        ] + [_strip_ride_internal(r) for r in after_key]
                        after_state["academy"]["usual_rides"] = after_state["usual_rides"]
                else:
                    after_key = existing_for_key
                edits_meta.append(
                    {
                        "key": [period_id, cid, wd, way],
                        "prev": [_ride_with_press_id(r) for r in existing_for_key],
                        "after": [_ride_with_press_id(r, fallback_pid=pid) for r in after_key],
                    }
                )
            if sup_all:
                rows["usual_ride_supersede"] = sup_all
            if ins_all:
                rows["usual_ride"] = ins_all
            if open_choices_st:
                rows["open_choice"] = open_choices_st
                after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
                _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
                return _pack(
                    rows,
                    {
                        "press": pid,
                        "result": "choose",
                        "day": after_state["version"],
                        "conflicts": conflicts_st,
                        "kept": "driver_last_told",
                        "runs": _run_deltas(before_day, after_day),
                    },
                    meta_out,
                )
            meta_out["usual_edits"] = edits_meta

        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        ans = {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": after_state["version"],
            "runs": _run_deltas(before_day, after_day),
            "undo": True,
        }
        return _pack(rows, ans, meta_out)

    # ---- weekday_confirm ----
    if action == "weekday_confirm":
        period_id = inp["period"]
        weekday = inp["weekday"]
        ways = inp["ways"]
        first_day = inp["first_day"]
        moves = inp["moves"]
        is_preview = bool(inp["preview"])

        if not extra.get("period_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})

        snap = days_map[first_day]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        wd_runs = inp_state["usual_runs"]
        wd_rides_raw = _active_rides_from_snapshot(snap)
        wd_rides_clean = inp_state["usual_rides"]
        enrolments_clean = inp_state["enrolments"]
        deleted = inp_state["deleted_children"]
        academy_wc = inp_state["academy"]
        all_changes = []
        for ch in extra.get("all_day_changes") or []:
            it = {
                "seq": int(ch["seq"]),
                "press": ch["press"],
                "date": ch["date"],
                "child": ch["child"],
                "aspect": ch["aspect"],
                "value": ch["value"],
                "at": parse_ts(ch["at"]),
                "who_said": ch.get("who_said"),
            }
            if ch.get("way") is not None:
                it["way"] = ch["way"]
            if ch.get("press_action") is not None:
                it["press_action"] = ch["press_action"]
            if ch.get("undo_of") is not None:
                it["undo_of"] = ch["undo_of"]
            all_changes.append(it)
        all_arrivals = []
        for ar in extra.get("all_arrivals") or []:
            it = {
                "seq": int(ar["seq"]),
                "press": ar["press"],
                "kind": ar["kind"],
                "child": ar["child"],
                "date": ar["date"],
                "at": parse_ts(ar["at"]),
            }
            if ar.get("arrival_press") is not None:
                it["arrival_press"] = ar["arrival_press"]
            all_arrivals.append(it)
        all_overrides = []
        for rd in extra.get("all_run_days") or []:
            all_overrides.append(
                {
                    "seq": int(rd["seq"]),
                    "press": rd.get("press"),
                    "date": rd["date"],
                    "run": rd["run"],
                    "kind": rd["kind"],
                    "van": rd["van"],
                    "way": rd["way"],
                    "leaves": rd["leaves"],
                    "ends": rd.get("ends"),
                    "at": parse_ts(rd["at"]),
                    "undone": bool(rd.get("undone")),
                }
            )

        aliases_wc = _aliases_for_day(first_day)
        preview = compute_confirm_preview(
            period_id=period_id,
            weekday=weekday,
            ways=ways,
            first_day=first_day,
            moves=moves,
            academy=academy_wc,
            usual_rides=wd_rides_clean,
            usual_runs=wd_runs,
            day_changes=all_changes,
            arrivals=all_arrivals,
            run_day_overrides=all_overrides,
            enrolments=enrolments_clean,
            deleted_children=deleted,
            now_dt=eff_dt,
            aliases=aliases_wc,
        )

        if is_preview:
            return _pack(
                {},
                {
                    "press": pid,
                    "result": "done",
                    "scope": "today",
                    "day": inp_state["version"],
                    "runs": [],
                    "undo": False,
                    "preview": preview,
                },
                {},
            )

        if inp["digest"] != preview["digest"]:
            day_snap = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(first_day))
            return _pack(
                {},
                {
                    "press": pid,
                    "result": "stale",
                    "reason": "digest_changed",
                    "gen": inp_state["gen"],
                    "day": inp_state["version"],
                    "preview": preview,
                    "runs": day_snap["runs"],
                },
                {},
            )

        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(first_day))
        after_state = _clone_state_for_after(inp_state)
        move_map = {(resolve_alias(m["child"], aliases_wc), m["way"]): m["to"] for m in moves}

        # Index working rides by (resolved_child, way) for O(1) splits per item.
        working_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in wd_rides_raw:
            if r["period"] == period_id and r["weekday"] == weekday:
                working_by_key.setdefault((resolve_alias(r["child"], aliases_wc), r["way"]), []).append(_fast_copy_row(r))
        other_rides = [
            _fast_copy_row(r)
            for r in wd_rides_raw
            if not (r["period"] == period_id and r["weekday"] == weekday)
        ]
        next_tmp_seq = -1
        sup_seqs_set: set[int] = set()
        inserted_by_tmp: dict[int, dict[str, Any]] = {}

        def _row_same_for_wc(existing: dict[str, Any], candidate: dict[str, Any]) -> bool:
            if candidate.get("fresh"):
                return False
            return (
                existing["from"] == candidate["from"]
                and existing["to"] is None
                and existing["mode"] == candidate["mode"]
                and existing.get("run") == candidate.get("run")
                and existing.get("stop") == candidate.get("stop")
                and existing.get("source") == candidate.get("source")
                and existing.get("at") == candidate.get("at")
                and bool(existing.get("please_look")) == bool(candidate.get("please_look"))
                and _json_value_equal(existing["receive"], candidate["receive"])
            )

        def _apply_wc_split(cid: str, way: str, new_row: dict[str, Any] | None) -> None:
            nonlocal next_tmp_seq
            key = (cid, way)
            bucket = working_by_key.get(key) or []
            if (
                new_row is not None
                and len(bucket) == 1
                and _row_same_for_wc(bucket[0], new_row)
            ):
                return
            sups, ins = _split_dated_rows_bitemporal(bucket, lambda _r: True, first_day, new_row)
            if not sups and not ins:
                return
            sup_set = set(sups)
            for s in sups:
                if s > 0:
                    sup_seqs_set.add(s)
                else:
                    inserted_by_tmp.pop(s, None)
            new_bucket = [r for r in bucket if int(r["seq"]) not in sup_set]
            for row_i in ins:
                tmp_id = next_tmp_seq
                next_tmp_seq -= 1
                row_copy = _fast_copy_row(row_i)
                row_copy["seq"] = tmp_id
                new_bucket.append(row_copy)
                inserted_by_tmp[tmp_id] = row_i
            working_by_key[key] = new_bucket

        for m in moves:
            if m["to"] == "leave_out":
                _apply_wc_split(resolve_alias(m["child"], aliases_wc), m["way"], None)

        ride_index = _build_ride_index(wd_rides_clean, aliases_wc)
        cstates_confirm = _child_states_for(inp_state, first_day, aliases_wc)
        for item in preview["items"]:
            cid = item["child"]
            way = item["way"]
            move_to = move_map.get((cid, way))
            part = item["part"]
            ur_row = standing_usual_ride(
                ride_index.get((period_id, weekday, way, cid), []), cid, first_day
            )
            c_st = cstates_confirm.get(cid)
            w_st = c_st["way_in" if way == "in" else "way_home"] if c_st is not None else None
            chosen = None
            chosen_at: str | None = None
            if move_to == "leave_out":
                continue
            elif move_to == "only_today" or (move_to is None and part == "only_today"):
                chosen = item["usual"]
                chosen_at = ur_row.get("at") if ur_row is not None else None
            elif move_to == "not_known" or (move_to is None and part == "not_known"):
                base = item["today"] or item["usual"]
                if base is not None and base["mode"] != "none":
                    chosen = _fast_copy_row(base)
                    chosen["receive"] = {"kind": "not_known", "source": "manual"}
                    if item["today"] is not None:
                        chosen_at = w_st.get("at") if w_st is not None else None
                    else:
                        chosen_at = ur_row.get("at") if ur_row is not None else None
            elif move_to == "usual" or part in ("new_from_corrections", "rest"):
                chosen = item["today"] or item["usual"]
                if item["today"] is not None:
                    chosen_at = w_st.get("at") if w_st is not None else None
                else:
                    chosen_at = ur_row.get("at") if ur_row is not None else None

            if chosen is not None and chosen["mode"] != "none":
                new_row = {
                    "period": period_id,
                    "child": cid,
                    "weekday": weekday,
                    "way": way,
                    "mode": chosen["mode"],
                    "run": chosen["run"],
                    "stop": chosen["stop"],
                    "receive": _receiver_to_row(chosen["receive"], "table"),
                    "from": first_day,
                    "to": None,
                    "source": item["source"] if item["source"] != "today_correction" else "manual",
                    "fresh": (part == "new_from_corrections" or move_to == "usual"),
                }
                if chosen_at is not None:
                    new_row["at"] = chosen_at
                _apply_wc_split(cid, way, new_row)

        working_rides = other_rides + [r for b in working_by_key.values() for r in b]

        ws_rows = [{"period": period_id, "weekday": weekday, "way": w, "state": "usual"} for w in ways]
        for w in ways:
            after_state["weekday_states"].setdefault((period_id, weekday), {"in": "draft", "home": "draft"})[w] = "usual"
        after_state["usual_rides"] = [_strip_ride_internal(_norm_usual_ride(r)) for r in working_rides]
        after_state["academy"]["usual_rides"] = after_state["usual_rides"]

        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(first_day))
        rows = {
            "weekday_state": ws_rows,
            "day_version": [{"day": first_day}],
        }
        if sup_seqs_set:
            rows["usual_ride_supersede"] = [{"seq": s} for s in sorted(sup_seqs_set)]
        if inserted_by_tmp:
            rows["usual_ride"] = list(inserted_by_tmp.values())
        _maybe_append_day_record(rows, first_day, after_day, after_state["version"])

        return _pack(
            rows,
            {
                "press": pid,
                "result": "done",
                "scope": "from_date",
                "day": after_state["version"],
                "runs": _run_deltas(before_day, after_day),
                "undo": False,
                "preview": preview,
            },
            {"date": first_day},
        )

    # ---- list_handed ----
    if action == "list_handed":
        date_str = inp["date"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        aliases_lh = _aliases_for_day(date_str)
        for e in inp["entries"]:
            e_cid = resolve_alias(e["child"], aliases_lh)
            if e_cid in inp_state["deleted_children"]:
                return _pack({}, {"press": pid, "result": "gone", "child": e_cid, "day": inp_state["version"]}, {})
        arr_used = bool(snap.get("arrivals_used"))
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))

        if online:
            r_map = {r["run"]: r for r in before_day["runs"]}
            stale = False
            for rt in inp["runs"]:
                rid = rt["run"]
                r_obj = r_map.get(rid)
                if r_obj is None:
                    stale = True
                    break
                inp_entries = []
                for e in inp["entries"]:
                    if e["run"] != rid:
                        continue
                    item = {
                        "child": e["child"],
                        "stop": {"id": e["stop"], "label": ""} if e["stop"] else None,
                        "receive": e["receive"],
                    }
                    if e.get("at") is not None:
                        item["at"] = e["at"]
                    inp_entries.append(item)
                fake_has = {
                    "van": rt["van"],
                    "leaves": rt["leaves"],
                    "entries": inp_entries,
                    "from_date": date_str,
                }
                if entries_differ(
                    r_obj["entries"],
                    r_obj["leaves"],
                    fake_has,
                    computed_van=r_obj["van"],
                    cancelled=r_obj["cancelled"],
                    date_str=date_str,
                ):
                    stale = True
                    break
            if stale:
                req_ids = {rt["run"] for rt in inp["runs"]}
                ans = {
                    "press": pid,
                    "result": "stale",
                    "reason": "entries_changed",
                    "gen": inp_state["gen"],
                    "day": inp_state["version"],
                    "runs": [r for r in before_day["runs"] if r["run"] in req_ids],
                }
                return _pack({}, ans, {})

        out_items, in_items = _compute_issue_diffs(before_day, inp["runs"], inp["entries"])
        usual_runs = _capture_usual_runs(inp_state, date_str, inp["runs"], inp["entries"], _aliases_for_day(date_str))
        iid = inp["issue"]
        handed_str = format_ts(eff_dt)

        after_state = _clone_state_for_after(inp_state)
        max_seq = max((iss["_seq"] for iss in after_state["issues"]), default=0)
        after_state["issues"].append(
            {
                "_seq": max_seq + 1,
                "issue": iid,
                "runs": inp["runs"],
                "date": date_str,
                "entries": [_norm_entry(e) for e in inp["entries"]],
                "text": inp["text"],
                "handed_at": handed_str,
                "given_at": None,
                "withdrawn_at": None,
                "known": [],
                "by": actor,
                "out": out_items,
                "in": in_items,
                "usual_runs": usual_runs,
            }
        )
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        issue_entries = [
            {
                "issue_id": iid,
                "run": e["run"],
                "child": e["child"],
                "stop": e.get("stop"),
                "receive": e["receive"],
                "at": e.get("at"),
            }
            for e in inp["entries"]
        ]
        rows = {
            "list_issue": [
                {
                    "id": iid,
                    "day": date_str,
                    "runs": inp["runs"],
                    "handed_at": handed_str,
                    "given_at": None,
                    "withdrawn_at": None,
                    "out": out_items,
                    "in": in_items,
                    "usual_runs": usual_runs,
                }
            ],
            "issue_entry": issue_entries,
            "issue_text": [{"issue_id": iid, "body": inp["text"]}],
            "day_version": [{"day": date_str}],
        }
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        ans = {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": after_state["version"],
            "runs": _run_deltas(before_day, after_day),
            "undo": False,
        }
        return _pack(rows, ans, {"date": date_str})

    # ---- list_given ----
    if action == "list_given":
        if "issues" in inp:
            waiting = False
            touched_dates: list[str] = []
            deltas: list[dict[str, Any]] = []
            given_issues: list[str] = []
            waiting_issues: list[str] = []
            last_ver = 0
            eff_str = format_ts(eff_dt)
            rows = {}

            issues_by_date: dict[str, list[str]] = {}
            for iid in inp["issues"]:
                found = _find_issue_in_snapshots(days_map, iid)
                if found is None:
                    waiting = True
                    waiting_issues.append(iid)
                else:
                    ds, _ = found
                    issues_by_date.setdefault(ds, []).append(iid)

            for ds in sorted(issues_by_date.keys()):
                snap = days_map[ds]
                inp_state = rows_to_day_inputs(snap)
                arr_used = bool(snap.get("arrivals_used"))
                before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                after_state = _clone_state_for_after(inp_state)
                for iss in after_state["issues"]:
                    if iss["issue"] in issues_by_date[ds] and iss["given_at"] is None and iss.get("withdrawn_at") is None:
                        iss["given_at"] = eff_str
                        given_issues.append(iss["issue"])
                after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                deltas.extend(_run_deltas(before_day, after_day))
                touched_dates.append(ds)
                last_ver = after_state["version"]
                _maybe_append_day_record(rows, ds, after_day, last_ver)

            ref_date = max(touched_dates) if touched_dates else to_kst_date(eff_dt)
            ans = {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": last_ver,
                "runs": deltas,
                "undo": True,
            }
            if waiting:
                ans["waiting"] = True
            if touched_dates:
                rows["day_version"] = [{"day": d} for d in touched_dates]
            return _pack(
                rows,
                ans,
                {
                    "date": ref_date,
                    "dates": touched_dates if touched_dates else [ref_date],
                    "given_issues": given_issues + waiting_issues,
                },
            )

        # list_given without text
        date_str = inp["date"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        aliases_lg = _aliases_for_day(date_str)
        for e in inp["entries"]:
            e_cid = resolve_alias(e["child"], aliases_lg)
            if e_cid in inp_state["deleted_children"]:
                return _pack({}, {"press": pid, "result": "gone", "child": e_cid, "day": inp_state["version"]}, {})
        arr_used = bool(snap.get("arrivals_used"))
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        out_items, in_items = _compute_issue_diffs(before_day, inp["runs"], inp["entries"])
        usual_runs = _capture_usual_runs(inp_state, date_str, inp["runs"], inp["entries"], _aliases_for_day(date_str))
        eff_str = format_ts(eff_dt)

        after_state = copy.deepcopy(inp_state)
        after_state["version"] = inp_state["version"] + 1
        max_seq = max((iss["_seq"] for iss in after_state["issues"]), default=0)
        after_state["issues"].append(
            {
                "_seq": max_seq + 1,
                "issue": pid,
                "runs": copy.deepcopy(inp["runs"]),
                "date": date_str,
                "entries": [_norm_entry(e) for e in inp["entries"]],
                "text": None,
                "handed_at": None,
                "given_at": eff_str,
                "withdrawn_at": None,
                "known": [],
                "by": actor,
                "out": out_items,
                "in": in_items,
                "usual_runs": usual_runs,
            }
        )
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        issue_entries = [
            {
                "issue_id": pid,
                "run": e["run"],
                "child": e["child"],
                "stop": e.get("stop"),
                "receive": e["receive"],
                "at": e.get("at"),
            }
            for e in inp["entries"]
        ]
        rows = {
            "list_issue": [
                {
                    "id": pid,
                    "day": date_str,
                    "runs": inp["runs"],
                    "handed_at": None,
                    "given_at": eff_str,
                    "withdrawn_at": None,
                    "out": out_items,
                    "in": in_items,
                    "usual_runs": usual_runs,
                }
            ],
            "issue_entry": issue_entries,
            "day_version": [{"day": date_str}],
        }
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        ans = {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": after_state["version"],
            "runs": _run_deltas(before_day, after_day),
            "undo": True,
        }
        return _pack(rows, ans, {"date": date_str, "created_issue": pid})

    # ---- list_withdrawn ----
    if action == "list_withdrawn":
        meta_by_id = {m["issue"]: m for m in (extra.get("issues_meta") or [])}
        if online:
            for iid in inp["issues"]:
                m = meta_by_id.get(iid)
                if m is not None and (m.get("given_at") is not None or m.get("has_known")):
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})

        waiting = False
        touched_dates = []
        deltas = []
        withdrew_issues: list[str] = []
        eff_str = format_ts(eff_dt)
        last_ver = 0
        rows = {}

        issues_by_date = {}
        for iid in inp["issues"]:
            m = meta_by_id.get(iid)
            if m is None:
                waiting = True
                withdrew_issues.append(iid)
            elif m.get("given_at") is None and not m.get("has_known"):
                issues_by_date.setdefault(m["date"], []).append(iid)
                withdrew_issues.append(iid)

        for ds in sorted(issues_by_date.keys()):
            snap = days_map[ds]
            inp_state = rows_to_day_inputs(snap)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            for iss in after_state["issues"]:
                if iss["issue"] in issues_by_date[ds]:
                    iss["withdrawn_at"] = eff_str
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
            deltas.extend(_run_deltas(before_day, after_day))
            touched_dates.append(ds)
            last_ver = after_state["version"]
            _maybe_append_day_record(rows, ds, after_day, last_ver)

        ref_date = max(touched_dates) if touched_dates else to_kst_date(eff_dt)
        if touched_dates:
            rows["day_version"] = [{"day": d} for d in touched_dates]
        ans = {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": last_ver,
            "runs": deltas,
            "undo": False,
        }
        if waiting:
            ans["waiting"] = True
        return _pack(rows, ans, {"date": ref_date, "withdrew_issues": withdrew_issues})

    # ---- driver_knows ----
    if action == "driver_knows":
        how = inp["how"]
        eff_str = format_ts(eff_dt)
        if "issue" in inp:
            iid = inp["issue"]
            run_id = inp["run"]
            found = _find_issue_in_snapshots(days_map, iid)
            if found is None:
                ans = {
                    "press": pid,
                    "result": "done",
                    "scope": "today",
                    "day": 0,
                    "runs": [],
                    "undo": True,
                    "waiting": True,
                }
                return _pack(
                    {"driver_known": [{"issue_id": iid, "run": run_id, "van": None, "how": how}]},
                    ans,
                    {"date": to_kst_date(eff_dt), "issue": iid},
                )
            date_str, raw_iss = found
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            van_id = issue_van_for_run(raw_iss, run_id)
            if van_id is None:
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            after_state = _clone_state_for_after(inp_state)
            for iss in after_state["issues"]:
                if iss["issue"] == iid:
                    iss["known"].append({"van": van_id, "at": eff_str, "how": how, "_press": pid})
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {
                "day_version": [{"day": date_str}],
                "driver_known": [{"issue_id": iid, "run": run_id, "van": van_id, "how": how}],
            }
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            ans = {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": after_state["version"],
                "runs": _run_deltas(before_day, after_day),
                "undo": True,
            }
            return _pack(rows, ans, {"date": date_str, "issue": iid})

        # driver_knows after a call without a text
        date_str = inp["date"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        aliases_dk = _aliases_for_day(date_str)
        for e in inp["entries"]:
            e_cid = resolve_alias(e["child"], aliases_dk)
            if e_cid in inp_state["deleted_children"]:
                return _pack({}, {"press": pid, "result": "gone", "child": e_cid, "day": inp_state["version"]}, {})
        arr_used = bool(snap.get("arrivals_used"))
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        vans: list[tuple[str, str]] = []
        seen_vans: set[str] = set()
        for rt in inp["runs"]:
            vid = rt.get("van") or _van_for_run(before_day, inp_state, rt["run"], date_str)
            if vid is not None and vid not in seen_vans:
                seen_vans.add(vid)
                vans.append((vid, rt["run"]))
        out_items, in_items = _compute_issue_diffs(before_day, inp["runs"], inp["entries"])
        usual_runs = _capture_usual_runs(inp_state, date_str, inp["runs"], inp["entries"], aliases_dk)

        after_state = copy.deepcopy(inp_state)
        after_state["version"] = inp_state["version"] + 1
        max_seq = max((iss["_seq"] for iss in after_state["issues"]), default=0)
        after_state["issues"].append(
            {
                "_seq": max_seq + 1,
                "issue": pid,
                "runs": copy.deepcopy(inp["runs"]),
                "date": date_str,
                "entries": [_norm_entry(e) for e in inp["entries"]],
                "text": None,
                "handed_at": None,
                "given_at": None,
                "withdrawn_at": None,
                "known": [{"van": v, "at": eff_str, "how": how, "_press": pid} for v, _ in vans],
                "by": actor,
                "out": out_items,
                "in": in_items,
                "usual_runs": usual_runs,
            }
        )
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        issue_entries = [
            {
                "issue_id": pid,
                "run": e["run"],
                "child": e["child"],
                "stop": e.get("stop"),
                "receive": e["receive"],
                "at": e.get("at"),
            }
            for e in inp["entries"]
        ]
        rows = {
            "list_issue": [
                {
                    "id": pid,
                    "day": date_str,
                    "runs": inp["runs"],
                    "handed_at": None,
                    "given_at": None,
                    "withdrawn_at": None,
                    "out": out_items,
                    "in": in_items,
                    "usual_runs": usual_runs,
                }
            ],
            "issue_entry": issue_entries,
            "driver_known": [{"issue_id": pid, "run": rid, "van": v, "how": how} for v, rid in vans],
            "day_version": [{"day": date_str}],
        }
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        ans = {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": after_state["version"],
            "runs": _run_deltas(before_day, after_day),
            "undo": True,
        }
        return _pack(rows, ans, {"date": date_str, "created_issue": pid})

    # ---- run_set ----
    if action == "run_set":
        date_str = inp["date"]
        kind = inp["kind"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        after_state = copy.deepcopy(inp_state)
        after_state["version"] = inp_state["version"] + 1
        rows = {"day_version": [{"day": date_str}]}

        if kind == "usual":
            period_id = inp["period"]
            wd = inp["weekday"]
            if not any(p["period"] == period_id for p in inp_state["academy"]["periods"]):
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
            raw_runs = _active_runs_from_snapshot(snap)
            def _match_run(r: dict[str, Any]) -> bool:
                return r["period"] == period_id and r["weekday"] == wd and r["run"] == inp["run"]

            prev_runs = [r for r in raw_runs if _match_run(r)]
            ur_extra = [r for r in (extra.get("usual_runs") or []) if _match_run(r)]
            cur_ur = next((r for r in ur_extra if in_date_range(date_str, r["from"], r["to"])), None)
            later_urs = [r for r in ur_extra if r["from"] > date_str]
            cur_rval = (
                {"van": cur_ur["van"], "way": cur_ur["way"], "leaves": cur_ur["leaves"], "ends": cur_ur.get("ends"), "cancelled": False}
                if cur_ur is not None else None
            )
            want_rval = {"van": inp["van"], "way": inp["way"], "leaves": inp["leaves"], "ends": inp["ends"], "cancelled": False}
            if any(r["way"] != inp["way"] for r in prev_runs):
                return _pack({}, {"press": pid, "result": "refused", "code": "invalid_input"}, {})
            r_writer = extra.get("usual_run_writer")
            ur_complete = not later_urs and (cur_ur is None or cur_ur.get("to") is None)
            dec = offline_overwrite_decision(
                online=online, cur_val=cur_rval, was_val=was, want_val=want_rval,
                writer=r_writer, cur_device=cur_device,
                cur_saw=cur_saw, target_date=date_str,
                was_complete=ur_complete, can_noop=ur_complete,
                partial_diff=(not ur_complete and cur_rval != was),
            )
            if dec == "refuse":
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
            if dec == "noop":
                return _pack({}, {"press": pid, "result": "done", "scope": "from_date", "day": inp_state["version"], "runs": [], "undo": False}, {"date": date_str, "noop": True})
            new_row = {
                "period": period_id,
                "weekday": wd,
                "run": inp["run"],
                "van": inp["van"],
                "way": inp["way"],
                "leaves": inp["leaves"],
                "ends": inp["ends"],
                "from": date_str,
                "to": None,
            }
            sup_seqs, ins_rows = _split_dated_rows_bitemporal(raw_runs, _match_run, date_str, new_row)
            if sup_seqs:
                rows["usual_run_supersede"] = [{"seq": s} for s in sup_seqs]
            if ins_rows:
                rows["usual_run"] = ins_rows
            after_key = [r for r in prev_runs if int(r["seq"]) not in set(sup_seqs)] + ins_rows
            after_state["usual_runs"] = [
                r for r in after_state["usual_runs"] if not _match_run(r)
            ] + [_strip_run_internal(r) for r in after_key]
            after_state["academy"]["runs"] = after_state["usual_runs"]
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {
                    "press": pid,
                    "result": "done",
                    "scope": "from_date",
                    "day": after_state["version"],
                    "runs": _run_deltas(before_day, after_day),
                    "undo": True,
                },
                {
                    "date": date_str,
                    "run": inp["run"],
                    "kind": "usual",
                    "period": period_id,
                    "weekday": wd,
                    "prev_runs": [_strip_run_internal(r) for r in prev_runs],
                    "after_runs": [_strip_run_internal(r) for r in after_key],
                },
            )

        rds_ex = [rd for rd in (extra.get("run_days") or []) if not rd.get("undone") and rd["date"] == date_str and rd["run"] == inp["run"]]
        ur_w = extra.get("usual_run_writer")
        if rds_ex:
            cur_ov = rds_ex[-1]
            cur_rval = {"van": cur_ov["van"], "way": cur_ov["way"], "leaves": cur_ov["leaves"], "ends": cur_ov.get("ends"), "cancelled": cur_ov["kind"] == "cancelled"}
            r_writer = (
                {
                    "device": cur_ov.get("device"),
                    "line": bool(cur_ov.get("line", True)),
                    "saw_gen": cur_ov.get("saw_gen"),
                    "saw_day": cur_ov.get("saw_day"),
                    "at": cur_ov.get("received_at"),
                    "day": cur_ov.get("day"),
                    "day_version": cur_ov.get("day_version"),
                    "gen": cur_ov.get("gen"),
                }
                if cur_ov.get("device") is not None else None
            )
        else:
            ur_ex = next((r for r in (extra.get("usual_runs") or []) if r["run"] == inp["run"] and in_date_range(date_str, r["from"], r["to"])), None)
            if ur_ex is not None:
                cur_rval = {"van": ur_ex["van"], "way": ur_ex["way"], "leaves": ur_ex["leaves"], "ends": ur_ex.get("ends"), "cancelled": False}
            else:
                cur_rval = None
            r_writer = ur_w
        want_rval = {"van": inp["van"], "way": inp["way"], "leaves": inp["leaves"], "ends": inp["ends"], "cancelled": kind == "cancelled"}
        if cur_rval is not None and cur_rval["way"] != inp["way"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "invalid_input"}, {})
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_rval, was_val=was, want_val=want_rval,
            writer=r_writer, cur_device=cur_device,
            cur_saw=cur_saw, target_date=date_str,
        )
        if dec == "refuse":
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        if dec == "noop":
            return _pack({}, {"press": pid, "result": "done", "scope": "today", "day": inp_state["version"], "runs": [], "undo": False}, {"date": date_str, "noop": True})

        rows["run_day"] = [
            {
                "date": date_str,
                "run": inp["run"],
                "kind": kind,
                "van": inp["van"],
                "way": inp["way"],
                "leaves": inp["leaves"],
                "ends": inp["ends"],
            }
        ]
        max_seq = max((rd["seq"] for rd in after_state["run_day_overrides"]), default=0)
        after_state["run_day_overrides"].append(
            {
                "seq": max_seq + 1,
                "press": pid,
                "date": date_str,
                "run": inp["run"],
                "kind": kind,
                "van": inp["van"],
                "way": inp["way"],
                "leaves": inp["leaves"],
                "ends": inp["ends"],
                "at": _bump_eff(after_state, date_str, run_id=inp["run"]),
                "undone": False,
            }
        )
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        return _pack(
            rows,
            {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": after_state["version"],
                "runs": _run_deltas(before_day, after_day),
                "undo": True,
            },
            {"date": date_str, "run": inp["run"], "kind": kind},
        )

    # ---- day_closed ----
    if action == "day_closed":
        date_str = inp["date"]
        state = inp["state"]
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        after_state = copy.deepcopy(inp_state)
        after_state["version"] = inp_state["version"] + 1
        existing_cd = next((cd for cd in after_state["academy"]["closed_days"] if cd["date"] == date_str), None)
        dec = offline_overwrite_decision(
            online=online,
            cur_val=existing_cd["state"] if existing_cd is not None else None,
            was_val=was,
            want_val=state,
            writer=extra.get("day_closed_writer"),
            cur_device=cur_device,
            cur_saw=cur_saw,
            target_date=date_str,
        )
        if dec == "refuse":
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        if dec == "noop":
            return _pack({}, {"press": pid, "result": "done", "scope": "today", "day": inp_state["version"], "runs": [], "undo": False}, {"date": date_str, "noop": True})
        prev_state = existing_cd["state"] if existing_cd is not None else None
        prev_kind = existing_cd["kind"] if existing_cd is not None else None
        had_row = existing_cd is not None
        if existing_cd is not None:
            existing_cd["state"] = state
        else:
            after_state["academy"]["closed_days"].append({"date": date_str, "kind": "own", "state": state})
        ev_list = list(after_state.get("closed_day_events") or [])
        next_ev_seq = max((int(ev.get("seq", 0)) for ev in ev_list), default=0) + 1
        ev_list.append(
            {
                "press": pid,
                "state": state,
                "prev_state": prev_state,
                "had_row": had_row,
                "at": eff_dt,
                "seq": next_ev_seq,
                "undone": False,
                "undone_at": None,
            }
        )
        ev_list.sort(key=lambda e: (e["at"], e["seq"]))
        after_state["closed_day_events"] = ev_list
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        rows = {
            "closed_day": [{"date": date_str, "kind": existing_cd["kind"] if existing_cd else "own", "state": state}],
            "day_version": [{"day": date_str}],
        }
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        return _pack(
            rows,
            {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": after_state["version"],
                "runs": _run_deltas(before_day, after_day),
                "undo": True,
            },
            {
                "date": date_str,
                "prev_state": prev_state,
                "prev_kind": prev_kind,
                "had_row": had_row,
            },
        )

    # ---- period_open / period_close / period_again ----
    # Note: overlapping spans are refused directly by PostgreSQL EXCLUDE constraint (23P01 -> period_overlap).
    if action == "period_open":
        if inp["to"] is not None and inp["from"] > inp["to"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "invalid_input"}, {})
        if inp["copy_runs_from"] is not None:
            known_periods = {p["period"] for p in (extra.get("periods") or [])}
            if inp["copy_runs_from"] not in known_periods:
                return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        new_pid = inp["period"]
        rows = {
            "period": [{"period": new_pid, "title": inp["title"], "active": True, "copy_runs_from": inp["copy_runs_from"], "from": inp["from"]}],
            "period_span": [{"period": new_pid, "from": inp["from"], "to": inp["to"]}],
            "weekday_state": [
                {"period": new_pid, "weekday": wd, "way": way, "state": "draft"}
                for wd in ("mon", "tue", "wed", "thu", "fri")
                for way in ("in", "home")
            ],
            "day_version": [{"day": inp["from"]}],
        }
        # Copy ONLY runs, NEVER rides (design 3.6).
        if inp["copy_runs_from"] is not None:
            latest: dict[tuple[str, str], dict[str, Any]] = {}
            for ur in extra.get("copy_runs") or []:
                k = (ur["weekday"], ur["run"])
                if k not in latest:
                    latest[k] = ur
            if latest:
                rows["usual_run"] = [
                    {
                        "period": new_pid,
                        "weekday": ur["weekday"],
                        "run": ur["run"],
                        "van": ur["van"],
                        "way": ur["way"],
                        "leaves": ur["leaves"],
                        "ends": ur.get("ends"),
                        "from": inp["from"],
                        "to": None,
                    }
                    for ur in latest.values()
                ]
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": 1, "runs": [], "undo": False, "created": new_pid},
            {"date": inp["from"]},
        )

    if action == "period_close":
        p = next((x for x in (extra.get("periods") or []) if x["period"] == inp["period"]), None)
        if p is None:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        last_span = p["spans"][-1]
        if inp["to"] < last_span["from"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "invalid_input"}, {})
        return _pack(
            {
                "period_span_close": [{"period": inp["period"], "to": inp["to"]}],
                "day_version": [{"day": inp["to"]}],
            },
            {"press": pid, "result": "done", "scope": "from_date", "day": 1, "runs": [], "undo": False},
            {"date": inp["to"], "prev_to": last_span["to"]},
        )

    if action == "period_again":
        p = next((x for x in (extra.get("periods") or []) if x["period"] == inp["period"]), None)
        if p is None:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        if inp["to"] is not None and inp["from"] > inp["to"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "invalid_input"}, {})
        return _pack(
            {
                "period_span": [{"period": inp["period"], "from": inp["from"], "to": inp["to"]}],
                "period_active": [{"period": inp["period"], "active": True}],
                "day_version": [{"day": inp["from"]}],
            },
            {"press": pid, "result": "done", "scope": "from_date", "day": 1, "runs": [], "undo": False},
            {"date": inp["from"]},
        )

    # ---- enrolment_set ----
    if action == "enrolment_set":
        from_date = inp["from"]
        aliases_en = _aliases_for_day(from_date) or (dict(extra.get("aliases") or {}) or None)
        cid = resolve_alias(inp["child"], aliases_en)
        cids_en = child_ids(cid, aliases_en)
        if extra.get("child_deleted"):
            snap = days_map.get(from_date) or {}
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": int(snap.get("day_version", 0))}, {})
        en_id = inp["enrolment"]
        enrolments_raw = copy.deepcopy(extra.get("enrolments") or [])
        enrolments_clean = [_strip_enrolment_internal(e) for e in enrolments_raw]
        child_rides_raw = copy.deepcopy(extra.get("child_rides") or [])
        child_rides_clean = [_strip_ride_internal(_norm_usual_ride(r)) for r in child_rides_raw]

        preview = compute_enrolment_preview(
            enrolment_id=en_id,
            child_id=cid,
            times_per_week=inp["times_per_week"],
            weekdays=inp["weekdays"],
            from_date=from_date,
            enrolments=enrolments_clean,
            usual_rides=child_rides_clean,
            aliases=aliases_en,
        )
        snap = days_map[from_date]
        dv = int(snap.get("day_version", 0))
        if inp["preview"]:
            return _pack(
                {},
                {
                    "press": pid,
                    "result": "done",
                    "scope": "today",
                    "day": dv,
                    "runs": [],
                    "undo": False,
                    "preview": preview,
                },
                {"date": from_date},
            )

        existing_en = next((e for e in enrolments_raw if e["enrolment"] == en_id), None)
        want_et = {"times_per_week": inp["times_per_week"], "weekdays": sorted(inp["weekdays"]) if inp["weekdays"] is not None else None}
        was_et = (
            {"times_per_week": was["times_per_week"], "weekdays": sorted(was["weekdays"]) if was["weekdays"] is not None else None}
            if isinstance(was, dict) else None
        )
        cur_t_obj = (
            next((t for t in (existing_en.get("terms") or []) if in_date_range(from_date, t["from"], t["to"])), None)
            if existing_en is not None else None
        )
        has_later_et = bool(existing_en is not None and any(t["from"] > from_date for t in (existing_en.get("terms") or [])))
        cur_et = (
            {"times_per_week": cur_t_obj["times_per_week"], "weekdays": sorted(cur_t_obj["weekdays"]) if cur_t_obj.get("weekdays") is not None else None}
            if cur_t_obj is not None else None
        )
        cur_child = next((c for c in (snap.get("children") or []) if c["child"] == cid), None)
        child_provisional = bool(cur_child and cur_child.get("provisional"))
        en_same_meta = (
            existing_en is not None
            and resolve_alias(existing_en["child"], aliases_en) == cid
            and existing_en.get("subject") == inp["subject"]
        )
        et_complete = not has_later_et and (existing_en is None or existing_en.get("left") is None) and (cur_t_obj is None or cur_t_obj.get("to") is None)
        en_not_earlier = existing_en is not None and from_date >= existing_en["joined"]
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_et, was_val=was_et, want_val=want_et,
            writer=extra.get("enrolment_writer"), cur_device=cur_device,
            cur_saw=cur_saw, target_date=from_date,
            was_complete=et_complete, can_noop=(existing_en is not None and et_complete and not child_provisional and en_same_meta and en_not_earlier),
            partial_diff=(not et_complete and cur_et != was_et),
        )
        if dec == "refuse":
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        if existing_en is not None and existing_en.get("left") is not None:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_open"}, {})
        if dec == "noop":
            return _pack({}, {"press": pid, "result": "done", "scope": "from_date", "day": dv, "runs": [], "undo": False, "preview": preview}, {"date": from_date, "noop": True})
        rows = {
            "child_clear_provisional": [{"child": cid}],
            "day_version": [{"day": from_date}],
        }
        new_term = {
            "enrolment": en_id,
            "from": from_date,
            "to": None,
            "times_per_week": inp["times_per_week"],
            "weekdays": copy.deepcopy(inp["weekdays"]),
        }
        if existing_en is None:
            # Duplicate open (child, subject) is refused directly by PostgreSQL unique index (23505).
            rows["enrolment"] = [
                {
                    "enrolment": en_id,
                    "child": cid,
                    "subject": inp["subject"],
                    "joined": from_date,
                    "left": None,
                    "leave_reason": None,
                }
            ]
            rows["enrolment_term"] = [new_term]
        else:
            if from_date < existing_en["joined"]:
                rows["enrolment_joined"] = [{"enrolment": en_id, "joined": from_date}]
            t_sups, t_ins = _split_dated_rows_bitemporal(
                existing_en.get("terms") or [], lambda _t: True, from_date, new_term
            )
            if t_sups:
                rows["enrolment_term_supersede"] = [{"seq": s} for s in t_sups]
            if t_ins:
                for ti in t_ins:
                    ti["enrolment"] = en_id
                rows["enrolment_term"] = t_ins

        dropped_wds = {item["weekday"] for item in preview["ends"]}
        if dropped_wds:
            ride_sups: list[int] = []
            ride_ins: list[dict[str, Any]] = []
            for wd in dropped_wds:
                for way in ("in", "home"):
                    sups, ins = _split_dated_rows_bitemporal(
                        child_rides_raw,
                        lambda r, _cs=cids_en, _w=wd, _way=way: r["child"] in _cs and r["weekday"] == _w and r["way"] == _way,
                        from_date,
                        None,
                    )
                    ride_sups.extend(sups)
                    ride_ins.extend(ins)
            if ride_sups:
                rows["usual_ride_supersede"] = [{"seq": s} for s in sorted(set(ride_sups))]
            if ride_ins:
                rows["usual_ride"] = ride_ins

        return _pack(
            rows,
            {
                "press": pid,
                "result": "done",
                "scope": "from_date",
                "day": dv + 1,
                "runs": [],
                "undo": False,
                "preview": preview,
            },
            {"date": from_date},
        )

    # ---- enrolment_end ----
    if action == "enrolment_end":
        enrolments_raw = copy.deepcopy(extra.get("enrolments") or [])
        en = next((e for e in enrolments_raw if e["enrolment"] == inp["enrolment"]), None)
        if en is None:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        left = inp["left"]
        aliases_ee = _aliases_for_day(left) or (dict(extra.get("aliases") or {}) or None)
        cid = resolve_alias(en["child"], aliases_ee)
        cids_ee = child_ids(cid, aliases_ee)
        if extra.get("child_deleted"):
            snap = days_map.get(left) or {}
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": int(snap.get("day_version", 0))}, {})
        snap = days_map[left]
        dv = int(snap.get("day_version", 0))
        cur_end = {"left": en["left"], "reason": en.get("leave_reason")} if en.get("left") is not None else None
        want_end = {"left": left, "reason": inp["reason"]}
        has_later_et_end = any(t["from"] > left for t in (en.get("terms") or []))
        end_writer = extra.get("enrolment_writer") if has_later_et_end else extra.get("enrolment_end_writer")
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_end, was_val=was, want_val=want_end,
            writer=end_writer, cur_device=cur_device,
            cur_saw=cur_saw, target_date=left,
            was_complete=False,
            partial_diff=(was != (en["left"] if en.get("left") is not None else None)),
        )
        if dec == "refuse":
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        if en.get("left") is not None and left > en["left"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_open"}, {})
        if dec == "noop":
            return _pack({}, {"press": pid, "result": "done", "scope": "from_date", "day": dv, "runs": [], "undo": False}, {"date": left, "noop": True})
        rows = {
            "enrolment_end": [{"enrolment": inp["enrolment"], "left": left, "reason": inp["reason"]}],
            "day_version": [{"day": left}],
        }

        t_sups: list[int] = []
        t_ins: list[dict[str, Any]] = []
        for term in en.get("terms") or []:
            if term["from"] > left:
                t_sups.append(int(term["seq"]))
            elif term["to"] is None or term["to"] > left:
                t_sups.append(int(term["seq"]))
                t_ins.append(
                    {
                        "enrolment": en["enrolment"],
                        "from": term["from"],
                        "to": left,
                        "times_per_week": term["times_per_week"],
                        "weekdays": copy.deepcopy(term["weekdays"]),
                    }
                )
        if t_sups:
            rows["enrolment_term_supersede"] = [{"seq": s} for s in t_sups]
        if t_ins:
            rows["enrolment_term"] = t_ins

        rides_cutoff = enrolment_end_rides_cutoff(enrolments_raw, cids_ee, en["enrolment"], left)
        if rides_cutoff is not None:
            child_rides_raw = copy.deepcopy(extra.get("child_rides") or [])
            ride_sups, ride_ins = _split_dated_rows_bitemporal(
                child_rides_raw,
                lambda r, _cs=cids_ee: r["child"] in _cs,
                rides_cutoff,
                None,
            )
            if ride_sups:
                rows["usual_ride_supersede"] = [{"seq": s} for s in sorted(set(ride_sups))]
            if ride_ins:
                rows["usual_ride"] = ride_ins

        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": dv + 1, "runs": [], "undo": False},
            {"date": left},
        )

    # ---- came / came_undo ----
    if action in ("came", "came_undo"):
        date_str = inp["date"]
        cid = resolve_alias(inp["child"], _aliases_for_day(date_str))
        snap = days_map[date_str]
        inp_state = rows_to_day_inputs(snap)
        arr_used = bool(snap.get("arrivals_used"))
        if cid in inp_state["deleted_children"] or not any(c["child"] == cid for c in inp_state["academy"]["children"]):
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": inp_state["version"]}, {})
        if action == "came" and not online:
            aliases_cm = _aliases_for_day(date_str)
            cur_pres_cm = _current_pressed_presence(inp_state["day_changes"], inp_state["arrivals"], cid, date_str, aliases_cm)
            if cur_pres_cm == "absent" and _other_wrote_field_after_saw(inp_state, date_str, cid, None, "presence", aliases_cm):
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
        after_state = copy.deepcopy(inp_state)
        after_state["version"] = inp_state["version"] + 1
        max_seq = max((a["seq"] for a in after_state["arrivals"]), default=0)
        arr_row: dict[str, Any] = {"kind": action, "child": cid, "day": date_str}
        a_mem: dict[str, Any] = {
            "seq": max_seq + 1,
            "press": pid,
            "kind": action,
            "child": cid,
            "date": date_str,
            "at": _bump_eff(after_state, date_str, cids=child_ids(cid, _aliases_for_day(date_str))),
        }
        if action == "came_undo":
            arr_row["arrival_press"] = inp["arrival_press"]
            a_mem["arrival_press"] = inp["arrival_press"]
        after_state["arrivals"].append(a_mem)
        new_arr_used = arr_used or (action == "came")
        after_day = _eval_day(after_state, received_at_dt, arrivals_used=new_arr_used, snap_fn=_snap_fn_for(date_str))
        rows = {
            "arrival": [arr_row],
            "day_version": [{"day": date_str}],
        }
        _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
        return _pack(
            rows,
            {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": after_state["version"],
                "runs": _run_deltas(before_day, after_day),
                "undo": (action == "came"),
            },
            {"date": date_str, "child": cid},
        )

    # ---- undo ----
    if action == "undo":
        target = extra.get("target")
        if target is None or target["answer"].get("result") != "done":
            code = "not_found" if online else "undo_not_possible"
            return _pack({}, {"press": pid, "result": "refused", "code": code}, {})
        if not target["answer"].get("undo"):
            return _pack({}, {"press": pid, "result": "refused", "code": "undo_not_possible"}, {})
        t_id = target["press"]
        t_act = target["action"]
        t_inp = target["input"]
        t_was = target["was"]
        t_meta = target.get("meta") or {}
        t_eff = parse_ts(target["effective_at"])
        if extra.get("already_undone"):
            if _ignore_was:
                if not (
                    t_act in ("child_absent", "child_back")
                    or (t_act in ("ride_set", "receiver_set", "stop_set") and t_inp.get("scope") == "today")
                ):
                    return _pack({}, {"press": pid, "result": "done", "scope": "today", "day": 0, "runs": [], "undo": False}, {})
            else:
                code = "changed_since" if online else "undo_not_possible"
                return _pack({}, {"press": pid, "result": "refused", "code": code}, {})

        def _later_for_field(inp_state: dict[str, Any], date_str: str, cid: str, way: str | None, field: str) -> list[dict[str, Any]]:
            return later_field_decisions(
                inp_state["day_changes"],
                inp_state["arrivals"],
                date_str,
                cid,
                way,
                field,
                t_id,
                t_eff,
                _aliases_for_day(date_str),
            )

        if t_act in ("child_absent", "child_back"):
            cid = t_inp["child"]
            date_str = t_inp["date"]
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            later = [] if _ignore_was else _later_for_field(inp_state, date_str, cid, None, "presence")
            if later:
                if online:
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                cur_p_u = pressed_presence_for_child(inp_state["day_changes"], inp_state["arrivals"], cid, date_str, _aliases_for_day(date_str))
                return _pack(
                    {
                        "open_choice": [{"day": date_str, "child": cid, "way": None, "aspect": "presence", "scope": "today", "weekday": None, "mine": t_was, "current": cur_p_u}],
                        "day_version": [{"day": date_str}],
                    },
                    {
                        "press": pid,
                        "result": "choose",
                        "day": inp_state["version"] + 1,
                        "conflicts": [{"child": cid, "way": None, "aspect": "presence", "mine": t_was, "current": cur_p_u}],
                        "kept": "driver_last_told",
                        "runs": [],
                    },
                    {"date": date_str},
                )
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            new_val = "absent" if t_was == "absent" else "back"
            max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
            synth_pres: dict[str, Any] = {
                "seq": max_seq + 1, "press": pid, "date": date_str, "child": cid,
                "aspect": "presence", "value": new_val,
                "at": _bump_eff(after_state, date_str, cids=child_ids(cid, _aliases_for_day(date_str))),
                "who_said": None,
                "press_action": "choice_set" if _ignore_was else "undo",
            }
            if not _ignore_was:
                synth_pres["undo_of"] = t_id
            after_state["day_changes"].append(synth_pres)
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {
                "day_change": [{"day": date_str, "child": cid, "aspect": "presence", "way": None, "value": new_val, "who_said": None}],
                "day_version": [{"day": date_str}],
            }
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act == "ride_set" and t_inp["scope"] == "today":
            date_str = t_inp["date"]
            way = t_inp["way"]
            aspect = "way_in" if way == "in" else "way_home"
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            aliases_u = _aliases_for_day(date_str)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            cstates_u = _child_states_for(inp_state, date_str, aliases_u)
            written_fields = ["ride"]
            if "stop" in t_inp:
                written_fields.append("stop")
            if "receive" in t_inp:
                written_fields.append("receive")
            if "at" in t_inp:
                written_fields.append("at")
            dc_rows = []
            u_choices = []
            u_conflicts = []
            only_c_root = resolve_alias(_only_child, aliases_u) if _only_child is not None else None
            already_undone_children = {
                resolve_alias(ch["child"], aliases_u)
                for ch in inp_state["day_changes"]
                if ch["date"] == date_str
                and ch["aspect"] == aspect
                and ch.get("press_action") == "undo"
                and ch.get("undo_of") == t_id
            }
            for w in t_was:
                cid = w["child"]
                cid_root = resolve_alias(cid, aliases_u)
                if only_c_root is not None and cid_root != only_c_root:
                    continue
                if not _ignore_was and cid_root in already_undone_children:
                    continue
                has_later = False if _ignore_was else any(_later_for_field(inp_state, date_str, cid, way, f) for f in written_fields)
                if has_later:
                    if online:
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                    c_st = cstates_u.get(cid_root)
                    w_state = c_st["way_home" if way == "home" else "way_in"] if c_st is not None else None
                    disp = (c_st["home"] if way == "home" else c_st["in"]) if c_st is not None else {"mode": "none", "run": None}
                    mine_u: dict[str, Any] = {"mode": w["mode"], "run": w["run"]}
                    cur_u: dict[str, Any] = {"mode": disp["mode"], "run": disp["run"]}
                    if "stop" in t_inp:
                        mine_u["stop"] = w.get("stop")
                        cur_u["stop"] = w_state["stop"] if w_state is not None else None
                    if "receive" in t_inp:
                        mine_u["receive"] = _receiver_to_input(w["receive"]) if isinstance(w.get("receive"), dict) else {"kind": "not_known"}
                        cur_u["receive"] = _receiver_to_input(w_state["receive"]) if w_state is not None else {"kind": "not_known"}
                    if "at" in t_inp:
                        mine_u["at"] = w.get("at")
                        cur_u["at"] = w_state.get("at") if w_state is not None else None
                    u_choices.append({"day": date_str, "child": cid_root, "way": way, "aspect": aspect, "scope": "today", "weekday": None, "mine": mine_u, "current": cur_u})
                    u_conflicts.append({"child": cid_root, "way": way, "aspect": aspect, "mine": mine_u, "current": cur_u})
                    continue
                val_obj: dict[str, Any] = {"mode": w["mode"], "run": w["run"]}
                if "stop" in t_inp:
                    val_obj["stop"] = w.get("stop")
                if "receive" in t_inp:
                    val_obj["receive"] = _receiver_to_input(w["receive"]) if isinstance(w.get("receive"), dict) else {"kind": "not_known"}
                if "at" in t_inp:
                    val_obj["at"] = w.get("at")
                dc_rows.append({"day": date_str, "child": cid, "aspect": aspect, "way": None, "value": val_obj, "who_said": None})
                max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
                synth_ride: dict[str, Any] = {
                    "seq": max_seq + 1, "press": pid, "date": date_str, "child": cid,
                    "aspect": aspect, "value": val_obj,
                    "at": _bump_eff(after_state, date_str, cids=child_ids(cid, aliases_u)),
                    "who_said": None,
                    "press_action": "choice_set" if _ignore_was else "undo",
                }
                if not _ignore_was:
                    synth_ride["undo_of"] = t_id
                after_state["day_changes"].append(synth_ride)
            if not _ignore_was and not dc_rows and not u_conflicts:
                code = "changed_since" if online else "undo_not_possible"
                return _pack({}, {"press": pid, "result": "refused", "code": code}, {})
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {"day_version": [{"day": date_str}]}
            if dc_rows:
                rows["day_change"] = dc_rows
            if u_choices:
                rows["open_choice"] = u_choices
                _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
                return _pack(
                    rows,
                    {
                        "press": pid,
                        "result": "choose",
                        "day": after_state["version"],
                        "conflicts": u_conflicts,
                        "kept": "driver_last_told",
                        "runs": _run_deltas(before_day, after_day),
                    },
                    {"date": date_str},
                )
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act == "receiver_set" and t_inp["scope"] == "today":
            date_str = t_inp["date"]
            cid = t_inp["child"]
            way_rv = t_inp["way"]
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            aliases_u = _aliases_for_day(date_str)
            later = [] if _ignore_was else _later_for_field(inp_state, date_str, cid, way_rv, "receive")
            if later:
                if online:
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                cstates_u = _child_states_for(inp_state, date_str, aliases_u)
                c_st = cstates_u.get(resolve_alias(cid, aliases_u))
                w_st = c_st["way_home" if way_rv == "home" else "way_in"] if c_st is not None else None
                cur_rec_u = _receiver_to_input(w_st["receive"]) if w_st is not None else {"kind": "not_known"}
                mine_rec_u = _receiver_to_input(t_was) if isinstance(t_was, dict) else {"kind": "not_known"}
                return _pack(
                    {
                        "open_choice": [{"day": date_str, "child": resolve_alias(cid, aliases_u), "way": way_rv, "aspect": "receiver", "scope": "today", "weekday": None, "mine": mine_rec_u, "current": cur_rec_u}],
                        "day_version": [{"day": date_str}],
                    },
                    {
                        "press": pid,
                        "result": "choose",
                        "day": inp_state["version"] + 1,
                        "conflicts": [{"child": resolve_alias(cid, aliases_u), "way": way_rv, "aspect": "receiver", "mine": mine_rec_u, "current": cur_rec_u}],
                        "kept": "driver_last_told",
                        "runs": [],
                    },
                    {"date": date_str},
                )
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
            synth_rv: dict[str, Any] = {
                "seq": max_seq + 1, "press": pid, "date": date_str, "child": cid,
                "way": way_rv, "aspect": "receiver", "value": copy.deepcopy(t_was),
                "at": _bump_eff(after_state, date_str, cids=child_ids(cid, aliases_u)),
                "who_said": None,
                "press_action": "choice_set" if _ignore_was else "undo",
            }
            if not _ignore_was:
                synth_rv["undo_of"] = t_id
            after_state["day_changes"].append(synth_rv)
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {
                "day_change": [{"day": date_str, "child": cid, "aspect": "receiver", "way": way_rv, "value": copy.deepcopy(t_was), "who_said": None}],
                "day_version": [{"day": date_str}],
            }
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act == "stop_set" and t_inp["scope"] == "today":
            date_str = t_inp["date"]
            cid = t_inp["child"]
            way_st = t_inp["way"]
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            aliases_u = _aliases_for_day(date_str)
            later = [] if _ignore_was else _later_for_field(inp_state, date_str, cid, way_st, "stop")
            if later:
                if online:
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                cstates_u = _child_states_for(inp_state, date_str, aliases_u)
                c_st = cstates_u.get(resolve_alias(cid, aliases_u))
                w_st = c_st["way_home" if way_st == "home" else "way_in"] if c_st is not None else None
                cur_stop_u = w_st["stop"] if w_st is not None else None
                return _pack(
                    {
                        "open_choice": [{"day": date_str, "child": resolve_alias(cid, aliases_u), "way": way_st, "aspect": "stop", "scope": "today", "weekday": None, "mine": t_was, "current": cur_stop_u}],
                        "day_version": [{"day": date_str}],
                    },
                    {
                        "press": pid,
                        "result": "choose",
                        "day": inp_state["version"] + 1,
                        "conflicts": [{"child": resolve_alias(cid, aliases_u), "way": way_st, "aspect": "stop", "mine": t_was, "current": cur_stop_u}],
                        "kept": "driver_last_told",
                        "runs": [],
                    },
                    {"date": date_str},
                )
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            max_seq = max((c["seq"] for c in after_state["day_changes"]), default=0)
            synth_st: dict[str, Any] = {
                "seq": max_seq + 1, "press": pid, "date": date_str, "child": cid,
                "way": way_st, "aspect": "stop", "value": t_was,
                "at": _bump_eff(after_state, date_str, cids=child_ids(cid, aliases_u)),
                "who_said": None,
                "press_action": "choice_set" if _ignore_was else "undo",
            }
            if not _ignore_was:
                synth_st["undo_of"] = t_id
            after_state["day_changes"].append(synth_st)
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {
                "day_change": [{"day": date_str, "child": cid, "aspect": "stop", "way": way_st, "value": t_was, "who_said": None}],
                "day_version": [{"day": date_str}],
            }
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act in ("ride_set", "receiver_set", "stop_set") and t_inp["scope"] == "from_date":
            date_str = t_inp["date"]
            aliases_u = _aliases_for_day(date_str)
            usual_edits = list(t_meta.get("usual_edits") or [])
            cur_rides_all = extra.get("current_usual_rides_for_target") or []
            for edit in usual_edits:
                pid_p, cid, wd, way = edit["key"]
                cids_u = child_ids(cid, aliases_u)
                cur_rows = [
                    r for r in cur_rides_all
                    if r["period"] == pid_p and r["child"] in cids_u and r["weekday"] == wd and r["way"] == way
                ]
                check_pids = any("press_id" in r for r in edit["after"])
                if check_pids:
                    cur_sorted = sorted([_ride_with_press_id(_norm_usual_ride(r)) for r in cur_rows], key=lambda r: (r["from"], r["to"] or ""))
                    aft_sorted = sorted([_ride_with_press_id(_norm_usual_ride(r)) for r in edit["after"]], key=lambda r: (r["from"], r["to"] or ""))
                else:
                    cur_sorted = sorted([_strip_ride_internal(_norm_usual_ride(r)) for r in cur_rows], key=lambda r: (r["from"], r["to"] or ""))
                    aft_sorted = sorted([_strip_ride_internal(_norm_usual_ride(r)) for r in edit["after"]], key=lambda r: (r["from"], r["to"] or ""))
                if not _json_value_equal(cur_sorted, aft_sorted):
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})

            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            sup_seqs = []
            ins_rows = []
            wd_today = weekday_of(date_str)
            for edit in usual_edits:
                pid_p, cid, wd, way = edit["key"]
                cids_u = child_ids(cid, aliases_u)
                cur_rows = [
                    r for r in cur_rides_all
                    if r["period"] == pid_p and r["child"] in cids_u and r["weekday"] == wd and r["way"] == way
                ]
                sup_seqs.extend({"seq": int(r["seq"])} for r in cur_rows)
                for prev_r in edit["prev"]:
                    row_ins = copy.deepcopy(prev_r)
                    if "press_id" in row_ins:
                        row_ins["keep_press_id"] = True
                    ins_rows.append(row_ins)
                if wd == wd_today:
                    after_state["usual_rides"] = [
                        r for r in after_state["usual_rides"]
                        if not (r["period"] == pid_p and r["child"] in cids_u and r["weekday"] == wd and r["way"] == way)
                    ] + copy.deepcopy(edit["prev"])
                    after_state["academy"]["usual_rides"] = after_state["usual_rides"]
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {"day_version": [{"day": date_str}]}
            if sup_seqs:
                rows["usual_ride_supersede"] = sup_seqs
            if ins_rows:
                rows["usual_ride"] = ins_rows
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "from_date", "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act == "came":
            date_str = t_inp["date"]
            cid = t_inp["child"]
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            max_seq = max((a["seq"] for a in after_state["arrivals"]), default=0)
            after_state["arrivals"].append(
                {"seq": max_seq + 1, "press": pid, "kind": "came_undo", "child": cid, "date": date_str, "arrival_press": t_id, "at": _bump_eff(after_state, date_str, cids=child_ids(cid, _aliases_for_day(date_str)))}
            )
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            rows = {
                "arrival": [{"kind": "came_undo", "child": cid, "day": date_str, "arrival_press": t_id}],
                "day_version": [{"day": date_str}],
            }
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act == "run_set":
            date_str = t_inp["date"]
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = copy.deepcopy(inp_state)
            after_state["version"] = inp_state["version"] + 1
            rows = {"day_version": [{"day": date_str}]}
            if t_meta.get("kind") == "usual":
                cur_runs = extra.get("current_usual_runs_for_target") or []
                aft_runs = t_meta.get("after_runs")
                if aft_runs is not None:
                    cur_s = sorted([_strip_run_internal(r) for r in cur_runs], key=lambda r: (r["from"], r["to"] or ""))
                    aft_s = sorted([_strip_run_internal(r) for r in aft_runs], key=lambda r: (r["from"], r["to"] or ""))
                    if not _json_value_equal(cur_s, aft_s):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                if run_change_leaves_rides_without_run(
                    rides=extra.get("current_usual_rides_for_target") or [],
                    period_id=t_meta["period"],
                    weekday=t_meta["weekday"],
                    run_id=t_meta["run"],
                    prev_runs=t_meta.get("prev_runs") or [],
                ):
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                if cur_runs:
                    rows["usual_run_supersede"] = [{"seq": int(r["seq"])} for r in cur_runs]
                if t_meta.get("prev_runs"):
                    rows["usual_run"] = copy.deepcopy(t_meta["prev_runs"])
                after_state["usual_runs"] = [
                    r for r in after_state["usual_runs"]
                    if not (r["period"] == t_meta["period"] and r["weekday"] == t_meta["weekday"] and r["run"] == t_meta["run"])
                ] + copy.deepcopy(t_meta.get("prev_runs") or [])
                after_state["academy"]["runs"] = after_state["usual_runs"]
                scope = "from_date"
            else:
                later_ov = [
                    ov
                    for ov in inp_state["run_day_overrides"]
                    if not ov.get("undone") and ov["date"] == date_str and ov["run"] == t_inp["run"] and ov["press"] != t_id and ov["at"] >= t_eff
                ]
                if later_ov:
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                rows["run_day_undo"] = [{"target_press": t_id}]
                for ov in after_state["run_day_overrides"]:
                    if ov["press"] == t_id:
                        ov["undone"] = True
                scope = "today"
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            check_before, check_after = before_day, after_day
            if (before_day.get("closed") or {}).get("state") == "closed":
                unclosed_b = dict(inp_state)
                unclosed_b["academy"] = dict(inp_state["academy"])
                unclosed_b["academy"]["closed_days"] = [cd for cd in inp_state["academy"]["closed_days"] if cd["date"] != date_str]
                unclosed_a = dict(after_state)
                unclosed_a["academy"] = dict(after_state["academy"])
                unclosed_a["academy"]["closed_days"] = [cd for cd in after_state["academy"]["closed_days"] if cd["date"] != date_str]
                check_before = _eval_day(unclosed_b, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
                check_after = _eval_day(unclosed_a, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            if run_missing_for_ride(check_before, check_after, t_inp["run"]):
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": scope, "day": after_state["version"], "runs": _run_deltas(before_day, after_day), "undo": False},
                {"date": date_str},
            )

        if t_act == "list_given":
            target_issues = {ti["issue"]: ti for ti in (extra.get("target_issues") or [])}
            created_iid = t_meta.get("created_issue")
            meta_out: dict[str, Any] = {}
            touched_dates: list[str] = []
            deltas: list[dict[str, Any]] = []
            rows = {}
            last_ver = 0

            if created_iid is not None:
                ti = target_issues.get(created_iid)
                if ti is not None and (ti.get("has_known") or ti.get("has_other_given")):
                    return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                meta_out["withdrew_issue"] = created_iid
                if ti is not None and ti["date"] in days_map:
                    ds = ti["date"]
                    snap = days_map[ds]
                    inp_state = rows_to_day_inputs(snap)
                    arr_used = bool(snap.get("arrivals_used"))
                    before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    after_state = copy.deepcopy(inp_state)
                    after_state["version"] = inp_state["version"] + 1
                    for iss in after_state["issues"]:
                        if iss["issue"] == created_iid:
                            iss["withdrawn_at"] = format_ts(eff_dt)
                    after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    deltas.extend(_run_deltas(before_day, after_day))
                    touched_dates.append(ds)
                    last_ver = after_state["version"]
                    _maybe_append_day_record(rows, ds, after_day, last_ver)
            else:
                given_ids = list(t_meta.get("given_issues") or [])
                for iid in given_ids:
                    ti = target_issues.get(iid)
                    if ti is not None and ti.get("has_known"):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                by_date: dict[str, list[str]] = {}
                for iid in given_ids:
                    ti = target_issues.get(iid)
                    if ti is not None:
                        by_date.setdefault(ti["date"], []).append(iid)
                for ds in sorted(by_date.keys()):
                    if ds not in days_map:
                        continue
                    snap = days_map[ds]
                    inp_state = rows_to_day_inputs(snap)
                    arr_used = bool(snap.get("arrivals_used"))
                    before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    after_state = copy.deepcopy(inp_state)
                    after_state["version"] = inp_state["version"] + 1
                    for iss in after_state["issues"]:
                        if iss["issue"] in by_date[ds]:
                            iss["given_at"] = None
                    after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    deltas.extend(_run_deltas(before_day, after_day))
                    touched_dates.append(ds)
                    last_ver = after_state["version"]
                    _maybe_append_day_record(rows, ds, after_day, last_ver)

            ref_date = max(touched_dates) if touched_dates else (t_meta.get("date") or to_kst_date(eff_dt))
            meta_out["date"] = ref_date
            if touched_dates:
                rows["day_version"] = [{"day": d} for d in touched_dates]
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": last_ver, "runs": deltas, "undo": False},
                meta_out,
            )

        if t_act == "driver_knows":
            target_issues = {ti["issue"]: ti for ti in (extra.get("target_issues") or [])}
            created_iid = t_meta.get("created_issue")
            meta_out = {}
            touched_dates = []
            deltas = []
            rows = {}
            last_ver = 0
            if created_iid is not None:
                meta_out["withdrew_issue"] = created_iid
                ti = target_issues.get(created_iid)
                if ti is not None and ti["date"] in days_map:
                    ds = ti["date"]
                    snap = days_map[ds]
                    inp_state = rows_to_day_inputs(snap)
                    target_iss = next((iss for iss in inp_state["issues"] if iss["issue"] == created_iid), None)
                    if ti.get("has_other_given") or (target_iss is not None and issue_touched_by_other_press(target_iss, t_id)):
                        return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
                    arr_used = bool(snap.get("arrivals_used"))
                    before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    after_state = copy.deepcopy(inp_state)
                    after_state["version"] = inp_state["version"] + 1
                    for iss in after_state["issues"]:
                        if iss["issue"] == created_iid:
                            iss["withdrawn_at"] = format_ts(eff_dt)
                    after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    deltas.extend(_run_deltas(before_day, after_day))
                    touched_dates.append(ds)
                    last_ver = after_state["version"]
                    _maybe_append_day_record(rows, ds, after_day, last_ver)
            else:
                iid = t_meta.get("issue") or t_inp.get("issue")
                ti = target_issues.get(iid) if iid else None
                if ti is not None and ti["date"] in days_map:
                    ds = ti["date"]
                    snap = days_map[ds]
                    inp_state = rows_to_day_inputs(snap)
                    arr_used = bool(snap.get("arrivals_used"))
                    before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    after_state = copy.deepcopy(inp_state)
                    after_state["version"] = inp_state["version"] + 1
                    for iss in after_state["issues"]:
                        if iss["issue"] == iid:
                            iss["known"] = [k for k in iss["known"] if k.get("_press") != t_id]
                    after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(ds))
                    deltas.extend(_run_deltas(before_day, after_day))
                    touched_dates.append(ds)
                    last_ver = after_state["version"]
                    _maybe_append_day_record(rows, ds, after_day, last_ver)

            ref_date = max(touched_dates) if touched_dates else (t_meta.get("date") or to_kst_date(eff_dt))
            meta_out["date"] = ref_date
            if touched_dates:
                rows["day_version"] = [{"day": d} for d in touched_dates]
            return _pack(
                rows,
                {"press": pid, "result": "done", "scope": "today", "day": last_ver, "runs": deltas, "undo": False},
                meta_out,
            )

        if t_act == "day_closed":
            date_str = t_inp["date"]
            if extra.get("later_day_closed"):
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
            snap = days_map[date_str]
            inp_state = rows_to_day_inputs(snap)
            arr_used = bool(snap.get("arrivals_used"))
            before_day = _eval_day(inp_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            after_state = _clone_state_for_after(inp_state)
            had_row = bool(t_meta.get("had_row", True))
            prev_state = t_meta.get("prev_state")
            prev_kind = t_meta.get("prev_kind") or "own"
            rows = {"day_version": [{"day": date_str}]}
            if had_row and prev_state is not None:
                found_cd = False
                for cd in after_state["academy"]["closed_days"]:
                    if cd["date"] == date_str:
                        cd["state"] = prev_state
                        cd["kind"] = prev_kind
                        found_cd = True
                        break
                if not found_cd:
                    after_state["academy"]["closed_days"].append({"date": date_str, "kind": prev_kind, "state": prev_state})
                rows["closed_day"] = [{"date": date_str, "kind": prev_kind, "state": prev_state}]
            else:
                after_state["academy"]["closed_days"] = [
                    cd for cd in after_state["academy"]["closed_days"] if cd["date"] != date_str
                ]
                rows["closed_day_delete"] = [{"date": date_str}]
            after_state["closed_day_events"] = [
                (dict(ev, undone=True, undone_at=eff_dt) if ev["press"] == t_id else ev)
                for ev in (after_state.get("closed_day_events") or [])
            ]
            after_day = _eval_day(after_state, received_at_dt, arrivals_used=arr_used, snap_fn=_snap_fn_for(date_str))
            _maybe_append_day_record(rows, date_str, after_day, after_state["version"])
            return _pack(
                rows,
                {
                    "press": pid,
                    "result": "done",
                    "scope": "today",
                    "day": after_state["version"],
                    "runs": _run_deltas(before_day, after_day),
                    "undo": False,
                },
                {"date": date_str},
            )

        return _pack({}, {"press": pid, "result": "refused", "code": "undo_not_possible"}, {})

    # ---- choice_set (Rule 2: replay original press whole on "mine"; nothing on "current") ----
    if action == "choice_set":
        if extra.get("ambiguous"):
            return _pack({}, {"press": pid, "result": "refused", "code": "weekday_needed"}, {})
        choice = extra.get("choice")
        pick = inp["pick"]
        if choice is None:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        if extra.get("child_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": choice["child"], "day": 0}, {})
        if choice["settled"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})

        date_str = choice["date"]
        settle = [{"seq": int(choice["seq"])}]
        snap_c = days_map[date_str]
        inp_c = rows_to_day_inputs(snap_c)
        aliases_c = _aliases_for_day(date_str)
        cstates_c = _child_states_for(inp_c, date_str, aliases_c) if (choice.get("scope") or "today") == "today" else {}
        if (choice.get("scope") or "today") == "from_date":
            pid_c = extra.get("period_id")
            ur_c = [_strip_ride_internal(_norm_usual_ride(r)) for r in (extra.get("usual_rides_for_period") or [])]
        else:
            p_obj_c = period_for_date(inp_c["academy"]["periods"], date_str)
            pid_c = p_obj_c["period"] if p_obj_c is not None else None
            ur_c = inp_c["usual_rides"]
        live_cur = live_choice_current(
            choice,
            child_states=cstates_c,
            usual_rides=ur_c,
            period_id=pid_c,
            date_str=date_str,
            day_changes=inp_c["day_changes"],
            arrivals=inp_c["arrivals"],
            aliases=aliases_c,
            children_by_id={c["child"]: c for c in inp_c["academy"]["children"]},
        )
        # Rule 1: either side carries what the choice showed as "now". If it changed, ask again and close the old one.
        if not _json_value_equal(was, live_cur):
            dv = int(snap_c.get("day_version", 0))
            orig_pid = choice.get("orig_press_id") or choice["press"]
            new_ch = {
                "orig_press_id": orig_pid,
                "day": date_str,
                "child": choice["child"],
                "way": choice.get("way"),
                "aspect": choice["aspect"],
                "scope": choice.get("scope") or "today",
                "weekday": choice.get("weekday"),
                "mine": None if choice["aspect"] == "tell" else copy.deepcopy(choice["mine"]),
                "current": None if choice["aspect"] == "tell" else copy.deepcopy(live_cur),
            }
            cf_reask: dict[str, Any] = {
                "child": resolve_alias(choice["child"], aliases_c) if choice["child"] is not None else None,
                "way": choice.get("way"),
                "aspect": choice["aspect"],
                "mine": copy.deepcopy(choice["mine"]),
                "current": copy.deepcopy(live_cur),
            }
            if choice.get("weekday") is not None:
                cf_reask["weekday"] = choice["weekday"]
            return _pack(
                {
                    "open_choice_settle": settle,
                    "open_choice": [new_ch],
                    "day_version": [{"day": date_str}],
                },
                {
                    "press": pid,
                    "result": "choose",
                    "day": dv + 1,
                    "conflicts": [cf_reask],
                    "kept": "driver_last_told",
                    "runs": [],
                },
                {"date": date_str},
            )

        if pick != "mine":
            dv = int(snap_c.get("day_version", 0))
            return _pack(
                {"open_choice_settle": settle, "day_version": [{"day": date_str}]},
                {"press": pid, "result": "done", "scope": "today", "day": dv + 1, "runs": [], "undo": False},
                {"date": date_str},
            )

        orig = extra.get("orig_press")
        if orig is None:
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        replayed_inp = copy.deepcopy(orig["input"])
        replayed_was = copy.deepcopy(orig["was"])
        ch_scope = choice.get("scope") or "today"
        ch_wd = choice.get("weekday")
        ch_cid = choice.get("child")
        only_child_arg: str | None = None
        if orig["action"] == "ride_set":
            if ch_cid is not None:
                ch_root = resolve_alias(ch_cid, aliases_c)
                matched_cs = [c for c in replayed_inp.get("children", []) if resolve_alias(c, aliases_c) == ch_root]
                replayed_inp["children"] = matched_cs if matched_cs else [ch_cid]
                if isinstance(replayed_was, list):
                    replayed_was = [w for w in replayed_was if resolve_alias(w["child"], aliases_c) == ch_root]
            if ch_scope == "from_date" and ch_wd is not None:
                replayed_inp["weekdays"] = [ch_wd]
        elif orig["action"] in ("receiver_set", "stop_set") and ch_scope == "from_date" and ch_wd is not None:
            replayed_inp["weekdays"] = [ch_wd]
        elif orig["action"] == "undo" and ch_cid is not None:
            only_child_arg = ch_cid
        replayed = {
            "press": pid,
            "action": orig["action"],
            "input": replayed_inp,
            "was": replayed_was,
            "line": True,
            "pressed_at": press["pressed_at"],
            "clock_off": press.get("clock_off", 0),
        }
        res = judge_and_build_rows(
            replayed,
            begin_res,
            late_minutes=late_minutes,
            ready_minutes=ready_minutes,
            _ignore_was=True,
            _only_child=only_child_arg,
        )
        if res["_answer"].get("result") == "done":
            res["open_choice_settle"] = settle
            res["_answer"]["undo"] = False
            if "day_version" not in res:
                res["day_version"] = [{"day": date_str}]
        return res

    # ---- child_new ----
    if action == "child_new":
        cid = inp["child"]
        if extra.get("child_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": 0}, {})
        if extra.get("child_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "child_exists"}, {})
        date_str = extra.get("today") or to_kst_date(received_at_dt)
        snap = days_map.get(date_str)
        dv = int(snap.get("day_version", 0)) if snap else 0
        rows: dict[str, Any] = {
            "child": [
                {
                    "child": cid,
                    "label": inp["label"],
                    "tell": inp["tell"],
                    "birth_year": inp["birth_year"],
                    "preschool": bool(inp["preschool"]),
                }
            ],
            "day_version": [{"day": date_str}],
        }
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": dv + 1, "runs": [], "undo": False, "created": cid},
            {"date": date_str, "child": cid},
        )

    # ---- child_tell ----
    if action == "child_tell":
        cid = extra.get("child_resolved") or inp["child"]
        if extra.get("child_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": 0}, {})
        if not extra.get("child_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        date_str = extra.get("today") or to_kst_date(received_at_dt)
        snap = days_map.get(date_str)
        dv = int(snap.get("day_version", 0)) if snap else 0
        raw_cur = extra.get("child_tell")
        cur_tell = raw_cur if (isinstance(raw_cur, str) and raw_cur != "") else None
        raw_new = inp["tell"]
        new_tell = raw_new if (isinstance(raw_new, str) and raw_new != "") else None
        raw_was = press.get("was")
        was_tell = raw_was if (isinstance(raw_was, str) and raw_was != "") else None
        if (
            not _ignore_was
            and cur_tell != was_tell
            and cur_tell != new_tell
            and not same_queue_writer(
                extra.get("child_tell_writer"),
                cur_device,
                online,
                cur_saw,
            )
        ):
            ans = {
                "press": pid,
                "result": "choose",
                "day": dv + 1,
                "conflicts": [
                    {
                        "child": cid,
                        "way": None,
                        "aspect": "tell",
                        "mine": new_tell,
                        "current": cur_tell,
                    }
                ],
                "kept": "driver_last_told",
                "runs": [],
            }
            return _pack(
                {
                    "open_choice": [
                        {
                            "orig_press_id": pid,
                            "day": date_str,
                            "child": cid,
                            "way": None,
                            "aspect": "tell",
                            "scope": "today",
                            "weekday": None,
                            "mine": None,
                            "current": None,
                        }
                    ],
                    "day_version": [{"day": date_str}],
                },
                ans,
                {"date": date_str, "child": cid, "aspect": "tell"},
            )
        rows = {
            "child_tell": [{"child": cid, "tell": new_tell}],
            "day_version": [{"day": date_str}],
        }
        changed = cur_tell != new_tell
        meta_ct: dict[str, Any] = {"date": date_str, "child": cid}
        if not changed:
            meta_ct["noop"] = True
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": dv + 1, "runs": [], "undo": False},
            meta_ct,
        )

    # ---- person_new ----
    if action == "person_new":
        if extra.get("child_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": inp["child"], "day": 0}, {})
        person_id = inp["person"]
        date_str = extra.get("today") or to_kst_date(received_at_dt)
        snap = days_map.get(date_str)
        dv = int(snap.get("day_version", 0)) if snap else 0
        rows = {}
        g_wrote = False
        lk_wrote = False
        if not extra.get("guardian_exists"):
            rows["guardian"] = [{"person": person_id, "label": inp["label"], "phone": inp["phone"]}]
            g_wrote = True
        if inp.get("child") is not None and inp.get("relation") is not None:
            cid = extra.get("child_resolved") or inp["child"]
            if not extra.get("link_exists"):
                rows["child_guardian"] = [
                    {
                        "child": cid,
                        "person": person_id,
                        "relation": inp["relation"],
                        "is_contact": bool(inp["is_contact"]),
                        "may_call": bool(inp["may_call"]),
                    }
                ]
                lk_wrote = True
        meta_out = {"date": date_str, "person": person_id, "g_wrote": g_wrote, "lk_wrote": lk_wrote}
        if inp.get("child") is not None:
            meta_out["child"] = extra.get("child_resolved") or inp["child"]
        day_out = dv
        if rows:
            rows["day_version"] = [{"day": date_str}]
            day_out = dv + 1
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": day_out, "runs": [], "undo": False, "created": person_id},
            meta_out,
        )

    # ---- person_set ----
    if action == "person_set":
        if extra.get("child_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": inp["child"], "day": 0}, {})
        if not extra.get("guardian_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        person_id = inp["person"]
        date_str = extra.get("today") or to_kst_date(received_at_dt)
        snap = days_map.get(date_str)
        dv = int(snap.get("day_version", 0)) if snap else 0
        g_cur = extra.get("guardian")
        cur_g = {"label": g_cur["label"], "phone": g_cur["phone"]} if isinstance(g_cur, dict) else None
        was_g = {"label": was.get("label"), "phone": was.get("phone")} if isinstance(was, dict) else None
        want_g = {"label": inp["label"], "phone": inp["phone"]}
        d_g = offline_overwrite_decision(
            online=online, cur_val=cur_g, was_val=was_g, want_val=want_g,
            writer=extra.get("guardian_writer"), cur_device=cur_device,
            cur_saw=cur_saw, target_date=date_str,
        )
        has_link_inp = inp.get("child") is not None and inp.get("relation") is not None
        d_lk = "noop"
        if has_link_inp:
            lk_cur = extra.get("link")
            cur_lk = {"relation": lk_cur["relation"], "is_contact": bool(lk_cur["is_contact"]), "may_call": bool(lk_cur["may_call"])} if isinstance(lk_cur, dict) else None
            was_lk = {"relation": was["relation"], "is_contact": bool(was["is_contact"]), "may_call": bool(was["may_call"])} if isinstance(was, dict) and was.get("relation") is not None else None
            want_lk = {"relation": inp["relation"], "is_contact": bool(inp["is_contact"]), "may_call": bool(inp["may_call"])}
            d_lk = offline_overwrite_decision(
                online=online, cur_val=cur_lk, was_val=was_lk, want_val=want_lk,
                writer=extra.get("link_writer"), cur_device=cur_device,
                cur_saw=cur_saw, target_date=date_str,
            )
        if d_g == "refuse" or d_lk == "refuse":
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        meta_out: dict[str, Any] = {"date": date_str, "person": person_id}
        if inp.get("child") is not None:
            meta_out["child"] = extra.get("child_resolved") or inp["child"]
        if d_g == "noop" and d_lk == "noop":
            meta_out["noop"] = True
            return _pack({}, {"press": pid, "result": "done", "scope": "from_date", "day": dv, "runs": [], "undo": False}, meta_out)
        rows: dict[str, Any] = {"day_version": [{"day": date_str}]}
        if d_g == "apply":
            rows["guardian_update"] = [{"person": person_id, "label": inp["label"], "phone": inp["phone"]}]
            meta_out["g_wrote"] = True
        else:
            meta_out["g_wrote"] = False
        if has_link_inp and d_lk == "apply":
            cid = extra.get("child_resolved") or inp["child"]
            rows["child_guardian"] = [
                {
                    "child": cid,
                    "person": person_id,
                    "relation": inp["relation"],
                    "is_contact": bool(inp["is_contact"]),
                    "may_call": bool(inp["may_call"]),
                }
            ]
            meta_out["lk_wrote"] = True
        else:
            meta_out["lk_wrote"] = False
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": dv + 1, "runs": [], "undo": False},
            meta_out,
        )

    # ---- place_new ----
    if action == "place_new":
        pl_id = inp["place"]
        date_str = extra.get("today") or to_kst_date(received_at_dt)
        snap = days_map.get(date_str)
        dv = int(snap.get("day_version", 0)) if snap else 0
        rows = {}
        day_out = dv
        if not extra.get("place_exists"):
            rows["place"] = [{"place": pl_id, "label": inp["label"]}]
            rows["day_version"] = [{"day": date_str}]
            day_out = dv + 1
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": day_out, "runs": [], "undo": False, "created": pl_id},
            {"date": date_str, "place": pl_id},
        )

    # ---- short_name_set ----
    if action == "short_name_set":
        cid = extra.get("child_resolved") or inp["child"]
        if extra.get("child_deleted") or not extra.get("child_exists"):
            return _pack({}, {"press": pid, "result": "gone", "child": cid, "day": 0}, {})
        sn_id = inp["short_name"]
        date_str = extra.get("today") or to_kst_date(received_at_dt)
        snap = days_map.get(date_str)
        dv = int(snap.get("day_version", 0)) if snap else 0
        sn_cur = extra.get("short_name")
        cur_sn = {"word": sn_cur["word"], "child": sn_cur["child"]} if isinstance(sn_cur, dict) else None
        want_sn = {"word": inp["word"], "child": cid}
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_sn, was_val=was, want_val=want_sn,
            writer=extra.get("short_name_writer"), cur_device=cur_device,
            cur_saw=cur_saw, target_date=date_str,
            was_complete=(cur_sn is None),
            partial_diff=(cur_sn is not None and was != cur_sn["child"]),
        )
        if dec == "refuse":
            return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
        if dec == "noop":
            return _pack({}, {"press": pid, "result": "done", "scope": "from_date", "day": dv, "runs": [], "undo": False, "created": sn_id}, {"date": date_str, "child": cid, "short_name": sn_id, "noop": True})
        rows = {
            "short_name": [{"short_name": sn_id, "word": inp["word"], "child": cid}],
            "day_version": [{"day": date_str}],
        }
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": dv + 1, "runs": [], "undo": False, "created": sn_id},
            {"date": date_str, "child": cid, "short_name": sn_id},
        )

    # ---- same_child ----
    if action == "same_child":
        if not inp["decided"]:
            return _pack({}, {"press": pid, "result": "refused", "code": "decision_required"}, {})
        if extra.get("keep_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": inp["keep"], "day": 0}, {})
        if extra.get("merge_deleted"):
            return _pack({}, {"press": pid, "result": "gone", "child": inp["merge"], "day": 0}, {})
        if not extra.get("keep_exists") or not extra.get("merge_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        keep_raw = inp["keep"]
        merge_raw = inp["merge"]
        keep_root = extra.get("keep_resolved") or keep_raw
        aliases = extra.get("aliases") or {}
        merge_root = resolve_alias(merge_raw, aliases)
        date_str = to_kst_date(received_at_dt)
        if keep_raw != merge_raw and merge_raw == keep_root:
            return _pack({}, {"press": pid, "result": "refused", "code": "invalid_input"}, {})
        if merge_root != merge_raw:
            if merge_root != keep_root:
                return _pack({}, {"press": pid, "result": "refused", "code": "changed_since"}, {})
            return _pack(
                {},
                {"press": pid, "result": "done", "scope": "from_date", "day": 0, "runs": [], "undo": False},
                {"date": date_str, "keep": keep_root, "merge": merge_raw},
            )
        rows = {}
        if keep_raw != merge_raw:
            rows["child_alias"] = [{"keep": keep_root, "merge": merge_raw}]
            rows["day_version"] = [{"day": date_str}]
            if extra.get("keep_has_enrolment"):
                rows["child_clear_provisional"] = [{"child": keep_root}]
        return _pack(
            rows,
            {"press": pid, "result": "done", "scope": "from_date", "day": 1 if rows else 0, "runs": [], "undo": False},
            {"date": date_str, "keep": keep_root, "merge": merge_raw},
        )

    # ---- stop / go_on ----
    if action == "stop":
        return _pack(
            {"stop": [{"active": True, "level": inp["level"], "reason": inp["reason"]}]},
            {"press": pid, "result": "done", "scope": "today", "day": 0, "runs": [], "undo": False},
            {},
        )

    if action == "go_on":
        return _pack(
            {"stop": [{"active": False, "level": inp["level"], "reason": inp["reason"]}]},
            {"press": pid, "result": "done", "scope": "today", "day": 0, "runs": [], "undo": False},
            {},
        )

    # ---- device_ok / device_off ----
    if action == "device_ok":
        if not extra.get("device_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        return _pack(
            {"device_state": [{"device": inp["device"], "state": "approved"}]},
            {"press": pid, "result": "done", "scope": "today", "day": 0, "runs": [], "undo": False},
            {"device": inp["device"]},
        )

    if action == "device_off":
        if not extra.get("device_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        return _pack(
            {"device_state": [{"device": inp["device"], "state": "cut_off"}]},
            {"press": pid, "result": "done", "scope": "today", "day": 0, "runs": [], "undo": False},
            {"device": inp["device"]},
        )

    # ---- child_delete ----
    if action == "child_delete":
        cid = extra.get("child_resolved") or inp["child"]
        all_cids = list(extra.get("child_ids") or [cid])
        if cid not in all_cids:
            all_cids.append(cid)
        if not extra.get("has_host_word"):
            return _pack({}, {"press": pid, "result": "refused", "code": "host_word_required"}, {})
        if not extra.get("child_exists"):
            return _pack({}, {"press": pid, "result": "refused", "code": "not_found"}, {})
        date_str = to_kst_date(received_at_dt)
        return _pack(
            {"child_delete": [{"child": cid, "all_children": sorted(set(all_cids))}], "day_version": [{"day": date_str}]},
            {"press": pid, "result": "done", "scope": "from_date", "day": 1, "runs": [], "undo": False},
            {"date": date_str, "child": cid},
        )

    raise ValueError(f"unsupported action: {action}")
