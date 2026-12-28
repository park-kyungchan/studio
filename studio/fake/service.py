"""Stateful invented service implementing the Studio v1 contract without a database.

Every change is kept as a fact stamped with the press time. Computed lists are
always derived via the pure functions in studio.rules; only handed-over
issues are stored as immutable snapshots.
"""

from __future__ import annotations

import copy
import json
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from typing import Any

from studio.contract.check import _validate_compiled, get_schema_cache, load_schema
from studio.contract.play import _schema_refs_for
from studio.rules import (
    SHUT_ACTIONS,
    WEEKDAYS,
    _build_ride_index,
    _day_runs_for_date,
    _guardian_link_map,
    _resolve_child_day_state,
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
    request_has_control_char,
    resolve_child_day_states,
    run_change_leaves_rides_without_run,
    run_missing_for_ride,
    same_queue_writer,
    spans_overlap,
    standing_usual_ride,
    to_kst_date,
    true_moment,
    usual_ride_field_writer,
    weekday_of,
)

CONTRACT_VERSION = 2

KEEPER_ONLY_ACTIONS = frozenset({"device_ok", "stop", "go_on", "child_delete"})
HEAD_AND_KEEPER_ACTIONS = frozenset({"device_off"})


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


def _canonical_press_content(body: dict[str, Any]) -> dict[str, Any]:
    """Compare only action, input, was, and pressed_at (never line)."""
    return {
        "action": body["action"],
        "input": body["input"],
        "was": body["was"],
        "pressed_at": parse_ts(body["pressed_at"]).isoformat(),
    }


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


