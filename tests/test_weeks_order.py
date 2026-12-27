"""Randomized four-Monday order & device sequences checked against the DESIGN oracle.

Inherits from `tests.test_weeks_at_random.WeekTracker` without copying it, and
adds the order/device presses (rows 6, 7, 8, 17, 18, 19, 20, 31) mixed with the
parent's regular presses on BOTH services: the invented service and real
PostgreSQL.

At every look (after every press and at leave-21m / leave-19m / leave / end+1m),
compares each run's `entries` (plus van/leaves/cancelled), `has`, `needs`,
`missed`, and `van_gone`, and verifies that refused, choosing (single-item),
and pure-waiting presses change nothing before they are answered or attached.

Run with:
    ORDER_SEED=20270301 ORDER_SEQUENCES=80 ORDER_REAL_SEQUENCES=20 \
        python3 -m unittest tests.test_weeks_order -v
"""

from __future__ import annotations

import copy
import os
import random
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from tests.test_table import Entry, RunList
from tests.test_weeks_at_random import (
    BASE_PRESS_KINDS,
    DEVICE,
    EXCLUDED_NEEDS,
    LEAVE_CHOICES,
    MONDAYS,
    PERIOD,
    POINT4_LINES,
    RUN_IDS,
    STOPS,
    VANS,
    WEEKDAY,
    RunStats,
    StepSpec,
    WeekTracker,
    _at_min,
    _at_or_before,
    _checkpoints_for_day,
    _child_guardians,
    _current_presence,
    _diff_signature,
    _exact_ride_was,
    _has_from_service,
    _has_summary,
    _iso,
    _make_tracker,
    _make_weeks_academy,
    _pick_span,
    _recv_key,
    _recv_out,
    _same_run_list,
    _ts,
    oracle_needs,
    tearDownModule as _parent_tearDownModule,
)

DEVICE_PC = "dev_pc"
DEVICES: tuple[str, ...] = (DEVICE, DEVICE_PC)
EXTRA_RUN_IDS: tuple[str, ...] = ("rx1", "rx2")

ORDER_ROWS: tuple[int, ...] = (6, 7, 8, 17, 18, 19, 20, 31)

ROW_SUBCASES: tuple[str, ...] = (
    "6_late_24h",
    "6_clock_off",
    "7_second_dev_stale_choose",
    "7_second_dev_stale_refused",
    "8_choice_create",
    "8_choice_set_mine",
    "8_choice_set_current",
    "8_choice_reopen",
    "17_undo_non_last",
    "17_undo_open_choice",
    "17_undo_came",
    "17_undo_extra_run",
    "17_undo_chained",
    "18_dk_missing_waiting",
    "18_dk_waiting_attached",
    "19_wd_missing_waiting",
    "19_wd_waiting_attached",
    "20_lg_earlier_day",
    "20_lg_multi",
    "20_lg_missing_waiting",
    "20_lg_waiting_attached",
    "31_dk_undo_after_2nd",
    "31_lg_undo_after_2nd",
)

ORDER_PRESS_KINDS: tuple[str, ...] = (
    "offline_late_absent",
    "offline_late_stop",
    "second_dev_stale_stop",
    "second_dev_stale_absent",
    "second_dev_stale_ride",
    "choice_set_mine",
    "choice_set_current",
    "choice_set_reopen",
    "extra_run_create",
    "undo_non_last",
    "undo_offline_choice",
    "undo_came",
    "undo_extra_run",
    "undo_chained",
    "dk_missing_issue",
    "wd_missing_issue",
    "lg_missing_issue",
    "lg_earlier_day",
    "lg_multi_issues",
    "list_handed_waiting",
    "dk_creator_then_2nd_undo",
    "lg_creator_then_2nd_undo",
)

ALL_PRESS_KINDS: tuple[str, ...] = BASE_PRESS_KINDS + ORDER_PRESS_KINDS


def tearDownModule() -> None:
    _parent_tearDownModule()


def _make_order_academy(num_children: int) -> dict[str, Any]:
    acad = _make_weeks_academy(num_children)
    acad["devices"].append({
        "device": DEVICE_PC,
        "kind": "pc",
        "state": "approved",
        "last_seen": "2027-01-01T12:00:00+09:00",
    })
    return acad


def _make_order_tracker(
    academy: dict[str, Any],
    *,
    service_kind: str = "fake",
    start_date: str = MONDAYS[0],
    skip_validate: bool = False,
) -> tuple["OrderWeekTracker", Callable[[], None]]:
    base_tr, close = _make_tracker(
        academy,
        service_kind=service_kind,
        start_date=start_date,
        skip_validate=skip_validate,
    )
    otr = OrderWeekTracker(
        academy,
        start_date=start_date,
        svc=base_tr.svc,
        set_clock=base_tr._set_clock,
        no_service=(service_kind == "none"),
    )
    return otr, close


def _entries_from_service(raw_entries: list[dict[str, Any]]) -> frozenset[Entry]:
    ents: list[Entry] = []
    for e in raw_entries:
        stop = e["stop"]["id"] if isinstance(e.get("stop"), dict) else e.get("stop")
        ents.append((e["child"], stop, _recv_key(e["receive"]), e.get("at")))
    return frozenset(ents)


def _entries_summary(ents: frozenset[Entry]) -> list[tuple[Any, ...]]:
    return sorted((cid, stop, rk[0], rk[1], at) for (cid, stop, rk, at) in ents)


def _choice_key(press_id: str, child: str | None, aspect: str | None, weekday: str | None) -> tuple[str, str | None, str | None, str | None]:
    return (press_id, child, aspect, weekday)


def _pick_child_was_for_aspect(
    tr: "OrderWeekTracker",
    date_str: str,
    action: str,
    inp: dict[str, Any],
) -> Any:
    """Derive current value of the field targeted by an action (used for choice_set.was)."""
    if action in ("child_absent", "child_back"):
        return _current_presence(tr, date_str, inp["child"])
    if action == "stop_set":
        scope = inp["scope"]
        return _exact_ride_was(tr, inp["date"], inp["child"], scope)["stop"]
    if action == "receiver_set":
        scope = inp["scope"]
        return _exact_ride_was(tr, inp["date"], inp["child"], scope)["receive"]
    if action == "ride_set":
        cid = inp["children"][0]
        cur = _exact_ride_was(tr, inp["date"], cid, inp["scope"])
        return {"mode": cur["mode"], "run": cur["run"]}
    if action == "undo":
        t_rec = tr.press_by_id.get(inp["press"])
        if t_rec is None:
            return None
        return _pick_child_was_for_aspect(tr, t_rec["input"].get("date", date_str), t_rec["action"], t_rec["input"])
    return None


def _aspect_for_action(action: str, inp: dict[str, Any]) -> str | None:
    if action in ("child_absent", "child_back", "came"):
        return "presence"
    if action == "stop_set":
        return "stop"
    if action == "receiver_set":
        return "receiver"
    if action == "ride_set":
        return "way_home" if inp.get("way", "home") == "home" else "way_in"
    if action == "undo":
        return None
    return None


def _choice_mine_value(action: str, inp: dict[str, Any], target_rec: dict[str, Any] | None = None) -> Any:
    if action == "child_absent":
        return "absent"
    if action == "child_back":
        return "none"
    if action == "stop_set":
        return inp["stop"]
    if action == "receiver_set":
        return copy.deepcopy(inp["receive"])
    if action == "ride_set":
        return {"mode": inp["mode"], "run": inp.get("run")}
    if action == "undo" and target_rec is not None:
        return target_rec.get("was")
    return None


@dataclass
class OrderStats:
    base: RunStats = field(default_factory=RunStats)
    rows: dict[int, int] = field(default_factory=lambda: {r: 0 for r in ORDER_ROWS})
    subcases: dict[str, int] = field(default_factory=lambda: {s: 0 for s in ROW_SUBCASES})
    accepted: dict[str, int] = field(default_factory=lambda: {k: 0 for k in ALL_PRESS_KINDS})
    refused: dict[str, int] = field(default_factory=lambda: {k: 0 for k in ALL_PRESS_KINDS})
    waiting_checks: int = 0
    noop_checks: int = 0
    entries_checks: int = 0
    choice_checks: int = 0

    def bump_row(self, row: int, subcase: str | None = None) -> None:
        self.rows[row] = self.rows.get(row, 0) + 1
        if subcase is not None:
            self.subcases[subcase] = self.subcases.get(subcase, 0) + 1


