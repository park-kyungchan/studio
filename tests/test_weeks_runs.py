"""Randomized four-Monday sequences for runs and days (rows 9, 10, 11, 13).

Subclasses `WeekTracker` from `tests.test_weeks_at_random` without copying it.
Plays the parent press kinds mixed with:
  - Row 9:  `came_undo` (and `undo` of `came`)
  - Row 10: `run_set(kind='extra_run')` (and `undo` of it, both `home` and `in`)
  - Row 11: `run_set` changing `way` (`in` <-> `home`) and
            `ride_set` / `stop_set` / `receiver_set` with `way='in'`
  - Row 13: a day that is closed or opened, only in the named tests below;
            the random part of it is in `tests.test_weeks_at_random` (point 14)

Compared at every look on BOTH services (`fake` and `real` PostgreSQL):
  - `entries`, `van`, `leaves`, `cancelled`, `way` of each run
  - `has`, `needs` (minus EXCLUDED_NEEDS), `missed`, `van_gone`
  - On closed days: `runs == []` and `attention == []`

Run with:
    python3 -m unittest tests.test_weeks_runs -v
    RUNS_SEED=20270301 RUNS_SEQUENCES=200 RUNS_REAL_SEQUENCES=40 python3 -m unittest tests.test_weeks_runs -v
"""

from __future__ import annotations

import copy
import os
import random
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from studio.fake.service import Service as FakeService
from tests.test_table import (
    DEVICE,
    EXCLUDED_NEEDS,
    PERIOD,
    WEEKDAY,
    Entry,
    RunList,
    _at_min,
    _at_or_before,
    _iso,
    _recv_key,
    _ts,
)
from tests.test_weeks_at_random import (
    LEAVE_CHOICES,
    MONDAYS,
    PRESS_KINDS as PARENT_PRESS_KINDS,
    RUN_IDS as PARENT_HOME_RUNS,
    STOPS,
    VANS,
    StepSpec,
    WeekTracker,
    _child_guardians,
    _get_pg_env,
    _has_from_service,
    _has_summary,
    _make_weeks_academy,
    _pick_span,
    _recv_out,
    _split_span_list,
    tearDownModule as _parent_tearDownModule,
)

IN_RUN_IDS: tuple[str, ...] = ("r_in",)
IN_LEAVE_CHOICES: tuple[tuple[str, str], ...] = (
    ("13:50", "14:10"),
    ("14:10", "14:30"),
    ("14:25", "14:45"),
    ("14:40", "15:00"),
    ("14:55", "15:15"),
)
EXTRA_HOME_LEAVE_CHOICES: tuple[tuple[str, str], ...] = (
    ("15:10", "15:30"),
    ("16:15", "16:35"),
    ("17:15", "17:35"),
)
EXTRA_IN_LEAVE_CHOICES: tuple[tuple[str, str], ...] = (
    ("13:10", "13:30"),
    ("13:30", "13:50"),
    ("15:05", "15:25"),
)

EXTRA_PRESS_KINDS: tuple[str, ...] = (
    # Row 9
    "came_undo",
    # Row 10
    "run_extra_home",
    "run_extra_in",
    # Row 11
    "run_way_flip_today",
    "run_way_flip_usual",
    "ride_in_today_other_run",
    "ride_in_today_self",
    "ride_in_today_fetched",
    "ride_in_from_date_other_run",
    "ride_in_from_date_self",
    "ride_in_from_date_fetched",
    "stop_in_today",
    "stop_in_from_date",
    "receiver_in_today",
    "receiver_in_from_date",
)

ALL_PRESS_KINDS: tuple[str, ...] = PARENT_PRESS_KINDS + EXTRA_PRESS_KINDS

ROW_NAMES: tuple[str, ...] = (
    "row9_came_undo",
    "row9_came_undo_after_absent",
    "row9_undo_came",
    "row10_extra_run_created",
    "row10_extra_run_told",
    "row10_extra_run_next_week_checked",
    "row10_extra_run_undone",
    "row11_way_in_ride_change",
    "row11_way_in_stop_change",
    "row11_way_in_receiver_change",
    "row11_absent_came_ride_in",
    "row11_run_way_flip_refused",
)


def tearDownModule() -> None:
    _parent_tearDownModule()


def _make_runs_academy(num_children: int, *, undecided_date: str | None = None) -> dict[str, Any]:
    """Extend parent academy with a way='in' run and matching usual rides."""
    acad = _make_weeks_academy(num_children)
    acad["runs"] = [
        {"period": PERIOD, "weekday": WEEKDAY, "run": "r_in", "van": "va", "way": "in", "leaves": "14:10", "ends": "14:30", "from": "2027-01-01", "to": None},
    ] + acad["runs"]

    in_rides = []
    for ur in acad["usual_rides"]:
        in_rides.append({
            "period": PERIOD, "child": ur["child"], "weekday": WEEKDAY, "way": "in",
            "mode": "run", "run": "r_in", "stop": ur["stop"],
            "receive": copy.deepcopy(ur["receive"]),
            "from": "2027-01-01", "to": None, "source": "table",
        })
    acad["usual_rides"] = in_rides + acad["usual_rides"]

    if undecided_date is not None:
        acad["closed_days"].append({"date": undecided_date, "kind": "public_holiday", "state": "undecided"})
    return acad


