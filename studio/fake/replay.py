"""Replay recorded van home lists through the invented Studio v1 service.

Counts only: never stores, prints, returns, or puts into an error any child name,
chat text, or hash of one. Every name is mapped immediately to a neutral id
(``c001``, ``c002``, ...), and every ``list_handed`` call carries neutral text.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Iterable, Mapping

from studio.rules import WEEKDAYS
from studio.fake.service import CONTRACT_VERSION, Service

DayKey = tuple[int, int, int, str]
RunKey = tuple[DayKey, int, str | None]
VersionEntry = tuple[int, str, set[str]]
RunsMap = Mapping[RunKey, list[VersionEntry]]

ACTION_NEEDS: frozenset[str] = frozenset(
    {"give", "confirm_pasted", "ask_driver", "usual_changed"}
)
ACK_ACTIONS: frozenset[str] = frozenset({"list_given", "driver_knows"})

_PLACEHOLDER_CHILD_ID = "c000"
_PLACEHOLDER_PLACE_ID = "pl_unknown"
_PLACEHOLDER_GUARDIAN_ID = "g_unknown"
_PLACEHOLDER_RUN_ID = "r_placeholder"
_PERIOD_ID = "p_replay"
_DEVICE_ID = "phone"
_ROLE = "head"


def _day_date(day: DayKey) -> date:
    return date(day[0], day[1], day[2])


def _date_iso(day: DayKey) -> str:
    return _day_date(day).isoformat()


def _weekday_code(day: DayKey) -> str:
    return WEEKDAYS[_day_date(day).weekday()]


def _fmt_minute(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _fmt_ts(date_str: str, minute: int, sec: int = 0) -> str:
    clamped_sec = max(0, min(59, sec))
    return f"{date_str}T{minute // 60:02d}:{minute % 60:02d}:{clamped_sec:02d}+09:00"


def _valid_minute(minute: int) -> bool:
    return type(minute) is int and 0 <= minute < 1440


def _receiver_to_input(rec: Mapping[str, Any] | None) -> dict[str, Any]:
    if not rec or rec.get("kind") != "call":
        kind = rec.get("kind", "not_known") if rec else "not_known"
        if kind not in ("alone", "not_known"):
            kind = "not_known"
        return {"kind": kind}
    who = rec.get("who")
    who_id = who["id"] if isinstance(who, dict) else who
    return {"kind": "call", "who": str(who_id)}


def _add_counts(target: dict[str, int], source: Mapping[str, int]) -> None:
    for key, val in source.items():
        target[key] = target.get(key, 0) + val


def _empty_day_bucket(date_str: str, weekday: str) -> dict[str, Any]:
    return {
        "date": date_str,
        "weekday": weekday,
        "lists": {
            "exact": 0,
            "mismatch": 0,
            "mismatch_by_cause": {},
            "missing_children": 0,
            "extra_children": 0,
        },
        "non_done": {
            "total": 0,
            "by_result_code": {},
        },
        "unexpressible": {},
        "van_resolution": {},
        "asking": {
            "versions": 0,
            "before": 0,
            "after_presses": 0,
            "after_handover": 0,
            "quiet_although_wrote": 0,
            "still_asked_until_departure": 0,
            "left_while_asking": 0,
            "needs_before_by_code": {},
            "needs_after_presses_by_code": {},
            "needs_after_handover_by_code": {},
            "still_asked_by_code": {},
        },
        "presses": {
            "by_kind": {},
            "total_with_acks": 0,
            "total_without_acks": 0,
            "names_typed": 0,
        },
        "next_same_weekday": {
            "rides_changed": 0,
            "runs_changed": 0,
            "new_children_on_runs": 0,
        },
        "exceptions": {},
    }


def _empty_total_bucket() -> dict[str, Any]:
    return {
        "lists": {
            "exact": 0,
            "mismatch": 0,
            "mismatch_by_cause": {},
            "missing_children": 0,
            "extra_children": 0,
        },
        "non_done": {
            "total": 0,
            "by_result_code": {},
        },
        "unexpressible": {},
        "van_resolution": {},
        "asking": {
            "versions": 0,
            "before": 0,
            "after_presses": 0,
            "after_handover": 0,
            "quiet_although_wrote": 0,
            "still_asked_until_departure": 0,
            "left_while_asking": 0,
            "needs_before_by_code": {},
            "needs_after_presses_by_code": {},
            "needs_after_handover_by_code": {},
            "still_asked_by_code": {},
        },
        "presses": {
            "by_kind": {},
            "total_with_acks": 0,
            "total_without_acks": 0,
            "names_typed": 0,
        },
        "next_same_weekday": {
            "rides_changed": 0,
            "runs_changed": 0,
            "new_children_on_runs": 0,
        },
        "exceptions": {},
    }


def _merge_day_into_total(total: dict[str, Any], day_res: Mapping[str, Any]) -> None:
    for field in ("exact", "mismatch", "missing_children", "extra_children"):
        total["lists"][field] += day_res["lists"][field]
    _add_counts(total["lists"]["mismatch_by_cause"], day_res["lists"]["mismatch_by_cause"])

    total["non_done"]["total"] += day_res["non_done"]["total"]
    _add_counts(total["non_done"]["by_result_code"], day_res["non_done"]["by_result_code"])

    _add_counts(total["unexpressible"], day_res["unexpressible"])
    _add_counts(total["van_resolution"], day_res["van_resolution"])

    for field in (
        "versions",
        "before",
        "after_presses",
        "after_handover",
        "quiet_although_wrote",
        "still_asked_until_departure",
        "left_while_asking",
    ):
        total["asking"][field] += day_res["asking"][field]
    for map_field in (
        "needs_before_by_code",
        "needs_after_presses_by_code",
        "needs_after_handover_by_code",
        "still_asked_by_code",
    ):
        _add_counts(total["asking"][map_field], day_res["asking"][map_field])

    _add_counts(total["presses"]["by_kind"], day_res["presses"]["by_kind"])
    total["presses"]["total_with_acks"] += day_res["presses"]["total_with_acks"]
    total["presses"]["total_without_acks"] += day_res["presses"]["total_without_acks"]
    total["presses"]["names_typed"] += day_res["presses"]["names_typed"]

    for field in ("rides_changed", "runs_changed", "new_children_on_runs"):
        total["next_same_weekday"][field] += day_res["next_same_weekday"][field]

    _add_counts(total["exceptions"], day_res["exceptions"])


def _record_exception(bucket: dict[str, Any], exc: BaseException, site: str) -> None:
    key = f"{type(exc).__name__}@{site}"
    bucket["exceptions"][key] = bucket["exceptions"].get(key, 0) + 1


def _inc(mapping: dict[str, int], key: str, delta: int = 1) -> None:
    mapping[key] = mapping.get(key, 0) + delta


def _neutral_runs(
    runs: RunsMap,
) -> tuple[
    dict[str, dict[tuple[int, str], dict[str, Any]]],
    dict[str, dict[str, int]],
    dict[str, dict[str, int]],
    bool,
    set[str],
]:
    """Strip all raw names and texts immediately, resolve vans, and group by date."""
    # Map every unique child name to a neutral id (sorted for determinism).
    raw_names: set[str] = set()
    by_day_raw: dict[str, list[tuple[DayKey, int, str | None, list[VersionEntry]]]] = defaultdict(list)
    unexpr_by_day: dict[str, Counter[str]] = defaultdict(Counter)
    van_res_by_day: dict[str, Counter[str]] = defaultdict(Counter)

    for (day, minute, van), versions in runs.items():
        date_str = _date_iso(day)
        if not _valid_minute(minute):
            unexpr_by_day[date_str]["minute_out_of_range"] += 1
            continue
        by_day_raw[date_str].append((day, minute, van, list(versions)))
        for _, _, names in versions:
            raw_names.update(names)

    name_to_id: dict[str, str] = {
        name: f"c{idx:03d}" for idx, name in enumerate(sorted(raw_names), start=1)
    }
    all_child_ids = set(name_to_id.values())

    # Resolve vans chronologically by date.
    resolved_by_day: dict[str, dict[tuple[int, str], dict[str, Any]]] = {}
    history_by_weekday: dict[str, list[tuple[str, dict[int, list[str]]]]] = defaultdict(list)
    used_third_van = False

    for date_str in sorted(by_day_raw.keys()):
        entries = sorted(
            by_day_raw[date_str],
            key=lambda item: (item[1], "" if item[2] is None else item[2]),
        )
        wd = _weekday_code(entries[0][0])
        day_runs: dict[tuple[int, str], dict[str, Any]] = {}
        day_minutes_to_vans: dict[int, list[str]] = defaultdict(list)

        # First pass: known vans ("1", "2")
        pending_unknown: list[tuple[DayKey, int, str | None, list[VersionEntry]]] = []
        for item in entries:
            day, minute, van, versions = item
            if van == "1":
                rv = "v1"
            elif van == "2":
                rv = "v2"
            elif van is None:
                pending_unknown.append(item)
                continue
            else:
                unexpr_by_day[date_str]["other_van"] += 1
                used_third_van = True
                rv = "v3"
            _store_neutral_run(
                day_runs,
                day_minutes_to_vans,
                minute,
                rv,
                versions,
                name_to_id,
                unexpr_by_day[date_str],
            )

        # Second pass: unknown vans (van is None)
        earlier_days = history_by_weekday.get(wd, [])
        for _, minute, _, versions in pending_unknown:
            matched_van: str | None = None
            for _, min_map in reversed(earlier_days):
                if minute in min_map and min_map[minute]:
                    matched_van = sorted(min_map[minute])[0]
                    break
            if matched_van is not None:
                if (minute, matched_van) in day_runs:
                    unexpr_by_day[date_str]["unknown_van_collision"] += 1
                    used_third_van = True
                    rv = "v3"
                else:
                    van_res_by_day[date_str]["unknown_van_resolved_from_earlier"] += 1
                    rv = matched_van
            else:
                unexpr_by_day[date_str]["unknown_van_third"] += 1
                used_third_van = True
                rv = "v3"
            _store_neutral_run(
                day_runs,
                day_minutes_to_vans,
                minute,
                rv,
                versions,
                name_to_id,
                unexpr_by_day[date_str],
            )

        resolved_by_day[date_str] = day_runs
        # Record this day's minute->vans map for later same-weekday resolution
        for min_val in day_minutes_to_vans:
            day_minutes_to_vans[min_val] = sorted(set(day_minutes_to_vans[min_val]))
        history_by_weekday[wd].append((date_str, dict(day_minutes_to_vans)))

    return (
        resolved_by_day,
        {k: dict(v) for k, v in unexpr_by_day.items()},
        {k: dict(v) for k, v in van_res_by_day.items()},
        used_third_van,
        all_child_ids,
    )


def _store_neutral_run(
    day_runs: dict[tuple[int, str], dict[str, Any]],
    day_minutes_to_vans: dict[int, list[str]],
    minute: int,
    van_id: str,
    versions: list[VersionEntry],
    name_to_id: Mapping[str, str],
    unexpr: Counter[str],
) -> None:
    if not versions:
        unexpr["no_versions"] += 1
        return
    neutral_versions: list[dict[str, Any]] = []
    for idx, (write_min, _, names) in enumerate(versions):
        cids = frozenset(name_to_id[n] for n in names)
        if not _valid_minute(write_min):
            unexpr["minute_out_of_range"] += 1
            continue
        neutral_versions.append(
            {
                "write_min": write_min,
                "idx": idx,
                "cids": cids,
                "typed_count": len(names),
            }
        )
    if not neutral_versions:
        unexpr["no_versions"] += 1
        return
    # Sort versions by write minute, preserving input order on ties.
    neutral_versions.sort(key=lambda v: (v["write_min"], v["idx"]))
    key = (minute, van_id)
    if key in day_runs:
        unexpr["duplicate_run_slot"] += 1
        # Keep existing versions and append new ones in write order.
        merged = day_runs[key]["versions"] + neutral_versions
        merged.sort(key=lambda v: (v["write_min"], v["idx"]))
        day_runs[key]["versions"] = merged
        day_runs[key]["final"] = merged[-1]["cids"]
    else:
        day_runs[key] = {
            "minute": minute,
            "van": van_id,
            "run_id": f"r_{minute:04d}_{van_id}",
            "versions": neutral_versions,
            "final": neutral_versions[-1]["cids"],
        }
        day_minutes_to_vans[minute].append(van_id)


def _compute_baseline_for_day(
    target_date: str,
    target_wd: str,
    resolved_by_day: Mapping[str, Mapping[tuple[int, str], dict[str, Any]]],
    baseline: str,
) -> tuple[
    list[tuple[int, str]],
    dict[str, tuple[int, str]],
    list[tuple[str, str, int, str, frozenset[str]]],
    str | None,
    set[str],
    dict[str, int],
]:
    """Compute baseline usual runs, usual rides, and last-week issues for target_date.

    Returns:
      (run_keys, child_home_key, baseline_issues, last_date, known_children, extra_unexpr)
    """
    earlier_same_wd = sorted(
        d
        for d in resolved_by_day.keys()
        if d < target_date and WEEKDAYS[date.fromisoformat(d).weekday()] == target_wd
    )
    earlier_all_children: set[str] = set()
    for d in resolved_by_day:
        if d < target_date:
            for rinfo in resolved_by_day[d].values():
                earlier_all_children.update(rinfo["final"])
                for v in rinfo["versions"]:
                    earlier_all_children.update(v["cids"])

    extra_unexpr: dict[str, int] = {}
    if not earlier_same_wd:
        return [], {}, [], None, earlier_all_children, extra_unexpr

    last_date = earlier_same_wd[-1]
    if baseline == "last":
        window = [last_date]
    else:
        window = earlier_same_wd[-4:]

    # Runs of this weekday: union of (minute, van) seen on that weekday in the baseline.
    run_keys_set: set[tuple[int, str]] = set()
    for d in window:
        run_keys_set.update(resolved_by_day[d].keys())
    run_keys = sorted(run_keys_set)

    # Usual rides for each child.
    child_home_key: dict[str, tuple[int, str]] = {}
    if baseline == "last":
        last_runs = resolved_by_day[last_date]
        child_candidates: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for rk in sorted(last_runs.keys()):
            for cid in sorted(last_runs[rk]["final"]):
                child_candidates[cid].append(rk)
        for cid, rks in child_candidates.items():
            child_home_key[cid] = rks[0]
            if len(rks) > 1:
                _inc(extra_unexpr, "baseline_child_in_two_runs")
    else:
        # "often": runs in which a child stood on at least two of the last four
        # recorded same weekdays, in the latest of them.
        child_days: dict[str, list[tuple[str, list[tuple[int, str]]]]] = defaultdict(list)
        for d in window:
            d_runs = resolved_by_day[d]
            present_on_day: dict[str, list[tuple[int, str]]] = defaultdict(list)
            for rk in sorted(d_runs.keys()):
                for cid in sorted(d_runs[rk]["final"]):
                    present_on_day[cid].append(rk)
            for cid, rks in present_on_day.items():
                child_days[cid].append((d, rks))
        for cid, day_entries in child_days.items():
            if len(day_entries) >= 2:
                _, latest_rks = day_entries[-1]
                child_home_key[cid] = latest_rks[0]

    # Last week's final lists (the nearest earlier recorded same weekday) become
    # what the driver already has (given without text) when the run exists in baseline.
    baseline_issues: list[tuple[str, str, int, str, frozenset[str]]] = []
    last_runs = resolved_by_day[last_date]
    for rk in sorted(last_runs.keys()):
        if rk in run_keys_set:
            minute, van_id = rk
            run_id = f"r_{minute:04d}_{van_id}"
            baseline_issues.append((last_date, run_id, minute, van_id, last_runs[rk]["final"]))

    return run_keys, child_home_key, baseline_issues, last_date, earlier_all_children, extra_unexpr


def _build_academy(
    *,
    period_start: str,
    target_wd: str,
    run_keys: list[tuple[int, str]],
    child_home_key: Mapping[str, tuple[int, str]],
    known_children: set[str],
    has_baseline: bool,
    used_third_van: bool,
) -> dict[str, Any]:
    vehicles = [
        {"van": "v1", "number": "van-1", "seats": None},
        {"van": "v2", "number": "van-2", "seats": None},
    ]
    if used_third_van:
        vehicles.append({"van": "v3", "number": "van-3", "seats": None})

    child_ids = sorted(known_children)
    if not child_ids:
        child_ids = [_PLACEHOLDER_CHILD_ID]
    children = [
        {
            "child": cid,
            "label": cid,
            "tell": None,
            "birth_year": None,
            "preschool": False,
            "provisional": False,
        }
        for cid in child_ids
    ]

    usual_runs: list[dict[str, Any]] = []
    for minute, van_id in run_keys:
        usual_runs.append(
            {
                "period": _PERIOD_ID,
                "weekday": target_wd,
                "run": f"r_{minute:04d}_{van_id}",
                "van": van_id,
                "way": "home",
                "leaves": _fmt_minute(minute),
                "ends": None,
                "from": period_start,
                "to": None,
            }
        )
    if not usual_runs:
        # Schema requires minItems: 1; use an unrelated way="in" placeholder run.
        usual_runs.append(
            {
                "period": _PERIOD_ID,
                "weekday": target_wd,
                "run": _PLACEHOLDER_RUN_ID,
                "van": "v1",
                "way": "in",
                "leaves": "00:00",
                "ends": None,
                "from": period_start,
                "to": None,
            }
        )

    usual_rides: list[dict[str, Any]] = []
    for cid in sorted(child_home_key.keys()):
        minute, van_id = child_home_key[cid]
        usual_rides.append(
            {
                "period": _PERIOD_ID,
                "child": cid,
                "weekday": target_wd,
                "way": "home",
                "mode": "run",
                "run": f"r_{minute:04d}_{van_id}",
                "stop": None,
                "receive": {"kind": "not_known", "source": "none"},
                "from": period_start,
                "to": None,
                "source": "chat_export",
            }
        )

    wd_states = [
        {
            "weekday": wd,
            "in": "draft",
            "home": "usual" if (wd == target_wd and has_baseline) else "draft",
        }
        for wd in WEEKDAYS
    ]

    return {
        "contract": CONTRACT_VERSION,
        "persons": [
            {"person": "u01", "label": "head", "role": "head"},
            {"person": "u02", "label": "keeper", "role": "keeper"},
        ],
        "devices": [
            {"device": _DEVICE_ID, "kind": "phone", "state": "approved", "last_seen": _fmt_ts(period_start, 480)},
            {"device": "pc", "kind": "pc", "state": "approved", "last_seen": _fmt_ts(period_start, 480)},
        ],
        "periods": [
            {
                "period": _PERIOD_ID,
                "title": "replay",
                "spans": [{"from": period_start, "to": None}],
                "active": True,
                "copied_from": None,
            }
        ],
        "closed_days": [],
        "vehicles": vehicles,
        "places": [{"place": _PLACEHOLDER_PLACE_ID, "label": "not_known"}],
        "guardians": [{"person": _PLACEHOLDER_GUARDIAN_ID, "label": None, "phone": None}],
        "children": children,
        "child_guardians": [],
        "enrolments": [],
        "short_names": [],
        "runs": usual_runs,
        "weekday_states": wd_states,
        "usual_rides": usual_rides,
    }


def _map_day_runs_to_service_ids(
    day_runs: Mapping[tuple[int, str], dict[str, Any]],
    baseline_run_keys: list[tuple[int, str]],
    baseline_child_home_key: Mapping[str, tuple[int, str]],
) -> dict[tuple[int, str], dict[str, Any]]:
    """Map each run of today to a service run_id and classify baseline / moved / extra."""
    baseline_set = set(baseline_run_keys)
    baseline_members: dict[tuple[int, str], set[str]] = defaultdict(set)
    for cid, rk in baseline_child_home_key.items():
        baseline_members[rk].add(cid)

    mapped: dict[tuple[int, str], dict[str, Any]] = {}
    used_baseline: set[tuple[int, str]] = set()
    unmatched_today: list[tuple[int, str]] = []

    for rk in sorted(day_runs.keys()):
        if rk in baseline_set:
            used_baseline.add(rk)
            minute, van_id = rk
            mapped[rk] = {
                "run_id": f"r_{minute:04d}_{van_id}",
                "kind": "baseline",
                "minute": minute,
                "van": van_id,
                "orig_minute": minute,
            }
        else:
            unmatched_today.append(rk)

    # Match remaining today runs to unused baseline runs of the same van with shared final children.
    available_baseline = [rk for rk in baseline_run_keys if rk not in used_baseline]
    for rk in unmatched_today:
        minute, van_id = rk
        final_cids = day_runs[rk]["final"]
        best_base: tuple[int, str] | None = None
        best_score: tuple[int, int] = (0, -10**9)
        for brk in available_baseline:
            if brk[1] != van_id:
                continue
            overlap = len(final_cids & baseline_members.get(brk, set()))
            if overlap <= 0:
                continue
            dist = abs(minute - brk[0])
            score = (overlap, -dist)
            if score > best_score:
                best_score = score
                best_base = brk
        if best_base is not None:
            available_baseline.remove(best_base)
            used_baseline.add(best_base)
            bmin, bvan = best_base
            mapped[rk] = {
                "run_id": f"r_{bmin:04d}_{bvan}",
                "kind": "moved",
                "minute": minute,
                "van": van_id,
                "orig_minute": bmin,
            }
        else:
            mapped[rk] = {
                "run_id": f"r_{minute:04d}_{van_id}",
                "kind": "extra",
                "minute": minute,
                "van": van_id,
                "orig_minute": minute,
            }

    return mapped


class _DayRunner:
    def __init__(
        self,
        service: Service,
        day_idx: int,
        date_str: str,
        bucket: dict[str, Any],
    ) -> None:
        self.service = service
        self.day_idx = day_idx
        self.date_str = date_str
        self.bucket = bucket
        self.press_seq = 0
        self.issue_seq = 0
        self.min_sec: dict[tuple[str, int], int] = defaultdict(int)
        self.gen = 1
        self.day_ver = 0

    def _next_press_id(self) -> str:
        self.press_seq += 1
        return f"pr_{self.day_idx:03d}_{self.press_seq:04d}"

    def _next_issue_id(self) -> str:
        self.issue_seq += 1
        return f"is_{self.day_idx:03d}_{self.issue_seq:04d}"

    def _next_ts(self, target_date: str, minute: int) -> str:
        key = (target_date, minute)
        sec = self.min_sec[key]
        self.min_sec[key] = min(59, sec + 1)
        ts = _fmt_ts(target_date, minute, sec)
        self.service.at(ts)
        return ts

    def advance_to(self, target_date: str, minute: int, sec: int | None = None) -> str:
        """Advance clock to (target_date, minute) at or after any presses recorded in that minute."""
        key = (target_date, minute)
        eff_sec = self.min_sec[key] if sec is None else max(sec, self.min_sec[key])
        eff_sec = min(59, eff_sec)
        ts = _fmt_ts(target_date, minute, eff_sec)
        self.service.at(ts)
        return ts

    def get_day(self, target_date: str | None = None) -> dict[str, Any]:
        d = target_date or self.date_str
        status, payload = self.service.request(_DEVICE_ID, "GET", f"/api/day/{d}", role=_ROLE)
        if status != 200:
            code = payload.get("code", "http_error") if isinstance(payload, dict) else "http_error"
            self._record_non_done("http", f"{status}:{code}")
            raise RuntimeError("day_fetch_failed")
        self.gen = payload["gen"]
        if d == self.date_str:
            self.day_ver = payload["version"]
        return payload

    def _record_non_done(self, result: str, code: str | None) -> None:
        self.bucket["non_done"]["total"] += 1
        key = f"{result}:{code}" if code else result
        _inc(self.bucket["non_done"]["by_result_code"], key)

    def send_press(
        self,
        action: str,
        inp: dict[str, Any],
        was: Any,
        *,
        minute: int,
        target_date: str | None = None,
        count_press: bool = True,
    ) -> dict[str, Any]:
        d = target_date or self.date_str
        ts = self._next_ts(d, minute)
        body = {
            "press": self._next_press_id(),
            "action": action,
            "input": inp,
            "saw": {"gen": self.gen, "day": self.day_ver},
            "was": was,
            "proposal": None,
            "line": True,
            "pressed_at": ts,
            "clock_off": 0,
        }
        status, ans = self.service.request(_DEVICE_ID, "POST", "/api/press", body, role=_ROLE)
        if count_press:
            _inc(self.bucket["presses"]["by_kind"], action)
            self.bucket["presses"]["total_with_acks"] += 1
            if action not in ACK_ACTIONS:
                self.bucket["presses"]["total_without_acks"] += 1

        if status != 200 or not isinstance(ans, dict):
            code = ans.get("code", "http_error") if isinstance(ans, dict) else "http_error"
            self._record_non_done("http", f"{status}:{code}")
            return {"result": "http", "code": f"{status}:{code}"}

        res = ans.get("result", "unknown")
        if res != "done":
            code = ans.get("code") or ans.get("reason")
            self._record_non_done(str(res), str(code) if code else None)
        else:
            if d == self.date_str and isinstance(ans.get("day"), int):
                self.day_ver = ans["day"]
        return ans


def _child_was_presence(c_snap: Mapping[str, Any] | None) -> str:
    if c_snap is None:
        return "none"
    p = c_snap.get("presence")
    if p == "absent":
        return "absent"
    if p == "came":
        return "came"
    return "none"


def _child_was_ride(cid: str, c_snap: Mapping[str, Any] | None) -> dict[str, Any]:
    if c_snap is None:
        return {
            "child": cid,
            "mode": "none",
            "run": None,
            "stop": None,
            "receive": {"kind": "not_known"},
        }
    home = c_snap["home"]
    stop = c_snap.get("stop")
    return {
        "child": cid,
        "mode": home["mode"],
        "run": home["run"],
        "stop": stop["id"] if isinstance(stop, dict) else None,
        "receive": _receiver_to_input(c_snap.get("receive")),
    }


def _run_needs_map(day_snap: Mapping[str, Any], run_id: str) -> tuple[dict[str, Any] | None, list[str]]:
    for r in day_snap["runs"]:
        if r["run"] == run_id:
            return r, list(r.get("needs", []))
    return None, []


def _record_needs(
    asking: dict[str, Any],
    needs: list[str],
    field: str,
    code_field: str,
) -> bool:
    for code in needs:
        _inc(asking[code_field], code)
    asked = any(code in ACTION_NEEDS for code in needs)
    if asked:
        asking[field] += 1
    return asked


def _snapshot_home_plan(day_snap: Mapping[str, Any]) -> tuple[dict[str, tuple[str, str | None]], dict[str, frozenset[str]]]:
    rides: dict[str, tuple[str, str | None]] = {}
    for c in day_snap["children"]:
        rides[c["child"]] = (c["home"]["mode"], c["home"]["run"])
    runs: dict[str, frozenset[str]] = {}
    for r in day_snap["runs"]:
        if r["way"] == "home":
            runs[r["run"]] = frozenset(e["child"] for e in r["entries"])
    return rides, runs


def _group_into_waves(
    events: list[dict[str, Any]], window_min: int = 10
) -> list[list[dict[str, Any]]]:
    """Group chronologically sorted version events into waves within window_min of the first."""
    waves: list[list[dict[str, Any]]] = []
    for ev in events:
        if not waves or ev["write_min"] - waves[-1][0]["write_min"] > window_min:
            waves.append([ev])
        else:
            waves[-1].append(ev)
    return waves


def _run_entries_for_issue(run_obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build schema-valid issue_entry dicts from a computed day run object."""
    out: list[dict[str, Any]] = []
    rid = run_obj["run"]
    for e in run_obj.get("entries", []):
        ent: dict[str, Any] = {
            "child": e["child"],
            "run": rid,
            "stop": e["stop"]["id"] if isinstance(e.get("stop"), dict) else None,
            "receive": _receiver_to_input(e.get("receive")),
        }
        if e.get("at") is not None:
            ent["at"] = e["at"]
        out.append(ent)
    return out