class OrderWeekTracker(WeekTracker):
    """Subclass of WeekTracker adding multi-device, offline late, open choices,
    non-last/extra_run/came/chained undos, waiting facts, and issue re-confirmations.
    """

    def __init__(
        self,
        academy: dict[str, Any],
        start_date: str = MONDAYS[0],
        *,
        svc: Any = None,
        set_clock: Callable[[str], None] | None = None,
        no_service: bool = False,
    ) -> None:
        super().__init__(academy, start_date=start_date, svc=svc, set_clock=set_clock, no_service=no_service)
        self.device_saw: dict[str, dict[str, int]] = {
            DEVICE: {"gen": 1, "day": 0},
            DEVICE_PC: {"gen": 1, "day": 0},
        }
        self.press_device: dict[str, str] = {}
        self.press_eff_at: dict[str, datetime] = {}
        self.press_line: dict[str, bool] = {}
        self.press_clock_off: dict[str, int] = {}
        self.open_choices: dict[tuple[str, str | None, str | None, str | None], dict[str, Any]] = {}
        self.waiting_dk: dict[str, list[tuple[str, str, str, datetime, int]]] = {}
        self.waiting_wd: dict[str, list[tuple[str, datetime, int]]] = {}
        self.waiting_lg: dict[str, list[tuple[str, datetime, int]]] = {}
        self.pending_missing_issues: list[tuple[str, str, str, list[str]]] = []
        self.issue_presses: dict[str, list[tuple[str, str]]] = {}
        self.accepted_meta: list[dict[str, Any]] = []
        self.extra_run_press: dict[str, str] = {}
        self.extra_run_seq = 0
        self.waiting_issue_seq = 0
        self.last_field_eff: dict[tuple[str, ...], datetime] = {}
        self._last_day_cache: tuple[str, dict[str, Any], dict[str, Any]] | None = None

    def _invalidate_day_cache(self) -> None:
        self._last_day_cache = None

    def _fetch_day_cached(self, device: str, date_str: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if self._last_day_cache is not None and self._last_day_cache[0] == date_str:
            return self._last_day_cache[1], self._last_day_cache[2]
        if self.svc is None:
            raise RuntimeError("no service")
        st, day = self.svc.request(device, "GET", f"/api/day/{date_str}", None, role="head")
        if st != 200:
            raise AssertionError(f"GET /api/day/{date_str} returned HTTP {st}: {day}")
        snap = _snap_from_day(day)
        self._last_day_cache = (date_str, day, snap)
        return day, snap

    def set_time(self, time_str: str) -> None:
        super().set_time(time_str)
        self._invalidate_day_cache()

    def set_date(self, date_str: str, time_str: str | None = None) -> None:
        super().set_date(date_str, time_str)
        self._invalidate_day_cache()

    def next_extra_run_id(self) -> str:
        self.extra_run_seq += 1
        return f"rx{self.extra_run_seq}"

    def next_waiting_issue_id(self) -> str:
        self.waiting_issue_seq += 1
        return f"wait_is_{self.waiting_issue_seq:04d}"

    def refresh_device_saw(self, device: str, date_str: str) -> dict[str, int]:
        if self.svc is None:
            return dict(self.device_saw.get(device, {"gen": 1, "day": 0}))
        day, _snap = self._fetch_day_cached(device, date_str)
        saw = {"gen": day["gen"], "day": day["version"]}
        self.device_saw[device] = saw
        self.day_ver = day["version"]
        return dict(saw)

    def _last_eff(self, key: tuple[str, ...]) -> datetime | None:
        """The last moment that `key` must stand after: for a child, across all aspects of the day (H36, rule 1)."""
        child_day = key[-2:] if key[0] == "presence" or key[1] == "today" else None
        if key[0] == "run" or child_day is None:
            return self.last_field_eff.get(key)
        times = [
            t for k, t in self.last_field_eff.items()
            if k[0] != "run" and k[-2:] == child_day and (k[0] == "presence" or k[1] == "today")
        ]
        return max(times) if times else None

    def _effective_time(self, pressed_at_dt: datetime, clock_off: int, *, bump_keys: list[tuple[str, ...]] | None = None) -> datetime:
        true_dt = pressed_at_dt + timedelta(seconds=clock_off)
        if true_dt > self.now_dt:
            true_dt = self.now_dt
        eff_dt = true_dt
        if bump_keys:
            for k in bump_keys:
                prev = self._last_eff(k)
                if prev is not None and eff_dt <= prev:
                    eff_dt = prev + timedelta(microseconds=1)
        return eff_dt

    def _bump_keys_for(self, action: str, inp: dict[str, Any]) -> list[tuple[str, ...]]:
        d = inp.get("date", "")
        if action in ("child_absent", "child_back", "came"):
            return [("presence", d, inp["child"])]
        if action == "stop_set":
            return [("stop", inp["scope"], d, inp["child"])]
        if action == "receiver_set":
            return [("receive", inp["scope"], d, inp["child"])]
        if action == "ride_set":
            return [("ride", inp["scope"], d, c) for c in inp["children"]]
        if action == "run_set":
            return [("run", inp["kind"], d, inp["run"])]
        return []

    def send(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        pressed_at: str | None = None,
        device: str = DEVICE,
        line: bool = True,
        clock_off: int = 0,
        saw: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        pid = press_id or self.next_press_id()
        t_str = pressed_at or _iso(self.now_dt)
        pressed_dt = _ts(t_str)
        saw_to_send = dict(saw) if saw is not None else dict(self.device_saw.get(device, {"gen": 1, "day": self.day_ver}))

        if self.svc is None:
            eff_dt = self._effective_time(pressed_dt, clock_off, bump_keys=self._bump_keys_for(action, inp))
            self._record_order(pid, action, inp, was, eff_dt, device=device, line=line, clock_off=clock_off, waiting=False)
            return {"result": "done", "press": pid, "undo": True}

        body = {
            "press": pid,
            "action": action,
            "input": inp,
            "saw": saw_to_send,
            "was": was,
            "proposal": None,
            "line": line,
            "pressed_at": t_str,
            "clock_off": clock_off,
        }
        st, ans = self.svc.request(device, "POST", "/api/press", body, role="head")
        if st != 200:
            raise AssertionError(f"HTTP {st} for {action}: {ans}")
        self._invalidate_day_cache()

        res = ans.get("result")
        if res == "done":
            if "day" in ans:
                self.day_ver = ans["day"]
                self.device_saw[device] = {"gen": saw_to_send["gen"], "day": ans["day"]}
            is_waiting = bool(ans.get("waiting"))
            eff_dt = self._effective_time(
                pressed_dt,
                clock_off,
                bump_keys=self._bump_keys_for(action, inp) if action != "choice_set" else None,
            )
            self._record_order(pid, action, inp, was, eff_dt, device=device, line=line, clock_off=clock_off, waiting=is_waiting)
        elif res == "choose":
            if "day" in ans:
                self.day_ver = ans["day"]
                self.device_saw[device] = {"gen": saw_to_send["gen"], "day": ans["day"]}
            eff_dt = self._effective_time(pressed_dt, clock_off)
            self._record_choose(pid, action, inp, was, eff_dt, ans["conflicts"], device=device)
        return ans

    def _record_choose(
        self,
        pid: str,
        action: str,
        inp: dict[str, Any],
        was: Any,
        eff_dt: datetime,
        conflicts: list[dict[str, Any]],
        *,
        device: str,
    ) -> None:
        orig_action = action
        orig_inp = copy.deepcopy(inp)
        orig_was = copy.deepcopy(was)
        if action == "choice_set":
            # Re-opened choice: close old key(s) and carry forward original press payload.
            old_press = inp["press"]
            old_child = inp.get("child")
            old_aspect = inp.get("aspect")
            old_wd = inp.get("weekday")
            matched_keys = [
                k for k in self.open_choices
                if k[0] == old_press
                and (old_child is None or k[1] == old_child)
                and (old_aspect is None or k[2] == old_aspect)
                and (old_wd is None or k[3] == old_wd)
            ]
            for k in matched_keys:
                info = self.open_choices.pop(k)
                orig_action = info["orig_action"]
                orig_inp = copy.deepcopy(info["orig_inp"])
                orig_was = copy.deepcopy(info["orig_was"])
        for cf in conflicts:
            key = _choice_key(pid, cf.get("child"), cf.get("aspect"), cf.get("weekday"))
            self.open_choices[key] = {
                "press": pid,
                "child": cf.get("child"),
                "way": cf.get("way"),
                "aspect": cf.get("aspect"),
                "weekday": cf.get("weekday"),
                "mine": copy.deepcopy(cf.get("mine")),
                "current": copy.deepcopy(cf.get("current")),
                "orig_action": orig_action,
                "orig_inp": orig_inp,
                "orig_was": orig_was,
                "device": device,
                "at": eff_dt,
            }

    def _record_order(
        self,
        pid: str,
        action: str,
        inp: dict[str, Any],
        was: Any,
        eff_dt: datetime,
        *,
        device: str,
        line: bool,
        clock_off: int,
        waiting: bool,
    ) -> None:
        self.press_device[pid] = device
        self.press_eff_at[pid] = eff_dt
        self.press_line[pid] = line
        self.press_clock_off[pid] = clock_off

        if action == "choice_set":
            p_log_seq = self._next_log_seq(pid)
            self.press_by_id[pid] = {
                "action": action, "input": copy.deepcopy(inp), "was": copy.deepcopy(was), "at": eff_dt,
            }
            target_p = inp["press"]
            t_child = inp.get("child")
            t_aspect = inp.get("aspect")
            t_wd = inp.get("weekday")
            matched_keys = [
                k for k in self.open_choices
                if k[0] == target_p
                and (t_child is None or k[1] == t_child)
                and (t_aspect is None or k[2] == t_aspect)
                and (t_wd is None or k[3] == t_wd)
            ]
            for k in matched_keys:
                info = self.open_choices.pop(k)
                if inp["pick"] == "mine":
                    o_act = info["orig_action"]
                    o_inp = copy.deepcopy(info["orig_inp"])
                    o_was = copy.deepcopy(info["orig_was"])
                    # Ensure choice_set(mine) orders strictly after prior decisions on same field.
                    bkeys = self._bump_keys_for(o_act, o_inp)
                    apply_dt = eff_dt
                    for bk in bkeys:
                        prev = self._last_eff(bk)
                        if prev is not None and apply_dt <= prev:
                            apply_dt = prev + timedelta(microseconds=1)
                    if o_act == "undo":
                        # choice_set(pick="mine") on an offline undo writes a new decision setting
                        # the field to `info["mine"]` (it overrides newer decisions on that field).
                        c_aspect = info.get("aspect")
                        c_child = info.get("child")
                        c_mine = copy.deepcopy(info.get("mine"))
                        c_date = info["orig_inp"].get("date")
                        if c_date is None:
                            t_rec_u = self.press_by_id.get(o_inp["press"])
                            c_date = t_rec_u["input"].get("date", self.active_date) if t_rec_u else self.active_date
                        if c_aspect == "presence" and c_child is not None:
                            synth_act = "child_absent" if c_mine == "absent" else "child_back"
                            synth_inp: dict[str, Any] = {"child": c_child, "date": c_date}
                            self.press_log.append((pid, synth_act, synth_inp, o_was, apply_dt))
                            self.press_by_id[pid] = {"action": synth_act, "input": synth_inp, "was": o_was, "at": apply_dt}
                            self.last_field_eff[("presence", c_date, c_child)] = apply_dt
                        elif c_aspect == "stop" and c_child is not None:
                            synth_inp = {"child": c_child, "way": info.get("way") or "home", "stop": c_mine, "scope": "today", "date": c_date}
                            self.press_log.append((pid, "stop_set", synth_inp, o_was, apply_dt))
                            self.press_by_id[pid] = {"action": "stop_set", "input": synth_inp, "was": o_was, "at": apply_dt}
                            self.last_field_eff[("stop", "today", c_date, c_child)] = apply_dt
                        elif c_aspect == "receiver" and c_child is not None:
                            synth_inp = {"child": c_child, "way": info.get("way") or "home", "receive": c_mine, "scope": "today", "date": c_date}
                            self.press_log.append((pid, "receiver_set", synth_inp, o_was, apply_dt))
                            self.press_by_id[pid] = {"action": "receiver_set", "input": synth_inp, "was": o_was, "at": apply_dt}
                            self.last_field_eff[("receive", "today", c_date, c_child)] = apply_dt
                        elif c_aspect in ("way_home", "way_in") and c_child is not None and isinstance(c_mine, dict):
                            synth_inp = {
                                "children": [c_child], "way": "home" if c_aspect == "way_home" else "in",
                                "mode": c_mine["mode"], "run": c_mine.get("run"), "scope": "today", "date": c_date,
                            }
                            self.press_log.append((pid, "ride_set", synth_inp, o_was, apply_dt))
                            self.press_by_id[pid] = {"action": "ride_set", "input": synth_inp, "was": o_was, "at": apply_dt}
                            self.last_field_eff[("ride", "today", c_date, c_child)] = apply_dt
                        else:
                            target_u = o_inp["press"]
                            self.undone.add(target_u)
                            self.press_log.append((pid, "undo", o_inp, o_was, apply_dt))
                    else:
                        self.press_log.append((pid, o_act, o_inp, o_was, apply_dt))
                        self.press_by_id[pid] = {
                            "action": o_act, "input": o_inp, "was": o_was, "at": apply_dt,
                        }
                        for bk in bkeys:
                            self.last_field_eff[bk] = apply_dt
                    self.accepted_meta.append({
                        "press": pid, "action": o_act, "input": o_inp, "device": device, "at": apply_dt, "undoable": False,
                    })
            return

        if action == "driver_knows" and "issue" in inp:
            iid = inp["issue"]
            self.issue_presses.setdefault(iid, []).append((pid, action))
            if iid not in self.issues:
                p_log_seq = self._next_log_seq(pid)
                self.press_by_id[pid] = {
                    "action": action, "input": copy.deepcopy(inp), "was": copy.deepcopy(was), "at": eff_dt,
                }
                self.waiting_dk.setdefault(iid, []).append((pid, inp["run"], inp["how"], eff_dt, p_log_seq))
                self.accepted_meta.append({
                    "press": pid, "action": action, "input": copy.deepcopy(inp), "device": device, "at": eff_dt, "undoable": True,
                })
                return

        if action == "list_withdrawn":
            p_log_seq = self._next_log_seq(pid)
            self.press_by_id[pid] = {
                "action": action, "input": copy.deepcopy(inp), "was": copy.deepcopy(was), "at": eff_dt,
            }
            for iid in inp["issues"]:
                self.issue_presses.setdefault(iid, []).append((pid, action))
                if iid in self.issues:
                    if self.issues[iid].given_at is None and not self.issues[iid].known:
                        self.issues[iid].withdrawn_at = eff_dt
                else:
                    self.waiting_wd.setdefault(iid, []).append((pid, eff_dt, p_log_seq))
            return

        if action == "list_given" and "issues" in inp:
            p_log_seq = self._next_log_seq(pid)
            self.press_by_id[pid] = {
                "action": action, "input": copy.deepcopy(inp), "was": copy.deepcopy(was), "at": eff_dt,
            }
            for iid in inp["issues"]:
                self.issue_presses.setdefault(iid, []).append((pid, action))
                if iid in self.issues:
                    rec = self.issues[iid]
                    if rec.withdrawn_at is None:
                        rec.given_presses.append((eff_dt, pid))
                        rec.given_at = min(g[0] for g in rec.given_presses)
                else:
                    self.waiting_lg.setdefault(iid, []).append((pid, eff_dt, p_log_seq))
            self.accepted_meta.append({
                "press": pid, "action": action, "input": copy.deepcopy(inp), "device": device, "at": eff_dt, "undoable": True,
            })
            return

        if action == "undo":
            target = inp["press"]
            t_rec = self.press_by_id.get(target)
            if t_rec is not None:
                if t_rec["action"] == "driver_knows" and "issue" in t_rec["input"]:
                    iid = t_rec["input"]["issue"]
                    if iid in self.waiting_dk:
                        self.waiting_dk[iid] = [x for x in self.waiting_dk[iid] if x[0] != target]
                elif t_rec["action"] == "list_given" and "issues" in t_rec["input"]:
                    for iid in t_rec["input"]["issues"]:
                        if iid in self.waiting_lg:
                            self.waiting_lg[iid] = [x for x in self.waiting_lg[iid] if x[0] != target]
            super()._record(pid, action, inp, was, eff_dt)
            self.accepted_meta.append({
                "press": pid, "action": action, "input": copy.deepcopy(inp), "device": device, "at": eff_dt, "undoable": False,
            })
            return

        super()._record(pid, action, inp, was, eff_dt)
        for bk in self._bump_keys_for(action, inp):
            self.last_field_eff[bk] = eff_dt

        if action == "list_handed":
            iid = inp["issue"]
            self.issue_presses.setdefault(iid, []).append((pid, action))
            # Attach any waiting facts for this issue now that it has arrived.
            rec = self.issues[iid]
            wds = self.waiting_wd.pop(iid, [])
            lgs = self.waiting_lg.pop(iid, [])
            dks = self.waiting_dk.pop(iid, [])
            # Point 15c: between waiting given/known and waiting withdrawn, the last pressed holds.
            all_wait: list[tuple[datetime, int, str, Any]] = []
            for w_pid, w_dt, w_seq in wds:
                all_wait.append((w_dt, w_seq, "wd", w_pid))
            for lg_pid, lg_dt, lg_seq in lgs:
                all_wait.append((lg_dt, lg_seq, "lg", lg_pid))
            for dk_pid, dk_run, dk_how, dk_dt, dk_seq in dks:
                all_wait.append((dk_dt, dk_seq, "dk", (dk_pid, dk_run, dk_how)))
            if all_wait:
                all_wait.sort(key=lambda x: (x[0], x[1]))
                last_wds = [x for x in all_wait if x[2] == "wd"]
                last_acks = [x for x in all_wait if x[2] in ("lg", "dk")]
                last_wd = last_wds[-1] if last_wds else None
                last_ack = last_acks[-1] if last_acks else None
                if last_wd is not None and (last_ack is None or (last_wd[0], last_wd[1]) > (last_ack[0], last_ack[1])):
                    rec.withdrawn_at = last_wd[0]
                else:
                    wd_key = (last_wd[0], last_wd[1]) if last_wd is not None else None
                    for ev_dt, ev_seq, ev_kind, ev_val in all_wait:
                        if wd_key is not None and (ev_dt, ev_seq) < wd_key:
                            continue
                        if ev_kind == "lg":
                            rec.given_presses.append((ev_dt, ev_val))
                        elif ev_kind == "dk":
                            dk_pid, dk_run, _dk_how = ev_val
                            if dk_run in rec.runs:
                                van_id = rec.runs[dk_run][0]
                                if van_id:
                                    rec.known.append((van_id, ev_dt, dk_pid))
                    if rec.given_presses:
                        rec.given_at = min(g[0] for g in rec.given_presses)
            self.pending_missing_issues = [pm for pm in self.pending_missing_issues if pm[0] != iid]
        elif action in ("list_given", "driver_knows") and "runs" in inp:
            self.issue_presses.setdefault(pid, []).append((pid, action))
            self.accepted_meta.append({
                "press": pid, "action": action, "input": copy.deepcopy(inp), "device": device, "at": eff_dt, "undoable": True,
            })
        elif action == "run_set" and inp.get("kind") == "extra_run":
            self.extra_run_press[inp["run"]] = pid
            self.accepted_meta.append({
                "press": pid, "action": action, "input": copy.deepcopy(inp), "device": device, "at": eff_dt, "undoable": True,
            })
        elif action in (
            "child_absent", "child_back", "came",
            "ride_set", "stop_set", "receiver_set", "run_set",
        ):
            self.accepted_meta.append({
                "press": pid, "action": action, "input": copy.deepcopy(inp), "device": device, "at": eff_dt, "undoable": True,
            })

    def compute_lists_with_eff(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, RunList]:
        return super().compute_lists(
            at_dt=at_dt,
            at_seq=at_seq,
            undone_at_dt=undone_at_dt,
            target_date=target_date,
            usual_only=usual_only,
        )

    def expected_order_status_on(
        self,
        now_dt: datetime,
        target_date: str,
        *,
        point4_counters: dict[str, int] | None = None,
    ) -> dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str, RunList]]:
        """Like parent `expected_status_on`, plus the expected `RunList` (entries/van/leaves/cancelled)."""
        base = self.expected_status_on(now_dt, target_date, point4_counters=point4_counters)
        cur_lists = self.compute_lists(at_dt=now_dt, target_date=target_date)
        out: dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str, RunList]] = {}
        for rid, (exp_needs, exp_has, exp_missed, exp_vg, place) in base.items():
            rl = cur_lists.get(rid, RunList(van="", leaves="", cancelled=False, entries=frozenset()))
            out[rid] = (exp_needs, exp_has, exp_missed, exp_vg, place, rl)
        return out


