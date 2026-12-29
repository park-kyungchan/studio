"""Randomized four-Monday sequences checked against the design 4.4 oracle.

Imports `Tracker`, `oracle_needs`, `_reckon_known_usual`, and `POINT4_LINES`
from `tests.test_table` and plays random sequences over four Mondays of one
period (two runs, two vans, three or four children) on BOTH services: the
invented service (`studio.fake.service.Service`) and the real service on
PostgreSQL (`studio.service.StoreService`).

Run with:
    WEEKS_SEED=20270201 WEEKS_SEQUENCES=60 WEEKS_REAL_SEQUENCES=15 python3 -m unittest tests.test_weeks_at_random -v
"""

from __future__ import annotations

import copy
import os
import random
import shutil
import tempfile
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from studio import db
from studio.fake.service import Service as FakeService
from studio.service import StoreService
from studio.rules import SHUT_ACTIONS
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster
from tests.test_table import (
    DEVICE,
    EXCLUDED_NEEDS,
    KST,
    PERIOD,
    POINT4_LINES,
    POINT10_LINES,
    POINT14_LINES,
    TODAY,
    WEEKDAY,
    Entry,
    RunList,
    ToldIssue,
    Tracker,
    _at_min,
    _at_or_before,
    _iso,
    _reckon_known_usual,
    _recv_key,
    _same_run_list,
    _ts,
    oracle_needs,
)

MONDAYS_FOUR: tuple[str, ...] = (
    "2027-02-01",
    "2027-02-08",
    "2027-02-15",
    "2027-02-22",
)

MONDAYS_SIX: tuple[str, ...] = (
    "2027-02-01",
    "2027-02-08",
    "2027-02-15",
    "2027-02-22",
    "2027-03-01",
    "2027-03-08",
)