def _apply_one_version(
    *,
    ev: dict[str, Any],
    service: Service,
    runner: _DayRunner,
    date_str: str,
    bucket: dict[str, Any],
    active_children: set[str],
    run_set_applied: set[str],
    double_run_children: set[str],
    primary_final_run: Mapping[str, str],
    seen_runs_per_child_version: dict[str, set[str]],
    mid_day_multi_counted: set[str],
    last_event_by_run: dict[str, dict[str, Any]],
    pre_dep_written_runs: set[str],
) -> None:
    write_min: int = ev["write_min"]
    dep_min: int = ev["dep_min"]
    run_id: str = ev["run_id"]
    target: frozenset[str] = ev["target"]
    bucket["presses"]["names_typed"] += ev["typed_count"]
    bucket["asking"]["versions"] += 1
    last_event_by_run[run_id] = ev
    if write_min < dep_min:
        pre_dep_written_runs.add(run_id)
    else:
        _inc(bucket["unexpressible"], "list_after_departure")

    # Note children seen in more than one run across versions of this day.
    for cid in target:
        seen_runs_per_child_version[cid].add(run_id)
        if (
            cid not in double_run_children
            and cid not in mid_day_multi_counted
            and len(seen_runs_per_child_version[cid]) > 1
        ):
            mid_day_multi_counted.add(cid)
            _inc(bucket["unexpressible"], "child_in_two_runs_mid_day")

    # (1) Check the run the minute before she wrote.
    try:
        check_min = write_min - 1 if write_min > 0 else write_min
        service.at(_fmt_ts(date_str, check_min))
        before_day = runner.get_day(date_str)
        before_run, before_needs = _run_needs_map(before_day, run_id)
        _record_needs(
            bucket["asking"],
            before_needs,
            "before",
            "needs_before_by_code",
        )
        if before_run is not None and not any(code in ACTION_NEEDS for code in before_needs):
            bucket["asking"]["quiet_although_wrote"] += 1
    except Exception as exc:
        _record_exception(bucket, exc, "before_check")

    # (2) Apply presses at write_min to turn the service's list into hers.
    press_results_for_run: list[tuple[str, str | None]] = []
    child_press_results: dict[str, tuple[str, str | None]] = {}
    try:
        runner.advance_to(date_str, write_min)
        cur_day = runner.get_day(date_str)
        cur_runs_map = {r["run"]: r for r in cur_day["runs"]}
        cur_children_map = {c["child"]: c for c in cur_day["children"]}

        # New or moved run.
        if ev["run_kind"] in ("extra", "moved") and run_id not in run_set_applied:
            if ev["run_kind"] == "extra":
                ans = runner.send_press(
                    "run_set",
                    {
                        "run": run_id,
                        "kind": "extra_run",
                        "date": date_str,
                        "van": ev["van"],
                        "way": "home",
                        "leaves": _fmt_minute(dep_min),
                        "ends": None,
                    },
                    None,
                    minute=write_min,
                )
            else:
                old_r = cur_runs_map.get(run_id)
                was_run = (
                    {
                        "van": old_r["van"],
                        "way": old_r["way"],
                        "leaves": old_r["leaves"],
                        "ends": old_r["ends"],
                        "cancelled": old_r["cancelled"],
                    }
                    if old_r is not None
                    else None
                )
                ans = runner.send_press(
                    "run_set",
                    {
                        "run": run_id,
                        "kind": "time_today",
                        "date": date_str,
                        "van": ev["van"],
                        "way": "home",
                        "leaves": _fmt_minute(dep_min),
                        "ends": None,
                    },
                    was_run,
                    minute=write_min,
                )
            res_kind = str(ans.get("result", "unknown"))
            res_code = ans.get("code") or ans.get("reason")
            if res_kind == "done":
                run_set_applied.add(run_id)
            else:
                press_results_for_run.append((res_kind, str(res_code) if res_code else None))
            cur_day = runner.get_day(date_str)
            cur_runs_map = {r["run"]: r for r in cur_day["runs"]}
            cur_children_map = {c["child"]: c for c in cur_day["children"]}

        cur_run = cur_runs_map.get(run_id)
        cur_set: set[str] = (
            {e["child"] for e in cur_run["entries"]} if cur_run is not None else set()
        )

        # Create any child not yet registered in the service.
        new_cids = sorted(cid for cid in target if cid not in active_children)
        if new_cids:
            for cid in new_cids:
                ans = runner.send_press(
                    "child_new",
                    {
                        "child": cid,
                        "label": cid,
                        "tell": None,
                        "birth_year": None,
                        "preschool": False,
                    },
                    None,
                    minute=write_min,
                )
                if ans.get("result") == "done":
                    active_children.add(cid)
                else:
                    child_press_results[cid] = (
                        str(ans.get("result", "unknown")),
                        str(ans.get("code") or ans.get("reason") or ""),
                    )
            cur_day = runner.get_day(date_str)
            cur_runs_map = {r["run"]: r for r in cur_day["runs"]}
            cur_children_map = {c["child"]: c for c in cur_day["children"]}
            cur_run = cur_runs_map.get(run_id)
            cur_set = (
                {e["child"] for e in cur_run["entries"]} if cur_run is not None else set()
            )

        # Children to add to this run.
        to_add = sorted(target - cur_set)
        # If a child belongs to two final runs, keep it on its primary (earliest) final run.
        to_add_allowed = [
            cid
            for cid in to_add
            if not (cid in double_run_children and primary_final_run.get(cid) != run_id)
        ]

        # Bring back any target child currently marked absent.
        absent_returning = [
            cid
            for cid in to_add_allowed
            if cur_children_map.get(cid, {}).get("presence") == "absent"
        ]
        if absent_returning:
            for cid in absent_returning:
                c_snap = cur_children_map.get(cid)
                ans = runner.send_press(
                    "child_back",
                    {"child": cid, "date": date_str},
                    _child_was_presence(c_snap),
                    minute=write_min,
                )
                if ans.get("result") != "done":
                    child_press_results[cid] = (
                        str(ans.get("result", "unknown")),
                        str(ans.get("code") or ans.get("reason") or ""),
                    )
            cur_day = runner.get_day(date_str)
            cur_runs_map = {r["run"]: r for r in cur_day["runs"]}
            cur_children_map = {c["child"]: c for c in cur_day["children"]}
            cur_run = cur_runs_map.get(run_id)
            cur_set = (
                {e["child"] for e in cur_run["entries"]} if cur_run is not None else set()
            )
            to_add_allowed = [
                cid
                for cid in sorted(target - cur_set)
                if not (cid in double_run_children and primary_final_run.get(cid) != run_id)
            ]

        # Hang all remaining children to add on this run in one batched ride_set press.
        if to_add_allowed:
            was_list = [
                _child_was_ride(cid, cur_children_map.get(cid))
                for cid in to_add_allowed
            ]
            ans = runner.send_press(
                "ride_set",
                {
                    "children": to_add_allowed,
                    "way": "home",
                    "mode": "run",
                    "run": run_id,
                    "scope": "today",
                    "date": date_str,
                },
                was_list,
                minute=write_min,
            )
            if ans.get("result") != "done":
                res_k = str(ans.get("result", "unknown"))
                res_c = str(ans.get("code") or ans.get("reason") or "")
                press_results_for_run.append((res_k, res_c or None))
                for cid in to_add_allowed:
                    child_press_results[cid] = (res_k, res_c or None)

        # Children to remove from this run.
        to_remove = sorted(cur_set - target)
        if to_remove:
            moves_by_dest: dict[str, list[str]] = defaultdict(list)
            absences: list[str] = []
            for cid in to_remove:
                dest = primary_final_run.get(cid)
                if dest is not None and dest != run_id and dest in cur_runs_map:
                    moves_by_dest[dest].append(cid)
                elif dest is not None and dest != run_id:
                    # Destination is an extra run not yet written; mark absent for now.
                    absences.append(cid)
                else:
                    absences.append(cid)

            for dest_run in sorted(moves_by_dest.keys()):
                group = sorted(moves_by_dest[dest_run])
                was_list = [
                    _child_was_ride(cid, cur_children_map.get(cid))
                    for cid in group
                ]
                ans = runner.send_press(
                    "ride_set",
                    {
                        "children": group,
                        "way": "home",
                        "mode": "run",
                        "run": dest_run,
                        "scope": "today",
                        "date": date_str,
                    },
                    was_list,
                    minute=write_min,
                )
                if ans.get("result") != "done":
                    res_k = str(ans.get("result", "unknown"))
                    res_c = str(ans.get("code") or ans.get("reason") or "")
                    press_results_for_run.append((res_k, res_c or None))
                    for cid in group:
                        child_press_results[cid] = (res_k, res_c or None)

            for cid in absences:
                c_snap = cur_children_map.get(cid)
                ans = runner.send_press(
                    "child_absent",
                    {"child": cid, "date": date_str},
                    _child_was_presence(c_snap),
                    minute=write_min,
                )
                if ans.get("result") != "done":
                    res_k = str(ans.get("result", "unknown"))
                    res_c = str(ans.get("code") or ans.get("reason") or "")
                    press_results_for_run.append((res_k, res_c or None))
                    child_press_results[cid] = (res_k, res_c or None)
    except Exception as exc:
        _record_exception(bucket, exc, "apply_version")
        press_results_for_run.append(("exception", None))

    # (3) Check after presses: list match (4a) and needs (4c).
    try:
        after_press_day = runner.get_day(date_str)
        after_run, after_press_needs = _run_needs_map(after_press_day, run_id)
        _record_needs(
            bucket["asking"],
            after_press_needs,
            "after_presses",
            "needs_after_presses_by_code",
        )
        computed_set = (
            {e["child"] for e in after_run["entries"]} if after_run is not None else set()
        )
        missing = target - computed_set
        extra = computed_set - target
        if after_run is not None and not missing and not extra:
            bucket["lists"]["exact"] += 1
        else:
            bucket["lists"]["mismatch"] += 1
            bucket["lists"]["missing_children"] += len(missing)
            bucket["lists"]["extra_children"] += len(extra)
            cause = _classify_mismatch_cause(
                after_run_exists=after_run is not None,
                missing=missing,
                extra=extra,
                double_run_children=double_run_children,
                primary_final_run=primary_final_run,
                run_id=run_id,
                press_results_for_run=press_results_for_run,
                child_press_results=child_press_results,
            )
            _inc(bucket["lists"]["mismatch_by_cause"], cause)
    except Exception as exc:
        _record_exception(bucket, exc, "after_press_check")
        bucket["lists"]["mismatch"] += 1
        _inc(bucket["lists"]["mismatch_by_cause"], "exception")