class RunsWeekTracker(WeekTracker):
    """WeekTracker extended for came_undo, extra_run, way='in', and day_closed."""

    def day_closed_state(
        self,
        target_date: str,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> str | None:
        state: str | None = None
        for cd in self.base_academy.get("closed_days", []):
            if cd["date"] == target_date:
                state = cd["state"]
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "day_closed" and inp["date"] == target_date:
                state = inp["state"]
        return state

    def is_day_closed(
        self,
        target_date: str,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> bool:
        return (
            self.day_closed_state(
                target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt
            )
            == "closed"
        )

    def compute_run_ways(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, str]:
        run_spans: dict[str, list[dict[str, Any]]] = {
            r["run"]: [{"from": r["from"], "to": r["to"], "way": r["way"]}]
            for r in self.base_academy["runs"]
        }
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        today_ways: list[tuple[str, str]] = []
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "run_set":
                if inp["kind"] == "usual":
                    rid = inp["run"]
                    way = inp["way"]
                    def _mk_way(_cur: dict[str, Any] | None, _w: str = way) -> dict[str, Any]:
                        return {"way": _w}
                    run_spans[rid] = _split_span_list(run_spans.get(rid, []), inp["date"], _mk_way)
                elif (not usual_only) and inp["date"] == target_date:
                    today_ways.append((inp["run"], inp["way"]))
        ways: dict[str, str] = {}
        for rid, spans in run_spans.items():
            s = _pick_span(spans, target_date)
            if s is not None:
                ways[rid] = s["way"]
        for rid, way in today_ways:
            ways[rid] = way
        return ways

    def _run_way(
        self,
        rid: str,
        *,
        at_dt: datetime,
        at_seq: int | None = None,
        target_date: str,
    ) -> str:
        return self.compute_run_ways(at_dt=at_dt, at_seq=at_seq, target_date=target_date).get(rid, "home")

    def compute_runs(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, tuple[str, str, str, bool]]:
        if (not usual_only) and self.is_day_closed(
            target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt
        ):
            return {}
        return super().compute_runs(
            at_dt=at_dt,
            at_seq=at_seq,
            undone_at_dt=undone_at_dt,
            target_date=target_date,
            usual_only=usual_only,
        )

    def _presence_and_in_change(
        self,
        *,
        at_dt: datetime | None,
        at_seq: int | None,
        undone_at_dt: datetime | None,
        target_date: str,
    ) -> tuple[dict[str, bool], dict[str, set[str]], dict[str, bool]]:
        """Return (absent, active_came_presses, in_changed_after_absent) on target_date."""
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        absent: dict[str, bool] = {}
        came_presses: dict[str, set[str]] = {}
        last_absent_key: dict[str, tuple[datetime, int]] = {}
        in_changed_after_absent: dict[str, bool] = {}
        for pid, action, inp, _was, p_dt in self.press_log:
            p_seq = self.press_seq.get(pid, 0)
            if not _at_or_before(p_dt, p_seq, at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if inp.get("date") != target_date:
                continue
            if action == "child_absent":
                cid = inp["child"]
                absent[cid] = True
                last_absent_key[cid] = (p_dt, p_seq)
                in_changed_after_absent[cid] = False
            elif action == "child_back":
                absent[inp["child"]] = False
            elif action == "came":
                came_presses.setdefault(inp["child"], set()).add(pid)
            elif action == "came_undo":
                cid = inp["child"]
                arr_p = inp["arrival_press"]
                if cid in came_presses:
                    came_presses[cid].discard(arr_p)
            elif action in ("ride_set", "stop_set", "receiver_set") and inp.get("scope") == "today" and inp.get("way") == "in":
                # Reading 1 (matches both services; asks the driver once too often):
                # any today-only way='in' change after child_absent clears effective_in_absent when came.
                cids = inp["children"] if action == "ride_set" else [inp["child"]]
                for cid in cids:
                    if cid in last_absent_key and (p_dt, p_seq) > last_absent_key[cid]:
                        in_changed_after_absent[cid] = True
        return absent, came_presses, in_changed_after_absent

    def active_came_presses(self, target_date: str, child: str) -> list[str]:
        _abs, came_presses, _inc = self._presence_and_in_change(
            at_dt=self.now_dt, at_seq=None, undone_at_dt=None, target_date=target_date
        )
        return sorted(came_presses.get(child, set()))

    def compute_lists(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, RunList]:
        runs = self.compute_runs(
            at_dt=at_dt,
            at_seq=at_seq,
            undone_at_dt=undone_at_dt,
            target_date=target_date,
            usual_only=usual_only,
        )
        if not runs:
            return {}
        run_ways = self.compute_run_ways(
            at_dt=at_dt,
            at_seq=at_seq,
            undone_at_dt=undone_at_dt,
            target_date=target_date,
            usual_only=usual_only,
        )
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        ride_spans = self._usual_ride_spans(at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)

        rides: dict[tuple[str, str], dict[str, Any]] = {}
        for key, spans in ride_spans.items():
            s = _pick_span(spans, target_date)
            if s is not None:
                rides[key] = {
                    "mode": s["mode"], "run": s["run"], "stop": s["stop"],
                    "receive": s["receive"], "at": s.get("at"),
                }

        absent: dict[str, bool] = {}
        came_presses: dict[str, set[str]] = {}
        in_changed: dict[str, bool] = {}

        if not usual_only:
            absent, came_presses, in_changed = self._presence_and_in_change(
                at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt, target_date=target_date
            )
            for pid, action, inp, _was, p_dt in self.press_log:
                if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                    continue
                if pid in undone or action == "undo":
                    continue
                if action in ("ride_set", "stop_set", "receiver_set") and inp["scope"] == "today" and inp["date"] == target_date:
                    if action == "ride_set":
                        way = inp["way"]
                        for cid in inp["children"]:
                            cur = rides.setdefault((cid, way), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                            cur["mode"] = inp["mode"]
                            cur["run"] = inp.get("run")
                            if "stop" in inp:
                                cur["stop"] = inp["stop"]
                            if "receive" in inp:
                                cur["receive"] = _recv_key(inp["receive"])
                            if "at" in inp:
                                cur["at"] = inp["at"]
                    elif action == "stop_set":
                        cid = inp["child"]
                        cur = rides.setdefault((cid, inp["way"]), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                        cur["stop"] = inp["stop"]
                    elif action == "receiver_set":
                        cid = inp["child"]
                        cur = rides.setdefault((cid, inp["way"]), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                        cur["receive"] = _recv_key(inp["receive"])

        by_run: dict[str, list[Entry]] = {rid: [] for rid in runs}
        for (cid, way), rv in rides.items():
            if rv["mode"] != "run" or rv["run"] not in runs:
                continue
            if run_ways.get(rv["run"]) != way:
                continue
            has_came = bool(came_presses.get(cid))
            if way == "in":
                is_abs = absent.get(cid, False) and not (has_came and in_changed.get(cid, False))
            else:
                is_abs = absent.get(cid, False) and not has_came
            if is_abs:
                continue
            by_run[rv["run"]].append((cid, rv["stop"], rv["receive"], rv.get("at")))

        return {
            rid: RunList(
                van=van,
                leaves=leaves,
                cancelled=cancelled,
                entries=frozenset() if cancelled else frozenset(by_run[rid]),
            )
            for rid, (van, leaves, _ends, cancelled) in runs.items()
        }

    def _build_told_for_run(
        self,
        rid: str,
        van: str,
        *,
        now_dt: datetime,
        target_date: str,
        point4_counters: dict[str, int] | None = None,
    ) -> tuple[list[Any], list[Any]]:
        # An extra run is for one day only and teaches nothing to later days
        # even if a later day reuses the same run ID (DESIGN 4.4 / Rule 10d).
        orig_issues = self.issues
        filtered: dict[str, Any] = {}
        for iid, iss in orig_issues.items():
            if iss.date < target_date and rid in iss.runs:
                made_at = iss.made_at or iss.handed_at or iss.given_at or (
                    iss.known[0][1] if iss.known else now_dt
                )
                u_runs = self.compute_runs(
                    at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date, usual_only=True
                )
                if rid not in u_runs:
                    continue
            filtered[iid] = iss
        self.issues = filtered
        try:
            return super()._build_told_for_run(
                rid, van, now_dt=now_dt, target_date=target_date, point4_counters=point4_counters
            )
        finally:
            self.issues = orig_issues

    def _today_only_off_with_reasons(
        self,
        rid: str,
        *,
        at_dt: datetime,
        at_seq: int | None = None,
        target_date: str,
    ) -> dict[str, str]:
        way = self._run_way(rid, at_dt=at_dt, at_seq=at_seq, target_date=target_date)
        undone = self._undone_by(at_dt, at_seq)
        absent, came_presses, in_changed = self._presence_and_in_change(
            at_dt=at_dt, at_seq=at_seq, undone_at_dt=None, target_date=target_date
        )
        today_ride: dict[str, tuple[str, str | None]] = {}
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "ride_set" and inp["scope"] == "today" and inp["date"] == target_date and inp["way"] == way:
                for cid in inp["children"]:
                    today_ride[cid] = (inp["mode"], inp.get("run"))

        reasons: dict[str, str] = {}
        for cid, is_abs in absent.items():
            if not is_abs:
                continue
            has_came = bool(came_presses.get(cid))
            eff_abs = (not (has_came and in_changed.get(cid, False))) if way == "in" else (not has_came)
            if eff_abs:
                reasons[cid] = "absent"
        for cid, (mode, run_id) in today_ride.items():
            if mode != "run" or run_id != rid:
                reasons.setdefault(cid, "other_run" if mode == "run" else mode)
        return reasons

    def _exact_ride_was_for_way(self, date_str: str, cid: str, way: str, scope: str) -> dict[str, Any]:
        ride_spans = self._usual_ride_spans(at_dt=self.now_dt)
        s = _pick_span(ride_spans.get((cid, way), []), date_str)
        if s is None:
            cur = {"child": cid, "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}
        else:
            cur = {
                "child": cid, "mode": s["mode"], "run": s["run"],
                "stop": s["stop"], "receive": _recv_out(s["receive"]),
            }
        if scope == "from_date":
            return cur
        undone = self._undone_by(self.now_dt)
        for pid, action, inp, _was, _p_dt in self.press_log:
            if pid in undone or action == "undo":
                continue
            if action not in ("ride_set", "stop_set", "receiver_set") or inp.get("way") != way:
                continue
            if inp["scope"] != "today" or inp["date"] != date_str:
                continue
            if action == "ride_set" and cid in inp["children"]:
                cur["mode"] = inp["mode"]
                cur["run"] = inp.get("run")
                if "stop" in inp:
                    cur["stop"] = inp["stop"]
                if "receive" in inp:
                    cur["receive"] = copy.deepcopy(inp["receive"])
            elif action == "stop_set" and inp["child"] == cid:
                cur["stop"] = inp["stop"]
            elif action == "receiver_set" and inp["child"] == cid:
                cur["receive"] = copy.deepcopy(inp["receive"])
        return cur

    def current_presence(self, date_str: str, cid: str) -> str:
        absent, came_presses, _in_ch = self._presence_and_in_change(
            at_dt=self.now_dt, at_seq=None, undone_at_dt=None, target_date=date_str
        )
        if came_presses.get(cid):
            return "came"
        if absent.get(cid, False):
            return "absent"
        return "none"


def _make_runs_tracker(
    academy: dict[str, Any],
    *,
    service_kind: str = "fake",
    start_date: str = MONDAYS[0],
    skip_validate: bool = False,
) -> tuple[RunsWeekTracker, Callable[[], None]]:
    t0 = f"{start_date}T09:00:00+09:00"
    if service_kind == "none":
        return RunsWeekTracker(academy, start_date=start_date, no_service=True), lambda: None
    if service_kind == "fake":
        svc = FakeService(copy.deepcopy(academy), t0)
        if skip_validate:
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
        return RunsWeekTracker(academy, start_date=start_date, svc=svc, set_clock=svc.at), lambda: None
    if service_kind == "real":
        svc, set_clock, close = _get_pg_env().make_service(
            copy.deepcopy(academy), t0, skip_validate=skip_validate
        )
        return RunsWeekTracker(academy, start_date=start_date, svc=svc, set_clock=set_clock), close
    raise ValueError(f"unknown service_kind: {service_kind}")


@dataclass
class RunsStats:
    comparisons: int = 0
    closed_comparisons: int = 0
    entry_comparisons: int = 0
    expected_question: int = 0
    missed_checks: int = 0
    missed_true: int = 0
    van_gone_checks: int = 0
    van_gone_true: int = 0
    accepted: dict[str, int] = field(default_factory=lambda: {k: 0 for k in ALL_PRESS_KINDS})
    refused: dict[str, int] = field(default_factory=lambda: {k: 0 for k in ALL_PRESS_KINDS})
    rows: dict[str, int] = field(default_factory=lambda: {k: 0 for k in ROW_NAMES})


def _entries_from_service(raw_entries: list[dict[str, Any]]) -> frozenset[Entry]:
    out: list[Entry] = []
    for e in raw_entries:
        stop = e["stop"]["id"] if isinstance(e.get("stop"), dict) else e.get("stop")
        out.append((e["child"], stop, _recv_key(e["receive"]), e.get("at")))
    return frozenset(out)


def _entries_summary(ents: frozenset[Entry]) -> list[tuple[Any, ...]]:
    return sorted((cid, stop, rk[0], rk[1], at) for (cid, stop, rk, at) in ents)


def _compare_day(
    tr: RunsWeekTracker,
    date_str: str,
    label: str,
    stats: RunsStats | None,
) -> list[dict[str, Any]]:
    st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{date_str}", None, role="head")
    if st != 200:
        raise AssertionError(f"GET /api/day/{date_str} returned HTTP {st}: {day}")

    diffs: list[dict[str, Any]] = []
    exp_closed_state = tr.day_closed_state(date_str, at_dt=tr.now_dt)
    act_closed_obj = day.get("closed")
    act_closed_state = act_closed_obj["state"] if isinstance(act_closed_obj, dict) else None
    if exp_closed_state == "closed":
        if stats is not None:
            stats.closed_comparisons += 1
        if act_closed_state != "closed":
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": "*",
                "field": "closed_state", "expected": "closed", "actual": act_closed_state,
            })
        if day["runs"] != []:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": "*",
                "field": "closed_runs_nonempty", "expected": [], "actual": [r["run"] for r in day["runs"]],
            })
        if day["attention"] != []:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": "*",
                "field": "closed_attention_nonempty", "expected": [], "actual": day["attention"],
            })
        return diffs

    expected = tr.expected_status_on(tr.now_dt, date_str)
    exp_lists = tr.compute_lists(at_dt=tr.now_dt, target_date=date_str)
    exp_ways = tr.compute_run_ways(at_dt=tr.now_dt, target_date=date_str)
    actual_runs = {r["run"]: r for r in day["runs"]}
    actual_vg_by_run: dict[str, set[str]] = {}
    for a in day["attention"]:
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
            actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])

    for rid in sorted(set(expected) | set(actual_runs)):
        if stats is not None:
            stats.comparisons += 1
        r = actual_runs.get(rid)
        if rid not in expected:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "unexpected_run", "expected": False, "actual": True,
                "actual_way": r.get("way") if r else None,
                "actual_entries": _entries_summary(_entries_from_service(r["entries"])) if r else None,
            })
            continue
        if r is None:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "missing_run", "expected": True, "actual": False,
            })
            continue

        exp_needs, exp_has, exp_missed, exp_vg, place = expected[rid]
        exp_rl = exp_lists[rid]
        exp_way = exp_ways.get(rid, "home")
        if stats is not None and exp_needs:
            stats.expected_question += 1

        # Entries and run metadata
        if stats is not None:
            stats.entry_comparisons += 1
        act_entries = _entries_from_service(r["entries"])
        if exp_rl.entries != act_entries:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "entries",
                "expected": _entries_summary(exp_rl.entries),
                "actual": _entries_summary(act_entries),
            })
        if (exp_rl.van, exp_rl.leaves, exp_rl.cancelled, exp_way) != (
            r["van"], r["leaves"], bool(r["cancelled"]), r["way"]
        ):
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "run_meta",
                "expected": (exp_rl.van, exp_rl.leaves, exp_rl.cancelled, exp_way),
                "actual": (r["van"], r["leaves"], bool(r["cancelled"]), r["way"]),
            })

        act_needs = set(r["needs"]) - EXCLUDED_NEEDS
        act_has = _has_from_service(r.get("has"))
        if exp_needs != act_needs:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "needs", "expected": sorted(exp_needs), "actual": sorted(act_needs),
                "exp_has": _has_summary(exp_has), "act_has": _has_summary(act_has),
            })
        if exp_has != act_has:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "has", "expected": _has_summary(exp_has), "actual": _has_summary(act_has),
                "exp_needs": sorted(exp_needs), "act_needs": sorted(act_needs),
            })
        if place in ("on_the_road", "over"):
            act_missed = bool(r["missed"])
            act_vg = frozenset(actual_vg_by_run.get(rid, set()))
            if stats is not None:
                stats.missed_checks += 1
                if exp_missed:
                    stats.missed_true += 1
                stats.van_gone_checks += 1
                if exp_vg:
                    stats.van_gone_true += 1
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