def _snap_from_day(day: dict[str, Any]) -> dict[str, Any]:
    runs_snap: dict[str, dict[str, Any]] = {}
    for r in day["runs"]:
        runs_snap[r["run"]] = {
            "van": r["van"],
            "leaves": r["leaves"],
            "cancelled": bool(r["cancelled"]),
            "entries": _entries_summary(_entries_from_service(r["entries"])),
            "has": _has_summary(_has_from_service(r.get("has"))),
            "needs": sorted(set(r["needs"]) - EXCLUDED_NEEDS),
            "missed": bool(r["missed"]),
        }
    vg = sorted(
        (a["run"], a["child"])
        for a in day["attention"]
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None
    )
    return {"runs": runs_snap, "van_gone": vg}


def _snapshot_day_view(tr: OrderWeekTracker, date_str: str) -> dict[str, Any]:
    _day, snap = tr._fetch_day_cached(DEVICE, date_str)
    return snap


def _compare_order(
    tr: OrderWeekTracker,
    date_str: str,
    label: str,
    stats: OrderStats | None,
) -> list[dict[str, Any]]:
    day, _snap = tr._fetch_day_cached(DEVICE, date_str)
    p4 = stats.base.point4 if stats is not None else None
    expected = tr.expected_order_status_on(tr.now_dt, date_str, point4_counters=p4)
    actual_runs = {r["run"]: r for r in day["runs"]}
    actual_vg_by_run: dict[str, set[str]] = {}
    for a in day["attention"]:
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
            actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])

    diffs: list[dict[str, Any]] = []
    for rid in sorted(set(expected) | set(actual_runs)):
        if stats is not None:
            stats.base.comparisons += 1
        if rid not in expected:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "unexpected_run", "expected": False, "actual": True,
            })
            continue
        exp_needs, exp_has, exp_missed, exp_vg, place, exp_rl = expected[rid]
        if stats is not None and exp_needs:
            stats.base.expected_question += 1
        r = actual_runs.get(rid)
        if r is None:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "missing_run", "expected": True, "actual": False,
            })
            continue

        # 1. Entries (plus van/leaves/cancelled)
        act_entries = _entries_from_service(r["entries"])
        if stats is not None:
            stats.entries_checks += 1
        if (
            exp_rl.van != r["van"]
            or exp_rl.leaves != r["leaves"]
            or exp_rl.cancelled != bool(r["cancelled"])
            or exp_rl.entries != act_entries
        ):
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "entries",
                "expected": {
                    "van": exp_rl.van, "leaves": exp_rl.leaves, "cancelled": exp_rl.cancelled,
                    "entries": _entries_summary(exp_rl.entries),
                },
                "actual": {
                    "van": r["van"], "leaves": r["leaves"], "cancelled": bool(r["cancelled"]),
                    "entries": _entries_summary(act_entries),
                },
            })

        # 2. Needs
        act_needs = set(r["needs"]) - EXCLUDED_NEEDS
        act_has = _has_from_service(r.get("has"))
        if exp_needs != act_needs:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "needs", "expected": sorted(exp_needs), "actual": sorted(act_needs),
                "exp_has": _has_summary(exp_has), "act_has": _has_summary(act_has),
            })

        # 3. Has
        if exp_has != act_has:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "has", "expected": _has_summary(exp_has), "actual": _has_summary(act_has),
                "exp_needs": sorted(exp_needs), "act_needs": sorted(act_needs),
            })

        # 4. Missed & van_gone (at/after departure)
        if place in ("on_the_road", "over"):
            act_missed = bool(r["missed"])
            act_vg = frozenset(actual_vg_by_run.get(rid, set()))
            if stats is not None:
                stats.base.missed_checks += 1
                if exp_missed:
                    stats.base.missed_true += 1
                stats.base.van_gone_checks += 1
                if exp_vg:
                    stats.base.van_gone_true += 1
                    stats.base.van_gone_children += len(exp_vg)
            if exp_missed != act_missed:
                diffs.append({
                    "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                    "field": "missed", "expected": exp_missed, "actual": act_missed,
                })
            if exp_vg != act_vg:
                diffs.append({
                    "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                    "field": "van_gone", "expected": sorted(exp_vg), "actual": sorted(act_vg),
                })
    return diffs


@dataclass(frozen=True)
class OrderStep:
    day_date: str
    at_time: str  # HH:MM
    kind: str
    params: dict[str, Any]


def _generate_order_step(
    rng: random.Random,
    tr: OrderWeekTracker,
    day_idx: int,
    day_date: str,
    at_time: str,
    child_ids: list[str],
    *,
    last_kind: str | None,
) -> OrderStep:
    active_today_handed = [
        iss.issue for iss in tr.issues.values()
        if iss.date == day_date and iss.withdrawn_at is None and iss.given_at is None and not iss.known
    ]
    earlier_handed_or_active = [
        iss.issue for iss in tr.issues.values()
        if iss.date < day_date and iss.withdrawn_at is None
    ]
    active_issues = [
        iss.issue for iss in tr.issues.values()
        if iss.date <= day_date and iss.withdrawn_at is None
    ]
    has_open_choices = bool(tr.open_choices)
    has_pending_missing = bool(tr.pending_missing_issues)
    non_last_candidates = [
        m for m in tr.accepted_meta[:-1]
        if m["undoable"] and m["press"] not in tr.undone and m["action"] not in ("undo", "choice_set")
    ]
    came_candidates = [
        m for m in tr.accepted_meta
        if m["action"] == "came" and m["press"] not in tr.undone and m["input"].get("date") == day_date
    ]
    extra_run_candidates = [
        m for m in tr.accepted_meta
        if m["action"] == "run_set" and m["input"].get("kind") == "extra_run"
        and m["press"] not in tr.undone and m["input"].get("date") == day_date
    ]
    dk_creator_candidates = [
        m for m in tr.accepted_meta
        if m["action"] == "driver_knows" and "runs" in m["input"] and m["press"] not in tr.undone
    ]
    lg_creator_candidates = [
        m for m in tr.accepted_meta
        if m["action"] == "list_given" and "runs" in m["input"] and m["press"] not in tr.undone
    ]

    weights: dict[str, int] = {
        # Parent regular presses
        "child_absent": 4,
        "child_back": 4,
        "came": 4,
        "ride_today_other_run": 4,
        "ride_today_self": 3,
        "ride_today_fetched": 3,
        "ride_from_date_other_run": 3,
        "ride_from_date_self": 2,
        "ride_from_date_fetched": 2,
        "stop_today": 4,
        "stop_from_date": 3,
        "receiver_today": 4,
        "receiver_from_date": 3,
        "run_time_today": 3,
        "run_time_usual": 2,
        "run_van_today": 3,
        "run_van_usual": 2,
        "run_cancelled": 3,
        "list_handed": 7,
        "list_given_sent": 9 if active_today_handed else 1,
        "list_given_without_text": 6,
        "list_withdrawn": 6 if active_today_handed else 1,
        "driver_knows_issue": 6 if active_issues else 1,
        "driver_knows_no_text": 5,
        "undo": 4 if tr.last_own_press_id is not None else 0,
        # Order & device presses
        "offline_late_absent": 5,
        "offline_late_stop": 4,
        "second_dev_stale_stop": 6,
        "second_dev_stale_absent": 6,
        "second_dev_stale_ride": 5,
        "choice_set_mine": 10 if has_open_choices else 0,
        "choice_set_current": 7 if has_open_choices else 0,
        "choice_set_reopen": 6 if has_open_choices else 0,
        "extra_run_create": 4,
        "undo_non_last": 6 if non_last_candidates else 0,
        "undo_offline_choice": 8 if non_last_candidates else 0,
        "undo_came": 14 if came_candidates else 0,
        "undo_extra_run": 14 if extra_run_candidates else 0,
        "undo_chained": 6 if len(tr.accepted_meta) >= 2 else 0,
        "dk_missing_issue": 6 if day_idx < len(MONDAYS) else 0,
        "wd_missing_issue": 6 if day_idx < len(MONDAYS) else 0,
        "lg_missing_issue": 6 if day_idx < len(MONDAYS) else 0,
        "lg_earlier_day": 8 if earlier_handed_or_active else 0,
        "lg_multi_issues": 7 if len(active_issues) >= 2 else 0,
        "list_handed_waiting": 14 if has_pending_missing else 0,
        "dk_creator_then_2nd_undo": 5 if (day_idx >= 0) else 0,
        "lg_creator_then_2nd_undo": 5 if (day_idx >= 0) else 0,
    }
    if last_kind in ("undo", "undo_non_last", "undo_offline_choice", "undo_came", "undo_extra_run", "undo_chained"):
        weights["undo"] = 1

    kinds = list(ALL_PRESS_KINDS)
    w_vals = [weights[k] for k in kinds]
    kind = rng.choices(kinds, weights=w_vals, k=1)[0]
    cid = rng.choice(child_ids)
    rid = rng.choice(RUN_IDS)
    future_date = rng.choice(MONDAYS[day_idx:])
    params: dict[str, Any] = {}

    # Base press kinds
    if kind in ("child_absent", "child_back", "came"):
        params = {"child": cid}
    elif kind in ("ride_today_other_run", "ride_from_date_other_run"):
        params = {
            "child": cid, "run": rng.choice(RUN_IDS), "stop": rng.choice(STOPS),
            "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1), "from_date": future_date,
        }
    elif kind in ("ride_today_self", "ride_today_fetched", "ride_from_date_self", "ride_from_date_fetched"):
        params = {"child": cid, "from_date": future_date}
    elif kind in ("stop_today", "stop_from_date"):
        params = {"child": cid, "stop": rng.choice(STOPS), "from_date": future_date}
    elif kind in ("receiver_today", "receiver_from_date"):
        params = {
            "child": cid, "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1), "from_date": future_date,
        }
    elif kind in ("run_time_today", "run_time_usual"):
        leaves, ends = rng.choice(LEAVE_CHOICES)
        params = {"run": rid, "leaves": leaves, "ends": ends, "from_date": future_date}
    elif kind in ("run_van_today", "run_van_usual"):
        params = {"run": rid, "van": rng.choice(VANS), "from_date": future_date}
    elif kind == "run_cancelled":
        params = {"run": rid}
    elif kind == "list_handed":
        params = {"runs": [rid] if rng.random() < 0.7 else list(RUN_IDS)}
    elif kind in ("list_given_sent", "list_withdrawn"):
        params = {"issue_ref": rng.choice(active_today_handed) if active_today_handed else "missing"}
    elif kind == "list_given_without_text":
        params = {"runs": [rid] if rng.random() < 0.75 else list(RUN_IDS)}
    elif kind == "driver_knows_issue":
        how = rng.choice(["he_answered", "i_called"])
        if active_issues:
            iid = rng.choice(active_today_handed) if (active_today_handed and rng.random() < 0.55) else rng.choice(active_issues)
            params = {"issue_ref": iid, "run": rng.choice(list(tr.issues[iid].runs.keys())), "how": how}
        else:
            params = {"issue_ref": "missing", "run": rid, "how": how}
    elif kind == "driver_knows_no_text":
        params = {"runs": [rid] if rng.random() < 0.8 else list(RUN_IDS), "how": rng.choice(["he_answered", "i_called"])}
    elif kind == "undo":
        params = {}
    # Order & device press kinds
    elif kind == "offline_late_absent":
        # Row 6: line=False, pressed_at >24h old (up to 7 days back), non-zero clock_off
        hours_back = rng.choice([25, 36, 72, 168])
        clock_off = rng.choice([-1800, -300, -120, 60, 180, 600, 1800])
        params = {"child": cid, "hours_back": hours_back, "clock_off": clock_off, "device": rng.choice(DEVICES)}
    elif kind == "offline_late_stop":
        hours_back = rng.choice([25, 48, 120])
        clock_off = rng.choice([-1800, -180, 90, 300, 1800])
        params = {"child": cid, "stop": rng.choice(STOPS), "hours_back": hours_back, "clock_off": clock_off, "device": rng.choice(DEVICES)}
    elif kind == "second_dev_stale_stop":
        params = {
            "child": cid,
            "stop1": rng.choice(STOPS),
            "stop2": rng.choice(STOPS),
            "line": rng.choice([True, False]),
            "dev1": DEVICE,
            "dev2": DEVICE_PC,
        }
    elif kind == "second_dev_stale_absent":
        params = {
            "child": cid,
            "line": rng.choice([True, False]),
            "dev1": DEVICE,
            "dev2": DEVICE_PC,
        }
    elif kind == "second_dev_stale_ride":
        params = {
            "child": cid,
            "run1": rng.choice(RUN_IDS),
            "mode2": rng.choice(["self", "fetched", "run"]),
            "run2": rng.choice(RUN_IDS),
            "line": rng.choice([True, False]),
            "dev1": DEVICE,
            "dev2": DEVICE_PC,
        }
    elif kind in ("choice_set_mine", "choice_set_current", "choice_set_reopen"):
        key = rng.choice(list(tr.open_choices.keys()))
        params = {"choice_key": key, "device": rng.choice(DEVICES)}
    elif kind == "extra_run_create":
        leaves, ends = rng.choice(LEAVE_CHOICES)
        params = {"van": rng.choice(VANS), "leaves": leaves, "ends": ends, "attach_child": rng.choice([None, cid])}
    elif kind == "undo_offline_choice":
        # Prefer a press whose field was subsequently written by another press so open_choice is actually created.
        pick = rng.choice(non_last_candidates)
        same_field_overwritten = []
        for idx, m in enumerate(tr.accepted_meta[:-1]):
            if not (m["undoable"] and m["press"] not in tr.undone and m["action"] in ("child_absent", "child_back", "stop_set", "receiver_set", "ride_set")):
                continue
            bk = set(tr._bump_keys_for(m["action"], m["input"]))
            if any(
                bk & set(tr._bump_keys_for(m2["action"], m2["input"]))
                and m2["press"] not in tr.undone
                for m2 in tr.accepted_meta[idx + 1:]
            ):
                same_field_overwritten.append(m)
        if same_field_overwritten:
            pick = rng.choice(same_field_overwritten)
        params = {"target_press": pick["press"], "device": rng.choice(DEVICES)}
    elif kind == "undo_non_last":
        pick = rng.choice(non_last_candidates)
        params = {"target_press": pick["press"], "device": rng.choice(DEVICES)}
    elif kind == "undo_non_last":
        pick = rng.choice(non_last_candidates)
        params = {"target_press": pick["press"], "device": rng.choice(DEVICES)}
    elif kind == "undo_came":
        pick = rng.choice(came_candidates)
        params = {"target_press": pick["press"], "device": rng.choice(DEVICES)}
    elif kind == "undo_extra_run":
        pick = rng.choice(extra_run_candidates)
        params = {"target_press": pick["press"], "device": rng.choice(DEVICES)}
    elif kind == "undo_chained":
        params = {"child": cid, "stop": rng.choice(STOPS), "device": rng.choice(DEVICES)}
    elif kind in ("dk_missing_issue", "wd_missing_issue", "lg_missing_issue"):
        params = {"run": rid, "how": rng.choice(["he_answered", "i_called"]), "device": rng.choice(DEVICES)}
    elif kind == "lg_earlier_day":
        params = {"issue_ref": rng.choice(earlier_handed_or_active), "device": rng.choice(DEVICES)}
    elif kind == "lg_multi_issues":
        k = min(len(active_issues), rng.choice([2, 3]))
        params = {"issue_refs": rng.sample(active_issues, k), "include_missing": rng.random() < 0.3, "device": rng.choice(DEVICES)}
    elif kind == "list_handed_waiting":
        iid, w_date, w_kind, w_runs = rng.choice(tr.pending_missing_issues)
        params = {"issue_id": iid, "issue_date": w_date, "runs": w_runs, "device": rng.choice(DEVICES), "line": rng.choice([True, False])}
    elif kind in ("dk_creator_then_2nd_undo", "lg_creator_then_2nd_undo"):
        params = {
            "run": rid,
            "how": rng.choice(["he_answered", "i_called"]),
            "second_action": rng.choice(["driver_knows", "list_given"]),
            "line": rng.choice([True, False]),
            "device1": DEVICE,
            "device2": DEVICE_PC,
        }

    return OrderStep(day_date=day_date, at_time=at_time, kind=kind, params=params)