def _replay_one_day(
    *,
    day_idx: int,
    day: DayKey,
    resolved_by_day: Mapping[str, Mapping[tuple[int, str], dict[str, Any]]],
    unexpr_for_day: Mapping[str, int],
    van_res_for_day: Mapping[str, int],
    baseline: str,
    used_third_van: bool,
    handing: str = "each",
) -> dict[str, Any]:
    date_str = _date_iso(day)
    wd = _weekday_code(day)
    bucket = _empty_day_bucket(date_str, wd)
    _add_counts(bucket["unexpressible"], unexpr_for_day)
    _add_counts(bucket["van_resolution"], van_res_for_day)

    day_runs = resolved_by_day.get(date_str, {})
    if not day_runs:
        return bucket

    try:
        (
            baseline_run_keys,
            baseline_child_home_key,
            baseline_issues,
            last_date,
            known_children,
            extra_unexpr,
        ) = _compute_baseline_for_day(date_str, wd, resolved_by_day, baseline)
        _add_counts(bucket["unexpressible"], extra_unexpr)

        earliest_date = min(resolved_by_day.keys())
        period_start = min(earliest_date, last_date) if last_date else earliest_date
        academy = _build_academy(
            period_start=period_start,
            target_wd=wd,
            run_keys=baseline_run_keys,
            child_home_key=baseline_child_home_key,
            known_children=known_children,
            has_baseline=bool(last_date),
            used_third_van=used_third_van,
        )
        init_dt_str = _fmt_ts(last_date, 12 * 60) if last_date else _fmt_ts(date_str, 8 * 60)
        service = Service(academy, init_dt_str)
        runner = _DayRunner(service, day_idx, date_str, bucket)

        # Seed what the driver already has from the nearest earlier same weekday.
        if last_date is not None and baseline_issues:
            for iss_date, run_id, minute, van_id, cids in baseline_issues:
                entries = [
                    {
                        "child": cid,
                        "run": run_id,
                        "stop": None,
                        "receive": {"kind": "not_known"},
                    }
                    for cid in sorted(cids)
                ]
                runner.send_press(
                    "list_given",
                    {
                        "date": iss_date,
                        "runs": [{"run": run_id, "van": van_id, "leaves": _fmt_minute(minute)}],
                        "entries": entries,
                        "without_text": True,
                    },
                    None,
                    minute=minute,
                    target_date=iss_date,
                    count_press=False,
                )

        # Snapshot next same weekday before replaying today (requirement 4e).
        next_date = (_day_date(day) + timedelta(days=7)).isoformat()
        service.at(_fmt_ts(next_date, 12 * 60))
        next_before_snap = runner.get_day(next_date)
        next_before_rides, next_before_runs = _snapshot_home_plan(next_before_snap)

        # Reset clock to start of day D.
        service.at(_fmt_ts(date_str, 8 * 60))
        runner.get_day(date_str)
    except Exception as exc:
        _record_exception(bucket, exc, "day_setup")
        return bucket

    run_mapping = _map_day_runs_to_service_ids(
        day_runs, baseline_run_keys, baseline_child_home_key
    )

    # Identify children appearing in more than one run's final list on this day.
    final_runs_by_child: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for rk in sorted(day_runs.keys()):
        rm = run_mapping[rk]
        for cid in sorted(day_runs[rk]["final"]):
            final_runs_by_child[cid].append((rm["minute"], rm["van"], rm["run_id"]))

    primary_final_run: dict[str, str] = {}
    double_run_children: set[str] = set()
    for cid, entries in final_runs_by_child.items():
        entries.sort()
        primary_final_run[cid] = entries[0][2]
        if len(entries) > 1:
            double_run_children.add(cid)
            _inc(bucket["unexpressible"], "child_in_two_runs")

    # Track mid-day multi-run appearances.
    seen_runs_per_child_version: dict[str, set[str]] = defaultdict(set)
    mid_day_multi_counted: set[str] = set()

    # Build chronological version event stream for day D.
    events: list[dict[str, Any]] = []
    for rk in sorted(day_runs.keys()):
        rinfo = day_runs[rk]
        rm = run_mapping[rk]
        versions = rinfo["versions"]
        for v_i, ver in enumerate(versions):
            events.append(
                {
                    "write_min": ver["write_min"],
                    "dep_min": rm["minute"],
                    "van": rm["van"],
                    "v_idx": v_i,
                    "is_last": v_i == len(versions) - 1,
                    "rk": rk,
                    "run_id": rm["run_id"],
                    "run_kind": rm["kind"],
                    "orig_minute": rm["orig_minute"],
                    "target": ver["cids"],
                    "typed_count": ver["typed_count"],
                }
            )
    events.sort(key=lambda e: (e["write_min"], e["dep_min"], e["van"], e["v_idx"]))

    # Track active known children inside the service.
    active_children: set[str] = set(known_children)
    run_set_applied: set[str] = set()
    last_event_by_run: dict[str, dict[str, Any]] = {}
    pre_dep_written_runs: set[str] = set()
    left_while_asking_runs: set[str] = set()
    wave_end_by_run: dict[str, int] = {}

    if handing == "each":
        for ev in events:
            write_min: int = ev["write_min"]
            dep_min: int = ev["dep_min"]
            run_id: str = ev["run_id"]
            target: frozenset[str] = ev["target"]
            _apply_one_version(
                ev=ev,
                service=service,
                runner=runner,
                date_str=date_str,
                bucket=bucket,
                active_children=active_children,
                run_set_applied=run_set_applied,
                double_run_children=double_run_children,
                primary_final_run=primary_final_run,
                seen_runs_per_child_version=seen_runs_per_child_version,
                mid_day_multi_counted=mid_day_multi_counted,
                last_event_by_run=last_event_by_run,
                pre_dep_written_runs=pre_dep_written_runs,
            )

            # (4) Hand over with her entries, mark given, and inside 20 min driver_knows.
            try:
                issue_id = runner._next_issue_id()
                sorted_cids = sorted(target)
                entries = [
                    {
                        "child": cid,
                        "run": run_id,
                        "stop": None,
                        "receive": {"kind": "not_known"},
                    }
                    for cid in sorted_cids
                ]
                # Neutral text only (never raw chat text or child names).
                neutral_text = f"{run_id} {_fmt_minute(dep_min)} " + (
                    ",".join(sorted_cids) if sorted_cids else "empty"
                )
                neutral_text = neutral_text[:4000]
                handed_ans = runner.send_press(
                    "list_handed",
                    {
                        "issue": issue_id,
                        "date": date_str,
                        "runs": [{"run": run_id, "van": ev["van"], "leaves": _fmt_minute(dep_min)}],
                        "entries": entries,
                        "text": neutral_text,
                    },
                    None,
                    minute=write_min,
                )
                if handed_ans.get("result") == "done":
                    runner.send_press(
                        "list_given",
                        {"issues": [issue_id]},
                        None,
                        minute=write_min,
                    )
                    if dep_min - 20 <= write_min < dep_min:
                        runner.send_press(
                            "driver_knows",
                            {"issue": issue_id, "run": run_id, "how": "he_answered"},
                            None,
                            minute=write_min,
                        )

                after_hand_day = runner.get_day(date_str)
                for r in after_hand_day["runs"]:
                    rid = r["run"]
                    if rid in left_while_asking_runs:
                        continue
                    if r["phase"] in ("gone", "over") and any(
                        code in ACTION_NEEDS for code in r.get("needs", [])
                    ):
                        if rid in pre_dep_written_runs or r.get("missed"):
                            left_while_asking_runs.add(rid)
                _, after_hand_needs = _run_needs_map(after_hand_day, run_id)
                _record_needs(
                    bucket["asking"],
                    after_hand_needs,
                    "after_handover",
                    "needs_after_handover_by_code",
                )
            except Exception as exc:
                _record_exception(bucket, exc, "hand_over")
    else:
        open_issues: list[str] = []
        for wave in _group_into_waves(events, window_min=10):
            for ev in wave:
                _apply_one_version(
                    ev=ev,
                    service=service,
                    runner=runner,
                    date_str=date_str,
                    bucket=bucket,
                    active_children=active_children,
                    run_set_applied=run_set_applied,
                    double_run_children=double_run_children,
                    primary_final_run=primary_final_run,
                    seen_runs_per_child_version=seen_runs_per_child_version,
                    mid_day_multi_counted=mid_day_multi_counted,
                    last_event_by_run=last_event_by_run,
                    pre_dep_written_runs=pre_dep_written_runs,
                )

            wave_time = max(ev["write_min"] for ev in wave)
            for ev in wave:
                wave_end_by_run[ev["run_id"]] = wave_time

            # (4) One list_handed for every run that asks, one list_given for all open,
            # and driver_knows once for each van that asks.
            try:
                runner.advance_to(date_str, wave_time)
                wave_day = runner.get_day(date_str)

                # Runs that already left while still asking before this wave handed them over.
                for r in wave_day["runs"]:
                    rid = r["run"]
                    if rid in left_while_asking_runs:
                        continue
                    if r["phase"] in ("gone", "over") and any(
                        code in ACTION_NEEDS for code in r.get("needs", [])
                    ):
                        if rid in pre_dep_written_runs or r.get("missed"):
                            left_while_asking_runs.add(rid)

                runs_to_hand = [r for r in wave_day["runs"] if "give" in r.get("needs", [])]
                wave_issue_id: str | None = None
                wave_issue_runs: set[str] = set()
                if runs_to_hand:
                    issue_id = runner._next_issue_id()
                    runs_meta = [
                        {"run": r["run"], "van": r["van"], "leaves": r["leaves"]}
                        for r in runs_to_hand
                    ]
                    entries = []
                    for r in runs_to_hand:
                        entries.extend(_run_entries_for_issue(r))
                    neutral_text = " ".join(
                        f"{r['run']}:{r['leaves']}" for r in runs_to_hand
                    )[:4000]
                    handed_ans = runner.send_press(
                        "list_handed",
                        {
                            "issue": issue_id,
                            "date": date_str,
                            "runs": runs_meta,
                            "entries": entries,
                            "text": neutral_text,
                        },
                        None,
                        minute=wave_time,
                    )
                    if handed_ans.get("result") == "done":
                        open_issues.append(issue_id)
                        wave_issue_id = issue_id
                        wave_issue_runs = {r["run"] for r in runs_to_hand}

                if open_issues:
                    given_ans = runner.send_press(
                        "list_given",
                        {"issues": list(open_issues)},
                        None,
                        minute=wave_time,
                    )
                    if given_ans.get("result") == "done":
                        open_issues.clear()

                after_given_day = runner.get_day(date_str)
                ask_runs_by_van: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for r in after_given_day["runs"]:
                    if "ask_driver" in r.get("needs", []):
                        ask_runs_by_van[r["van"]].append(r)

                for van_id in sorted(ask_runs_by_van.keys()):
                    v_runs = ask_runs_by_van[van_id]
                    rep_with_wave = next(
                        (
                            r
                            for r in v_runs
                            if wave_issue_id is not None and r["run"] in wave_issue_runs
                        ),
                        None,
                    )
                    if rep_with_wave is not None:
                        runner.send_press(
                            "driver_knows",
                            {
                                "issue": wave_issue_id,
                                "run": rep_with_wave["run"],
                                "how": "he_answered",
                            },
                            None,
                            minute=wave_time,
                        )
                    else:
                        rep_with_told = next(
                            (
                                r
                                for r in v_runs
                                if isinstance(r.get("told"), dict) and r["told"].get("issue")
                            ),
                            None,
                        )
                        if rep_with_told is not None:
                            runner.send_press(
                                "driver_knows",
                                {
                                    "issue": rep_with_told["told"]["issue"],
                                    "run": rep_with_told["run"],
                                    "how": "he_answered",
                                },
                                None,
                                minute=wave_time,
                            )
                        else:
                            call_runs = [
                                {"run": r["run"], "van": r["van"], "leaves": r["leaves"]}
                                for r in v_runs
                            ]
                            call_entries = []
                            for r in v_runs:
                                call_entries.extend(_run_entries_for_issue(r))
                            runner.send_press(
                                "driver_knows",
                                {
                                    "date": date_str,
                                    "runs": call_runs,
                                    "entries": call_entries,
                                    "how": "he_answered",
                                },
                                None,
                                minute=wave_time,
                            )

                after_hand_day = runner.get_day(date_str)
                for ev in wave:
                    _, after_hand_needs = _run_needs_map(after_hand_day, ev["run_id"])
                    _record_needs(
                        bucket["asking"],
                        after_hand_needs,
                        "after_handover",
                        "needs_after_handover_by_code",
                    )
            except Exception as exc:
                _record_exception(bucket, exc, "hand_over")

    # (5) Check runs that still asked after she wrote no more, until departure.
    try:
        for run_id in sorted(last_event_by_run.keys()):
            ev = last_event_by_run[run_id]
            t_last: int = ev["write_min"]
            if handing == "waves":
                t_last = max(t_last, wave_end_by_run.get(run_id, t_last))
            dep_min: int = ev["dep_min"]
            if t_last >= dep_min:
                continue
            check_points = sorted(
                {
                    m
                    for m in (t_last + 1, dep_min - 20, dep_min - 10, dep_min - 1)
                    if t_last < m < dep_min
                }
            )
            if not check_points:
                check_points = [t_last]
            still_codes: set[str] = set()
            for cm in check_points:
                sec = 59 if cm == dep_min - 1 or cm == t_last else 0
                runner.advance_to(date_str, cm, sec)
                snap = runner.get_day(date_str)
                _, needs = _run_needs_map(snap, run_id)
                action_hits = [code for code in needs if code in ACTION_NEEDS]
                for code in action_hits:
                    still_codes.add(code)
                if cm == check_points[-1] and action_hits:
                    left_while_asking_runs.add(run_id)
            if still_codes:
                bucket["asking"]["still_asked_until_departure"] += 1
                for code in sorted(still_codes):
                    _inc(bucket["asking"]["still_asked_by_code"], code)
        bucket["asking"]["left_while_asking"] = len(left_while_asking_runs)
    except Exception as exc:
        _record_exception(bucket, exc, "until_departure_check")

    # (6) Check the next same weekday right after (requirement 4e).
    try:
        next_date = (_day_date(day) + timedelta(days=7)).isoformat()
        service.at(_fmt_ts(next_date, 12 * 60))
        next_after_snap = runner.get_day(next_date)
        next_after_rides, next_after_runs = _snapshot_home_plan(next_after_snap)

        rides_changed = 0
        new_children_on_runs = 0
        for cid, prev_ride in next_before_rides.items():
            if next_after_rides.get(cid) != prev_ride:
                rides_changed += 1
        for cid, after_ride in next_after_rides.items():
            if cid not in next_before_rides and after_ride != ("none", None):
                new_children_on_runs += 1
                rides_changed += 1

        runs_changed = 0
        all_run_ids = set(next_before_runs.keys()) | set(next_after_runs.keys())
        for rid in all_run_ids:
            if next_before_runs.get(rid) != next_after_runs.get(rid):
                runs_changed += 1

        bucket["next_same_weekday"]["rides_changed"] = rides_changed
        bucket["next_same_weekday"]["runs_changed"] = runs_changed
        bucket["next_same_weekday"]["new_children_on_runs"] = new_children_on_runs
    except Exception as exc:
        _record_exception(bucket, exc, "next_week_check")

    return bucket