def _diff_sig(d: dict[str, Any]) -> tuple[Any, ...]:
    f = d["field"]
    if f in ("needs", "van_gone"):
        return (f, d["run"], tuple(d["expected"]), tuple(d["actual"]))
    if f == "entries":
        exp_ids = tuple(x[0] for x in d["expected"])
        act_ids = tuple(x[0] for x in d["actual"])
        return (f, d["run"], exp_ids, act_ids)
    if f == "has":
        eh, ah = d["expected"], d["actual"]
        return (
            f, d["run"],
            eh["from_date"] if eh else None, eh["van"] if eh else None,
            eh["leaves"] if eh else None, len(eh["entries"]) if eh else -1,
            ah["from_date"] if ah else None, ah["van"] if ah else None,
            ah["leaves"] if ah else None, len(ah["entries"]) if ah else -1,
        )
    return (f, d["run"], str(d["expected"]), str(d["actual"]))


def _checkpoints_for_day(tr: RunsWeekTracker, date_str: str) -> list[tuple[datetime, str]]:
    runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_str)
    cps: dict[datetime, list[str]] = {}
    for rid in sorted(runs):
        _van, leaves, ends, _canc = runs[rid]
        leave_dt = _at_min(date_str, leaves)
        end_dt = _at_min(date_str, ends)
        for off_dt, tag in (
            (leave_dt - timedelta(minutes=21), f"{rid}-21m"),
            (leave_dt - timedelta(minutes=19), f"{rid}-19m"),
            (leave_dt, f"{rid}@leave"),
            (end_dt + timedelta(minutes=1), f"{rid}+after"),
        ):
            cps.setdefault(off_dt, []).append(tag)
    return [(dt, ",".join(tags)) for dt, tags in sorted(cps.items())]


