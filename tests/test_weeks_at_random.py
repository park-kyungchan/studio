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
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin
from tests.pg import Cluster
from tests.test_table import (
    DEVICE,
    EXCLUDED_NEEDS,
    KST,
    PERIOD,
    POINT4_LINES,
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

MONDAYS: tuple[str, ...] = (
    "2027-02-01",
    "2027-02-08",
    "2027-02-15",
    "2027-02-22",
)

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

PRESS_KINDS: tuple[str, ...] = (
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


def _make_weeks_academy(num_children: int) -> dict[str, Any]:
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
        "closed_days": [],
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
        svc = StoreService(self.svc_dsn, must_not_undo_path=self.mnu)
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
        svc = FakeService(copy.deepcopy(academy), t0)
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
            fake = FakeService(copy.deepcopy(academy), t0)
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

    def compute_runs(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, tuple[str, str, str, bool]]:
        acad = copy.deepcopy(self.base_academy)
        run_spans: dict[str, list[dict[str, Any]]] = {
            r["run"]: [{"from": r["from"], "to": r["to"], "van": r["van"], "leaves": r["leaves"], "ends": r["ends"]}]
            for r in acad["runs"]
        }
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        today_changes: list[dict[str, Any]] = []
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "run_set":
                if inp["kind"] == "usual":
                    rid = inp["run"]
                    spans = run_spans.get(rid, [])
                    def _mk_run(_cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                        return {"van": _i["van"], "leaves": _i["leaves"], "ends": _i["ends"] or "16:30"}
                    run_spans[rid] = _split_span_list(spans, inp["date"], _mk_run)
                elif (not usual_only) and inp["date"] == target_date:
                    today_changes.append(inp)
        runs: dict[str, tuple[str, str, str, bool]] = {}
        for rid, spans in run_spans.items():
            s = _pick_span(spans, target_date)
            if s is not None:
                runs[rid] = (s["van"], s["leaves"], s["ends"] or "16:30", False)
        for inp in today_changes:
            runs[inp["run"]] = (inp["van"], inp["leaves"], inp["ends"] or "16:30", inp["kind"] == "cancelled")
        return runs

    def _usual_ride_spans(
        self, *, at_dt: datetime | None, at_seq: int | None = None, undone_at_dt: datetime | None = None
    ) -> dict[tuple[str, str], list[dict[str, Any]]]:
        ride_spans: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for ur in self.base_academy["usual_rides"]:
            ride_spans[(ur["child"], ur["way"])] = [{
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
            if action == "ride_set" and inp["scope"] == "from_date":
                way = inp["way"]
                for cid in inp["children"]:
                    key = (cid, way)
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
            elif action == "stop_set" and inp["scope"] == "from_date":
                key = (inp["child"], inp["way"])
                def _mk_stop(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    base = copy.deepcopy(cur) if cur is not None else {
                        "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                    }
                    base["stop"] = _i["stop"]
                    return base
                ride_spans[key] = _split_span_list(ride_spans.get(key, []), inp["date"], _mk_stop)
            elif action == "receiver_set" and inp["scope"] == "from_date":
                key = (inp["child"], inp["way"])
                def _mk_recv(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    base = copy.deepcopy(cur) if cur is not None else {
                        "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                    }
                    base["receive"] = _recv_key(_i["receive"])
                    return base
                ride_spans[key] = _split_span_list(ride_spans.get(key, []), inp["date"], _mk_recv)
        return ride_spans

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

    def place_of_on(self, run_id: str, now_dt: datetime, target_date: str) -> str:
        runs = self.compute_runs(at_dt=now_dt, target_date=target_date)
        _, leaves, ends, _ = runs[run_id]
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
    ) -> dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str]]:
        """Return run_id -> (needs, has, missed, van_gone_children, place) reckoned from presses alone."""
        cur_runs = self.compute_runs(at_dt=now_dt, target_date=target_date)
        cur_lists = self.compute_lists(at_dt=now_dt, target_date=target_date)
        usual_lists = self.compute_lists(at_dt=now_dt, target_date=target_date, usual_only=True)
        out: dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str]] = {}

        for rid, (van, leaves, ends, _cancelled) in cur_runs.items():
            cutoff_dt = _at_min(target_date, leaves) - timedelta(minutes=20)
            # Rule 8: the list at the cutoff holds every press made before it that was not undone before it.
            at_cut_lists = self.compute_lists(at_dt=cutoff_dt, target_date=target_date)
            comp_now = cur_lists[rid]
            comp_cut = at_cut_lists.get(rid, RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset()))
            place = self.place_of_on(rid, now_dt, target_date)

            active_for_run, told = self._build_told_for_run(
                rid, van, now_dt=now_dt, target_date=target_date, point4_counters=point4_counters
            )

            today_told = sorted((t for t in told if t.date == target_date), key=lambda t: (t.order_at, t.seq))
            earlier_told = sorted(
                (t for t in told if t.date < target_date and t.usual_list is not None),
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

            # Design 4.4 + points 7 & 8:
            # - missed compares the list as it stood at departure (exclude_undone=False)
            #   against what the driver of that van had been told strictly before departure.
            # - van_gone compares computed list now against departure with undos by now removed (point 7).
            exp_missed = False
            vg_children: set[str] = set()
            if place in ("on_the_road", "over"):
                leave_dt = _at_min(target_date, leaves)
                leave_check_dt = leave_dt - timedelta(microseconds=1)
                at_leave_rl = self.compute_lists(at_dt=leave_check_dt, target_date=target_date).get(
                    rid, RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())
                )
                leave_van = at_leave_rl.van or van
                _, told_at_leave = self._build_told_for_run(
                    rid, leave_van, now_dt=leave_check_dt, target_date=target_date
                )
                tl_today = sorted((t for t in told_at_leave if t.date == target_date), key=lambda t: (t.order_at, t.seq))
                tl_earlier = sorted(
                    (t for t in told_at_leave if t.date < target_date and t.usual_list is not None),
                    key=lambda t: (t.date, t.order_at, t.seq),
                )
                has_at_leave = tl_today[-1] if tl_today else (tl_earlier[-1] if tl_earlier else None)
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
                                        or (p_inp.get("scope") == "from_date" and p_inp.get("date", "") <= target_date)
                                    )
                                )
                                or (
                                    act == "undo"
                                    and (
                                        (self.press_by_id[p_inp["press"]]["input"].get("scope") == "from_date" and self.press_by_id[p_inp["press"]]["input"].get("date", "") <= target_date)
                                        or self.press_by_id[p_inp["press"]]["input"].get("date") == target_date
                                    )
                                    and _undo_touches_child(self.press_by_id[p_inp["press"]], cid)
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
                comp_now, comp_cut, told, copied,
                usual_now=usual_lists.get(rid),
                today=target_date, place=place, cutoff_dt=cutoff_dt, has_van_gone=bool(vg_children),
            )
            out[rid] = (exp_needs, exp_has, exp_missed, frozenset(vg_children), place)
        return out

    def expected_on(
        self,
        now_dt: datetime,
        target_date: str,
        *,
        point4_counters: dict[str, int] | None = None,
    ) -> dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None]]:
        return {
            rid: (vals[0], vals[1])
            for rid, vals in self.expected_status_on(
                now_dt, target_date, point4_counters=point4_counters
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
    ride_spans = tr._usual_ride_spans(at_dt=tr.now_dt)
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


def _generate_step(
    rng: random.Random,
    tr: WeekTracker,
    day_idx: int,
    day_date: str,
    at_time: str,
    child_ids: list[str],
    *,
    last_kind: str | None,
) -> StepSpec:
    # Build context-aware weights so every press kind gets accepted regularly.
    active_today_handed = [
        iss.issue for iss in tr.issues.values()
        if iss.date == day_date and iss.withdrawn_at is None and iss.given_at is None and not iss.known
    ]
    active_issues = [
        iss.issue for iss in tr.issues.values()
        if iss.date <= day_date and iss.withdrawn_at is None
    ]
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
        "list_given_without_text": 7,
        "list_withdrawn": 8 if active_today_handed else 1,
        "driver_knows_issue": 9 if active_issues else 1,
        "driver_knows_no_text": 6,
        "undo": 7 if tr.last_own_press_id is not None else 1,
    }
    if last_kind == "undo":
        weights["undo"] = 1

    kinds = list(PRESS_KINDS)
    kind = rng.choices(kinds, weights=[weights[k] for k in kinds], k=1)[0]
    cid = rng.choice(child_ids)
    rid = rng.choice(RUN_IDS)
    future_date = rng.choice(MONDAYS[day_idx:])
    params: dict[str, Any] = {}

    if kind in ("child_absent", "child_back", "came"):
        params = {"child": cid}
    elif kind in ("ride_today_other_run", "ride_from_date_other_run"):
        target_run = rng.choice(RUN_IDS)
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
        if rng.random() < 0.7:
            runs = [rid]
        else:
            runs = list(RUN_IDS)
        params = {"runs": runs}
    elif kind in ("list_given_sent", "list_withdrawn"):
        if active_today_handed:
            pick = rng.choice(active_today_handed)
            params = {"issue_ref": pick}
        else:
            params = {"issue_ref": "missing"}
    elif kind == "list_given_without_text":
        runs = [rid] if rng.random() < 0.75 else list(RUN_IDS)
        params = {"runs": runs}
    elif kind == "driver_knows_issue":
        how = rng.choice(["he_answered", "i_called"])
        if active_issues:
            # Bias slightly toward handed issues, sometimes older already-given issues.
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
        runs = [rid] if rng.random() < 0.8 else list(RUN_IDS)
        params = {"runs": runs, "how": rng.choice(["he_answered", "i_called"])}
    elif kind == "undo":
        params = {}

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
            inp["period"] = PERIOD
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
            inp["period"] = PERIOD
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
        rm, ents = tr.issue_entries_input(p["runs"], date_str=d)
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
        rm, ents = tr.issue_entries_input(p["runs"], date_str=d)
        return ("list_given", {"date": d, "runs": rm, "entries": ents, "without_text": True}, None)

    if kind == "driver_knows_issue":
        ref = issue_id_map.get(p["issue_ref"])
        if ref is None or ref not in tr.issues:
            return None
        return ("driver_knows", {"issue": ref, "run": p["run"], "how": p["how"]}, None)

    if kind == "driver_knows_no_text":
        rm, ents = tr.issue_entries_input(p["runs"], date_str=d)
        return ("driver_knows", {"date": d, "runs": rm, "entries": ents, "how": p["how"]}, None)

    if kind == "undo":
        if tr.last_own_press_id is None:
            return None
        return ("undo", {"press": tr.last_own_press_id}, None)

    raise ValueError(f"unknown press kind: {kind}")


def _checkpoints_for_day(tr: WeekTracker, date_str: str) -> list[tuple[datetime, str]]:
    runs = tr.compute_runs(at_dt=tr.now_dt, target_date=date_str)
    cps: dict[datetime, list[str]] = {}
    for rid in sorted(runs):
        _van, leaves, ends, _cancelled = runs[rid]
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
    expected = tr.expected_status_on(tr.now_dt, date_str, point4_counters=p4)
    actual_runs = {r["run"]: r for r in day["runs"]}
    actual_vg_by_run: dict[str, set[str]] = {}
    for a in day["attention"]:
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
            actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])
    diffs: list[dict[str, Any]] = []
    for rid in sorted(set(expected) | set(actual_runs)):
        if stats is not None:
            stats.comparisons += 1
        exp_needs, exp_has, exp_missed, exp_vg, place = expected.get(
            rid, (set(), None, False, frozenset(), "open")
        )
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
) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    """Replay a sequence of StepSpecs across the four Mondays on 'fake' or 'real'.

    Returns (diffs, executed_log) where each executed_log entry is
    (step, result_str, detail).
    """
    tr, close = _make_tracker(
        _make_weeks_academy(num_children),
        service_kind=service_kind,
        start_date=MONDAYS[0],
        skip_validate=True,
    )
    try:
        # Map generated issue refs (from full run) to actual issue ids in this replay.
        issue_id_map: dict[str, str] = {}
        if issue_id_map_out is not None:
            issue_id_map = issue_id_map_out
        executed: list[tuple[StepSpec, str, str]] = []

        by_day: dict[str, list[StepSpec]] = {m: [] for m in MONDAYS}
        for s in steps:
            by_day[s.day_date].append(s)

        for day_date in MONDAYS:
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
                    if action == "undo":
                        t_rec = tr.press_by_id.get(inp["press"])
                        if t_rec is not None:
                            _record_undo_window(tr, t_rec, step_dt, stats)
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
) -> tuple[int, list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    num_children = rng.choice([3, 4])
    child_ids = [f"k{i}" for i in range(1, num_children + 1)]
    tr, close = _make_tracker(
        _make_weeks_academy(num_children),
        service_kind=service_kind,
        start_date=MONDAYS[0],
        skip_validate=True,
    )
    try:
        issue_id_map: dict[str, str] = {}
        recorded_steps: list[StepSpec] = []
        executed: list[tuple[StepSpec, str, str]] = []

        for day_idx, day_date in enumerate(MONDAYS):
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            n_presses = rng.randint(6, 14)
            # Minutes from 09:00 (540) to 18:00 (1080), sorted, distinct.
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
                step = _generate_step(rng, tr, day_idx, day_date, at_time, child_ids, last_kind=last_kind)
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
                    if action == "undo":
                        t_rec = tr.press_by_id.get(inp["press"])
                        if t_rec is not None:
                            _record_undo_window(tr, t_rec, step_dt, stats)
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
) -> tuple[list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    """Leave presses out as long as the exact same difference stays."""
    target_sig = _diff_signature(target_diff)
    cur = list(steps)
    cur_diffs = [target_diff]
    cur_exec: list[tuple[StepSpec, str, str]] = []

    def _keeps(cand: list[StepSpec]) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]] | None:
        diffs, ex = replay_sequence(num_children, cand, service_kind=service_kind)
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
        diffs, cur_exec = replay_sequence(num_children, cur, service_kind=service_kind)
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