def _classify_mismatch_cause(
    *,
    after_run_exists: bool,
    missing: set[str],
    extra: set[str],
    double_run_children: set[str],
    primary_final_run: Mapping[str, str],
    run_id: str,
    press_results_for_run: list[tuple[str, str | None]],
    child_press_results: Mapping[str, tuple[str, str | None]],
) -> str:
    if any(r == "exception" for r, _ in press_results_for_run):
        return "exception"
    if not after_run_exists:
        for res, code in press_results_for_run:
            if res != "done":
                return f"press_{res}:{code}" if code else f"press_{res}"
        return "run_missing_in_service"
    for cid in missing:
        if cid in double_run_children and primary_final_run.get(cid) != run_id:
            return "child_in_two_runs"
    for cid in missing | extra:
        if cid in child_press_results:
            res, code = child_press_results[cid]
            return f"press_{res}:{code}" if code else f"press_{res}"
    for res, code in press_results_for_run:
        if res != "done":
            return f"press_{res}:{code}" if code else f"press_{res}"
    if missing:
        return "missing_child_unexpected"
    if extra:
        return "extra_child_unexpected"
    return "unknown"


def replay(
    runs: RunsMap,
    days: Iterable[DayKey],
    baseline: str = "last",
    handing: str = "each",
) -> dict[str, Any]:
    """Replay the given days forward through the invented Studio v1 service.

    Returns counts only — never a child name, chat text, or hash of one.
    """
    if baseline not in ("last", "often"):
        raise ValueError("invalid baseline")
    if handing not in ("each", "waves"):
        raise ValueError("invalid handing")

    resolved_by_day, unexpr_by_day, van_res_by_day, used_third_van, _ = _neutral_runs(runs)

    # Sort and deduplicate requested days chronologically.
    unique_days: dict[str, DayKey] = {}
    for d in days:
        unique_days[_date_iso(d)] = d
    ordered_days = [unique_days[k] for k in sorted(unique_days.keys())]

    day_results: list[dict[str, Any]] = []
    total = _empty_total_bucket()

    for idx, day in enumerate(ordered_days, start=1):
        date_str = _date_iso(day)
        try:
            day_res = _replay_one_day(
                day_idx=idx,
                day=day,
                resolved_by_day=resolved_by_day,
                unexpr_for_day=unexpr_by_day.get(date_str, {}),
                van_res_for_day=van_res_by_day.get(date_str, {}),
                baseline=baseline,
                used_third_van=used_third_van,
                handing=handing,
            )
        except Exception as exc:
            day_res = _empty_day_bucket(date_str, _weekday_code(day))
            _record_exception(day_res, exc, "replay_day")
        day_results.append(day_res)
        _merge_day_into_total(total, day_res)

    return {
        "baseline": baseline,
        "day_count": len(day_results),
        "days": day_results,
        "total": total,
    }


