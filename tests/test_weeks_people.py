"""Randomized four-Monday sequences for people/plan presses checked on BOTH services.

Inherits from `tests.test_weeks_at_random.WeekTracker` and mixes the presses the
parent already plays with the seven uncovered rows:
  row  1: person_set (may_call False/True)
  row  2: enrolment_end
  row  3: enrolment_set dropping weekdays (and preview=True)
  row  4: same_child (decided=True/False)
  row  5: weekday_confirm (preview=True/False, draft and usual, moves)
  row 12: ride_set (multi-child, omitting stop/receive, explicit null/not_known, mode='none' probe)
  row 21: child_delete (host_word + keeper child_delete, scrubbing check)

Run default (fixed seed, < 90s):
    python3 -m unittest tests.test_weeks_people -v

Run custom seed/counts:
    PEOPLE_SEED=20270301 PEOPLE_SEQUENCES=200 PEOPLE_REAL_SEQUENCES=40 \
        python3 -m unittest tests.test_weeks_people.WeeksPeopleAtRandomTests -v
"""

from __future__ import annotations

import copy
import os
import random
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from studio import db
from studio.app_host import host_list_begin, host_word_delete
from studio.fake.service import Service as FakeService
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin
from tests.pg import Cluster
from tests.test_table import (
    DEVICE,
    EXCLUDED_NEEDS,
    PERIOD,
    WEEKDAY,
    Entry,
    RunList,
    ToldIssue,
    _at_min,
    _at_or_before,
    _iso,
    _reckon_known_usual,
    _recv_key,
    _same_run_list,
    _ts,
    oracle_needs,
)
from tests.test_weeks_at_random import (
    LEAVE_CHOICES,
    BASE_PRESS_KINDS,
    MONDAYS,
    RUN_IDS,
    STOPS,
    VANS,
    StepSpec,
    WeekTracker,
    _child_guardians,
    _current_presence,
    _diff_signature,
    _format_failure,
    _generate_step as _parent_generate_step,
    _has_from_service,
    _has_summary,
    _pick_span,
    _prev_day,
    _recv_out,
    _split_span_list,
    _step_to_call as _parent_step_to_call,
    _undo_touches_child,
)

PEOPLE_ROWS: tuple[str, ...] = (
    "row1_person_bar",
    "row1_person_allow",
    "row2_enrolment_end",
    "row3_enrolment_drop_mon",
    "row4_same_child",
    "row5_weekday_confirm",
    "row12_ride_multi_or_omit",
)

PEOPLE_PRESS_KINDS: tuple[str, ...] = (
    "person_bar",
    "person_allow",
    "enrolment_end",
    "enrolment_drop_mon",
    "enrolment_preview",
    "same_child",
    "weekday_confirm_preview",
    "weekday_confirm_apply",
    "ride_multi_today",
    "ride_multi_from_date",
    "ride_omit_today",
    "ride_omit_from_date",
)

ALL_PRESS_KINDS: tuple[str, ...] = BASE_PRESS_KINDS + PEOPLE_PRESS_KINDS