def _execute_base_kind(
    tr: OrderWeekTracker,
    step: OrderStep,
    issue_id_map: dict[str, str],
    stats: OrderStats | None,
) -> tuple[bool, str, str]:
    kind = step.kind
    p = step.params
    d = step.day_date
    step_dt = _ts(f"{d}T{step.at_time}:00+09:00")
    call: tuple[str, dict[str, Any], Any] | None = None

    if kind == "child_absent":
        call = ("child_absent", {"child": p["child"], "date": d}, _current_presence(tr, d, p["child"]))
    elif kind == "child_back":
        call = ("child_back", {"child": p["child"], "date": d}, _current_presence(tr, d, p["child"]))
    elif kind == "came":
        call = ("came", {"child": p["child"], "date": d}, None)
    elif kind in ("ride_today_other_run", "ride_from_date_other_run"):
        cid = p["child"]
        scope = "today" if kind == "ride_today_other_run" else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        gs = _child_guardians(tr, cid)
        recv = {"kind": "call", "who": gs[p["guardian_idx"] % len(gs)]} if p["receive_kind"] == "call" else {"kind": p["receive_kind"]}
        inp: dict[str, Any] = {
            "children": [cid], "way": "home", "mode": "run",
            "run": p["run"], "stop": p["stop"], "receive": recv, "scope": scope, "date": date_arg,
        }
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        call = ("ride_set", inp, [was_item])
    elif kind in ("ride_today_self", "ride_today_fetched", "ride_from_date_self", "ride_from_date_fetched"):
        cid = p["child"]
        mode = "self" if "self" in kind else "fetched"
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        inp = {"children": [cid], "way": "home", "mode": mode, "scope": scope, "date": date_arg}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        call = ("ride_set", inp, [was_item])
    elif kind in ("stop_today", "stop_from_date"):
        cid = p["child"]
        scope = "today" if kind == "stop_today" else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        inp = {"child": cid, "way": "home", "stop": p["stop"], "scope": scope, "date": date_arg}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        call = ("stop_set", inp, was_item["stop"])
    elif kind in ("receiver_today", "receiver_from_date"):
        cid = p["child"]
        scope = "today" if kind == "receiver_today" else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        gs = _child_guardians(tr, cid)
        recv = {"kind": "call", "who": gs[p["guardian_idx"] % len(gs)]} if p["receive_kind"] == "call" else {"kind": p["receive_kind"]}
        inp = {"child": cid, "way": "home", "receive": recv, "scope": scope, "date": date_arg}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        call = ("receiver_set", inp, was_item["receive"])
    elif kind in ("run_time_today", "run_time_usual"):
        rid = p["run"]
        is_usual = kind == "run_time_usual"
        date_arg = p["from_date"] if is_usual else d
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_arg, usual_only=is_usual)
        if rid in cur_runs:
            cur_van, cur_leaves, cur_ends, cur_canc = cur_runs[rid]
            was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_canc}
            inp = {"run": rid, "kind": "usual" if is_usual else "time_today", "date": date_arg, "van": cur_van, "way": "home", "leaves": p["leaves"], "ends": p["ends"]}
            if is_usual:
                inp["period"] = PERIOD
                inp["weekday"] = WEEKDAY
            call = ("run_set", inp, was)
    elif kind in ("run_van_today", "run_van_usual"):
        rid = p["run"]
        is_usual = kind == "run_van_usual"
        date_arg = p["from_date"] if is_usual else d
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_arg, usual_only=is_usual)
        if rid in cur_runs:
            cur_van, cur_leaves, cur_ends, cur_canc = cur_runs[rid]
            was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_canc}
            inp = {"run": rid, "kind": "usual" if is_usual else "time_today", "date": date_arg, "van": p["van"], "way": "home", "leaves": cur_leaves, "ends": cur_ends}
            if is_usual:
                inp["period"] = PERIOD
                inp["weekday"] = WEEKDAY
            call = ("run_set", inp, was)
    elif kind == "run_cancelled":
        rid = p["run"]
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        if rid in cur_runs:
            cur_van, cur_leaves, cur_ends, cur_canc = cur_runs[rid]
            was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_canc}
            inp = {"run": rid, "kind": "cancelled", "date": d, "van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends}
            call = ("run_set", inp, was)
    elif kind == "list_handed":
        rm, ents = tr.issue_entries_input(p["runs"], date_str=d)
        iid = tr.next_issue_id("is")
        call = ("list_handed", {"issue": iid, "date": d, "runs": rm, "entries": ents, "text": f"t_{iid}"}, None)
    elif kind == "list_given_sent":
        ref = issue_id_map.get(p["issue_ref"])
        if ref and ref in tr.issues:
            call = ("list_given", {"issues": [ref]}, None)
    elif kind == "list_withdrawn":
        ref = issue_id_map.get(p["issue_ref"])
        if ref and ref in tr.issues:
            call = ("list_withdrawn", {"issues": [ref]}, None)
    elif kind == "list_given_without_text":
        rm, ents = tr.issue_entries_input(p["runs"], date_str=d)
        call = ("list_given", {"date": d, "runs": rm, "entries": ents, "without_text": True}, None)
    elif kind == "driver_knows_issue":
        ref = issue_id_map.get(p["issue_ref"])
        if ref and ref in tr.issues:
            call = ("driver_knows", {"issue": ref, "run": p["run"], "how": p["how"]}, None)
    elif kind == "driver_knows_no_text":
        rm, ents = tr.issue_entries_input(p["runs"], date_str=d)
        call = ("driver_knows", {"date": d, "runs": rm, "entries": ents, "how": p["how"]}, None)
    elif kind == "undo":
        if tr.last_own_press_id is not None:
            call = ("undo", {"press": tr.last_own_press_id}, None)

    if call is None:
        if stats is not None:
            stats.refused[kind] += 1
        return False, "skipped", "precondition_missing"

    action, inp, was = call
    before = _snapshot_day_view(tr, d)
    pid = tr.next_press_id("p")
    saw = tr.refresh_device_saw(DEVICE, d)
    ans = tr.send(action, inp, was=was, press_id=pid, pressed_at=_iso(step_dt), device=DEVICE, line=True, saw=saw)
    res = ans.get("result", "")
    if res == "done":
        if stats is not None:
            stats.accepted[kind] += 1
        if action == "list_handed":
            orig_ref = step.params.get("created_ref")
            issue_id_map[orig_ref or inp["issue"]] = inp["issue"]
        elif action in ("list_given", "driver_knows") and "runs" in inp:
            orig_ref = step.params.get("created_ref")
            issue_id_map[orig_ref or pid] = pid
        tr.last_own_press_id = pid if ans.get("undo") else None
        tr.accepted_presses.append(pid)
        return True, "done", f"{action}({pid}) {inp}"
    if res == "refused":
        after = _snapshot_day_view(tr, d)
        if stats is not None:
            stats.noop_checks += 1
        if before != after:
            raise AssertionError(f"refused press {action}({pid}) mutated day view!\nbefore={before}\nafter={after}")
    if stats is not None:
        stats.refused[kind] += 1
    return False, f"{res}:{ans.get('code', '')}", f"{action} {inp}"


def _check_noop(tr: OrderWeekTracker, date_str: str, before: dict[str, Any], label: str, stats: OrderStats | None) -> list[dict[str, Any]]:
    after = _snapshot_day_view(tr, date_str)
    if stats is not None:
        stats.noop_checks += 1
    if before != after:
        return [{
            "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": "*",
            "field": "noop_violated", "expected": before, "actual": after,
        }]
    return []


def _execute_order_step(
    tr: OrderWeekTracker,
    step: OrderStep,
    issue_id_map: dict[str, str],
    stats: OrderStats | None,
) -> tuple[bool, str, str, list[dict[str, Any]]]:
    kind = step.kind
    if kind in BASE_PRESS_KINDS:
        ok, res, det = _execute_base_kind(tr, step, issue_id_map, stats)
        return ok, res, det, []

    p = step.params
    d = step.day_date
    step_dt = _ts(f"{d}T{step.at_time}:00+09:00")
    diffs: list[dict[str, Any]] = []

    if kind == "offline_late_absent":
        # Row 6: line=False, pressed_at >24h old, clock_off != 0
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        pressed_dt = step_dt - timedelta(hours=p["hours_back"])
        was = _current_presence(tr, d, p["child"])
        pid = tr.next_press_id("p")
        before = _snapshot_day_view(tr, d)
        ans = tr.send(
            "child_absent", {"child": p["child"], "date": d},
            was=was, press_id=pid, pressed_at=_iso(pressed_dt),
            device=dev, line=False, clock_off=p["clock_off"], saw=saw,
        )
        res = ans.get("result", "")
        if res == "done":
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(6, "6_late_24h")
                if p["clock_off"] != 0:
                    stats.subcases["6_clock_off"] += 1
            return True, "done", f"child_absent({pid},line=False,pressed_at={_iso(pressed_dt)},clock_off={p['clock_off']})", diffs
        if res in ("refused", "choose"):
            diffs.extend(_check_noop(tr, d, before, f"noop:{kind}", stats))
        if stats is not None:
            stats.refused[kind] += 1
        return False, f"{res}:{ans.get('code', '')}", f"offline_late_absent {p}", diffs

    if kind == "offline_late_stop":
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        pressed_dt = step_dt - timedelta(hours=p["hours_back"])
        was = _exact_ride_was(tr, d, p["child"], "today")["stop"]
        pid = tr.next_press_id("p")
        before = _snapshot_day_view(tr, d)
        ans = tr.send(
            "stop_set", {"child": p["child"], "way": "home", "stop": p["stop"], "scope": "today", "date": d},
            was=was, press_id=pid, pressed_at=_iso(pressed_dt),
            device=dev, line=False, clock_off=p["clock_off"], saw=saw,
        )
        res = ans.get("result", "")
        if res == "done":
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(6, "6_late_24h")
                if p["clock_off"] != 0:
                    stats.subcases["6_clock_off"] += 1
            return True, "done", f"stop_set({pid},line=False,pressed_at={_iso(pressed_dt)},clock_off={p['clock_off']})", diffs
        if res in ("refused", "choose"):
            diffs.extend(_check_noop(tr, d, before, f"noop:{kind}", stats))
        if stats is not None:
            stats.refused[kind] += 1
        return False, f"{res}:{ans.get('code', '')}", f"offline_late_stop {p}", diffs

    if kind in ("second_dev_stale_stop", "second_dev_stale_absent", "second_dev_stale_ride"):
        # Row 7: dev1 refreshes & writes; dev2 writes with stale saw & stale was.
        dev1, dev2 = p["dev1"], p["dev2"]
        stale_saw = tr.refresh_device_saw(dev2, d)
        tr.device_saw[dev1] = dict(stale_saw)
        cid = p["child"]

        if kind == "second_dev_stale_stop":
            old_stop = _exact_ride_was(tr, d, cid, "today")["stop"]
            s1 = p["stop1"]
            s2 = p["stop2"]
            if s1 == old_stop:
                s1 = next(s for s in STOPS if s != old_stop)
            if s2 in (old_stop, s1):
                s2 = next(s for s in STOPS if s not in (old_stop, s1))
            p1 = tr.next_press_id("p")
            a1 = tr.send(
                "stop_set", {"child": cid, "way": "home", "stop": s1, "scope": "today", "date": d},
                was=old_stop, press_id=p1, pressed_at=_iso(step_dt), device=dev1, line=True, saw=stale_saw,
            )
            if a1.get("result") != "done":
                if stats is not None:
                    stats.refused[kind] += 1
                return False, f"dev1_{a1.get('result')}", "second_dev_stale_stop", diffs
            before = _snapshot_day_view(tr, d)
            p2 = tr.next_press_id("p")
            t2 = step_dt + timedelta(seconds=1)
            tr.set_time(_iso(t2))
            a2 = tr.send(
                "stop_set", {"child": cid, "way": "home", "stop": s2, "scope": "today", "date": d},
                was=old_stop, press_id=p2, pressed_at=_iso(t2),
                device=dev2, line=p["line"], saw=stale_saw,
            )
            desc = f"stop_set dev1({p1}:{old_stop}->{s1}) dev2({p2}:{old_stop}->{s2},line={p['line']})->{a2.get('result')}"
        elif kind == "second_dev_stale_absent":
            old_pres = _current_presence(tr, d, cid)
            act1 = "child_absent" if old_pres != "absent" else "child_back"
            act2 = "child_back" if act1 == "child_absent" else "child_absent"
            p1 = tr.next_press_id("p")
            a1 = tr.send(
                act1, {"child": cid, "date": d},
                was=old_pres, press_id=p1, pressed_at=_iso(step_dt), device=dev1, line=True, saw=stale_saw,
            )
            if a1.get("result") != "done":
                if stats is not None:
                    stats.refused[kind] += 1
                return False, f"dev1_{a1.get('result')}", "second_dev_stale_absent", diffs
            before = _snapshot_day_view(tr, d)
            p2 = tr.next_press_id("p")
            t2 = step_dt + timedelta(seconds=1)
            tr.set_time(_iso(t2))
            a2 = tr.send(
                act2, {"child": cid, "date": d},
                was=old_pres, press_id=p2, pressed_at=_iso(t2),
                device=dev2, line=p["line"], saw=stale_saw,
            )
            desc = f"pres dev1({p1}:{act1}) dev2({p2}:{act2},line={p['line']})->{a2.get('result')}"
        else:
            was_item = _exact_ride_was(tr, d, cid, "today")
            cur_mode, cur_run = was_item["mode"], was_item["run"]
            if cur_mode == "run" and cur_run in RUN_IDS:
                r1 = next(r for r in RUN_IDS if r != cur_run)
            else:
                r1 = p["run1"]
            p1 = tr.next_press_id("p")
            a1 = tr.send(
                "ride_set",
                {"children": [cid], "way": "home", "mode": "run", "run": r1, "scope": "today", "date": d},
                was=[was_item], press_id=p1, pressed_at=_iso(step_dt), device=dev1, line=True, saw=stale_saw,
            )
            if a1.get("result") != "done":
                if stats is not None:
                    stats.refused[kind] += 1
                return False, f"dev1_{a1.get('result')}", "second_dev_stale_ride", diffs
            before = _snapshot_day_view(tr, d)
            p2 = tr.next_press_id("p")
            t2 = step_dt + timedelta(seconds=1)
            tr.set_time(_iso(t2))
            mode2 = p["mode2"]
            run2 = p["run2"]
            if mode2 == "run" and run2 == r1:
                run2 = next(r for r in RUN_IDS if r != r1)
            inp2: dict[str, Any] = {"children": [cid], "way": "home", "mode": mode2, "scope": "today", "date": d}
            if mode2 == "run":
                inp2["run"] = run2
            a2 = tr.send(
                "ride_set", inp2,
                was=[was_item], press_id=p2, pressed_at=_iso(t2),
                device=dev2, line=p["line"], saw=stale_saw,
            )
            desc = f"ride dev1({p1}:{r1}) dev2({p2}:{mode2},line={p['line']})->{a2.get('result')}"

        res2 = a2.get("result", "")
        if res2 in ("choose", "refused"):
            diffs.extend(_check_noop(tr, d, before, f"noop:{kind}", stats))
            if stats is not None:
                stats.accepted[kind] += 1
                if res2 == "choose":
                    stats.bump_row(7, "7_second_dev_stale_choose")
                    stats.bump_row(8, "8_choice_create")
                else:
                    stats.bump_row(7, "7_second_dev_stale_refused")
            return True, res2, desc, diffs
        if stats is not None:
            stats.refused[kind] += 1
        return False, res2, desc, diffs

    if kind in ("choice_set_mine", "choice_set_current", "choice_set_reopen"):
        key = p["choice_key"]
        info = tr.open_choices.get(key)
        if info is None:
            if stats is not None:
                stats.refused[kind] += 1
            return False, "skipped", "choice_missing", diffs
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        pick = "current" if kind == "choice_set_current" else "mine"
        cs_inp: dict[str, Any] = {
            "press": info["press"], "child": info["child"], "aspect": info["aspect"], "pick": pick,
        }
        if info["weekday"] is not None:
            cs_inp["weekday"] = info["weekday"]
        cur_was = _pick_child_was_for_aspect(tr, d, info["orig_action"], info["orig_inp"])
        if kind == "choice_set_reopen":
            # Force stale was to re-open the choice!
            if info["aspect"] == "stop":
                cs_was: Any = "st_stale_other"
            elif info["aspect"] == "presence":
                cs_was = "absent" if cur_was != "absent" else "none"
            elif info["aspect"] == "way_home":
                cs_was = {"mode": "fetched", "run": None} if cur_was != {"mode": "fetched", "run": None} else {"mode": "self", "run": None}
            else:
                cs_was = {"kind": "not_known"} if cur_was != {"kind": "not_known"} else {"kind": "alone"}
        else:
            cs_was = cur_was
        before = _snapshot_day_view(tr, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "choice_set", cs_inp, was=cs_was, press_id=pid,
            pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        res = ans.get("result", "")
        if stats is not None:
            stats.choice_checks += 1
        if res == "done":
            if pick == "current":
                diffs.extend(_check_noop(tr, d, before, "noop:choice_set_current", stats))
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(8, "8_choice_set_current" if pick == "current" else "8_choice_set_mine")
            return True, "done", f"choice_set({pid},{info['press']},pick={pick},was={cs_was})", diffs
        if res == "choose":
            diffs.extend(_check_noop(tr, d, before, "noop:choice_set_reopen", stats))
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(8, "8_choice_reopen")
            return True, "choose", f"choice_set_reopen({pid},{info['press']},was={cs_was})", diffs
        diffs.extend(_check_noop(tr, d, before, f"noop:{kind}", stats))
        if stats is not None:
            stats.refused[kind] += 1
        return False, f"{res}:{ans.get('code', '')}", f"choice_set({info['press']})", diffs

    if kind == "extra_run_create":
        xrid = tr.next_extra_run_id()
        saw = tr.refresh_device_saw(DEVICE, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "run_set",
            {
                "run": xrid, "kind": "extra_run", "date": d, "van": p["van"],
                "way": "home", "leaves": p["leaves"], "ends": p["ends"],
            },
            was=None, press_id=pid, pressed_at=_iso(step_dt), device=DEVICE, line=True, saw=saw,
        )
        if ans.get("result") != "done":
            if stats is not None:
                stats.refused[kind] += 1
            return False, ans.get("result", ""), f"extra_run({xrid})", diffs
        detail = f"extra_run({pid},{xrid})"
        if p.get("attach_child") is not None:
            cid = p["attach_child"]
            was_item = _exact_ride_was(tr, d, cid, "today")
            p2 = tr.next_press_id("p")
            t2 = step_dt + timedelta(seconds=1)
            tr.set_time(_iso(t2))
            a2 = tr.send(
                "ride_set",
                {"children": [cid], "way": "home", "mode": "run", "run": xrid, "scope": "today", "date": d},
                was=[was_item], press_id=p2, pressed_at=_iso(t2),
                device=DEVICE, line=True, saw=tr.device_saw[DEVICE],
            )
            detail += f"+ride({p2}->{a2.get('result')})"
        if stats is not None:
            stats.accepted[kind] += 1
        return True, "done", detail, diffs

    if kind in ("undo_non_last", "undo_offline_choice", "undo_came", "undo_extra_run"):
        target = p["target_press"]
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        line = False if kind == "undo_offline_choice" else True
        before = _snapshot_day_view(tr, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "undo", {"press": target}, was=None, press_id=pid,
            pressed_at=_iso(step_dt), device=dev, line=line, saw=saw,
        )
        res = ans.get("result", "")
        if res == "done":
            if stats is not None:
                stats.accepted[kind] += 1
                if kind == "undo_non_last":
                    stats.bump_row(17, "17_undo_non_last")
                elif kind == "undo_came":
                    stats.bump_row(17, "17_undo_came")
                elif kind == "undo_extra_run":
                    stats.bump_row(17, "17_undo_extra_run")
            return True, "done", f"{kind}({pid},target={target})", diffs
        diffs.extend(_check_noop(tr, d, before, f"noop:{kind}", stats))
        if res == "choose" and kind == "undo_offline_choice":
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(17, "17_undo_open_choice")
                stats.bump_row(8, "8_choice_create")
            return True, "choose", f"undo_offline_choice({pid},target={target})", diffs
        if res == "refused":
            if stats is not None:
                stats.accepted[kind] += 1
                if kind == "undo_non_last":
                    stats.bump_row(17, "17_undo_non_last")
                elif kind == "undo_extra_run":
                    stats.bump_row(17, "17_undo_extra_run")
            return True, f"refused:{ans.get('code', '')}", f"{kind}({pid},target={target})", diffs
        if stats is not None:
            stats.refused[kind] += 1
        return False, res, f"{kind}({pid},target={target})", diffs

    if kind == "undo_chained":
        # Row 17: p1=stop_set, p2=child_absent, undo(p2), undo(p1)
        cid = p["child"]
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        old_stop = _exact_ride_was(tr, d, cid, "today")["stop"]
        new_stop = p["stop"] if p["stop"] != old_stop else next(s for s in STOPS if s != old_stop)
        p1 = tr.next_press_id("p")
        a1 = tr.send(
            "stop_set", {"child": cid, "way": "home", "stop": new_stop, "scope": "today", "date": d},
            was=old_stop, press_id=p1, pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        if a1.get("result") != "done":
            if stats is not None:
                stats.refused[kind] += 1
            return False, f"p1_{a1.get('result')}", "undo_chained", diffs
        old_pres = _current_presence(tr, d, cid)
        p2 = tr.next_press_id("p")
        t2 = step_dt + timedelta(seconds=1)
        tr.set_time(_iso(t2))
        a2 = tr.send(
            "child_absent" if old_pres != "absent" else "child_back",
            {"child": cid, "date": d},
            was=old_pres, press_id=p2, pressed_at=_iso(t2),
            device=dev, line=True, saw=tr.device_saw[dev],
        )
        if a2.get("result") != "done":
            if stats is not None:
                stats.refused[kind] += 1
            return False, f"p2_{a2.get('result')}", "undo_chained", diffs
        u2 = tr.next_press_id("p")
        t3 = step_dt + timedelta(seconds=2)
        tr.set_time(_iso(t3))
        au2 = tr.send("undo", {"press": p2}, press_id=u2, pressed_at=_iso(t3), device=dev, line=True, saw=tr.device_saw[dev])
        u1 = tr.next_press_id("p")
        t4 = step_dt + timedelta(seconds=3)
        tr.set_time(_iso(t4))
        au1 = tr.send("undo", {"press": p1}, press_id=u1, pressed_at=_iso(t4), device=dev, line=True, saw=tr.device_saw[dev])
        if au2.get("result") == "done" and au1.get("result") == "done":
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(17, "17_undo_chained")
            return True, "done", f"undo_chained({p1},{p2},{u2},{u1})", diffs
        if stats is not None:
            stats.refused[kind] += 1
        return False, f"u2={au2.get('result')},u1={au1.get('result')}", "undo_chained", diffs

    if kind == "dk_missing_issue":
        # Row 18: driver_knows on missing issue -> waiting=True, changes nothing
        iid = tr.next_waiting_issue_id()
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        before = _snapshot_day_view(tr, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "driver_knows", {"issue": iid, "run": p["run"], "how": p["how"]},
            press_id=pid, pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        if stats is not None:
            stats.waiting_checks += 1
        if ans.get("result") == "done" and ans.get("waiting") is True:
            diffs.extend(_check_noop(tr, d, before, "noop:dk_missing_issue", stats))
            tr.pending_missing_issues.append((iid, d, "dk", [p["run"]]))
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(18, "18_dk_missing_waiting")
            return True, "waiting", f"driver_knows({pid},missing={iid},run={p['run']})", diffs
        diffs.append({
            "date": d, "at": _iso(tr.now_dt), "label": "dk_missing_issue", "run": p["run"],
            "field": "waiting_flag", "expected": True, "actual": ans.get("waiting"),
        })
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(ans), f"dk_missing_issue({iid})", diffs

    if kind == "wd_missing_issue":
        # Row 19: list_withdrawn on missing issue -> waiting=True, changes nothing
        iid = tr.next_waiting_issue_id()
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        before = _snapshot_day_view(tr, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "list_withdrawn", {"issues": [iid]},
            press_id=pid, pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        if stats is not None:
            stats.waiting_checks += 1
        if ans.get("result") == "done" and ans.get("waiting") is True:
            diffs.extend(_check_noop(tr, d, before, "noop:wd_missing_issue", stats))
            tr.pending_missing_issues.append((iid, d, "wd", [p["run"]]))
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(19, "19_wd_missing_waiting")
            return True, "waiting", f"list_withdrawn({pid},missing={iid})", diffs
        diffs.append({
            "date": d, "at": _iso(tr.now_dt), "label": "wd_missing_issue", "run": p["run"],
            "field": "waiting_flag", "expected": True, "actual": ans.get("waiting"),
        })
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(ans), f"wd_missing_issue({iid})", diffs

    if kind == "lg_missing_issue":
        # Row 20: list_given on missing issue -> waiting=True, changes nothing
        iid = tr.next_waiting_issue_id()
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        before = _snapshot_day_view(tr, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "list_given", {"issues": [iid]},
            press_id=pid, pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        if stats is not None:
            stats.waiting_checks += 1
        if ans.get("result") == "done" and ans.get("waiting") is True:
            diffs.extend(_check_noop(tr, d, before, "noop:lg_missing_issue", stats))
            tr.pending_missing_issues.append((iid, d, "lg", [p["run"]]))
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(20, "20_lg_missing_waiting")
            return True, "waiting", f"list_given({pid},missing={iid})", diffs
        diffs.append({
            "date": d, "at": _iso(tr.now_dt), "label": "lg_missing_issue", "run": p["run"],
            "field": "waiting_flag", "expected": True, "actual": ans.get("waiting"),
        })
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(ans), f"lg_missing_issue({iid})", diffs

    if kind == "lg_earlier_day":
        ref = issue_id_map.get(p["issue_ref"]) or p["issue_ref"]
        if ref not in tr.issues:
            if stats is not None:
                stats.refused[kind] += 1
            return False, "skipped", "earlier_issue_missing", diffs
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "list_given", {"issues": [ref]},
            press_id=pid, pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        if ans.get("result") == "done":
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(20, "20_lg_earlier_day")
            return True, "done", f"list_given_earlier({pid},{ref})", diffs
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(ans), f"lg_earlier_day({ref})", diffs

    if kind == "lg_multi_issues":
        refs = [issue_id_map.get(r) or r for r in p["issue_refs"]]
        refs = [r for r in refs if r in tr.issues]
        if len(refs) < 2:
            if stats is not None:
                stats.refused[kind] += 1
            return False, "skipped", "multi_issues_missing", diffs
        miss_id: str | None = None
        if p.get("include_missing"):
            miss_id = tr.next_waiting_issue_id()
            refs.append(miss_id)
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        pid = tr.next_press_id("p")
        ans = tr.send(
            "list_given", {"issues": refs},
            press_id=pid, pressed_at=_iso(step_dt), device=dev, line=True, saw=saw,
        )
        if ans.get("result") == "done":
            if miss_id is not None and ans.get("waiting") is True:
                tr.pending_missing_issues.append((miss_id, d, "lg", ["r1"]))
                if stats is not None:
                    stats.subcases["20_lg_missing_waiting"] += 1
            if stats is not None:
                stats.accepted[kind] += 1
                stats.bump_row(20, "20_lg_multi")
            return True, "done", f"list_given_multi({pid},{refs})", diffs
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(ans), f"lg_multi_issues({refs})", diffs

    if kind == "list_handed_waiting":
        iid = p["issue_id"]
        issue_date = p["issue_date"]
        w_runs = [r for r in p["runs"] if r in tr.compute_runs(at_dt=tr.now_dt, target_date=issue_date)]
        if not w_runs:
            w_runs = ["r1"]
        rm, ents = tr.issue_entries_input(w_runs, date_str=issue_date)
        dev = p["device"]
        saw = tr.refresh_device_saw(dev, d)
        was_dk = iid in tr.waiting_dk
        was_wd = iid in tr.waiting_wd
        was_lg = iid in tr.waiting_lg
        pid = tr.next_press_id("p")
        ans = tr.send(
            "list_handed",
            {"issue": iid, "date": issue_date, "runs": rm, "entries": ents, "text": f"t_{iid}"},
            press_id=pid, pressed_at=_iso(step_dt), device=dev, line=p.get("line", True), saw=saw,
        )
        if ans.get("result") == "done":
            if stats is not None:
                stats.accepted[kind] += 1
                if was_dk:
                    stats.bump_row(18, "18_dk_waiting_attached")
                if was_wd:
                    stats.bump_row(19, "19_wd_waiting_attached")
                if was_lg:
                    stats.bump_row(20, "20_lg_waiting_attached")
            return True, "done", f"list_handed_waiting({pid},{iid},date={issue_date},runs={w_runs})", diffs
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(ans), f"list_handed_waiting({iid})", diffs

    if kind in ("dk_creator_then_2nd_undo", "lg_creator_then_2nd_undo"):
        # Row 31: p1 = driver_knows/list_given creator; p2 = 2nd press on p1; undo(p1) -> refused changed_since
        dev1, dev2 = p["device1"], p["device2"]
        saw1 = tr.refresh_device_saw(dev1, d)
        rm, ents = tr.issue_entries_input([p["run"]], date_str=d)
        p1 = tr.next_press_id("p")
        if kind == "dk_creator_then_2nd_undo":
            a1 = tr.send(
                "driver_knows", {"date": d, "runs": rm, "entries": ents, "how": p["how"]},
                press_id=p1, pressed_at=_iso(step_dt), device=dev1, line=True, saw=saw1,
            )
        else:
            a1 = tr.send(
                "list_given", {"date": d, "runs": rm, "entries": ents, "without_text": True},
                press_id=p1, pressed_at=_iso(step_dt), device=dev1, line=True, saw=saw1,
            )
        if a1.get("result") != "done":
            if stats is not None:
                stats.refused[kind] += 1
            return False, f"p1_{a1.get('result')}", kind, diffs
        saw2 = tr.refresh_device_saw(dev2, d)
        p2 = tr.next_press_id("p")
        t2 = step_dt + timedelta(seconds=1)
        tr.set_time(_iso(t2))
        if p["second_action"] == "driver_knows":
            a2 = tr.send(
                "driver_knows", {"issue": p1, "run": p["run"], "how": p["how"]},
                press_id=p2, pressed_at=_iso(t2), device=dev2, line=True, saw=saw2,
            )
        else:
            a2 = tr.send(
                "list_given", {"issues": [p1]},
                press_id=p2, pressed_at=_iso(t2), device=dev2, line=True, saw=saw2,
            )
        if a2.get("result") != "done":
            if stats is not None:
                stats.refused[kind] += 1
            return False, f"p2_{a2.get('result')}", kind, diffs
        before = _snapshot_day_view(tr, d)
        pu = tr.next_press_id("p")
        t3 = step_dt + timedelta(seconds=2)
        tr.set_time(_iso(t3))
        au = tr.send(
            "undo", {"press": p1},
            press_id=pu, pressed_at=_iso(t3),
            device=dev1, line=p["line"], saw=tr.device_saw[dev1],
        )
        diffs.extend(_check_noop(tr, d, before, f"noop:{kind}", stats))
        if au.get("result") == "refused" and au.get("code") == "changed_since":
            if stats is not None:
                stats.accepted[kind] += 1
                sub = "31_dk_undo_after_2nd" if kind == "dk_creator_then_2nd_undo" else "31_lg_undo_after_2nd"
                stats.bump_row(31, sub)
            return True, "refused:changed_since", f"{kind}({p1},{p2},{pu},line={p['line']})", diffs
        diffs.append({
            "date": d, "at": _iso(tr.now_dt), "label": kind, "run": p["run"],
            "field": "undo_after_2nd", "expected": "refused:changed_since", "actual": f"{au.get('result')}:{au.get('code')}",
        })
        if stats is not None:
            stats.refused[kind] += 1
        return False, str(au), kind, diffs

    raise ValueError(f"unknown order step kind: {kind}")


def generate_and_run_order_sequence(
    rng: random.Random,
    stats: OrderStats,
    *,
    service_kind: str = "fake",
) -> tuple[int, list[OrderStep], list[dict[str, Any]], list[tuple[OrderStep, str, str]]]:
    num_children = rng.choice([3, 4])
    child_ids = [f"k{i}" for i in range(1, num_children + 1)]
    tr, close = _make_order_tracker(
        _make_order_academy(num_children),
        service_kind=service_kind,
        start_date=MONDAYS[0],
        skip_validate=True,
    )
    try:
        issue_id_map: dict[str, str] = {}
        recorded_steps: list[OrderStep] = []
        executed: list[tuple[OrderStep, str, str]] = []

        for day_idx, day_date in enumerate(MONDAYS):
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            n_presses = rng.randint(8, 16)
            mins = sorted(rng.sample(range(9 * 60, 18 * 60), n_presses))
            done_cps: set[datetime] = set()
            last_kind: str | None = None

            def _flush_cps_up_to(limit_dt: datetime) -> list[dict[str, Any]]:
                found: list[dict[str, Any]] = []
                while True:
                    cps = _checkpoints_for_day(tr, day_date)
                    pending = [
                        (dt, tag) for dt, tag in cps
                        if tr.now_dt <= dt <= limit_dt and dt not in done_cps
                    ]
                    if not pending:
                        break
                    cp_dt, tag = pending[0]
                    done_cps.add(cp_dt)
                    tr.set_time(_iso(cp_dt))
                    found.extend(_compare_order(tr, day_date, f"cp:{tag}", stats))
                    if found:
                        return found
                return found

            for m in mins:
                at_time = f"{m // 60:02d}:{m % 60:02d}"
                step_dt = _ts(f"{day_date}T{at_time}:00+09:00")
                diffs = _flush_cps_up_to(step_dt)
                if diffs:
                    return num_children, recorded_steps, diffs, executed

                if step_dt > tr.now_dt:
                    tr.set_time(_iso(step_dt))
                step = _generate_order_step(rng, tr, day_idx, day_date, at_time, child_ids, last_kind=last_kind)
                ok, res, det, step_diffs = _execute_order_step(tr, step, issue_id_map, stats)
                executed.append((step, res, det))
                if ok:
                    recorded_steps.append(step)
                last_kind = step.kind
                if step_diffs:
                    return num_children, recorded_steps, step_diffs, executed

                diffs = _compare_order(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return num_children, recorded_steps, diffs, executed

            diffs = _flush_cps_up_to(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return num_children, recorded_steps, diffs, executed

        return num_children, recorded_steps, [], executed
    finally:
        close()


def _order_diff_signature(d: dict[str, Any]) -> tuple[Any, ...]:
    f = d["field"]
    if f in ("noop_violated", "waiting_flag", "undo_after_2nd"):
        return (f, d["label"], d["run"])
    if f == "entries":
        return (
            f, d["run"],
            d["expected"]["van"], d["expected"]["leaves"], d["expected"]["cancelled"], len(d["expected"]["entries"]),
            d["actual"]["van"], d["actual"]["leaves"], d["actual"]["cancelled"], len(d["actual"]["entries"]),
        )
    return _diff_signature(d)


def _format_order_failure(
    service_kind: str,
    seed: int,
    seq_idx: int,
    num_children: int,
    diffs: list[dict[str, Any]],
    executed: list[tuple[OrderStep, str, str]],
) -> str:
    lines = [
        f"DIFF [{service_kind}] seed={seed} seq={seq_idx} children={num_children} len={len(executed)}",
    ]
    for idx, (s, res, detail) in enumerate(executed, 1):
        lines.append(f"  {idx:2d}. {s.day_date} {s.at_time} {s.kind} [{res}] {detail}")
    for d in diffs:
        lines.append(f"  DIFF {d['date']} {d['at']} ({d['label']}) run={d['run']} field={d['field']}")
        lines.append(f"    expected: {d['expected']}")
        lines.append(f"    actual:   {d['actual']}")
    return "\n".join(lines)


class WeeksOrderTests(unittest.TestCase):
    def _run_random_for_service(self, service_kind: str, sequences: int) -> None:
        seed = int(os.environ.get("ORDER_SEED", "20270301"))
        rng = random.Random(seed)
        stats = OrderStats()

        print(f"\n[{service_kind}] ORDER_SEED={seed} sequences={sequences}")
        found_by_sig: dict[tuple[Any, ...], str] = {}
        diff_counts: dict[tuple[Any, ...], int] = {}

        for seq_idx in range(sequences):
            num_children, _steps, diffs, executed = generate_and_run_order_sequence(
                rng, stats, service_kind=service_kind
            )
            if diffs:
                sig = _order_diff_signature(diffs[0])
                diff_counts[sig] = diff_counts.get(sig, 0) + 1
                if sig not in found_by_sig:
                    found_by_sig[sig] = _format_order_failure(
                        service_kind, seed, seq_idx, num_children, diffs, executed
                    )

        print(f"[{service_kind}] Comparisons: {stats.base.comparisons} (entries={stats.entries_checks}, noop={stats.noop_checks}, waiting={stats.waiting_checks}, choices={stats.choice_checks})")
        print(f"[{service_kind}] Expected a question: {stats.base.expected_question}")
        print(f"[{service_kind}] Missed checks: {stats.base.missed_checks} (missed=True: {stats.base.missed_true})")
        print(f"[{service_kind}] Van-gone checks: {stats.base.van_gone_checks} (runs: {stats.base.van_gone_true}, children: {stats.base.van_gone_children})")
        print(f"[{service_kind}] Rows reached:")
        zero_rows = []
        for r in ORDER_ROWS:
            cnt = stats.rows.get(r, 0)
            print(f"  row {r:2d}: {cnt:5d}")
            if cnt == 0:
                zero_rows.append(r)
        print(f"[{service_kind}] Row subcases:")
        for sc in ROW_SUBCASES:
            print(f"  {sc:<30} {stats.subcases.get(sc, 0):5d}")
        print(f"[{service_kind}] Point 4 decisive counts:")
        for k in POINT4_LINES:
            print(f"  {k:<32} {stats.base.point4.get(k, 0):5d}")

        failures: list[str] = []
        if found_by_sig:
            total_diff_seqs = sum(diff_counts.values())
            print(f"[{service_kind}] Distinct diff signatures: {len(found_by_sig)} (in {total_diff_seqs}/{sequences} sequences)")
            for sig, text in found_by_sig.items():
                print(f"\n[{diff_counts[sig]}x] {text}")
            failures.append(
                f"{len(found_by_sig)} distinct difference signature(s) across {total_diff_seqs}/{sequences} sequences (seed={seed})"
            )
        if zero_rows:
            failures.append(f"row(s) never reached: {zero_rows}")
        if failures:
            self.fail(f"[{service_kind}] " + "; ".join(failures))

    def test_four_weeks_order_fake(self) -> None:
        sequences = int(os.environ.get("ORDER_SEQUENCES", "20"))
        self._run_random_for_service("fake", sequences)

    def test_four_weeks_order_real(self) -> None:
        sequences = int(os.environ.get("ORDER_REAL_SEQUENCES", "4"))
        self._run_random_for_service("real", sequences)


class Found(unittest.TestCase):
    """Named red tests for every confirmed true fault, each with its shortest sequence."""

    def _for_both(self, check: Callable[[str, OrderWeekTracker], None]) -> None:
        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                tr, close = _make_order_tracker(
                    _make_order_academy(3), service_kind=service_kind, start_date=MONDAYS[0]
                )
                try:
                    check(service_kind, tr)
                finally:
                    close()

    def test_row31_lg_creator_then_lg_then_undo_must_refuse(self) -> None:
        """BOTH fake and real PG accept undo(p1) after p2=list_given([p1]) and revert has.

        Shortest sequence (3 presses, 1 day, 1 run):
          1. p1 = list_given(date=2027-02-01, runs=[r2], entries=[k3], without_text=True)
          2. p2 = list_given(issues=[p1])
          3. pu = undo(press=p1) -> expected refused/changed_since, actual done (drops p2).
        Deciding rule: Row 31 / studio/contract/README.md (undo after another press on the
        same issue must be refused with changed_since).
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r2"], date_str="2027-02-01")
            a1 = tr.send(
                "list_given", {"date": "2027-02-01", "runs": rm, "entries": ents, "without_text": True},
                press_id="p1", pressed_at="2027-02-01T10:00:00+09:00",
            )
            self.assertEqual(a1["result"], "done", a1)
            tr.set_time("2027-02-01T10:01:00+09:00")
            a2 = tr.send(
                "list_given", {"issues": ["p1"]},
                press_id="p2", pressed_at="2027-02-01T10:01:00+09:00", device=DEVICE_PC,
            )
            self.assertEqual(a2["result"], "done", a2)
            tr.set_time("2027-02-01T10:02:00+09:00")
            au = tr.send("undo", {"press": "p1"}, press_id="pu", pressed_at="2027-02-01T10:02:00+09:00")
            self.assertEqual(
                (au.get("result"), au.get("code")),
                ("refused", "changed_since"),
                f"[{sk}] undo of creator list_given after second list_given([p1]) was not refused: {au}",
            )

        self._for_both(_check)

    def test_row08_row17_offline_undo_choice_set_mine_ignored_fake(self) -> None:
        """fake returns done on choice_set(pick='mine') for an offline undo but keeps current value.

        Affects ALL four aspects (presence, stop, receiver, way_home) and re-opened choices.
        real PG applies pick='mine' properly on all four.
        Deciding rule: DESIGN 11.5 #8 & studio/contract/README.md (choice_set pick='mine'
        applies her pressed value).
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
            tr.send("child_absent", {"child": "k1", "date": "2027-02-01"}, was="none", press_id="p1", pressed_at="2027-02-01T09:00:00+09:00")
            tr.set_time("2027-02-01T09:01:00+09:00")
            tr.send("child_back", {"child": "k1", "date": "2027-02-01"}, was="absent", press_id="p2", pressed_at="2027-02-01T09:01:00+09:00")
            tr.set_time("2027-02-01T09:02:00+09:00")
            tr.send("child_absent", {"child": "k1", "date": "2027-02-01"}, was="none", press_id="p3", pressed_at="2027-02-01T09:02:00+09:00")
            tr.set_time("2027-02-01T09:03:00+09:00")
            au = tr.send("undo", {"press": "p1"}, press_id="u1", pressed_at="2027-02-01T09:03:00+09:00", line=False)
            self.assertEqual(au["result"], "choose", au)
            tr.set_time("2027-02-01T09:04:00+09:00")
            acs = tr.send(
                "choice_set", {"press": "u1", "child": "k1", "aspect": "presence", "pick": "mine"},
                was="absent", press_id="cs", pressed_at="2027-02-01T09:04:00+09:00",
            )
            self.assertEqual(acs["result"], "done", acs)
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            self.assertIn(
                "k1",
                [e["child"] for e in r1["entries"]],
                f"[{sk}] choice_set(pick='mine') on offline undo returned done but left k1 absent!",
            )

        self._for_both(_check)

    def test_row08_row17_offline_undo_choice_set_mine_stop_receiver_ride_fake(self) -> None:
        """Same fake bug on stop, receiver, and way_home aspects."""
        for aspect in ("stop", "receiver", "way_home"):
            with self.subTest(aspect=aspect):
                tr, close = _make_order_tracker(_make_order_academy(3), service_kind="fake", start_date=MONDAYS[0])
                try:
                    tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
                    if aspect == "stop":
                        tr.send("stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "today", "date": "2027-02-01"}, was="st1", press_id="p1", pressed_at="2027-02-01T09:00:00+09:00")
                        tr.set_time("2027-02-01T09:01:00+09:00")
                        tr.send("stop_set", {"child": "k1", "way": "home", "stop": "st3", "scope": "today", "date": "2027-02-01"}, was="st2", press_id="p2", pressed_at="2027-02-01T09:01:00+09:00")
                        cs_was: Any = "st3"
                    elif aspect == "receiver":
                        tr.send("receiver_set", {"child": "k1", "way": "home", "receive": {"kind": "alone"}, "scope": "today", "date": "2027-02-01"}, was={"kind": "call", "who": "g1a"}, press_id="p1", pressed_at="2027-02-01T09:00:00+09:00")
                        tr.set_time("2027-02-01T09:01:00+09:00")
                        tr.send("receiver_set", {"child": "k1", "way": "home", "receive": {"kind": "not_known"}, "scope": "today", "date": "2027-02-01"}, was={"kind": "alone"}, press_id="p2", pressed_at="2027-02-01T09:01:00+09:00")
                        cs_was = {"kind": "not_known"}
                    else:
                        tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r2", "scope": "today", "date": "2027-02-01"}, was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}], press_id="p1", pressed_at="2027-02-01T09:00:00+09:00")
                        tr.set_time("2027-02-01T09:01:00+09:00")
                        tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "self", "scope": "today", "date": "2027-02-01"}, was=[{"child": "k1", "mode": "run", "run": "r2", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}], press_id="p2", pressed_at="2027-02-01T09:01:00+09:00")
                        cs_was = {"mode": "self", "run": None}
                    tr.set_time("2027-02-01T09:02:00+09:00")
                    au = tr.send("undo", {"press": "p1"}, press_id="u1", pressed_at="2027-02-01T09:02:00+09:00", line=False)
                    self.assertEqual(au["result"], "choose", au)
                    tr.set_time("2027-02-01T09:03:00+09:00")
                    acs = tr.send("choice_set", {"press": "u1", "child": "k1", "aspect": aspect, "pick": "mine"}, was=cs_was, press_id="cs", pressed_at="2027-02-01T09:03:00+09:00")
                    self.assertEqual(acs["result"], "done", acs)
                    _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
                    r1 = next(r for r in d["runs"] if r["run"] == "r1")
                    if aspect == "stop":
                        self.assertEqual([e["stop"]["id"] for e in r1["entries"] if e["child"] == "k1"], ["st1"])
                    elif aspect == "receiver":
                        self.assertEqual([e["receive"]["kind"] for e in r1["entries"] if e["child"] == "k1"], ["call"])
                    else:
                        self.assertIn("k1", [e["child"] for e in r1["entries"]])
                finally:
                    close()

    def test_row31_lg1_lg2_undo_lg1_wipes_given_at_fake(self) -> None:
        """fake wipes i1.given_at to None on undo(lg1) even though lg2 also confirmed i1.

        Shortest sequence (4 presses, 1 day, 1 run):
          1. lh = list_handed(issue='i1', runs=[r1])
          2. lg1 = list_given(issues=['i1']) [dev_ph]
          3. lg2 = list_given(issues=['i1']) [dev_pc]
          4. u1 = undo(press=lg1) -> fake sets given_at=None (has=None, needs=[]),
             while real PG keeps given_at from lg2 (has='i1').
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-01")
            tr.send("list_handed", {"issue": "i1", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t1"}, press_id="lh", pressed_at="2027-02-01T09:00:00+09:00")
            tr.set_time("2027-02-01T09:01:00+09:00")
            tr.send("list_given", {"issues": ["i1"]}, press_id="lg1", pressed_at="2027-02-01T09:01:00+09:00")
            tr.set_time("2027-02-01T09:02:00+09:00")
            tr.send("list_given", {"issues": ["i1"]}, press_id="lg2", pressed_at="2027-02-01T09:02:00+09:00", device=DEVICE_PC)
            tr.set_time("2027-02-01T09:03:00+09:00")
            tr.send("undo", {"press": "lg1"}, press_id="u1", pressed_at="2027-02-01T09:03:00+09:00")
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            self.assertIsNotNone(r1["has"], f"[{sk}] undo(lg1) wiped lg2's confirmation of i1!")
            self.assertEqual(r1["has"]["issue"], "i1")

        self._for_both(_check)

    def test_row20_row17_waiting_list_given_undo_ignored_fake(self) -> None:
        """fake fails to undo a list_given press whose target issue arrived later.

        Shortest sequence (3 presses, 1 day, 1 run):
          1. lg1 = list_given(issues=['m_miss']) -> waiting=True
          2. lh = list_handed(issue='m_miss', runs=[r2]) -> m_miss becomes given
          3. u1 = undo(press=lg1) -> real PG sets has=None; fake leaves has='m_miss'!
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
            a1 = tr.send("list_given", {"issues": ["m_miss"]}, press_id="lg1", pressed_at="2027-02-01T09:00:00+09:00")
            self.assertTrue(a1.get("waiting"), a1)
            tr.set_time("2027-02-01T09:01:00+09:00")
            rm, ents = tr.issue_entries_input(["r2"], date_str="2027-02-01")
            tr.send("list_handed", {"issue": "m_miss", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t2"}, press_id="lh2", pressed_at="2027-02-01T09:01:00+09:00")
            tr.set_time("2027-02-01T09:02:00+09:00")
            au = tr.send("undo", {"press": "lg1"}, press_id="u1", pressed_at="2027-02-01T09:02:00+09:00")
            self.assertEqual(au["result"], "done", au)
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            r2 = next(r for r in d["runs"] if r["run"] == "r2")
            self.assertIsNone(r2["has"], f"[{sk}] undo(waiting lg1) left m_miss given: {r2['has']}")

        self._for_both(_check)

    def test_row18_row19_waiting_dk_then_wd_then_lh_diverges(self) -> None:
        """fake keeps m1 (has='m1', needs=[]) while real PG withdraws m1 (has=None, needs=['give']).

        Shortest sequence (3 presses, 1 day, 1 run):
          1. p1 = driver_knows(issue='m1', run='r1', how='i_called') -> waiting=True
          2. p2 = list_withdrawn(issues=['m1']) -> waiting=True
          3. p3 = list_handed(issue='m1', runs=[r1])
        Where the text does not decide, take the reading where the driver is asked once too often
        (needs=['give'], has=None). real PG also differs from lg_then_wd_then_lh (which keeps m1).
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
            a1 = tr.send("driver_knows", {"issue": "m1", "run": "r1", "how": "i_called"}, press_id="p1", pressed_at="2027-02-01T09:00:00+09:00")
            self.assertTrue(a1.get("waiting"), a1)
            tr.set_time("2027-02-01T09:01:00+09:00")
            a2 = tr.send("list_withdrawn", {"issues": ["m1"]}, press_id="p2", pressed_at="2027-02-01T09:01:00+09:00")
            self.assertTrue(a2.get("waiting"), a2)
            tr.set_time("2027-02-01T09:02:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-01")
            tr.send("list_handed", {"issue": "m1", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t1"}, press_id="p3", pressed_at="2027-02-01T09:02:00+09:00")
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            self.assertIsNone(r1["has"], f"[{sk}] conservative reading keeps m1 withdrawn: {r1['has']}")
            self.assertEqual(set(r1["needs"]) - EXCLUDED_NEEDS, {"give"})

        self._for_both(_check)

    def test_row08_row17_false_van_gone_after_choice_set_and_undone_absent_fake(self) -> None:
        """fake raises false van_gone on k3 after choice_set(mine) + child_absent + undo(absent).

        Shortest sequence (5 presses, 1 day, 1 child):
          1. p1 = child_absent(k3) [09:26:00]
          2. p2 = child_back(k3, line=False, stale was='none') -> choose [09:26:01]
          3. p3 = choice_set(p2, pick='mine', was='absent') -> done [09:38:00]
          4. p4 = child_absent(k3) -> done [09:44:01]
          5. p5 = undo(p4) -> done [09:44:02]
          At r2 departure (16:50:00): real PG has attention=[], fake has van_gone=['k3'].
        Deciding rule: DESIGN 4.4 / point 7 ("one who was taken off by mistake and put back by
        undo was never gone").
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:26:00+09:00")
            tr.send("child_absent", {"child": "k3", "date": "2027-02-01"}, was="none", press_id="p1", pressed_at="2027-02-01T09:26:00+09:00")
            tr.set_time("2027-02-01T09:26:01+09:00")
            tr.send("child_back", {"child": "k3", "date": "2027-02-01"}, was="none", press_id="p2", pressed_at="2027-02-01T09:26:01+09:00", device=DEVICE_PC, line=False, saw={"gen": 1, "day": 0})
            tr.set_time("2027-02-01T09:38:00+09:00")
            tr.send("choice_set", {"press": "p2", "child": "k3", "aspect": "presence", "pick": "mine"}, was="absent", press_id="p3", pressed_at="2027-02-01T09:38:00+09:00")
            tr.set_time("2027-02-01T09:44:01+09:00")
            tr.send("child_absent", {"child": "k3", "date": "2027-02-01"}, was="none", press_id="p4", pressed_at="2027-02-01T09:44:01+09:00")
            tr.set_time("2027-02-01T09:44:02+09:00")
            tr.send("undo", {"press": "p4"}, press_id="p5", pressed_at="2027-02-01T09:44:02+09:00")
            tr.set_time("2027-02-01T16:50:00+09:00")
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            vgs = [a for a in d["attention"] if a["code"] == "van_gone"]
            self.assertEqual(vgs, [], f"[{sk}] false van_gone for k3 after choice_set(mine) + undone absent: {vgs}")

        self._for_both(_check)

    def test_row08_row17_offline_undo_choice_set_current_flips_missed_fake(self) -> None:
        """fake flips missed from False to True on choice_set(pick='current') for an offline undo.

        Shortest sequence (6 presses, 1 day, 1 run):
          1. p1 = stop_set(k1, st2) [11:32:00]
          2. p2 = stop_set(k1, st3, line=False, stale was='st1') -> choose [11:32:01]
          3. cs1 = choice_set(p2, pick='mine', was='st2') -> done [14:32:00]
          4. dk = driver_knows(no_text, r1 with k1@st3) -> done [15:41:00]
          5. u1 = undo(p1, line=False) -> choose [15:48:00]
          6. cs2 = choice_set(u1, pick='current', was='st3') -> done [16:14:00]
          BEFORE cs2: missed=False. AFTER cs2: real PG keeps missed=False; fake flips to missed=True!
        Deciding rule: DESIGN 11.5 #8 (picking 'current' changes nothing).
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T11:32:00+09:00")
            saw0 = tr.refresh_device_saw(DEVICE, "2027-02-01")
            tr.send("stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "today", "date": "2027-02-01"}, was="st1", press_id="p1", pressed_at="2027-02-01T11:32:00+09:00", device=DEVICE, saw=saw0)
            tr.set_time("2027-02-01T11:32:01+09:00")
            tr.send("stop_set", {"child": "k1", "way": "home", "stop": "st3", "scope": "today", "date": "2027-02-01"}, was="st1", press_id="p2", pressed_at="2027-02-01T11:32:01+09:00", device=DEVICE_PC, line=False, saw=saw0)
            tr.set_time("2027-02-01T14:32:00+09:00")
            tr.send("choice_set", {"press": "p2", "child": "k1", "aspect": "stop", "pick": "mine"}, was="st2", press_id="cs1", pressed_at="2027-02-01T14:32:00+09:00")
            tr.set_time("2027-02-01T15:41:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-01")
            tr.send("driver_knows", {"date": "2027-02-01", "runs": rm, "entries": ents, "how": "i_called"}, press_id="dk", pressed_at="2027-02-01T15:41:00+09:00")
            tr.set_time("2027-02-01T15:48:00+09:00")
            au = tr.send("undo", {"press": "p1"}, press_id="u1", pressed_at="2027-02-01T15:48:00+09:00", line=False)
            self.assertEqual(au["result"], "choose", au)
            tr.set_time("2027-02-01T16:14:00+09:00")
            _, d_before = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            missed_before = next(r for r in d_before["runs"] if r["run"] == "r1")["missed"]
            acs = tr.send("choice_set", {"press": "u1", "child": "k1", "aspect": "stop", "pick": "current"}, was="st3", press_id="cs2", pressed_at="2027-02-01T16:14:00+09:00")
            self.assertEqual(acs["result"], "done", acs)
            _, d_after = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            missed_after = next(r for r in d_after["runs"] if r["run"] == "r1")["missed"]
            self.assertEqual(
                missed_after,
                missed_before,
                f"[{sk}] choice_set(pick='current') changed missed from {missed_before} to {missed_after}!",
            )

        self._for_both(_check)

    def test_row17_false_van_gone_after_unrelated_extra_run_undo_fake(self) -> None:
        """fake raises false van_gone on rx3 after undoing an unrelated earlier extra_run rx2.

        Shortest sequence (5 presses, 1 day, 1 child):
          1. px2 = extra_run(rx2, va, 16:50)
          2. pr_x2 = ride_set(k4 -> rx2)
          3. px3 = extra_run(rx3, va, 17:10)
          4. pr_x3 = ride_set(k4 -> rx3) [13:59:01]
          5. ux2 = undo(px2) [17:59:00]
          real PG: rx3 needs=[], attention=[]. fake: rx3 needs=['ask_driver'], van_gone=['k4'].
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:57:00+09:00")
            tr.send("run_set", {"run": "rx2", "kind": "extra_run", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "16:50", "ends": "17:10"}, press_id="px2", pressed_at="2027-02-01T09:57:00+09:00")
            tr.set_time("2027-02-01T09:57:01+09:00")
            was_k4 = {"child": "k4", "mode": "run", "run": "r2", "stop": "st1", "receive": {"kind": "call", "who": "g4a"}}
            tr.send("ride_set", {"children": ["k4"], "way": "home", "mode": "run", "run": "rx2", "scope": "today", "date": "2027-02-01"}, was=[was_k4], press_id="pr_x2", pressed_at="2027-02-01T09:57:01+09:00")
            tr.set_time("2027-02-01T13:59:00+09:00")
            tr.send("run_set", {"run": "rx3", "kind": "extra_run", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "17:10", "ends": "17:30"}, press_id="px3", pressed_at="2027-02-01T13:59:00+09:00")
            tr.set_time("2027-02-01T13:59:01+09:00")
            was_k4_b = {"child": "k4", "mode": "run", "run": "rx2", "stop": "st1", "receive": {"kind": "call", "who": "g4a"}}
            tr.send("ride_set", {"children": ["k4"], "way": "home", "mode": "run", "run": "rx3", "scope": "today", "date": "2027-02-01"}, was=[was_k4_b], press_id="pr_x3", pressed_at="2027-02-01T13:59:01+09:00")
            tr.set_time("2027-02-01T17:59:00+09:00")
            tr.send("undo", {"press": "px2"}, press_id="ux2", pressed_at="2027-02-01T17:59:00+09:00")
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            vgs = [a for a in d["attention"] if a["code"] == "van_gone"]
            self.assertEqual(vgs, [], f"[{sk}] false van_gone on rx3 after undoing unrelated rx2: {vgs}")

        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                tr, close = _make_order_tracker(_make_order_academy(4), service_kind=service_kind, start_date=MONDAYS[0])
                try:
                    _check(service_kind, tr)
                finally:
                    close()

    def test_row08_false_van_gone_after_choice_set_and_unrelated_ride_fake(self) -> None:
        """fake raises false van_gone on r1 for k1 after choice_set(mine) + unrelated ride_set(k3).

        Shortest sequence (4 presses, 1 day, NO undo):
          1. p1 = ride_set(k1 -> r2) [dev_ph, 09:12:00]
          2. p2 = ride_set(k1 -> r1, stale was) [dev_pc, 09:12:01] -> choose
          3. cs = choice_set(p2, pick='mine') [15:16:00] -> k1 back on r1 (34m before leave)
          4. pk3 = ride_set(k3 -> self) [16:19:00] (unrelated child k3!)
          real PG: r1 needs=[], attention=[]. fake: r1 needs=['ask_driver'], van_gone=['k1'].
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T09:12:00+09:00")
            saw0 = tr.refresh_device_saw(DEVICE, "2027-02-01")
            was_k1 = {"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}
            tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r2", "scope": "today", "date": "2027-02-01"}, was=[was_k1], press_id="p1", pressed_at="2027-02-01T09:12:00+09:00", device=DEVICE, saw=saw0)
            tr.set_time("2027-02-01T09:12:01+09:00")
            tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r1", "scope": "today", "date": "2027-02-01"}, was=[was_k1], press_id="p2", pressed_at="2027-02-01T09:12:01+09:00", device=DEVICE_PC, line=True, saw=saw0)
            tr.set_time("2027-02-01T15:16:00+09:00")
            tr.send("choice_set", {"press": "p2", "child": "k1", "aspect": "way_home", "pick": "mine"}, was={"mode": "run", "run": "r2"}, press_id="cs", pressed_at="2027-02-01T15:16:00+09:00")
            tr.set_time("2027-02-01T16:19:00+09:00")
            tr.send("ride_set", {"children": ["k3"], "way": "home", "mode": "self", "scope": "today", "date": "2027-02-01"}, was=[{"child": "k3", "mode": "run", "run": "r2", "stop": "st3", "receive": {"kind": "call", "who": "g3a"}}], press_id="pk3", pressed_at="2027-02-01T16:19:00+09:00")
            _, d = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            vgs = [a for a in d["attention"] if a["code"] == "van_gone"]
            self.assertEqual(vgs, [], f"[{sk}] false van_gone for k1 after choice_set(mine) + unrelated ride_set(k3): {vgs}")

        self._for_both(_check)

    def test_row17_undo_non_last_usual_run_set_must_refuse_fake(self) -> None:
        """fake accepts undo(p1) of a non-last run_set(usual) and reverts leaves past p2.

        Shortest sequence (3 presses, 1 usual run):
          1. p1 = run_set(r1, kind='usual', date='2027-02-01', leaves='16:05') [15:50 -> 16:05]
          2. p2 = run_set(r1, kind='usual', date='2027-02-01', leaves='15:40') [16:05 -> 15:40]
          3. u1 = undo(p1) -> real PG: refused/changed_since (keeps 15:40);
             fake: done (reverts leaves to 15:50!).
        Deciding rule: Row 17 / studio/contract/README.md (undo when another press touched the
        same field afterwards must be refused changed_since).
        """
        def _check(sk: str, tr: OrderWeekTracker) -> None:
            tr.set_date("2027-02-01", "2027-02-01T10:03:00+09:00")
            tr.send("run_set", {"run": "r1", "kind": "usual", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "16:05", "ends": "16:25", "period": PERIOD, "weekday": WEEKDAY}, was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False}, press_id="p1", pressed_at="2027-02-01T10:03:00+09:00")
            tr.set_time("2027-02-01T13:30:00+09:00")
            tr.send("run_set", {"run": "r1", "kind": "usual", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "15:40", "ends": "16:00", "period": PERIOD, "weekday": WEEKDAY}, was={"van": "va", "way": "home", "leaves": "16:05", "ends": "16:25", "cancelled": False}, press_id="p2", pressed_at="2027-02-01T13:30:00+09:00")
            tr.set_date("2027-02-08", "2027-02-08T09:50:00+09:00")
            au = tr.send("undo", {"press": "p1"}, press_id="u1", pressed_at="2027-02-08T09:50:00+09:00", line=True)
            self.assertEqual(
                (au.get("result"), au.get("code")),
                ("refused", "changed_since"),
                f"[{sk}] undo of non-last usual run_set was not refused: {au}",
            )

        self._for_both(_check)


if __name__ == "__main__":
    unittest.main()