def _demo_runs() -> tuple[dict[RunKey, list[VersionEntry]], list[DayKey]]:
    """Build invented runs exercising every replay path and contract edge case."""
    m1 = (2027, 1, 4, "월")
    m2 = (2027, 1, 11, "월")
    m3 = (2027, 1, 18, "월")
    m4 = (2027, 1, 25, "월")
    t1 = (2027, 1, 5, "화")

    runs: dict[RunKey, list[VersionEntry]] = {
        # Week 1 Monday (baseline seed)
        (m1, 900, "1"): [(840, "list", {"가온", "누리", "다솔"})],
        (m1, 960, "2"): [(900, "list", {"라온", "보람"})],
        # Week 2 Monday (baseline seed: 가온 absent, 누리 moved to 960)
        (m2, 900, "1"): [(840, "list", {"다솔"})],
        (m2, 960, "2"): [(900, "list", {"라온", "보람", "누리"})],
        # Week 3 Monday (exercises absence, back, batched move, new child,
        # unknown van resolved, late driver_knows, quiet write, after departure)
        (m3, 900, None): [
            # Unknown van resolves to v1 from earlier Mondays at 900.
            (840, "list", {"다솔", "가온", "새봄"}),
            # Written after departure (905 >= 900) — inside gone window.
            (905, "list", {"다솔", "가온", "새봄"}),
        ],
        (m3, 960, "2"): [
            # Unchanged vs week 2 initially (quiet although wrote).
            (900, "list", {"라온", "보람", "누리"}),
            # Late edit inside 20 min before departure (950 is 10 min before 960).
            (950, "list", {"라온", "누리", "하늘"}),
        ],
        # Week 4 Monday (exercises moved run, extra run, double run, unknown van -> v3, over)
        (m4, 910, "1"): [
            # Moved from 900 (v1) to 910 (v1).
            (840, "list", {"다솔", "가온", "새봄"}),
        ],
        (m4, 960, "2"): [
            # Double run: 가온 is also on 910.
            (900, "list", {"라온", "보람", "누리", "가온"}),
            # Written well after departure (985 >= 960 + 20) -> over / run_over.
            (985, "list", {"라온", "보람", "누리", "가온", "하늘"}),
        ],
        (m4, 1020, None): [
            # Extra run with unknown van at unseen minute -> third van v3.
            (960, "list", {"바다"}),
        ],
        # Tuesday (no earlier Tuesday baseline at all)
        (t1, 930, "1"): [
            (870, "list", {"별이"}),
        ],
    }
    return runs, [m3, m4, t1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay invented van home lists through the Studio v1 fake service."
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run replay on built-in invented runs and print counts only.",
    )
    parser.add_argument(
        "--baseline",
        choices=("last", "often"),
        default=None,
        help="Baseline mode to run with --demo (default: both).",
    )
    parser.add_argument(
        "--handing",
        choices=("each", "waves"),
        default=None,
        help="Handing mode to run with --demo (default: both).",
    )
    args = parser.parse_args(argv)
    if not args.demo:
        parser.error("use --demo to run on invented runs")

    runs, days = _demo_runs()
    modes = (args.baseline,) if args.baseline else ("last", "often")
    if args.handing:
        out: dict[str, Any] = {
            mode: replay(runs, days, mode, handing=args.handing) for mode in modes
        }
    else:
        out = {
            mode: {
                h: replay(runs, days, mode, handing=h) for h in ("each", "waves")
            }
            for mode in modes
        }
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