def _split_dated_rows(
    rows: list[dict[str, Any]],
    match_fn: Any,
    start_date: str,
    new_row: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Replace on first day, end previous row the day before, or end future rows (design 3.1)."""
    cap_to: str | None = None
    capped_cover_to: str | None = None
    if new_row is not None:
        owner = new_row.get("child")
        min_future_from: str | None = None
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

    out: list[dict[str, Any]] = []
    inserted = False
    for row in rows:
        if not match_fn(row):
            out.append(row)
            continue
        r_from = row["from"]
        r_to = row["to"]
        if not in_date_range(start_date, r_from, r_to):
            if new_row is None and r_from > start_date:
                continue
            out.append(row)
            continue
        if r_from == start_date:
            if new_row is not None and not inserted:
                nr = copy.deepcopy(new_row)
                nr["from"] = start_date
                nr["to"] = capped_cover_to
                out.append(nr)
                inserted = True
        else:
            prev = copy.deepcopy(row)
            prev["to"] = date_add_days(start_date, -1)
            out.append(prev)
            if new_row is not None and not inserted:
                nr = copy.deepcopy(new_row)
                nr["from"] = start_date
                nr["to"] = capped_cover_to
                out.append(nr)
                inserted = True
    if new_row is not None and not inserted:
        nr = copy.deepcopy(new_row)
        nr["from"] = start_date
        base_to = new_row.get("to")
        nr["to"] = (
            cap_to
            if (cap_to is not None and (base_to is None or cap_to < base_to))
            else base_to
        )
        out.append(nr)
    return out


class Service:
    """In-memory implementation of the Studio v1 contract for tests and screens."""

    def __init__(
        self,
        academy: dict[str, Any] | None = None,
        now: str | None = None,
        *,
        long_poll_timeout: float = 25.0,
        schema: dict[str, Any] | None = None,
        practice: bool = True,
        late_minutes: int = 20,
        ready_minutes: int = 10,
        deletion_open: bool = False,
        open_all_actions: bool = False,
    ) -> None:
        self._schema = schema if schema is not None else load_schema()
        self._schema_cache = get_schema_cache(self._schema)
        if self._schema_cache.schema_errors:
            se = self._schema_cache.schema_errors[0]
            raise ValueError(f"invalid contract schema at {se['path']}: {se['code']}")
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._long_poll_timeout = long_poll_timeout
        self._closed = False
        self._practice = practice
        self._late_minutes = late_minutes
        self._ready_minutes = ready_minutes
        self._deletion_open = bool(deletion_open)
        self._open_all_actions = bool(open_all_actions)
        self._ignore_was = False
        self._computing_snapshot = False

        self._clock_pinned = True
        self._clock_anchor_dt = parse_ts("2027-01-11T12:00:00+09:00")
        self._clock_anchor_mono = time.monotonic()

        self._base_academy_json: str = "{}"
        self._base_academy: dict[str, Any] = {}
        self._academy: dict[str, Any] = {}
        self._gen = 1
        self._now_dt = self._clock_anchor_dt
        self._seq = 0

        self._facts: list[dict[str, Any]] = []
        self._snapshot_cache: dict[
            tuple[str, bool, tuple[int, ...]], tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]
        ] = {}
        self._snapshot_cache_len = 0
        self._must_not_undo_deletions: dict[str, datetime] = {}
        self._must_not_undo_cut_offs: set[str] = set()
        self._must_not_undo_stops: list[dict[str, Any]] = []

        self._day_versions: dict[str, int] = {}
        self._press_records: dict[str, dict[str, Any]] = {}
        self._press_conflicts: list[dict[str, Any]] = []
        self._undone_presses: set[str] = set()
        self._waiting_facts: list[dict[str, Any]] = []
        self._host_words: set[tuple[str, str]] = set()
        self._stop_state: dict[str, Any] | None = None
        self._day_changes: list[dict[str, Any]] = []
        self._run_day_overrides: list[dict[str, Any]] = []
        self._arrivals: list[dict[str, Any]] = []
        self._issues: list[dict[str, Any]] = []
        self._choices: list[dict[str, Any]] = []
        self._fresh_rides: dict[tuple[str, str, str, str], datetime] = {}
        self._weekday_states: dict[tuple[str, str], dict[str, str]] = {}
        self._deleted_children: set[str] = set()
        self._aliases: dict[str, str] = {}
        self._alias_times: dict[str, datetime] = {}
        self._meta_writers: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._arrivals_used = False
        self._cur_device: str | None = None
        self._cur_line: bool = True
        self._cur_saw: dict[str, Any] | None = None
        self._cur_was: Any = None
        self._replaying_choice: bool = False

        if academy is not None:
            self.reset(academy, now or "2027-01-11T12:00:00+09:00", pin_clock=(now is None))

    def _current_now(self) -> datetime:
        if self._clock_pinned:
            return self._now_dt
        elapsed = time.monotonic() - self._clock_anchor_mono
        return self._clock_anchor_dt + timedelta(seconds=elapsed)

    def start_live_clock(self, start_now: str) -> None:
        """Start running the clock forward from start_now until /test/at pins it."""
        with self._lock:
            dt = parse_ts(start_now)
            self._now_dt = dt
            self._clock_anchor_dt = dt
            self._clock_anchor_mono = time.monotonic()
            self._clock_pinned = False

    def close(self) -> None:
        """Wake any open long-poll requests for clean shutdown."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _init_derived_from_base(self) -> None:
        self._academy = json.loads(self._base_academy_json)
        self._day_versions = {}
        self._press_records = {}
        self._undone_presses = set()
        self._waiting_facts = []
        self._host_words = set()
        self._stop_state = None
        self._day_changes = []
        self._run_day_overrides = []
        self._arrivals = []
        self._issues = []
        self._choices = []
        self._fresh_rides = {}
        self._deleted_children = set()
        self._aliases = {}
        self._alias_times = {}
        self._meta_writers = {}
        self._closed_day_events: dict[str, list[dict[str, Any]]] = {}
        self._arrivals_used = False
        self._seq = 0

        self._weekday_states = {}
        for period in self._academy["periods"]:
            pid = period["period"]
            if period.get("active"):
                for ws in self._academy["weekday_states"]:
                    self._weekday_states[(pid, ws["weekday"])] = {
                        "in": ws["in"],
                        "home": ws["home"],
                    }
            else:
                for wd in ("mon", "tue", "wed", "thu", "fri"):
                    self._weekday_states[(pid, wd)] = {"in": "draft", "home": "draft"}

    def _val(self, value: Any, ref: str) -> list[dict[str, str]]:
        """Validate value against ref using the pre-checked schema and compiled node."""
        target = self._schema_cache.compile_ref(ref)
        if target is None:
            return [{"path": "$", "code": "unknown_ref"}]
        errors: list[dict[str, str]] = []
        _validate_compiled(value, target, self._schema_cache, [], errors)
        return errors

    def _check_academy(self, academy: Any) -> None:
        if not isinstance(academy, dict):
            raise ValueError("academy must be an object")
        if type(academy.get("contract")) is not int or academy.get("contract") != CONTRACT_VERSION:
            raise ValueError("contract version mismatch")
        errs = self._val(academy, "#/$defs/academy")
        if errs:
            raise ValueError(f"invalid academy schema at {errs[0]['path']}: {errs[0]['code']}")

    def reset(self, academy: dict[str, Any], now: str, *, pin_clock: bool = True) -> dict[str, Any]:
        """Reset all state to the supplied academy fixture at timestamp now."""
        self._check_academy(academy)
        now_dt = parse_ts(now)
        with self._cond:
            self._base_academy_json = json.dumps(academy, ensure_ascii=False)
            self._base_academy = json.loads(self._base_academy_json)
            self._gen = 1
            self._now_dt = now_dt
            self._clock_anchor_dt = now_dt
            self._clock_anchor_mono = time.monotonic()
            self._clock_pinned = pin_clock
            self._facts = []
            self._snapshot_cache = {}
            self._snapshot_cache_len = 0
            self._must_not_undo_deletions = {}
            self._must_not_undo_cut_offs = set()
            self._must_not_undo_stops = []
            self._press_conflicts = []
            self._init_derived_from_base()
            self._cond.notify_all()
            return {"ok": True, "gen": self._gen, "now": format_ts(now_dt)}

    def at(self, time_str: str) -> dict[str, Any]:
        """Pin the clock to time_str."""
        dt = parse_ts(time_str)
        with self._lock:
            self._now_dt = dt
            self._clock_anchor_dt = dt
            self._clock_anchor_mono = time.monotonic()
            self._clock_pinned = True
            return {"ok": True, "now": format_ts(dt)}

    def restore(self, target_time: str) -> dict[str, Any]:
        """Restore state to target_time, start a new generation, and apply must-not-undo rules (13.2)."""
        to_dt = parse_ts(target_time)
        with self._cond:
            kept_facts = [f for f in self._facts if f["recorded_at"] <= to_dt]
            self._gen += 1
            self._facts = []
            self._snapshot_cache = {}
            self._snapshot_cache_len = 0
            self._init_derived_from_base()

            for fact in kept_facts:
                if fact["kind"] == "host":
                    self._apply_host_internal(fact["act"], fact["recorded_at"], record=True)
                elif fact["kind"] == "press":
                    self._process_press_internal(
                        fact["device"],
                        fact["role"],
                        fact["body"],
                        fact["recorded_at"],
                        record=True,
                    )

            for cid in self._must_not_undo_deletions:
                self._deleted_children.add(cid)

            for dev in self._academy["devices"]:
                dev["state"] = "cut_off" if dev["device"] in self._must_not_undo_cut_offs else "waiting"

            active_all = next(
                (s for s in reversed(self._must_not_undo_stops) if s["level"] == "all" and s["active"]),
                None,
            )
            self._stop_state = copy.deepcopy(active_all) if active_all is not None else None

            self._cond.notify_all()
            return {
                "ok": True,
                "gen": self._gen,
                "generation": self._gen,
                "now": format_ts(self._current_now()),
                "stop": copy.deepcopy(self._stop_state),
            }

    def host(self, act: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Execute a host-only act directly (approve_device or typed confirmation word)."""
        errs = self._val(act, "#/$defs/host_act")
        if errs:
            return 400, {"ok": False, "path": errs[0]["path"], "code": errs[0]["code"]}
        with self._cond:
            res = self._apply_host_internal(act, self._current_now(), record=True)
            self._cond.notify_all()
            return res

    def _apply_host_internal(
        self, act: dict[str, Any], recorded_at: datetime, *, record: bool
    ) -> tuple[int, dict[str, Any]]:
        kind = act["kind"]
        if kind == "approve_device":
            dev_id = act["device"]
            dev = self._find_device(dev_id)
            if dev is None:
                return 404, {"ok": False, "code": "not_found"}
            if dev["state"] == "cut_off":
                return 403, {"ok": False, "code": "device_cut_off"}
            dev["state"] = "approved"
            dev["last_seen"] = format_ts(recorded_at)
            if record:
                self._facts.append({"kind": "host", "act": copy.deepcopy(act), "recorded_at": recorded_at})
            return 200, {"ok": True, "device": dev_id, "state": "approved"}
        if kind == "word":
            action = act["action"]
            target = act["target"]
            if action == "child_delete" and not self._deletion_open:
                return 403, {"ok": False, "result": "refused", "code": "not_open"}
            self._host_words.add((action, target))
            if record:
                self._facts.append({"kind": "host", "act": copy.deepcopy(act), "recorded_at": recorded_at})
            return 200, {"ok": True, "action": action, "target": target}
        return 400, {"ok": False, "code": "invalid_input"}

    def _find_device(self, device_id: str) -> dict[str, Any] | None:
        for dev in self._academy["devices"]:
            if dev["device"] == device_id:
                return dev
        return None

    def _person_for_role(self, role: str) -> dict[str, Any]:
        for p in self._academy["persons"]:
            if p["role"] == role:
                return p
        return self._academy["persons"][0]

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _effective_times(self, pressed_at: str, clock_off: int, received_at: datetime) -> datetime:
        """Clamp future device clocks (> received_at + 2min) to received_at, matching DB."""
        raw = true_moment(pressed_at, clock_off)
        return received_at if raw > received_at + timedelta(minutes=2) else raw

    def _next_effective_at(
        self,
        eff_at: datetime,
        *,
        date_str: str | None = None,
        child_id: str | None = None,
        run_id: str | None = None,
        whole_day_dates: set[str] | None = None,
    ) -> datetime:
        """Strictly increasing effective_at per (child, day) across all aspects/ways,
        and after the newest read row for whole-day operations (H36 Rule 1)."""
        max_eff = eff_at
        if whole_day_dates:
            for ch in self._day_changes:
                if ch["date"] in whole_day_dates:
                    cand = ch["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
            for ar in self._arrivals:
                if ar["date"] in whole_day_dates:
                    cand = ar["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
            for ov in self._run_day_overrides:
                if ov["date"] in whole_day_dates:
                    cand = ov["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
        if date_str is not None and child_id is not None:
            cid = self._resolve_alias(child_id)
            for ch in self._day_changes:
                if ch["date"] == date_str and self._resolve_alias(ch["child"]) == cid:
                    cand = ch["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
            for ar in self._arrivals:
                if ar["date"] == date_str and self._resolve_alias(ar["child"]) == cid:
                    cand = ar["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
        if date_str is not None and run_id is not None:
            for ov in self._run_day_overrides:
                if ov["date"] == date_str and ov["run"] == run_id and not ov.get("undone"):
                    cand = ov["at"] + timedelta(microseconds=1)
                    if cand > max_eff:
                        max_eff = cand
        return max_eff

    def _bump_day(self, date_str: str) -> int:
        v = self._day_versions.get(date_str, 0) + 1
        self._day_versions[date_str] = v
        return v

    def _resolve_alias(self, child_id: str) -> str:
        seen: set[str] = set()
        curr = child_id
        while curr in self._aliases and curr not in seen:
            seen.add(curr)
            curr = self._aliases[curr]
        return curr

    def _find_child(self, child_id: str) -> dict[str, Any] | None:
        cid = self._resolve_alias(child_id)
        for c in self._academy["children"]:
            if c["child"] == cid:
                return c
        return None

    def _find_guardian(self, person_id: str) -> dict[str, Any] | None:
        for g in self._academy["guardians"]:
            if g["person"] == person_id:
                return g
        return None

    def _find_link(self, child_id: str, person_id: str) -> dict[str, Any] | None:
        cid = self._resolve_alias(child_id)
        for cg in self._academy["child_guardians"]:
            if self._resolve_alias(cg["child"]) == cid and cg["person"] == person_id:
                return cg
        return None

    def _find_period(self, period_id: str) -> dict[str, Any] | None:
        for p in self._academy["periods"]:
            if p["period"] == period_id:
                return p
        return None

    def _snapshot_run_views_at(
        self, date_str: str, cutoff_ts: datetime, *, exclude_undone: bool = False
    ) -> dict[str, dict[str, Any]]:
        """Return the run lists as they stood at cutoff_ts."""
        return self._snapshot_at(date_str, cutoff_ts, exclude_undone=exclude_undone)[0]

    def _snapshot_at(
        self, date_str: str, cutoff_ts: datetime, *, exclude_undone: bool = False
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """Recompute run lists and periods as they stood at cutoff_ts by replaying facts pressed <= cutoff_ts."""
        if self._computing_snapshot:
            return {}, self._academy["periods"]
        if self._snapshot_cache_len != len(self._facts):
            self._snapshot_cache.clear()
            self._snapshot_cache_len = len(self._facts)

        # Issue/ack facts never affect computed run entries, van, leaves, or cancelled state.
        # Per DESIGN 4.4 points 7-8: only van_gone (exclude_undone=True) drops presses undone by now;
        # every other look back (cutoff/late, missed, ready) sees the list as it stood at cutoff_ts.
        skip_actions = ("list_handed", "list_given", "list_withdrawn", "driver_knows")
        press_min_eff: dict[str, datetime] = {}
        for _row in self._day_changes:
            _p = _row.get("press")
            if _p is not None and (_p not in press_min_eff or _row["at"] < press_min_eff[_p]):
                press_min_eff[_p] = _row["at"]
        for _row in self._arrivals:
            _p = _row.get("press")
            if _p is not None and (_p not in press_min_eff or _row["at"] < press_min_eff[_p]):
                press_min_eff[_p] = _row["at"]
        for _row in self._run_day_overrides:
            _p = _row.get("press")
            if _p is not None and (_p not in press_min_eff or _row["at"] < press_min_eff[_p]):
                press_min_eff[_p] = _row["at"]

        def _moment(f: dict[str, Any]) -> datetime:
            return press_min_eff.get(f["body"]["press"]) or true_moment(f["body"]["pressed_at"], f["body"]["clock_off"])

        # An opening or closing that was undone by cutoff_ts is played with its undo: the day ends
        # the same, and what was pressed between the two is accepted again.
        played_pairs: set[str] = set()
        if exclude_undone:
            by_press = {f["body"]["press"]: f for f in self._facts if f["kind"] == "press"}
            for f in by_press.values():
                target = by_press.get(f["body"]["input"].get("press")) if f["body"]["action"] == "undo" else None
                if (
                    target is not None
                    and target["body"]["action"] == "day_closed"
                    and target["body"]["press"] in self._undone_presses
                    and f["body"]["press"] not in self._undone_presses
                    and _moment(f) <= cutoff_ts
                ):
                    played_pairs.update((f["body"]["press"], target["body"]["press"]))

        included_idx: list[int] = []
        all_included = True
        for i, f in enumerate(self._facts):
            if f["kind"] == "host":
                included_idx.append(i)
            elif f["kind"] == "press":
                act = f["body"]["action"]
                if act in skip_actions:
                    continue
                pid_f = f["body"]["press"]
                if exclude_undone and pid_f not in played_pairs:
                    if pid_f in self._undone_presses:
                        all_included = False
                        continue
                    if act == "undo" and f["body"]["input"].get("press") in self._undone_presses:
                        all_included = False
                        continue
                rec_f = self._press_records.get(pid_f)
                if rec_f is not None:
                    f_res = rec_f["answer"].get("result")
                    if f_res in ("refused", "stale"):
                        continue
                f_ts = press_min_eff.get(pid_f) or true_moment(f["body"]["pressed_at"], f["body"]["clock_off"])
                if f_ts <= cutoff_ts:
                    included_idx.append(i)
                else:
                    all_included = False

        key = (date_str, exclude_undone, tuple(included_idx))
        cached = self._snapshot_cache.get(key)
        if cached is not None:
            return cached

        if all_included:
            snap = self._clone_for_snapshot()._compute_day_snapshot(date_str, cutoff_ts)
            periods_then = copy.deepcopy(self._academy["periods"])
        else:
            replay = Service.__new__(Service)
            replay.__dict__.update(self.__dict__)
            replay._computing_snapshot = True
            replay._base_academy_json = self._base_academy_json
            replay._gen = self._gen
            replay._facts = []
            replay._snapshot_cache = {}
            replay._snapshot_cache_len = 0
            replay._deletion_open = self._deletion_open
            replay._init_derived_from_base()
            for idx in included_idx:
                f = self._facts[idx]
                if f["kind"] == "host":
                    replay._apply_host_internal(f["act"], f["recorded_at"], record=False)
                else:
                    pid_f = f["body"]["press"]
                    rec_f = self._press_records.get(pid_f)
                    wrote = rec_f is not None and (
                        bool(rec_f["answer"].get("runs")) or bool((rec_f.get("meta") or {}).get("wrote"))
                    )
                    if rec_f is not None and rec_f["answer"].get("result") == "choose" and not wrote:
                        # Nothing of this press was written (a press for two children can write one and ask
                        # about the other). Restore the original open_choice rows without re-running conflict checks,
                        # so a skipped undone press never turns a recorded 'choose' into 'done'.
                        replay._press_records[pid_f] = rec_f
                        for ch_row in self._choices:
                            if ch_row.get("press") == pid_f:
                                ch_copy = copy.deepcopy(ch_row)
                                ch_copy["settled"] = False
                                replay._choices.append(ch_copy)
                        continue
                    prev_ign = getattr(replay, "_ignore_was", False)
                    replay._ignore_was = rec_f is not None and rec_f["answer"].get("result") == "done"
                    replay._clock_pinned = True
                    replay._now_dt = true_moment(f["body"]["pressed_at"], f["body"]["clock_off"])
                    try:
                        replay._process_press_internal(
                            f["device"], f["role"], f["body"], f["recorded_at"], record=False
                        )
                    finally:
                        replay._ignore_was = prev_ign
            snap = replay._compute_day_snapshot(date_str, cutoff_ts)
            periods_then = replay._academy["periods"]

        views = {
            r["run"]: {
                "run": r["run"],
                "van": r["van"],
                "way": r["way"],
                "leaves": r["leaves"],
                "ends": r["ends"],
                "cancelled": r["cancelled"],
                "entries": r["entries"],
            }
            for r in snap["runs"]
        }
        self._snapshot_cache[key] = (views, periods_then)
        return views, periods_then

    def _clone_for_snapshot(self) -> Service:
        """Return a shallow view over current state with snapshot recursion disabled."""
        clone = Service.__new__(Service)
        clone.__dict__.update(self.__dict__)
        clone._computing_snapshot = True
        return clone

    def _day_presses_for(self, date_str: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for pid, rec in self._press_records.items():
            if rec["answer"]["result"] != "done" or rec["action"] == "undo":
                continue
            meta = rec.get("meta") or {}
            inp = rec["input"]
            dates = meta.get("dates")
            p_date = meta.get("date") or inp.get("date") or to_kst_date(rec["pressed_at"])
            if dates is not None:
                if date_str not in dates:
                    continue
            elif p_date != date_str:
                continue
            children: list[str] = []
            if "children" in inp:
                children = [self._resolve_alias(c) for c in inp["children"]]
            elif "child" in inp:
                children = [self._resolve_alias(inp["child"])]
            undone = pid in self._undone_presses
            out.append(
                {
                    "press": pid,
                    "action": rec["action"],
                    "children": children,
                    "pressed_at": format_ts(rec["pressed_at"]),
                    "undone": undone,
                    "undo": bool(rec["answer"].get("undo")) and not undone,
                }
            )
        out.sort(key=lambda p: (p["pressed_at"], p["press"]))
        return out

    def _compute_day_snapshot(self, date_str: str, now_dt: datetime | None = None) -> dict[str, Any]:
        eff_now = now_dt if now_dt is not None else self._current_now()
        snap_fn = None if self._computing_snapshot else self._snapshot_run_views_at
        return compute_day(
            date_str=date_str,
            now_dt=eff_now,
            gen=self._gen,
            version=self._day_versions.get(date_str, 0),
            academy=self._academy,
            day_changes=self._day_changes,
            run_day_overrides=self._run_day_overrides,
            arrivals=self._arrivals,
            # A look back asks for the lists alone; what was told is judged by the caller.
            issues=[] if self._computing_snapshot else self._issues,
            choices=self._choices,
            weekday_states=self._weekday_states,
            usual_rides=self._academy["usual_rides"],
            usual_runs=self._academy["runs"],
            enrolments=self._academy["enrolments"],
            deleted_children=self._deleted_children,
            fresh_rides=self._fresh_rides,
            late_minutes=self._late_minutes,
            ready_minutes=self._ready_minutes,
            reference_today=to_kst_date(eff_now),
            arrivals_used=self._arrivals_used,
            aliases=self._aliases,
            alias_times=self._alias_times,
            day_presses=None if self._computing_snapshot else self._day_presses_for(date_str),
            snapshot_at_fn=snap_fn,
            periods_at_fn=(lambda dt: self._snapshot_at(date_str, dt)[1]) if snap_fn is not None else None,
            cutoff_ts=now_dt,
            closed_day_events=None if self._computing_snapshot else self._closed_day_events.get(date_str),
        )

    def _compute_usual_snapshot(self, period_id: str, weekday: str) -> dict[str, Any]:
        return compute_usual(
            period_id=period_id,
            weekday=weekday,
            academy=self._academy,
            usual_runs=self._academy["runs"],
            usual_rides=self._academy["usual_rides"],
            weekday_states=self._weekday_states,
            enrolments=self._academy["enrolments"],
            deleted_children=self._deleted_children,
            ref_date=to_kst_date(self._current_now()),
            aliases=self._aliases,
        )

    def _run_deltas(self, before_day: dict[str, Any] | None, after_day: dict[str, Any] | None) -> list[dict[str, Any]]:
        if self._computing_snapshot or before_day is None or after_day is None:
            return []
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

    def _validate_outgoing(self, status: int, ref: str | None, payload: Any) -> tuple[int, Any]:
        if ref is None:
            return status, payload
        target_ref = "#/$defs/error_answer" if status >= 400 else ref
        errs = self._val(payload, target_ref)
        if errs:
            return 500, {
                "error": "answer_schema",
                "path": errs[0]["path"],
                "code": errs[0]["code"],
            }
        return status, payload

    def _err(self, status: int, code: str) -> tuple[int, dict[str, Any]]:
        return status, {"contract": CONTRACT_VERSION, "code": code}

    def request(
        self,
        device: str | None,
        method: str,
        path: str,
        body: Any = None,
        role: str | None = None,
        *,
        contract: str | None = str(CONTRACT_VERSION),
    ) -> tuple[int, Any]:
        """Handle one API request against the contract, validating every outgoing answer."""
        if contract is not None and contract != str(CONTRACT_VERSION):
            return self._validate_outgoing(400, None, {"contract": CONTRACT_VERSION, "code": "version_mismatch"})
        if not device:
            return self._validate_outgoing(
                401, "#/$defs/error_answer", {"contract": CONTRACT_VERSION, "code": "unauthenticated"}
            )

        parsed = urllib.parse.urlsplit(path)
        base_path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        _, ans_ref = _schema_refs_for(method, base_path)

        if method == "GET" and base_path == "/api/changes":
            status, payload = self._handle_changes(device, query, role)
            return self._validate_outgoing(status, "#/$defs/changes_answer", payload)

        with self._cond:
            status, payload = self._dispatch(device, method, base_path, query, body, role)
            if method == "POST" and base_path == "/api/press" and status == 200:
                self._cond.notify_all()
            return self._validate_outgoing(status, ans_ref, payload)

    def _auth_device(
        self, device_id: str, role: str | None
    ) -> tuple[dict[str, Any] | None, str | None, tuple[int, dict[str, Any]] | None]:
        dev = self._find_device(device_id)
        if dev is None:
            return None, None, self._err(401, "unauthenticated")
        if dev["state"] == "cut_off":
            return None, None, self._err(403, "device_cut_off")
        if dev["state"] == "waiting":
            return None, None, self._err(403, "device_not_approved")
        if role is not None and role not in ("head", "keeper"):
            return None, None, self._err(403, "role_denied")
        eff_role = role if role is not None else "head"
        dev["last_seen"] = format_ts(self._current_now())
        return dev, eff_role, None

    def _handle_changes(
        self, device_id: str, query: dict[str, list[str]], role: str | None
    ) -> tuple[int, dict[str, Any]]:
        with self._cond:
            _, _, err = self._auth_device(device_id, role)
            if err is not None:
                return err
            date_vals = query.get("date")
            gen_vals = query.get("gen")
            after_vals = query.get("after")
            if not date_vals or not gen_vals or not after_vals:
                return self._err(400, "invalid_input")
            date_str = date_vals[0]
            try:
                req_gen = int(gen_vals[0])
                req_after = int(after_vals[0])
            except ValueError:
                return self._err(400, "invalid_input")
            if req_gen < 0 or req_after < 0:
                return self._err(400, "invalid_input")

            def _changed() -> bool:
                return self._gen != req_gen or self._day_versions.get(date_str, 0) > req_after

            if not _changed():
                deadline = time.monotonic() + self._long_poll_timeout
                while not self._closed and not _changed():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(timeout=remaining)

            cur_gen = self._gen
            cur_ver = self._day_versions.get(date_str, 0)
            if _changed():
                return 200, {
                    "contract": CONTRACT_VERSION,
                    "gen": cur_gen,
                    "date": date_str,
                    "after": req_after,
                    "version": cur_ver,
                    "changed": True,
                    "day": self._compute_day_snapshot(date_str),
                }
            return 200, {
                "contract": CONTRACT_VERSION,
                "gen": cur_gen,
                "date": date_str,
                "after": req_after,
                "version": cur_ver,
                "changed": False,
                "day": None,
            }

    def _dispatch(
        self,
        device_id: str,
        method: str,
        base_path: str,
        query: dict[str, list[str]],
        body: Any,
        role: str | None,
    ) -> tuple[int, Any]:
        if method == "POST" and base_path == "/api/press":
            dev = self._find_device(device_id)
            if dev is None:
                return self._err(401, "unauthenticated")
            if request_has_control_char(base_path, body):
                return self._err(400, "invalid_input")
            req_errs = self._val(body, "#/$defs/press")
            if req_errs:
                return self._err(400, "invalid_input")
            pid = body["press"]
            if dev["state"] == "cut_off":
                return 200, {"press": pid, "result": "refused", "code": "device_cut_off"}
            if dev["state"] == "waiting":
                return 200, {"press": pid, "result": "refused", "code": "device_not_approved"}
            if role is not None and role not in ("head", "keeper"):
                return 200, {"press": pid, "result": "refused", "code": "role_denied"}
            eff_role = role if role is not None else "head"
            dev["last_seen"] = format_ts(self._current_now())
            ans = self._process_press_internal(
                device_id, eff_role, body, self._current_now(), record=True
            )
            return 200, ans

        dev, eff_role, err = self._auth_device(device_id, role)
        if err is not None:
            return err
        assert dev is not None and eff_role is not None

        if method == "GET" and base_path == "/api/session":
            person = self._person_for_role(eff_role)
            return 200, {
                "contract": CONTRACT_VERSION,
                "person": {"person": person["person"], "label": person["label"]},
                "device": {"device": dev["device"], "kind": dev["kind"], "state": dev["state"]},
                "role": eff_role,
                "now": format_ts(self._current_now()),
                "generation": self._gen,
                "practice": self._practice,
                "late_minutes": self._late_minutes,
                "ready_minutes": self._ready_minutes,
                "stop": copy.deepcopy(self._stop_state),
            }

        if method == "GET" and base_path.startswith("/api/day/"):
            date_str = urllib.parse.unquote(base_path[len("/api/day/") :])
            if self._val(date_str, "#/$defs/day_date"):
                return self._err(400, "invalid_input")
            return 200, self._compute_day_snapshot(date_str)

        if method == "GET" and base_path.startswith("/api/usual/"):
            parts = base_path[len("/api/usual/") :].split("/")
            if len(parts) != 2:
                return self._err(404, "not_found")
            period_id = urllib.parse.unquote(parts[0])
            wd = urllib.parse.unquote(parts[1])
            if wd not in WEEKDAYS:
                return self._err(400, "invalid_input")
            if self._find_period(period_id) is None:
                return self._err(404, "not_found")
            return 200, self._compute_usual_snapshot(period_id, wd)

        if method == "GET" and base_path == "/api/periods":
            return 200, {
                "contract": CONTRACT_VERSION,
                "periods": copy.deepcopy(self._academy["periods"]),
            }

        if method == "GET" and base_path == "/api/devices":
            return 200, {
                "contract": CONTRACT_VERSION,
                "devices": copy.deepcopy(self._academy["devices"]),
            }

        if method == "GET" and base_path == "/api/enrolments":
            return 200, {
                "contract": CONTRACT_VERSION,
                "enrolments": copy.deepcopy(self._academy["enrolments"]),
            }

        if method == "GET" and base_path == "/api/keep":
            now_dt = self._current_now()
            today_str = to_kst_date(now_dt)
            return 200, compute_keep(
                today_date=today_str,
                now_dt=now_dt,
                gen=self._gen,
                academy=self._academy,
                day_fn=lambda d: self._compute_day_snapshot(d, now_dt),
                usual_fn=self._compute_usual_snapshot,
                deleted_children=self._deleted_children,
                late_minutes=self._late_minutes,
                ready_minutes=self._ready_minutes,
                aliases=self._aliases,
            )

        if method == "POST" and base_path == "/api/held":
            req_errs = self._val(body, "#/$defs/held_request")
            if req_errs:
                return self._err(400, "invalid_input")
            held_items = [
                {
                    "press": pid,
                    "state": "in_database" if pid in self._press_records else "unknown",
                }
                for pid in body["presses"]
            ]
            return 200, {"contract": CONTRACT_VERSION, "held": held_items}

        return self._err(404, "not_found")

    def _record_press_result(
        self,
        pid: str,
        canonical: dict[str, Any],
        ans: dict[str, Any],
        device_id: str,
        role: str,
        body: dict[str, Any],
        recorded_at: datetime,
        *,
        record: bool,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._press_records[pid] = {
            "canonical": canonical,
            "answer": copy.deepcopy(ans),
            "action": body["action"],
            "input": copy.deepcopy(body["input"]),
            "was": copy.deepcopy(body["was"]),
            "pressed_at": true_moment(body["pressed_at"], body["clock_off"]),
            "device": device_id,
            "role": role,
            "meta": meta or {},
        }
        if record:
            self._facts.append(
                {
                    "kind": "press",
                    "device": device_id,
                    "role": role,
                    "body": copy.deepcopy(body),
                    "recorded_at": recorded_at,
                }
            )
        return ans

    def _process_press_internal(
        self,
        device_id: str,
        role: str,
        body: dict[str, Any],
        recorded_at: datetime,
        *,
        record: bool,
    ) -> dict[str, Any]:
        pid = body["press"]
        action = body["action"]
        if not self._open_all_actions and action in SHUT_ACTIONS:
            return {"press": pid, "result": "refused", "code": "not_open"}
        if action == "child_delete" and not self._deletion_open:
            return {"press": pid, "result": "refused", "code": "not_open"}
        inp = body["input"]
        was = body["was"]
        online = body["line"]
        press_ts = self._effective_times(body["pressed_at"], body["clock_off"], recorded_at)
        canonical = _canonical_press_content(body)
        actor = self._person_for_role(role)["person"]

        existing = self._press_records.get(pid)
        if existing is not None:
            if _json_value_equal(existing["canonical"], canonical):
                return {"press": pid, "result": "already", "first": copy.deepcopy(existing["answer"])}
            self._press_conflicts.append(
                {"press": pid, "device": device_id, "recorded_at": format_ts(recorded_at)}
            )
            return {"press": pid, "result": "refused", "code": "press_conflict"}

        if (
            self._stop_state is not None
            and self._stop_state["active"]
            and self._stop_state["level"] == "all"
            and action not in ("go_on", "stop")
        ):
            return {"press": pid, "result": "later", "reason": self._stop_state["reason"]}

        if action in KEEPER_ONLY_ACTIONS and role != "keeper":
            return self._record_press_result(
                pid, canonical, {"press": pid, "result": "refused", "code": "role_denied"},
                device_id, role, body, recorded_at, record=record,
            )
        if action not in KEEPER_ONLY_ACTIONS and action not in HEAD_AND_KEEPER_ACTIONS and role != "head":
            return self._record_press_result(
                pid, canonical, {"press": pid, "result": "refused", "code": "role_denied"},
                device_id, role, body, recorded_at, record=record,
            )

        prev_dev, prev_line, prev_saw, prev_was = self._cur_device, self._cur_line, self._cur_saw, self._cur_was
        self._cur_device = device_id
        self._cur_line = online
        self._cur_saw = body["saw"]
        self._cur_was = was
        try:
            ans, meta = self._apply_action(
                pid=pid,
                action=action,
                inp=inp,
                was=was,
                online=online,
                press_ts=press_ts,
                recorded_at=recorded_at,
                actor=actor,
                saw=body["saw"],
            )
        finally:
            self._cur_device, self._cur_line, self._cur_saw, self._cur_was = prev_dev, prev_line, prev_saw, prev_was
        if ans["result"] == "later":
            return ans
        return self._record_press_result(
            pid, canonical, ans, device_id, role, body, recorded_at, record=record, meta=meta
        )

    def _writer_fields(self, date_str: str | None = None) -> dict[str, Any]:
        if self._cur_device is None:
            return {}
        out: dict[str, Any] = {
            "device": self._cur_device,
            "line": self._cur_line,
            "saw_gen": self._cur_saw.get("gen") if self._cur_saw else None,
            "saw_day": self._cur_saw.get("day") if self._cur_saw else None,
        }
        if date_str is not None:
            out["gen"] = self._gen
            out["write_day"] = date_str
            out["day_version"] = self._day_versions.get(date_str, 0) + 1
        return out

    def _meta_writer(self, target_date: str | None, day_version: int | None, at: datetime) -> dict[str, Any] | None:
        if self._cur_device is None:
            return None
        return {
            "device": self._cur_device,
            "line": self._cur_line,
            "saw_gen": self._cur_saw.get("gen") if self._cur_saw is not None else None,
            "saw_day": self._cur_saw.get("day") if self._cur_saw is not None else None,
            "at": at,
            "day": target_date,
            "day_version": day_version,
            "gen": self._gen,
            "seq": self._next_seq(),
        }

    def _child_states_for(self, date_str: str) -> dict[str, dict[str, Any]]:
        acad = self._academy
        period_obj = period_for_date(acad["periods"], date_str)
        pid_d = period_obj["period"] if period_obj is not None else None
        wd_d = weekday_of(date_str)
        now_dt = self._current_now()
        return resolve_child_day_states(
            date_str=date_str,
            period_id=pid_d,
            weekday=wd_d,
            now_dt=now_dt,
            cutoff_ts=None,
            children=acad["children"],
            deleted_children=self._deleted_children,
            usual_runs=acad["runs"],
            run_day_overrides=self._run_day_overrides,
            usual_rides=acad["usual_rides"],
            day_changes=self._day_changes,
            arrivals=self._arrivals,
            enrolments=acad["enrolments"],
            places_by_id={p["place"]: p for p in acad["places"]},
            guardians_by_id={g["person"]: g for g in acad["guardians"]},
            link_map=_guardian_link_map(acad["child_guardians"], self._aliases),
            fresh_rides=self._fresh_rides,
            reference_today=to_kst_date(now_dt),
            aliases=self._aliases,
        )

    def _other_wrote_field_after_saw(self, date_str: str, cid: str, way: str | None, field: str, online: bool) -> bool:
        if online:
            return False
        w = newest_field_writer(self._day_changes, self._arrivals, date_str, cid, way, field, self._aliases)
        return not same_queue_writer(w, self._cur_device, online, self._cur_saw) and other_writer_after_saw(w, self._cur_device, self._cur_saw, date_str)

    def _is_same_queue_day(self, date_str: str, cid: str, way: str | None, field: str, online: bool) -> bool:
        w = newest_field_writer(self._day_changes, self._arrivals, date_str, cid, way, field, self._aliases)
        return same_queue_writer(w, self._cur_device, online, self._cur_saw)

    def _is_closed_day(self, day_obj: dict[str, Any]) -> bool:
        cl = day_obj.get("closed")
        return cl is not None and cl.get("state") == "closed"

    def _stop_exists(self, stop_id: str | None) -> bool:
        if stop_id is None:
            return True
        return any(p["place"] == stop_id for p in self._academy["places"])

    def _apply_action(
        self,
        *,
        pid: str,
        action: str,
        inp: dict[str, Any],
        was: Any,
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
        actor: str,
        saw: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        prev_line, prev_saw, prev_was = self._cur_line, self._cur_saw, self._cur_was
        self._cur_line = online
        self._cur_saw = saw
        self._cur_was = was
        try:
            return self._apply_action_inner(
                pid=pid, action=action, inp=inp, was=was, online=online,
                press_ts=press_ts, recorded_at=recorded_at, actor=actor, saw=saw,
            )
        finally:
            self._cur_line, self._cur_saw, self._cur_was = prev_line, prev_saw, prev_was

    def _apply_action_inner(
        self,
        *,
        pid: str,
        action: str,
        inp: dict[str, Any],
        was: Any,
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
        actor: str,
        saw: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if action in ("child_absent", "child_back"):
            return self._act_presence(pid, action, inp, was, online, press_ts, recorded_at)
        if action == "ride_set":
            return self._act_ride_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "receiver_set":
            return self._act_receiver_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "stop_set":
            return self._act_stop_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "weekday_confirm":
            return self._act_weekday_confirm(pid, inp, press_ts)
        if action == "list_handed":
            return self._act_list_handed(pid, inp, online, press_ts, actor)
        if action == "list_given":
            return self._act_list_given(pid, inp, press_ts, actor)
        if action == "list_withdrawn":
            return self._act_list_withdrawn(pid, inp, online, press_ts)
        if action == "driver_knows":
            return self._act_driver_knows(pid, inp, press_ts, actor)
        if action == "run_set":
            return self._act_run_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "day_closed":
            return self._act_day_closed(pid, inp, was, online, press_ts, recorded_at)
        if action == "period_open":
            return self._act_period_open(pid, inp)
        if action == "period_close":
            return self._act_period_close(pid, inp)
        if action == "period_again":
            return self._act_period_again(pid, inp)
        if action == "child_new":
            return self._act_child_new(pid, inp, recorded_at)
        if action == "child_tell":
            return self._act_child_tell(pid, inp, was, online, recorded_at)
        if action == "person_new":
            return self._act_person_new(pid, inp, recorded_at)
        if action == "person_set":
            return self._act_person_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "place_new":
            return self._act_place_new(pid, inp, recorded_at)
        if action == "short_name_set":
            return self._act_short_name_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "same_child":
            return self._act_same_child(pid, inp, recorded_at)
        if action == "enrolment_set":
            return self._act_enrolment_set(pid, inp, was, online, press_ts, recorded_at)
        if action == "enrolment_end":
            return self._act_enrolment_end(pid, inp, was, online, press_ts, recorded_at)
        if action == "came":
            return self._act_came(pid, inp, press_ts)
        if action == "came_undo":
            return self._act_came_undo(pid, inp, press_ts)
        if action == "undo":
            return self._act_undo(pid, inp, online, press_ts)
        if action == "choice_set":
            return self._act_choice_set(pid, inp, online, press_ts, recorded_at, actor, saw)

        if action == "stop":
            self._stop_state = {
                "active": True,
                "level": inp["level"],
                "reason": inp["reason"],
                "since": format_ts(recorded_at),
                "by": actor,
            }
            self._must_not_undo_stops.append(copy.deepcopy(self._stop_state))
            return self._simple_done(pid, "today", to_kst_date(recorded_at), undo=False), {}

        if action == "go_on":
            lvl = inp["level"]
            if self._stop_state is not None and (lvl == "all" or self._stop_state["level"] == lvl):
                self._stop_state = None
            for s in self._must_not_undo_stops:
                if lvl == "all" or s["level"] == lvl:
                    s["active"] = False
            return self._simple_done(pid, "today", to_kst_date(recorded_at), undo=False), {}

        if action == "device_ok":
            dev = self._find_device(inp["device"])
            if dev is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            self._must_not_undo_cut_offs.discard(dev["device"])
            dev["state"] = "approved"
            return self._simple_done(pid, "today", to_kst_date(recorded_at), undo=False), {}

        if action == "device_off":
            dev = self._find_device(inp["device"])
            if dev is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            dev["state"] = "cut_off"
            self._must_not_undo_cut_offs.add(dev["device"])
            return self._simple_done(pid, "today", to_kst_date(recorded_at), undo=False), {}

        if action == "child_delete":
            cid = self._resolve_alias(inp["child"])
            if ("child_delete", cid) not in self._host_words:
                return {"press": pid, "result": "refused", "code": "host_word_required"}, {}
            if self._find_child(cid) is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            self._host_words.discard(("child_delete", cid))
            self._deleted_children.add(cid)
            self._must_not_undo_deletions[cid] = recorded_at
            self._bump_day(to_kst_date(recorded_at))
            return self._simple_done(pid, "from_date", to_kst_date(recorded_at), undo=False), {}

        return {"press": pid, "result": "refused", "code": "invalid_input"}, {}

    def _simple_done(
        self, pid: str, scope: str, date_str: str, *, undo: bool = False, created: str | None = None
    ) -> dict[str, Any]:
        ans: dict[str, Any] = {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": self._day_versions.get(date_str, 0),
            "runs": [],
            "undo": undo,
        }
        if created is not None:
            ans["created"] = created
        return ans

    def _act_presence(
        self,
        pid: str,
        action: str,
        inp: dict[str, Any],
        was: Any,
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        date_str = inp["date"]
        if cid in self._deleted_children:
            return {"press": pid, "result": "gone", "child": cid, "day": self._day_versions.get(date_str, 0)}, {}
        if self._find_child(cid) is None:
            if online:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            return {"press": pid, "result": "gone", "child": cid, "day": self._day_versions.get(date_str, 0)}, {}

        before_day = self._compute_day_snapshot(date_str)
        if online and self._is_closed_day(before_day):
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        cur_presence_pressed = self._current_pressed_presence(cid, date_str)
        new_val = "absent" if action == "child_absent" else "back"
        target_state = "absent" if action == "child_absent" else "none"

        if not self._ignore_was and cur_presence_pressed == was and cur_presence_pressed != target_state and self._other_wrote_field_after_saw(date_str, cid, None, "presence", online):
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if not self._ignore_was and cur_presence_pressed != was and cur_presence_pressed != target_state and not self._is_same_queue_day(date_str, cid, None, "presence", online):
            self._choices.append(
                {
                    "press": pid,
                    "orig_press_id": pid,
                    "date": date_str,
                    "child": cid,
                    "way": None,
                    "aspect": "presence",
                    "scope": "today",
                    "weekday": None,
                    "mine": target_state,
                    "current": cur_presence_pressed,
                    "since": format_ts(recorded_at),
                    "settled": False,
                }
            )
            day_ver = self._bump_day(date_str)
            return {
                "press": pid,
                "result": "choose",
                "day": day_ver,
                "conflicts": [
                    {
                        "child": cid,
                        "way": None,
                        "aspect": "presence",
                        "mine": target_state,
                        "current": cur_presence_pressed,
                    }
                ],
                "kept": "driver_last_told",
                "runs": [],
            }, {"date": date_str, "child": cid, "aspect": "presence"}

        self._day_changes.append(
            {
                "seq": self._next_seq(),
                "press": pid,
                "date": date_str,
                "child": cid,
                "aspect": "presence",
                "value": new_val,
                "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                "who_said": inp.get("who_said"),
                **self._writer_fields(date_str),
            }
        )
        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, {"date": date_str, "child": cid, "aspect": "presence", "prev_value": cur_presence_pressed}

    def _current_pressed_presence(self, child_id: str, date_str: str) -> str:
        """Return 'absent', 'came', or 'none' (matches was_presence enum)."""
        cid = self._resolve_alias(child_id)
        c_arrivals = [
            ar for ar in self._arrivals if ar["date"] == date_str and self._resolve_alias(ar["child"]) == cid
        ]
        c_arrivals.sort(key=lambda a: (a["at"], a["seq"]))
        undone = {a["arrival_press"] for a in c_arrivals if a["kind"] == "came_undo"}
        active_came = [a for a in c_arrivals if a["kind"] == "came" and a["press"] not in undone]

        c_pres = [
            ch
            for ch in self._day_changes
            if ch["date"] == date_str
            and self._resolve_alias(ch["child"]) == cid
            and ch["aspect"] == "presence"
        ]
        c_pres.sort(key=lambda c: (c["at"], c["seq"]))
        latest_pres = c_pres[-1] if c_pres else None

        if active_came and (latest_pres is None or active_came[-1]["at"] >= latest_pres["at"]):
            return "came"
        if latest_pres is not None:
            return "absent" if latest_pres["value"] == "absent" else "none"
        return "none"

    def _act_ride_set(
        self,
        pid: str,
        inp: dict[str, Any],
        was: list[dict[str, Any]],
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        date_str = inp["date"]
        way = inp["way"]
        mode = inp["mode"]
        run_id = inp.get("run")
        scope = inp["scope"]
        aspect = "way_in" if way == "in" else "way_home"

        before_day = self._compute_day_snapshot(date_str)
        if online and scope == "today" and self._is_closed_day(before_day):
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        if online and "stop" in inp and not self._stop_exists(inp.get("stop")):
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        # Refuse online only after the run is over (a gone run accepts with warning van_gone).
        if scope == "today" and mode == "run" and run_id is not None:
            target_run = next((r for r in before_day["runs"] if r["run"] == run_id), None)
            if target_run is None or target_run.get("way") != way or (online and target_run.get("cancelled")):
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            if online and target_run["phase"] == "over":
                return {"press": pid, "result": "refused", "code": "run_over"}, {}

        period_from_date: dict[str, Any] | None = None
        if scope == "from_date":
            period_from_date = period_for_date(self._academy["periods"], date_str)
            if period_from_date is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            pid_check = period_from_date["period"]
            if mode == "run" and run_id is not None:
                for wd in inp["weekdays"]:
                    if not any(
                        r["period"] == pid_check
                        and r["weekday"] == wd
                        and r["run"] == run_id
                        and r["way"] == way
                        and in_date_range(date_str, r.get("from", "0001-01-01"), r.get("to"))
                        for r in self._academy["runs"]
                    ):
                        return {"press": pid, "result": "refused", "code": "not_found"}, {}

        was_by_child = {w["child"]: w for w in was}
        conflicts: list[dict[str, Any]] = []
        applied_children: list[str] = []
        pending_day_changes: list[dict[str, Any]] = []
        pending_choices: list[dict[str, Any]] = []
        touched_usual: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        gone_child: str | None = None
        cstates_rs = self._child_states_for(date_str) if (scope == "today" and not self._ignore_was) else {}

        for raw_cid in inp["children"]:
            cid = self._resolve_alias(raw_cid)
            if cid in self._deleted_children or self._find_child(cid) is None:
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

                if not self._ignore_was and w_entry is not None:
                    w_ride = {"mode": w_entry["mode"], "run": w_entry["run"]}
                    c_st = cstates_rs.get(cid)
                    w_state = c_st["way_home" if way == "home" else "way_in"] if c_st is not None else None
                    cur_stop_rs = w_state["stop"] if w_state is not None else None
                    cur_rec_rs = _receiver_to_input(w_state["receive"]) if w_state is not None else {"kind": "not_known"}
                    cur_at_rs = w_state.get("at") if w_state is not None else None
                    if not _json_value_equal(cur_ride, new_ride) and _json_value_equal(cur_ride, w_ride) and self._other_wrote_field_after_saw(date_str, cid, way, "ride", online):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    if "stop" in inp and cur_stop_rs != inp["stop"] and cur_stop_rs == w_entry.get("stop") and self._other_wrote_field_after_saw(date_str, cid, way, "stop", online):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    if "receive" in inp and not _receiver_eq(cur_rec_rs, inp["receive"]) and _receiver_eq(cur_rec_rs, w_entry.get("receive")) and self._other_wrote_field_after_saw(date_str, cid, way, "receive", online):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    if "at" in inp and cur_at_rs != inp["at"] and cur_at_rs == w_entry.get("at") and self._other_wrote_field_after_saw(date_str, cid, way, "at", online):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    has_conflict = (
                        not _json_value_equal(cur_ride, w_ride)
                        and not _json_value_equal(cur_ride, new_ride)
                        and not self._is_same_queue_day(date_str, cid, way, "ride", online)
                    )
                    if not has_conflict and "stop" in inp:
                        if cur_stop_rs != w_entry.get("stop") and cur_stop_rs != inp["stop"] and not self._is_same_queue_day(date_str, cid, way, "stop", online):
                            has_conflict = True
                    if not has_conflict and "receive" in inp:
                        if not _receiver_eq(cur_rec_rs, w_entry.get("receive")) and not _receiver_eq(cur_rec_rs, inp["receive"]) and not self._is_same_queue_day(date_str, cid, way, "receive", online):
                            has_conflict = True
                    if not has_conflict and "at" in inp:
                        if cur_at_rs != w_entry.get("at") and cur_at_rs != inp["at"] and not self._is_same_queue_day(date_str, cid, way, "at", online):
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
                        pending_choices.append(
                            {
                                "seq": self._next_seq(),
                                "press": pid,
                                "orig_press_id": pid,
                                "date": date_str,
                                "child": cid,
                                "way": way,
                                "aspect": aspect,
                                "scope": "today",
                                "weekday": None,
                                "mine": mine_c,
                                "current": cur_c,
                                "since": format_ts(recorded_at),
                                "settled": False,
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

                pending_day_changes.append(
                    {
                        "seq": self._next_seq(),
                        "press": pid,
                        "date": date_str,
                        "child": cid,
                        "aspect": aspect,
                        "value": val_obj,
                        "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                        "who_said": inp.get("who_said"),
                        **self._writer_fields(date_str),
                    }
                )
                applied_children.append(cid)
            else:
                assert period_from_date is not None
                pid_p = period_from_date["period"]
                for wd in inp["weekdays"]:
                    def _match_r(r: dict[str, Any], _p: str = pid_p, _c: str = cid, _w: str = wd, _way: str = way) -> bool:
                        return (
                            r["period"] == _p
                            and self._resolve_alias(r["child"]) == _c
                            and r["weekday"] == _w
                            and r["way"] == _way
                        )
                    key = (pid_p, cid, wd, way)
                    if key not in touched_usual:
                        touched_usual[key] = {
                            "prev": copy.deepcopy([r for r in self._academy["usual_rides"] if _match_r(r)]),
                            "after": [],
                        }
                    existing_ride = standing_usual_ride(
                        [r for r in self._academy["usual_rides"] if _match_r(r)], cid, date_str
                    )
                    # H34 Finding 3: for from_date, `was` is the usual value she saw for (child, way, weekday).
                    cur_usual_ride = (
                        {"mode": existing_ride["mode"], "run": existing_ride["run"]}
                        if existing_ride is not None
                        else {"mode": "none", "run": None}
                    )
                    cur_usual_stop_r = existing_ride["stop"] if existing_ride is not None else None
                    cur_usual_rec_r = _receiver_to_input(existing_ride["receive"]) if existing_ride is not None else {"kind": "not_known"}
                    cur_usual_at_r = existing_ride.get("at") if existing_ride is not None else None
                    if not self._ignore_was and w_entry is not None:
                        w_ride = {"mode": w_entry["mode"], "run": w_entry["run"]}
                        has_u_conflict = (
                            not _json_value_equal(cur_usual_ride, w_ride)
                            and not _json_value_equal(cur_usual_ride, new_ride)
                            and not same_queue_writer(usual_ride_field_writer(existing_ride, "ride"), self._cur_device, online, self._cur_saw)
                        )
                        if not has_u_conflict and "stop" in inp:
                            if cur_usual_stop_r != w_entry.get("stop") and cur_usual_stop_r != inp["stop"] and not same_queue_writer(usual_ride_field_writer(existing_ride, "stop"), self._cur_device, online, self._cur_saw):
                                has_u_conflict = True
                        if not has_u_conflict and "receive" in inp:
                            if not _receiver_eq(cur_usual_rec_r, w_entry.get("receive")) and not _receiver_eq(cur_usual_rec_r, inp["receive"]) and not same_queue_writer(usual_ride_field_writer(existing_ride, "receive"), self._cur_device, online, self._cur_saw):
                                has_u_conflict = True
                        if not has_u_conflict and "at" in inp:
                            if cur_usual_at_r != w_entry.get("at") and cur_usual_at_r != inp["at"] and not same_queue_writer(usual_ride_field_writer(existing_ride, "at"), self._cur_device, online, self._cur_saw):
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
                            self._choices.append(
                                {
                                    "seq": self._next_seq(),
                                    "press": pid,
                                    "orig_press_id": pid,
                                    "date": date_str,
                                    "child": cid,
                                    "way": way,
                                    "aspect": aspect,
                                    "scope": "from_date",
                                    "weekday": wd,
                                    "mine": mine_uc,
                                    "current": cur_uc,
                                    "since": format_ts(recorded_at),
                                    "settled": False,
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
                        rec_in = inp["receive"]
                        if rec_in["kind"] == "call":
                            g = self._find_guardian(rec_in["who"])
                            lk = self._find_link(cid, rec_in["who"])
                            new_rec = {
                                "kind": "call",
                                "who": {
                                    "id": rec_in["who"],
                                    "label": g["label"] if g else None,
                                    "relation": lk["relation"] if lk else "other",
                                },
                                "source": "manual",
                            }
                        else:
                            new_rec = {"kind": rec_in["kind"], "source": "manual"}
                    else:
                        new_rec = (
                            copy.deepcopy(existing_ride["receive"])
                            if existing_ride
                            else {"kind": "not_known", "source": "none"}
                        )
                    new_row: dict[str, Any] = {
                        "period": pid_p,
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
                        "press_id": pid,
                        "press_action": "ride_set",
                        "press_input": {k: None for k in ("stop", "receive", "at") if k in inp},
                        **self._writer_fields(),
                    }
                    if "at" in inp:
                        new_row["at"] = inp["at"]
                    elif existing_ride and "at" in existing_ride:
                        new_row["at"] = existing_ride["at"]
                    self._academy["usual_rides"] = _split_dated_rows(
                        self._academy["usual_rides"],
                        _match_r,
                        date_str,
                        new_row,
                    )
                    touched_usual[key]["after"] = copy.deepcopy(
                        [r for r in self._academy["usual_rides"] if _match_r(r)]
                    )
                applied_children.append(cid)

        if gone_child is not None and not applied_children and not conflicts:
            return {
                "press": pid,
                "result": "gone",
                "child": gone_child,
                "day": self._day_versions.get(date_str, 0),
            }, {}

        if pending_day_changes:
            self._day_changes.extend(pending_day_changes)
        if pending_choices:
            self._choices.extend(pending_choices)
        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        deltas = self._run_deltas(before_day, after_day)

        if conflicts:
            return {
                "press": pid,
                "result": "choose",
                "day": day_ver,
                "conflicts": conflicts,
                "kept": "driver_last_told",
                "runs": deltas,
            }, {
                "date": date_str,
                "children": applied_children,
                "aspect": aspect,
                "scope": scope,
                "wrote": bool(pending_day_changes) or any(v["after"] for v in touched_usual.values()),
            }

        meta_out: dict[str, Any] = {"date": date_str, "children": applied_children, "aspect": aspect, "scope": scope}
        if scope == "from_date":
            meta_out["usual_edits"] = [
                {"key": list(k), "prev": v["prev"], "after": v["after"]}
                for k, v in touched_usual.items()
            ]
        return {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": day_ver,
            "runs": deltas,
            "undo": True,
        }, meta_out

    def _act_receiver_set(
        self,
        pid: str,
        inp: dict[str, Any],
        was: dict[str, Any],
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        date_str = inp["date"]
        way = inp["way"]
        scope = inp["scope"]
        new_rec = inp["receive"]
        if cid in self._deleted_children or self._find_child(cid) is None:
            return {"press": pid, "result": "gone", "child": cid, "day": self._day_versions.get(date_str, 0)}, {}

        touched_usual: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        before_day = self._compute_day_snapshot(date_str)
        if scope == "today":
            if online and self._is_closed_day(before_day):
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            if not self._ignore_was:
                cstates_rv = self._child_states_for(date_str)
                c_st_rv = cstates_rv.get(cid)
                w_st_rv = c_st_rv["way_home" if way == "home" else "way_in"] if c_st_rv is not None else None
                cur_rec_in = _receiver_to_input(w_st_rv["receive"]) if w_st_rv is not None else {"kind": "not_known"}
            else:
                cur_rec_in = {"kind": "not_known"}
            if not self._ignore_was and _receiver_eq(cur_rec_in, was) and not _receiver_eq(cur_rec_in, new_rec) and self._other_wrote_field_after_saw(date_str, cid, way, "receive", online):
                return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            if (
                not self._ignore_was
                and not _receiver_eq(cur_rec_in, was)
                and not _receiver_eq(cur_rec_in, new_rec)
                and not self._is_same_queue_day(date_str, cid, way, "receive", online)
            ):
                self._choices.append(
                    {
                        "press": pid,
                        "orig_press_id": pid,
                        "date": date_str,
                        "child": cid,
                        "way": way,
                        "aspect": "receiver",
                        "scope": "today",
                        "weekday": None,
                        "mine": copy.deepcopy(new_rec),
                        "current": copy.deepcopy(cur_rec_in),
                        "since": format_ts(recorded_at),
                        "settled": False,
                    }
                )
                day_ver = self._bump_day(date_str)
                return {
                    "press": pid,
                    "result": "choose",
                    "day": day_ver,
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
                }, {"date": date_str, "child": cid, "aspect": "receiver"}

            self._day_changes.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "way": way,
                    "aspect": "receiver",
                    "value": copy.deepcopy(new_rec),
                    "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                    "who_said": inp.get("who_said"),
                    **self._writer_fields(date_str),
                }
            )
        else:
            period = period_for_date(self._academy["periods"], date_str)
            if period is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            pid_p = period["period"]
            wds = inp.get("weekdays") or [weekday_of(date_str)]
            for wd in wds:
                if not any(
                    r["period"] == pid_p
                    and self._resolve_alias(r["child"]) == cid
                    and r["weekday"] == wd
                    and r["way"] == way
                    and in_date_range(date_str, r["from"], r["to"])
                    for r in self._academy["usual_rides"]
                ):
                    return {"press": pid, "result": "refused", "code": "not_found"}, {}
            g = self._find_guardian(new_rec["who"]) if new_rec["kind"] == "call" else None
            lk = self._find_link(cid, new_rec["who"]) if new_rec["kind"] == "call" else None
            expanded = (
                {
                    "kind": "call",
                    "who": {
                        "id": new_rec["who"],
                        "label": g["label"] if g else None,
                        "relation": lk["relation"] if lk else "other",
                    },
                    "source": "manual",
                }
                if new_rec["kind"] == "call"
                else {"kind": new_rec["kind"], "source": "manual"}
            )
            conflicts_rv: list[dict[str, Any]] = []
            for wd in wds:
                def _match_rv(r: dict[str, Any], _p: str = pid_p, _c: str = cid, _w: str = wd, _way: str = way) -> bool:
                    return (
                        r["period"] == _p
                        and self._resolve_alias(r["child"]) == _c
                        and r["weekday"] == _w
                        and r["way"] == _way
                    )
                key = (pid_p, cid, wd, way)
                if key not in touched_usual:
                    touched_usual[key] = {
                        "prev": copy.deepcopy([r for r in self._academy["usual_rides"] if _match_rv(r)]),
                        "after": [],
                    }
                existing_ride = standing_usual_ride(
                    [r for r in self._academy["usual_rides"] if _match_rv(r)], cid, date_str
                )
                # H34 Finding 3: for from_date, `was` is the usual value she saw for (child, way, weekday).
                cur_usual_rec = _receiver_to_input(existing_ride["receive"]) if existing_ride is not None else {"kind": "not_known"}
                if (
                    not self._ignore_was
                    and not _receiver_eq(cur_usual_rec, was)
                    and not _receiver_eq(cur_usual_rec, new_rec)
                    and not same_queue_writer(usual_ride_field_writer(existing_ride, "receive"), self._cur_device, online, self._cur_saw)
                ):
                    self._choices.append(
                        {
                            "seq": self._next_seq(),
                            "press": pid,
                            "orig_press_id": pid,
                            "date": date_str,
                            "child": cid,
                            "way": way,
                            "aspect": "receiver",
                            "scope": "from_date",
                            "weekday": wd,
                            "mine": copy.deepcopy(new_rec),
                            "current": copy.deepcopy(cur_usual_rec),
                            "since": format_ts(recorded_at),
                            "settled": False,
                        }
                    )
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
                    continue
                if existing_ride is not None:
                    updated = copy.deepcopy(existing_ride)
                    updated["receive"] = copy.deepcopy(expanded)
                    updated["source"] = "manual"
                    updated["press_id"] = pid
                    updated["press_action"] = "receiver_set"
                    updated["press_input"] = {}
                    updated.update(self._writer_fields())
                    self._academy["usual_rides"] = _split_dated_rows(
                        self._academy["usual_rides"],
                        _match_rv,
                        date_str,
                        updated,
                    )
                touched_usual[key]["after"] = copy.deepcopy(
                    [r for r in self._academy["usual_rides"] if _match_rv(r)]
                )
            if conflicts_rv:
                day_ver = self._bump_day(date_str)
                after_day = self._compute_day_snapshot(date_str)
                return {
                    "press": pid,
                    "result": "choose",
                    "day": day_ver,
                    "conflicts": conflicts_rv,
                    "kept": "driver_last_told",
                    "runs": self._run_deltas(before_day, after_day),
                }, {
                    "date": date_str,
                    "child": cid,
                    "aspect": "receiver",
                    "scope": scope,
                    "wrote": any(v["after"] for v in touched_usual.values()),
                }

        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        rv_meta: dict[str, Any] = {"date": date_str, "child": cid, "aspect": "receiver", "scope": scope}
        if scope == "from_date":
            rv_meta["usual_edits"] = [
                {"key": list(k), "prev": v["prev"], "after": v["after"]}
                for k, v in touched_usual.items()
            ]
        return {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, rv_meta

    def _act_stop_set(
        self,
        pid: str,
        inp: dict[str, Any],
        was: str | None,
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        date_str = inp["date"]
        way = inp["way"]
        scope = inp["scope"]
        new_stop = inp["stop"]
        if cid in self._deleted_children or self._find_child(cid) is None:
            return {"press": pid, "result": "gone", "child": cid, "day": self._day_versions.get(date_str, 0)}, {}

        touched_usual: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        before_day = self._compute_day_snapshot(date_str)
        if online and not self._stop_exists(new_stop):
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        if scope == "today":
            if online and self._is_closed_day(before_day):
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            if not self._ignore_was:
                cstates_st = self._child_states_for(date_str)
                c_st_st = cstates_st.get(cid)
                w_st_st = c_st_st["way_home" if way == "home" else "way_in"] if c_st_st is not None else None
                cur_stop = w_st_st["stop"] if w_st_st is not None else None
            else:
                cur_stop = None
            if not self._ignore_was and cur_stop == was and cur_stop != new_stop and self._other_wrote_field_after_saw(date_str, cid, way, "stop", online):
                return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            if (
                not self._ignore_was
                and cur_stop != was
                and cur_stop != new_stop
                and not self._is_same_queue_day(date_str, cid, way, "stop", online)
            ):
                self._choices.append(
                    {
                        "press": pid,
                        "orig_press_id": pid,
                        "date": date_str,
                        "child": cid,
                        "way": way,
                        "aspect": "stop",
                        "scope": "today",
                        "weekday": None,
                        "mine": new_stop,
                        "current": cur_stop,
                        "since": format_ts(recorded_at),
                        "settled": False,
                    }
                )
                day_ver = self._bump_day(date_str)
                return {
                    "press": pid,
                    "result": "choose",
                    "day": day_ver,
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
                }, {"date": date_str, "child": cid, "aspect": "stop"}

            self._day_changes.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "way": way,
                    "aspect": "stop",
                    "value": new_stop,
                    "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                    "who_said": inp.get("who_said"),
                    **self._writer_fields(date_str),
                }
            )
        else:
            period = period_for_date(self._academy["periods"], date_str)
            if period is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            pid_p = period["period"]
            wds = inp.get("weekdays") or [weekday_of(date_str)]
            for wd in wds:
                if not any(
                    r["period"] == pid_p
                    and self._resolve_alias(r["child"]) == cid
                    and r["weekday"] == wd
                    and r["way"] == way
                    and in_date_range(date_str, r["from"], r["to"])
                    for r in self._academy["usual_rides"]
                ):
                    return {"press": pid, "result": "refused", "code": "not_found"}, {}
            conflicts_st: list[dict[str, Any]] = []
            for wd in wds:
                def _match_st(r: dict[str, Any], _p: str = pid_p, _c: str = cid, _w: str = wd, _way: str = way) -> bool:
                    return (
                        r["period"] == _p
                        and self._resolve_alias(r["child"]) == _c
                        and r["weekday"] == _w
                        and r["way"] == _way
                    )
                key = (pid_p, cid, wd, way)
                if key not in touched_usual:
                    touched_usual[key] = {
                        "prev": copy.deepcopy([r for r in self._academy["usual_rides"] if _match_st(r)]),
                        "after": [],
                    }
                existing_ride = standing_usual_ride(
                    [r for r in self._academy["usual_rides"] if _match_st(r)], cid, date_str
                )
                # H34 Finding 3: for from_date, `was` is the usual value she saw for (child, way, weekday).
                cur_usual_stop = existing_ride["stop"] if existing_ride is not None else None
                if (
                    not self._ignore_was
                    and cur_usual_stop != was
                    and cur_usual_stop != new_stop
                    and not same_queue_writer(usual_ride_field_writer(existing_ride, "stop"), self._cur_device, online, self._cur_saw)
                ):
                    self._choices.append(
                        {
                            "seq": self._next_seq(),
                            "press": pid,
                            "orig_press_id": pid,
                            "date": date_str,
                            "child": cid,
                            "way": way,
                            "aspect": "stop",
                            "scope": "from_date",
                            "weekday": wd,
                            "mine": new_stop,
                            "current": cur_usual_stop,
                            "since": format_ts(recorded_at),
                            "settled": False,
                        }
                    )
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
                    continue
                if existing_ride is not None:
                    updated = copy.deepcopy(existing_ride)
                    updated["stop"] = new_stop
                    updated["source"] = "manual"
                    updated["press_id"] = pid
                    updated["press_action"] = "stop_set"
                    updated["press_input"] = {}
                    updated.update(self._writer_fields())
                    self._academy["usual_rides"] = _split_dated_rows(
                        self._academy["usual_rides"],
                        _match_st,
                        date_str,
                        updated,
                    )
                touched_usual[key]["after"] = copy.deepcopy(
                    [r for r in self._academy["usual_rides"] if _match_st(r)]
                )
            if conflicts_st:
                day_ver = self._bump_day(date_str)
                after_day = self._compute_day_snapshot(date_str)
                return {
                    "press": pid,
                    "result": "choose",
                    "day": day_ver,
                    "conflicts": conflicts_st,
                    "kept": "driver_last_told",
                    "runs": self._run_deltas(before_day, after_day),
                }, {
                    "date": date_str,
                    "child": cid,
                    "aspect": "stop",
                    "scope": scope,
                    "wrote": any(v["after"] for v in touched_usual.values()),
                }

        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        st_meta: dict[str, Any] = {"date": date_str, "child": cid, "aspect": "stop", "scope": scope}
        if scope == "from_date":
            st_meta["usual_edits"] = [
                {"key": list(k), "prev": v["prev"], "after": v["after"]}
                for k, v in touched_usual.items()
            ]
        return {
            "press": pid,
            "result": "done",
            "scope": scope,
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, st_meta

    def _act_weekday_confirm(
        self, pid: str, inp: dict[str, Any], press_ts: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        period_id = inp["period"]
        weekday = inp["weekday"]
        ways = inp["ways"]
        first_day = inp["first_day"]
        moves = inp["moves"]
        is_preview = inp["preview"]

        if self._find_period(period_id) is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}

        preview = compute_confirm_preview(
            period_id=period_id,
            weekday=weekday,
            ways=ways,
            first_day=first_day,
            moves=moves,
            academy=self._academy,
            usual_rides=self._academy["usual_rides"],
            usual_runs=self._academy["runs"],
            day_changes=self._day_changes,
            arrivals=self._arrivals,
            run_day_overrides=self._run_day_overrides,
            enrolments=self._academy["enrolments"],
            deleted_children=self._deleted_children,
            now_dt=self._next_effective_at(press_ts, whole_day_dates={first_day} | {ch["date"] for ch in self._day_changes if weekday_of(ch["date"]) == weekday and ch["date"] <= first_day}),
            aliases=self._aliases,
        )

        if is_preview:
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": self._day_versions.get(first_day, 0),
                "runs": [],
                "undo": False,
                "preview": preview,
            }, {}

        if inp["digest"] != preview["digest"]:
            day_snap = self._compute_day_snapshot(first_day)
            return {
                "press": pid,
                "result": "stale",
                "reason": "digest_changed",
                "gen": self._gen,
                "day": self._day_versions.get(first_day, 0),
                "preview": preview,
                "runs": day_snap["runs"],
            }, {}

        move_map = {(self._resolve_alias(m["child"]), m["way"]): m["to"] for m in moves}
        before_day = self._compute_day_snapshot(first_day)
        for m in moves:
            if m["to"] == "leave_out":
                cid = self._resolve_alias(m["child"])
                way = m["way"]
                self._academy["usual_rides"] = _split_dated_rows(
                    self._academy["usual_rides"],
                    lambda r, _p=period_id, _c=cid, _w=weekday, _way=way: (
                        r["period"] == _p
                        and self._resolve_alias(r["child"]) == _c
                        and r["weekday"] == _w
                        and r["way"] == _way
                    ),
                    first_day,
                    None,
                )
        ride_index = _build_ride_index(self._academy["usual_rides"], self._aliases)
        cstates_confirm = self._child_states_for(first_day)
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
                    chosen = copy.deepcopy(base)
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
                    "receive": copy.deepcopy(chosen["receive"]),
                    "from": first_day,
                    "to": None,
                    "source": item["source"] if item["source"] != "today_correction" else "manual",
                }
                if chosen_at is not None:
                    new_row["at"] = chosen_at
                if part == "new_from_corrections" or move_to == "usual":
                    self._fresh_rides[(period_id, weekday, way, cid)] = press_ts
                self._academy["usual_rides"] = _split_dated_rows(
                    self._academy["usual_rides"],
                    lambda r, _p=period_id, _c=cid, _w=weekday, _way=way: (
                        r["period"] == _p
                        and self._resolve_alias(r["child"]) == _c
                        and r["weekday"] == _w
                        and r["way"] == _way
                    ),
                    first_day,
                    new_row,
                )

        ws = self._weekday_states.setdefault((period_id, weekday), {"in": "draft", "home": "draft"})
        for w in ways:
            ws[w] = "usual"

        day_ver = self._bump_day(first_day)
        after_day = self._compute_day_snapshot(first_day)
        return {
            "press": pid,
            "result": "done",
            "scope": "from_date",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": False,
            "preview": preview,
        }, {"date": first_day}

    def _compute_issue_diffs(
        self, date_str: str, runs_list: list[dict[str, str]], entries: list[dict[str, Any]]
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        day_snap = self._compute_day_snapshot(date_str)
        r_map = {r["run"]: r for r in day_snap["runs"]}
        out_items: list[dict[str, str]] = []
        in_items: list[dict[str, str]] = []
        for rt in runs_list:
            rid = rt["run"]
            r_obj = r_map.get(rid)
            has_ids = {e["child"] for e in r_obj["has"]["entries"]} if (r_obj and r_obj["has"]) else set()
            ent_ids = {self._resolve_alias(e["child"]) for e in entries if e["run"] == rid}
            for cid in sorted(has_ids - ent_ids):
                out_items.append({"run": rid, "child": cid})
            for cid in sorted(ent_ids - has_ids):
                in_items.append({"run": rid, "child": cid})
        return out_items, in_items

    @staticmethod
    def _recompute_issue_given_at(issue: dict[str, Any]) -> None:
        g_presses = issue.get("given_presses") or []
        if not g_presses:
            issue["given_at"] = None
            return
        best = min(g_presses, key=lambda g: (parse_ts(g["at"]), g.get("_seq", 0)))
        issue["given_at"] = best["at"]

    def _apply_waiting_facts_for_issue(self, issue: dict[str, Any]) -> None:
        remaining: list[dict[str, Any]] = []
        for_this: list[dict[str, Any]] = []
        iid = issue["issue"]
        for wf in self._waiting_facts:
            if wf["issue"] != iid:
                remaining.append(wf)
            else:
                for_this.append(wf)
        self._waiting_facts = remaining
        if not for_this:
            return
        # Point 15c: between waiting given/known and waiting withdrawn, the last pressed holds.
        for_this.sort(key=lambda wf: (wf["at"], wf.get("seq", 0)))
        wds = [wf for wf in for_this if wf["kind"] == "withdrawn"]
        acks = [wf for wf in for_this if wf["kind"] in ("given", "knows")]
        last_wd = wds[-1] if wds else None
        last_ack = acks[-1] if acks else None
        if last_wd is not None and (
            last_ack is None or (last_wd["at"], last_wd.get("seq", 0)) > (last_ack["at"], last_ack.get("seq", 0))
        ):
            issue["withdrawn_at"] = format_ts(last_wd["at"])
            issue["given_at"] = None
            issue["given_presses"] = []
            return
        wd_key = (last_wd["at"], last_wd.get("seq", 0)) if last_wd is not None else None
        g_presses = issue.setdefault("given_presses", [])
        for wf in for_this:
            if wd_key is not None and (wf["at"], wf.get("seq", 0)) < wd_key:
                continue
            if wf["kind"] == "given":
                g_presses.append({"_press": wf["press"], "at": format_ts(wf["at"]), "_seq": wf.get("seq", 0)})
            elif wf["kind"] == "knows":
                van_id = issue_van_for_run(issue, wf["run"]) or self._van_for_run_on_date(wf["run"], issue["date"])
                if van_id is not None:
                    issue["known"].append(
                        {"van": van_id, "at": format_ts(wf["at"]), "how": wf["how"], "_press": wf["press"]}
                    )
        self._recompute_issue_given_at(issue)

    def _van_for_run_on_date(self, run_id: str, date_str: str) -> str | None:
        day_snap = self._compute_day_snapshot(date_str)
        for r in day_snap["runs"]:
            if r["run"] == run_id:
                return r["van"]
        for ur in self._academy["runs"]:
            if ur["run"] == run_id and in_date_range(date_str, ur.get("from", "0001-01-01"), ur.get("to")):
                return ur["van"]
        return None

    def _capture_usual_runs(
        self,
        date_str: str,
        runs_list: list[dict[str, str]],
        told_entries: list[dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any] | None]:
        """Capture what each run in this single issue teaches, fixed at creation time."""
        day_is_closed = any(
            cd["date"] == date_str and cd.get("state") == "closed"
            for cd in self._academy["closed_days"]
        )
        captured: dict[str, dict[str, Any] | None] = {}
        for rt in runs_list:
            rid = rt["run"]
            view = compute_usual_run_view(
                run_id=rid,
                date_str=date_str,
                academy=self._academy,
                usual_runs=self._academy["runs"],
                usual_rides=self._academy["usual_rides"],
                deleted_children=self._deleted_children,
                aliases=self._aliases,
                mask_not_called=True,
            )
            if told_entries is not None:
                view = compute_issue_teaches_for_run(
                    usual_view=view, told_run=rt, told_entries=told_entries,
                    date_str=date_str, periods=self._academy["periods"], usual_runs=self._academy["runs"],
                    run_day_overrides=self._run_day_overrides, day_changes=self._day_changes,
                    arrivals=self._arrivals, aliases=self._aliases,
                    day_closed=day_is_closed,
                )
            captured[rid] = view
        return captured

    def _act_list_handed(
        self,
        pid: str,
        inp: dict[str, Any],
        online: bool,
        press_ts: datetime,
        actor: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        date_str = inp["date"]
        before_day = self._compute_day_snapshot(date_str)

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
                    item: dict[str, Any] = {
                        "child": self._resolve_alias(e["child"]),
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
                return {
                    "press": pid,
                    "result": "stale",
                    "reason": "entries_changed",
                    "gen": self._gen,
                    "day": self._day_versions.get(date_str, 0),
                    "runs": [r for r in before_day["runs"] if r["run"] in req_ids],
                }, {}

        out_items, in_items = self._compute_issue_diffs(date_str, inp["runs"], inp["entries"])
        issue_obj: dict[str, Any] = {
            "_seq": self._next_seq(),
            "issue": inp["issue"],
            "runs": copy.deepcopy(inp["runs"]),
            "date": date_str,
            "entries": copy.deepcopy(inp["entries"]),
            "text": inp["text"],
            "handed_at": format_ts(press_ts),
            "given_at": None,
            "given_presses": [],
            "withdrawn_at": None,
            "known": [],
            "by": actor,
            "out": out_items,
            "in": in_items,
            "usual_runs": self._capture_usual_runs(date_str, inp["runs"], inp["entries"]),
        }
        self._issues.append(issue_obj)
        self._apply_waiting_facts_for_issue(issue_obj)

        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": False,
        }, {"date": date_str}

    def _act_list_given(
        self,
        pid: str,
        inp: dict[str, Any],
        press_ts: datetime,
        actor: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if "issues" in inp:
            waiting = False
            touched_dates: set[str] = set()
            before_by_date: dict[str, dict[str, Any]] = {}
            given_issues: list[str] = []
            for iid in inp["issues"]:
                found = next((iss for iss in self._issues if iss["issue"] == iid), None)
                if found is None:
                    self._waiting_facts.append({"kind": "given", "issue": iid, "at": press_ts, "press": pid, "seq": self._next_seq()})
                    given_issues.append(iid)
                    waiting = True
                else:
                    d = found["date"]
                    if d not in before_by_date:
                        before_by_date[d] = self._compute_day_snapshot(d)
                    if found.get("withdrawn_at") is None:
                        g_presses = found.setdefault("given_presses", [])
                        g_presses.append({"_press": pid, "at": format_ts(press_ts), "_seq": self._next_seq()})
                        self._recompute_issue_given_at(found)
                        given_issues.append(iid)
                    touched_dates.add(d)
            deltas: list[dict[str, Any]] = []
            for d in sorted(touched_dates):
                self._bump_day(d)
                after_day = self._compute_day_snapshot(d)
                deltas.extend(self._run_deltas(before_by_date[d], after_day))
            ref_date = max(touched_dates) if touched_dates else to_kst_date(press_ts)
            ans: dict[str, Any] = {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": self._day_versions.get(ref_date, 0),
                "runs": deltas,
                "undo": True,
            }
            if waiting:
                ans["waiting"] = True
            return ans, {
                "date": ref_date,
                "dates": sorted(touched_dates) if touched_dates else [ref_date],
                "given_issues": given_issues,
            }

        date_str = inp["date"]
        before_day = self._compute_day_snapshot(date_str)
        out_items, in_items = self._compute_issue_diffs(date_str, inp["runs"], inp["entries"])
        issue_obj = {
            "_seq": self._next_seq(),
            "issue": pid,
            "runs": copy.deepcopy(inp["runs"]),
            "date": date_str,
            "entries": copy.deepcopy(inp["entries"]),
            "text": None,
            "handed_at": None,
            "given_at": format_ts(press_ts),
            "given_presses": [{"_press": pid, "at": format_ts(press_ts), "_seq": 0}],
            "withdrawn_at": None,
            "known": [],
            "by": actor,
            "out": out_items,
            "in": in_items,
            "usual_runs": self._capture_usual_runs(date_str, inp["runs"], inp["entries"]),
        }
        self._issues.append(issue_obj)
        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, {"date": date_str, "created_issue": pid}

    def _act_list_withdrawn(
        self,
        pid: str,
        inp: dict[str, Any],
        online: bool,
        press_ts: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if online:
            for iid in inp["issues"]:
                found = next((iss for iss in self._issues if iss["issue"] == iid), None)
                if found is not None and (found["given_at"] is not None or found["known"]):
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}

        waiting = False
        touched_dates: set[str] = set()
        before_by_date: dict[str, dict[str, Any]] = {}
        for iid in inp["issues"]:
            found = next((iss for iss in self._issues if iss["issue"] == iid), None)
            if found is None:
                self._waiting_facts.append({"kind": "withdrawn", "issue": iid, "at": press_ts, "press": pid, "seq": self._next_seq()})
                waiting = True
            elif found["given_at"] is None and not found["known"]:
                d = found["date"]
                if d not in before_by_date:
                    before_by_date[d] = self._compute_day_snapshot(d)
                found["withdrawn_at"] = format_ts(press_ts)
                touched_dates.add(d)

        deltas: list[dict[str, Any]] = []
        for d in sorted(touched_dates):
            self._bump_day(d)
            after_day = self._compute_day_snapshot(d)
            deltas.extend(self._run_deltas(before_by_date[d], after_day))
        ref_date = max(touched_dates) if touched_dates else to_kst_date(press_ts)
        ans: dict[str, Any] = {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": self._day_versions.get(ref_date, 0),
            "runs": deltas,
            "undo": False,
        }
        if waiting:
            ans["waiting"] = True
        return ans, {"date": ref_date}

    def _act_driver_knows(
        self,
        pid: str,
        inp: dict[str, Any],
        press_ts: datetime,
        actor: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if "issue" in inp:
            iid = inp["issue"]
            run_id = inp["run"]
            how = inp["how"]
            found = next((iss for iss in self._issues if iss["issue"] == iid), None)
            if found is None:
                self._waiting_facts.append(
                    {"kind": "knows", "issue": iid, "run": run_id, "how": how, "at": press_ts, "press": pid, "seq": self._next_seq()}
                )
                return {
                    "press": pid,
                    "result": "done",
                    "scope": "today",
                    "day": self._day_versions.get(to_kst_date(press_ts), 0),
                    "runs": [],
                    "undo": True,
                    "waiting": True,
                }, {"date": to_kst_date(press_ts), "issue": iid}
            date_str = found["date"]
            before_day = self._compute_day_snapshot(date_str)
            van_id = issue_van_for_run(found, run_id)
            if van_id is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            found["known"].append(
                {"van": van_id, "at": format_ts(press_ts), "how": how, "_press": pid}
            )
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": True,
            }, {"date": date_str, "issue": iid}

        date_str = inp["date"]
        before_day = self._compute_day_snapshot(date_str)
        how = inp["how"]
        vans: list[str] = []
        for rt in inp["runs"]:
            vid = rt.get("van") or self._van_for_run_on_date(rt["run"], date_str)
            if vid is not None and vid not in vans:
                vans.append(vid)
        out_items, in_items = self._compute_issue_diffs(date_str, inp["runs"], inp["entries"])
        issue_obj = {
            "_seq": self._next_seq(),
            "issue": pid,
            "runs": copy.deepcopy(inp["runs"]),
            "date": date_str,
            "entries": copy.deepcopy(inp["entries"]),
            "text": None,
            "handed_at": None,
            "given_at": None,
            "given_presses": [],
            "withdrawn_at": None,
            "known": [{"van": v, "at": format_ts(press_ts), "how": how, "_press": pid} for v in vans],
            "by": actor,
            "out": out_items,
            "in": in_items,
            "usual_runs": self._capture_usual_runs(date_str, inp["runs"], inp["entries"]),
        }
        self._issues.append(issue_obj)
        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, {"date": date_str, "created_issue": pid}

    def _act_run_set(
        self,
        pid: str,
        inp: dict[str, Any],
        was: Any,
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        date_str = inp["date"]
        kind = inp["kind"]
        before_day = self._compute_day_snapshot(date_str)
        if kind == "usual":
            period_id = inp["period"]
            wd = inp["weekday"]
            if self._find_period(period_id) is None:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            prev_runs = copy.deepcopy(
                [r for r in self._academy["runs"] if r["period"] == period_id and r["weekday"] == wd and r["run"] == inp["run"]]
            )
            cur_ur = next((r for r in prev_runs if in_date_range(date_str, r["from"], r["to"])), None)
            later_urs = [r for r in prev_runs if r["from"] > date_str]
            cur_rval = (
                {"van": cur_ur["van"], "way": cur_ur["way"], "leaves": cur_ur["leaves"], "ends": cur_ur.get("ends"), "cancelled": False}
                if cur_ur is not None else None
            )
            want_rval = {"van": inp["van"], "way": inp["way"], "leaves": inp["leaves"], "ends": inp["ends"], "cancelled": False}
            if any(r["way"] != inp["way"] for r in prev_runs):
                return {"press": pid, "result": "refused", "code": "invalid_input"}, {}
            ur_complete = not later_urs and (cur_ur is None or cur_ur.get("to") is None)
            dec = offline_overwrite_decision(
                online=online, cur_val=cur_rval, was_val=was, want_val=want_rval,
                writer=self._meta_writers.get(("usual_run", period_id, wd, inp["run"])),
                cur_device=self._cur_device,
                cur_saw=self._cur_saw, target_date=date_str,
                was_complete=ur_complete, can_noop=ur_complete,
                partial_diff=(not ur_complete and cur_rval != was),
            )
            if dec == "refuse":
                return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            if dec == "noop":
                return {"press": pid, "result": "done", "scope": "from_date", "day": self._day_versions.get(date_str, 0), "runs": [], "undo": False}, {"date": date_str}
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
            self._academy["runs"] = _split_dated_rows(
                self._academy["runs"],
                lambda r, _p=period_id, _w=wd, _rid=inp["run"]: (
                    r["period"] == _p and r["weekday"] == _w and r["run"] == _rid
                ),
                date_str,
                new_row,
            )
            day_ver = self._bump_day(date_str)
            mw = self._meta_writer(date_str, day_ver, recorded_at)
            if mw is not None:
                self._meta_writers[("usual_run", period_id, wd, inp["run"])] = mw
            after_runs = copy.deepcopy(
                [r for r in self._academy["runs"] if r["period"] == period_id and r["weekday"] == wd and r["run"] == inp["run"]]
            )
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "from_date",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": True,
            }, {"date": date_str, "run": inp["run"], "kind": "usual", "period": period_id, "weekday": wd, "prev_runs": prev_runs, "after_runs": after_runs}

        rds = [ov for ov in self._run_day_overrides if not ov.get("undone") and ov["date"] == date_str and ov["run"] == inp["run"]]
        rds.sort(key=lambda ov: (ov["at"], ov["seq"]))
        if rds:
            cur_ov = rds[-1]
            cur_rval = {"van": cur_ov["van"], "way": cur_ov["way"], "leaves": cur_ov["leaves"], "ends": cur_ov.get("ends"), "cancelled": cur_ov["kind"] == "cancelled"}
            r_writer = cur_ov.get("writer")
        else:
            p_obj = period_for_date(self._academy["periods"], date_str)
            pid_d = p_obj["period"] if p_obj is not None else None
            wd_d = weekday_of(date_str)
            ur_cur = next(
                (r for r in self._academy["runs"] if r["period"] == pid_d and r["weekday"] == wd_d and r["run"] == inp["run"] and in_date_range(date_str, r["from"], r["to"])),
                None,
            )
            if ur_cur is not None:
                cur_rval = {"van": ur_cur["van"], "way": ur_cur["way"], "leaves": ur_cur["leaves"], "ends": ur_cur.get("ends"), "cancelled": False}
            else:
                cur_rval = None
            r_writer = self._meta_writers.get(("usual_run", pid_d, wd_d, inp["run"]))
        want_rval = {"van": inp["van"], "way": inp["way"], "leaves": inp["leaves"], "ends": inp["ends"], "cancelled": kind == "cancelled"}
        if cur_rval is not None and cur_rval["way"] != inp["way"]:
            return {"press": pid, "result": "refused", "code": "invalid_input"}, {}
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_rval, was_val=was, want_val=want_rval,
            writer=r_writer, cur_device=self._cur_device,
            cur_saw=self._cur_saw, target_date=date_str,
        )
        if dec == "refuse":
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if dec == "noop":
            return {"press": pid, "result": "done", "scope": "today", "day": self._day_versions.get(date_str, 0), "runs": [], "undo": False}, {"date": date_str}

        ov_row = {
            "seq": self._next_seq(),
            "press": pid,
            "date": date_str,
            "run": inp["run"],
            "kind": kind,
            "van": inp["van"],
            "way": inp["way"],
            "leaves": inp["leaves"],
            "ends": inp["ends"],
            "at": self._next_effective_at(press_ts, date_str=date_str, run_id=inp["run"]),
            "device": self._cur_device,
            "received_at": recorded_at,
            "undone": False,
        }
        self._run_day_overrides.append(ov_row)
        day_ver = self._bump_day(date_str)
        mw = self._meta_writer(date_str, day_ver, recorded_at)
        ov_row["writer"] = mw
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, {"date": date_str, "run": inp["run"], "kind": kind}

    def _act_day_closed(
        self, pid: str, inp: dict[str, Any], was: Any, online: bool, press_ts: datetime, recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        date_str = inp["date"]
        state = inp["state"]
        existing = next((cd for cd in self._academy["closed_days"] if cd["date"] == date_str), None)
        dec = offline_overwrite_decision(
            online=online,
            cur_val=existing["state"] if existing is not None else None,
            was_val=was,
            want_val=state,
            writer=self._meta_writers.get(("day_closed", date_str)),
            cur_device=self._cur_device,
            cur_saw=self._cur_saw,
            target_date=date_str,
        )
        if dec == "refuse":
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if dec == "noop":
            return {"press": pid, "result": "done", "scope": "today", "day": self._day_versions.get(date_str, 0), "runs": [], "undo": False}, {"date": date_str}
        before_day = self._compute_day_snapshot(date_str)
        prev_state = existing["state"] if existing is not None else None
        prev_kind = existing["kind"] if existing is not None else None
        had_row = existing is not None
        if existing is not None:
            existing["state"] = state
        else:
            self._academy["closed_days"].append({"date": date_str, "kind": "own", "state": state})
        day_ver = self._bump_day(date_str)
        mw = self._meta_writer(date_str, day_ver, recorded_at)
        if mw is not None:
            self._meta_writers[("day_closed", date_str)] = mw
        ev_list = self._closed_day_events.setdefault(date_str, [])
        self._seq += 1
        ev_list.append(
            {
                "press": pid,
                "state": state,
                "prev_state": prev_state,
                "prev_kind": prev_kind,
                "had_row": had_row,
                "at": press_ts,
                "seq": self._seq,
                "undone": False,
                "undone_at": None,
                "writer": mw,
            }
        )
        ev_list.sort(key=lambda e: (e["at"], e["seq"]))
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, {
            "date": date_str,
            "prev_state": prev_state,
            "prev_kind": prev_kind,
            "had_row": had_row,
        }

    def _periods_overlap_with(self, start: str, end: str | None) -> bool:
        for p in self._academy["periods"]:
            for sp in p["spans"]:
                if spans_overlap(start, end, sp["from"], sp["to"]):
                    return True
        return False

    def _act_period_open(self, pid: str, inp: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if inp["to"] is not None and inp["from"] > inp["to"]:
            return {"press": pid, "result": "refused", "code": "invalid_input"}, {}
        if inp["copy_runs_from"] is not None and self._find_period(inp["copy_runs_from"]) is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        if self._periods_overlap_with(inp["from"], inp["to"]):
            return {"press": pid, "result": "refused", "code": "period_overlap"}, {}
        new_pid = inp["period"]
        self._academy["periods"].append(
            {
                "period": new_pid,
                "title": inp["title"],
                "spans": [{"from": inp["from"], "to": inp["to"]}],
                "active": True,
                "copied_from": inp["copy_runs_from"],
            }
        )
        # Copy ONLY runs, NEVER rides (design 3.6).
        if inp["copy_runs_from"] is not None:
            latest_runs: dict[tuple[str, str], dict[str, Any]] = {}
            for ur in self._academy["runs"]:
                if ur["period"] == inp["copy_runs_from"]:
                    key = (ur["weekday"], ur["run"])
                    if key not in latest_runs or ur.get("from", "") >= latest_runs[key].get("from", ""):
                        latest_runs[key] = ur
            for ur in latest_runs.values():
                copied = copy.deepcopy(ur)
                copied["period"] = new_pid
                copied["from"] = inp["from"]
                copied["to"] = None
                self._academy["runs"].append(copied)
        for wd in ("mon", "tue", "wed", "thu", "fri"):
            self._weekday_states[(new_pid, wd)] = {"in": "draft", "home": "draft"}
        self._bump_day(inp["from"])
        return self._simple_done(pid, "from_date", inp["from"], created=new_pid), {"date": inp["from"]}

    def _act_period_close(self, pid: str, inp: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        p = self._find_period(inp["period"])
        if p is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        last_span = p["spans"][-1]
        if inp["to"] < last_span["from"]:
            return {"press": pid, "result": "refused", "code": "invalid_input"}, {}
        last_span["to"] = inp["to"]
        self._bump_day(inp["to"])
        return self._simple_done(pid, "from_date", inp["to"]), {"date": inp["to"]}

    def _act_period_again(self, pid: str, inp: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        p = self._find_period(inp["period"])
        if p is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        if inp["to"] is not None and inp["from"] > inp["to"]:
            return {"press": pid, "result": "refused", "code": "invalid_input"}, {}
        if self._periods_overlap_with(inp["from"], inp["to"]):
            return {"press": pid, "result": "refused", "code": "period_overlap"}, {}
        p["spans"].append({"from": inp["from"], "to": inp["to"]})
        p["active"] = True
        self._bump_day(inp["from"])
        return self._simple_done(pid, "from_date", inp["from"]), {"date": inp["from"]}

    def _act_child_new(
        self, pid: str, inp: dict[str, Any], recorded_at: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = inp["child"]
        if cid in self._deleted_children or self._resolve_alias(cid) in self._deleted_children:
            return {"press": pid, "result": "gone", "child": cid, "day": 0}, {}
        if self._find_child(self._resolve_alias(cid)) is not None or self._find_child(cid) is not None:
            return {"press": pid, "result": "refused", "code": "child_exists"}, {}
        self._academy["children"].append(
            {
                "child": cid,
                "label": inp["label"],
                "tell": inp["tell"],
                "birth_year": inp["birth_year"],
                "preschool": inp["preschool"],
                "provisional": True,
            }
        )
        date_str = to_kst_date(recorded_at)
        self._bump_day(date_str)
        return self._simple_done(pid, "from_date", date_str, created=cid), {"date": date_str}

    def _act_child_tell(
        self, pid: str, inp: dict[str, Any], was: Any, online: bool, recorded_at: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        if inp["child"] in self._deleted_children or cid in self._deleted_children:
            return {"press": pid, "result": "gone", "child": cid, "day": 0}, {}
        c = self._find_child(cid)
        if c is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        date_str = to_kst_date(recorded_at)
        raw_cur = c.get("tell")
        cur_tell = raw_cur if (isinstance(raw_cur, str) and raw_cur != "") else None
        raw_new = inp["tell"]
        new_tell = raw_new if (isinstance(raw_new, str) and raw_new != "") else None
        was_tell = was if (isinstance(was, str) and was != "") else None
        if (
            not self._ignore_was
            and cur_tell != was_tell
            and cur_tell != new_tell
            and not same_queue_writer(
                self._meta_writers.get(("child_tell", cid)),
                self._cur_device,
                online,
                self._cur_saw,
            )
        ):
            self._choices.append(
                {
                    "press": pid,
                    "orig_press_id": pid,
                    "date": date_str,
                    "child": cid,
                    "way": None,
                    "aspect": "tell",
                    "scope": "today",
                    "weekday": None,
                    "mine": new_tell,
                    "current": cur_tell,
                    "since": format_ts(recorded_at),
                    "settled": False,
                }
            )
            day_ver = self._bump_day(date_str)
            return {
                "press": pid,
                "result": "choose",
                "day": day_ver,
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
            }, {"date": date_str, "child": cid, "aspect": "tell"}
        changed = cur_tell != new_tell
        c["tell"] = new_tell
        day_ver = self._bump_day(date_str)
        if changed:
            mw = self._meta_writer(date_str, day_ver, recorded_at)
            if mw is not None:
                self._meta_writers[("child_tell", cid)] = mw
        meta_ct: dict[str, Any] = {"date": date_str, "child": cid}
        if not changed:
            meta_ct["noop"] = True
        return self._simple_done(pid, "from_date", date_str, undo=False), meta_ct

    def _act_person_new(
        self, pid: str, inp: dict[str, Any], recorded_at: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if inp.get("child") is not None and (
            inp["child"] in self._deleted_children or self._resolve_alias(inp["child"]) in self._deleted_children
        ):
            return {"press": pid, "result": "gone", "child": inp["child"], "day": 0}, {}
        person_id = inp["person"]
        changed = False
        g_added = False
        lk_added_cid: str | None = None
        if self._find_guardian(person_id) is None:
            self._academy["guardians"].append(
                {"person": person_id, "label": inp["label"], "phone": inp["phone"]}
            )
            g_added = True
            changed = True
        if inp["child"] is not None and inp["relation"] is not None:
            cid = self._resolve_alias(inp["child"])
            if self._find_link(cid, person_id) is None:
                self._academy["child_guardians"].append(
                    {
                        "child": cid,
                        "person": person_id,
                        "relation": inp["relation"],
                        "is_contact": inp["is_contact"],
                        "may_call": inp["may_call"],
                    }
                )
                lk_added_cid = cid
                changed = True
        date_str = to_kst_date(recorded_at)
        if changed:
            day_ver = self._bump_day(date_str)
            mw = self._meta_writer(date_str, day_ver, recorded_at)
            if mw is not None:
                if g_added:
                    self._meta_writers[("guardian", person_id)] = mw
                if lk_added_cid is not None:
                    self._meta_writers[("child_guardian", lk_added_cid, person_id)] = mw
        return self._simple_done(pid, "from_date", date_str, created=person_id), {"date": date_str}

    def _act_person_set(
        self, pid: str, inp: dict[str, Any], was: Any, online: bool, press_ts: datetime, recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if inp.get("child") is not None and (
            inp["child"] in self._deleted_children or self._resolve_alias(inp["child"]) in self._deleted_children
        ):
            return {"press": pid, "result": "gone", "child": inp["child"], "day": 0}, {}
        person_id = inp["person"]
        g = self._find_guardian(person_id)
        if g is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        cur_g = {"label": g["label"], "phone": g["phone"]}
        was_g = {"label": was.get("label"), "phone": was.get("phone")} if isinstance(was, dict) else None
        want_g = {"label": inp["label"], "phone": inp["phone"]}
        date_str = to_kst_date(recorded_at)
        d_g = offline_overwrite_decision(
            online=online, cur_val=cur_g, was_val=was_g, want_val=want_g,
            writer=self._meta_writers.get(("guardian", person_id)),
            cur_device=self._cur_device,
            cur_saw=self._cur_saw, target_date=date_str,
        )
        has_link_inp = inp["child"] is not None and inp["relation"] is not None
        d_lk = "noop"
        cid: str | None = None
        lk: dict[str, Any] | None = None
        if has_link_inp:
            cid = self._resolve_alias(inp["child"])
            lk = self._find_link(cid, person_id)
            cur_lk = {"relation": lk["relation"], "is_contact": bool(lk["is_contact"]), "may_call": bool(lk["may_call"])} if lk is not None else None
            was_lk = {"relation": was["relation"], "is_contact": bool(was["is_contact"]), "may_call": bool(was["may_call"])} if isinstance(was, dict) and was.get("relation") is not None else None
            want_lk = {"relation": inp["relation"], "is_contact": bool(inp["is_contact"]), "may_call": bool(inp["may_call"])}
            d_lk = offline_overwrite_decision(
                online=online, cur_val=cur_lk, was_val=was_lk, want_val=want_lk,
                writer=self._meta_writers.get(("child_guardian", cid, person_id)),
                cur_device=self._cur_device,
                cur_saw=self._cur_saw, target_date=date_str,
            )
        if d_g == "refuse" or d_lk == "refuse":
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if d_g == "noop" and d_lk == "noop":
            return {"press": pid, "result": "done", "scope": "from_date", "day": self._day_versions.get(date_str, 0), "runs": [], "undo": False}, {"date": date_str}
        if d_g == "apply":
            g["label"] = inp["label"]
            g["phone"] = inp["phone"]
        if has_link_inp and cid is not None and d_lk == "apply":
            if lk is not None:
                lk["relation"] = inp["relation"]
                lk["is_contact"] = inp["is_contact"]
                lk["may_call"] = inp["may_call"]
            else:
                self._academy["child_guardians"].append(
                    {
                        "child": cid,
                        "person": person_id,
                        "relation": inp["relation"],
                        "is_contact": inp["is_contact"],
                        "may_call": inp["may_call"],
                    }
                )
        day_ver = self._bump_day(date_str)
        mw = self._meta_writer(date_str, day_ver, recorded_at)
        if mw is not None:
            if d_g == "apply":
                self._meta_writers[("guardian", person_id)] = mw
            if has_link_inp and cid is not None and d_lk == "apply":
                self._meta_writers[("child_guardian", cid, person_id)] = mw
        return self._simple_done(pid, "from_date", date_str, undo=False), {"date": date_str}

    def _act_place_new(
        self, pid: str, inp: dict[str, Any], recorded_at: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        pl_id = inp["place"]
        date_str = to_kst_date(recorded_at)
        if not any(p["place"] == pl_id for p in self._academy["places"]):
            self._academy["places"].append({"place": pl_id, "label": inp["label"]})
            self._bump_day(date_str)
        return self._simple_done(pid, "from_date", date_str, created=pl_id), {"date": date_str}

    def _act_short_name_set(
        self, pid: str, inp: dict[str, Any], was: Any, online: bool, press_ts: datetime, recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        if cid in self._deleted_children:
            return {"press": pid, "result": "gone", "child": cid, "day": 0}, {}
        sn_id = inp["short_name"]
        existing = next((s for s in self._academy["short_names"] if s["short_name"] == sn_id), None)
        cur_sn = {"word": existing["word"], "child": self._resolve_alias(existing["child"])} if existing is not None else None
        want_sn = {"word": inp["word"], "child": cid}
        date_str = to_kst_date(recorded_at)
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_sn, was_val=was, want_val=want_sn,
            writer=self._meta_writers.get(("short_name", sn_id)),
            cur_device=self._cur_device,
            cur_saw=self._cur_saw, target_date=date_str,
            was_complete=(cur_sn is None),
            partial_diff=(cur_sn is not None and was != cur_sn["child"]),
        )
        if dec == "refuse":
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if dec == "noop":
            return {"press": pid, "result": "done", "scope": "from_date", "day": self._day_versions.get(date_str, 0), "runs": [], "undo": False, "created": sn_id}, {"date": date_str}
        if existing is not None:
            existing["word"] = inp["word"]
            existing["child"] = cid
        else:
            self._academy["short_names"].append({"short_name": sn_id, "word": inp["word"], "child": cid})
        day_ver = self._bump_day(date_str)
        mw = self._meta_writer(date_str, day_ver, recorded_at)
        if mw is not None:
            self._meta_writers[("short_name", sn_id)] = mw
        return self._simple_done(pid, "from_date", date_str, undo=False, created=sn_id), {"date": date_str}

    def _act_same_child(
        self, pid: str, inp: dict[str, Any], recorded_at: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if not inp["decided"]:
            return {"press": pid, "result": "refused", "code": "decision_required"}, {}
        keep_raw = inp["keep"]
        merge_raw = inp["merge"]
        keep = self._resolve_alias(keep_raw)
        merge_root = self._resolve_alias(merge_raw)
        keep_c = self._find_child(keep)
        merge_c = self._find_child(merge_raw)
        if keep_c is None or merge_c is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        if keep_raw != merge_raw and merge_raw == keep:
            return {"press": pid, "result": "refused", "code": "invalid_input"}, {}
        if merge_root != merge_raw:
            if merge_root != keep:
                return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            return self._simple_done(pid, "from_date", to_kst_date(recorded_at), undo=False), {}
        if keep != merge_raw:
            # Keep merge out of _deleted_children so aliased history (changes, arrivals, issues) resolves to keep.
            self._aliases[merge_raw] = keep
            self._alias_times[merge_raw] = self._current_now()
            for cg in self._academy["child_guardians"]:
                if cg["child"] == merge_raw and not any(
                    x["child"] == keep and x["person"] == cg["person"] for x in self._academy["child_guardians"]
                ):
                    cg["child"] = keep
            for en in self._academy["enrolments"]:
                if en["child"] == merge_raw:
                    en["child"] = keep
            # Point 18a: leave usual_rides with original child_id so rules.py keeps the kept child's ride.
            if any(self._resolve_alias(en["child"]) == keep for en in self._academy["enrolments"]):
                keep_c["provisional"] = False
            self._bump_day(to_kst_date(recorded_at))
        return self._simple_done(pid, "from_date", to_kst_date(recorded_at), undo=False), {}

    def _act_enrolment_set(
        self, pid: str, inp: dict[str, Any], was: Any, online: bool, press_ts: datetime, recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        if cid in self._deleted_children:
            return {"press": pid, "result": "gone", "child": cid, "day": 0}, {}
        en_id = inp["enrolment"]
        from_date = inp["from"]
        preview = compute_enrolment_preview(
            enrolment_id=en_id,
            child_id=cid,
            times_per_week=inp["times_per_week"],
            weekdays=inp["weekdays"],
            from_date=from_date,
            enrolments=self._academy["enrolments"],
            usual_rides=self._academy["usual_rides"],
            aliases=self._aliases,
        )
        if inp["preview"]:
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": self._day_versions.get(from_date, 0),
                "runs": [],
                "undo": False,
                "preview": preview,
            }, {"date": from_date}

        existing = next((en for en in self._academy["enrolments"] if en["enrolment"] == en_id), None)
        want_et = {"times_per_week": inp["times_per_week"], "weekdays": sorted(inp["weekdays"]) if inp["weekdays"] is not None else None}
        was_et = (
            {"times_per_week": was["times_per_week"], "weekdays": sorted(was["weekdays"]) if was["weekdays"] is not None else None}
            if isinstance(was, dict) else None
        )
        cur_t_obj = (
            next((t for t in (existing.get("terms") or []) if in_date_range(from_date, t["from"], t["to"])), None)
            if existing is not None else None
        )
        has_later_et = bool(existing is not None and any(t["from"] > from_date for t in (existing.get("terms") or [])))
        cur_et = (
            {"times_per_week": cur_t_obj["times_per_week"], "weekdays": sorted(cur_t_obj["weekdays"]) if cur_t_obj.get("weekdays") is not None else None}
            if cur_t_obj is not None else None
        )
        cur_child = self._find_child(cid)
        child_provisional = bool(cur_child and cur_child.get("provisional"))
        en_same_meta = (
            existing is not None
            and self._resolve_alias(existing["child"]) == cid
            and existing.get("subject") == inp["subject"]
        )
        et_complete = not has_later_et and (existing is None or existing.get("left") is None) and (cur_t_obj is None or cur_t_obj.get("to") is None)
        en_not_earlier = existing is not None and from_date >= existing["joined"]
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_et, was_val=was_et, want_val=want_et,
            writer=self._meta_writers.get(("enrolment", en_id)),
            cur_device=self._cur_device,
            cur_saw=self._cur_saw, target_date=from_date,
            was_complete=et_complete, can_noop=(existing is not None and et_complete and not child_provisional and en_same_meta and en_not_earlier),
            partial_diff=(not et_complete and cur_et != was_et),
        )
        if dec == "refuse":
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if existing is not None and existing.get("left") is not None:
            return {"press": pid, "result": "refused", "code": "not_open"}, {}
        if dec == "noop":
            return {"press": pid, "result": "done", "scope": "from_date", "day": self._day_versions.get(from_date, 0), "runs": [], "undo": False, "preview": preview}, {"date": from_date}
        new_term = {
            "from": from_date,
            "to": None,
            "times_per_week": inp["times_per_week"],
            "weekdays": copy.deepcopy(inp["weekdays"]),
        }
        if existing is None:
            self._academy["enrolments"].append(
                {
                    "enrolment": en_id,
                    "child": cid,
                    "subject": inp["subject"],
                    "joined": from_date,
                    "left": None,
                    "leave_reason": None,
                    "terms": [new_term],
                }
            )
        else:
            if from_date < existing["joined"]:
                existing["joined"] = from_date
            existing["terms"] = _split_dated_rows(existing["terms"], lambda _t: True, from_date, new_term)
        enrolled_child = self._find_child(cid)
        if enrolled_child is not None:
            enrolled_child["provisional"] = False

        dropped_wds = {item["weekday"] for item in preview["ends"]}
        for wd in dropped_wds:
            for way in ("in", "home"):
                self._academy["usual_rides"] = _split_dated_rows(
                    self._academy["usual_rides"],
                    lambda r, _c=cid, _w=wd, _way=way: (
                        self._resolve_alias(r["child"]) == _c and r["weekday"] == _w and r["way"] == _way
                    ),
                    from_date,
                    None,
                )

        day_ver = self._bump_day(from_date)
        mw = self._meta_writer(from_date, day_ver, recorded_at)
        if mw is not None:
            self._meta_writers[("enrolment", en_id)] = mw
        return {
            "press": pid,
            "result": "done",
            "scope": "from_date",
            "day": day_ver,
            "runs": [],
            "undo": False,
            "preview": preview,
        }, {"date": from_date}

    def _act_enrolment_end(
        self, pid: str, inp: dict[str, Any], was: Any, online: bool, press_ts: datetime, recorded_at: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        en = next((e for e in self._academy["enrolments"] if e["enrolment"] == inp["enrolment"]), None)
        if en is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        left = inp["left"]
        cur_end = {"left": en["left"], "reason": en.get("leave_reason")} if en.get("left") is not None else None
        want_end = {"left": left, "reason": inp["reason"]}
        has_later_et_end = any(t["from"] > left for t in (en.get("terms") or []))
        end_writer = self._meta_writers.get(("enrolment", en["enrolment"])) if has_later_et_end else self._meta_writers.get(("enrolment_end", en["enrolment"]))
        dec = offline_overwrite_decision(
            online=online, cur_val=cur_end, was_val=was, want_val=want_end,
            writer=end_writer,
            cur_device=self._cur_device,
            cur_saw=self._cur_saw, target_date=left,
            was_complete=False,
            partial_diff=(was != (en["left"] if en.get("left") is not None else None)),
        )
        if dec == "refuse":
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if en.get("left") is not None and left > en["left"]:
            return {"press": pid, "result": "refused", "code": "not_open"}, {}
        if dec == "noop":
            return {"press": pid, "result": "done", "scope": "from_date", "day": self._day_versions.get(left, 0), "runs": [], "undo": False}, {"date": left}
        cid = self._resolve_alias(en["child"])
        en["left"] = left
        en["leave_reason"] = inp["reason"]
        new_terms = []
        for term in en["terms"]:
            if term["from"] > left:
                continue
            t_copy = copy.deepcopy(term)
            if t_copy["to"] is None or t_copy["to"] > left:
                t_copy["to"] = left
            new_terms.append(t_copy)
        en["terms"] = new_terms

        # End usual rides the day after the latest last day across all enrolments of this child.
        child_enrolments = [
            {"enrolment": e["enrolment"], "child": self._resolve_alias(e["child"]), "left": e.get("left")}
            for e in self._academy["enrolments"]
        ]
        rides_cutoff = enrolment_end_rides_cutoff(child_enrolments, frozenset({cid}), en["enrolment"], left)
        if rides_cutoff is not None:
            self._academy["usual_rides"] = _split_dated_rows(
                self._academy["usual_rides"],
                lambda r, _c=cid: self._resolve_alias(r["child"]) == _c,
                rides_cutoff,
                None,
            )

        day_ver = self._bump_day(left)
        mw = self._meta_writer(left, day_ver, recorded_at)
        if mw is not None:
            self._meta_writers[("enrolment", en["enrolment"])] = mw
            self._meta_writers[("enrolment_end", en["enrolment"])] = mw
        return {
            "press": pid,
            "result": "done",
            "scope": "from_date",
            "day": day_ver,
            "runs": [],
            "undo": False,
        }, {"date": left}

    def _act_came(self, pid: str, inp: dict[str, Any], press_ts: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        date_str = inp["date"]
        if cid in self._deleted_children or self._find_child(cid) is None:
            return {"press": pid, "result": "gone", "child": cid, "day": self._day_versions.get(date_str, 0)}, {}
        if not self._cur_line and self._current_pressed_presence(cid, date_str) == "absent" and self._other_wrote_field_after_saw(date_str, cid, None, "presence", False):
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        before_day = self._compute_day_snapshot(date_str)
        self._arrivals_used = True
        self._arrivals.append(
            {
                "seq": self._next_seq(),
                "press": pid,
                "kind": "came",
                "child": cid,
                "date": date_str,
                "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                **self._writer_fields(date_str),
            }
        )
        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": True,
        }, {"date": date_str, "child": cid}

    def _act_came_undo(
        self, pid: str, inp: dict[str, Any], press_ts: datetime
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cid = self._resolve_alias(inp["child"])
        date_str = inp["date"]
        if cid in self._deleted_children or self._find_child(cid) is None:
            return {"press": pid, "result": "gone", "child": cid, "day": self._day_versions.get(date_str, 0)}, {}
        before_day = self._compute_day_snapshot(date_str)
        self._arrivals.append(
            {
                "seq": self._next_seq(),
                "press": pid,
                "kind": "came_undo",
                "child": cid,
                "date": date_str,
                "arrival_press": inp["arrival_press"],
                "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
            }
        )
        day_ver = self._bump_day(date_str)
        after_day = self._compute_day_snapshot(date_str)
        return {
            "press": pid,
            "result": "done",
            "scope": "today",
            "day": day_ver,
            "runs": self._run_deltas(before_day, after_day),
            "undo": False,
        }, {"date": date_str, "child": cid}

    def _act_undo(
        self,
        pid: str,
        inp: dict[str, Any],
        online: bool,
        press_ts: datetime,
        recorded_at: datetime | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        rec_ts = recorded_at if recorded_at is not None else press_ts
        target_id = inp["press"]
        rec = self._press_records.get(target_id)
        if rec is None or rec["answer"]["result"] != "done":
            if online:
                return {"press": pid, "result": "refused", "code": "not_found"}, {}
            return {"press": pid, "result": "refused", "code": "undo_not_possible"}, {}

        if not rec["answer"].get("undo"):
            return {"press": pid, "result": "refused", "code": "undo_not_possible"}, {}

        if target_id in self._undone_presses and not getattr(self, "_replaying_choice", False):
            if self._ignore_was:
                return self._simple_done(pid, "today", to_kst_date(press_ts), undo=False), {}
            if online:
                return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            return {"press": pid, "result": "refused", "code": "undo_not_possible"}, {}

        t_act = rec["action"]
        t_inp = rec["input"]
        t_was = rec["was"]
        t_meta = rec.get("meta") or {}

        def _later_for_field(date_str: str, cid: str, way: str | None, field: str) -> list[dict[str, Any]]:
            return later_field_decisions(
                self._day_changes,
                self._arrivals,
                date_str,
                cid,
                way,
                field,
                target_id,
                rec["pressed_at"],
                self._aliases,
            )

        if t_act in ("child_absent", "child_back"):
            cid = self._resolve_alias(t_inp["child"])
            date_str = t_inp["date"]
            later = [] if self._ignore_was else _later_for_field(date_str, cid, None, "presence")
            if later:
                if online:
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                cur_p_u = pressed_presence_for_child(self._day_changes, self._arrivals, cid, date_str, self._aliases)
                self._choices.append({"seq": self._next_seq(), "press": pid, "orig_press_id": pid, "date": date_str, "child": cid, "way": None, "aspect": "presence", "scope": "today", "weekday": None, "mine": t_was, "current": cur_p_u, "since": format_ts(rec_ts), "settled": False})
                return {
                    "press": pid,
                    "result": "choose",
                    "day": self._bump_day(date_str),
                    "conflicts": [{"child": cid, "way": None, "aspect": "presence", "mine": t_was, "current": cur_p_u}],
                    "kept": "driver_last_told",
                    "runs": [],
                }, {"date": date_str}
            before_day = self._compute_day_snapshot(date_str)
            replaying_ch = bool(getattr(self, "_replaying_choice", False))
            self._day_changes.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "aspect": "presence",
                    "value": "absent" if t_was == "absent" else "back",
                    "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                    "who_said": None,
                    **({"press_action": "choice_set"} if replaying_ch else {"press_action": "undo", "undo_of": target_id}),
                }
            )
            if not replaying_ch:
                self._undone_presses.add(target_id)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act == "ride_set" and t_inp["scope"] == "today":
            date_str = t_inp["date"]
            way = t_inp["way"]
            aspect = "way_in" if way == "in" else "way_home"
            before_day = self._compute_day_snapshot(date_str)
            cstates_u = self._child_states_for(date_str)
            written_fields = ["ride"]
            if "stop" in t_inp:
                written_fields.append("stop")
            if "receive" in t_inp:
                written_fields.append("receive")
            if "at" in t_inp:
                written_fields.append("at")
            only_c_raw = getattr(self, "_only_child_for_undo", None)
            only_c_root = self._resolve_alias(only_c_raw) if only_c_raw is not None else None
            already_undone_children = {
                self._resolve_alias(ch["child"])
                for ch in self._day_changes
                if ch["date"] == date_str
                and ch["aspect"] == aspect
                and ch.get("press_action") == "undo"
                and ch.get("undo_of") == target_id
            }
            u_conflicts: list[dict[str, Any]] = []
            pending_changes: list[dict[str, Any]] = []
            for w in t_was:
                cid = self._resolve_alias(w["child"])
                if only_c_root is not None and cid != only_c_root:
                    continue
                if not self._ignore_was and cid in already_undone_children:
                    continue
                has_later = False if self._ignore_was else any(_later_for_field(date_str, cid, way, f) for f in written_fields)
                if has_later:
                    if online:
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    c_st = cstates_u.get(cid)
                    w_state = c_st["way_home" if way == "home" else "way_in"] if c_st is not None else None
                    disp = (c_st["home"] if way == "home" else c_st["in"]) if c_st is not None else {"mode": "none", "run": None}
                    mine_v: dict[str, Any] = {"mode": w["mode"], "run": w["run"]}
                    cur_v: dict[str, Any] = {"mode": disp["mode"], "run": disp["run"]}
                    if "stop" in t_inp:
                        mine_v["stop"] = w.get("stop")
                        cur_v["stop"] = w_state["stop"] if w_state is not None else None
                    if "receive" in t_inp:
                        mine_v["receive"] = _receiver_to_input(w["receive"]) if isinstance(w.get("receive"), dict) else {"kind": "not_known"}
                        cur_v["receive"] = _receiver_to_input(w_state["receive"]) if w_state is not None else {"kind": "not_known"}
                    if "at" in t_inp:
                        mine_v["at"] = w.get("at")
                        cur_v["at"] = w_state.get("at") if w_state is not None else None
                    self._choices.append({"seq": self._next_seq(), "press": pid, "orig_press_id": pid, "date": date_str, "child": cid, "way": way, "aspect": aspect, "scope": "today", "weekday": None, "mine": mine_v, "current": cur_v, "since": format_ts(rec_ts), "settled": False})
                    u_conflicts.append({"child": cid, "way": way, "aspect": aspect, "mine": mine_v, "current": cur_v})
                    continue
                val_obj: dict[str, Any] = {"mode": w["mode"], "run": w["run"]}
                if "stop" in t_inp:
                    val_obj["stop"] = w.get("stop")
                if "receive" in t_inp:
                    val_obj["receive"] = _receiver_to_input(w["receive"]) if isinstance(w.get("receive"), dict) else {"kind": "not_known"}
                if "at" in t_inp:
                    val_obj["at"] = w.get("at")
                replaying_ch = bool(getattr(self, "_replaying_choice", False))
                pending_changes.append(
                    {
                        "seq": self._next_seq(),
                        "press": pid,
                        "date": date_str,
                        "child": cid,
                        "aspect": aspect,
                        "value": val_obj,
                        "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                        "who_said": None,
                        **({"press_action": "choice_set"} if replaying_ch else {"press_action": "undo", "undo_of": target_id}),
                    }
                )
            if not self._ignore_was and not pending_changes and not u_conflicts:
                if online:
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                return {"press": pid, "result": "refused", "code": "undo_not_possible"}, {}
            applied_any = bool(pending_changes)
            if pending_changes:
                self._day_changes.extend(pending_changes)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            if u_conflicts:
                return {
                    "press": pid,
                    "result": "choose",
                    "day": day_ver,
                    "conflicts": u_conflicts,
                    "kept": "driver_last_told",
                    "runs": self._run_deltas(before_day, after_day),
                }, {"date": date_str}
            if (applied_any or only_c_root is None) and not getattr(self, "_replaying_choice", False):
                self._undone_presses.add(target_id)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act == "receiver_set" and t_inp["scope"] == "today":
            date_str = t_inp["date"]
            cid = self._resolve_alias(t_inp["child"])
            way_rv = t_inp["way"]
            later = [] if self._ignore_was else _later_for_field(date_str, cid, way_rv, "receive")
            if later:
                if online:
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                cstates_u = self._child_states_for(date_str)
                c_st = cstates_u.get(cid)
                w_st = c_st["way_home" if way_rv == "home" else "way_in"] if c_st is not None else None
                cur_rec_u = _receiver_to_input(w_st["receive"]) if w_st is not None else {"kind": "not_known"}
                mine_rec_u = _receiver_to_input(t_was) if isinstance(t_was, dict) else {"kind": "not_known"}
                self._choices.append({"seq": self._next_seq(), "press": pid, "orig_press_id": pid, "date": date_str, "child": cid, "way": way_rv, "aspect": "receiver", "scope": "today", "weekday": None, "mine": mine_rec_u, "current": cur_rec_u, "since": format_ts(rec_ts), "settled": False})
                return {
                    "press": pid,
                    "result": "choose",
                    "day": self._bump_day(date_str),
                    "conflicts": [{"child": cid, "way": way_rv, "aspect": "receiver", "mine": mine_rec_u, "current": cur_rec_u}],
                    "kept": "driver_last_told",
                    "runs": [],
                }, {"date": date_str}
            before_day = self._compute_day_snapshot(date_str)
            replaying_ch = bool(getattr(self, "_replaying_choice", False))
            self._day_changes.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "way": way_rv,
                    "aspect": "receiver",
                    "value": copy.deepcopy(t_was),
                    "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                    "who_said": None,
                    **({"press_action": "choice_set"} if replaying_ch else {"press_action": "undo", "undo_of": target_id}),
                }
            )
            if not replaying_ch:
                self._undone_presses.add(target_id)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act == "stop_set" and t_inp["scope"] == "today":
            date_str = t_inp["date"]
            cid = self._resolve_alias(t_inp["child"])
            way_st = t_inp["way"]
            later = [] if self._ignore_was else _later_for_field(date_str, cid, way_st, "stop")
            if later:
                if online:
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                cstates_u = self._child_states_for(date_str)
                c_st = cstates_u.get(cid)
                w_st = c_st["way_home" if way_st == "home" else "way_in"] if c_st is not None else None
                cur_stop_u = w_st["stop"] if w_st is not None else None
                self._choices.append({"seq": self._next_seq(), "press": pid, "orig_press_id": pid, "date": date_str, "child": cid, "way": way_st, "aspect": "stop", "scope": "today", "weekday": None, "mine": t_was, "current": cur_stop_u, "since": format_ts(rec_ts), "settled": False})
                return {
                    "press": pid,
                    "result": "choose",
                    "day": self._bump_day(date_str),
                    "conflicts": [{"child": cid, "way": way_st, "aspect": "stop", "mine": t_was, "current": cur_stop_u}],
                    "kept": "driver_last_told",
                    "runs": [],
                }, {"date": date_str}
            before_day = self._compute_day_snapshot(date_str)
            replaying_ch = bool(getattr(self, "_replaying_choice", False))
            self._day_changes.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "date": date_str,
                    "child": cid,
                    "way": way_st,
                    "aspect": "stop",
                    "value": t_was,
                    "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                    "who_said": None,
                    **({"press_action": "choice_set"} if replaying_ch else {"press_action": "undo", "undo_of": target_id}),
                }
            )
            if not replaying_ch:
                self._undone_presses.add(target_id)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act in ("ride_set", "receiver_set", "stop_set") and t_inp["scope"] == "from_date":
            date_str = t_inp["date"]
            usual_edits = list(t_meta.get("usual_edits") or [])
            for edit in usual_edits:
                pid_p, cid, wd, way = edit["key"]
                cur_rows = [
                    r
                    for r in self._academy["usual_rides"]
                    if r["period"] == pid_p
                    and self._resolve_alias(r["child"]) == cid
                    and r["weekday"] == wd
                    and r["way"] == way
                ]
                cur_sorted = sorted(cur_rows, key=lambda r: (r["from"], r["to"] or ""))
                aft_sorted = sorted(edit["after"], key=lambda r: (r["from"], r["to"] or ""))
                if not _json_value_equal(cur_sorted, aft_sorted):
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            before_day = self._compute_day_snapshot(date_str)
            for edit in usual_edits:
                pid_p, cid, wd, way = edit["key"]
                self._academy["usual_rides"] = [
                    r
                    for r in self._academy["usual_rides"]
                    if not (
                        r["period"] == pid_p
                        and self._resolve_alias(r["child"]) == cid
                        and r["weekday"] == wd
                        and r["way"] == way
                    )
                ]
                self._academy["usual_rides"].extend(copy.deepcopy(edit["prev"]))
            self._undone_presses.add(target_id)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "from_date",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act == "came":
            date_str = t_inp["date"]
            cid = self._resolve_alias(t_inp["child"])
            before_day = self._compute_day_snapshot(date_str)
            self._arrivals.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "kind": "came_undo",
                    "child": cid,
                    "date": date_str,
                    "arrival_press": target_id,
                    "at": self._next_effective_at(press_ts, date_str=date_str, child_id=cid),
                }
            )
            self._undone_presses.add(target_id)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act == "run_set":
            date_str = t_inp["date"]
            before_day = self._compute_day_snapshot(date_str)
            is_closed = (before_day.get("closed") or {}).get("state") == "closed"
            saved_closed: list[dict[str, Any]] | None = None
            check_before = before_day
            if is_closed:
                saved_closed = self._academy["closed_days"]
                self._academy["closed_days"] = [cd for cd in saved_closed if cd["date"] != date_str]
                try:
                    check_before = self._compute_day_snapshot(date_str)
                finally:
                    self._academy["closed_days"] = saved_closed
            saved_runs: list[dict[str, Any]] | None = None
            if t_meta.get("kind") == "usual":
                period_id = t_meta["period"]
                wd = t_meta["weekday"]
                rid = t_meta["run"]
                prev_runs = t_meta.get("prev_runs") or []
                aft_runs = t_meta.get("after_runs")
                if aft_runs is not None:
                    cur_runs = [
                        r for r in self._academy["runs"]
                        if r["period"] == period_id and r["weekday"] == wd and r["run"] == rid
                    ]
                    cur_s = sorted(cur_runs, key=lambda r: (r["from"], r["to"] or ""))
                    aft_s = sorted(aft_runs, key=lambda r: (r["from"], r["to"] or ""))
                    if not _json_value_equal(cur_s, aft_s):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                if run_change_leaves_rides_without_run(
                    rides=self._academy["usual_rides"],
                    period_id=period_id,
                    weekday=wd,
                    run_id=rid,
                    prev_runs=prev_runs,
                ):
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                saved_runs = self._academy["runs"]
                self._academy["runs"] = [
                    r
                    for r in self._academy["runs"]
                    if not (r["period"] == period_id and r["weekday"] == wd and r["run"] == rid)
                ]
                self._academy["runs"].extend(copy.deepcopy(prev_runs))
                scope = "from_date"
            else:
                later_ov = [
                    ov
                    for ov in self._run_day_overrides
                    if not ov.get("undone")
                    and ov["date"] == date_str
                    and ov["run"] == t_inp["run"]
                    and ov["press"] != target_id
                    and ov["at"] >= rec["pressed_at"]
                ]
                if later_ov:
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                for ov in self._run_day_overrides:
                    if ov["press"] == target_id:
                        ov["undone"] = True
                        ov["undone_at"] = press_ts
                scope = "today"
            after_day = self._compute_day_snapshot(date_str)
            check_after = after_day
            if is_closed:
                assert saved_closed is not None
                self._academy["closed_days"] = [cd for cd in saved_closed if cd["date"] != date_str]
                try:
                    check_after = self._compute_day_snapshot(date_str)
                finally:
                    self._academy["closed_days"] = saved_closed
            if run_missing_for_ride(check_before, check_after, t_inp["run"]):
                if saved_runs is not None:
                    self._academy["runs"] = saved_runs
                else:
                    for ov in self._run_day_overrides:
                        if ov["press"] == target_id:
                            ov["undone"] = False
                            ov.pop("undone_at", None)
                return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            self._undone_presses.add(target_id)
            day_ver = self._bump_day(date_str)
            mw = self._meta_writer(date_str, day_ver, self._current_now())
            if mw is not None:
                if t_meta.get("kind") == "usual":
                    self._meta_writers[("usual_run", t_meta["period"], t_meta["weekday"], t_meta["run"])] = mw
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": scope,
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        if t_act == "list_given":
            touched_dates: set[str] = set()
            before_by_date: dict[str, dict[str, Any]] = {}
            created_iid = t_meta.get("created_issue")
            if created_iid is not None:
                found = next((iss for iss in self._issues if iss["issue"] == created_iid), None)
                if found is not None:
                    if issue_touched_by_other_press(found, target_id):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    d = found["date"]
                    before_by_date[d] = self._compute_day_snapshot(d)
                    found["withdrawn_at"] = format_ts(press_ts)
                    touched_dates.add(d)
            else:
                given_ids = list(t_meta.get("given_issues") or [])
                for iid in given_ids:
                    found = next((iss for iss in self._issues if iss["issue"] == iid), None)
                    if found is not None and found["known"]:
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                for iid in given_ids:
                    found = next((iss for iss in self._issues if iss["issue"] == iid), None)
                    if found is not None:
                        d = found["date"]
                        if d not in before_by_date:
                            before_by_date[d] = self._compute_day_snapshot(d)
                        if "given_presses" in found:
                            found["given_presses"] = [
                                g for g in found["given_presses"] if g.get("_press") != target_id
                            ]
                            self._recompute_issue_given_at(found)
                        else:
                            found["given_at"] = None
                        touched_dates.add(d)
                self._waiting_facts = [
                    wf for wf in self._waiting_facts if wf.get("press") != target_id
                ]
            self._undone_presses.add(target_id)
            deltas: list[dict[str, Any]] = []
            for d in sorted(touched_dates):
                self._bump_day(d)
                after_day = self._compute_day_snapshot(d)
                deltas.extend(self._run_deltas(before_by_date[d], after_day))
            ref_date = max(touched_dates) if touched_dates else t_meta.get("date", to_kst_date(press_ts))
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": self._day_versions.get(ref_date, 0),
                "runs": deltas,
                "undo": False,
            }, {"date": ref_date}

        if t_act == "driver_knows":
            touched_dates = set()
            before_by_date = {}
            created_iid = t_meta.get("created_issue")
            if created_iid is not None:
                found = next((iss for iss in self._issues if iss["issue"] == created_iid), None)
                if found is not None:
                    if issue_touched_by_other_press(found, target_id):
                        return {"press": pid, "result": "refused", "code": "changed_since"}, {}
                    d = found["date"]
                    before_by_date[d] = self._compute_day_snapshot(d)
                    found["withdrawn_at"] = format_ts(press_ts)
                    touched_dates.add(d)
            else:
                iid = t_meta.get("issue") or t_inp.get("issue")
                found = next((iss for iss in self._issues if iss["issue"] == iid), None)
                if found is not None:
                    d = found["date"]
                    before_by_date[d] = self._compute_day_snapshot(d)
                    found["known"] = [k for k in found["known"] if k.get("_press") != target_id]
                    touched_dates.add(d)
                self._waiting_facts = [
                    wf for wf in self._waiting_facts if wf.get("press") != target_id
                ]
            self._undone_presses.add(target_id)
            deltas = []
            for d in sorted(touched_dates):
                self._bump_day(d)
                after_day = self._compute_day_snapshot(d)
                deltas.extend(self._run_deltas(before_by_date[d], after_day))
            ref_date = max(touched_dates) if touched_dates else t_meta.get("date", to_kst_date(press_ts))
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": self._day_versions.get(ref_date, 0),
                "runs": deltas,
                "undo": False,
            }, {"date": ref_date}

        if t_act == "day_closed":
            date_str = t_inp["date"]
            ev_list = self._closed_day_events.get(date_str) or []
            target_ev = next((ev for ev in ev_list if ev["press"] == target_id), None)
            if target_ev is not None:
                later = any(
                    not ev.get("undone")
                    and ev["press"] != target_id
                    and (ev["at"], ev["seq"]) >= (target_ev["at"], target_ev["seq"])
                    for ev in ev_list
                )
                if later:
                    return {"press": pid, "result": "refused", "code": "changed_since"}, {}
            before_day = self._compute_day_snapshot(date_str)
            had_row = bool(t_meta.get("had_row", True))
            prev_state = t_meta.get("prev_state")
            prev_kind = t_meta.get("prev_kind") or "own"
            if had_row and prev_state is not None:
                found_cd = False
                for cd in self._academy["closed_days"]:
                    if cd["date"] == date_str:
                        cd["state"] = prev_state
                        cd["kind"] = prev_kind
                        found_cd = True
                        break
                if not found_cd:
                    self._academy["closed_days"].append({"date": date_str, "kind": prev_kind, "state": prev_state})
            else:
                self._academy["closed_days"] = [
                    cd for cd in self._academy["closed_days"] if cd["date"] != date_str
                ]
            if target_ev is not None:
                target_ev["undone"] = True
                target_ev["undone_at"] = press_ts
            self._undone_presses.add(target_id)
            active_writers = [ev.get("writer") for ev in ev_list if not ev.get("undone") and ev.get("writer") is not None]
            if active_writers:
                self._meta_writers[("day_closed", date_str)] = active_writers[-1]
            else:
                self._meta_writers.pop(("day_closed", date_str), None)
            day_ver = self._bump_day(date_str)
            after_day = self._compute_day_snapshot(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": self._run_deltas(before_day, after_day),
                "undo": False,
            }, {"date": date_str}

        return {"press": pid, "result": "refused", "code": "undo_not_possible"}, {}

    def _act_choice_set(
        self,
        pid: str,
        inp: dict[str, Any],
        online: bool,
        press_ts: datetime,
        recorded_at: datetime,
        actor: str,
        saw: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        target_press = inp["press"]
        pick = inp["pick"]
        req_child = self._resolve_alias(inp["child"]) if inp.get("child") is not None else None
        req_aspect = inp.get("aspect")
        has_req_wd = "weekday" in inp
        req_wd = inp.get("weekday")

        matching = [
            c
            for c in self._choices
            if c["press"] == target_press
            and (
                (req_child is None and c.get("child") is None)
                or (req_child is not None and c.get("child") is not None and self._resolve_alias(c["child"]) == req_child)
            )
            and (req_aspect is None or c.get("aspect") == req_aspect)
            and (not has_req_wd or c.get("weekday") == req_wd)
        ]
        if not matching:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        open_matching = [c for c in matching if not c["settled"]]
        if not open_matching:
            return {"press": pid, "result": "refused", "code": "changed_since"}, {}
        if not has_req_wd and len(open_matching) > 1:
            return {"press": pid, "result": "refused", "code": "weekday_needed"}, {}
        choice = open_matching[-1]

        date_str = choice["date"]
        p_obj_c = period_for_date(self._academy["periods"], date_str)
        pid_c = p_obj_c["period"] if p_obj_c is not None else None
        cstates_c = self._child_states_for(date_str) if (choice.get("scope") or "today") == "today" else {}
        live_cur = live_choice_current(
            choice,
            child_states=cstates_c,
            usual_rides=self._academy["usual_rides"],
            period_id=pid_c,
            date_str=date_str,
            day_changes=self._day_changes,
            arrivals=self._arrivals,
            aliases=self._aliases,
            children_by_id={c["child"]: c for c in self._academy["children"]},
        )
        # Rule 1: either side carries what the choice showed as "now". If it changed, ask again and close the old one.
        was_val = self._cur_was
        if not self._ignore_was and not _json_value_equal(was_val, live_cur):
            choice["settled"] = True
            orig_pid = choice.get("orig_press_id") or choice["press"]
            self._choices.append(
                {
                    "seq": self._next_seq(),
                    "press": pid,
                    "orig_press_id": orig_pid,
                    "date": date_str,
                    "child": choice["child"],
                    "way": choice.get("way"),
                    "aspect": choice["aspect"],
                    "scope": choice.get("scope") or "today",
                    "weekday": choice.get("weekday"),
                    "mine": copy.deepcopy(choice["mine"]),
                    "current": copy.deepcopy(live_cur),
                    "since": format_ts(recorded_at),
                    "settled": False,
                }
            )
            cf_reask: dict[str, Any] = {
                "child": self._resolve_alias(choice["child"]) if choice["child"] is not None else None,
                "way": choice.get("way"),
                "aspect": choice["aspect"],
                "mine": copy.deepcopy(choice["mine"]),
                "current": copy.deepcopy(live_cur),
            }
            if choice.get("weekday") is not None:
                cf_reask["weekday"] = choice["weekday"]
            day_ver = self._bump_day(date_str)
            return {
                "press": pid,
                "result": "choose",
                "day": day_ver,
                "conflicts": [cf_reask],
                "kept": "driver_last_told",
                "runs": [],
            }, {"date": date_str}

        if pick != "mine":
            choice["settled"] = True
            day_ver = self._bump_day(date_str)
            return {
                "press": pid,
                "result": "done",
                "scope": "today",
                "day": day_ver,
                "runs": [],
                "undo": False,
            }, {"date": date_str}

        orig_pid = choice.get("orig_press_id") or target_press
        orig = self._press_records.get(orig_pid)
        if orig is None:
            return {"press": pid, "result": "refused", "code": "not_found"}, {}
        replayed_inp = copy.deepcopy(orig["input"])
        replayed_was = copy.deepcopy(orig["was"])
        ch_scope = choice.get("scope") or "today"
        ch_wd = choice.get("weekday")
        ch_cid = choice.get("child")
        prev_only_child = getattr(self, "_only_child_for_undo", None)
        self._only_child_for_undo = None
        if orig["action"] == "ride_set":
            if ch_cid is not None:
                ch_root = self._resolve_alias(ch_cid)
                matched_cs = [c for c in replayed_inp.get("children", []) if self._resolve_alias(c) == ch_root]
                replayed_inp["children"] = matched_cs if matched_cs else [ch_cid]
                if isinstance(replayed_was, list):
                    replayed_was = [w for w in replayed_was if self._resolve_alias(w["child"]) == ch_root]
            if ch_scope == "from_date" and ch_wd is not None:
                replayed_inp["weekdays"] = [ch_wd]
        elif orig["action"] in ("receiver_set", "stop_set") and ch_scope == "from_date" and ch_wd is not None:
            replayed_inp["weekdays"] = [ch_wd]
        elif orig["action"] == "undo" and ch_cid is not None:
            self._only_child_for_undo = ch_cid
        prev_ignore = self._ignore_was
        prev_replaying = getattr(self, "_replaying_choice", False)
        self._ignore_was = True
        self._replaying_choice = orig["action"] == "undo"
        try:
            ans, meta = self._apply_action(
                pid=pid,
                action=orig["action"],
                inp=replayed_inp,
                was=replayed_was,
                online=True,
                press_ts=press_ts,
                recorded_at=recorded_at,
                actor=actor,
                saw=saw,
            )
        finally:
            self._ignore_was = prev_ignore
            self._replaying_choice = prev_replaying
            self._only_child_for_undo = prev_only_child
        if ans.get("result") == "done":
            choice["settled"] = True
            ans["undo"] = False
        return ans, meta