def _generate_step(
    rng: random.Random,
    tr: RunsWeekTracker,
    day_idx: int,
    day_date: str,
    at_time: str,
    child_ids: list[str],
    *,
    last_kind: str | None,
    extra_seq: list[int],
) -> StepSpec:
    cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=day_date)
    run_ways = tr.compute_run_ways(at_dt=tr.now_dt, target_date=day_date)
    active_run_ids = sorted(cur_runs.keys())
    active_home_runs = [rid for rid in active_run_ids if run_ways.get(rid) == "home"]
    active_in_runs = [rid for rid in active_run_ids if run_ways.get(rid) == "in"]
    day_closed_now = tr.is_day_closed(day_date, at_dt=tr.now_dt)

    active_today_handed = [
        iss.issue for iss in tr.issues.values()
        if iss.date == day_date and iss.withdrawn_at is None and iss.given_at is None and not iss.known
    ]
    active_issues = [
        iss.issue for iss in tr.issues.values()
        if iss.date <= day_date and iss.withdrawn_at is None
    ]
    came_candidates = [c for c in child_ids if tr.active_came_presses(day_date, c)]
    absent_not_came = [c for c in child_ids if tr.current_presence(day_date, c) == "absent"]
    absent_and_came = [
        c for c in child_ids
        if tr._presence_and_in_change(at_dt=tr.now_dt, at_seq=None, undone_at_dt=None, target_date=day_date)[0].get(c, False)
        and tr.active_came_presses(day_date, c)
    ]

    weights: dict[str, int] = {
        "child_absent": 6,
        "child_back": 4,
        "came": 7,
        "ride_today_other_run": 5 if active_home_runs else 0,
        "ride_today_self": 3,
        "ride_today_fetched": 2,
        "ride_from_date_other_run": 3,
        "ride_from_date_self": 2,
        "ride_from_date_fetched": 2,
        "stop_today": 3,
        "stop_from_date": 2,
        "receiver_today": 3,
        "receiver_from_date": 2,
        "run_time_today": 4 if active_run_ids else 0,
        "run_time_usual": 3,
        "run_van_today": 4 if active_run_ids else 0,
        "run_van_usual": 3,
        "run_cancelled": 3 if active_run_ids else 0,
        "list_handed": 7 if active_run_ids else 0,
        "list_given_sent": 9 if active_today_handed else 0,
        "list_given_without_text": 7 if active_run_ids else 0,
        "list_withdrawn": 6 if active_today_handed else 0,
        "driver_knows_issue": 7 if active_issues else 0,
        "driver_knows_no_text": 5 if active_run_ids else 0,
        "undo": 7 if tr.last_own_press_id is not None else 0,
        # Row 9
        "came_undo": 12 if came_candidates else 0,
        # Row 10
        "run_extra_home": 6 if not day_closed_now else 0,
        "run_extra_in": 5 if not day_closed_now else 0,
        # Row 11
        "run_way_flip_today": 3 if active_run_ids else 0,
        "run_way_flip_usual": 2,
        "ride_in_today_other_run": (20 if absent_and_came else 8) if active_in_runs else 0,
        "ride_in_today_self": 3,
        "ride_in_today_fetched": 2,
        "ride_in_from_date_other_run": 4,
        "ride_in_from_date_self": 2,
        "ride_in_from_date_fetched": 2,
        "stop_in_today": 5,
        "stop_in_from_date": 3,
        "receiver_in_today": 5,
        "receiver_in_from_date": 3,
    }
    if last_kind == "undo":
        weights["undo"] = 1

    kinds = [k for k in ALL_PRESS_KINDS if weights.get(k, 0) > 0]
    kind = rng.choices(kinds, weights=[weights[k] for k in kinds], k=1)[0]
    cid = rng.choice(child_ids)
    future_date = rng.choice(MONDAYS[day_idx:])
    params: dict[str, Any] = {}

    if kind in ("child_absent", "child_back"):
        params = {"child": cid}
    elif kind == "came":
        pick_c = rng.choice(absent_not_came) if (absent_not_came and rng.random() < 0.7) else cid
        params = {"child": pick_c}
    elif kind == "came_undo":
        pool_cu = absent_and_came if (absent_and_came and rng.random() < 0.7) else came_candidates
        pick_c = rng.choice(pool_cu) if pool_cu else cid
        arrs = tr.active_came_presses(day_date, pick_c)
        params = {"child": pick_c, "arrival_press": rng.choice(arrs) if arrs else "missing"}
    elif kind == "run_extra_home":
        extra_seq[0] += 1
        # Mostly unique per day; occasionally reuse rx1 to check cross-week isolation.
        rid = "rx1" if rng.random() < 0.25 else f"rxh{extra_seq[0]}"
        leaves, ends = rng.choice(EXTRA_HOME_LEAVE_CHOICES)
        params = {"run": rid, "van": rng.choice(VANS), "leaves": leaves, "ends": ends}
    elif kind == "run_extra_in":
        extra_seq[0] += 1
        rid = "rxi1" if rng.random() < 0.25 else f"rxi{extra_seq[0]}"
        leaves, ends = rng.choice(EXTRA_IN_LEAVE_CHOICES)
        params = {"run": rid, "van": rng.choice(VANS), "leaves": leaves, "ends": ends}
    elif kind in ("ride_today_other_run", "ride_from_date_other_run"):
        pool = active_home_runs if (kind == "ride_today_other_run" and active_home_runs) else list(PARENT_HOME_RUNS)
        params = {
            "child": cid, "run": rng.choice(pool), "stop": rng.choice(STOPS),
            "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1), "from_date": future_date,
        }
    elif kind in ("ride_in_today_other_run", "ride_in_from_date_other_run"):
        pool = active_in_runs if (kind == "ride_in_today_other_run" and active_in_runs) else list(IN_RUN_IDS)
        pick_c = rng.choice(absent_and_came) if (kind == "ride_in_today_other_run" and absent_and_came and rng.random() < 0.75) else cid
        params = {
            "child": pick_c, "run": rng.choice(pool), "stop": rng.choice(STOPS),
            "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1), "from_date": future_date,
        }
    elif kind in (
        "ride_today_self", "ride_today_fetched", "ride_from_date_self", "ride_from_date_fetched",
        "ride_in_today_self", "ride_in_today_fetched", "ride_in_from_date_self", "ride_in_from_date_fetched",
    ):
        params = {"child": cid, "from_date": future_date}
    elif kind in ("stop_today", "stop_from_date", "stop_in_today", "stop_in_from_date"):
        params = {"child": cid, "stop": rng.choice(STOPS), "from_date": future_date}
    elif kind in ("receiver_today", "receiver_from_date", "receiver_in_today", "receiver_in_from_date"):
        params = {
            "child": cid, "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1), "from_date": future_date,
        }
    elif kind in ("run_time_today", "run_time_usual"):
        pool = active_run_ids if (kind == "run_time_today" and active_run_ids) else list(IN_RUN_IDS + PARENT_HOME_RUNS)
        rid = rng.choice(pool)
        w = run_ways.get(rid, "home")
        leaves, ends = rng.choice(IN_LEAVE_CHOICES if w == "in" else LEAVE_CHOICES)
        params = {"run": rid, "leaves": leaves, "ends": ends, "from_date": future_date}
    elif kind in ("run_van_today", "run_van_usual"):
        pool = active_run_ids if (kind == "run_van_today" and active_run_ids) else list(IN_RUN_IDS + PARENT_HOME_RUNS)
        params = {"run": rng.choice(pool), "van": rng.choice(VANS), "from_date": future_date}
    elif kind in ("run_way_flip_today", "run_way_flip_usual"):
        pool = active_run_ids if (kind == "run_way_flip_today" and active_run_ids) else list(IN_RUN_IDS + PARENT_HOME_RUNS)
        params = {"run": rng.choice(pool), "from_date": future_date}
    elif kind == "run_cancelled":
        params = {"run": rng.choice(active_run_ids)}
    elif kind == "list_handed":
        if rng.random() < 0.7 or len(active_run_ids) == 1:
            runs = [rng.choice(active_run_ids)]
        else:
            runs = rng.sample(active_run_ids, k=min(2, len(active_run_ids)))
        params = {"runs": runs}
    elif kind in ("list_given_sent", "list_withdrawn"):
        params = {"issue_ref": rng.choice(active_today_handed)}
    elif kind == "list_given_without_text":
        if rng.random() < 0.75 or len(active_run_ids) == 1:
            runs = [rng.choice(active_run_ids)]
        else:
            runs = rng.sample(active_run_ids, k=min(2, len(active_run_ids)))
        params = {"runs": runs}
    elif kind == "driver_knows_issue":
        how = rng.choice(["he_answered", "i_called"])
        if active_today_handed and rng.random() < 0.55:
            iid = rng.choice(active_today_handed)
        else:
            iid = rng.choice(active_issues)
        iss = tr.issues[iid]
        params = {"issue_ref": iid, "run": rng.choice(list(iss.runs.keys())), "how": how}
    elif kind == "driver_knows_no_text":
        if rng.random() < 0.8 or len(active_run_ids) == 1:
            runs = [rng.choice(active_run_ids)]
        else:
            runs = rng.sample(active_run_ids, k=min(2, len(active_run_ids)))
        params = {"runs": runs, "how": rng.choice(["he_answered", "i_called"])}
    elif kind == "undo":
        params = {}

    return StepSpec(day_date=day_date, at_time=at_time, kind=kind, params=params)