class WeeksAtRandomTests(unittest.TestCase):
    def _run_random_for_service(
        self, service_kind: str, sequences: int, *, require_all_point4: bool = True
    ) -> None:
        seed_env = os.environ.get("WEEKS_SEED")
        seed = int(seed_env) if seed_env is not None else 20270201
        rng = random.Random(seed)
        stats = RunStats()

        print(f"\n[{service_kind}] WEEKS_SEED={seed} sequences={sequences}")

        found_by_sig: dict[tuple[Any, ...], str] = {}
        diff_counts: dict[tuple[Any, ...], int] = {}
        for seq_idx in range(sequences):
            num_children, steps, diffs, _exec = generate_and_run_sequence(
                rng, stats, service_kind=service_kind
            )
            if diffs:
                sig = _diff_signature(diffs[0])
                diff_counts[sig] = diff_counts.get(sig, 0) + 1
                if sig not in found_by_sig:
                    short_steps, short_diffs, short_exec = shrink_sequence(
                        num_children, steps, diffs[0], service_kind=service_kind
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
                3, aimed_steps, service_kind=service_kind, stats=aimed_stats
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
        print(f"[{service_kind}] Undo window counts:")
        for cat in ("child", "run_today", "usual_from_date"):
            for win in ("before_cutoff", "between_cutoff_and_departure", "after_departure"):
                key = f"{cat}:{win}"
                print(f"  {key:<48} {stats.undo_windows.get(key, 0):5d}")
        print(f"[{service_kind}] Press counts (accepted / refused):")
        never_accepted = []
        for k in PRESS_KINDS:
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