def _period_changes_enabled() -> bool:
    raw = os.environ.get("WEEKS_PERIOD_CHANGES", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _day_closed_enabled() -> bool:
    raw = os.environ.get("WEEKS_DAY_CLOSED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


MONDAYS: tuple[str, ...] = MONDAYS_FOUR

RUN_IDS: tuple[str, ...] = ("r1", "r2")
VANS: tuple[str, ...] = ("va", "vb")
STOPS: tuple[str, ...] = ("st1", "st2", "st3")
LEAVE_CHOICES: tuple[tuple[str, str], ...] = (
    ("15:30", "15:50"),
    ("15:40", "16:00"),
    ("15:50", "16:10"),
    ("16:05", "16:25"),
    ("16:30", "16:50"),
    ("16:50", "17:10"),
    ("17:10", "17:30"),
)

BASE_PRESS_KINDS: tuple[str, ...] = (
    "child_absent",
    "child_back",
    "came",
    "ride_today_other_run",
    "ride_today_self",
    "ride_today_fetched",
    "ride_from_date_other_run",
    "ride_from_date_self",
    "ride_from_date_fetched",
    "stop_today",
    "stop_from_date",
    "receiver_today",
    "receiver_from_date",
    "run_time_today",
    "run_time_usual",
    "run_van_today",
    "run_van_usual",
    "run_cancelled",
    "list_handed",
    "list_given_sent",
    "list_given_without_text",
    "list_withdrawn",
    "driver_knows_issue",
    "driver_knows_no_text",
    "undo",
)

PERIOD_PRESS_KINDS: tuple[str, ...] = (
    "period_close",
    "period_open_copy",
    "period_open_no_copy",
    "period_again",
    "run_set_usual_period",
    "ride_period_equal",
    "ride_period_other",
    "ride_period_empty_run",
    "run_extra_today",
)

DAY_CLOSED_PRESS_KINDS: tuple[str, ...] = (
    "day_close",
    "day_open",
    "undo_day_closed",
)

PRESS_KINDS: tuple[str, ...] = BASE_PRESS_KINDS + PERIOD_PRESS_KINDS + DAY_CLOSED_PRESS_KINDS


def _active_mondays(period_changes: bool) -> tuple[str, ...]:
    return MONDAYS_SIX if period_changes else MONDAYS_FOUR


def _active_press_kinds(period_changes: bool, day_closed: bool = False) -> tuple[str, ...]:
    kinds = (BASE_PRESS_KINDS + PERIOD_PRESS_KINDS) if period_changes else BASE_PRESS_KINDS
    return (kinds + DAY_CLOSED_PRESS_KINDS) if day_closed else kinds


def _same_period(p_a: str | None, p_b: str | None) -> bool:
    """Point 10: a day in no period counts as 'another period' than any."""
    return p_a is not None and p_b is not None and p_a == p_b


def _make_weeks_academy(
    num_children: int,
    *,
    closed_days: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Invented academy with two home runs, two vans, and 3 or 4 children."""
    assert num_children in (3, 4)
    child_specs = [
        ("k1", "민수", 2018, "r1", "st1", "g1a", "민수 어머니", "mother", "010-0000-0101", "g1b", "민수 이모", "aunt", "010-0000-0102"),
        ("k2", "지우", 2019, "r1", "st2", "g2a", "지우 할머니", "grandmother", "010-0000-0201", "g2b", "지우 아버지", "father", "010-0000-0202"),
        ("k3", "서연", 2018, "r2", "st3", "g3a", "서연 어머니", "mother", "010-0000-0301", "g3b", "서연 할아버지", "grandfather", "010-0000-0302"),
        ("k4", "도윤", 2019, "r2", "st1", "g4a", "도윤 아버지", "father", "010-0000-0401", "g4b", "도윤 어머니", "mother", "010-0000-0402"),
    ][:num_children]

    children = []
    guardians = []
    links = []
    enrolments = []
    usual_rides = []
    for idx, (cid, lbl, byear, run_id, stop_id, ga, gal, gar, gap, gb, gbl, gbr, gbp) in enumerate(child_specs, 1):
        children.append({
            "child": cid, "label": lbl, "tell": None,
            "birth_year": byear, "preschool": False, "provisional": False,
        })
        guardians.append({"person": ga, "label": gal, "phone": gap})
        guardians.append({"person": gb, "label": gbl, "phone": gbp})
        links.append({"child": cid, "person": ga, "relation": gar, "is_contact": True, "may_call": True})
        links.append({"child": cid, "person": gb, "relation": gbr, "is_contact": False, "may_call": True})
        enrolments.append({
            "enrolment": f"e{idx}", "child": cid,
            "subject": "music" if idx % 2 else "art",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        })
        usual_rides.append({
            "period": PERIOD, "child": cid, "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": run_id, "stop": stop_id,
            "receive": {"kind": "call", "who": {"id": ga, "label": gal, "relation": gar}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        })

    return {
        "contract": 2,
        "persons": [{"person": "acc_h", "label": "원장", "role": "head"}],
        "devices": [
            {"device": DEVICE, "kind": "phone", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"},
        ],
        "periods": [
            {
                "period": PERIOD, "title": "term",
                "spans": [{"from": "2027-01-01", "to": None}],
                "active": True, "copied_from": None,
            }
        ],
        "closed_days": copy.deepcopy(closed_days) if closed_days is not None else [],
        "vehicles": [
            {"van": "va", "number": "01가 1001", "seats": 4},
            {"van": "vb", "number": "01가 1002", "seats": 4},
        ],
        "places": [
            {"place": "st1", "label": "솔밭초 정문"},
            {"place": "st2", "label": "나무아파트 앞"},
            {"place": "st3", "label": "언덕공원 입구"},
        ],
        "guardians": guardians,
        "children": children,
        "child_guardians": links,
        "enrolments": enrolments,
        "short_names": [],
        "runs": [
            {"period": PERIOD, "weekday": WEEKDAY, "run": "r1", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-01-01", "to": None},
            {"period": PERIOD, "weekday": WEEKDAY, "run": "r2", "van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "from": "2027-01-01", "to": None},
        ],
        "weekday_states": [{"weekday": WEEKDAY, "in": "usual", "home": "usual"}],
        "usual_rides": usual_rides,
    }


def _recv_out(rk: tuple[str, str | None]) -> dict[str, Any]:
    if rk[0] == "call":
        return {"kind": "call", "who": rk[1]}
    return {"kind": rk[0]}


def _has_from_service(raw_has: dict[str, Any] | None) -> tuple[str, str, str, frozenset[Entry]] | None:
    if raw_has is None:
        return None
    ents: list[Entry] = []
    for e in raw_has["entries"]:
        stop = e["stop"]["id"] if isinstance(e.get("stop"), dict) else e.get("stop")
        ents.append((e["child"], stop, _recv_key(e["receive"]), e.get("at")))
    return (raw_has["from_date"], raw_has["van"], raw_has["leaves"], frozenset(ents))


def _has_summary(h: tuple[str, str, str, frozenset[Entry]] | None) -> Any:
    if h is None:
        return None
    from_date, van, leaves, entries = h
    return {
        "from_date": from_date,
        "van": van,
        "leaves": leaves,
        "entries": sorted(
            (cid, stop, rk[0], rk[1], at) for (cid, stop, rk, at) in entries
        ),
    }


class _PgEnv:
    """Shared throwaway PostgreSQL 17 cluster for real-service tests in this module."""

    def __init__(self) -> None:
        self.cluster = Cluster()
        self.admin_dsn = self.cluster.start()
        apply_migration(self.admin_dsn)
        self.svc_dsn = service_dsn_from_admin(self.admin_dsn)
        self.tmp = Path(tempfile.mkdtemp(prefix="weeks-pg-"))
        self.mnu = self.tmp / "must_not_undo.jsonl"

    def make_service(
        self,
        academy: dict[str, Any],
        start_time: str,
        *,
        skip_validate: bool = False,
    ) -> tuple[StoreService, Callable[[str], None], Callable[[], None]]:
        from studio.app_host import host_list_begin

        if self.mnu.exists():
            self.mnu.unlink()
        host_list_begin(self.mnu)
        load_academy(self.admin_dsn, academy, clear=True)
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.person(id) VALUES ('__pc_fixture__') ON CONFLICT (id) DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'head') ON CONFLICT DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'keeper') ON CONFLICT DO NOTHING")
            conn.execute(f"UPDATE app.device SET person_id = '__pc_fixture__' WHERE id = '{DEVICE}'")
        self.cluster.set_clock(start_time)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        svc = StoreService(self.svc_dsn, must_not_undo_path=self.mnu, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
        if skip_validate:
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
        return svc, self.cluster.set_clock, svc.close

    def stop(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.cluster.stop()


_PG_ENV: _PgEnv | None = None


def _get_pg_env() -> _PgEnv:
    global _PG_ENV
    if _PG_ENV is None:
        _PG_ENV = _PgEnv()
    return _PG_ENV


def tearDownModule() -> None:
    global _PG_ENV
    if _PG_ENV is not None:
        _PG_ENV.stop()
        _PG_ENV = None


def _make_tracker(
    academy: dict[str, Any],
    *,
    service_kind: str = "fake",
    start_date: str = MONDAYS[0],
    skip_validate: bool = False,
) -> tuple[WeekTracker, Callable[[], None]]:
    """Build a WeekTracker backed by 'fake', 'real', or 'none' (pure oracle)."""
    t0 = f"{start_date}T09:00:00+09:00"
    if service_kind == "none":
        tr = WeekTracker(academy, start_date=start_date, no_service=True)
        return tr, lambda: None
    if service_kind == "fake":
        svc = FakeService(copy.deepcopy(academy), t0, open_all_actions=True)
        if skip_validate:
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
        tr = WeekTracker(academy, start_date=start_date, svc=svc, set_clock=svc.at)
        return tr, lambda: None
    if service_kind == "real":
        svc, set_clock, close = _get_pg_env().make_service(
            copy.deepcopy(academy), t0, skip_validate=skip_validate
        )
        tr = WeekTracker(academy, start_date=start_date, svc=svc, set_clock=set_clock)
        return tr, close
    raise ValueError(f"unknown service_kind: {service_kind}")


class WeekTracker(Tracker):
    """Subclass of test_table.Tracker supporting multiple Mondays and both services."""

    def __init__(
        self,
        academy: dict[str, Any],
        start_date: str = MONDAYS[0],
        *,
        svc: Any = None,
        set_clock: Callable[[str], None] | None = None,
        no_service: bool = False,
    ) -> None:
        self.base_academy = copy.deepcopy(academy)
        self.active_date = start_date
        t0 = f"{start_date}T09:00:00+09:00"
        if no_service:
            self.svc = None
            self._set_clock: Callable[[str], None] | None = None
        elif svc is not None:
            self.svc = svc
            self._set_clock = set_clock
        else:
            fake = FakeService(copy.deepcopy(academy), t0, open_all_actions=True)
            self.svc = fake
            self._set_clock = fake.at
        self.now_dt = _ts(t0)
        self._pseq = 0
        self._iseq = 0
        self._log_seq = 0
        self.day_ver = 0
        self.issues = {}
        self.press_log = []
        self.press_seq = {}
        self.press_by_id = {}
        self.undone = set()
        self.day_is_closed = False
        self.last_own_press_id: str | None = None
        self.accepted_presses: list[str] = []

    def set_time(self, time_str: str) -> None:
        self.now_dt = _ts(time_str)
        if self._set_clock is not None:
            self._set_clock(time_str)

    def set_date(self, date_str: str, time_str: str | None = None) -> None:
        self.active_date = date_str
        if time_str is not None:
            self.set_time(time_str)

    def apply_press(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        pressed_at: str | None = None,
    ) -> str:
        """Record a press directly into the oracle without calling any service."""
        pid = press_id or self.next_press_id()
        t_str = pressed_at or _iso(self.now_dt)
        self._record(pid, action, inp, was, _ts(t_str))
        return pid

    def send(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        pressed_at: str | None = None,
    ) -> dict[str, Any]:
        if self.svc is None:
            pid = self.apply_press(action, inp, was=was, press_id=press_id, pressed_at=pressed_at)
            return {"result": "done", "press": pid}
        pid = press_id or self.next_press_id()
        t_str = pressed_at or _iso(self.now_dt)
        t_dt = _ts(t_str)
        body = {
            "press": pid,
            "action": action,
            "input": inp,
            "saw": {"gen": 1, "day": self.day_ver},
            "was": was,
            "proposal": None,
            "line": True,
            "pressed_at": t_str,
            "clock_off": 0,
        }
        st, ans = self.svc.request(DEVICE, "POST", "/api/press", body, role="head")
        if st != 200:
            raise AssertionError(f"HTTP {st} for {action}: {ans}")
        if ans.get("result") == "done":
            if "day" in ans:
                self.day_ver = ans["day"]
            self._record(pid, action, inp, was, t_dt)
        return ans

    def _undone_by(self, at_dt: datetime | None, at_seq: int | None = None) -> set[str]:
        return {
            inp["press"]
            for pid, act, inp, _was, p_dt in self.press_log
            if act == "undo" and _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq)
        }

    def _periods_at(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        periods: dict[str, list[dict[str, Any]]] = {
            p["period"]: [{"from": s["from"], "to": s["to"]} for s in p["spans"]]
            for p in self.base_academy["periods"]
        }
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "period_open":
                periods[inp["period"]] = [{"from": inp["from"], "to": inp["to"]}]
            elif action == "period_close":
                spans = periods.get(inp["period"], [])
                to_date = inp["to"]
                for s in reversed(spans):
                    if s["from"] <= to_date and (s["to"] is None or to_date <= s["to"]):
                        s["to"] = to_date
                        break
            elif action == "period_again":
                spans = periods.setdefault(inp["period"], [])
                spans.append({"from": inp["from"], "to": inp["to"]})
                spans.sort(key=lambda s: s["from"])
        return periods

    def _period_of(
        self,
        date_str: str,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> str | None:
        periods = self._periods_at(at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)
        for pid, spans in periods.items():
            for s in spans:
                if _in_span(date_str, s["from"], s["to"]):
                    return pid
        return None

    def _is_closed_day(
        self,
        target_date: str,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> bool:
        return (
            self._closed_state_at(target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)
            == "closed"
        )

    def _run_spans_by_period_at(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> dict[tuple[str, str], list[dict[str, Any]]]:
        run_spans: dict[tuple[str, str], list[dict[str, Any]]] = {
            (r["period"], r["run"]): [{"from": r["from"], "to": r["to"], "van": r["van"], "leaves": r["leaves"], "ends": r["ends"]}]
            for r in self.base_academy["runs"]
        }
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "period_open" and inp.get("copy_runs_from"):
                src = inp["copy_runs_from"]
                new_pid = inp["period"]
                for (p, rid), spans in list(run_spans.items()):
                    if p == src and spans:
                        latest = max(spans, key=lambda s: s["from"])
                        run_spans[(new_pid, rid)] = [{
                            "from": inp["from"], "to": None,
                            "van": latest["van"], "leaves": latest["leaves"], "ends": latest["ends"],
                        }]
            elif action == "run_set" and inp["kind"] == "usual":
                key = (inp["period"], inp["run"])
                def _mk_run(_cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    return {"van": _i["van"], "leaves": _i["leaves"], "ends": _i["ends"] or "16:30"}
                run_spans[key] = _split_span_list(run_spans.get(key, []), inp["date"], _mk_run)
        return run_spans

    def _last_run_meta_before(self, rid: str, *, at_dt: datetime | None, target_date: str) -> tuple[str, str]:
        """Return last known (way, ends) for `rid` from base academy or run_set presses."""
        way = "home"
        ends = "16:10"
        for r in self.base_academy["runs"]:
            if r["run"] == rid:
                way = r["way"]
                ends = r["ends"]
        undone = self._undone_by(at_dt)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "run_set" and inp["run"] == rid and inp.get("date", "") <= target_date:
                way = inp.get("way", way)
                if inp.get("ends"):
                    ends = inp["ends"]
        return (way, ends)

    def _default_ends_for(self, leaves: str, *, target_date: str) -> str:
        """Rule 19a: every usual run here lasts 20 minutes, so the end follows from the departure he knows."""
        return (_at_min(target_date, leaves) + timedelta(minutes=20)).strftime("%H:%M")

    def compute_runs(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, tuple[str, str, str, bool]]:
        if (not usual_only) and self._is_closed_day(target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt):
            return {}
        cur_period = self._period_of(target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)
        run_spans = self._run_spans_by_period_at(at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)
        runs: dict[str, tuple[str, str, str, bool]] = {}
        if cur_period is not None:
            for (p, rid), spans in run_spans.items():
                if p != cur_period:
                    continue
                s = _pick_span(spans, target_date)
                if s is not None:
                    runs[rid] = (s["van"], s["leaves"], s["ends"] or "16:30", False)
        if not usual_only:
            undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
            for pid, action, inp, _was, p_dt in self.press_log:
                if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                    continue
                if pid in undone or action == "undo":
                    continue
                if action == "run_set" and inp["kind"] != "usual" and inp["date"] == target_date:
                    runs[inp["run"]] = (inp["van"], inp["leaves"], inp["ends"] or "16:30", inp["kind"] == "cancelled")
        return runs

    def _usual_ride_spans_by_period(
        self, *, at_dt: datetime | None, at_seq: int | None = None, undone_at_dt: datetime | None = None
    ) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
        ride_spans: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for ur in self.base_academy["usual_rides"]:
            ride_spans[(ur["period"], ur["child"], ur["way"])] = [{
                "from": ur["from"], "to": ur["to"],
                "mode": ur["mode"], "run": ur["run"], "stop": ur["stop"],
                "receive": _recv_key(ur["receive"]), "at": ur.get("at"),
            }]
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action in ("ride_set", "stop_set", "receiver_set") and inp["scope"] == "from_date":
                p_seq = self.press_seq.get(pid, 0)
                per = self._period_of(inp["date"], at_dt=p_dt, at_seq=p_seq, undone_at_dt=undone_at_dt)
                if per is None:
                    continue
                if action == "ride_set":
                    way = inp["way"]
                    for cid in inp["children"]:
                        key = (per, cid, way)
                        def _mk_ride(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                            base = copy.deepcopy(cur) if cur is not None else {
                                "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                            }
                            base["mode"] = _i["mode"]
                            base["run"] = _i.get("run")
                            if "stop" in _i:
                                base["stop"] = _i["stop"]
                            if "receive" in _i:
                                base["receive"] = _recv_key(_i["receive"])
                            if "at" in _i:
                                base["at"] = _i["at"]
                            return base
                        ride_spans[key] = _split_span_list(ride_spans.get(key, []), inp["date"], _mk_ride)
                elif action == "stop_set":
                    key = (per, inp["child"], inp["way"])
                    def _mk_stop(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                        base = copy.deepcopy(cur) if cur is not None else {
                            "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                        }
                        base["stop"] = _i["stop"]
                        return base
                    ride_spans[key] = _split_span_list(ride_spans.get(key, []), inp["date"], _mk_stop)
                elif action == "receiver_set":
                    key = (per, inp["child"], inp["way"])
                    def _mk_recv(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                        base = copy.deepcopy(cur) if cur is not None else {
                            "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                        }
                        base["receive"] = _recv_key(_i["receive"])
                        return base
                    ride_spans[key] = _split_span_list(ride_spans.get(key, []), inp["date"], _mk_recv)
        return ride_spans

    def _usual_ride_spans(
        self,
        *,
        at_dt: datetime | None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str | None = None,
    ) -> dict[tuple[str, str], list[dict[str, Any]]]:
        d = target_date or self.active_date
        per = self._period_of(d, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)
        if per is None:
            return {}
        by_per = self._usual_ride_spans_by_period(at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)
        return {(cid, way): spans for (p, cid, way), spans in by_per.items() if p == per}

    def issue_entries_input(self, run_ids: list[str], *, date_str: str = TODAY) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        lists = self.compute_lists(at_dt=self.now_dt, target_date=date_str)
        meta_fallback = self._gone_runs_on(self.now_dt, date_str)
        closed_canc = self._closed_cancelled_runs_on(date_str, at_dt=self.now_dt)
        run_meta: list[dict[str, str]] = []
        entries: list[dict[str, Any]] = []
        for rid in run_ids:
            if rid in lists:
                rl = lists[rid]
                run_meta.append({"run": rid, "van": rl.van, "leaves": rl.leaves})
                for cid, stop, rk, at in sorted(rl.entries):
                    rec = {"kind": "call", "who": rk[1]} if rk[0] == "call" else {"kind": rk[0]}
                    item: dict[str, Any] = {"child": cid, "run": rid, "stop": stop, "receive": rec}
                    if at is not None:
                        item["at"] = at
                    entries.append(item)
            elif rid in meta_fallback:
                van, leaves, _ends = meta_fallback[rid]
                run_meta.append({"run": rid, "van": van, "leaves": leaves})
            elif rid in closed_canc:
                van, leaves, _ends = closed_canc[rid]
                run_meta.append({"run": rid, "van": van, "leaves": leaves})
            else:
                raise KeyError(f"run {rid} not standing and not gone on {date_str}")
        return run_meta, entries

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
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        ride_spans = self._usual_ride_spans(at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt, target_date=target_date)

        rides: dict[tuple[str, str], dict[str, Any]] = {}
        for key, spans in ride_spans.items():
            s = _pick_span(spans, target_date)
            if s is not None:
                rides[key] = {
                    "mode": s["mode"], "run": s["run"], "stop": s["stop"],
                    "receive": s["receive"], "at": s.get("at"),
                }

        absent: dict[str, bool] = {}
        came: set[str] = set()

        if not usual_only:
            for pid, action, inp, _was, p_dt in self.press_log:
                if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                    continue
                if pid in undone or action == "undo":
                    continue
                if action in ("child_absent", "child_back", "came", "came_undo") and inp["date"] == target_date:
                    if action == "child_absent":
                        absent[inp["child"]] = True
                    elif action == "child_back":
                        absent[inp["child"]] = False
                    elif action == "came":
                        came.add(inp["child"])
                    elif action == "came_undo":
                        came.discard(inp["child"])
                elif action in ("ride_set", "stop_set", "receiver_set") and inp["scope"] == "today" and inp["date"] == target_date:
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
            if absent.get(cid, False) and (cid not in came):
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

    def _build_told_for_run_p10(
        self,
        rid: str,
        van: str,
        *,
        now_dt: datetime,
        target_date: str,
        point4_counters: dict[str, int] | None = None,
        point10_counters: dict[str, int] | None = None,
        point14_counters: dict[str, int] | None = None,
        _runs_cache: dict[tuple[datetime | None, int | None, str], dict[str, tuple[str, str, str, bool]]] | None = None,
        _usual_cache: dict[tuple[datetime | None, int | None, str], dict[str, RunList]] | None = None,
    ) -> tuple[list[Any], list[ToldIssue], RunList | None, RunList | None, bool]:
        """Point 10: return (active_for_run, told_issues, tail_fold, old_list, last_was_gone)."""
        target_wd = datetime.fromisoformat(target_date).weekday()
        active_for_run = [
            iss for iss in self.issues.values()
            if iss.withdrawn_at is None
            and rid in iss.runs
            and iss.date <= target_date
            and datetime.fromisoformat(iss.date).weekday() == target_wd
        ]
        raw_told: list[tuple[Any, datetime, datetime, datetime | None, str, RunList]] = []
        for iss in active_for_run:
            r_van, r_leaves = iss.runs[rid]
            rl = RunList(van=r_van, leaves=r_leaves, cancelled=False, entries=iss.entries[rid])
            van_known = [k for k in iss.known if k[0] == van and k[1] <= now_dt]
            given_ok = iss.given_at is not None and iss.given_at <= now_dt
            if not van_known and not given_ok:
                continue
            first_times: list[datetime] = []
            if given_ok and iss.given_at is not None:
                first_times.append(iss.given_at)
            if van_known:
                first_times.append(min(k[1] for k in van_known))
            first_told_at = min(first_times)
            made_at = iss.made_at or iss.handed_at or iss.given_at or (iss.known[0][1] if iss.known else now_dt)
            known_at = max(k[1] for k in van_known) if van_known else None
            raw_told.append((iss, made_at, first_told_at, known_at, "known" if van_known else "given", rl))

        raw_told.sort(key=lambda x: (x[0].date, x[1], x[0].seq))
        cur_period = self._period_of(target_date, at_dt=now_dt)

        earlier_info: list[dict[str, Any]] = []
        today_raw: list[tuple[Any, datetime, datetime, datetime | None, str, RunList]] = []
        for item in raw_told:
            iss, made_at, first_told_at, known_at, kind, rl = item
            if iss.date == target_date:
                today_raw.append(item)
                continue
            rk = (made_at, iss.made_seq, iss.date)
            if _runs_cache is not None and rk in _runs_cache:
                day_run = _runs_cache[rk].get(rid)
            else:
                rm_m = self.compute_runs(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date)
                if _runs_cache is not None:
                    _runs_cache[rk] = rm_m
                day_run = rm_m.get(rid)
            # Point 14d: what is told on a closed day is a cancellation for that day and teaches nothing
            # (never "gone" from point 10d).
            closed_at_make = self._is_closed_day(iss.date, at_dt=made_at, at_seq=iss.made_seq)
            if closed_at_make and point14_counters is not None:
                point14_counters["d_told_on_closed_teaches_nothing"] = point14_counters.get("d_told_on_closed_teaches_nothing", 0) + 1
            gone_at_make = (not closed_at_make) and (day_run is None)
            cancelled_for_day = closed_at_make or (day_run is not None and day_run[3]) or rl.cancelled
            # Points 12 and 13: a run standing only as an extra run or only by time_today/van_today
            # while its period is closed has no usual at make time, so its telling teaches nothing
            # and does not break the stretch (unlike gone in point 10d, where day_run is None).
            if gone_at_make or cancelled_for_day:
                usual_at_make = None
            elif _usual_cache is not None and rk in _usual_cache:
                usual_at_make = _usual_cache[rk].get(rid)
            else:
                um_m = self.compute_lists(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date, usual_only=True)
                if _usual_cache is not None:
                    _usual_cache[rk] = um_m
                usual_at_make = um_m.get(rid)
            no_usual_override = (not gone_at_make and not cancelled_for_day and usual_at_make is None)
            period_now = self._period_of(iss.date, at_dt=now_dt)
            earlier_info.append({
                "iss": iss,
                "made_at": made_at,
                "first_told_at": first_told_at,
                "known_at": known_at,
                "kind": kind,
                "rl": rl,
                "gone_at_make": gone_at_make,
                "cancelled_for_day": cancelled_for_day,
                "no_usual_override": no_usual_override,
                "usual_at_make": usual_at_make,
                "period_now": period_now,
            })

        # Point 10a: a telling cancelled for that day only is passed over (neither teaches nor breaks).
        # Points 12 & 13: a telling of a run with no usual (extra run or override in no period) also
        # teaches nothing and does not break the stretch.
        teaching_earlier = [e for e in earlier_info if not e["cancelled_for_day"] and not e["no_usual_override"]]
        if point10_counters is not None:
            seen_teaching = False
            for e in earlier_info:
                if e["cancelled_for_day"] and seen_teaching:
                    point10_counters["a_cancelled_skipped_no_break"] = point10_counters.get("a_cancelled_skipped_no_break", 0) + 1
                elif not e["cancelled_for_day"]:
                    seen_teaching = True

        # Split teaching tellings into consecutive stretches of the same period (None != None).
        stretches: list[list[dict[str, Any]]] = []
        for e in teaching_earlier:
            if stretches and _same_period(stretches[-1][-1]["period_now"], e["period_now"]):
                stretches[-1].append(e)
            else:
                stretches.append([e])

        in_tail_ids: set[int] = set()
        in_old_ids: set[int] = set()
        tail_items: list[dict[str, Any]] = []
        old_items: list[dict[str, Any]] = []
        if stretches and _same_period(stretches[-1][0]["period_now"], cur_period):
            tail_items = stretches[-1]
            in_tail_ids = {id(e) for e in tail_items}
            if point10_counters is not None:
                earlier_same_broken = any(
                    _same_period(e["period_now"], cur_period)
                    for st in stretches[:-1]
                    for e in st
                )
                if earlier_same_broken:
                    point10_counters["b_tail_reset_new_stretch"] = point10_counters.get("b_tail_reset_new_stretch", 0) + 1
                else:
                    point10_counters["b_tail_unbroken_same_period"] = point10_counters.get("b_tail_unbroken_same_period", 0) + 1
        elif stretches:
            old_items = stretches[-1]
            in_old_ids = {id(e) for e in old_items}

        def _fold_stretch(items: list[dict[str, Any]], *, count_p4: bool) -> tuple[RunList | None, dict[int, RunList], bool]:
            prev: RunList | None = None
            by_id: dict[int, RunList] = {}
            last_gone = False
            for e in items:
                iss = e["iss"]
                made_at = e["made_at"]
                rl = e["rl"]
                if e["gone_at_make"]:
                    # Point 10d: a telling of a run that does not stand teaches that it is gone (nobody).
                    ku = RunList(van=rl.van, leaves=rl.leaves, cancelled=False, entries=frozenset())
                    last_gone = True
                    if point10_counters is not None:
                        point10_counters["d_run_told_gone"] = point10_counters.get("d_run_told_gone", 0) + 1
                else:
                    usual_rl = e["usual_at_make"]
                    today_off_reasons = self._today_only_off_with_reasons(
                        rid, at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date
                    )
                    c_here = point4_counters if count_p4 else None
                    ku = _reckon_known_usual(
                        prev,
                        usual_rl,
                        rl,
                        cancelled_today=False,
                        today_only_off=set(today_off_reasons),
                        counters=c_here,
                        today_only_off_reasons=today_off_reasons,
                    )
                    if c_here is not None:
                        u_now = self.compute_lists(at_dt=now_dt, target_date=iss.date, usual_only=True).get(rid)
                        dr_now = self.compute_runs(at_dt=now_dt, target_date=iss.date).get(rid)
                        canc_now = self._is_closed_day(iss.date, at_dt=now_dt) or (dr_now is not None and dr_now[3]) or rl.cancelled
                        off_now = self._today_only_off(rid, at_dt=now_dt, target_date=iss.date)
                        ku_if_now = _reckon_known_usual(
                            prev, u_now, rl, cancelled_today=canc_now, today_only_off=off_now,
                        )
                        if ku_if_now != ku:
                            c_here["after_make_changed_result"] = c_here.get("after_make_changed_result", 0) + 1
                    last_gone = False
                assert ku is not None
                prev = ku
                by_id[id(e)] = ku
            return prev, by_id, last_gone

        tail_fold, tail_map, tail_last_gone = _fold_stretch(tail_items, count_p4=(point4_counters is not None))
        old_list, old_map, old_last_gone = _fold_stretch(old_items, count_p4=False)
        last_was_gone = tail_last_gone if tail_items else old_last_gone

        # Also count point 4 on any older broken stretches (read-only fold) so existing counters stay honest.
        if point4_counters is not None and stretches:
            for st in stretches[:-1]:
                _fold_stretch(st, count_p4=True)
        if point4_counters is not None and old_items:
            _fold_stretch(old_items, count_p4=True)
        # Also count point 4 line `cancelled_at_make` on skipped cancelled-for-day tellings (without affecting any fold).
        if point4_counters is not None:
            prev_for_canc: RunList | None = None
            for e in earlier_info:
                eid = id(e)
                if e["cancelled_for_day"]:
                    iss = e["iss"]
                    made_at = e["made_at"]
                    u_all = self.compute_lists(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date, usual_only=True)
                    usual_rl = u_all.get(rid)
                    today_off = self._today_only_off(rid, at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date)
                    _reckon_known_usual(
                        prev_for_canc,
                        usual_rl,
                        e["rl"],
                        cancelled_today=True,
                        today_only_off=today_off,
                        counters=point4_counters,
                    )
                elif eid in tail_map:
                    prev_for_canc = tail_map[eid]
                elif eid in old_map:
                    prev_for_canc = old_map[eid]
                else:
                    prev_for_canc = None

        told: list[ToldIssue] = []
        for e in earlier_info:
            eid = id(e)
            if e["cancelled_for_day"]:
                eff_u: RunList | None = None
                in_cur = False
            elif eid in in_tail_ids:
                eff_u = tail_map[eid]
                in_cur = True
            elif eid in in_old_ids:
                eff_u = old_map[eid]
                in_cur = False
            else:
                eff_u = None
                in_cur = False
            told.append(ToldIssue(
                date=e["iss"].date,
                order_at=e["made_at"],
                first_told_at=e["first_told_at"],
                known_at=e["known_at"],
                seq=e["iss"].seq,
                kind=e["kind"],
                run_list=e["rl"],
                usual_list=eff_u,
                in_current_stretch=in_cur,
            ))
        for iss, made_at, first_told_at, known_at, kind, rl in today_raw:
            told.append(ToldIssue(
                date=iss.date,
                order_at=made_at,
                first_told_at=first_told_at,
                known_at=known_at,
                seq=iss.seq,
                kind=kind,
                run_list=rl,
                usual_list=None,
                in_current_stretch=True,
            ))
        return active_for_run, told, tail_fold, old_list, last_was_gone

    def _gone_runs_on(
        self,
        now_dt: datetime,
        target_date: str,
        *,
        point10_counters: dict[str, int] | None = None,
        _runs_cache: dict[tuple[datetime | None, int | None, str], dict[str, tuple[str, str, str, bool]]] | None = None,
        _usual_cache: dict[tuple[datetime | None, int | None, str], dict[str, RunList]] | None = None,
    ) -> dict[str, tuple[str, str, str]]:
        """Point 10d: runs not in cur_runs that still hold a child in what he goes by.

        Returns run_id -> (van, leaves, ends).
        """
        if self._is_closed_day(target_date, at_dt=now_dt):
            return {}
        if _runs_cache is not None and (now_dt, None, target_date) in _runs_cache:
            cur_runs = _runs_cache[(now_dt, None, target_date)]
        else:
            cur_runs = self.compute_runs(at_dt=now_dt, target_date=target_date)
            if _runs_cache is not None:
                _runs_cache[(now_dt, None, target_date)] = cur_runs
        target_wd = datetime.fromisoformat(target_date).weekday()
        candidates: set[str] = {
            rid
            for iss in self.issues.values()
            if iss.withdrawn_at is None
            and iss.date < target_date
            and datetime.fromisoformat(iss.date).weekday() == target_wd
            for rid in iss.runs
            if rid not in cur_runs
        }
        out: dict[str, tuple[str, str, str]] = {}
        for rid in sorted(candidates):
            # Collect candidate (van, leaves) in reverse recency order from teaching tellings of rid.
            teaching_cands: list[tuple[str, datetime, int, str, str]] = []
            for iss in self.issues.values():
                if iss.withdrawn_at is not None or rid not in iss.runs or iss.date >= target_date:
                    continue
                if datetime.fromisoformat(iss.date).weekday() != target_wd:
                    continue
                r_van, r_leaves = iss.runs[rid]
                given_ok = iss.given_at is not None and iss.given_at <= now_dt
                van_known = any(k[0] == r_van and k[1] <= now_dt for k in iss.known)
                if not given_ok and not van_known:
                    continue
                made_at = iss.made_at or iss.handed_at or iss.given_at or (iss.known[0][1] if iss.known else now_dt)
                rk = (made_at, iss.made_seq, iss.date)
                if _runs_cache is not None and rk in _runs_cache:
                    day_run = _runs_cache[rk].get(rid)
                else:
                    rm_m = self.compute_runs(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date)
                    if _runs_cache is not None:
                        _runs_cache[rk] = rm_m
                    day_run = rm_m.get(rid)
                closed_at_make = self._is_closed_day(iss.date, at_dt=made_at, at_seq=iss.made_seq)
                cancelled_for_day = closed_at_make or (day_run is not None and day_run[3])
                if cancelled_for_day:
                    continue
                if day_run is not None:
                    if _usual_cache is not None and rk in _usual_cache:
                        usual_at_make = _usual_cache[rk].get(rid)
                    else:
                        um_m = self.compute_lists(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date, usual_only=True)
                        if _usual_cache is not None:
                            _usual_cache[rk] = um_m
                        usual_at_make = um_m.get(rid)
                    if usual_at_make is None:
                        continue
                teaching_cands.append((iss.date, made_at, iss.seq, r_van, r_leaves))
            if not teaching_cands:
                continue
            teaching_cands.sort(key=lambda x: x[:3], reverse=True)
            seen_vans: set[str] = set()
            matched_gone = False
            saw_cleared_gone = False
            for _d, _m, _s, cand_van, cand_leaves in teaching_cands:
                if cand_van in seen_vans:
                    continue
                seen_vans.add(cand_van)
                _act, _told, tail_fold, old_list, last_was_gone = self._build_told_for_run_p10(
                    rid, cand_van, now_dt=now_dt, target_date=target_date,
                    _runs_cache=_runs_cache, _usual_cache=_usual_cache,
                )
                goes_by = tail_fold if tail_fold is not None else old_list
                # Rule 19e: told that it goes with another van, he goes by no list of this run.
                if goes_by is not None and goes_by.van == cand_van and len(goes_by.entries) > 0:
                    ends = self._default_ends_for(goes_by.leaves or cand_leaves, target_date=target_date)
                    out[rid] = (goes_by.van or cand_van, goes_by.leaves or cand_leaves, ends)
                    if point10_counters is not None:
                        point10_counters["d_run_cancelled_stands"] = point10_counters.get("d_run_cancelled_stands", 0) + 1
                    matched_gone = True
                    break
                if goes_by is not None and last_was_gone:
                    saw_cleared_gone = True
            if not matched_gone and saw_cleared_gone and point10_counters is not None:
                point10_counters["d_gone_no_longer_stands"] = point10_counters.get("d_gone_no_longer_stands", 0) + 1
        return out

    def place_of_on(self, run_id: str, now_dt: datetime, target_date: str) -> str:
        runs = self.compute_runs(at_dt=now_dt, target_date=target_date)
        if run_id in runs:
            _, leaves, ends, _ = runs[run_id]
        else:
            gone = self._gone_runs_on(now_dt, target_date)
            if run_id in gone:
                _, leaves, ends = gone[run_id]
            else:
                # Fallback if told today
                _way, ends_meta = self._last_run_meta_before(run_id, at_dt=now_dt, target_date=target_date)
                leaves = "15:50"
                ends = ends_meta
        leave_dt = _at_min(target_date, leaves)
        end_dt = _at_min(target_date, ends)
        if now_dt >= end_dt:
            return "over"
        if now_dt >= leave_dt:
            return "on_the_road"
        if now_dt >= leave_dt - timedelta(minutes=20):
            return "late"
        return "open"

    def expected_status_on(
        self,
        now_dt: datetime,
        target_date: str,
        *,
        point4_counters: dict[str, int] | None = None,
        point10_counters: dict[str, int] | None = None,
        point14_counters: dict[str, int] | None = None,
    ) -> dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str]]:
        """Return run_id -> (needs, has, missed, van_gone_children, place) reckoned from presses alone."""
        closed_now = self._is_closed_day(target_date, at_dt=now_dt)
        closed_canc_kinds: dict[str, str] = {}
        closed_canc = (
            self._closed_cancelled_runs_on(target_date, at_dt=now_dt, kinds_out=closed_canc_kinds)
            if closed_now
            else {}
        )
        if closed_now and not closed_canc:
            if point14_counters is not None:
                point14_counters["b_closed_nothing_told_quiet"] = point14_counters.get("b_closed_nothing_told_quiet", 0) + 1
            return {}
        if closed_now and point14_counters is not None:
            for kind_14a in closed_canc_kinds.values():
                if kind_14a == "told":
                    point14_counters["a_closed_after_told"] = point14_counters.get("a_closed_after_told", 0) + 1
                else:
                    point14_counters["a_closed_after_copied"] = point14_counters.get("a_closed_after_copied", 0) + 1

        cur_runs = {} if closed_now else self.compute_runs(at_dt=now_dt, target_date=target_date)
        cur_lists = {} if closed_now else self.compute_lists(at_dt=now_dt, target_date=target_date)
        usual_lists = self.compute_lists(at_dt=now_dt, target_date=target_date, usual_only=True)
        gone_runs = {} if closed_now else self._gone_runs_on(now_dt, target_date, point10_counters=point10_counters)
        opened_by_press = (not closed_now) and self._opened_by_press_at(target_date, at_dt=now_dt)

        # Also include any run told today even if not in cur_runs or gone_runs (point 10e: told today goes first).
        all_runs_meta: dict[str, tuple[str, str, str, bool, bool, bool]] = {
            rid: (van, leaves, ends, cancelled, False, False)
            for rid, (van, leaves, ends, cancelled) in cur_runs.items()
        }
        for rid, (van, leaves, ends) in closed_canc.items():
            if rid not in all_runs_meta:
                all_runs_meta[rid] = (van, leaves, ends, True, False, True)
        for rid, (van, leaves, ends) in gone_runs.items():
            if rid not in all_runs_meta:
                all_runs_meta[rid] = (van, leaves, ends, True, True, False)
        if not closed_now:
            for iss in self.issues.values():
                if iss.withdrawn_at is not None or iss.date != target_date:
                    continue
                for rid, (r_van, r_leaves) in iss.runs.items():
                    if rid in all_runs_meta:
                        continue
                    given_ok = iss.given_at is not None and iss.given_at <= now_dt
                    van_known = any(k[0] == r_van and k[1] <= now_dt for k in iss.known)
                    if given_ok or van_known:
                        ends = self._default_ends_for(r_leaves, target_date=target_date)
                        all_runs_meta[rid] = (r_van, r_leaves, ends, True, True, False)

        out: dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str]] = {}
        _lists_at_cache: dict[datetime, dict[str, RunList]] = {}
        _gone_at_cache: dict[datetime, dict[str, tuple[str, str, str]]] = {now_dt: gone_runs}
        _runs_at_cache: dict[tuple[datetime | None, int | None, str], dict[str, tuple[str, str, str, bool]]] = {
            (now_dt, None, target_date): cur_runs,
        }
        _usual_at_cache: dict[tuple[datetime | None, int | None, str], dict[str, RunList]] = {
            (now_dt, None, target_date): usual_lists,
        }

        def _lists_at(dt: datetime) -> dict[str, RunList]:
            v = _lists_at_cache.get(dt)
            if v is None:
                v = self.compute_lists(at_dt=dt, target_date=target_date)
                _lists_at_cache[dt] = v
            return v

        def _gone_at(dt: datetime) -> dict[str, tuple[str, str, str]]:
            v = _gone_at_cache.get(dt)
            if v is None:
                v = self._gone_runs_on(dt, target_date, _runs_cache=_runs_at_cache, _usual_cache=_usual_at_cache)
                _gone_at_cache[dt] = v
            return v

        for rid, (van, leaves, ends, _cancelled, is_gone_run, is_closed_canc) in all_runs_meta.items():
            cutoff_dt = _at_min(target_date, leaves) - timedelta(minutes=20)
            leave_dt = _at_min(target_date, leaves)
            end_dt = _at_min(target_date, ends)
            if now_dt >= end_dt:
                place = "over"
            elif now_dt >= leave_dt:
                place = "on_the_road"
            elif now_dt >= cutoff_dt:
                place = "late"
            else:
                place = "open"

            # Rule 8 + 14e: the list at the cutoff holds every press made before it that was not undone before it.
            closed_at_cut = self._is_closed_day(target_date, at_dt=cutoff_dt)
            comp_now = (
                RunList(van=van, leaves=leaves, cancelled=True, entries=frozenset())
                if (is_gone_run or is_closed_canc)
                else cur_lists[rid]
            )
            if closed_at_cut:
                # Rule 14e with 19d: nobody was on the list then, so a list that is empty now is no change.
                if len(comp_now.entries) == 0:
                    comp_cut = comp_now
                else:
                    comp_cut = RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())
            else:
                at_cut_lists = _lists_at(cutoff_dt)
                if rid in at_cut_lists:
                    comp_cut = at_cut_lists[rid]
                elif comp_now.cancelled:
                    # Rules 19b and 19d: not standing at the cutoff was cancelled with an empty list already.
                    comp_cut = RunList(van=van, leaves=leaves, cancelled=True, entries=frozenset())
                else:
                    comp_cut = RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())

            if point14_counters is not None:
                if (
                    self._is_closed_day(target_date, at_dt=cutoff_dt) != self._is_closed_day(target_date, at_dt=cutoff_dt, undone_at_dt=now_dt)
                    or self._opened_by_press_at(target_date, at_dt=cutoff_dt) != self._opened_by_press_at(target_date, at_dt=cutoff_dt, undone_at_dt=now_dt)
                ):
                    point14_counters["e_undo_in_lookback"] = point14_counters.get("e_undo_in_lookback", 0) + 1
                if comp_now != comp_cut and closed_at_cut != closed_now:
                    point14_counters["e_late_close_or_open"] = point14_counters.get("e_late_close_or_open", 0) + 1

            if (
                point10_counters is not None
                and comp_now != comp_cut
                and self._period_of(target_date, at_dt=cutoff_dt) != self._period_of(target_date, at_dt=now_dt)
            ):
                point10_counters["e_late_period_change"] = point10_counters.get("e_late_period_change", 0) + 1

            active_for_run, told, tail_fold, old_list, _last_gone = self._build_told_for_run_p10(
                rid, van, now_dt=now_dt, target_date=target_date,
                point4_counters=point4_counters, point10_counters=point10_counters,
                point14_counters=point14_counters,
                _runs_cache=_runs_at_cache, _usual_cache=_usual_at_cache,
            )
            if opened_by_press:
                # Rule 14c: he takes the day for a holiday, whatever list of earlier days he has.
                old_list = None

            today_told = sorted((t for t in told if t.date == target_date), key=lambda t: (t.order_at, t.seq))
            earlier_told = [] if opened_by_press else sorted(
                (t for t in told if t.date < target_date and t.in_current_stretch and t.usual_list is not None),
                key=lambda t: (t.date, t.order_at, t.seq),
            )
            has_ti = today_told[-1] if today_told else (earlier_told[-1] if earlier_told else None)
            if has_ti is None:
                exp_has = None
            else:
                eff_rl = has_ti.run_list if has_ti.date == target_date else has_ti.usual_list
                if eff_rl is None:
                    exp_has = None
                else:
                    exp_has = (has_ti.date, eff_rl.van, eff_rl.leaves, eff_rl.entries)

            if point14_counters is not None and opened_by_press and not today_told and len(comp_now.entries) > 0:
                point14_counters["c_opened_from_closed"] = point14_counters.get("c_opened_from_closed", 0) + 1

            told_for_oracle = [t for t in told if t.date == target_date] if opened_by_press else told

            if point10_counters is not None and not opened_by_press and not today_told and tail_fold is None and old_list is not None:
                if len(old_list.entries) == 0 and len(comp_now.entries) == 0:
                    point10_counters["c_old_list_both_empty_quiet"] = point10_counters.get("c_old_list_both_empty_quiet", 0) + 1
                elif (
                    not comp_now.cancelled
                    and old_list.van == comp_now.van
                    and old_list.leaves == comp_now.leaves
                    and old_list.entries == comp_now.entries
                ):
                    point10_counters["c_old_list_equal_still_asks"] = point10_counters.get("c_old_list_equal_still_asks", 0) + 1
                else:
                    point10_counters["c_old_list_differs"] = point10_counters.get("c_old_list_differs", 0) + 1

            today_active = [iss for iss in active_for_run if iss.date == target_date]
            def _iss_time(iss: Any) -> tuple[datetime, int]:
                t = iss.made_at or iss.handed_at or iss.given_at or (iss.known[0][1] if iss.known else _ts("2000-01-01T00:00:00+09:00"))
                return (t, iss.seq)
            copied: RunList | None = None
            if today_active:
                latest = max(today_active, key=_iss_time)
                van_known = [k for k in latest.known if k[0] == van and k[1] <= now_dt]
                given_ok = latest.given_at is not None and latest.given_at <= now_dt
                if not given_ok and not van_known and latest.handed_at is not None:
                    rv, rl_t = latest.runs[rid]
                    copied = RunList(van=rv, leaves=rl_t, cancelled=False, entries=latest.entries[rid])

            # Design 4.4 + points 7, 8, 10, & 14e:
            exp_missed = False
            vg_children: set[str] = set()
            if place in ("on_the_road", "over"):
                leave_check_dt = leave_dt - timedelta(microseconds=1)
                closed_at_leave = self._is_closed_day(target_date, at_dt=leave_check_dt)
                opened_at_leave = (not closed_at_leave) and self._opened_by_press_at(target_date, at_dt=leave_check_dt)
                if point14_counters is not None and (
                    closed_at_leave != self._is_closed_day(target_date, at_dt=leave_check_dt, undone_at_dt=now_dt)
                    or opened_at_leave != self._opened_by_press_at(target_date, at_dt=leave_check_dt, undone_at_dt=now_dt)
                ):
                    point14_counters["e_undo_in_lookback"] = point14_counters.get("e_undo_in_lookback", 0) + 1
                if closed_at_leave:
                    cc_leave = self._closed_cancelled_runs_on(target_date, at_dt=leave_check_dt)
                    if rid in cc_leave:
                        lv, ll, _le = cc_leave[rid]
                        at_leave_rl = RunList(van=lv, leaves=ll, cancelled=True, entries=frozenset())
                        leave_van = lv or van
                        _, told_at_leave, _tl_tail, tl_old_list, _tl_gone = self._build_told_for_run_p10(
                            rid, leave_van, now_dt=leave_check_dt, target_date=target_date,
                            _runs_cache=_runs_at_cache, _usual_cache=_usual_at_cache,
                        )
                        tl_today = sorted((t for t in told_at_leave if t.date == target_date), key=lambda t: (t.order_at, t.seq))
                        tl_earlier = sorted(
                            (t for t in told_at_leave if t.date < target_date and t.in_current_stretch and t.usual_list is not None),
                            key=lambda t: (t.date, t.order_at, t.seq),
                        )
                        has_at_leave = tl_today[-1] if tl_today else (tl_earlier[-1] if tl_earlier else None)
                        if not tl_today and has_at_leave is None and tl_old_list is not None:
                            exp_missed = len(tl_old_list.entries) > 0
                        else:
                            has_at_leave_rl = (
                                (has_at_leave.run_list if has_at_leave.date == target_date else has_at_leave.usual_list)
                                if has_at_leave is not None
                                else None
                            )
                            exp_missed = not _same_run_list(
                                at_leave_rl,
                                has_at_leave_rl,
                                has_at_leave.date if has_at_leave is not None else None,
                                today=target_date,
                            )
                    else:
                        # Point 14e: closed holiday at departure -> nobody was on the list then -> no miss.
                        exp_missed = False
                        if point14_counters is not None:
                            point14_counters["e_departure_closed_no_miss"] = point14_counters.get("e_departure_closed_no_miss", 0) + 1
                else:
                    at_leave_all = _lists_at(leave_check_dt)
                    stood_at_leave = rid in at_leave_all
                    if stood_at_leave:
                        at_leave_rl = at_leave_all[rid]
                    else:
                        gone_leave = _gone_at(leave_check_dt)
                        if rid in gone_leave:
                            g_van, g_leaves, _g_ends = gone_leave[rid]
                            at_leave_rl = RunList(van=g_van, leaves=g_leaves, cancelled=True, entries=frozenset())
                        else:
                            at_leave_rl = RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())
                    leave_van = at_leave_rl.van or van
                    _, told_at_leave, _tl_tail, tl_old_list, _tl_gone = self._build_told_for_run_p10(
                        rid, leave_van, now_dt=leave_check_dt, target_date=target_date,
                        _runs_cache=_runs_at_cache, _usual_cache=_usual_at_cache,
                    )
                    tl_today = sorted((t for t in told_at_leave if t.date == target_date), key=lambda t: (t.order_at, t.seq))
                    tl_earlier = [] if opened_at_leave else sorted(
                        (t for t in told_at_leave if t.date < target_date and t.in_current_stretch and t.usual_list is not None),
                        key=lambda t: (t.date, t.order_at, t.seq),
                    )
                    has_at_leave = tl_today[-1] if tl_today else (tl_earlier[-1] if tl_earlier else None)
                    if not opened_at_leave and not tl_today and has_at_leave is None and tl_old_list is not None:
                        exp_missed = (len(tl_old_list.entries) > 0) or (len(at_leave_rl.entries) > 0)
                    else:
                        has_at_leave_rl = (
                            (has_at_leave.run_list if has_at_leave.date == target_date else has_at_leave.usual_list)
                            if has_at_leave is not None
                            else None
                        )
                        if stood_at_leave:
                            exp_missed = not _same_run_list(
                                at_leave_rl,
                                has_at_leave_rl,
                                has_at_leave.date if has_at_leave is not None else None,
                                today=target_date,
                            )
                        else:
                            # Rule 19b: not standing at the departure is cancelled with an empty list.
                            exp_missed = has_at_leave_rl is not None and len(has_at_leave_rl.entries) > 0

                if not comp_now.cancelled:
                    at_leave_vg = self.compute_lists(
                        at_dt=leave_check_dt,
                        undone_at_dt=now_dt,
                        target_date=target_date,
                    ).get(rid)
                    at_leave_ids = {e[0] for e in at_leave_vg.entries} if at_leave_vg is not None else set()
                    for e in comp_now.entries:
                        cid = e[0]
                        if cid in at_leave_ids:
                            continue

                        def _on_list_before(dt: datetime, c: str = cid, r: str = rid) -> bool:
                            # Rules 7 and 14e: a closing that is undone by now never took the child off.
                            before = self.compute_lists(
                                at_dt=dt - timedelta(microseconds=1), undone_at_dt=now_dt, target_date=target_date
                            ).get(r)
                            return before is not None and any(e2[0] == c for e2 in before.entries)

                        put_on_times = [
                            p_dt
                            for _pid, act, p_inp, _was, p_dt in self.press_log
                            if leave_dt <= p_dt <= now_dt
                            and (
                                (act in ("child_absent", "child_back", "came") and p_inp.get("date") == target_date and p_inp.get("child") == cid)
                                or (
                                    act == "ride_set"
                                    and cid in p_inp.get("children", [])
                                    and (
                                        (p_inp.get("scope") == "today" and p_inp.get("date") == target_date)
                                        or (
                                            # Rule 19d: one that today's exception hides is no change of this list.
                                            p_inp.get("scope") == "from_date"
                                            and p_inp.get("date", "") <= target_date
                                            and not any(
                                                e2[0] == cid
                                                for e2 in getattr(
                                                    _lists_at(p_dt - timedelta(microseconds=1)).get(rid), "entries", ()
                                                )
                                            )
                                        )
                                    )
                                )
                                or (
                                    act == "day_closed"
                                    and p_inp.get("date") == target_date
                                    and not _on_list_before(p_dt)
                                )
                                or (
                                    # Rule 19d: only a change of period that put the child on this list.
                                    act in ("period_open", "period_close", "period_again")
                                    and not any(
                                        e2[0] == cid
                                        for e2 in getattr(
                                            _lists_at(p_dt - timedelta(microseconds=1)).get(rid), "entries", ()
                                        )
                                    )
                                )
                                or (
                                    act == "undo"
                                    and (
                                        (self.press_by_id[p_inp["press"]]["input"].get("scope") == "from_date" and self.press_by_id[p_inp["press"]]["input"].get("date", "") <= target_date)
                                        or self.press_by_id[p_inp["press"]]["input"].get("date") == target_date
                                    )
                                    and (
                                        _undo_touches_child(self.press_by_id[p_inp["press"]], cid)
                                        or (
                                            self.press_by_id[p_inp["press"]]["action"] == "day_closed"
                                            and not _on_list_before(p_dt)
                                        )
                                    )
                                )
                            )
                        ]
                        since_dt = max(put_on_times) if put_on_times else leave_dt
                        known_after = any(
                            iss.date == target_date
                            and any(ent[0] == cid for ent in iss.entries[rid])
                            and any(k[0] == van and since_dt <= k[1] <= now_dt for k in iss.known)
                            for iss in active_for_run
                        )
                        if not known_after:
                            vg_children.add(cid)

            exp_needs = oracle_needs(
                comp_now, comp_cut, told_for_oracle, copied,
                usual_now=None if is_gone_run else usual_lists.get(rid),
                today=target_date, place=place, cutoff_dt=cutoff_dt, has_van_gone=bool(vg_children),
                old_list=old_list, opened_by_press=opened_by_press,
            )
            out[rid] = (exp_needs, exp_has, exp_missed, frozenset(vg_children), place)
        return out

    def expected_on(
        self,
        now_dt: datetime,
        target_date: str,
        *,
        point4_counters: dict[str, int] | None = None,
        point10_counters: dict[str, int] | None = None,
        point14_counters: dict[str, int] | None = None,
    ) -> dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None]]:
        return {
            rid: (vals[0], vals[1])
            for rid, vals in self.expected_status_on(
                now_dt, target_date, point4_counters=point4_counters, point10_counters=point10_counters,
                point14_counters=point14_counters,
            ).items()
        }


def _undo_touches_child(target_rec: dict[str, Any], cid: str) -> bool:
    t_inp = target_rec["input"]
    return t_inp.get("child") == cid or cid in t_inp.get("children", [])


@dataclass(frozen=True)
class StepSpec:
    day_date: str
    at_time: str  # HH:MM
    kind: str
    params: dict[str, Any]


@dataclass
class RunStats:
    comparisons: int = 0
    expected_question: int = 0
    missed_checks: int = 0
    missed_true: int = 0
    van_gone_checks: int = 0
    van_gone_true: int = 0
    van_gone_children: int = 0
    undo_windows: dict[str, int] = field(default_factory=dict)
    accepted: dict[str, int] = field(default_factory=lambda: {k: 0 for k in PRESS_KINDS})
    refused: dict[str, int] = field(default_factory=lambda: {k: 0 for k in PRESS_KINDS})
    point4: dict[str, int] = field(default_factory=lambda: {k: 0 for k in POINT4_LINES})
    point10: dict[str, int] = field(default_factory=lambda: {k: 0 for k in POINT10_LINES})
    point14: dict[str, int] = field(default_factory=lambda: {k: 0 for k in POINT14_LINES})


def _record_undo_window(
    tr: WeekTracker,
    target_rec: dict[str, Any],
    undo_dt: datetime,
    stats: RunStats | None,
) -> None:
    if stats is None:
        return
    act = target_rec["action"]
    inp = target_rec["input"]
    t_date = inp.get("date")
    if not t_date:
        return
    if act in ("child_absent", "child_back", "came") or (
        act in ("ride_set", "stop_set", "receiver_set") and inp.get("scope") == "today"
    ):
        cat = "child"
    elif act == "run_set" and inp.get("kind") != "usual":
        cat = "run_today"
    elif (act in ("ride_set", "stop_set", "receiver_set") and inp.get("scope") == "from_date") or (
        act == "run_set" and inp.get("kind") == "usual"
    ):
        cat = "usual_from_date"
    elif act == "day_closed":
        cat = "day_closed"
    else:
        return
    runs = tr.compute_runs(at_dt=undo_dt, target_date=t_date)
    rid = inp.get("run") if act == "run_set" else None
    if rid is None or rid not in runs:
        rid = next(iter(sorted(runs)), None)
    if rid is None:
        return
    _van, leaves, _ends, _canc = runs[rid]
    leave_dt = _at_min(t_date, leaves)
    cutoff_dt = leave_dt - timedelta(minutes=20)
    if undo_dt < cutoff_dt:
        win = "before_cutoff"
    elif undo_dt < leave_dt:
        win = "between_cutoff_and_departure"
    else:
        win = "after_departure"
    key = f"{cat}:{win}"
    stats.undo_windows[key] = stats.undo_windows.get(key, 0) + 1


def _prev_day(date_str: str) -> str:
    return (datetime.fromisoformat(date_str) - timedelta(days=1)).strftime("%Y-%m-%d")


def _in_span(date_str: str, start: str, end: str | None) -> bool:
    return start <= date_str and (end is None or date_str <= end)


def _split_span_list(
    spans: list[dict[str, Any]],
    date_str: str,
    make_row: Any,
) -> list[dict[str, Any]]:
    """Split a dated-span list at `date_str`, keeping any later spans (from > date_str)."""
    cur = next((s for s in spans if _in_span(date_str, s["from"], s["to"])), None)
    later = sorted((s for s in spans if s["from"] > date_str), key=lambda s: s["from"])
    next_to = _prev_day(later[0]["from"]) if later else None
    new_row = make_row(cur)
    new_row["from"] = date_str
    new_row["to"] = next_to

    out: list[dict[str, Any]] = []
    for s in spans:
        if s["from"] < date_str:
            sc = copy.deepcopy(s)
            if sc["to"] is None or sc["to"] >= date_str:
                sc["to"] = _prev_day(date_str)
            out.append(sc)
        elif s["from"] > date_str:
            out.append(copy.deepcopy(s))
    out.append(new_row)
    out.sort(key=lambda s: s["from"])
    return out


def _pick_span(spans: list[dict[str, Any]], date_str: str) -> dict[str, Any] | None:
    matches = [s for s in spans if _in_span(date_str, s["from"], s["to"])]
    return max(matches, key=lambda s: s["from"]) if matches else None


def _current_presence(tr: WeekTracker, date_str: str, cid: str) -> str:
    """Return child's current presence state ('none' | 'absent' | 'came') on date_str."""
    undone = tr._undone_by(tr.now_dt)
    state = "none"
    came_set = False
    for pid, action, inp, _was, p_dt in tr.press_log:
        if p_dt > tr.now_dt or pid in undone or action == "undo":
            continue
        if inp.get("date") != date_str or inp.get("child") != cid:
            continue
        if action == "child_absent":
            state = "absent"
            came_set = False
        elif action == "child_back":
            state = "none"
        elif action == "came":
            came_set = True
        elif action == "came_undo":
            came_set = False
    if came_set:
        return "came"
    return state


def _child_guardians(tr: WeekTracker, cid: str) -> list[str]:
    return [cg["person"] for cg in tr.base_academy["child_guardians"] if cg["child"] == cid]


def _current_ride_state(tr: WeekTracker, date_str: str, cid: str) -> dict[str, Any]:
    """Derive child's current ride on date_str from Tracker only."""
    lists = tr.compute_lists(at_dt=tr.now_dt, target_date=date_str)
    for rid, rl in lists.items():
        for e_cid, stop, rk, at in rl.entries:
            if e_cid == cid:
                return {"mode": "run", "run": rid, "stop": stop, "receive": _recv_out(rk), "at": at}
    # Fall back to base usual ride if absent or self/fetched
    ur = next((u for u in tr.base_academy["usual_rides"] if u["child"] == cid and u["way"] == "home"), None)
    if ur is None:
        return {"mode": "self", "run": None, "stop": None, "receive": {"kind": "not_known"}, "at": None}
    return {"mode": ur["mode"], "run": ur["run"], "stop": ur["stop"], "receive": {"kind": ur["receive"]["kind"], **({"who": ur["receive"]["who"]["id"]} if ur["receive"]["kind"] == "call" else {})}, "at": ur.get("at")}


def _exact_ride_was(tr: WeekTracker, date_str: str, cid: str, scope: str) -> dict[str, Any]:
    """Compute exact prior ride (mode/run/stop/receive) for `was` from base + press_log."""
    ride_spans = tr._usual_ride_spans(at_dt=tr.now_dt, target_date=date_str)
    s = _pick_span(ride_spans.get((cid, "home"), []), date_str)
    if s is None:
        cur = {"child": cid, "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}
    else:
        cur = {
            "child": cid, "mode": s["mode"], "run": s["run"],
            "stop": s["stop"], "receive": _recv_out(s["receive"]),
        }
    if scope == "from_date":
        return cur
    undone = tr._undone_by(tr.now_dt)
    for pid, action, inp, _was, _p_dt in tr.press_log:
        if pid in undone or action == "undo":
            continue
        if action not in ("ride_set", "stop_set", "receiver_set") or inp.get("way") != "home":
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


def _closed_periods_list(tr: WeekTracker, day_date: str) -> list[str]:
    """Periods that exist and do NOT currently cover `day_date` (candidates for period_again)."""
    periods = tr._periods_at(at_dt=tr.now_dt)
    cur = tr._period_of(day_date, at_dt=tr.now_dt)
    out = []
    for pid, spans in sorted(periods.items()):
        if pid == cur:
            continue
        # Only resume a period whose latest span ends strictly before day_date.
        if spans and all(s["to"] is not None and s["to"] < day_date for s in spans):
            out.append(pid)
    return out


def _latest_closed_period_before(tr: WeekTracker, day_date: str) -> str | None:
    """Most recently ended period strictly before `day_date` (for copy_runs_from)."""
    periods = tr._periods_at(at_dt=tr.now_dt)
    best: tuple[str, str] | None = None
    for pid, spans in periods.items():
        for s in spans:
            if s["to"] is not None and s["to"] < day_date:
                cand = (s["to"], pid)
                if best is None or cand > best:
                    best = cand
    return best[1] if best is not None else None


def _next_new_period_id(tr: WeekTracker) -> str:
    periods = tr._periods_at(at_dt=tr.now_dt)
    n = 2
    while f"p{n}" in periods:
        n += 1
    return f"p{n}"


def _open_span_can_close(tr: WeekTracker, day_date: str) -> tuple[str, str, str | None] | None:
    """If a period covers `day_date` with span.from < day_date, return (pid, prev_day, old_to)."""
    periods = tr._periods_at(at_dt=tr.now_dt)
    to_date = _prev_day(day_date)
    for pid, spans in periods.items():
        for s in spans:
            if _in_span(day_date, s["from"], s["to"]) and s["from"] <= to_date:
                return (pid, to_date, s["to"])
    return None


def _generate_step(
    rng: random.Random,
    tr: WeekTracker,
    day_idx: int,
    day_date: str,
    at_time: str,
    child_ids: list[str],
    *,
    last_kind: str | None,
    period_changes: bool = False,
    day_closed: bool = False,
) -> StepSpec:
    mondays = _active_mondays(period_changes)
    kinds = list(_active_press_kinds(period_changes, day_closed))
    cur_period = tr._period_of(day_date, at_dt=tr.now_dt) if period_changes else PERIOD
    closed_now = tr._is_closed_day(day_date, at_dt=tr.now_dt) if day_closed else False
    closed_state = tr._closed_state_at(day_date, at_dt=tr.now_dt) if day_closed else None
    closed_canc = tr._closed_cancelled_runs_on(day_date, at_dt=tr.now_dt) if (day_closed and closed_now) else {}
    cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=day_date)
    gone_runs = tr._gone_runs_on(tr.now_dt, day_date) if period_changes else {}
    # Build context-aware weights so every press kind gets accepted regularly.
    active_today_handed = [
        iss.issue for iss in tr.issues.values()
        if iss.date == day_date and iss.withdrawn_at is None and iss.given_at is None and not iss.known
    ]
    active_issues = [
        iss.issue for iss in tr.issues.values()
        if iss.date <= day_date and iss.withdrawn_at is None
    ]
    today_told_count = sum(
        1 for iss in tr.issues.values()
        if iss.date == day_date and iss.withdrawn_at is None and (iss.given_at is not None or iss.known)
    )
    undone_set = tr._undone_by(tr.now_dt) if day_closed else set()
    undoable_dc = [
        pid for pid, act, inp, _w, _d in tr.press_log
        if act == "day_closed" and inp.get("date") == day_date and pid not in undone_set
    ] if day_closed else []
    weights: dict[str, int] = {
        "child_absent": 5,
        "child_back": 5,
        "came": 4,
        "ride_today_other_run": 5,
        "ride_today_self": 4,
        "ride_today_fetched": 4,
        "ride_from_date_other_run": 4,
        "ride_from_date_self": 4,
        "ride_from_date_fetched": 3,
        "stop_today": 5,
        "stop_from_date": 4,
        "receiver_today": 5,
        "receiver_from_date": 4,
        "run_time_today": 5,
        "run_time_usual": 4,
        "run_van_today": 5,
        "run_van_usual": 4,
        "run_cancelled": 4,
        "list_handed": 8,
        "list_given_sent": 10 if active_today_handed else 1,
        "list_given_without_text": 8 if (cur_runs or gone_runs) else 1,
        "list_withdrawn": 8 if active_today_handed else 1,
        "driver_knows_issue": 9 if active_issues else 1,
        "driver_knows_no_text": 6,
        "undo": 7 if tr.last_own_press_id is not None else 1,
    }
    if period_changes:
        can_close = _open_span_can_close(tr, day_date) is not None
        closed_p = _closed_periods_list(tr, day_date)
        can_open = cur_period is None and day_idx >= 1
        # Avoid creating unbounded future-overlapping periods: period_open/again only when day_date is uncovered.
        weights.update({
            "period_close": 10 if (can_close and day_idx >= 1) else 0,
            "period_open_copy": 12 if (can_open and _latest_closed_period_before(tr, day_date) is not None) else 0,
            "period_open_no_copy": 12 if can_open else 0,
            "period_again": 12 if (cur_period is None and closed_p) else 0,
            "run_set_usual_period": 8 if (cur_period is not None and len(cur_runs) < len(RUN_IDS)) else (2 if cur_period is not None else 0),
            "ride_period_equal": 7 if (cur_period is not None and cur_runs) else 0,
            "ride_period_other": 7 if (cur_period is not None and cur_runs) else 0,
            "ride_period_empty_run": 7 if (cur_period is not None and cur_runs) else 0,
            "run_extra_today": 6 if (cur_period is not None and "r_extra" not in cur_runs) else 0,
        })
        if gone_runs:
            weights["list_given_without_text"] = 14
        if cur_period is None:
            for k in (
                "ride_from_date_other_run", "ride_from_date_self", "ride_from_date_fetched",
                "stop_from_date", "receiver_from_date", "run_time_usual", "run_van_usual",
            ):
                weights[k] = 0
    if day_closed:
        w_close = 0
        w_open = 0
        if day_idx >= 1 and not closed_now:
            w_close = 14 if (today_told_count > 0 or active_today_handed) else 8
        if day_idx >= 1 and closed_state in ("closed", "undecided"):
            w_open = 14
        weights.update({
            "day_close": w_close,
            "day_open": w_open,
            "undo_day_closed": 12 if undoable_dc else 0,
        })
        if closed_now and closed_canc:
            weights["list_given_without_text"] = max(weights["list_given_without_text"], 14)
    if last_kind == "undo":
        weights["undo"] = 1

    kind = rng.choices(kinds, weights=[weights[k] for k in kinds], k=1)[0]
    cid = rng.choice(child_ids)
    rid = rng.choice(list(cur_runs) if (period_changes and cur_runs) else list(RUN_IDS))
    future_date = rng.choice(mondays[day_idx:]) if not period_changes else day_date
    params: dict[str, Any] = {}

    if kind in ("child_absent", "child_back", "came"):
        params = {"child": cid}
    elif kind in ("ride_today_other_run", "ride_from_date_other_run"):
        target_run = rng.choice(list(cur_runs) if (period_changes and cur_runs) else list(RUN_IDS))
        params = {
            "child": cid,
            "run": target_run,
            "stop": rng.choice(STOPS),
            "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1),
            "from_date": future_date,
        }
    elif kind in ("ride_today_self", "ride_today_fetched", "ride_from_date_self", "ride_from_date_fetched"):
        params = {"child": cid, "from_date": future_date}
    elif kind in ("stop_today", "stop_from_date"):
        params = {"child": cid, "stop": rng.choice(STOPS), "from_date": future_date}
    elif kind in ("receiver_today", "receiver_from_date"):
        params = {
            "child": cid,
            "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1),
            "from_date": future_date,
        }
    elif kind in ("run_time_today", "run_time_usual"):
        leaves, ends = rng.choice(LEAVE_CHOICES)
        params = {"run": rid, "leaves": leaves, "ends": ends, "from_date": future_date}
    elif kind in ("run_van_today", "run_van_usual"):
        params = {"run": rid, "van": rng.choice(VANS), "from_date": future_date}
    elif kind == "run_cancelled":
        params = {"run": rid}
    elif kind == "list_handed":
        pool = list(cur_runs) if period_changes else list(RUN_IDS)
        if day_closed and closed_now:
            pool = list(closed_canc)
        if not pool:
            runs = []
        elif rng.random() < 0.7 or len(pool) == 1:
            runs = [rng.choice(pool)]
        else:
            runs = list(pool)
        params = {"runs": runs}
    elif kind in ("list_given_sent", "list_withdrawn"):
        if active_today_handed:
            pick = rng.choice(active_today_handed)
            params = {"issue_ref": pick}
        else:
            params = {"issue_ref": "missing"}
    elif kind == "list_given_without_text":
        if day_closed and closed_now and closed_canc:
            runs = [rng.choice(sorted(closed_canc))]
        elif period_changes and gone_runs and rng.random() < 0.65:
            runs = [rng.choice(sorted(gone_runs))]
        else:
            pool = list(cur_runs) if period_changes else list(RUN_IDS)
            if not pool:
                runs = []
            elif rng.random() < 0.75 or len(pool) == 1:
                runs = [rng.choice(pool)]
            else:
                runs = list(pool)
        params = {"runs": runs}
    elif kind == "driver_knows_issue":
        how = rng.choice(["he_answered", "i_called"])
        if active_issues:
            if active_today_handed and rng.random() < 0.55:
                iid = rng.choice(active_today_handed)
            else:
                iid = rng.choice(active_issues)
            iss = tr.issues[iid]
            run_pick = rng.choice(list(iss.runs.keys()))
            params = {"issue_ref": iid, "run": run_pick, "how": how}
        else:
            params = {"issue_ref": "missing", "run": rid, "how": how}
    elif kind == "driver_knows_no_text":
        pool = list(cur_runs) if period_changes else list(RUN_IDS)
        if not pool:
            runs = []
        elif rng.random() < 0.8 or len(pool) == 1:
            runs = [rng.choice(pool)]
        else:
            runs = list(pool)
        params = {"runs": runs, "how": rng.choice(["he_answered", "i_called"])}
    elif kind == "undo":
        params = {}
    elif kind == "period_close":
        info = _open_span_can_close(tr, day_date)
        if info is not None:
            pid_c, to_d, was_to = info
            params = {"period": pid_c, "to": to_d, "was": was_to}
        else:
            params = {"period": "missing"}
    elif kind == "period_open_copy":
        src = _latest_closed_period_before(tr, day_date)
        new_pid = _next_new_period_id(tr)
        params = {"period": new_pid, "title": f"plan_{new_pid}", "from": day_date, "to": None, "copy_runs_from": src}
    elif kind == "period_open_no_copy":
        new_pid = _next_new_period_id(tr)
        params = {"period": new_pid, "title": f"plan_{new_pid}", "from": day_date, "to": None, "copy_runs_from": None}
    elif kind == "period_again":
        closed_p = _closed_periods_list(tr, day_date)
        if closed_p:
            params = {"period": rng.choice(closed_p), "from": day_date, "to": None}
        else:
            params = {"period": "missing"}
    elif kind == "run_set_usual_period":
        missing = [r for r in RUN_IDS if r not in cur_runs]
        target_r = rng.choice(missing) if missing else rng.choice(RUN_IDS)
        van = "va" if target_r == "r1" else "vb"
        leaves, ends = ("15:50", "16:10") if target_r == "r1" else ("16:50", "17:10")
        if not missing:
            leaves, ends = rng.choice(LEAVE_CHOICES)
            van = rng.choice(VANS)
        params = {"period": cur_period, "run": target_r, "van": van, "leaves": leaves, "ends": ends, "from_date": day_date}
    elif kind == "ride_period_equal":
        # Copy a ride from the most recently closed period before day_date (preferring a child
        # not yet placed on a standing run) so new periods often match the old period (10c equal).
        cur_lists = tr.compute_lists(at_dt=tr.now_dt, target_date=day_date, usual_only=True)
        prev_pid = _latest_closed_period_before(tr, day_date)
        prev_by_per = tr._usual_ride_spans_by_period(at_dt=tr.now_dt)
        prev_rides: list[tuple[str, dict[str, Any]]] = []
        if prev_pid is not None:
            prev_day = _prev_day(day_date)
            for (p, c_id, w_way), spans in prev_by_per.items():
                if p == prev_pid and w_way == "home":
                    s = _pick_span(spans, prev_day)
                    if s is not None and s["mode"] == "run" and s["run"] in cur_runs:
                        prev_rides.append((c_id, s))
        missing_cands = [
            (c_id, s) for c_id, s in prev_rides
            if all(e[0] != c_id for e in cur_lists.get(s["run"], RunList(van="", leaves="", cancelled=False, entries=frozenset())).entries)
        ]
        if missing_cands:
            c_id, s = rng.choice(missing_cands)
            rk = s["receive"]
            params = {
                "child": c_id, "run": s["run"], "stop": s["stop"],
                "receive_kind": rk[0], "who": rk[1], "from_date": day_date,
            }
        elif prev_rides:
            c_id, s = rng.choice(prev_rides)
            rk = s["receive"]
            params = {
                "child": c_id, "run": s["run"], "stop": s["stop"],
                "receive_kind": rk[0], "who": rk[1], "from_date": day_date,
            }
        else:
            target_r = rng.choice(sorted(cur_runs)) if cur_runs else "r1"
            src_ur = [u for u in tr.base_academy["usual_rides"] if u["child"] == cid and u["way"] == "home"]
            if src_ur and src_ur[0]["run"] in cur_runs:
                u = src_ur[0]
                rk = _recv_key(u["receive"])
                params = {
                    "child": cid, "run": u["run"], "stop": u["stop"],
                    "receive_kind": rk[0], "who": rk[1], "from_date": day_date,
                }
            else:
                params = {"child": cid, "run": target_r, "stop": "st1", "receive_kind": "call", "guardian_idx": 0, "from_date": day_date}
    elif kind == "ride_period_other":
        target_r = rng.choice(sorted(cur_runs)) if cur_runs else "r1"
        params = {
            "child": cid, "run": target_r, "stop": rng.choice(STOPS),
            "receive_kind": rng.choice(["call", "alone", "not_known"]),
            "guardian_idx": rng.randint(0, 1), "from_date": day_date,
        }
    elif kind == "ride_period_empty_run":
        target_r = rng.choice(sorted(cur_runs)) if cur_runs else "r1"
        params = {"run": target_r, "from_date": day_date}
    elif kind == "run_extra_today":
        leaves, ends = rng.choice(LEAVE_CHOICES)
        params = {"run": "r_extra", "van": rng.choice(VANS), "leaves": leaves, "ends": ends}
    elif kind == "day_close":
        params = {"date": day_date, "state": "closed"}
    elif kind == "day_open":
        params = {"date": day_date, "state": "open"}
    elif kind == "undo_day_closed":
        params = {"target_press": undoable_dc[-1] if undoable_dc else "missing"}

    return StepSpec(day_date=day_date, at_time=at_time, kind=kind, params=params)


def _step_to_call(
    tr: WeekTracker,
    step: StepSpec,
    issue_id_map: dict[str, str],
) -> tuple[str, dict[str, Any], Any] | None:
    """Resolve a StepSpec into (action, input, was) using only Tracker state."""
    kind = step.kind
    p = step.params
    d = step.day_date

    if kind == "child_absent":
        return ("child_absent", {"child": p["child"], "date": d}, _current_presence(tr, d, p["child"]))
    if kind == "child_back":
        return ("child_back", {"child": p["child"], "date": d}, _current_presence(tr, d, p["child"]))
    if kind == "came":
        return ("came", {"child": p["child"], "date": d}, None)

    if kind in ("ride_today_other_run", "ride_from_date_other_run"):
        cid = p["child"]
        scope = "today" if kind == "ride_today_other_run" else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        gs = _child_guardians(tr, cid)
        rk = p["receive_kind"]
        if rk == "call":
            recv = {"kind": "call", "who": gs[p["guardian_idx"] % len(gs)]}
        else:
            recv = {"kind": rk}
        inp: dict[str, Any] = {
            "children": [cid], "way": "home", "mode": "run",
            "run": p["run"], "stop": p["stop"], "receive": recv,
            "scope": scope, "date": date_arg,
        }
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("ride_set", inp, [was_item])

    if kind in ("ride_today_self", "ride_today_fetched", "ride_from_date_self", "ride_from_date_fetched"):
        cid = p["child"]
        mode = "self" if "self" in kind else "fetched"
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        inp = {
            "children": [cid], "way": "home", "mode": mode,
            "scope": scope, "date": date_arg,
        }
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("ride_set", inp, [was_item])

    if kind in ("stop_today", "stop_from_date"):
        cid = p["child"]
        scope = "today" if kind == "stop_today" else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        inp = {
            "child": cid, "way": "home", "stop": p["stop"],
            "scope": scope, "date": date_arg,
        }
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("stop_set", inp, was_item["stop"])

    if kind in ("receiver_today", "receiver_from_date"):
        cid = p["child"]
        scope = "today" if kind == "receiver_today" else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        was_item = _exact_ride_was(tr, date_arg, cid, scope)
        gs = _child_guardians(tr, cid)
        rk = p["receive_kind"]
        if rk == "call":
            recv = {"kind": "call", "who": gs[p["guardian_idx"] % len(gs)]}
        else:
            recv = {"kind": rk}
        inp = {
            "child": cid, "way": "home", "receive": recv,
            "scope": scope, "date": date_arg,
        }
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("receiver_set", inp, was_item["receive"])

    if kind in ("run_time_today", "run_time_usual"):
        rid = p["run"]
        is_usual = (kind == "run_time_usual")
        date_arg = p["from_date"] if is_usual else d
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_arg, usual_only=is_usual)
        if rid not in cur_runs:
            return None
        cur_van, cur_leaves, cur_ends, cur_cancelled = cur_runs[rid]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {
            "run": rid, "kind": "usual" if is_usual else "time_today",
            "date": date_arg, "van": cur_van, "way": "home",
            "leaves": p["leaves"], "ends": p["ends"],
        }
        if is_usual:
            per = tr._period_of(date_arg, at_dt=tr.now_dt)
            if per is None:
                return None
            inp["period"] = per
            inp["weekday"] = WEEKDAY
        return ("run_set", inp, was)

    if kind in ("run_van_today", "run_van_usual"):
        rid = p["run"]
        is_usual = (kind == "run_van_usual")
        date_arg = p["from_date"] if is_usual else d
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_arg, usual_only=is_usual)
        if rid not in cur_runs:
            return None
        cur_van, cur_leaves, cur_ends, cur_cancelled = cur_runs[rid]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {
            "run": rid, "kind": "usual" if is_usual else "time_today",
            "date": date_arg, "van": p["van"], "way": "home",
            "leaves": cur_leaves, "ends": cur_ends,
        }
        if is_usual:
            per = tr._period_of(date_arg, at_dt=tr.now_dt)
            if per is None:
                return None
            inp["period"] = per
            inp["weekday"] = WEEKDAY
        return ("run_set", inp, was)

    if kind == "run_cancelled":
        rid = p["run"]
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        if rid not in cur_runs:
            return None
        cur_van, cur_leaves, cur_ends, cur_cancelled = cur_runs[rid]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {
            "run": rid, "kind": "cancelled", "date": d,
            "van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends,
        }
        return ("run_set", inp, was)

    if kind == "list_handed":
        if not p["runs"]:
            return None
        standing = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        gone = tr._gone_runs_on(tr.now_dt, d)
        closed_c = tr._closed_cancelled_runs_on(d, at_dt=tr.now_dt)
        runs_ok = [r for r in p["runs"] if r in standing or r in gone or r in closed_c]
        if not runs_ok:
            return None
        rm, ents = tr.issue_entries_input(runs_ok, date_str=d)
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
        if not p["runs"]:
            return None
        standing = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        gone = tr._gone_runs_on(tr.now_dt, d)
        closed_c = tr._closed_cancelled_runs_on(d, at_dt=tr.now_dt)
        runs_ok = [r for r in p["runs"] if r in standing or r in gone or r in closed_c]
        if not runs_ok:
            return None
        rm, ents = tr.issue_entries_input(runs_ok, date_str=d)
        return ("list_given", {"date": d, "runs": rm, "entries": ents, "without_text": True}, None)

    if kind == "driver_knows_issue":
        ref = issue_id_map.get(p["issue_ref"])
        if ref is None or ref not in tr.issues:
            return None
        return ("driver_knows", {"issue": ref, "run": p["run"], "how": p["how"]}, None)

    if kind == "driver_knows_no_text":
        if not p["runs"]:
            return None
        standing = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        gone = tr._gone_runs_on(tr.now_dt, d)
        closed_c = tr._closed_cancelled_runs_on(d, at_dt=tr.now_dt)
        runs_ok = [r for r in p["runs"] if r in standing or r in gone or r in closed_c]
        if not runs_ok:
            return None
        rm, ents = tr.issue_entries_input(runs_ok, date_str=d)
        return ("driver_knows", {"date": d, "runs": rm, "entries": ents, "how": p["how"]}, None)

    if kind == "undo":
        if tr.last_own_press_id is None:
            return None
        return ("undo", {"press": tr.last_own_press_id}, None)

    if kind == "period_close":
        if p.get("period") == "missing":
            return None
        return ("period_close", {"period": p["period"], "to": p["to"]}, p.get("was"))

    if kind == "period_open_copy":
        if p.get("copy_runs_from") is None:
            return None
        return (
            "period_open",
            {
                "period": p["period"], "title": p["title"],
                "from": p["from"], "to": p["to"],
                "copy_runs_from": p["copy_runs_from"],
            },
            None,
        )

    if kind == "period_open_no_copy":
        return (
            "period_open",
            {
                "period": p["period"], "title": p["title"],
                "from": p["from"], "to": p["to"],
                "copy_runs_from": None,
            },
            None,
        )

    if kind == "period_again":
        if p.get("period") == "missing":
            return None
        return ("period_again", {"period": p["period"], "from": p["from"], "to": p["to"]}, None)

    if kind == "run_set_usual_period":
        per = tr._period_of(p["from_date"], at_dt=tr.now_dt)
        if per is None:
            return None
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=p["from_date"], usual_only=True)
        was = None
        if p["run"] in cur_runs:
            cv, cl, ce, cc = cur_runs[p["run"]]
            was = {"van": cv, "way": "home", "leaves": cl, "ends": ce, "cancelled": cc}
        return (
            "run_set",
            {
                "run": p["run"], "kind": "usual", "date": p["from_date"],
                "van": p["van"], "way": "home", "leaves": p["leaves"], "ends": p["ends"],
                "period": per, "weekday": WEEKDAY,
            },
            was,
        )

    if kind in ("ride_period_equal", "ride_period_other"):
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=p["from_date"])
        if p["run"] not in cur_runs:
            return None
        cid = p["child"]
        was_item = _exact_ride_was(tr, p["from_date"], cid, "from_date")
        if p["receive_kind"] == "call":
            who = p.get("who")
            if not who:
                gs = _child_guardians(tr, cid)
                who = gs[p.get("guardian_idx", 0) % len(gs)]
            recv = {"kind": "call", "who": who}
        else:
            recv = {"kind": p["receive_kind"]}
        return (
            "ride_set",
            {
                "children": [cid], "way": "home", "mode": "run",
                "run": p["run"], "stop": p["stop"], "receive": recv,
                "scope": "from_date", "date": p["from_date"], "weekdays": [WEEKDAY],
            },
            [was_item],
        )

    if kind == "ride_period_empty_run":
        lists = tr.compute_lists(at_dt=tr.now_dt, target_date=p["from_date"], usual_only=True)
        rl = lists.get(p["run"])
        if rl is None or not rl.entries:
            return None
        cids = sorted(e[0] for e in rl.entries)
        was_items = [_exact_ride_was(tr, p["from_date"], c, "from_date") for c in cids]
        return (
            "ride_set",
            {
                "children": cids, "way": "home", "mode": "self",
                "scope": "from_date", "date": p["from_date"], "weekdays": [WEEKDAY],
            },
            was_items,
        )

    if kind == "run_extra_today":
        cur_runs = tr.compute_runs(at_dt=tr.now_dt, target_date=d)
        if p["run"] in cur_runs:
            return None
        return (
            "run_set",
            {
                "run": p["run"], "kind": "extra_run", "date": d,
                "van": p["van"], "way": "home", "leaves": p["leaves"], "ends": p["ends"],
            },
            None,
        )

    if kind == "day_close":
        target_d = p.get("date", d)
        was = tr._closed_state_at(target_d, at_dt=tr.now_dt)
        return ("day_closed", {"date": target_d, "state": "closed"}, was)

    if kind == "day_open":
        target_d = p.get("date", d)
        was = tr._closed_state_at(target_d, at_dt=tr.now_dt)
        return ("day_closed", {"date": target_d, "state": "open"}, was)

    if kind == "undo_day_closed":
        t_ref = p.get("target_press")
        if not t_ref or t_ref == "missing":
            return None
        actual_pid = issue_id_map.get(f"press:{t_ref}", t_ref)
        if actual_pid not in tr.press_by_id or actual_pid in tr._undone_by(tr.now_dt):
            return None
        return ("undo", {"press": actual_pid}, None)

    raise ValueError(f"unknown press kind: {kind}")