def _step_to_call(
    tr: RunsWeekTracker,
    step: StepSpec,
    issue_id_map: dict[str, str],
    press_id_map: dict[str, str],
) -> tuple[str, dict[str, Any], Any] | None:
    kind = step.kind
    p = step.params
    d = step.day_date

    if kind == "child_absent":
        return ("child_absent", {"child": p["child"], "date": d}, tr.current_presence(d, p["child"]))
    if kind == "child_back":
        return ("child_back", {"child": p["child"], "date": d}, tr.current_presence(d, p["child"]))
    if kind == "came":
        return ("came", {"child": p["child"], "date": d}, None)
    if kind == "came_undo":
        arr = press_id_map.get(p["arrival_press"], p["arrival_press"])
        if arr not in tr.press_by_id:
            return None
        return ("came_undo", {"child": p["child"], "date": d, "arrival_press": arr}, None)

    if kind in ("run_extra_home", "run_extra_in"):
        way = "home" if kind == "run_extra_home" else "in"
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        if p["run"] in cur_runs:
            return None
        return ("run_set", {
            "run": p["run"], "kind": "extra_run", "date": d,
            "van": p["van"], "way": way, "leaves": p["leaves"], "ends": p["ends"],
        }, None)

    if kind in (
        "ride_today_other_run", "ride_from_date_other_run",
        "ride_in_today_other_run", "ride_in_from_date_other_run",
    ):
        cid = p["child"]
        way = "in" if kind.startswith("ride_in_") else "home"
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = tr._exact_ride_was_for_way(date_arg, cid, way, scope)
        gs = _child_guardians(tr, cid)
        rk = p["receive_kind"]
        recv = {"kind": "call", "who": gs[p["guardian_idx"] % len(gs)]} if rk == "call" else {"kind": rk}
        inp: dict[str, Any] = {
            "children": [cid], "way": way, "mode": "run",
            "run": p["run"], "stop": p["stop"], "receive": recv,
            "scope": scope, "date": date_arg,
        }
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("ride_set", inp, [was_item])

    if kind in (
        "ride_today_self", "ride_today_fetched", "ride_from_date_self", "ride_from_date_fetched",
        "ride_in_today_self", "ride_in_today_fetched", "ride_in_from_date_self", "ride_in_from_date_fetched",
    ):
        cid = p["child"]
        way = "in" if kind.startswith("ride_in_") else "home"
        mode = "self" if "self" in kind else "fetched"
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = tr._exact_ride_was_for_way(date_arg, cid, way, scope)
        inp = {"children": [cid], "way": way, "mode": mode, "scope": scope, "date": date_arg}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("ride_set", inp, [was_item])

    if kind in ("stop_today", "stop_from_date", "stop_in_today", "stop_in_from_date"):
        cid = p["child"]
        way = "in" if kind.startswith("stop_in_") else "home"
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = tr._exact_ride_was_for_way(date_arg, cid, way, scope)
        inp = {"child": cid, "way": way, "stop": p["stop"], "scope": scope, "date": date_arg}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("stop_set", inp, was_item["stop"])

    if kind in ("receiver_today", "receiver_from_date", "receiver_in_today", "receiver_in_from_date"):
        cid = p["child"]
        way = "in" if kind.startswith("receiver_in_") else "home"
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = tr._exact_ride_was_for_way(date_arg, cid, way, scope)
        gs = _child_guardians(tr, cid)
        rk = p["receive_kind"]
        recv = {"kind": "call", "who": gs[p["guardian_idx"] % len(gs)]} if rk == "call" else {"kind": rk}
        inp = {"child": cid, "way": way, "receive": recv, "scope": scope, "date": date_arg}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("receiver_set", inp, was_item["receive"])

    if kind in ("run_time_today", "run_time_usual", "run_van_today", "run_van_usual", "run_way_flip_today", "run_way_flip_usual", "run_cancelled"):
        rid = p["run"]
        is_usual = kind.endswith("_usual")
        date_arg = p["from_date"] if is_usual else d
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_arg, usual_only=is_usual)
        if rid not in cur_runs:
            return None
        cur_van, cur_leaves, cur_ends, cur_cancelled = cur_runs[rid]
        cur_way = tr.compute_run_ways(at_dt=tr.now_dt, target_date=date_arg, usual_only=is_usual).get(rid, "home")
        was = {"van": cur_van, "way": cur_way, "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        if kind in ("run_time_today", "run_time_usual"):
            inp = {"run": rid, "kind": "usual" if is_usual else "time_today", "date": date_arg, "van": cur_van, "way": cur_way, "leaves": p["leaves"], "ends": p["ends"]}
        elif kind in ("run_van_today", "run_van_usual"):
            inp = {"run": rid, "kind": "usual" if is_usual else "time_today", "date": date_arg, "van": p["van"], "way": cur_way, "leaves": cur_leaves, "ends": cur_ends}
        elif kind in ("run_way_flip_today", "run_way_flip_usual"):
            new_way = "home" if cur_way == "in" else "in"
            inp = {"run": rid, "kind": "usual" if is_usual else "time_today", "date": date_arg, "van": cur_van, "way": new_way, "leaves": cur_leaves, "ends": cur_ends}
        else:
            inp = {"run": rid, "kind": "cancelled", "date": d, "van": cur_van, "way": cur_way, "leaves": cur_leaves, "ends": cur_ends}
        if is_usual:
            inp["period"] = PERIOD
            inp["weekday"] = WEEKDAY
        return ("run_set", inp, was)

    if kind == "list_handed":
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        rids = [r for r in p["runs"] if r in cur_runs]
        if not rids:
            return None
        rm, ents = tr.issue_entries_input(rids, date_str=d)
        iid = tr.next_issue_id("is")
        return ("list_handed", {"issue": iid, "date": d, "runs": rm, "entries": ents, "text": f"t_{iid}"}, None)

    if kind == "list_given_sent":
        ref = issue_id_map.get(p["issue_ref"])
        if ref is None or ref not in tr.issues:
            return None
        return ("list_given", {"issues": [ref]}, None)

    if kind == "list_withdrawn":
        ref = issue_id_map.get(p["issue_ref"])
        if ref is None or ref not in tr.issues:
            return None
        return ("list_withdrawn", {"issues": [ref]}, None)

    if kind == "list_given_without_text":
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        rids = [r for r in p["runs"] if r in cur_runs]
        if not rids:
            return None
        rm, ents = tr.issue_entries_input(rids, date_str=d)
        return ("list_given", {"date": d, "runs": rm, "entries": ents, "without_text": True}, None)

    if kind == "driver_knows_issue":
        ref = issue_id_map.get(p["issue_ref"])
        if ref is None or ref not in tr.issues:
            return None
        return ("driver_knows", {"issue": ref, "run": p["run"], "how": p["how"]}, None)

    if kind == "driver_knows_no_text":
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        rids = [r for r in p["runs"] if r in cur_runs]
        if not rids:
            return None
        rm, ents = tr.issue_entries_input(rids, date_str=d)
        return ("driver_knows", {"date": d, "runs": rm, "entries": ents, "how": p["how"]}, None)

    if kind == "undo":
        if tr.last_own_press_id is None:
            return None
        return ("undo", {"press": tr.last_own_press_id}, None)

    raise ValueError(f"unknown press kind: {kind}")


def _update_row_stats(
    tr: RunsWeekTracker,
    step: StepSpec,
    action: str,
    inp: dict[str, Any],
    res: str,
    ans: dict[str, Any],
    pid: str,
    stats: RunsStats | None,
    state: dict[str, Any],
) -> None:
    if stats is None:
        return
    d = step.day_date
    if action == "run_set" and step.kind in ("run_way_flip_today", "run_way_flip_usual") and res == "refused":
        stats.rows["row11_run_way_flip_refused"] += 1
        return
    if res != "done":
        return

    if action == "came_undo":
        stats.rows["row9_came_undo"] += 1
        if tr.current_presence(d, inp["child"]) == "absent":
            stats.rows["row9_came_undo_after_absent"] += 1
    elif action == "undo":
        t_rec = tr.press_by_id.get(inp["press"])
        if t_rec is not None:
            if t_rec["action"] == "came":
                stats.rows["row9_undo_came"] += 1
            elif t_rec["action"] == "run_set" and t_rec["input"].get("kind") == "extra_run":
                stats.rows["row10_extra_run_undone"] += 1
    elif action == "run_set" and inp.get("kind") == "extra_run":
        stats.rows["row10_extra_run_created"] += 1
        state["extra_runs"].add((d, inp["run"]))
    elif action in ("list_given", "driver_knows"):
        rids: list[str] = []
        if "runs" in inp:
            rids = [rt["run"] for rt in inp["runs"]]
        elif "issues" in inp:
            for iid in inp["issues"]:
                if iid in tr.issues:
                    rids.extend(tr.issues[iid].runs.keys())
        elif "issue" in inp and inp["issue"] in tr.issues:
            rids = list(tr.issues[inp["issue"]].runs.keys())
        for rid in rids:
            if (d, rid) in state["extra_runs"]:
                stats.rows["row10_extra_run_told"] += 1
                state["told_extra_runs"].add((d, rid))
    elif action == "ride_set" and inp.get("way") == "in":
        stats.rows["row11_way_in_ride_change"] += 1
        if inp.get("scope") == "today":
            absent, came_p, in_ch = tr._presence_and_in_change(
                at_dt=tr.now_dt, at_seq=None, undone_at_dt=None, target_date=d
            )
            for c in inp["children"]:
                if absent.get(c, False) and came_p.get(c) and in_ch.get(c, False):
                    stats.rows["row11_absent_came_ride_in"] += 1
    elif action == "stop_set" and inp.get("way") == "in":
        stats.rows["row11_way_in_stop_change"] += 1
    elif action == "receiver_set" and inp.get("way") == "in":
        stats.rows["row11_way_in_receiver_change"] += 1


def _run_sequence(
    num_children: int,
    undecided_date: str | None,
    steps: list[StepSpec],
    *,
    service_kind: str = "fake",
    stats: RunsStats | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    tr, close = _make_runs_tracker(
        _make_runs_academy(num_children, undecided_date=undecided_date),
        service_kind=service_kind,
        start_date=MONDAYS[0],
        skip_validate=True,
    )
    try:
        issue_id_map: dict[str, str] = {}
        press_id_map: dict[str, str] = {}
        executed: list[tuple[StepSpec, str, str]] = []
        state: dict[str, Any] = {
            "extra_runs": set(),
            "told_extra_runs": set(),
        }

        by_day: dict[str, list[StepSpec]] = {m: [] for m in MONDAYS}
        for s in steps:
            by_day[s.day_date].append(s)

        for day_idx, day_date in enumerate(MONDAYS):
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            done_cps: set[datetime] = set()

            # Check beginning of day (catches cross-week leaks & closed inheritance)
            diffs = _compare_day(tr, day_date, "start_of_day", stats)
            if stats is not None and day_idx > 0:
                prev_day = MONDAYS[day_idx - 1]
                if any(d == prev_day for d, _r in state["told_extra_runs"]):
                    stats.rows["row10_extra_run_next_week_checked"] += 1
            if diffs:
                return diffs, executed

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
                    found.extend(_compare_day(tr, day_date, f"cp:{tag}", stats))
                    if found:
                        return found
                return found

            for step in sorted(by_day[day_date], key=lambda s: s.at_time):
                step_dt = _ts(f"{day_date}T{step.at_time}:00+09:00")
                diffs = _flush_cps_up_to(step_dt)
                if diffs:
                    return diffs, executed
                if step_dt > tr.now_dt:
                    tr.set_time(_iso(step_dt))

                call = _step_to_call(tr, step, issue_id_map, press_id_map)
                if call is None:
                    if stats is not None:
                        stats.refused[step.kind] += 1
                    executed.append((step, "skipped", "precondition_missing"))
                    continue

                action, inp, was = call
                pid = tr.next_press_id("p")
                ans = tr.send(action, inp, was=was, press_id=pid, pressed_at=_iso(step_dt))
                res = ans.get("result", "")
                if res == "done":
                    if stats is not None:
                        stats.accepted[step.kind] += 1
                    orig_p = step.params.get("created_press_ref")
                    if orig_p is not None:
                        press_id_map[orig_p] = pid
                    else:
                        press_id_map[pid] = pid
                    if action == "list_handed":
                        orig_ref = step.params.get("created_ref")
                        issue_id_map[orig_ref or inp["issue"]] = inp["issue"]
                    elif action in ("list_given", "driver_knows") and "runs" in inp:
                        orig_ref = step.params.get("created_ref")
                        issue_id_map[orig_ref or pid] = pid
                    tr.last_own_press_id = pid if ans.get("undo") else None
                    tr.accepted_presses.append(pid)
                    executed.append((step, "done", f"{action}({pid}) {inp}"))
                else:
                    if stats is not None:
                        stats.refused[step.kind] += 1
                    executed.append((step, f"{res}:{ans.get('code', '')}", f"{action} {inp}"))

                _update_row_stats(tr, step, action, inp, res, ans, pid, stats, state)

                diffs = _compare_day(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return diffs, executed

            diffs = _flush_cps_up_to(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return diffs, executed

        return [], executed
    finally:
        close()


def _generate_and_run(
    rng: random.Random,
    stats: RunsStats,
    *,
    service_kind: str = "fake",
) -> tuple[int, str | None, list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    num_children = rng.choice([3, 4])
    undecided_date = rng.choice([MONDAYS[2], MONDAYS[3]]) if rng.random() < 0.25 else None
    child_ids = [f"k{i}" for i in range(1, num_children + 1)]
    tr, close = _make_runs_tracker(
        _make_runs_academy(num_children, undecided_date=undecided_date),
        service_kind=service_kind,
        start_date=MONDAYS[0],
        skip_validate=True,
    )
    try:
        issue_id_map: dict[str, str] = {}
        press_id_map: dict[str, str] = {}
        recorded: list[StepSpec] = []
        executed: list[tuple[StepSpec, str, str]] = []
        extra_seq = [0]
        state: dict[str, Any] = {
            "extra_runs": set(),
            "told_extra_runs": set(),
        }

        for day_idx, day_date in enumerate(MONDAYS):
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            n_presses = rng.randint(5, 11)
            mins = sorted(rng.sample(range(9 * 60, 18 * 60), n_presses))
            done_cps: set[datetime] = set()
            last_kind: str | None = None

            diffs = _compare_day(tr, day_date, "start_of_day", stats)
            if day_idx > 0:
                prev_day = MONDAYS[day_idx - 1]
                if any(d == prev_day for d, _r in state["told_extra_runs"]):
                    stats.rows["row10_extra_run_next_week_checked"] += 1
            if diffs:
                return num_children, undecided_date, recorded, diffs, executed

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
                    found.extend(_compare_day(tr, day_date, f"cp:{tag}", stats))
                    if found:
                        return found
                return found

            for m in mins:
                at_time = f"{m // 60:02d}:{m % 60:02d}"
                step_dt = _ts(f"{day_date}T{at_time}:00+09:00")
                diffs = _flush_cps_up_to(step_dt)
                if diffs:
                    return num_children, undecided_date, recorded, diffs, executed
                if step_dt > tr.now_dt:
                    tr.set_time(_iso(step_dt))

                step = _generate_step(
                    rng, tr, day_idx, day_date, at_time, child_ids,
                    last_kind=last_kind, extra_seq=extra_seq,
                )
                call = _step_to_call(tr, step, issue_id_map, press_id_map)
                if call is None:
                    stats.refused[step.kind] += 1
                    last_kind = step.kind
                    continue

                action, inp, was = call
                pid = tr.next_press_id("p")
                ans = tr.send(action, inp, was=was, press_id=pid, pressed_at=_iso(step_dt))
                res = ans.get("result", "")
                if res == "done":
                    stats.accepted[step.kind] += 1
                    step.params["created_press_ref"] = pid
                    press_id_map[pid] = pid
                    if action == "list_handed":
                        step.params["created_ref"] = inp["issue"]
                        issue_id_map[inp["issue"]] = inp["issue"]
                    elif action in ("list_given", "driver_knows") and "runs" in inp:
                        step.params["created_ref"] = pid
                        issue_id_map[pid] = pid
                    tr.last_own_press_id = pid if ans.get("undo") else None
                    tr.accepted_presses.append(pid)
                    recorded.append(step)
                    executed.append((step, "done", f"{action}({pid}) {inp}"))
                else:
                    stats.refused[step.kind] += 1
                    executed.append((step, f"{res}:{ans.get('code', '')}", f"{action} {inp}"))
                last_kind = step.kind

                _update_row_stats(tr, step, action, inp, res, ans, pid, stats, state)

                diffs = _compare_day(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return num_children, undecided_date, recorded, diffs, executed

            diffs = _flush_cps_up_to(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return num_children, undecided_date, recorded, diffs, executed

        return num_children, undecided_date, recorded, [], executed
    finally:
        close()


def _shrink(
    num_children: int,
    undecided_date: str | None,
    steps: list[StepSpec],
    target_diff: dict[str, Any],
    *,
    service_kind: str = "fake",
) -> tuple[list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    sig = _diff_sig(target_diff)
    cur = list(steps)
    cur_diffs = [target_diff]
    cur_exec: list[tuple[StepSpec, str, str]] = []

    def _keeps(cand: list[StepSpec]) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]] | None:
        diffs, ex = _run_sequence(num_children, undecided_date, cand, service_kind=service_kind)
        matched = [d for d in diffs if _diff_sig(d) == sig]
        return (matched, ex) if matched else None

    chunk = max(1, len(cur) // 2)
    while chunk >= 2 and len(cur) > 1:
        i = len(cur)
        dropped = False
        while i > 0:
            lo = max(0, i - chunk)
            cand = cur[:lo] + cur[i:]
            hit = _keeps(cand)
            if hit is not None:
                cur = cand
                cur_diffs, cur_exec = hit
                dropped = True
            i = lo
        if not dropped:
            chunk //= 2

    changed = True
    while changed and len(cur) > 0:
        changed = False
        for i in range(len(cur) - 1, -1, -1):
            cand = cur[:i] + cur[i + 1:]
            hit = _keeps(cand)
            if hit is not None:
                cur = cand
                cur_diffs, cur_exec = hit
                changed = True
                break

    if not cur_exec:
        diffs, cur_exec = _run_sequence(num_children, undecided_date, cur, service_kind=service_kind)
        if diffs:
            cur_diffs = diffs
    return cur, cur_diffs, cur_exec


def _format_failure(
    service_kind: str,
    seed: int,
    seq_idx: int,
    num_children: int,
    undecided_date: str | None,
    short_steps: list[StepSpec],
    short_diffs: list[dict[str, Any]],
    short_exec: list[tuple[StepSpec, str, str]],
) -> str:
    lines = [
        f"DIFF [{service_kind}] seed={seed} seq={seq_idx} children={num_children} "
        f"undecided={undecided_date} shortest_len={len(short_steps)}",
    ]
    for idx, (s, res, detail) in enumerate(short_exec, 1):
        lines.append(f"  {idx:2d}. {s.day_date} {s.at_time} {s.kind} [{res}] {detail}")
    for d in short_diffs:
        lines.append(
            f"  DIFF {d['date']} {d['at']} ({d['label']}) run={d['run']} field={d['field']}"
        )
        lines.append(f"    expected: {d['expected']}")
        lines.append(f"    actual:   {d['actual']}")
    return "\n".join(lines)


def _aimed_row_steps() -> list[StepSpec]:
    """Short aimed sequence guaranteeing every row sub-counter is reached."""
    return [
        # Row 9: absent + came + came_undo
        StepSpec(MONDAYS[0], "09:10", "child_absent", {"child": "k1"}),
        StepSpec(MONDAYS[0], "09:15", "came", {"child": "k1", "created_press_ref": "aim_came1"}),
        StepSpec(MONDAYS[0], "09:20", "came_undo", {"child": "k1", "arrival_press": "aim_came1"}),
        # Row 9: undo of came
        StepSpec(MONDAYS[0], "09:21", "child_absent", {"child": "k3"}),
        StepSpec(MONDAYS[0], "09:22", "came", {"child": "k3"}),
        StepSpec(MONDAYS[0], "09:23", "undo", {}),
        # Row 10: extra_run undone (unused), plus extra_run created, told on W1, checked on W2
        StepSpec(MONDAYS[0], "09:25", "run_extra_home", {"run": "rx_aim_u", "van": "va", "leaves": "16:15", "ends": "16:35"}),
        StepSpec(MONDAYS[0], "09:26", "undo", {}),
        StepSpec(MONDAYS[0], "09:30", "run_extra_home", {"run": "rx_aim_t", "van": "va", "leaves": "17:15", "ends": "17:35"}),
        StepSpec(MONDAYS[0], "09:35", "list_given_without_text", {"runs": ["rx_aim_t"]}),
        # Row 11: absent + came + ride_set(way='in', today)
        StepSpec(MONDAYS[1], "09:10", "child_absent", {"child": "k2"}),
        StepSpec(MONDAYS[1], "09:15", "came", {"child": "k2"}),
        StepSpec(MONDAYS[1], "09:20", "ride_in_today_other_run", {
            "child": "k2", "run": "r_in", "stop": "st2",
            "receive_kind": "call", "guardian_idx": 0, "from_date": MONDAYS[1],
        }),
    ]


class WeeksRunsRandomTests(unittest.TestCase):
    def _run_for_service(self, service_kind: str, sequences: int) -> None:
        seed = int(os.environ.get("RUNS_SEED", "20270301"))
        rng = random.Random(seed)
        stats = RunsStats()
        print(f"\n[{service_kind}] RUNS_SEED={seed} sequences={sequences}")

        found_by_sig: dict[tuple[Any, ...], str] = {}
        diff_counts: dict[tuple[Any, ...], int] = {}
        for seq_idx in range(sequences):
            num_children, undecided_date, steps, diffs, _ex = _generate_and_run(
                rng, stats, service_kind=service_kind
            )
            if diffs:
                sig = _diff_sig(diffs[0])
                diff_counts[sig] = diff_counts.get(sig, 0) + 1
                if sig not in found_by_sig:
                    short_steps, short_diffs, short_exec = _shrink(
                        num_children, undecided_date, steps, diffs[0], service_kind=service_kind
                    )
                    found_by_sig[sig] = _format_failure(
                        service_kind, seed, seq_idx, num_children, undecided_date,
                        short_steps, short_diffs, short_exec,
                    )

        # Ensure every row sub-counter is reached even on small default runs.
        aimed_steps = _aimed_row_steps()
        aimed_diffs, aimed_exec = _run_sequence(
            3, MONDAYS[3], aimed_steps, service_kind=service_kind, stats=stats
        )
        if aimed_diffs:
            sig = _diff_sig(aimed_diffs[0])
            diff_counts[sig] = diff_counts.get(sig, 0) + 1
            if sig not in found_by_sig:
                found_by_sig[sig] = _format_failure(
                    service_kind, seed, -1, 3, MONDAYS[3], aimed_steps, aimed_diffs, aimed_exec
                )

        print(f"[{service_kind}] Comparisons: {stats.comparisons} (entries: {stats.entry_comparisons}, closed: {stats.closed_comparisons})")
        print(f"[{service_kind}] Expected a question: {stats.expected_question}")
        print(f"[{service_kind}] Missed checks: {stats.missed_checks} (true: {stats.missed_true})")
        print(f"[{service_kind}] Van-gone checks: {stats.van_gone_checks} (true: {stats.van_gone_true})")
        print(f"[{service_kind}] Rows reached:")
        zero_rows = []
        for rname in ROW_NAMES:
            cnt = stats.rows[rname]
            print(f"  {rname:<38} {cnt:5d}")
            if cnt == 0:
                zero_rows.append(rname)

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
            failures.append(f"row(s) never reached: {', '.join(zero_rows)}")
        if failures:
            self.fail(f"[{service_kind}] " + "; ".join(failures))

    def test_runs_random_fake(self) -> None:
        sequences = int(os.environ.get("RUNS_SEQUENCES", "15"))
        self._run_for_service("fake", sequences)

    def test_runs_random_real(self) -> None:
        sequences = int(os.environ.get("RUNS_REAL_SEQUENCES", "5"))
        self._run_for_service("real", sequences)


class AimedRowTests(unittest.TestCase):
    """Deterministic checks for each of rows 9, 10, 11, 13 on BOTH services."""

    def _for_both(self, fn: Callable[[str, RunsWeekTracker], None]) -> None:
        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                tr, close = _make_runs_tracker(
                    _make_runs_academy(3, undecided_date=MONDAYS[3]),
                    service_kind=service_kind,
                    start_date=MONDAYS[0],
                )
                try:
                    fn(service_kind, tr)
                finally:
                    close()

    def test_row9_came_undo_across_weeks(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str=MONDAYS[0])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T15:35:00+09:00")
            self.assertEqual(tr.send("child_absent", {"child": "k1", "date": MONDAYS[1]}, was="none")["result"], "done")
            a_came = tr.send("came", {"child": "k1", "date": MONDAYS[1]})
            self.assertEqual(a_came["result"], "done")
            self.assertTrue(a_came["undo"])
            a_cu = tr.send("came_undo", {"child": "k1", "date": MONDAYS[1], "arrival_press": a_came["press"]})
            self.assertEqual(a_cu["result"], "done")
            self.assertFalse(a_cu["undo"])
            self.assertEqual(_compare_day(tr, MONDAYS[1], "row9_w2_after_came_undo", None), [])
            tr.set_date(MONDAYS[2], f"{MONDAYS[2]}T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str=MONDAYS[2])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[2], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row9_w3", None), [])
        self._for_both(_check)

    def test_row10_extra_run_no_leak_and_undo(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str=MONDAYS[0])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            ax = tr.send("run_set", {"run": "r_x", "kind": "extra_run", "date": MONDAYS[1], "van": "va", "way": "home", "leaves": "16:20", "ends": "16:40"})
            self.assertEqual(ax["result"], "done")
            self.assertEqual(tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r_x", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}, "scope": "today", "date": MONDAYS[1]}, was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}])["result"], "done")
            rm, ents = tr.issue_entries_input(["r_x"], date_str=MONDAYS[1])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[1], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[1], "row10_w2", None), [])
            tr.set_date(MONDAYS[2], f"{MONDAYS[2]}T10:00:00+09:00")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row10_w3_start", None), [])
            rm, ents = tr.issue_entries_input(["r1"], date_str=MONDAYS[2])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[2], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row10_w3_after", None), [])
        self._for_both(_check)

    def test_row10_reused_extra_run_id_has_no_history(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            self.assertEqual(tr.send("run_set", {"run": "rx1", "kind": "extra_run", "date": MONDAYS[0], "van": "va", "way": "home", "leaves": "16:20", "ends": "16:40"})["result"], "done")
            self.assertEqual(tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "rx1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}, "scope": "today", "date": MONDAYS[0]}, was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}])["result"], "done")
            rm, ents = tr.issue_entries_input(["rx1"], date_str=MONDAYS[0])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            # W2 has no rx1
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            self.assertEqual(_compare_day(tr, MONDAYS[1], "row10_reuse_w2", None), [])
            # W3 creates rx1 again as an extra_run: must have has=None, needs=[], entries=[]
            tr.set_date(MONDAYS[2], f"{MONDAYS[2]}T10:00:00+09:00")
            self.assertEqual(tr.send("run_set", {"run": "rx1", "kind": "extra_run", "date": MONDAYS[2], "van": "va", "way": "home", "leaves": "16:20", "ends": "16:40"})["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row10_reuse_w3", None), [])
        self._for_both(_check)

    def test_row11_run_way_flip_and_cross_way_ride_refused(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            a_flip_t = tr.send("run_set", {"run": "r_in", "kind": "time_today", "date": MONDAYS[0], "van": "va", "way": "home", "leaves": "14:10", "ends": "14:30"}, was={"van": "va", "way": "in", "leaves": "14:10", "ends": "14:30", "cancelled": False})
            self.assertEqual((a_flip_t["result"], a_flip_t.get("code")), ("refused", "invalid_input"))
            a_flip_u = tr.send("run_set", {"run": "r_in", "kind": "usual", "date": MONDAYS[0], "van": "va", "way": "home", "leaves": "14:10", "ends": "14:30", "period": PERIOD, "weekday": WEEKDAY}, was={"van": "va", "way": "in", "leaves": "14:10", "ends": "14:30", "cancelled": False})
            self.assertEqual((a_flip_u["result"], a_flip_u.get("code")), ("refused", "invalid_input"))
            a_cross = tr.send("ride_set", {"children": ["k1"], "way": "in", "mode": "run", "run": "r1", "scope": "today", "date": MONDAYS[0]}, was=[{"child": "k1", "mode": "run", "run": "r_in", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}])
            self.assertEqual((a_cross["result"], a_cross.get("code")), ("refused", "not_found"))
        self._for_both(_check)

    def test_row13_undecided_holiday_decided(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            # MONDAYS[3] starts undecided in _for_both fixture
            self.assertEqual(_compare_day(tr, MONDAYS[3], "row13_undecided", None), [])
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[3], "state": "closed"}, was="undecided")["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[3], "row13_undecided_closed", None), [])
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[3], "state": "open"}, was="closed")["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[3], "row13_undecided_open", None), [])
        self._for_both(_check)

    def test_row11_way_in_absent_came_ride_set(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r_in"], date_str=MONDAYS[0])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            self.assertEqual(tr.send("child_absent", {"child": "k1", "date": MONDAYS[1]}, was="none")["result"], "done")
            self.assertEqual(tr.send("came", {"child": "k1", "date": MONDAYS[1]})["result"], "done")
            self.assertEqual(tr.send("ride_set", {"children": ["k1"], "way": "in", "mode": "run", "run": "r_in", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}, "scope": "today", "date": MONDAYS[1]}, was=[{"child": "k1", "mode": "run", "run": "r_in", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}])["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[1], "row11_w2_after_ride_in", None), [])
            tr.set_date(MONDAYS[2], f"{MONDAYS[2]}T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r_in"], date_str=MONDAYS[2])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[2], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row11_w3", None), [])
        self._for_both(_check)

    def test_row13_day_closed_inherits_usual_and_reopens(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
            rm, ents = tr.issue_entries_input(["r1"], date_str=MONDAYS[0])
            self.assertEqual(tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})["result"], "done")
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            a_cl = tr.send("day_closed", {"date": MONDAYS[1], "state": "closed"}, was=None)
            self.assertEqual(a_cl["result"], "done")
            self.assertTrue(a_cl["undo"])  # point 14: a closing can be undone
            self.assertEqual(_compare_day(tr, MONDAYS[1], "row13_w2_closed", None), [])
            # W3 still inherits W1 usual telling while W2 is closed.
            tr.set_date(MONDAYS[2], f"{MONDAYS[2]}T10:00:00+09:00")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row13_w3_inherits_w1", None), [])
            # Reopening a future day (or before the 20m cutoff) restores runs cleanly.
            a_op = tr.send("day_closed", {"date": MONDAYS[1], "state": "open"}, was="closed")
            self.assertEqual(a_op["result"], "done")
            self.assertEqual(_compare_day(tr, MONDAYS[2], "row13_w3_after_reopen", None), [])
        self._for_both(_check)

    def test_row13_day_closed_reopened_before_cutoff_matches(self) -> None:
        def _check(_sk: str, tr: RunsWeekTracker) -> None:
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[1], "state": "closed"}, was=None)["result"], "done")
            tr.set_time(f"{MONDAYS[1]}T11:00:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[1], "state": "open"}, was="closed")["result"], "done")
            tr.set_time(f"{MONDAYS[1]}T16:35:00+09:00")
            self.assertEqual(_compare_day(tr, MONDAYS[1], "row13_reopen_before_cutoff", None), [])
        self._for_both(_check)


class Found(unittest.TestCase):
    """True faults found against DESIGN / rule go here as red named tests."""

    def test_real_day_closed_reopened_in_late_window_misses_ask_driver(self) -> None:
        """Real (PostgreSQL) silently drops ask_driver when a closed day is reopened inside 20m before departure.

        Shortest sequence:
          1. 2027-02-08 10:00 day_closed(2027-02-08, 'closed')
          2. 2027-02-08 16:35 day_closed(2027-02-08, 'open')  (15m before r2 leaves at 16:50)
        Deciding text:
          DESIGN 4.4 / Rule 8: Late compares against the list as it stood 20m before departure.
          At 16:30 the day was closed (no run stood); opening at 16:35 adds k3 inside the last 20m.
          Expected r2 needs={'give', 'ask_driver'}; real returns ['give'] only.
        """
        tr, close = _make_runs_tracker(_make_runs_academy(3), service_kind="real", start_date=MONDAYS[1])
        try:
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[1], "state": "closed"}, was=None)["result"], "done")
            tr.set_time(f"{MONDAYS[1]}T16:35:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[1], "state": "open"}, was="closed")["result"], "done")
            st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[1]}", None, role="head")
            self.assertEqual(st, 200)
            r2 = next(r for r in day["runs"] if r["run"] == "r2")
            self.assertEqual(set(r2["needs"]) - EXCLUDED_NEEDS, {"give", "ask_driver"})
        finally:
            close()

    def test_real_day_closed_reopened_after_departure_misses_van_gone_and_ask_driver(self) -> None:
        """Real (PostgreSQL) silently drops van_gone and ask_driver when a closed day is reopened after departure.

        Shortest sequence:
          1. 2027-02-08 10:00 day_closed(2027-02-08, 'closed')
          2. 2027-02-08 16:55 day_closed(2027-02-08, 'open')  (5m after r2 leaves at 16:50, before ends at 17:10)
        Deciding text:
          DESIGN 4.4 / Rule 8: A look back to departure sees the list as it stood then (closed/empty).
          Expected r2 needs={'give', 'ask_driver'}, van_gone=['k3'], missed=False.
          Real returns needs=['give'], van_gone=[], missed=True.
        """
        tr, close = _make_runs_tracker(_make_runs_academy(3), service_kind="real", start_date=MONDAYS[1])
        try:
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:00:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[1], "state": "closed"}, was=None)["result"], "done")
            tr.set_time(f"{MONDAYS[1]}T16:55:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[1], "state": "open"}, was="closed")["result"], "done")
            st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[1]}", None, role="head")
            self.assertEqual(st, 200)
            r2 = next(r for r in day["runs"] if r["run"] == "r2")
            vg = [a["child"] for a in day["attention"] if a["code"] == "van_gone" and a.get("run") == "r2"]
            self.assertEqual(set(r2["needs"]) - EXCLUDED_NEEDS, {"give", "ask_driver"})
            self.assertEqual(vg, ["k3"])
            self.assertFalse(r2["missed"])
        finally:
            close()

    def test_fake_day_closed_reopened_with_empty_told_marks_missed(self) -> None:
        """Fake service falsely marks missed=True when a closed day with an empty told list is reopened after departure.

        Shortest sequence (from seed=20270305 seq=199; also seen on regular runs r1/r2 in 10 other sequences):
          1. 2027-02-01 10:17 run_set(rx, extra_run, va, home, 15:10-15:30)
          2. 2027-02-01 10:25 driver_knows(rx, entries=[])
          3. 2027-02-01 12:32 day_closed(2027-02-01, 'closed')
          4. 2027-02-01 17:28 day_closed(2027-02-01, 'open')
        Deciding text:
          DESIGN 4.4 / Rule 8: No list told and nobody on it counts as equal; a miss compares the list at departure
          (closed -> empty) against what the driver had (entries=[]).
          Expected rx missed=False; fake returns missed=True (real returns missed=False).
        """
        tr, close = _make_runs_tracker(_make_runs_academy(3), service_kind="fake", start_date=MONDAYS[0])
        try:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:17:00+09:00")
            self.assertEqual(tr.send("run_set", {"run": "rx", "kind": "extra_run", "date": MONDAYS[0], "van": "va", "way": "home", "leaves": "15:10", "ends": "15:30"})["result"], "done")
            tr.set_time(f"{MONDAYS[0]}T10:25:00+09:00")
            rm, ents = tr.issue_entries_input(["rx"], date_str=MONDAYS[0])
            self.assertEqual(tr.send("driver_knows", {"date": MONDAYS[0], "runs": rm, "entries": ents, "how": "i_called"})["result"], "done")
            tr.set_time(f"{MONDAYS[0]}T12:32:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[0], "state": "closed"}, was=None)["result"], "done")
            tr.set_time(f"{MONDAYS[0]}T17:28:00+09:00")
            self.assertEqual(tr.send("day_closed", {"date": MONDAYS[0], "state": "open"}, was="closed")["result"], "done")
            st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[0]}", None, role="head")
            self.assertEqual(st, 200)
            rx = next(r for r in day["runs"] if r["run"] == "rx")
            self.assertFalse(rx["missed"], f"fake falsely flagged missed=True on empty told list: {rx}")
        finally:
            close()


if __name__ == "__main__":
    unittest.main()