def _make_people_academy(
    num_children: int,
    *,
    mon_state: str = "usual",
    include_k_dup: bool = True,
    k_dup_run: str = "r1",
    extra_enrolment_k1: bool = False,
) -> dict[str, Any]:
    """Invented academy for people/plan random tests (phones 010-0000-NNNN)."""
    assert num_children in (3, 4)
    child_specs = [
        ("k1", "민수", 2018, "r1", "st1", "tue", "g1a", "민수 어머니", "mother", "010-0000-0101", "g1b", "민수 이모", "aunt", "010-0000-0102"),
        ("k2", "지우", 2019, "r1", "st2", "wed", "g2a", "지우 할머니", "grandmother", "010-0000-0201", "g2b", "지우 아버지", "father", "010-0000-0202"),
        ("k3", "서연", 2018, "r2", "st3", "thu", "g3a", "서연 어머니", "mother", "010-0000-0301", "g3b", "서연 할아버지", "grandfather", "010-0000-0302"),
        ("k4", "도윤", 2019, "r2", "st1", "fri", "g4a", "도윤 아버지", "father", "010-0000-0401", "g4b", "도윤 어머니", "mother", "010-0000-0402"),
    ][:num_children]

    children = []
    guardians = []
    links = []
    enrolments = []
    usual_rides = []
    for idx, (cid, lbl, byear, run_id, stop_id, extra_wd, ga, gal, gar, gap, gb, gbl, gbr, gbp) in enumerate(child_specs, 1):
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
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 2, "weekdays": [WEEKDAY, extra_wd]}],
        })
        usual_rides.append({
            "period": PERIOD, "child": cid, "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": run_id, "stop": stop_id,
            "receive": {"kind": "call", "who": {"id": ga, "label": gal, "relation": gar}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        })

    if extra_enrolment_k1:
        enrolments.append({
            "enrolment": "e1_art", "child": "k1",
            "subject": "art",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        })

    if include_k_dup:
        children.append({
            "child": "k_dup", "label": "민수", "tell": "별칭",
            "birth_year": 2018, "preschool": False, "provisional": True,
        })
        guardians.append({"person": "g_dup", "label": "민수 어머니", "phone": "010-0000-0101"})
        links.append({"child": "k_dup", "person": "g_dup", "relation": "mother", "is_contact": True, "may_call": True})
        enrolments.append({
            "enrolment": "e_dup", "child": "k_dup",
            "subject": "art",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        })
        if k_dup_run is not None:
            usual_rides.append({
                "period": PERIOD, "child": "k_dup", "weekday": WEEKDAY, "way": "home",
                "mode": "run", "run": k_dup_run, "stop": "st2",
                "receive": {"kind": "call", "who": {"id": "g_dup", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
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
            {"van": "va", "number": "01가 1001", "seats": 6},
            {"van": "vb", "number": "01가 1002", "seats": 6},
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
        "weekday_states": [{"weekday": WEEKDAY, "in": mon_state, "home": mon_state}],
        "usual_rides": usual_rides,
    }


class _PeoplePgEnv:
    """Shared throwaway PostgreSQL 17 cluster with deletion_open enabled."""

    def __init__(self) -> None:
        self.cluster = Cluster()
        self.admin_dsn = self.cluster.start()
        apply_migration(self.admin_dsn)
        self.svc_dsn = service_dsn_from_admin(self.admin_dsn)
        self.tmp = Path(tempfile.mkdtemp(prefix="weeks-people-pg-"))
        self.mnu = self.tmp / "must_not_undo.jsonl"

    def make_service(
        self,
        academy: dict[str, Any],
        start_time: str,
        *,
        skip_validate: bool = False,
        deletion_open: bool = True,
    ) -> tuple[StoreService, Callable[[str], None], Callable[[], None]]:
        if self.mnu.exists():
            self.mnu.unlink()
        host_list_begin(self.mnu)
        load_academy(self.admin_dsn, academy, clear=True)
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.person(id) VALUES ('__pc_fixture__') ON CONFLICT (id) DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'head') ON CONFLICT DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'keeper') ON CONFLICT DO NOTHING")
            conn.execute(f"UPDATE app.device SET person_id = '__pc_fixture__' WHERE id = '{DEVICE}'")
        self.cluster.set_deletion_open(deletion_open)
        self.cluster.set_clock(start_time)
        svc = StoreService(self.svc_dsn, must_not_undo_path=self.mnu, deletion_open=deletion_open)
        if skip_validate:
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
        return svc, self.cluster.set_clock, svc.close

    def host_delete_word(self, child_id: str) -> None:
        st, ans = host_word_delete(self.admin_dsn, child_id, must_not_undo_path=self.mnu)
        if st != 200:
            raise AssertionError(f"host_word_delete({child_id}) failed: {st} {ans}")

    def stop(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.cluster.stop()


_PG_ENV: _PeoplePgEnv | None = None


def _get_pg_env() -> _PeoplePgEnv:
    global _PG_ENV
    if _PG_ENV is None:
        _PG_ENV = _PeoplePgEnv()
    return _PG_ENV


def tearDownModule() -> None:
    global _PG_ENV
    if _PG_ENV is not None:
        _PG_ENV.stop()
        _PG_ENV = None


def _make_people_tracker(
    academy: dict[str, Any],
    *,
    service_kind: str = "fake",
    start_date: str = MONDAYS[0],
    skip_validate: bool = False,
    deletion_open: bool = False,
) -> tuple[WeekPeopleTracker, Callable[[], None]]:
    t0 = f"{start_date}T09:00:00+09:00"
    if service_kind == "none":
        return WeekPeopleTracker(academy, start_date=start_date, no_service=True, service_kind="none"), lambda: None
    if service_kind == "fake":
        svc = FakeService(copy.deepcopy(academy), t0, deletion_open=deletion_open)
        if skip_validate:
            svc._validate_outgoing = lambda st, ref, p: (st, p)  # type: ignore[method-assign]
        tr = WeekPeopleTracker(academy, start_date=start_date, svc=svc, set_clock=svc.at, service_kind="fake")
        return tr, lambda: None
    if service_kind == "real":
        env = _get_pg_env()
        svc, set_clock, close = env.make_service(
            copy.deepcopy(academy), t0, skip_validate=skip_validate, deletion_open=deletion_open
        )
        tr = WeekPeopleTracker(
            academy,
            start_date=start_date,
            svc=svc,
            set_clock=set_clock,
            service_kind="real",
            host_word_fn=env.host_delete_word,
        )
        return tr, close
    raise ValueError(f"unknown service_kind: {service_kind}")


def _split_span_list_bounded(
    spans: list[dict[str, Any]],
    date_str: str,
    make_row: Any,
) -> list[dict[str, Any]]:
    """Split a dated-span list at `date_str`, preserving `cur["to"]` when no later span exists."""
    cur = next((s for s in spans if s["from"] <= date_str and (s["to"] is None or date_str <= s["to"])), None)
    next_to: str | None = None
    has_later = False
    for s in spans:
        if s["from"] > date_str:
            if (not has_later) or s["from"] < next_to:  # type: ignore[operator]
                next_to = _prev_day(s["from"])
                has_later = True
    if not has_later and cur is not None:
        next_to = cur["to"]
    new_row = make_row(cur)
    new_row["from"] = date_str
    new_row["to"] = next_to

    out: list[dict[str, Any]] = []
    for s in spans:
        sf = s["from"]
        if sf < date_str:
            sc = dict(s)
            if sc["to"] is None or sc["to"] >= date_str:
                sc["to"] = _prev_day(date_str)
            out.append(sc)
        elif sf > date_str:
            out.append(dict(s))
    out.append(new_row)
    out.sort(key=lambda s: s["from"])
    return out


def _resolve_alias(cid: str, aliases: dict[str, str]) -> str:
    seen: set[str] = set()
    while cid in aliases and cid not in seen:
        seen.add(cid)
        cid = aliases[cid]
    return cid


class WeekPeopleTracker(WeekTracker):
    """Extends WeekTracker with people/plan presses (rows 1, 2, 3, 4, 5, 12, 21)."""

    def __init__(
        self,
        academy: dict[str, Any],
        start_date: str = MONDAYS[0],
        *,
        svc: Any = None,
        set_clock: Callable[[str], None] | None = None,
        no_service: bool = False,
        service_kind: str = "fake",
        host_word_fn: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(academy, start_date=start_date, svc=svc, set_clock=set_clock, no_service=no_service)
        self.service_kind = service_kind
        self._host_word_fn = host_word_fn
        self.last_confirm_digest: str | None = None
        self.last_confirm_state: dict[str, str] | None = None
        self.last_confirm_moves: list[dict[str, Any]] = []
        self.confirm_snapshots: dict[str, list[dict[str, Any]]] = {}  # press_id -> items

    def allow_host_delete(self, child_id: str) -> None:
        if self.svc is None:
            return
        if self._host_word_fn is not None:
            self._host_word_fn(child_id)
        else:
            self.svc.host({"kind": "word", "action": "child_delete", "target": child_id})

    def send(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        pressed_at: str | None = None,
        role: str = "head",
    ) -> dict[str, Any]:
        if self.svc is None:
            pid = self.apply_press(action, inp, was=was, press_id=press_id, pressed_at=pressed_at)
            return {"result": "done", "press": pid}
        pid = press_id or self.next_press_id()
        t_str = pressed_at or _iso(self.now_dt)
        t_dt = _ts(t_str)
        if role == "head":
            ans = super().send(action, inp, was=was, press_id=pid, pressed_at=t_str)
            if ans.get("result") == "choose" and action == "ride_set":
                if "day" in ans:
                    self.day_ver = ans["day"]
                conflict_cids = {c["child"] for c in (ans.get("conflicts") or [])}
                aliases_now = self._aliases_at(t_dt)
                applied = [c for c in inp["children"] if _resolve_alias(c, aliases_now) not in conflict_cids]
                if applied:
                    inp_applied = copy.deepcopy(inp)
                    inp_applied["children"] = applied
                    self._record(pid, action, inp_applied, was, t_dt)
            return ans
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
        st, ans = self.svc.request(DEVICE, "POST", "/api/press", body, role=role)
        if st != 200:
            raise AssertionError(f"HTTP {st} for {action}: {ans}")
        if ans.get("result") == "done":
            if "day" in ans:
                self.day_ver = ans["day"]
            self._record(pid, action, inp, was, t_dt)
        elif ans.get("result") == "choose" and action == "ride_set":
            if "day" in ans:
                self.day_ver = ans["day"]
            conflict_cids = {c["child"] for c in (ans.get("conflicts") or [])}
            aliases_now = self._aliases_at(t_dt)
            applied = [c for c in inp["children"] if _resolve_alias(c, aliases_now) not in conflict_cids]
            if applied:
                inp_applied = copy.deepcopy(inp)
                inp_applied["children"] = applied
                self._record(pid, action, inp_applied, was, t_dt)
        return ans

    def _record(self, pid: str, action: str, inp: dict[str, Any], was: Any, t_dt: datetime) -> None:
        # Preview-only presses do not mutate state.
        if action in ("weekday_confirm", "enrolment_set") and inp.get("preview") is True:
            self.press_by_id[pid] = {"action": action, "input": copy.deepcopy(inp), "was": copy.deepcopy(was), "at": t_dt}
            return
        super()._record(pid, action, inp, was, t_dt)

    # ---- State queries derived solely from base_academy + press_log ----

    def _aliases_at(
        self, at_dt: datetime | None, at_seq: int | None = None
    ) -> dict[str, str]:
        aliases: dict[str, str] = {}
        undone = self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "same_child" and inp.get("decided") is True:
                keep = _resolve_alias(inp["keep"], aliases)
                merge = inp["merge"]
                if keep != merge:
                    aliases[merge] = keep
        return aliases

    def _deleted_at(
        self, at_dt: datetime | None, at_seq: int | None = None
    ) -> set[str]:
        deleted: set[str] = set()
        aliases: dict[str, str] = {}
        undone = self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "same_child" and inp.get("decided") is True:
                keep = _resolve_alias(inp["keep"], aliases)
                merge = inp["merge"]
                if keep != merge:
                    aliases[merge] = keep
            elif action == "child_delete":
                cid = inp["child"]
                deleted.add(cid)
                deleted.add(_resolve_alias(cid, aliases))
        # Expand to include any alias whose root is deleted.
        for raw, tgt in list(aliases.items()):
            if _resolve_alias(tgt, aliases) in deleted or raw in deleted:
                deleted.add(raw)
                deleted.add(_resolve_alias(tgt, aliases))
        return deleted

    def _may_call_at(
        self, at_dt: datetime | None, at_seq: int | None = None
    ) -> dict[tuple[str, str], bool]:
        may_call: dict[tuple[str, str], bool] = {
            (cg["child"], cg["person"]): bool(cg["may_call"])
            for cg in self.base_academy["child_guardians"]
        }
        aliases: dict[str, str] = {}
        undone = self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "same_child" and inp.get("decided") is True:
                keep = _resolve_alias(inp["keep"], aliases)
                merge = inp["merge"]
                if keep != merge:
                    aliases[merge] = keep
                    for (c, p), mc in list(may_call.items()):
                        if c == merge and (keep, p) not in may_call:
                            may_call[(keep, p)] = mc
            elif action == "person_set" and inp.get("child") is not None:
                cid = _resolve_alias(inp["child"], aliases)
                may_call[(cid, inp["person"])] = bool(inp["may_call"])
        return may_call

    def _person_state(self, child_id: str, person_id: str) -> dict[str, Any]:
        g = next(x for x in self.base_academy["guardians"] if x["person"] == person_id)
        cg = next((x for x in self.base_academy["child_guardians"] if x["child"] == child_id and x["person"] == person_id), None)
        state = {
            "label": g["label"],
            "phone": g["phone"],
            "relation": cg["relation"] if cg else None,
            "is_contact": bool(cg["is_contact"]) if cg else False,
            "may_call": bool(cg["may_call"]) if cg else False,
        }
        aliases = self._aliases_at(self.now_dt)
        target_c = _resolve_alias(child_id, aliases)
        undone = self._undone_by(self.now_dt)
        for pid, action, inp, _was, p_dt in self.press_log:
            if p_dt > self.now_dt or pid in undone or action == "undo":
                continue
            if action == "person_set" and inp["person"] == person_id:
                state["label"] = inp["label"]
                state["phone"] = inp["phone"]
                if inp["child"] is not None and _resolve_alias(inp["child"], aliases) == target_c:
                    state["relation"] = inp["relation"]
                    state["is_contact"] = bool(inp["is_contact"])
                    state["may_call"] = bool(inp["may_call"])
        return state

    def _enrolments_at(
        self, at_dt: datetime | None, at_seq: int | None = None
    ) -> dict[str, dict[str, Any]]:
        enrols: dict[str, dict[str, Any]] = {}
        for en in self.base_academy["enrolments"]:
            enrols[en["enrolment"]] = {
                "enrolment": en["enrolment"],
                "child": en["child"],
                "subject": en["subject"],
                "joined": en["joined"],
                "left": en["left"],
                "terms": copy.deepcopy(en["terms"]),
            }
        undone = self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "enrolment_end":
                eid = inp["enrolment"]
                if eid in enrols:
                    enrols[eid]["left"] = inp["left"]
            elif action == "enrolment_set" and not inp.get("preview", False):
                eid = inp["enrolment"]
                if eid not in enrols:
                    enrols[eid] = {
                        "enrolment": eid,
                        "child": inp["child"],
                        "subject": inp["subject"],
                        "joined": inp["from"],
                        "left": None,
                        "terms": [],
                    }
                en = enrols[eid]
                def _mk_term(_cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    return {"times_per_week": _i["times_per_week"], "weekdays": list(_i["weekdays"]) if _i["weekdays"] is not None else None}
                en["terms"] = _split_span_list_bounded(en["terms"], inp["from"], _mk_term)
        return enrols

    def _weekday_state_at(self, at_dt: datetime | None, at_seq: int | None = None) -> dict[str, str]:
        ws = next((w for w in self.base_academy["weekday_states"] if w["weekday"] == WEEKDAY), {"in": "draft", "home": "draft"})
        state = {"in": ws["in"], "home": ws["home"]}
        undone = self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "weekday_confirm" and not inp.get("preview", False):
                for w in inp["ways"]:
                    state[w] = "usual"
        return state

    def compute_runs(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
    ) -> dict[str, tuple[str, str, str, bool]]:
        run_spans: dict[str, list[dict[str, Any]]] = {
            r["run"]: [{"from": r["from"], "to": r["to"], "van": r["van"], "leaves": r["leaves"], "ends": r["ends"]}]
            for r in self.base_academy["runs"]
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
                    run_spans[rid] = _split_span_list_bounded(spans, inp["date"], _mk_run)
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

    def _truncate_spans_at(self, spans: list[dict[str, Any]], last_day: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in spans:
            if s["from"] > last_day:
                continue
            sc = dict(s)
            if sc["to"] is None or sc["to"] > last_day:
                sc["to"] = last_day
            out.append(sc)
        return out

    def _usual_ride_spans_raw(
        self,
        *,
        at_dt: datetime | None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str | None = None,
    ) -> tuple[dict[tuple[str, str], list[dict[str, Any]]], dict[str, str]]:
        ride_spans: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for ur in self.base_academy["usual_rides"]:
            ride_spans[(ur["child"], ur["way"])] = [{
                "from": ur["from"], "to": ur["to"],
                "mode": ur["mode"], "run": ur["run"], "stop": ur["stop"],
                "receive": _recv_key(ur["receive"]), "at": ur.get("at"),
            }]
        aliases: dict[str, str] = {}
        enrols: dict[str, dict[str, Any]] = {
            en["enrolment"]: {
                "child": en["child"],
                "left": en["left"],
                "terms": [dict(t) for t in en["terms"]],
            }
            for en in self.base_academy["enrolments"]
        }
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)

        def _pick_active_ride(cid: str, way: str, check_day: str) -> dict[str, Any] | None:
            target = _resolve_alias(cid, aliases)
            best: dict[str, Any] | None = None
            best_key: tuple[bool, str] | None = None
            for (raw_c, w), spans in ride_spans.items():
                if w != way or _resolve_alias(raw_c, aliases) != target:
                    continue
                is_kept = (raw_c == target)
                for s in spans:
                    if s["from"] <= check_day and (s["to"] is None or check_day <= s["to"]):
                        rk = (is_kept, s["from"])
                        if best_key is None or rk >= best_key:
                            best = s
                            best_key = rk
            return best

        def _split_ride_from(cid: str, way: str, d_from: str, make_row: Any) -> None:
            target = _resolve_alias(cid, aliases)
            cur = _pick_active_ride(target, way, d_from)
            inserted = False
            next_to: str | None = None
            for key in list(ride_spans):
                raw_c, w = key
                if w != way or _resolve_alias(raw_c, aliases) != target:
                    continue
                new_list: list[dict[str, Any]] = []
                for s in ride_spans[key]:
                    sf, st = s["from"], s["to"]
                    if not (sf <= d_from and (st is None or d_from <= st)):
                        new_list.append(s)
                        continue
                    if sf == d_from:
                        if not inserted:
                            next_to = st
                            inserted = True
                    else:
                        sc = dict(s)
                        sc["to"] = _prev_day(d_from)
                        new_list.append(sc)
                        if not inserted:
                            next_to = st
                            inserted = True
                ride_spans[key] = new_list
            new_row = make_row(cur)
            new_row["from"] = d_from
            new_row["to"] = next_to
            ride_spans.setdefault((target, way), []).append(new_row)
            ride_spans[(target, way)].sort(key=lambda s: s["from"])

        def _child_max_left(cid: str) -> str | None:
            target = _resolve_alias(cid, aliases)
            lefts: list[str] = []
            for en in enrols.values():
                if _resolve_alias(en["child"], aliases) != target:
                    continue
                if en["left"] is None:
                    return None
                lefts.append(en["left"])
            return max(lefts) if lefts else None

        def _child_has_weekday_at(cid: str, wd: str, check_day: str, skip_eid: str | None = None) -> bool:
            target = _resolve_alias(cid, aliases)
            for eid, en in enrols.items():
                if eid == skip_eid:
                    continue
                if _resolve_alias(en["child"], aliases) != target:
                    continue
                en_left = en["left"]
                if en_left is not None and en_left < check_day:
                    continue
                for t in en["terms"]:
                    if en_left is not None and t["from"] > en_left:
                        continue
                    if t["to"] is not None and t["to"] < check_day:
                        continue
                    if t["weekdays"] is not None and wd in t["weekdays"]:
                        return True
            return False

        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "same_child" and inp.get("decided") is True:
                keep = _resolve_alias(inp["keep"], aliases)
                merge = inp["merge"]
                if keep != merge:
                    # Point 18a: keep original child_id on usual ride spans so kept child wins per date.
                    aliases[merge] = keep
            elif action == "child_delete":
                del_cid = _resolve_alias(inp["child"], aliases)
                for key in list(ride_spans):
                    if _resolve_alias(key[0], aliases) == del_cid or key[0] == inp["child"]:
                        ride_spans.pop(key, None)
            elif action == "enrolment_end":
                eid = inp["enrolment"]
                if eid in enrols:
                    enrols[eid]["left"] = inp["left"]
                    cid = _resolve_alias(enrols[eid]["child"], aliases)
                    max_left = _child_max_left(cid)
                    if max_left is not None:
                        for key in list(ride_spans):
                            if _resolve_alias(key[0], aliases) == cid:
                                ride_spans[key] = self._truncate_spans_at(ride_spans[key], max_left)
            elif action == "enrolment_set" and not inp.get("preview", False):
                eid = inp["enrolment"]
                d_from = inp["from"]
                if eid not in enrols:
                    enrols[eid] = {"child": inp["child"], "left": None, "terms": []}
                en = enrols[eid]
                prev_term = _pick_span(en["terms"], d_from)
                prev_wds = prev_term["weekdays"] if prev_term is not None else None
                new_wds = inp["weekdays"]
                def _mk_term(_cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    return {"times_per_week": _i["times_per_week"], "weekdays": copy.deepcopy(_i["weekdays"])}
                en["terms"] = _split_span_list_bounded(en["terms"], d_from, _mk_term)
                cid = _resolve_alias(en["child"], aliases)
                if new_wds is not None and WEEKDAY not in new_wds and prev_wds is not None and WEEKDAY in prev_wds:
                    if not _child_has_weekday_at(cid, WEEKDAY, d_from, skip_eid=eid):
                        prev_d = _prev_day(d_from)
                        for key in list(ride_spans):
                            if _resolve_alias(key[0], aliases) == cid:
                                ride_spans[key] = self._truncate_spans_at(ride_spans[key], prev_d)
            elif action == "ride_set" and inp["scope"] == "from_date":
                if WEEKDAY not in inp.get("weekdays", [WEEKDAY]):
                    continue
                way = inp["way"]
                for raw in inp["children"]:
                    cid = _resolve_alias(raw, aliases)
                    def _mk_ride(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                        base = dict(cur) if cur is not None else {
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
                    _split_ride_from(cid, way, inp["date"], _mk_ride)
            elif action == "stop_set" and inp["scope"] == "from_date":
                if WEEKDAY not in inp.get("weekdays", [WEEKDAY]):
                    continue
                cid = _resolve_alias(inp["child"], aliases)
                def _mk_stop(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    base = dict(cur) if cur is not None else {
                        "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                    }
                    base["stop"] = _i["stop"]
                    return base
                _split_ride_from(cid, inp["way"], inp["date"], _mk_stop)
            elif action == "receiver_set" and inp["scope"] == "from_date":
                if WEEKDAY not in inp.get("weekdays", [WEEKDAY]):
                    continue
                cid = _resolve_alias(inp["child"], aliases)
                def _mk_recv(cur: dict[str, Any] | None, _i: dict[str, Any] = inp) -> dict[str, Any]:
                    base = dict(cur) if cur is not None else {
                        "mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None,
                    }
                    base["receive"] = _recv_key(_i["receive"])
                    return base
                _split_ride_from(cid, inp["way"], inp["date"], _mk_recv)
            elif action == "weekday_confirm" and not inp.get("preview", False):
                # Apply confirmed usual rides from snapshot recorded at confirmation time.
                snap = self.confirm_snapshots.get(pid)
                if snap is not None:
                    first_day = inp["first_day"]
                    moves_map = {(_resolve_alias(m["child"], aliases), m["way"]): m["to"] for m in inp.get("moves", [])}
                    for item in snap:
                        way = item["way"]
                        if way not in inp["ways"]:
                            continue
                        cid = _resolve_alias(item["child"], aliases)
                        key = (cid, way)
                        to = moves_map.get(key)
                        if to == "leave_out":
                            prev_d = _prev_day(first_day)
                            for rk_del in list(ride_spans):
                                if rk_del[1] == way and _resolve_alias(rk_del[0], aliases) == cid:
                                    ride_spans[rk_del] = self._truncate_spans_at(ride_spans[rk_del], prev_d)
                            continue
                        part = item["part"]
                        eff_today = item["today"]
                        eff_usual = item["usual"]
                        if to == "usual" and eff_today is not None:
                            val = eff_today
                        elif to == "only_today":
                            val = eff_usual
                        elif to == "not_known":
                            base = eff_usual if eff_usual is not None else eff_today
                            if base is not None and base.get("mode") != "none":
                                val = {
                                    "mode": base["mode"],
                                    "run": base.get("run"),
                                    "stop": base.get("stop"),
                                    "receive": {"kind": "not_known"},
                                    "at": base.get("at"),
                                }
                            else:
                                val = {"mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}
                        elif part == "only_today":
                            val = eff_usual
                        elif part == "not_known":
                            base = eff_today if eff_today is not None else eff_usual
                            if base is not None and base.get("mode") != "none":
                                val = {
                                    "mode": base["mode"],
                                    "run": base.get("run"),
                                    "stop": base.get("stop"),
                                    "receive": {"kind": "not_known"},
                                    "at": base.get("at"),
                                }
                            else:
                                val = {"mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}
                        elif part in ("new_from_corrections", "rest"):
                            val = eff_today if eff_today is not None else eff_usual
                        else:
                            val = eff_today if eff_today is not None else eff_usual
                        if val is None or val.get("mode") == "none":
                            continue
                        rk = _recv_key(val["receive"]) if isinstance(val.get("receive"), dict) else ("not_known", None)
                        def _mk_wc(_cur: dict[str, Any] | None, _v: dict[str, Any] = val, _rk: tuple[str, str | None] = rk) -> dict[str, Any]:
                            return {
                                "mode": _v["mode"],
                                "run": _v.get("run"),
                                "stop": _v.get("stop"),
                                "receive": _rk,
                                "at": _v.get("at"),
                            }
                        _split_ride_from(cid, way, first_day, _mk_wc)
        return ride_spans, aliases

    def _usual_ride_spans(
        self,
        *,
        at_dt: datetime | None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str | None = None,
    ) -> dict[tuple[str, str], list[dict[str, Any]]]:
        raw_spans, aliases = self._usual_ride_spans_raw(
            at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt, target_date=target_date
        )
        out: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for (raw_c, way), spans in raw_spans.items():
            rc = _resolve_alias(raw_c, aliases)
            if raw_c == rc or (rc, way) not in out:
                out[(rc, way)] = spans
        return out

    def compute_lists(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = MONDAYS[0],
        usual_only: bool = False,
        mask_may_call: bool = True,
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
        aliases = self._aliases_at(at_dt, at_seq)
        deleted = self._deleted_at(at_dt, at_seq)
        may_call = self._may_call_at(at_dt, at_seq)
        enrols_now = self._enrolments_at(at_dt, at_seq)
        ride_spans, _ride_aliases = self._usual_ride_spans_raw(at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt)

        def _child_enrolled_on(cid_check: str) -> bool:
            target = _resolve_alias(cid_check, aliases)
            has_any = False
            for en in enrols_now.values():
                if _resolve_alias(en["child"], aliases) != target:
                    continue
                has_any = True
                if en["joined"] <= target_date and (en["left"] is None or target_date <= en["left"]):
                    return True
            return not has_any

        # Point 18a: pick active usual ride per (resolved child, way), preferring kept child's own span.
        # Do not drop rides by enrolment here when usual_only=True (compute_usual_run_view keeps explicit
        # from_date rides after enrolment end); for day lists we filter by enrolment OR day activity below.
        best_ride_key: dict[tuple[str, str], tuple[bool, str]] = {}
        rides: dict[tuple[str, str], dict[str, Any]] = {}
        for (raw_c, way), spans in ride_spans.items():
            rc = _resolve_alias(raw_c, aliases)
            s = _pick_span(spans, target_date)
            if s is None:
                continue
            r_key = (raw_c == rc, s["from"])
            k = (rc, way)
            if k not in best_ride_key or r_key >= best_ride_key[k]:
                best_ride_key[k] = r_key
                rides[k] = {
                    "mode": s["mode"], "run": s["run"], "stop": s["stop"],
                    "receive": s["receive"], "at": s.get("at"),
                }

        absent: dict[str, bool] = {}
        came: set[str] = set()
        day_active_cids: set[str] = set()
        if not usual_only:
            # Point 18a: collect today changes per resolved child and let the kept child's own
            # changes win over the merged child's for the same (aspect, way).
            today_changes_by_rc: dict[str, list[tuple[str, str, str | None, str, dict[str, Any], str]]] = {}
            for pid, action, inp, _was, p_dt in self.press_log:
                if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                    continue
                if pid in undone or action == "undo":
                    continue
                if action in ("came", "came_undo") and inp["date"] == target_date:
                    cid = _resolve_alias(inp["child"], aliases)
                    if action == "came":
                        came.add(cid)
                        day_active_cids.add(cid)
                    else:
                        came.discard(cid)
                elif action in ("child_absent", "child_back") and inp["date"] == target_date:
                    raw_c = inp["child"]
                    rc = _resolve_alias(raw_c, aliases)
                    day_active_cids.add(rc)
                    today_changes_by_rc.setdefault(rc, []).append((raw_c, "presence", None, action, inp, raw_c))
                elif action == "ride_set" and inp["scope"] == "today" and inp["date"] == target_date:
                    way = inp["way"]
                    asp = "way_in" if way == "in" else "way_home"
                    for raw_c in inp["children"]:
                        rc = _resolve_alias(raw_c, aliases)
                        day_active_cids.add(rc)
                        today_changes_by_rc.setdefault(rc, []).append((raw_c, asp, way, action, inp, raw_c))
                elif action == "stop_set" and inp["scope"] == "today" and inp["date"] == target_date:
                    raw_c = inp["child"]
                    rc = _resolve_alias(raw_c, aliases)
                    day_active_cids.add(rc)
                    today_changes_by_rc.setdefault(rc, []).append((raw_c, "stop", inp["way"], action, inp, raw_c))
                elif action == "receiver_set" and inp["scope"] == "today" and inp["date"] == target_date:
                    raw_c = inp["child"]
                    rc = _resolve_alias(raw_c, aliases)
                    day_active_cids.add(rc)
                    today_changes_by_rc.setdefault(rc, []).append((raw_c, "receiver", inp["way"], action, inp, raw_c))

            for rc, chs in today_changes_by_rc.items():
                kept_aspects = {(asp, way) for (raw_c, asp, way, _act, _inp, _oc) in chs if raw_c == rc}
                for raw_c, asp, way, action, inp, _oc in chs:
                    if raw_c != rc and (asp, way) in kept_aspects:
                        continue
                    if action == "child_absent":
                        absent[rc] = True
                    elif action == "child_back":
                        absent[rc] = False
                    elif action == "ride_set":
                        cur = rides.setdefault((rc, way), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                        cur["mode"] = inp["mode"]
                        cur["run"] = inp.get("run")
                        if "stop" in inp:
                            cur["stop"] = inp["stop"]
                        if "receive" in inp:
                            cur["receive"] = _recv_key(inp["receive"])
                        if "at" in inp:
                            cur["at"] = inp["at"]
                    elif action == "stop_set":
                        cur = rides.setdefault((rc, way), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                        cur["stop"] = inp["stop"]
                    elif action == "receiver_set":
                        cur = rides.setdefault((rc, way), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                        cur["receive"] = _recv_key(inp["receive"])

        provisional_cids = {
            c["child"] for c in self.base_academy["children"]
            if c.get("provisional") and c["child"] not in aliases
        }
        by_run: dict[str, list[Entry]] = {rid: [] for rid in runs}
        for (cid, way), rv in rides.items():
            if cid in deleted:
                continue
            if not usual_only and cid not in day_active_cids and cid not in provisional_cids and not _child_enrolled_on(cid):
                continue
            if rv["mode"] != "run" or rv["run"] not in runs:
                continue
            if absent.get(cid, False) and (cid not in came):
                continue
            rk = rv["receive"]
            if mask_may_call and way == "home" and rk[0] == "call" and may_call.get((cid, rk[1] or ""), True) is False:
                rk = ("not_known", None)
            by_run[rv["run"]].append((cid, rv["stop"], rk, rv.get("at")))

        return {
            rid: RunList(
                van=van,
                leaves=leaves,
                cancelled=cancelled,
                entries=frozenset() if cancelled else frozenset(by_run[rid]),
            )
            for rid, (van, leaves, _ends, cancelled) in runs.items()
        }

    def _entries_have_dup_child(
        self,
        entries: frozenset[Entry],
        aliases: dict[str, str],
        deleted: set[str],
    ) -> bool:
        if not aliases:
            return False
        seen: set[str] = set()
        for cid, _stop, _rk, _at in entries:
            rc = _resolve_alias(cid, aliases)
            if rc in deleted or cid in deleted:
                continue
            if rc in seen:
                return True
            seen.add(rc)
        return False

    def _remap_entries_for_aliases_and_deletes(
        self,
        entries: frozenset[Entry],
        aliases: dict[str, str],
        deleted: set[str],
    ) -> frozenset[Entry]:
        if not aliases and not deleted:
            return entries
        out: list[Entry] = []
        seen_children: set[str] = set()
        for cid, stop, rk, at in sorted(entries, key=lambda e: (e[0] != _resolve_alias(e[0], aliases), e[0])):
            rc = _resolve_alias(cid, aliases)
            if rc in deleted or cid in deleted:
                continue
            if rc in seen_children:
                continue
            seen_children.add(rc)
            out.append((rc, stop, rk, at))
        return frozenset(out)

    def _build_told_for_run(
        self,
        rid: str,
        van: str,
        *,
        now_dt: datetime,
        target_date: str,
        point4_counters: dict[str, int] | None = None,
    ) -> tuple[list[Any], list[ToldIssue]]:
        active, told, _dups = self._build_told_for_run_with_dups(
            rid, van, now_dt=now_dt, target_date=target_date, point4_counters=point4_counters
        )
        return active, told

    def _build_told_for_run_with_dups(
        self,
        rid: str,
        van: str,
        *,
        now_dt: datetime,
        target_date: str,
        point4_counters: dict[str, int] | None = None,
    ) -> tuple[list[Any], list[ToldIssue], set[int]]:
        aliases_now = self._aliases_at(now_dt)
        deleted_now = self._deleted_at(now_dt)
        if not aliases_now and not deleted_now:
            active, told, _tail, _old, _gone = super()._build_told_for_run_p10(
                rid, van, now_dt=now_dt, target_date=target_date, point4_counters=point4_counters
            )
            return active, told, set()

        active_for_run = [
            iss for iss in self.issues.values()
            if iss.withdrawn_at is None and rid in iss.runs and iss.date <= target_date
        ]
        raw_told: list[tuple[Any, datetime, datetime, datetime | None, str, RunList, bool]] = []
        for iss in active_for_run:
            r_van, r_leaves = iss.runs[rid]
            is_dup = self._entries_have_dup_child(iss.entries[rid], aliases_now, deleted_now)
            remapped = self._remap_entries_for_aliases_and_deletes(iss.entries[rid], aliases_now, deleted_now)
            rl = RunList(van=r_van, leaves=r_leaves, cancelled=False, entries=remapped)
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
            raw_told.append((iss, made_at, first_told_at, known_at, "known" if van_known else "given", rl, is_dup))

        raw_told.sort(key=lambda x: (x[0].date, x[1], x[0].seq))
        told: list[ToldIssue] = []
        dup_seqs: set[int] = set()
        prev_known_usual: RunList | None = None
        prev_known_usual_raw: RunList | None = None
        for iss, made_at, first_told_at, known_at, kind, rl, is_dup in raw_told:
            u_all = self.compute_lists(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date, usual_only=True)
            raw_usual_rl = u_all.get(rid)
            day_run = self.compute_runs(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date).get(rid)
            cancelled_today = (day_run is not None and day_run[3]) or rl.cancelled
            today_off_raw = self._today_only_off_with_reasons(
                rid, at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date
            )
            raw_r_van, raw_r_leaves = iss.runs[rid]
            raw_rl = RunList(van=raw_r_van, leaves=raw_r_leaves, cancelled=False, entries=iss.entries[rid])
            # Point 4: what an issue teaches is fixed at its own moment, by the numbers of that moment.
            aliases_then = self._aliases_at(made_at, iss.made_seq)
            known_usual_then = _reckon_known_usual(
                None if prev_known_usual is None else RunList(
                    van=prev_known_usual.van,
                    leaves=prev_known_usual.leaves,
                    cancelled=prev_known_usual.cancelled,
                    entries=self._remap_entries_for_aliases_and_deletes(prev_known_usual.entries, aliases_then, set()),
                ),
                raw_usual_rl,
                raw_rl,
                cancelled_today=cancelled_today,
                today_only_off=set(today_off_raw),
                counters=point4_counters if iss.date < target_date else None,
                today_only_off_reasons=today_off_raw,
            )
            known_usual = None if known_usual_then is None else RunList(
                van=known_usual_then.van,
                leaves=known_usual_then.leaves,
                cancelled=known_usual_then.cancelled,
                entries=self._remap_entries_for_aliases_and_deletes(known_usual_then.entries, aliases_now, deleted_now),
            )
            known_usual_raw = _reckon_known_usual(
                prev_known_usual_raw,
                raw_usual_rl,
                raw_rl,
                cancelled_today=cancelled_today,
                today_only_off=set(today_off_raw),
                today_only_off_reasons=today_off_raw,
            )
            prev_known_usual = known_usual_then
            prev_known_usual_raw = known_usual_raw
            eff_usual = None if (iss.date < target_date and cancelled_today) else known_usual
            if iss.date == target_date:
                if is_dup:
                    dup_seqs.add(iss.seq)
            elif not cancelled_today and known_usual_raw is not None:
                # Point 18b: for earlier-week tellings, dup_children reflects the folded usual snapshot.
                if self._entries_have_dup_child(known_usual_raw.entries, aliases_now, deleted_now):
                    dup_seqs.add(iss.seq)
            told.append(ToldIssue(
                date=iss.date,
                order_at=made_at,
                first_told_at=first_told_at,
                known_at=known_at,
                seq=iss.seq,
                kind=kind,
                run_list=rl,
                usual_list=eff_usual,
            ))
        return active_for_run, told, dup_seqs

    def expected_status_on(
        self,
        now_dt: datetime,
        target_date: str,
        *,
        point4_counters: dict[str, int] | None = None,
    ) -> dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str]]:
        # Use parent's oracle for needs/has/missed/van_gone, then add receiver_not_called
        # and make sure alias resolution in has/needs/missed/van_gone (Points 18a/18b/18c) is respected.
        out = super().expected_status_on(now_dt, target_date, point4_counters=point4_counters)
        aliases_now = self._aliases_at(now_dt)
        deleted_now = self._deleted_at(now_dt)
        unmasked = self.compute_lists(at_dt=now_dt, target_date=target_date, mask_may_call=False)
        may_call = self._may_call_at(now_dt)
        if not aliases_now and not deleted_now:
            enriched: dict[str, tuple[set[str], tuple[str, str, str, frozenset[Entry]] | None, bool, frozenset[str], str]] = {}
            for rid, (needs, exp_has, exp_missed, vg_children, place) in out.items():
                needs_set = set(needs)
                if place != "over":
                    rl_un = unmasked.get(rid)
                    if rl_un is not None and not rl_un.cancelled:
                        for cid, _stop, rk, _at in rl_un.entries:
                            if rk[0] == "call" and may_call.get((cid, rk[1] or ""), True) is False:
                                needs_set.add("receiver_not_called")
                                break
                enriched[rid] = (needs_set, exp_has, exp_missed, vg_children, place)
            return enriched

        # With aliases or deletions, recompute has, needs (incl. Point 18b dup_children), missed, and van_gone.
        cur_runs = self.compute_runs(at_dt=now_dt, target_date=target_date)
        cur_lists = self.compute_lists(at_dt=now_dt, target_date=target_date)
        usual_lists = self.compute_lists(at_dt=now_dt, target_date=target_date, usual_only=True)
        enriched = {}
        for rid, (van, leaves, ends, _cancelled) in cur_runs.items():
            _old_needs, _old_has, _old_missed, _old_vg, place = out[rid]
            active_for_run, told, dup_seqs = self._build_told_for_run_with_dups(
                rid, van, now_dt=now_dt, target_date=target_date
            )
            today_told = sorted((t for t in told if t.date == target_date), key=lambda t: (t.order_at, t.seq))
            earlier_told = sorted(
                (t for t in told if t.date < target_date and t.usual_list is not None),
                key=lambda t: (t.date, t.order_at, t.seq),
            )
            has_ti = today_told[-1] if today_told else (earlier_told[-1] if earlier_told else None)
            if has_ti is None:
                exp_has: tuple[str, str, str, frozenset[Entry]] | None = None
            else:
                eff_rl = has_ti.run_list if has_ti.date == target_date else has_ti.usual_list
                exp_has = None if eff_rl is None else (has_ti.date, eff_rl.van, eff_rl.leaves, eff_rl.entries)

            leave_dt = _at_min(target_date, leaves)
            leave_check_dt = leave_dt - timedelta(microseconds=1)
            exp_missed = _old_missed
            vg_children: set[str] = set()
            if place in ("on_the_road", "over"):
                comp_now = cur_lists[rid]
                at_leave_all = self.compute_lists(at_dt=leave_check_dt, target_date=target_date)
                at_leave_rl = at_leave_all.get(rid)
                leave_van = (at_leave_rl.van if at_leave_rl is not None else "") or van
                _, told_at_leave, dup_at_leave = self._build_told_for_run_with_dups(
                    rid, leave_van, now_dt=leave_check_dt, target_date=target_date
                )
                tl_today = sorted((t for t in told_at_leave if t.date == target_date), key=lambda t: (t.order_at, t.seq))
                tl_earlier = sorted(
                    (t for t in told_at_leave if t.date < target_date and t.usual_list is not None),
                    key=lambda t: (t.date, t.order_at, t.seq),
                )
                has_at_leave = tl_today[-1] if tl_today else (tl_earlier[-1] if tl_earlier else None)
                if at_leave_rl is not None:
                    if has_at_leave is not None and has_at_leave.seq in dup_at_leave:
                        exp_missed = True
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
                at_leave_vg = self.compute_lists(
                    at_dt=leave_check_dt,
                    undone_at_dt=now_dt,
                    target_date=target_date,
                ).get(rid)
                at_leave_ids = (
                    {_resolve_alias(e[0], aliases_now) for e in at_leave_vg.entries}
                    if at_leave_vg is not None
                    else set()
                )
                if not comp_now.cancelled:
                    for e in comp_now.entries:
                        cid = e[0]
                        if cid in at_leave_ids:
                            continue
                        put_on_times = [
                            p_dt
                            for _pid, act, p_inp, _was, p_dt in self.press_log
                            if leave_dt <= p_dt <= now_dt
                            and (
                                (act in ("child_absent", "child_back", "came") and p_inp.get("date") == target_date and _resolve_alias(p_inp.get("child", ""), aliases_now) == cid)
                                or (
                                    act == "ride_set"
                                    and cid in {_resolve_alias(x, aliases_now) for x in p_inp.get("children", [])}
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
                            and any(_resolve_alias(ent[0], aliases_now) == cid for ent in iss.entries[rid])
                            and any(k[0] == van and since_dt <= k[1] <= now_dt for k in iss.known)
                            for iss in active_for_run
                        )
                        if not known_after:
                            vg_children.add(cid)
            # Always re-evaluate oracle_needs with alias/delete-scrubbed copied issue (not only at/after departure).
            comp_now = cur_lists[rid]
            cutoff_dt = _at_min(target_date, leaves) - timedelta(minutes=20)
            comp_cut = self.compute_lists(at_dt=cutoff_dt, target_date=target_date).get(
                rid, RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())
            )
            today_active = [iss for iss in active_for_run if iss.date == target_date]
            copied: RunList | None = None
            copied_dup = False
            if today_active:
                def _iss_time(iss: Any) -> tuple[datetime, int]:
                    t = iss.made_at or iss.handed_at or iss.given_at or (iss.known[0][1] if iss.known else _ts("2000-01-01T00:00:00+09:00"))
                    return (t, iss.seq)
                latest = max(today_active, key=_iss_time)
                van_known = [k for k in latest.known if k[0] == van and k[1] <= now_dt]
                given_ok = latest.given_at is not None and latest.given_at <= now_dt
                if not given_ok and not van_known and latest.handed_at is not None:
                    rv, rl_t = latest.runs[rid]
                    copied_dup = self._entries_have_dup_child(latest.entries[rid], aliases_now, deleted_now)
                    copied = RunList(
                        van=rv,
                        leaves=rl_t,
                        cancelled=False,
                        entries=self._remap_entries_for_aliases_and_deletes(latest.entries[rid], aliases_now, deleted_now),
                    )
            needs_set = oracle_needs(
                comp_now, comp_cut, told, copied,
                usual_now=usual_lists.get(rid),
                today=target_date, place=place, cutoff_dt=cutoff_dt, has_van_gone=bool(vg_children),
            )
            # Point 18b: an issue that named both numbers differs from any single-child list until told again.
            if place != "over" and (copied_dup or (has_ti is not None and has_ti.seq in dup_seqs)):
                has_differs_dup = (
                    (has_ti is not None and has_ti.seq in dup_seqs)
                    or not _same_run_list(
                        comp_now,
                        (has_ti.run_list if has_ti.date == target_date else has_ti.usual_list) if has_ti is not None else None,
                        has_ti.date if has_ti is not None else None,
                        today=target_date,
                    )
                )
                copy_state_dup = (
                    "none" if copied is None
                    else ("stale" if copied_dup or not _same_run_list(comp_now, copied, target_date, today=target_date) else "fits")
                )
                if has_differs_dup:
                    if copy_state_dup in ("none", "stale"):
                        needs_set.discard("confirm_pasted")
                        needs_set.add("give")
                        if has_ti is not None and has_ti.date < target_date:
                            u_now = usual_lists.get(rid)
                            if (u_now is None and has_ti.usual_list is not None and len(has_ti.usual_list.entries) > 0) or u_now is not None:
                                needs_set.add("usual_changed")
                    elif copy_state_dup == "fits" and place != "open":
                        needs_set.discard("give")
                        needs_set.add("confirm_pasted")
                elif copy_state_dup == "stale":
                    needs_set.discard("give")
                    needs_set.add("confirm_pasted")
                if place != "open" and has_ti is not None and has_ti.seq in dup_seqs:
                    # A dup-child telling differs from comp_now, so it cannot settle a late change.
                    comp_same_cut = (
                        comp_now.cancelled == comp_cut.cancelled
                        and comp_now.van == comp_cut.van
                        and comp_now.leaves == comp_cut.leaves
                        and comp_now.entries == comp_cut.entries
                    )
                    told_since_here = [t for t in told if t.date == target_date and t.first_told_at >= cutoff_dt]
                    late_dup = (not comp_same_cut) or any(
                        t.seq in dup_seqs or not _same_run_list(comp_now, t.run_list, t.date, today=target_date)
                        for t in told_since_here
                    )
                    if late_dup:
                        needs_set.add("ask_driver")
            if place != "over":
                rl_un = unmasked.get(rid)
                if rl_un is not None and not rl_un.cancelled:
                    for cid, _stop, rk, _at in rl_un.entries:
                        if rk[0] == "call" and may_call.get((cid, rk[1] or ""), True) is False:
                            needs_set.add("receiver_not_called")
                            break
            enriched[rid] = (needs_set, exp_has, exp_missed, frozenset(vg_children), place)
        return enriched


def _exact_ride_was_people(tr: WeekPeopleTracker, date_str: str, cid: str, scope: str) -> dict[str, Any]:
    aliases = tr._aliases_at(tr.now_dt)
    rc = _resolve_alias(cid, aliases)
    ride_spans, _ = tr._usual_ride_spans_raw(at_dt=tr.now_dt)
    s: dict[str, Any] | None = None
    best_key: tuple[bool, str] | None = None
    for (raw_c, way), spans in ride_spans.items():
        if way != "home" or _resolve_alias(raw_c, aliases) != rc:
            continue
        sp = _pick_span(spans, date_str)
        if sp is None:
            continue
        rk = (raw_c == rc, sp["from"])
        if best_key is None or rk >= best_key:
            best_key = rk
            s = sp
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
        if action == "ride_set" and rc in {_resolve_alias(x, aliases) for x in inp["children"]}:
            cur["mode"] = inp["mode"]
            cur["run"] = inp.get("run")
            if "stop" in inp:
                cur["stop"] = inp["stop"]
            if "receive" in inp:
                cur["receive"] = copy.deepcopy(inp["receive"])
        elif action == "stop_set" and _resolve_alias(inp["child"], aliases) == rc:
            cur["stop"] = inp["stop"]
        elif action == "receiver_set" and _resolve_alias(inp["child"], aliases) == rc:
            cur["receive"] = copy.deepcopy(inp["receive"])
    return cur


def _alive_children(tr: WeekPeopleTracker, base_children: list[str]) -> list[str]:
    deleted = tr._deleted_at(tr.now_dt)
    aliases = tr._aliases_at(tr.now_dt)
    out = []
    seen: set[str] = set()
    for c in base_children:
        rc = _resolve_alias(c, aliases)
        if rc in deleted or c in deleted or rc in seen:
            continue
        seen.add(rc)
        out.append(rc)
    return out


def _generate_people_step(
    rng: random.Random,
    tr: WeekPeopleTracker,
    day_idx: int,
    day_date: str,
    at_time: str,
    base_children: list[str],
    *,
    last_kind: str | None,
) -> StepSpec:
    alive = _alive_children(tr, base_children)
    if not alive:
        return _parent_generate_step(rng, tr, day_idx, day_date, at_time, base_children[:1], last_kind=last_kind)

    aliases = tr._aliases_at(tr.now_dt)
    deleted = tr._deleted_at(tr.now_dt)
    enrols = tr._enrolments_at(tr.now_dt)
    may_call = tr._may_call_at(tr.now_dt)

    open_enrols = [
        eid for eid, en in enrols.items()
        if en["left"] is None and _resolve_alias(en["child"], aliases) in alive
    ]
    mon_enrols = [
        eid for eid in open_enrols
        if (t := _pick_span(enrols[eid]["terms"], day_date)) is not None
        and t["weekdays"] is not None
        and WEEKDAY in t["weekdays"]
        and len(t["weekdays"]) >= 2
    ]
    can_same_child = (
        "k_dup" in [c["child"] for c in tr.base_academy["children"]]
        and "k_dup" not in aliases
        and "k_dup" not in deleted
        and "k1" not in deleted
    )
    barred_pairs = [
        (c, p) for (c, p), mc in may_call.items()
        if mc is False and _resolve_alias(c, aliases) in alive
    ]
    allowed_pairs = [
        (c, p) for (c, p), mc in may_call.items()
        if mc is True and _resolve_alias(c, aliases) in alive
    ]
    # Keep at least 1 child alive during delete.
    deletable = [c for c in alive if c != "k2" and len(alive) >= 2]

    # Pick whether to do one of the new people presses (~45%) or a parent press (~55%).
    if rng.random() < 0.50:
        step = _parent_generate_step(rng, tr, day_idx, day_date, at_time, alive, last_kind=last_kind)
        return step

    weights: dict[str, int] = {
        "person_bar": 8 if allowed_pairs else 0,
        "person_allow": 10 if barred_pairs else 0,
        "enrolment_end": 5 if (open_enrols and day_idx >= 1) else 0,
        "enrolment_drop_mon": 6 if mon_enrols else 0,
        "enrolment_preview": 2 if mon_enrols else 0,
        "same_child": 9 if can_same_child else 0,
        "weekday_confirm_preview": 5,
        "weekday_confirm_apply": 8 if tr.last_confirm_digest is not None else 0,
        "ride_multi_today": 6 if len(alive) >= 2 else 0,
        "ride_multi_from_date": 6 if len(alive) >= 2 else 0,
        "ride_omit_today": 5,
        "ride_omit_from_date": 5,
    }
    total = sum(weights.values())
    if total == 0:
        return _parent_generate_step(rng, tr, day_idx, day_date, at_time, alive, last_kind=last_kind)

    kinds = list(PEOPLE_PRESS_KINDS)
    kind = rng.choices(kinds, weights=[weights[k] for k in kinds], k=1)[0]
    future_date = rng.choice(MONDAYS[day_idx:])
    params: dict[str, Any] = {}

    if kind == "person_bar":
        cid, pid = rng.choice(allowed_pairs)
        params = {"child": cid, "person": pid}
    elif kind == "person_allow":
        cid, pid = rng.choice(barred_pairs)
        params = {"child": cid, "person": pid}
    elif kind == "enrolment_end":
        eid = rng.choice(open_enrols)
        # Either left=today (unchanged today, dropped next week) or left=prev week (dropped now).
        left_choice = rng.choice([day_date, _prev_day(day_date)])
        params = {"enrolment": eid, "left": left_choice, "reason": rng.choice(["moved", "schedule", "graduated", "other"])}
    elif kind in ("enrolment_drop_mon", "enrolment_preview"):
        eid = rng.choice(mon_enrols)
        en = enrols[eid]
        cur_t = _pick_span(en["terms"], day_date)
        assert cur_t is not None and cur_t["weekdays"] is not None
        new_wds = [w for w in cur_t["weekdays"] if w != WEEKDAY]
        params = {
            "enrolment": eid,
            "child": en["child"],
            "subject": en["subject"],
            "new_weekdays": new_wds,
            "from_date": future_date,
            "preview": kind == "enrolment_preview",
        }
    elif kind == "same_child":
        params = {"keep": "k1", "merge": "k_dup", "decided": True}
    elif kind == "weekday_confirm_preview":
        params = {"first_day": day_date, "ways": ["home"]}
    elif kind == "weekday_confirm_apply":
        params = {"first_day": day_date, "ways": ["home"], "digest": tr.last_confirm_digest}
    elif kind in ("ride_multi_today", "ride_multi_from_date"):
        pair = rng.sample(alive, 2)
        mode = rng.choice(["run", "run", "self", "fetched"])
        omit_stop = rng.random() < 0.6
        omit_recv = rng.random() < 0.6
        params = {
            "children": pair,
            "mode": mode,
            "run": rng.choice(RUN_IDS) if mode == "run" else None,
            "omit_stop": omit_stop,
            "omit_recv": omit_recv,
            "stop": None if omit_stop else rng.choice(STOPS),
            "receive_kind": rng.choice(["alone", "not_known"]),
            "from_date": future_date,
        }
    elif kind in ("ride_omit_today", "ride_omit_from_date"):
        cid = rng.choice(alive)
        mode = rng.choice(["run", "self", "fetched"])
        params = {
            "children": [cid],
            "mode": mode,
            "run": rng.choice(RUN_IDS) if mode == "run" else None,
            "omit_stop": rng.random() < 0.7,
            "omit_recv": rng.random() < 0.7,
            "stop": rng.choice(STOPS),
            "receive_kind": rng.choice(["alone", "not_known"]),
            "from_date": future_date,
        }
    elif kind == "child_delete":
        params = {"child": rng.choice(deletable)}

    return StepSpec(day_date=day_date, at_time=at_time, kind=kind, params=params)


def _people_step_to_call(
    tr: WeekPeopleTracker,
    step: StepSpec,
    issue_id_map: dict[str, str],
) -> tuple[str, dict[str, Any], Any, str] | None:
    """Resolve StepSpec -> (action, input, was, role)."""
    kind = step.kind
    p = step.params
    d = step.day_date

    if kind not in PEOPLE_PRESS_KINDS:
        # Delegate to parent, but recompute ride_set/stop_set/receiver_set `was` with alias support.
        call = _parent_step_to_call(tr, step, issue_id_map)
        if call is None:
            return None
        action, inp, was = call
        if action == "ride_set":
            was = [_exact_ride_was_people(tr, inp["date"], c, inp["scope"]) for c in inp["children"]]
        elif action == "stop_set":
            was = _exact_ride_was_people(tr, inp["date"], inp["child"], inp["scope"])["stop"]
        elif action == "receiver_set":
            was = _exact_ride_was_people(tr, inp["date"], inp["child"], inp["scope"])["receive"]
        return (action, inp, was, "head")

    if kind in ("person_bar", "person_allow"):
        cid, pid = p["child"], p["person"]
        cur = tr._person_state(cid, pid)
        inp = {
            "person": pid,
            "label": cur["label"],
            "phone": cur["phone"],
            "child": cid,
            "relation": cur["relation"],
            "is_contact": cur["is_contact"],
            "may_call": (kind == "person_allow"),
        }
        return ("person_set", inp, cur, "head")

    if kind == "enrolment_end":
        eid = p["enrolment"]
        enrols = tr._enrolments_at(tr.now_dt)
        if eid not in enrols or enrols[eid]["left"] is not None:
            return None
        return ("enrolment_end", {"enrolment": eid, "left": p["left"], "reason": p["reason"]}, None, "head")

    if kind in ("enrolment_drop_mon", "enrolment_preview"):
        eid = p["enrolment"]
        enrols = tr._enrolments_at(tr.now_dt)
        if eid not in enrols:
            return None
        en = enrols[eid]
        cur_t = _pick_span(en["terms"], p["from_date"])
        if cur_t is None:
            return None
        is_preview = bool(p.get("preview", False))
        new_wds = p["new_weekdays"]
        inp = {
            "enrolment": eid,
            "child": en["child"],
            "subject": en["subject"],
            "times_per_week": max(1, len(new_wds)),
            "weekdays": new_wds,
            "from": p["from_date"],
            "preview": is_preview,
        }
        was = None if is_preview else {"times_per_week": cur_t["times_per_week"], "weekdays": copy.deepcopy(cur_t["weekdays"])}
        return ("enrolment_set", inp, was, "head")

    if kind == "same_child":
        return ("same_child", {"keep": p["keep"], "merge": p["merge"], "decided": bool(p["decided"])}, None, "head")

    if kind == "weekday_confirm_preview":
        inp = {
            "period": PERIOD,
            "weekday": WEEKDAY,
            "ways": list(p["ways"]),
            "first_day": p["first_day"],
            "moves": [],
            "preview": True,
            "digest": None,
        }
        return ("weekday_confirm", inp, None, "head")

    if kind == "weekday_confirm_apply":
        digest = tr.last_confirm_digest or p.get("digest")
        if not digest:
            return None
        was = tr._weekday_state_at(tr.now_dt)
        inp = {
            "period": PERIOD,
            "weekday": WEEKDAY,
            "ways": list(p["ways"]),
            "first_day": p["first_day"],
            "moves": [],
            "preview": False,
            "digest": digest,
        }
        return ("weekday_confirm", inp, was, "head")

    if kind in ("ride_multi_today", "ride_multi_from_date", "ride_omit_today", "ride_omit_from_date"):
        scope = "today" if "today" in kind else "from_date"
        date_arg = d if scope == "today" else p["from_date"]
        cids = list(p["children"])
        was = [_exact_ride_was_people(tr, date_arg, c, scope) for c in cids]
        inp: dict[str, Any] = {
            "children": cids,
            "way": "home",
            "mode": p["mode"],
            "scope": scope,
            "date": date_arg,
        }
        if p["mode"] == "run":
            inp["run"] = p["run"]
        if not p.get("omit_stop", True):
            inp["stop"] = p["stop"]
        if not p.get("omit_recv", True):
            rk = p.get("receive_kind", "alone")
            inp["receive"] = {"kind": rk}
        if scope == "from_date":
            inp["weekdays"] = [WEEKDAY]
        return ("ride_set", inp, was, "head")

    if kind == "child_delete":
        cid = p["child"]
        deleted = tr._deleted_at(tr.now_dt)
        if cid in deleted:
            return None
        return ("child_delete", {"child": cid}, None, "keeper")

    raise ValueError(f"unknown people press kind: {kind}")


def _checkpoints_for_day(tr: WeekPeopleTracker, date_str: str) -> list[tuple[datetime, str]]:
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


def _entries_from_service(raw_entries: list[dict[str, Any]]) -> frozenset[Entry]:
    ents: list[Entry] = []
    for e in raw_entries:
        stop = e["stop"]["id"] if isinstance(e.get("stop"), dict) else e.get("stop")
        ents.append((e["child"], stop, _recv_key(e["receive"]), e.get("at")))
    return frozenset(ents)


def _entries_summary(entries: frozenset[Entry]) -> list[tuple[Any, ...]]:
    return sorted(
        ((cid, stop, rk[0], rk[1], at) for (cid, stop, rk, at) in entries),
        key=lambda t: (t[0] or "", t[1] or "", t[2] or "", t[3] or "", t[4] or ""),
    )


def _safe_has_summary(h: tuple[str, str, str, frozenset[Entry]] | None) -> Any:
    if h is None:
        return None
    from_date, van, leaves, entries = h
    return {
        "from_date": from_date,
        "van": van,
        "leaves": leaves,
        "entries": _entries_summary(entries),
    }


class PeopleStats:
    def __init__(self) -> None:
        self.comparisons = 0
        self.entry_checks = 0
        self.may_call_checks = 0
        self.missed_checks = 0
        self.missed_true = 0
        self.van_gone_checks = 0
        self.van_gone_true = 0
        self.accepted: dict[str, int] = {k: 0 for k in ALL_PRESS_KINDS}
        self.refused: dict[str, int] = {k: 0 for k in ALL_PRESS_KINDS}
        self.rows: dict[str, int] = {r: 0 for r in PEOPLE_ROWS}


def _bump_row(stats: PeopleStats | None, kind: str) -> None:
    if stats is None:
        return
    mapping = {
        "person_bar": "row1_person_bar",
        "person_allow": "row1_person_allow",
        "enrolment_end": "row2_enrolment_end",
        "enrolment_drop_mon": "row3_enrolment_drop_mon",
        "same_child": "row4_same_child",
        "weekday_confirm_apply": "row5_weekday_confirm",
        "ride_multi_today": "row12_ride_multi_or_omit",
        "ride_multi_from_date": "row12_ride_multi_or_omit",
        "ride_omit_today": "row12_ride_multi_or_omit",
        "ride_omit_from_date": "row12_ride_multi_or_omit",
    }
    rk = mapping.get(kind)
    if rk is not None:
        stats.rows[rk] += 1


def _compare_people(
    tr: WeekPeopleTracker,
    date_str: str,
    label: str,
    stats: PeopleStats | None,
) -> list[dict[str, Any]]:
    try:
        st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{date_str}", None, role="head")
    except Exception as exc:
        return [{
            "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": "*",
            "field": "crash", "expected": "HTTP 200", "actual": f"{type(exc).__name__}: {exc}",
        }]
    if st != 200:
        raise AssertionError(f"GET /api/day/{date_str} returned HTTP {st}: {day}")

    expected = tr.expected_status_on(tr.now_dt, date_str)
    comp_lists = tr.compute_lists(at_dt=tr.now_dt, target_date=date_str)
    may_call = tr._may_call_at(tr.now_dt)
    deleted = tr._deleted_at(tr.now_dt)

    actual_runs = {r["run"]: r for r in day["runs"]}
    actual_vg_by_run: dict[str, set[str]] = {}
    for a in day["attention"]:
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
            actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])

    diffs: list[dict[str, Any]] = []

    # Check deleted children absent from day["children"] and from every run/has.
    if deleted:
        day_cids = {c["child"] for c in day["children"]}
        leaked_day = sorted(day_cids & deleted)
        if leaked_day:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": "*",
                "field": "deleted_in_children", "expected": [], "actual": leaked_day,
            })

    excluded = EXCLUDED_NEEDS - {"receiver_not_called"}

    for rid in sorted(set(expected) | set(actual_runs)):
        if stats is not None:
            stats.comparisons += 1
        exp_needs, exp_has, exp_missed, exp_vg, place = expected.get(
            rid, (set(), None, False, frozenset(), "open")
        )
        r = actual_runs.get(rid)
        if r is None:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "missing_run", "expected": True, "actual": False,
            })
            continue

        # 1. Check no barred person stands in any computed list entry!
        if stats is not None:
            stats.may_call_checks += 1
        for e in r["entries"]:
            rec = e["receive"]
            if rec["kind"] == "call":
                who_id = rec["who"]["id"]
                if may_call.get((e["child"], who_id), True) is False:
                    diffs.append({
                        "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                        "field": "barred_person_in_list",
                        "expected": "not_known",
                        "actual": f"{e['child']}:call:{who_id}",
                    })

        # 2. Check computed entries match oracle
        if stats is not None:
            stats.entry_checks += 1
        exp_rl = comp_lists.get(rid)
        act_entries = _entries_from_service(r["entries"])
        exp_entries = exp_rl.entries if exp_rl is not None else frozenset()
        if exp_entries != act_entries:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "entries",
                "expected": _entries_summary(exp_entries),
                "actual": _entries_summary(act_entries),
            })

        # 3. Check needs (including receiver_not_called!)
        act_needs = set(r["needs"]) - excluded
        if exp_needs != act_needs:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "needs", "expected": sorted(exp_needs), "actual": sorted(act_needs),
                "exp_has": _safe_has_summary(exp_has), "act_has": _safe_has_summary(_has_from_service(r.get("has"))),
            })

        # 4. Check has
        act_has = _has_from_service(r.get("has"))
        if exp_has != act_has:
            diffs.append({
                "date": date_str, "at": _iso(tr.now_dt), "label": label, "run": rid,
                "field": "has", "expected": _safe_has_summary(exp_has), "actual": _safe_has_summary(act_has),
                "exp_needs": sorted(exp_needs), "act_needs": sorted(act_needs),
            })

        # 5. Check missed & van_gone at/after departure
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


def _people_diff_sig(d: dict[str, Any]) -> tuple[Any, ...]:
    if d["field"] in ("entries", "barred_person_in_list", "deleted_in_children", "crash"):
        return (d["field"], d["run"], str(d["expected"]), str(d["actual"]))
    return _diff_signature(d)


def replay_people_sequence(
    academy: dict[str, Any],
    steps: list[StepSpec],
    *,
    service_kind: str = "fake",
    stats: PeopleStats | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    tr, close = _make_people_tracker(
        academy, service_kind=service_kind, start_date=MONDAYS[0], skip_validate=True
    )
    try:
        issue_id_map: dict[str, str] = {}
        executed: list[tuple[StepSpec, str, str]] = []
        by_day: dict[str, list[StepSpec]] = {m: [] for m in MONDAYS}
        for s in steps:
            by_day[s.day_date].append(s)

        for day_date in MONDAYS:
            day_steps = sorted(by_day[day_date], key=lambda s: s.at_time)
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            done_cps: set[datetime] = set()

            def _flush_cps(limit_dt: datetime) -> list[dict[str, Any]]:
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
                    found.extend(_compare_people(tr, day_date, f"cp:{tag}", stats))
                    if found:
                        return found
                return found

            for step in day_steps:
                step_dt = _ts(f"{day_date}T{step.at_time}:00+09:00")
                diffs = _flush_cps(step_dt)
                if diffs:
                    return diffs, executed
                if step_dt > tr.now_dt:
                    tr.set_time(_iso(step_dt))
                call = _people_step_to_call(tr, step, issue_id_map)
                if call is None:
                    if stats is not None:
                        stats.refused[step.kind] += 1
                    executed.append((step, "skipped", "precondition_missing"))
                    continue
                action, inp, was, role = call
                if action == "child_delete":
                    tr.allow_host_delete(inp["child"])
                pid = tr.next_press_id("p")
                ans = tr.send(action, inp, was=was, press_id=pid, pressed_at=_iso(step_dt), role=role)
                res = ans.get("result", "")
                if res == "done":
                    if stats is not None:
                        stats.accepted[step.kind] += 1
                        _bump_row(stats, step.kind)
                    if action == "list_handed":
                        orig_ref = step.params.get("created_ref")
                        issue_id_map[orig_ref or inp["issue"]] = inp["issue"]
                    elif action in ("list_given", "driver_knows") and "runs" in inp:
                        orig_ref = step.params.get("created_ref")
                        issue_id_map[orig_ref or pid] = pid
                    elif action == "weekday_confirm" and inp.get("preview") is True:
                        prev = ans.get("preview")
                        if prev is not None:
                            tr.last_confirm_digest = prev["digest"]
                            tr.last_confirm_items = copy.deepcopy(prev["items"])  # type: ignore[attr-defined]
                    elif action == "weekday_confirm" and inp.get("preview") is False:
                        items = getattr(tr, "last_confirm_items", None)
                        if items is not None:
                            tr.confirm_snapshots[pid] = copy.deepcopy(items)
                        tr.last_confirm_digest = None
                    tr.last_own_press_id = pid if ans.get("undo") else None
                    tr.accepted_presses.append(pid)
                    executed.append((step, "done", f"{action}({pid}) {inp}"))
                else:
                    if stats is not None:
                        stats.refused[step.kind] += 1
                    executed.append((step, f"{res}:{ans.get('code', '')}", f"{action} {inp}"))

                diffs = _compare_people(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return diffs, executed

            diffs = _flush_cps(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return diffs, executed
        return [], executed
    finally:
        close()


def generate_and_run_people_sequence(
    rng: random.Random,
    stats: PeopleStats,
    *,
    service_kind: str = "fake",
) -> tuple[dict[str, Any], list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    num_children = rng.choice([3, 4])
    mon_state = "draft" if rng.random() < 0.35 else "usual"
    k_dup_run = None
    academy = _make_people_academy(num_children, mon_state=mon_state, include_k_dup=True, k_dup_run=k_dup_run)
    base_children = [f"k{i}" for i in range(1, num_children + 1)] + ["k_dup"]

    tr, close = _make_people_tracker(
        academy, service_kind=service_kind, start_date=MONDAYS[0], skip_validate=True
    )
    try:
        issue_id_map: dict[str, str] = {}
        recorded_steps: list[StepSpec] = []
        executed: list[tuple[StepSpec, str, str]] = []

        for day_idx, day_date in enumerate(MONDAYS):
            tr.set_date(day_date, f"{day_date}T08:59:00+09:00")
            n_presses = rng.randint(6, 13)
            mins = sorted(rng.sample(range(9 * 60, 18 * 60), n_presses))
            done_cps: set[datetime] = set()
            last_kind: str | None = None

            def _flush_cps(limit_dt: datetime) -> list[dict[str, Any]]:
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
                    found.extend(_compare_people(tr, day_date, f"cp:{tag}", stats))
                    if found:
                        return found
                return found

            for m in mins:
                at_time = f"{m // 60:02d}:{m % 60:02d}"
                step_dt = _ts(f"{day_date}T{at_time}:00+09:00")
                diffs = _flush_cps(step_dt)
                if diffs:
                    return academy, recorded_steps, diffs, executed
                if step_dt > tr.now_dt:
                    tr.set_time(_iso(step_dt))
                step = _generate_people_step(rng, tr, day_idx, day_date, at_time, base_children, last_kind=last_kind)
                call = _people_step_to_call(tr, step, issue_id_map)
                if call is None:
                    stats.refused[step.kind] += 1
                    last_kind = step.kind
                    continue
                action, inp, was, role = call
                if action == "child_delete":
                    tr.allow_host_delete(inp["child"])
                pid = tr.next_press_id("p")
                ans = tr.send(action, inp, was=was, press_id=pid, pressed_at=_iso(step_dt), role=role)
                res = ans.get("result", "")
                if res == "done":
                    stats.accepted[step.kind] += 1
                    _bump_row(stats, step.kind)
                    if action == "list_handed":
                        step.params["created_ref"] = inp["issue"]
                        issue_id_map[inp["issue"]] = inp["issue"]
                    elif action in ("list_given", "driver_knows") and "runs" in inp:
                        step.params["created_ref"] = pid
                        issue_id_map[pid] = pid
                    elif action == "weekday_confirm" and inp.get("preview") is True:
                        prev = ans.get("preview")
                        if prev is not None:
                            tr.last_confirm_digest = prev["digest"]
                            tr.last_confirm_items = copy.deepcopy(prev["items"])  # type: ignore[attr-defined]
                    elif action == "weekday_confirm" and inp.get("preview") is False:
                        items = getattr(tr, "last_confirm_items", None)
                        if items is not None:
                            tr.confirm_snapshots[pid] = copy.deepcopy(items)
                        tr.last_confirm_digest = None
                    tr.last_own_press_id = pid if ans.get("undo") else None
                    tr.accepted_presses.append(pid)
                    recorded_steps.append(step)
                    executed.append((step, "done", f"{action}({pid}) {inp}"))
                else:
                    stats.refused[step.kind] += 1
                    executed.append((step, f"{res}:{ans.get('code', '')}", f"{action} {inp}"))
                last_kind = step.kind

                diffs = _compare_people(tr, day_date, f"after:{step.kind}", stats)
                if diffs:
                    return academy, recorded_steps, diffs, executed

            diffs = _flush_cps(_ts(f"{day_date}T23:59:00+09:00"))
            if diffs:
                return academy, recorded_steps, diffs, executed

        return academy, recorded_steps, [], executed
    finally:
        close()


def shrink_people_sequence(
    academy: dict[str, Any],
    steps: list[StepSpec],
    target_diff: dict[str, Any],
    *,
    service_kind: str = "fake",
) -> tuple[list[StepSpec], list[dict[str, Any]], list[tuple[StepSpec, str, str]]]:
    target_sig = _people_diff_sig(target_diff)
    cur = list(steps)
    cur_diffs = [target_diff]
    cur_exec: list[tuple[StepSpec, str, str]] = []

    def _keeps(cand: list[StepSpec]) -> tuple[list[dict[str, Any]], list[tuple[StepSpec, str, str]]] | None:
        diffs, ex = replay_people_sequence(academy, cand, service_kind=service_kind)
        matched = [d for d in diffs if _people_diff_sig(d) == target_sig]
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
        diffs, cur_exec = replay_people_sequence(academy, cur, service_kind=service_kind)
        if diffs:
            cur_diffs = diffs
    return cur, cur_diffs, cur_exec


class WeeksPeopleAtRandomTests(unittest.TestCase):
    def _run_for_service(self, service_kind: str, sequences: int) -> None:
        seed_env = os.environ.get("PEOPLE_SEED")
        seed = int(seed_env) if seed_env is not None else 20270301
        rng = random.Random(seed)
        stats = PeopleStats()

        print(f"\n[{service_kind}] PEOPLE_SEED={seed} sequences={sequences}")
        found_by_sig: dict[tuple[Any, ...], str] = {}
        diff_counts: dict[tuple[Any, ...], int] = {}

        for seq_idx in range(sequences):
            acad, steps, diffs, _ex = generate_and_run_people_sequence(
                rng, stats, service_kind=service_kind
            )
            if diffs:
                sig = _people_diff_sig(diffs[0])
                diff_counts[sig] = diff_counts.get(sig, 0) + 1
                if sig not in found_by_sig:
                    short_steps, short_diffs, short_exec = shrink_people_sequence(
                        acad, steps, diffs[0], service_kind=service_kind
                    )
                    n_kids = sum(1 for c in acad["children"] if c["child"].startswith("k") and len(c["child"]) == 2)
                    found_by_sig[sig] = _format_failure(
                        service_kind, seed, seq_idx, n_kids, short_steps, short_diffs, short_exec
                    )

        print(
            f"[{service_kind}] Comparisons: {stats.comparisons}, entries: {stats.entry_checks}, "
            f"may_call: {stats.may_call_checks}, missed: {stats.missed_checks} (true={stats.missed_true}), "
            f"van_gone: {stats.van_gone_checks} (true={stats.van_gone_true})"
        )
        print(f"[{service_kind}] Rows reached:")
        unreached = []
        for r in PEOPLE_ROWS:
            cnt = stats.rows[r]
            print(f"  {r:<28} {cnt:5d}")
            if cnt == 0:
                unreached.append(r)
        print(f"[{service_kind}] People press counts (accepted / refused):")
        for k in PEOPLE_PRESS_KINDS:
            print(f"  {k:<28} {stats.accepted[k]:5d} / {stats.refused[k]:5d}")

        failures: list[str] = []
        if found_by_sig:
            total = sum(diff_counts.values())
            print(f"[{service_kind}] Distinct diff signatures: {len(found_by_sig)} (in {total}/{sequences} sequences)")
            for sig, text in found_by_sig.items():
                print(f"\n[{diff_counts[sig]}x] {text}")
            failures.append(
                f"{len(found_by_sig)} distinct diff signature(s) across {total}/{sequences} sequences (seed={seed})"
            )
        if unreached:
            failures.append(f"rows never reached: {', '.join(unreached)}")
        if failures:
            self.fail(f"[{service_kind}] " + "; ".join(failures))

    def test_people_weeks_at_random_fake(self) -> None:
        sequences = int(os.environ.get("PEOPLE_SEQUENCES", "25"))
        self._run_for_service("fake", sequences)

    def test_people_weeks_at_random_real(self) -> None:
        sequences = int(os.environ.get("PEOPLE_REAL_SEQUENCES", "8"))
        self._run_for_service("real", sequences)


class ContractChecks(unittest.TestCase):
    """Contract-level checks for presses rejected by api.schema.json."""

    def test_ride_set_mode_none_refused_by_both_services(self) -> None:
        acad = _make_people_academy(3, include_k_dup=False)
        for sk in ("fake", "real"):
            with self.subTest(service=sk):
                tr, close = _make_people_tracker(copy.deepcopy(acad), service_kind=sk, start_date=MONDAYS[0])
                try:
                    tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    body = {
                        "press": "rs_none_p",
                        "action": "ride_set",
                        "input": {
                            "children": ["k1", "k2"],
                            "way": "home",
                            "mode": "none",
                            "scope": "from_date",
                            "date": MONDAYS[1],
                            "weekdays": [WEEKDAY],
                        },
                        "saw": {"gen": 1, "day": 0},
                        "was": [
                            {"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1a"}},
                            {"child": "k2", "mode": "run", "run": "r1", "stop": "st2", "receive": {"kind": "call", "who": "g2a"}},
                        ],
                        "proposal": None,
                        "line": True,
                        "pressed_at": f"{MONDAYS[0]}T10:00:00+09:00",
                        "clock_off": 0,
                    }
                    st, ans = tr.svc.request(DEVICE, "POST", "/api/press", body, role="head")
                    self.assertEqual((st, ans.get("code")), (400, "invalid_input"))
                finally:
                    close()

    def test_child_delete_refused_as_not_open_by_both_services(self) -> None:
        """Point 16: deletion is not open now; child_delete answers not_open on both services."""
        acad = _make_people_academy(3, include_k_dup=False)
        for sk in ("fake", "real"):
            with self.subTest(service=sk):
                tr, close = _make_people_tracker(
                    copy.deepcopy(acad), service_kind=sk, start_date=MONDAYS[0], deletion_open=False
                )
                try:
                    tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    ans = tr.send("child_delete", {"child": "k1"}, press_id="cd_refused", role="keeper")
                    self.assertEqual(ans.get("result"), "refused")
                    self.assertEqual(ans.get("code"), "not_open")
                finally:
                    close()

    def test_enrolment_drop_weekday_held_by_other_enrolment(self) -> None:
        """Dropping a weekday ends usual rides only if no other enrolment in force on/after from_date knows that weekday."""
        for sk in ("fake", "real"):
            with self.subTest(service=sk, case="second_enrolment"):
                acad = _make_people_academy(3, include_k_dup=False, extra_enrolment_k1=True)
                tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
                try:
                    tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    prev = tr.send(
                        "enrolment_set",
                        {"enrolment": "e1", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["tue"], "from": MONDAYS[1], "preview": True},
                    )
                    self.assertEqual(prev["preview"]["ends"], [])
                    ans = tr.send(
                        "enrolment_set",
                        {"enrolment": "e1", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["tue"], "from": MONDAYS[1], "preview": False},
                        was={"times_per_week": 2, "weekdays": [WEEKDAY, "tue"]},
                    )
                    self.assertEqual(ans["result"], "done")
                    self.assertEqual(ans["preview"]["ends"], [])
                    st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[1]}", None, role="head")
                    self.assertEqual(st, 200)
                    r1 = next(r for r in day["runs"] if r["run"] == "r1")
                    self.assertIn("k1", [e["child"] for e in r1["entries"]])
                finally:
                    close()

            with self.subTest(service=sk, case="same_child_enrolment"):
                acad = _make_people_academy(3, include_k_dup=True, k_dup_run=None)
                tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
                try:
                    tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True})
                    ans = tr.send(
                        "enrolment_set",
                        {"enrolment": "e1", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["tue"], "from": MONDAYS[1], "preview": False},
                        was={"times_per_week": 2, "weekdays": [WEEKDAY, "tue"]},
                    )
                    self.assertEqual(ans["result"], "done")
                    self.assertEqual(ans["preview"]["ends"], [])
                    st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[1]}", None, role="head")
                    self.assertEqual(st, 200)
                    r1 = next(r for r in day["runs"] if r["run"] == "r1")
                    self.assertIn("k1", [e["child"] for e in r1["entries"]])
                finally:
                    close()

            with self.subTest(service=sk, case="unknown_weekdays_does_not_hold"):
                acad = _make_people_academy(3, include_k_dup=False, extra_enrolment_k1=True)
                for en in acad["enrolments"]:
                    if en["enrolment"] == "e1_art":
                        en["terms"][0]["weekdays"] = None
                tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
                try:
                    tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    ans = tr.send(
                        "enrolment_set",
                        {"enrolment": "e1", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["tue"], "from": MONDAYS[1], "preview": False},
                        was={"times_per_week": 2, "weekdays": [WEEKDAY, "tue"]},
                    )
                    self.assertEqual(ans["result"], "done")
                    self.assertEqual({e["weekday"] for e in ans["preview"]["ends"]}, {WEEKDAY})
                    st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[1]}", None, role="head")
                    self.assertEqual(st, 200)
                    r1 = next(r for r in day["runs"] if r["run"] == "r1")
                    self.assertNotIn("k1", [e["child"] for e in r1["entries"]])
                finally:
                    close()

            with self.subTest(service=sk, case="future_term_holds_past_left_does_not"):
                acad = _make_people_academy(3, include_k_dup=False, extra_enrolment_k1=True)
                for en in acad["enrolments"]:
                    if en["enrolment"] == "e1_art":
                        en["joined"] = MONDAYS[2]
                        en["terms"][0]["from"] = MONDAYS[2]
                tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
                try:
                    tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    prev = tr.send(
                        "enrolment_set",
                        {"enrolment": "e1", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["tue"], "from": MONDAYS[1], "preview": True},
                    )
                    self.assertEqual(prev["preview"]["ends"], [])
                finally:
                    close()
                acad2 = _make_people_academy(3, include_k_dup=False, extra_enrolment_k1=True)
                for en in acad2["enrolments"]:
                    if en["enrolment"] == "e1_art":
                        en["left"] = MONDAYS[0]
                        en["terms"][0]["to"] = MONDAYS[0]
                tr2, close2 = _make_people_tracker(acad2, service_kind=sk, start_date=MONDAYS[0])
                try:
                    tr2.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                    prev2 = tr2.send(
                        "enrolment_set",
                        {"enrolment": "e1", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["tue"], "from": MONDAYS[1], "preview": True},
                    )
                    self.assertEqual({e["weekday"] for e in prev2["preview"]["ends"]}, {WEEKDAY})
                finally:
                    close2()


class Found(unittest.TestCase):
    """True faults discovered by randomized people/plan testing (kept red intentionally)."""

    def _for_both(self, fn: Callable[[str], None]) -> None:
        for sk in ("fake", "real"):
            with self.subTest(service=sk):
                fn(sk)

    def test_1_same_child_alias_stop_none_crashes_day_read(self) -> None:
        """BOTH services crash with TypeError on GET /api/day after same_child joins two entries where one has stop=None."""
        def _check(sk: str) -> None:
            acad = _make_people_academy(3, include_k_dup=True, k_dup_run=None)
            tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
            try:
                tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:00:00+09:00")
                tr.send(
                    "ride_set",
                    {"children": ["k_dup"], "way": "home", "mode": "run", "run": "r1", "scope": "today", "date": MONDAYS[0]},
                    was=[{"child": "k_dup", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
                )
                rm, ents = tr.issue_entries_input(["r1"], date_str=MONDAYS[0])
                tr.send("list_handed", {"issue": "is_crash", "date": MONDAYS[0], "runs": rm, "entries": ents, "text": "t"})
                tr.set_time(f"{MONDAYS[0]}T10:05:00+09:00")
                tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True})
                st, _day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[0]}", None, role="head")
                self.assertEqual(st, 200)
            finally:
                close()

        self._for_both(_check)

    def test_2_same_child_after_weekday_confirm_drops_kept_child_on_fake(self) -> None:
        """FAKE drops kept child k1 from r1 after k_dup today=fetched + weekday_confirm + same_child (REAL keeps k1)."""
        acad = _make_people_academy(4, include_k_dup=True, k_dup_run=None)
        tr, close = _make_people_tracker(acad, service_kind="fake", start_date=MONDAYS[0])
        try:
            tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:08:00+09:00")
            tr.send(
                "ride_set",
                {"children": ["k_dup"], "way": "home", "mode": "fetched", "scope": "today", "date": MONDAYS[0]},
                was=[{"child": "k_dup", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )
            prev = tr.send(
                "weekday_confirm",
                {"period": PERIOD, "weekday": WEEKDAY, "ways": ["home"], "first_day": MONDAYS[0], "moves": [], "preview": True, "digest": None},
            )
            tr.send(
                "weekday_confirm",
                {"period": PERIOD, "weekday": WEEKDAY, "ways": ["home"], "first_day": MONDAYS[0], "moves": [], "preview": False, "digest": prev["preview"]["digest"]},
                was={"in": "usual", "home": "usual"},
            )
            tr.set_date(MONDAYS[1], f"{MONDAYS[1]}T10:06:00+09:00")
            tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True})
            st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[1]}", None, role="head")
            self.assertEqual(st, 200)
            r1 = next(r for r in day["runs"] if r["run"] == "r1")
            self.assertIn("k1", [e["child"] for e in r1["entries"]], f"fake dropped kept child k1: {r1['entries']}")
        finally:
            close()

    def test_3_same_child_ride_collision_differs_between_services(self) -> None:
        """FAKE (insertion order) and REAL (lexicographic ID order) disagree on which child's ride survives same_child."""
        acad = _make_people_academy(3, include_k_dup=False)
        acad["children"].append({"child": "a_dup", "label": "민수", "tell": "별칭", "birth_year": 2018, "preschool": False, "provisional": True})
        acad["guardians"].append({"person": "g_adup", "label": "민수 어머니", "phone": "010-0000-0101"})
        acad["child_guardians"].append({"child": "a_dup", "person": "g_adup", "relation": "mother", "is_contact": True, "may_call": True})
        acad["enrolments"].append({"enrolment": "e_adup", "child": "a_dup", "subject": "art", "joined": "2027-01-01", "left": None, "leave_reason": None, "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}]})
        acad["usual_rides"].append({"period": PERIOD, "child": "a_dup", "weekday": WEEKDAY, "way": "home", "mode": "run", "run": "r2", "stop": "st3", "receive": {"kind": "call", "who": {"id": "g_adup", "label": "민수 어머니", "relation": "mother"}, "source": "table"}, "from": "2027-01-01", "to": None, "source": "table"})

        def _check(sk: str) -> None:
            tr, close = _make_people_tracker(copy.deepcopy(acad), service_kind=sk, start_date=MONDAYS[0])
            try:
                tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T12:00:00+09:00")
                tr.send("same_child", {"keep": "k1", "merge": "a_dup", "decided": True})
                st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[0]}", None, role="head")
                self.assertEqual(st, 200)
                r1 = next(r for r in day["runs"] if r["run"] == "r1")
                r2 = next(r for r in day["runs"] if r["run"] == "r2")
                self.assertIn("k1", [e["child"] for e in r1["entries"]], f"{sk} moved kept k1 off r1 (r2={r2['entries']})")
            finally:
                close()

        self._for_both(_check)

    def test_4_same_child_after_departure_raises_false_van_gone(self) -> None:
        """BOTH services raise false hard van_gone warning for k1 when k_dup rode r2 at departure and was merged afterwards."""
        def _check(sk: str) -> None:
            acad = _make_people_academy(3, include_k_dup=True, k_dup_run=None)
            tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
            try:
                tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T14:35:00+09:00")
                tr.send(
                    "ride_set",
                    {"children": ["k_dup"], "way": "home", "mode": "run", "run": "r2", "stop": "st1", "receive": {"kind": "alone"}, "scope": "today", "date": MONDAYS[0]},
                    was=[{"child": "k_dup", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
                )
                rm, ents = tr.issue_entries_input(["r2"], date_str=MONDAYS[0])
                tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})
                tr.set_time(f"{MONDAYS[0]}T17:47:00+09:00")
                tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True})
                st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[0]}", None, role="head")
                self.assertEqual(st, 200)
                vg = [a for a in day["attention"] if a["code"] == "van_gone" and a.get("run") == "r2"]
                self.assertEqual(vg, [], f"{sk} raised false van_gone after same_child: {vg}")
            finally:
                close()

        self._for_both(_check)

    def test_5_same_child_after_list_given_duplicates_child_in_has(self) -> None:
        """BOTH services leave duplicate child k1 entries inside r1.has.entries after same_child joins two told IDs."""
        def _check(sk: str) -> None:
            acad = _make_people_academy(3, include_k_dup=True, k_dup_run="r1")
            tr, close = _make_people_tracker(acad, service_kind=sk, start_date=MONDAYS[0])
            try:
                tr.set_date(MONDAYS[0], f"{MONDAYS[0]}T10:21:00+09:00")
                rm, ents = tr.issue_entries_input(["r1", "r2"], date_str=MONDAYS[0])
                tr.send("list_given", {"date": MONDAYS[0], "runs": rm, "entries": ents, "without_text": True})
                tr.set_time(f"{MONDAYS[0]}T15:55:00+09:00")
                tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True})
                st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{MONDAYS[0]}", None, role="head")
                self.assertEqual(st, 200)
                r1 = next(r for r in day["runs"] if r["run"] == "r1")
                cids = [e["child"] for e in r1["has"]["entries"]]
                self.assertEqual(len(cids), len(set(cids)), f"{sk} duplicated child in has.entries: {cids}")
            finally:
                close()

        self._for_both(_check)


if __name__ == "__main__":
    unittest.main()