def _checkpoints_for_day(tr: WeekTracker, date_str: str) -> list[tuple[datetime, str]]:
    runs: dict[str, tuple[str, str]] = {
        rid: (vals[1], vals[2])
        for rid, vals in tr.compute_runs(at_dt=tr.now_dt, target_date=date_str).items()
    }
    for rid, (_van, leaves, ends) in tr._closed_cancelled_runs_on(date_str, at_dt=tr.now_dt).items():
        if rid not in runs:
            runs[rid] = (leaves, ends)
    for rid, (_van, leaves, ends) in tr._gone_runs_on(tr.now_dt, date_str).items():
        if rid not in runs:
            runs[rid] = (leaves, ends)
    cps: dict[datetime, list[str]] = {}
    for rid in sorted(runs):
        leaves, ends = runs[rid]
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


def _compare(
    tr: WeekTracker,
    date_str: str,
    label: str,
    stats: RunStats | None,
) -> list[dict[str, Any]]:
    st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{date_str}", None, role="head")
    if st != 200:
        raise AssertionError(f"GET /api/day/{date_str} returned HTTP {st}: {day}")
    p4 = stats.point4 if stats is not None else None
    p10 = stats.point10 if stats is not None else None
    p14 = stats.point14 if stats is not None else None
    expected = tr.expected_status_on(
        tr.now_dt, date_str, point4_counters=p4, point10_counters=p10, point14_counters=p14
    )
    actual_runs = {r["run"]: r for r in day["runs"]}
    actual_vg_by_run: dict[str, set[str]] = {}
    for a in day["attention"]:
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
            actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])
    diffs: list[dict[str, Any]] = []
    for rid in sorted(set(expected) | set(actual_runs)):
        if stats is not None:
            stats.comparisons += 1
        if rid not in expected:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "unexpected_run", "expected": False, "actual": True,
            })
            continue
        exp_needs, exp_has, exp_missed, exp_vg, place = expected[rid]
        if stats is not None and exp_needs:
            stats.expected_question += 1
        r = actual_runs.get(rid)
        if r is None:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "missing_run", "expected": True, "actual": False,
            })
            continue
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
                    stats.van_gone_children += len(exp_vg)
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


def _diff_signature(d: dict[str, Any]) -> tuple[Any, ...]:
    if d["field"] == "needs":
        return (d["field"], d["run"], tuple(d["expected"]), tuple(d["actual"]))
    if d["field"] == "van_gone":
        return (d["field"], d["run"], tuple(d["expected"]), tuple(d["actual"]))
    if d["field"] == "missed":
        return (d["field"], d["run"], d["expected"], d["actual"])
    if d["field"] == "has":
        exp_h = d["expected"]
        act_h = d["actual"]
        return (
            d["field"], d["run"],
            exp_h["from_date"] if exp_h else None,
            exp_h["van"] if exp_h else None,
            exp_h["leaves"] if exp_h else None,
            len(exp_h["entries"]) if exp_h else -1,
            act_h["from_date"] if act_h else None,
            act_h["van"] if act_h else None,
            act_h["leaves"] if act_h else None,
            len(act_h["entries"]) if act_h else -1,
        )
    return (d["field"], d["run"], d["expected"], d["actual"])


def replay_sequence(
    num_children: int,
    steps: list[StepSpec],
    *,
    service_kind: str = "fake",
    stats: RunStats | None = None,
    issue_id_map_out: dict[str, str] | None = None,
    period_changes: bool | None = None,
    closed_days: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    """Replay a sequence of StepSpecs across the Mondays on 'fake' or 'real'.

    Returns (diffs, executed_log) where each executed_log entry is
    (step, result_str, detail).
    """
    pc = _period_changes_enabled() if period_changes is None else period_changes
    base_mondays = list(_active_mondays(pc))
    step_days = sorted({s.day_date for s in steps if s.day_date not in base_mondays})
    mondays = sorted(set(base_mondays) | set(step_days))
    tr, close = _make_tracker(
        _make_weeks_academy(num_children, closed_days=closed_days),
        service_kind=service_kind,
        start_date=mondays[0],
        skip_validate=True,
    )
    try:
        # Map generated issue refs (from full run) to actual issue ids in this replay.
        issue_id_map: dict[str, str] = {}
        if issue_id_map_out is not None:
            issue_id_map = issue_id_map_out
        executed: list[tuple[StepSpec, str, str]] = []

        by_day: dict[str, list[StepSpec]] = {m: [] for m in mondays}
        for s in steps:
            by_day[s.day_date].append(s)

        for day_date in mondays:
            day_steps = sorted(by_day[day_date], key=lambda s: s.at_time)
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            done_cps: set[datetime] = set()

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
                    found.extend(_compare(tr, day_date, f"cp:{tag}", stats))
                    if found:
                        return found
                return found

            for step in day_steps:
                step_dt = _ts(f"{day_date}T{step.at_time}:00+09:00")
                diffs = _flush_cps_up_to(step_dt)
                if diffs:
                    return diffs, executed

                if step_dt > tr.now_dt:
                    tr.set_time(_iso(step_dt))
                call = _step_to_call(tr, step, issue_id_map)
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
                    if action == "list_handed":
                        orig_ref = step.params.get("created_ref")
                        if orig_ref is not None:
                            issue_id_map[orig_ref] = inp["issue"]
                        else:
                            issue_id_map[inp["issue"]] = inp["issue"]
                    elif action in ("list_given", "driver_knows") and "runs" in inp:
                        orig_ref = step.params.get("created_ref")
                        if orig_ref is not None:
                            issue_id_map[orig_ref] = pid
                        else:
                            issue_id_map[pid] = pid
                    elif action == "day_closed":
                        orig_pref = step.params.get("created_press_ref")
                        if orig_pref is not None:
                            issue_id_map[f"press:{orig_pref}"] = pid
                        else:
                            issue_id_map[f"press:{pid}"] = pid
                    if action == "undo":
                        t_rec = tr.press_by_id.get(inp["press"])
                        if t_rec is not None:
                            _record_undo_window(tr, t_rec, step_dt, stats)
                            if stats is not None and t_rec["action"] == "day_closed" and t_rec["input"].get("state") == "closed":
                                stats.point14["c_undo_closing"] = stats.point14.get("c_undo_closing", 0) + 1
                    tr.last_own_press_id = pid if ans.get("undo") else None
                    tr.accepted_presses.append(pid)
                    executed.append((step, "done", f"{action}({pid}) {inp}"))
                else:
                    if stats is not None:
                        stats.refused[step.kind] += 1
                    executed.append((step, f"{res}:{ans.get('code', '')}", f"{action} {inp}"))

                diffs = _compare(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return diffs, executed

            diffs = _flush_cps_up_to(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return diffs, executed

        return [], executed
    finally:
        close()


def generate_and_run_sequence(
    rng: random.Random,
    stats: RunStats,
    *,
    service_kind: str = "fake",
    period_changes: bool | None = None,
    day_closed: bool | None = None,
    closed_days_out: list[dict[str, Any]] | None = None,
) -> tuple[int, list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    pc = _period_changes_enabled() if period_changes is None else period_changes
    dc = _day_closed_enabled() if day_closed is None else day_closed
    mondays = _active_mondays(pc)
    num_children = rng.choice([3, 4])
    child_ids = [f"k{i}" for i in range(1, num_children + 1)]
    closed_days: list[dict[str, Any]] = []
    if dc:
        cand_days = list(mondays[1:])
        hol_closed, hol_undecided = rng.sample(cand_days, 2)
        closed_days = [
            {"date": hol_closed, "kind": "public_holiday", "state": "closed"},
            {"date": hol_undecided, "kind": "public_holiday", "state": "undecided"},
        ]
    if closed_days_out is not None:
        closed_days_out.extend(copy.deepcopy(closed_days))
    tr, close = _make_tracker(
        _make_weeks_academy(num_children, closed_days=closed_days),
        service_kind=service_kind,
        start_date=mondays[0],
        skip_validate=True,
    )
    try:
        issue_id_map: dict[str, str] = {}
        recorded_steps: list[StepSpec] = []
        executed: list[tuple[StepSpec, str, str]] = []

        for day_idx, day_date in enumerate(mondays):
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            n_presses = rng.randint(6, 14)
            # Minutes from 09:00 (540) to 18:00 (1080), sorted, distinct.
            mins = sorted(rng.sample(range(9 * 60, 18 * 60), n_presses))
            # Point 10e: occasionally inject a period change inside the last 20 minutes before departure.
            late_period_at: int | None = None
            if pc and day_idx >= 1 and rng.random() < 0.30:
                late_period_at = rng.randint(15 * 60 + 32, 15 * 60 + 48)
                mins = sorted(set(mins) | {late_period_at})
            # Point 14e: occasionally inject a day_closed press inside the 20m window or after departure.
            dc_inject_at: int | None = None
            if dc and day_idx >= 1 and rng.random() < 0.50:
                if rng.random() < 0.5:
                    dc_inject_at = rng.randint(15 * 60 + 32, 15 * 60 + 48)
                else:
                    dc_inject_at = rng.randint(15 * 60 + 52, 16 * 60 + 8)
                mins = sorted(set(mins) | {dc_inject_at})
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
                    found.extend(_compare(tr, day_date, f"cp:{tag}", stats))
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
                if dc_inject_at is not None and m == dc_inject_at:
                    c_state = tr._closed_state_at(day_date, at_dt=tr.now_dt)
                    if c_state in ("closed", "undecided"):
                        step = StepSpec(day_date=day_date, at_time=at_time, kind="day_open", params={"date": day_date, "state": "open"})
                    else:
                        step = StepSpec(day_date=day_date, at_time=at_time, kind="day_close", params={"date": day_date, "state": "closed"})
                elif late_period_at is not None and m == late_period_at:
                    close_info = _open_span_can_close(tr, day_date)
                    if close_info is not None:
                        pid_c, to_d, was_to = close_info
                        step = StepSpec(day_date=day_date, at_time=at_time, kind="period_close", params={"period": pid_c, "to": to_d, "was": was_to})
                    else:
                        closed_p = _closed_periods_list(tr, day_date)
                        if closed_p and rng.random() < 0.5:
                            step = StepSpec(day_date=day_date, at_time=at_time, kind="period_again", params={"period": rng.choice(closed_p), "from": day_date, "to": None})
                        else:
                            new_pid = _next_new_period_id(tr)
                            src = _latest_closed_period_before(tr, day_date)
                            use_copy = src is not None and rng.random() < 0.5
                            step = StepSpec(
                                day_date=day_date, at_time=at_time,
                                kind="period_open_copy" if use_copy else "period_open_no_copy",
                                params={"period": new_pid, "title": f"plan_{new_pid}", "from": day_date, "to": None, "copy_runs_from": src if use_copy else None},
                            )
                else:
                    step = _generate_step(
                        rng, tr, day_idx, day_date, at_time, child_ids,
                        last_kind=last_kind, period_changes=pc, day_closed=dc,
                    )
                call = _step_to_call(tr, step, issue_id_map)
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
                    if action == "list_handed":
                        step.params["created_ref"] = inp["issue"]
                        issue_id_map[inp["issue"]] = inp["issue"]
                    elif action in ("list_given", "driver_knows") and "runs" in inp:
                        step.params["created_ref"] = pid
                        issue_id_map[pid] = pid
                    elif action == "day_closed":
                        step.params["created_press_ref"] = pid
                        issue_id_map[f"press:{pid}"] = pid
                    if action == "undo":
                        t_rec = tr.press_by_id.get(inp["press"])
                        if t_rec is not None:
                            _record_undo_window(tr, t_rec, step_dt, stats)
                            if t_rec["action"] == "day_closed" and t_rec["input"].get("state") == "closed":
                                stats.point14["c_undo_closing"] = stats.point14.get("c_undo_closing", 0) + 1
                    tr.last_own_press_id = pid if ans.get("undo") else None
                    tr.accepted_presses.append(pid)
                    recorded_steps.append(step)
                    executed.append((step, "done", f"{action}({pid}) {inp}"))
                else:
                    stats.refused[step.kind] += 1
                    executed.append((step, f"{res}:{ans.get('code', '')}", f"{action} {inp}"))
                last_kind = step.kind

                diffs = _compare(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return num_children, recorded_steps, diffs, executed

            diffs = _flush_cps_up_to(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return num_children, recorded_steps, diffs, executed

        return num_children, recorded_steps, [], executed
    finally:
        close()


def shrink_sequence(
    num_children: int,
    steps: list[StepSpec],
    target_diff: dict[str, Any],
    *,
    service_kind: str = "fake",
    period_changes: bool | None = None,
    closed_days: list[dict[str, Any]] | None = None,
) -> tuple[list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    """Leave presses out as long as the exact same difference stays."""
    target_sig = _diff_signature(target_diff)
    cur = list(steps)
    cur_diffs = [target_diff]
    cur_exec: list[tuple[StepSpec, str, str]] = []

    def _keeps(cand: list[StepSpec]) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]] | None:
        diffs, ex = replay_sequence(
            num_children, cand, service_kind=service_kind, period_changes=period_changes, closed_days=closed_days
        )
        matched = [d for d in diffs if _diff_signature(d) == target_sig]
        return (matched, ex) if matched else None

    # Coarse-to-fine delta debugging: drop whole chunks before single presses.
    n = len(cur)
    chunk = max(1, n // 2)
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
        diffs, cur_exec = replay_sequence(
            num_children, cur, service_kind=service_kind, period_changes=period_changes, closed_days=closed_days
        )
        if diffs:
            cur_diffs = diffs
    return cur, cur_diffs, cur_exec


def _format_failure(
    service_kind: str,
    seed: int,
    seq_idx: int,
    num_children: int,
    short_steps: list[StepSpec],
    short_diffs: list[dict[str, Any]],
    short_exec: list[tuple[StepSpec, str, str]],
) -> str:
    lines = [
        f"DIFF [{service_kind}] seed={seed} seq={seq_idx} children={num_children} shortest_len={len(short_steps)}",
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


def _play_seq1(tr: WeekTracker) -> None:
    # list given; two weeks later: receiver of k3 for today "not known", undo of it, receiver of k3 from that day on "alone"
    tr.set_date("2027-02-01", "2027-02-01T10:54:00+09:00")
    rm, ents = tr.issue_entries_input(["r1", "r2"], date_str="2027-02-01")
    tr.send("list_given", {"date": "2027-02-01", "runs": rm, "entries": ents, "without_text": True}, press_id="p_0001")
    tr.set_date("2027-02-15", "2027-02-15T09:08:00+09:00")
    tr.send("receiver_set", {"child": "k3", "way": "home", "receive": {"kind": "not_known"}, "scope": "today", "date": "2027-02-15"}, was={"kind": "call", "who": "g3a"}, press_id="p_0002")
    tr.set_date("2027-02-15", "2027-02-15T09:53:00+09:00")
    tr.send("undo", {"press": "p_0002"}, press_id="p_0003")
    tr.set_date("2027-02-15", "2027-02-15T11:27:00+09:00")
    tr.send("receiver_set", {"child": "k3", "way": "home", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-02-15", "weekdays": [WEEKDAY]}, was={"kind": "call", "who": "g3a"}, press_id="p_0004")


def _play_seq2(tr: WeekTracker) -> None:
    # usual of r2 set to van va; text i1 with r1 and r2 (k3 on it) copied; driver knows i1 for r1;
    # k3 absent; r2 given without a text; a week later r2 goes with vb for that day only
    tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
    tr.send("run_set", {"run": "r2", "kind": "usual", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "16:50", "ends": "17:10", "period": PERIOD, "weekday": WEEKDAY}, was={"van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "cancelled": False})
    rm, ents = tr.issue_entries_input(["r1", "r2"], date_str="2027-02-01")
    tr.send("list_handed", {"issue": "i1", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t"})
    tr.set_date("2027-02-01", "2027-02-01T09:10:00+09:00")
    tr.send("driver_knows", {"issue": "i1", "run": "r1", "how": "i_called"})  # only van va knows i1
    tr.set_date("2027-02-01", "2027-02-01T09:20:00+09:00")
    tr.send("child_absent", {"child": "k3", "date": "2027-02-01"}, was="none")
    tr.set_date("2027-02-01", "2027-02-01T09:30:00+09:00")
    rm, ents = tr.issue_entries_input(["r2"], date_str="2027-02-01")
    tr.send("list_given", {"date": "2027-02-01", "runs": rm, "entries": ents, "without_text": True})
    tr.set_date("2027-02-08", "2027-02-08T10:00:00+09:00")
    tr.send("run_set", {"run": "r2", "kind": "time_today", "date": "2027-02-08", "van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10"}, was={"van": "va", "way": "home", "leaves": "16:50", "ends": "17:10", "cancelled": False})


def _play_seq3(tr: WeekTracker) -> None:
    # text i1 with r2 copied; r2 cancelled for that day; a week later "driver knows" i1 for r2
    tr.set_date("2027-02-01", "2027-02-01T10:17:00+09:00")
    rm, ents = tr.issue_entries_input(["r1", "r2"], date_str="2027-02-01")
    tr.send("list_handed", {"issue": "is_0001", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t_is_0001"})
    tr.set_date("2027-02-01", "2027-02-01T13:23:00+09:00")
    tr.send("run_set", {"run": "r2", "kind": "cancelled", "date": "2027-02-01", "van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10"}, was={"van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "cancelled": False})
    tr.set_date("2027-02-08", "2027-02-08T12:50:00+09:00")
    tr.send("driver_knows", {"issue": "is_0001", "run": "r2", "how": "i_called"})


def _play_seq4(tr: WeekTracker) -> None:
    # told r1 with k1 at st1; k1 from that day on at st2; text i2 copied; k1 absent;
    # r1 given without a text; i2 known; a week later the first and the third are pressed "known" once more
    tr.set_date("2027-02-01", "2027-02-01T11:42:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-01")
    p_first = tr.send("driver_knows", {"date": "2027-02-01", "runs": rm, "entries": ents, "how": "he_answered"})["press"]
    tr.set_date("2027-02-01", "2027-02-01T13:08:00+09:00")
    tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r1", "stop": "st2", "receive": {"kind": "call", "who": "g1b"}, "scope": "from_date", "date": "2027-02-01", "weekdays": [WEEKDAY]}, was=[{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}}])
    tr.set_date("2027-02-08", "2027-02-08T09:34:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-08")
    tr.send("list_handed", {"issue": "is_0002", "date": "2027-02-08", "runs": rm, "entries": ents, "text": "t_is_0002"})
    tr.set_date("2027-02-08", "2027-02-08T10:03:00+09:00")
    tr.send("child_absent", {"child": "k1", "date": "2027-02-08"}, was="none")
    tr.set_date("2027-02-08", "2027-02-08T15:28:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-08")
    p_third = tr.send("list_given", {"date": "2027-02-08", "runs": rm, "entries": ents, "without_text": True})["press"]
    tr.set_date("2027-02-08", "2027-02-08T16:27:00+09:00")
    tr.send("driver_knows", {"issue": "is_0002", "run": "r1", "how": "i_called"})
    tr.set_date("2027-02-15", "2027-02-15T11:48:00+09:00")
    tr.send("driver_knows", {"issue": p_first, "run": "r1", "how": "he_answered"})
    tr.set_date("2027-02-15", "2027-02-15T11:49:00+09:00")
    tr.send("driver_knows", {"issue": p_third, "run": "r1", "how": "he_answered"})


def _aimed_child_removed_kept_in_text_steps() -> list[StepSpec]:
    """Aimed sequence reaching point 4 line `child_removed_kept_in_text`."""
    return [
        # Week 1: driver learns k1 and k2 on usual of r1.
        StepSpec("2027-02-01", "10:00", "list_given_without_text", {"runs": ["r1"]}),
        # Week 2: k1 removed from usual (from_date self), temporarily put back on r1 today, then given.
        StepSpec("2027-02-08", "09:30", "ride_from_date_self", {"child": "k1", "from_date": "2027-02-08"}),
        StepSpec(
            "2027-02-08",
            "09:40",
            "ride_today_other_run",
            {"child": "k1", "run": "r1", "stop": "st1", "receive_kind": "call", "guardian_idx": 0, "from_date": "2027-02-08"},
        ),
        StepSpec("2027-02-08", "10:00", "list_given_without_text", {"runs": ["r1"]}),
    ]


def _aimed_old_list_equal_steps() -> list[StepSpec]:
    """Aimed sequence reaching point 10c line `c_old_list_equal_still_asks`."""
    return [
        StepSpec("2027-02-01", "10:00", "list_given_without_text", {"runs": ["r2"]}),
        StepSpec("2027-02-08", "09:00", "period_close", {"period": "p1", "to": "2027-02-07", "was": None}),
        StepSpec(
            "2027-02-08", "09:05", "period_open_copy",
            {"period": "p2", "title": "vac", "from": "2027-02-08", "to": None, "copy_runs_from": "p1"},
        ),
        StepSpec(
            "2027-02-08", "09:10", "ride_period_equal",
            {"child": "k3", "run": "r2", "stop": "st3", "receive_kind": "call", "who": "g3a", "from_date": "2027-02-08"},
        ),
    ]


def _play_seq5(tr: WeekTracker) -> None:
    # text i1 with r1 on va copied; r1 goes with vb today; driver knows i1 for r1
    tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
    rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-01")
    tr.send("list_handed", {"issue": "i1", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t1"})
    tr.set_date("2027-02-01", "2027-02-01T09:10:00+09:00")
    tr.send("run_set", {"run": "r1", "kind": "time_today", "date": "2027-02-01", "van": "vb", "way": "home", "leaves": "15:50", "ends": "16:10"}, was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False})
    tr.set_date("2027-02-01", "2027-02-01T09:20:00+09:00")
    tr.send("driver_knows", {"issue": "i1", "run": "r1", "how": "i_called"})


def _play_seq6(tr: WeekTracker) -> None:
    # text i1 with r2 on vb copied; usual of r2 set to va; r2 given without a text; then i1 given
    tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
    rm, ents = tr.issue_entries_input(["r2"], date_str="2027-02-01")
    tr.send("list_handed", {"issue": "i1", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t1"})
    tr.set_date("2027-02-01", "2027-02-01T09:10:00+09:00")
    tr.send("run_set", {"run": "r2", "kind": "usual", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "16:50", "ends": "17:10", "period": PERIOD, "weekday": WEEKDAY}, was={"van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "cancelled": False})
    tr.set_date("2027-02-01", "2027-02-01T09:20:00+09:00")
    rm, ents = tr.issue_entries_input(["r2"], date_str="2027-02-01")
    tr.send("list_given", {"date": "2027-02-01", "runs": rm, "entries": ents, "without_text": True}, press_id="p_no_text")
    tr.set_date("2027-02-01", "2027-02-01T09:30:00+09:00")
    tr.send("list_given", {"issues": ["i1"]})


class SixSequencesOracleTests(unittest.TestCase):
    """Pure oracle tests for all six sequences, without any service."""

    def test_seq1_oracle_undo_allows_later_from_date(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_seq1(tr)
        r2_list = tr.compute_lists(at_dt=tr.now_dt, target_date="2027-02-15")["r2"]
        k3 = next(e for e in r2_list.entries if e[0] == "k3")
        self.assertEqual(k3[2], ("alone", None))
        exp_needs, _exp_has = tr.expected_on(tr.now_dt, "2027-02-15")["r2"]
        self.assertEqual(exp_needs, {"give", "usual_changed"})

    def test_seq2_oracle_known_for_va_does_not_leak_to_vb(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_seq2(tr)
        exp_needs, exp_has = tr.expected_on(tr.now_dt, "2027-02-08")["r2"]
        self.assertIsNotNone(exp_has)
        assert exp_has is not None
        self.assertEqual([e[0] for e in exp_has[3]], [])
        self.assertIn("give", exp_needs)

    def test_seq3_oracle_cancelled_after_copy_still_teaches(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_seq3(tr)
        exp_needs, exp_has = tr.expected_on(tr.now_dt, "2027-02-08")["r2"]
        self.assertIsNotNone(exp_has)
        assert exp_has is not None
        self.assertEqual(exp_has[0], "2027-02-01")
        self.assertEqual(exp_has[1], "vb")
        self.assertEqual([e[0] for e in exp_has[3]], ["k3"])
        self.assertEqual(exp_needs, set())

    def test_seq4_oracle_reconfirm_keeps_st2(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_seq4(tr)
        exp_needs, exp_has = tr.expected_on(tr.now_dt, "2027-02-15")["r1"]
        self.assertIsNotNone(exp_has)
        assert exp_has is not None
        k1 = next(e for e in exp_has[3] if e[0] == "k1")
        self.assertEqual((k1[1], k1[2]), ("st2", ("call", "g1b")))
        self.assertEqual(exp_needs, set())

    def test_seq5_oracle_known_for_issue_van_not_current_van(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_seq5(tr)
        exp_needs_vb, exp_has_vb = tr.expected_on(tr.now_dt, "2027-02-01")["r1"]
        self.assertIsNone(exp_has_vb)
        self.assertEqual(exp_needs_vb, {"give"})
        # And on van va (next week when r1 is back on its usual van va), va's driver has i1.
        _exp_needs_va, exp_has_va = tr.expected_on(_ts("2027-02-08T09:00:00+09:00"), "2027-02-08")["r1"]
        self.assertIsNotNone(exp_has_va)
        assert exp_has_va is not None
        self.assertEqual(exp_has_va[1], "va")

    def test_seq6_oracle_older_copied_issue_given_later_moves_nothing(self) -> None:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none")
        self.assertIsNone(tr.svc)
        _play_seq6(tr)
        exp_needs, exp_has = tr.expected_on(tr.now_dt, "2027-02-01")["r2"]
        self.assertIsNotNone(exp_has)
        assert exp_has is not None
        self.assertEqual(exp_has[1], "va")
        self.assertEqual(exp_needs, set())


class TenPeriodSequencesOracleTests(unittest.TestCase):
    """Pure oracle tests for all ten rows of the table of point 10, without any service."""

    def _new_tr(self) -> WeekTracker:
        tr, _ = _make_tracker(_make_weeks_academy(3), service_kind="none", start_date="2027-02-01")
        self.assertIsNone(tr.svc)
        return tr

    def _give_r1(self, tr: WeekTracker, date_str: str, time_str: str = "10:00") -> None:
        tr.set_date(date_str, f"{date_str}T{time_str}:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=date_str)
        tr.send("list_given", {"date": date_str, "runs": rm, "entries": ents, "without_text": True})

    def _open_vac(
        self,
        tr: WeekTracker,
        *,
        vac_from: str = "2027-02-08",
        copy_runs: bool = True,
        vac_to: str | None = None,
    ) -> None:
        tr.send("period_close", {"period": "p1", "to": _prev_day(vac_from)})
        tr.send(
            "period_open",
            {
                "period": "p2", "title": "vac", "from": vac_from, "to": vac_to,
                "copy_runs_from": "p1" if copy_runs else None,
            },
        )

    def _set_vac_r1_k3(self, tr: WeekTracker, vac_from: str = "2027-02-08") -> None:
        tr.send(
            "run_set",
            {
                "run": "r1", "kind": "usual", "date": vac_from,
                "van": "va", "way": "home", "leaves": "14:00", "ends": "14:20",
                "period": "p2", "weekday": WEEKDAY,
            },
        )
        tr.send(
            "ride_set",
            {
                "children": ["k3"], "way": "home", "mode": "run",
                "run": "r1", "stop": "st3", "receive": {"kind": "call", "who": "g3a"},
                "scope": "from_date", "date": vac_from, "weekdays": [WEEKDAY],
            },
        )

    def test_p10_row01_vac_told_then_term_again(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        self._set_vac_r1_k3(tr, "2027-02-08")
        self._give_r1(tr, "2027-02-08")
        tr.set_date("2027-02-15", "2027-02-15T09:00:00+09:00")
        tr.send("period_close", {"period": "p2", "to": "2027-02-14"})
        tr.send("period_again", {"period": "p1", "from": "2027-02-15", "to": None})
        needs, has = tr.expected_on(tr.now_dt, "2027-02-15")["r1"]
        self.assertEqual(needs, {"give"})
        self.assertIsNone(has)
        self._give_r1(tr, "2027-02-15")
        needs_after, _has_after = tr.expected_on(tr.now_dt, "2027-02-15")["r1"]
        self.assertEqual(needs_after, set())
        needs_next, _has_next = tr.expected_on(_ts("2027-02-22T09:00:00+09:00"), "2027-02-22")["r1"]
        self.assertEqual(needs_next, set())

    def test_p10_row02_vac_not_told_term_stays_quiet(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        self._set_vac_r1_k3(tr, "2027-02-08")
        # No list given in vacation.
        tr.set_date("2027-02-15", "2027-02-15T09:00:00+09:00")
        tr.send("period_close", {"period": "p2", "to": "2027-02-14"})
        tr.send("period_again", {"period": "p1", "from": "2027-02-15", "to": None})
        needs, has = tr.expected_on(tr.now_dt, "2027-02-15")["r1"]
        self.assertEqual(needs, set())
        self.assertIsNotNone(has)

    def test_p10_row03_vac_only_cancelled_today_term_stays_quiet(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        self._set_vac_r1_k3(tr, "2027-02-08")
        tr.send("run_set", {"run": "r1", "kind": "cancelled", "date": "2027-02-08", "van": "va", "way": "home", "leaves": "14:00", "ends": "14:20"})
        self._give_r1(tr, "2027-02-08")
        tr.set_date("2027-02-15", "2027-02-15T09:00:00+09:00")
        tr.send("period_close", {"period": "p2", "to": "2027-02-14"})
        tr.send("period_again", {"period": "p1", "from": "2027-02-15", "to": None})
        needs, has = tr.expected_on(tr.now_dt, "2027-02-15")["r1"]
        self.assertEqual(needs, set())
        self.assertIsNotNone(has)

    def test_p10_row04_vac_same_runs_nobody_rides_r1(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        needs, has = tr.expected_on(tr.now_dt, "2027-02-08")["r1"]
        self.assertEqual(needs, {"give"})
        self.assertIsNone(has)
        self.assertEqual(tr.compute_lists(at_dt=tr.now_dt, target_date="2027-02-08")["r1"].entries, frozenset())
        self._give_r1(tr, "2027-02-08")
        needs_after, _ = tr.expected_on(tr.now_dt, "2027-02-08")["r1"]
        self.assertEqual(needs_after, set())
        needs_next, _ = tr.expected_on(_ts("2027-02-15T09:00:00+09:00"), "2027-02-15")["r1"]
        self.assertEqual(needs_next, set())

    def test_p10_row05_vac_without_r1_cancelled_then_gone(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=False)
        status = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertIn("r1", status)
        self.assertEqual(status["r1"][0], {"give"})
        self.assertIsNone(status["r1"][1])
        self._give_r1(tr, "2027-02-08")
        needs_after, _ = tr.expected_on(tr.now_dt, "2027-02-08")["r1"]
        self.assertEqual(needs_after, set())
        status_next = tr.expected_status_on(_ts("2027-02-15T09:00:00+09:00"), "2027-02-15")
        self.assertNotIn("r1", status_next)

    def test_p10_row06_term_closed_no_period_follows(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        tr.send("period_close", {"period": "p1", "to": "2027-02-07"})
        status = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertIn("r1", status)
        self.assertEqual(status["r1"][0], {"give"})
        self.assertIsNone(status["r1"][1])

    def test_p10_row07_vac_list_equals_term_asks_once(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        for cid, stop, who in (("k1", "st1", "g1a"), ("k2", "st2", "g2a")):
            tr.send(
                "ride_set",
                {
                    "children": [cid], "way": "home", "mode": "run",
                    "run": "r1", "stop": stop, "receive": {"kind": "call", "who": who},
                    "scope": "from_date", "date": "2027-02-08", "weekdays": [WEEKDAY],
                },
            )
        needs, has = tr.expected_on(tr.now_dt, "2027-02-08")["r1"]
        self.assertEqual(needs, {"give"})
        self.assertIsNone(has)
        self._give_r1(tr, "2027-02-08")
        needs_after, _ = tr.expected_on(tr.now_dt, "2027-02-08")["r1"]
        self.assertEqual(needs_after, set())

    def test_p10_row08_term_vac_term_with_k1_absent_then_next_mon(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        self._set_vac_r1_k3(tr, "2027-02-08")
        self._give_r1(tr, "2027-02-08")
        tr.set_date("2027-02-15", "2027-02-15T09:00:00+09:00")
        tr.send("period_close", {"period": "p2", "to": "2027-02-14"})
        tr.send("period_again", {"period": "p1", "from": "2027-02-15", "to": None})
        tr.send("child_absent", {"child": "k1", "date": "2027-02-15"}, was="none")
        self._give_r1(tr, "2027-02-15")
        needs_next, has_next = tr.expected_on(_ts("2027-02-22T09:00:00+09:00"), "2027-02-22")["r1"]
        self.assertEqual(needs_next, {"give", "usual_changed"})
        self.assertIsNotNone(has_next)
        assert has_next is not None
        self.assertEqual([e[0] for e in has_next[3]], ["k2"])

    def test_p10_row09_vac_cancelled_today_then_nobody_rides_r1(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01")
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        tr.send("run_set", {"run": "r1", "kind": "cancelled", "date": "2027-02-08", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"})
        self._give_r1(tr, "2027-02-08")
        needs_next, has_next = tr.expected_on(_ts("2027-02-15T09:00:00+09:00"), "2027-02-15")["r1"]
        self.assertEqual(needs_next, {"give"})
        self.assertIsNone(has_next)

    def test_p10_row10_extra_run_never_stands_in_vac(self) -> None:
        tr = self._new_tr()
        tr.set_date("2027-02-01", "2027-02-01T09:00:00+09:00")
        tr.send("run_set", {"run": "r_extra", "kind": "extra_run", "date": "2027-02-01", "van": "va", "way": "home", "leaves": "17:30", "ends": "17:50"})
        tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r_extra", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}, "scope": "today", "date": "2027-02-01"})
        rm, ents = tr.issue_entries_input(["r_extra"], date_str="2027-02-01")
        tr.send("list_given", {"date": "2027-02-01", "runs": rm, "entries": ents, "without_text": True})
        tr.set_date("2027-02-08", "2027-02-08T09:00:00+09:00")
        self._open_vac(tr, vac_from="2027-02-08", copy_runs=True)
        status = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertNotIn("r_extra", status)


class Point14OracleTests(unittest.TestCase):
    """Pure oracle tests for all parts (a, b, c, d, e) and undos of point 14, without any service."""

    def _new_tr(self, closed_days: list[dict[str, Any]] | None = None) -> WeekTracker:
        tr, _ = _make_tracker(
            _make_weeks_academy(3, closed_days=closed_days), service_kind="none", start_date="2027-02-01"
        )
        self.assertIsNone(tr.svc)
        return tr

    def _give_r1(self, tr: WeekTracker, date_str: str, time_str: str = "12:00") -> str:
        tr.set_date(date_str, f"{date_str}T{time_str}:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=date_str)
        ans = tr.send("list_given", {"date": date_str, "runs": rm, "entries": ents, "without_text": True})
        return ans["press"]

    def test_p14a_closed_after_given_stands_cancelled(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01", "12:00")
        tr.set_time("2027-02-01T13:00:00+09:00")
        tr.send("day_closed", {"date": "2027-02-01", "state": "closed"}, was=None)
        st = tr.expected_status_on(tr.now_dt, "2027-02-01")
        self.assertIn("r1", st)
        self.assertEqual(st["r1"][0], {"give"})
        self.assertNotIn("r2", st)

    def test_p14a_closed_after_copied_stands_cancelled(self) -> None:
        tr = self._new_tr()
        tr.set_date("2027-02-01", "2027-02-01T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str="2027-02-01")
        tr.send("list_handed", {"issue": "i1", "date": "2027-02-01", "runs": rm, "entries": ents, "text": "t"})
        tr.set_time("2027-02-01T13:00:00+09:00")
        tr.send("day_closed", {"date": "2027-02-01", "state": "closed"}, was=None)
        st = tr.expected_status_on(tr.now_dt, "2027-02-01")
        self.assertIn("r1", st)
        self.assertEqual(st["r1"][0], {"give"})

    def test_p14b_closed_nothing_told_today_quiet(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01", "12:00")
        tr.set_date("2027-02-08", "2027-02-08T13:00:00+09:00")
        tr.send("day_closed", {"date": "2027-02-08", "state": "closed"}, was=None)
        st = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertEqual(st, {})

    def test_p14c_open_closed_resets_has_and_asks_give(self) -> None:
        tr = self._new_tr([{"date": "2027-02-08", "kind": "public_holiday", "state": "closed"}])
        self._give_r1(tr, "2027-02-01", "12:00")
        tr.set_date("2027-02-08", "2027-02-08T12:00:00+09:00")
        tr.send("day_closed", {"date": "2027-02-08", "state": "open"}, was="closed")
        st = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertEqual(st["r1"][0], {"give"})
        self.assertIsNone(st["r1"][1])

    def test_p14c_undo_closing_restores_usual(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01", "12:00")
        tr.set_date("2027-02-08", "2027-02-08T12:00:00+09:00")
        p_cls = tr.send("day_closed", {"date": "2027-02-08", "state": "closed"}, was=None)["press"]
        tr.set_time("2027-02-08T12:10:00+09:00")
        tr.send("undo", {"press": p_cls})
        st = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertEqual(st["r1"][0], set())
        self.assertIsNotNone(st["r1"][1])

    def test_p14d_told_on_closed_teaches_nothing_and_does_not_break_period(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01", "12:00")
        self._give_r1(tr, "2027-02-08", "12:00")
        tr.set_time("2027-02-08T13:00:00+09:00")
        tr.send("day_closed", {"date": "2027-02-08", "state": "closed"}, was=None)
        self._give_r1(tr, "2027-02-08", "13:05")
        st = tr.expected_status_on(_ts("2027-02-15T12:00:00+09:00"), "2027-02-15")
        self.assertEqual(st["r1"][0], set())
        self.assertIsNotNone(st["r1"][1])
        self.assertEqual(sorted(e[0] for e in st["r1"][1][3]), ["k1", "k2"])

    def test_p14e_open_late_and_after_departure(self) -> None:
        tr = self._new_tr([{"date": "2027-02-08", "kind": "public_holiday", "state": "closed"}])
        self._give_r1(tr, "2027-02-01", "12:00")
        tr.set_date("2027-02-08", "2027-02-08T15:35:00+09:00")
        tr.send("day_closed", {"date": "2027-02-08", "state": "open"}, was="closed")
        st_late = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertEqual(st_late["r1"][0], {"give", "ask_driver"})

        tr2 = self._new_tr([{"date": "2027-02-08", "kind": "public_holiday", "state": "closed"}])
        self._give_r1(tr2, "2027-02-01", "12:00")
        tr2.set_date("2027-02-08", "2027-02-08T15:55:00+09:00")
        tr2.send("day_closed", {"date": "2027-02-08", "state": "open"}, was="closed")
        st_after = tr2.expected_status_on(tr2.now_dt, "2027-02-08")
        self.assertEqual(st_after["r1"][0], {"give", "ask_driver"})
        self.assertFalse(st_after["r1"][2])  # missed=False (closed at departure)
        self.assertEqual(st_after["r1"][3], frozenset({"k1", "k2"}))  # van_gone

    def test_p14e_undo_closing_after_departure_no_van_gone(self) -> None:
        tr = self._new_tr()
        self._give_r1(tr, "2027-02-01", "12:00")
        tr.set_date("2027-02-08", "2027-02-08T12:00:00+09:00")
        p_cls = tr.send("day_closed", {"date": "2027-02-08", "state": "closed"}, was=None)["press"]
        tr.set_time("2027-02-08T15:55:00+09:00")
        tr.send("undo", {"press": p_cls})
        st = tr.expected_status_on(tr.now_dt, "2027-02-08")
        self.assertEqual(st["r1"][3], frozenset())  # undone closing counts as open at departure -> no van_gone


class WeeksAtRandomTests(unittest.TestCase):
    def _run_random_for_service(
        self, service_kind: str, sequences: int, *, require_all_point4: bool = True
    ) -> None:
        pc = _period_changes_enabled()
        dc = _day_closed_enabled()
        active_kinds = _active_press_kinds(pc, dc)
        seed_env = os.environ.get("WEEKS_SEED")
        seed = int(seed_env) if seed_env is not None else 20270201
        rng = random.Random(seed)
        stats = RunStats()

        print(
            f"\n[{service_kind}] WEEKS_SEED={seed} sequences={sequences} "
            f"period_changes={int(pc)} day_closed={int(dc)} mondays={len(_active_mondays(pc))}"
        )

        found_by_sig: dict[tuple[Any, ...], str] = {}
        diff_counts: dict[tuple[Any, ...], int] = {}
        for seq_idx in range(sequences):
            cd_out: list[dict[str, Any]] = []
            num_children, steps, diffs, _exec = generate_and_run_sequence(
                rng, stats, service_kind=service_kind, period_changes=pc, day_closed=dc, closed_days_out=cd_out
            )
            if diffs:
                sig = _diff_signature(diffs[0])
                diff_counts[sig] = diff_counts.get(sig, 0) + 1
                if sig not in found_by_sig:
                    short_steps, short_diffs, short_exec = shrink_sequence(
                        num_children, steps, diffs[0], service_kind=service_kind, period_changes=pc, closed_days=cd_out
                    )
                    found_by_sig[sig] = _format_failure(
                        service_kind, seed, seq_idx, num_children, short_steps, short_diffs, short_exec
                    )

        print(f"[{service_kind}] Comparisons: {stats.comparisons}")
        print(f"[{service_kind}] Expected a question: {stats.expected_question}")
        print(
            f"[{service_kind}] Missed checks (at/after departure): {stats.missed_checks} "
            f"(missed=True: {stats.missed_true})"
        )
        print(
            f"[{service_kind}] Van-gone checks (at/after departure): {stats.van_gone_checks} "
            f"(runs with van_gone: {stats.van_gone_true}, children: {stats.van_gone_children})"
        )
        if require_all_point4:
            random_crkit = stats.point4.get("child_removed_kept_in_text", 0)
            aimed_stats = RunStats()
            aimed_steps = _aimed_child_removed_kept_in_text_steps()
            aimed_diffs, aimed_exec = replay_sequence(
                3, aimed_steps, service_kind=service_kind, stats=aimed_stats, period_changes=pc
            )
            if aimed_diffs:
                sig = _diff_signature(aimed_diffs[0])
                diff_counts[sig] = diff_counts.get(sig, 0) + 1
                if sig not in found_by_sig:
                    found_by_sig[sig] = _format_failure(
                        service_kind, seed, -1, 3, aimed_steps, aimed_diffs, aimed_exec
                    )
            for k, v in aimed_stats.point4.items():
                stats.point4[k] = stats.point4.get(k, 0) + v
            for k, v in aimed_stats.point10.items():
                stats.point10[k] = stats.point10.get(k, 0) + v
            stats.comparisons += aimed_stats.comparisons
            stats.missed_checks += aimed_stats.missed_checks
            stats.missed_true += aimed_stats.missed_true
            stats.van_gone_checks += aimed_stats.van_gone_checks
            stats.van_gone_true += aimed_stats.van_gone_true
            stats.van_gone_children += aimed_stats.van_gone_children
            print(
                f"[{service_kind}] Aimed child_removed_kept_in_text: random={random_crkit}, "
                f"aimed={aimed_stats.point4.get('child_removed_kept_in_text', 0)}"
            )
            if pc:
                random_oleq = stats.point10.get("c_old_list_equal_still_asks", 0)
                aimed_p10_stats = RunStats()
                aimed_p10_steps = _aimed_old_list_equal_steps()
                aimed_p10_diffs, aimed_p10_exec = replay_sequence(
                    3, aimed_p10_steps, service_kind=service_kind, stats=aimed_p10_stats, period_changes=pc
                )
                if aimed_p10_diffs:
                    sig = _diff_signature(aimed_p10_diffs[0])
                    diff_counts[sig] = diff_counts.get(sig, 0) + 1
                    if sig not in found_by_sig:
                        found_by_sig[sig] = _format_failure(
                            service_kind, seed, -2, 3, aimed_p10_steps, aimed_p10_diffs, aimed_p10_exec
                        )
                for k, v in aimed_p10_stats.point10.items():
                    stats.point10[k] = stats.point10.get(k, 0) + v
                stats.comparisons += aimed_p10_stats.comparisons
                stats.missed_checks += aimed_p10_stats.missed_checks
                stats.missed_true += aimed_p10_stats.missed_true
                stats.van_gone_checks += aimed_p10_stats.van_gone_checks
                stats.van_gone_true += aimed_p10_stats.van_gone_true
                stats.van_gone_children += aimed_p10_stats.van_gone_children
                print(
                    f"[{service_kind}] Aimed c_old_list_equal_still_asks: random={random_oleq}, "
                    f"aimed={aimed_p10_stats.point10.get('c_old_list_equal_still_asks', 0)}"
                )
        print(f"[{service_kind}] Undo window counts:")
        for cat in ("child", "run_today", "usual_from_date", "day_closed"):
            for win in ("before_cutoff", "between_cutoff_and_departure", "after_departure"):
                key = f"{cat}:{win}"
                print(f"  {key:<48} {stats.undo_windows.get(key, 0):5d}")
        print(f"[{service_kind}] Press counts (accepted / refused):")
        never_accepted = []
        for k in active_kinds:
            acc = stats.accepted[k]
            ref = stats.refused[k]
            print(f"  {k:<26} {acc:5d} / {ref:5d}")
            if acc == 0:
                never_accepted.append(k)

        print(f"[{service_kind}] Point 4 decisive counts:")
        zero_p4 = []
        for k in POINT4_LINES:
            cnt = stats.point4.get(k, 0)
            print(f"  {k:<32} {cnt:6d}")
            if cnt == 0:
                zero_p4.append(k)
        extra_p4 = sorted(k for k in stats.point4 if k not in POINT4_LINES)
        if extra_p4:
            print(f"[{service_kind}] Point 4 extra breakdown:")
            for k in extra_p4:
                print(f"  {k:<32} {stats.point4[k]:6d}")

        print(f"[{service_kind}] Point 10 coverage counts:")
        zero_p10 = []
        for k in POINT10_LINES:
            cnt = stats.point10.get(k, 0)
            print(f"  {k:<32} {cnt:6d}")
            if cnt == 0:
                zero_p10.append(k)

        print(f"[{service_kind}] Point 14 coverage counts:")
        zero_p14 = []
        for k in POINT14_LINES:
            cnt = stats.point14.get(k, 0)
            print(f"  {k:<32} {cnt:6d}")
            if cnt == 0:
                zero_p14.append(k)

        failures: list[str] = []
        if found_by_sig:
            total_diff_seqs = sum(diff_counts.values())
            print(f"[{service_kind}] Distinct diff signatures: {len(found_by_sig)} (in {total_diff_seqs}/{sequences} sequences)")
            for sig, text in found_by_sig.items():
                print(f"\n[{diff_counts[sig]}x] {text}")
            failures.append(
                f"{len(found_by_sig)} distinct difference signature(s) across {total_diff_seqs}/{sequences} sequences (seed={seed})"
            )

        if never_accepted:
            failures.append(f"press kind(s) never accepted: {', '.join(never_accepted)}")
        if require_all_point4 and zero_p4:
            failures.append(f"point 4 line(s) never decisive: {', '.join(zero_p4)}")
        if pc and require_all_point4 and zero_p10:
            failures.append(f"point 10 line(s) never reached: {', '.join(zero_p10)}")
        if dc and require_all_point4 and zero_p14:
            failures.append(f"point 14 line(s) never reached: {', '.join(zero_p14)}")

        if failures:
            self.fail(f"[{service_kind}] " + "; ".join(failures))

    def test_four_weeks_at_random_fake(self) -> None:
        sequences = int(os.environ.get("WEEKS_SEQUENCES", "60"))
        self._run_random_for_service("fake", sequences, require_all_point4=True)

    def test_four_weeks_at_random_real(self) -> None:
        sequences = int(os.environ.get("WEEKS_REAL_SEQUENCES", "15"))
        self._run_random_for_service("real", sequences, require_all_point4=False)


class KnownProgramBugsTests(unittest.TestCase):
    """The six rule sequences played against BOTH services (fake and real PG)."""

    def _for_both(self, check: Callable[[str, WeekTracker], None]) -> None:
        for service_kind in ("fake", "real"):
            with self.subTest(service=service_kind):
                tr, close = _make_tracker(
                    _make_weeks_academy(3), service_kind=service_kind, start_date=MONDAYS[0]
                )
                try:
                    check(service_kind, tr)
                finally:
                    close()

    def test_seq1_undo_overrides_later_from_date(self) -> None:
        def _check(_sk: str, tr: WeekTracker) -> None:
            _play_seq1(tr)
            st, day = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-15", None, role="head")
            self.assertEqual(st, 200)
            r2 = next(r for r in day["runs"] if r["run"] == "r2")
            self.assertEqual(
                [e["receive"]["kind"] for e in r2["entries"]],
                ["alone"],
                f"r2 kept stale receiver after undo + from_date: {r2['entries']}",
            )
            self.assertEqual(set(r2["needs"]) - EXCLUDED_NEEDS, {"give", "usual_changed"})

        self._for_both(_check)

    def test_seq2_cross_van_driver_knows_leak(self) -> None:
        def _check(_sk: str, tr: WeekTracker) -> None:
            _play_seq2(tr)
            st, day = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-08", None, role="head")
            self.assertEqual(st, 200)
            r2 = next(r for r in day["runs"] if r["run"] == "r2")
            self.assertEqual(
                [e["child"] for e in r2["has"]["entries"]],
                [],
                f"van vb inherited va's driver_knows child k3: {r2['has']}",
            )

        self._for_both(_check)

    def test_seq3_cancelled_day_handed_list_leaks_next_week(self) -> None:
        def _check(_sk: str, tr: WeekTracker) -> None:
            _play_seq3(tr)
            st, day = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-08", None, role="head")
            self.assertEqual(st, 200)
            r2 = next(r for r in day["runs"] if r["run"] == "r2")
            self.assertIsNotNone(r2["has"], "he read r2 as usual before cancellation: he must have it")
            self.assertEqual([e["child"] for e in r2["has"]["entries"]], ["k3"])
            self.assertEqual(set(r2["needs"]) - EXCLUDED_NEEDS, set())

        self._for_both(_check)

    def test_seq4_reconfirmed_issue_keeps_st2(self) -> None:
        def _check(_sk: str, tr: WeekTracker) -> None:
            _play_seq4(tr)
            st, day = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-15", None, role="head")
            self.assertEqual(st, 200)
            r1 = next(r for r in day["runs"] if r["run"] == "r1")
            k1 = next(e for e in r1["has"]["entries"] if e["child"] == "k1")
            self.assertEqual(
                (k1["stop"]["id"], _recv_key(k1["receive"])),
                ("st2", ("call", "g1b")),
                f"re-confirming p_0001 and p_0005 reverted k1: {k1}",
            )

        self._for_both(_check)

    def test_seq5_known_for_issue_van_not_current_van(self) -> None:
        def _check(_sk: str, tr: WeekTracker) -> None:
            _play_seq5(tr)
            st, day = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            self.assertEqual(st, 200)
            r1 = next(r for r in day["runs"] if r["run"] == "r1")
            self.assertIsNone(r1["has"], f"vb's driver should have nothing of i1: {r1['has']}")
            self.assertEqual(set(r1["needs"]) - EXCLUDED_NEEDS, {"give"})

        self._for_both(_check)

    def test_seq6_older_copied_issue_given_later_moves_nothing(self) -> None:
        def _check(_sk: str, tr: WeekTracker) -> None:
            _play_seq6(tr)
            st, day = tr.svc.request(DEVICE, "GET", "/api/day/2027-02-01", None, role="head")
            self.assertEqual(st, 200)
            r2 = next(r for r in day["runs"] if r["run"] == "r2")
            self.assertIsNotNone(r2["has"])
            self.assertEqual(r2["has"]["van"], "va", f"older i1 moved has: {r2['has']}")
            self.assertEqual(set(r2["needs"]) - EXCLUDED_NEEDS, set())

        self._for_both(_check)


if __name__ == "__main__":
    unittest.main()
