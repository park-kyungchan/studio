"""Matrix test: events x place of the van x state of telling (design 4.4).

Every expectation comes solely from `oracle_needs`, a pure function of
"The table of telling" in design 4.4. It never imports studio.fake.rules
and never reads `has`, `told`, or `needs` out of any service response.

Run with: python3 -m unittest tests.test_table -v
"""

from __future__ import annotations

import copy
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from studio.fake.service import Service

KST = timezone(timedelta(hours=9))
TODAY = "2027-02-08"          # Monday
LAST_WEEK = "2027-02-01"      # Previous Monday (same period)
TWO_WEEKS_AGO = "2027-01-25"  # Monday two weeks ago (same period)
WEEKDAY = "mon"
PERIOD = "p1"
DEVICE = "dev_ph"

EXCLUDED_NEEDS = frozenset({
    "receiver_unknown",
    "receiver_not_called",
    "ready_now",
    "changed_after_ready",
})

PLACES: tuple[str, ...] = ("open", "late", "on_the_road", "over")
PLACE_TIMES: dict[str, str] = {
    "open": f"{TODAY}T15:00:00+09:00",         # 50m before r1 leaves (15:50)
    "late": f"{TODAY}T15:35:00+09:00",         # 15m before r1 leaves (15:50)
    "on_the_road": f"{TODAY}T15:55:00+09:00",  # 5m after r1 leaves, before ends (16:10)
    "over": f"{TODAY}T16:20:00+09:00",         # 10m after r1 ends (16:10)
}

STATES: tuple[str, ...] = (
    "never_told",
    "given_equal",
    "known_equal",
    "copied_fits",
    "copied_fits_equal",
    "copied_stale",
    "differs_no_copy",
    "usual_told",
    "exception_told_last_week",
    "first_told_with_exception",
    "removal_hidden_last_week",
    "time_hidden_last_week",
    "stop_hidden_last_week",
    "usual_changed_since",
)


def _ts(value: str) -> datetime:
    norm = value[:-1] + "+00:00" if value.endswith("Z") else value
    dt = datetime.fromisoformat(norm)
    return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt


def _iso(dt: datetime) -> str:
    return dt.astimezone(KST).replace(microsecond=0).isoformat()


def _at_min(date_str: str, hhmm: str) -> datetime:
    hh, mm = hhmm.split(":")
    return datetime.fromisoformat(f"{date_str}T{int(hh):02d}:{int(mm):02d}:00+09:00")


def _recv_key(rec: dict[str, Any]) -> tuple[str, str | None]:
    if rec["kind"] == "call":
        who = rec["who"]
        return ("call", who["id"] if isinstance(who, dict) else who)
    return (rec["kind"], None)


def _recv_in(rec: dict[str, Any]) -> dict[str, Any]:
    if rec["kind"] == "call":
        who = rec["who"]
        return {"kind": "call", "who": who["id"] if isinstance(who, dict) else who}
    return {"kind": rec["kind"]}


Entry = tuple[str, str | None, tuple[str, str | None], str | None]


@dataclass(frozen=True)
class RunList:
    van: str
    leaves: str
    cancelled: bool
    entries: frozenset[Entry]


@dataclass(frozen=True)
class ToldIssue:
    date: str
    order_at: datetime       # copy/press time (for "last" -> has)
    first_told_at: datetime  # first press making it given or known (for late/settled)
    known_at: datetime | None
    seq: int
    kind: str  # "given" or "known"
    run_list: RunList
    usual_list: RunList | None = None
    in_current_stretch: bool = True  # point 10b: False for tellings outside current period's unbroken tail


def _same_run_list(
    a: RunList,
    b: RunList | None,
    b_date: str | None = None,
    *,
    today: str,
) -> bool:
    """Compare a computed RunList against what the driver has (DESIGN 4.4)."""
    if b is None:
        return (not a.cancelled) and len(a.entries) == 0
    if a.cancelled:
        return b_date == today and len(b.entries) == 0
    return (not b.cancelled) and a.van == b.van and a.leaves == b.leaves and a.entries == b.entries


def oracle_needs(
    computed_now: RunList,
    computed_at_cutoff: RunList,
    told_issues: list[ToldIssue],
    copied: RunList | None,
    *,
    usual_now: RunList | None = None,
    today: str,
    place: str,
    cutoff_dt: datetime,
    has_van_gone: bool = False,
    old_list: RunList | None = None,
    opened_by_press: bool = False,
) -> set[str]:
    """Pure oracle from 'The table of telling' (design 4.4) alone."""
    def _same(a: RunList, b: RunList | None, b_date: str | None = None) -> bool:
        return _same_run_list(a, b, b_date, today=today)

    def _same_computed(a: RunList, b: RunList) -> bool:
        return (
            a.cancelled == b.cancelled
            and a.van == b.van
            and a.leaves == b.leaves
            and a.entries == b.entries
        )

    def _eff(t: ToldIssue) -> RunList | None:
        return t.run_list if t.date == today else t.usual_list

    today_told = sorted((t for t in told_issues if t.date == today), key=lambda t: (t.order_at, t.seq))
    earlier_told = sorted(
        (t for t in told_issues if t.date < today and t.in_current_stretch and t.usual_list is not None),
        key=lambda t: (t.date, t.order_at, t.seq),
    )
    has = today_told[-1] if today_told else (earlier_told[-1] if earlier_told else None)
    # Point 10c: when tail in this period is empty and an old_list from another period exists,
    # has stays None; if either holds a child they count as different (even if equal).
    if opened_by_press and not today_told:
        # Rule 14c: he takes the day for a holiday; only a run that holds a child is news.
        has_eq = len(computed_now.entries) == 0
    elif not today_told and has is None and old_list is not None:
        has_eq = (len(old_list.entries) == 0) and (len(computed_now.entries) == 0)
    else:
        has_eq = _same(computed_now, _eff(has) if has else None, has.date if has else None)
    # Rule 9: Only an issue of today, or, when nothing was told today, what he has from before.
    today_known = sorted(
        (t for t in told_issues if t.date == today and t.kind == "known" and t.known_at is not None),
        key=lambda t: (t.known_at or t.order_at, t.seq),
    )
    if today_known:
        last_known = today_known[-1]
        last_known_at = last_known.known_at or last_known.order_at
    elif not today_told and has is not None and has.date < today and has.usual_list is not None:
        last_known = has
        last_known_at = has.known_at or has.first_told_at
    else:
        last_known = None
        last_known_at = None
    told_before = sorted(
        (
            t for t in told_issues
            if t.first_told_at < cutoff_dt
            and (t.date == today or t.in_current_stretch)
            and _eff(t) is not None
        ),
        key=lambda t: (t.date, t.order_at, t.seq),
    )
    given_before = told_before[-1] if told_before else None
    told_since = [t for t in told_issues if t.date == today and t.first_told_at >= cutoff_dt]
    # Rule 6: "He is known to know exactly the computed list, and was told nothing else after that."
    # Nothing else after that means on ANY day, for this van, not only today after the 20 minutes.
    known_settled = (
        last_known is not None
        and last_known_at is not None
        and _same(computed_now, _eff(last_known), last_known.date)
        and not any(
            t.first_told_at > last_known_at
            and not _same(computed_now, t.run_list, t.date)
            for t in told_issues
        )
    )
    settled = known_settled or (
        given_before is not None and _same(computed_now, _eff(given_before), given_before.date) and not told_since
    )
    if place == "over":
        return {"ask_driver"} if (has_van_gone and not settled) else set()
    copy_state = "none" if copied is None else ("fits" if _same(computed_now, copied, today) else "stale")
    needs: set[str] = set()
    if has_eq and copy_state == "stale":
        needs.add("confirm_pasted")
    elif not has_eq and copy_state in ("none", "stale"):
        needs.add("give")
        if has is not None and has.date < today:
            if usual_now is None:
                if has.usual_list is not None and len(has.usual_list.entries) > 0:
                    needs.add("usual_changed")
            elif not _same(usual_now, has.usual_list, today):
                needs.add("usual_changed")
    elif not has_eq and copy_state == "fits" and place != "open":
        needs.add("confirm_pasted")
    late = (not _same_computed(computed_now, computed_at_cutoff)) or any(
        not _same(computed_now, t.run_list, t.date) for t in told_since
    )
    if place != "open" and late and not settled:
        needs.add("ask_driver")
    return needs


def _make_academy(
    *,
    g1_may_call: bool = True,
    mon_state: str = "usual",
    include_k_dup_on_r1: bool = False,
) -> dict[str, Any]:
    """Minimal invented academy for table tests (phone numbers 010-0000-NNNN)."""
    children = [
        {"child": "k1", "label": "민수", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False},
        {"child": "k2", "label": "지우", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
    ]
    guardians = [
        {"person": "g1", "label": "민수 어머니", "phone": "010-0000-0001"},
        {"person": "g1_alt", "label": "민수 이모", "phone": "010-0000-0002"},
        {"person": "g2", "label": "지우 할머니", "phone": "010-0000-0003"},
    ]
    links = [
        {"child": "k1", "person": "g1", "relation": "mother", "is_contact": True, "may_call": g1_may_call},
        {"child": "k1", "person": "g1_alt", "relation": "aunt", "is_contact": False, "may_call": True},
        {"child": "k2", "person": "g2", "relation": "grandmother", "is_contact": True, "may_call": True},
    ]
    enrolments = [
        {
            "enrolment": "e1", "child": "k1", "subject": "music", "joined": "2027-01-01",
            "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
        },
        {
            "enrolment": "e2", "child": "k2", "subject": "art", "joined": "2027-01-01",
            "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
        },
    ]
    usual_rides = [
        {
            "period": PERIOD, "child": "k1", "weekday": WEEKDAY, "way": "in",
            "mode": "run", "run": "r_in", "stop": "st1",
            "receive": {"kind": "call", "who": {"id": "g1", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        },
        {
            "period": PERIOD, "child": "k1", "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": "r1", "stop": "st1",
            "receive": {"kind": "call", "who": {"id": "g1", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        },
        {
            "period": PERIOD, "child": "k2", "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": "r1", "stop": "st2",
            "receive": {"kind": "call", "who": {"id": "g2", "label": "지우 할머니", "relation": "grandmother"}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        },
    ]
    if include_k_dup_on_r1:
        children.append(
            {"child": "k_dup", "label": "민수", "tell": "별칭", "birth_year": 2018, "preschool": False, "provisional": True}
        )
        guardians.append({"person": "g_dup", "label": "민수 어머니", "phone": "010-0000-0001"})
        links.append(
            {"child": "k_dup", "person": "g_dup", "relation": "mother", "is_contact": True, "may_call": True}
        )
        usual_rides.append({
            "period": PERIOD, "child": "k_dup", "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": "r1", "stop": "st2",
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
            {"van": "va", "number": "01가 1001", "seats": 4},
            {"van": "vb", "number": "01가 1002", "seats": 4},
        ],
        "places": [
            {"place": "st1", "label": "솔밭초 정문"},
            {"place": "st2", "label": "나무아파트 앞"},
        ],
        "guardians": guardians,
        "children": children,
        "child_guardians": links,
        "enrolments": enrolments,
        "short_names": [],
        "runs": [
            {"period": PERIOD, "weekday": WEEKDAY, "run": "r_in", "van": "va", "way": "in", "leaves": "14:10", "ends": "14:30", "from": "2027-01-01", "to": None},
            {"period": PERIOD, "weekday": WEEKDAY, "run": "r1", "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-01-01", "to": None},
            {"period": PERIOD, "weekday": WEEKDAY, "run": "r2", "van": "vb", "way": "home", "leaves": "16:50", "ends": "17:10", "from": "2027-01-01", "to": None},
        ],
        "weekday_states": [{"weekday": WEEKDAY, "in": mon_state, "home": mon_state}],
        "usual_rides": usual_rides,
    }


@dataclass
class _IssueRec:
    issue: str
    date: str
    seq: int
    runs: dict[str, tuple[str, str]]  # run_id -> (van, leaves)
    entries: dict[str, frozenset[Entry]]
    made_at: datetime | None = None
    made_seq: int | None = None
    handed_at: datetime | None = None
    given_at: datetime | None = None
    given_presses: list[tuple[datetime, str]] = field(default_factory=list)
    withdrawn_at: datetime | None = None
    known: list[tuple[str, datetime, str]] = field(default_factory=list)  # (van, at, press_id)


POINT4_LINES: tuple[str, ...] = (
    "cancelled_at_make",
    "pair_usual",
    "pair_exception_keep_prev",
    "pair_exception_first_told",
    "child_usual_matches",
    "child_usual_hidden_keep_prev",
    "child_usual_diff_keep_prev",
    "child_usual_hidden_nothing",
    "child_removed_gone",
    "child_removed_kept_in_text",
    "child_removed_kept_by_exc",
    "guest_ignored",
)

POINT10_LINES: tuple[str, ...] = (
    "a_cancelled_skipped_no_break",
    "b_tail_reset_new_stretch",
    "b_tail_unbroken_same_period",
    "c_old_list_differs",
    "c_old_list_equal_still_asks",
    "c_old_list_both_empty_quiet",
    "d_run_cancelled_stands",
    "d_run_told_gone",
    "d_gone_no_longer_stands",
    "e_late_period_change",
)

POINT14_LINES: tuple[str, ...] = (
    "a_closed_after_told",
    "a_closed_after_copied",
    "b_closed_nothing_told_quiet",
    "c_opened_from_closed",
    "c_undo_closing",
    "d_told_on_closed_teaches_nothing",
    "e_late_close_or_open",
    "e_departure_closed_no_miss",
    "e_undo_in_lookback",
)


def _at_or_before(
    p_dt: datetime,
    p_seq: int,
    at_dt: datetime | None,
    at_seq: int | None = None,
) -> bool:
    if at_dt is None:
        return True
    if p_dt > at_dt:
        return False
    # Rule 4: what a text teaches is fixed when it is made. A press that arrived after it was not in it,
    # however early that press counts.
    return at_seq is None or p_seq <= at_seq


def _reckon_known_usual(
    prev: RunList | None,
    usual_rl: RunList | None,
    told_rl: RunList,
    *,
    cancelled_today: bool,
    today_only_off: set[str],
    counters: dict[str, int] | None = None,
    today_only_off_reasons: dict[str, str] | None = None,
) -> RunList | None:
    """Reckon the usual list as the driver knows it after seeing `told_rl` (DESIGN 4.4)."""
    def _bump(key: str) -> None:
        if counters is not None:
            counters[key] = counters.get(key, 0) + 1

    if cancelled_today or told_rl.cancelled:
        if counters is not None:
            non_cancelled = _reckon_known_usual(
                prev,
                usual_rl,
                RunList(van=told_rl.van, leaves=told_rl.leaves, cancelled=False, entries=told_rl.entries),
                cancelled_today=False,
                today_only_off=today_only_off,
            )
            if non_cancelled != prev:
                _bump("cancelled_at_make")
        return prev

    if usual_rl is not None and told_rl.van == usual_rl.van and told_rl.leaves == usual_rl.leaves:
        known_van, known_leaves = usual_rl.van, usual_rl.leaves
        if prev is None or (prev.van, prev.leaves) != (known_van, known_leaves):
            _bump("pair_usual")
    elif prev is not None:
        known_van, known_leaves = prev.van, prev.leaves
        if (prev.van, prev.leaves) != (told_rl.van, told_rl.leaves):
            _bump("pair_exception_keep_prev")
    else:
        known_van, known_leaves = told_rl.van, told_rl.leaves
        if usual_rl is None or (told_rl.van, told_rl.leaves) != (usual_rl.van, usual_rl.leaves):
            _bump("pair_exception_first_told")

    usual_by_child: dict[str, Entry] = {e[0]: e for e in usual_rl.entries} if usual_rl is not None else {}
    told_by_child: dict[str, Entry] = {e[0]: e for e in told_rl.entries}
    prev_by_child: dict[str, Entry] = {e[0]: e for e in prev.entries} if prev is not None else {}

    known_entries: list[Entry] = []

    # Child in the usual: keep if told list shows identical entry; else keep prior entry if any.
    for cid, u_entry in usual_by_child.items():
        if cid in told_by_child and told_by_child[cid] == u_entry:
            known_entries.append(u_entry)
            if prev_by_child.get(cid) != u_entry:
                _bump("child_usual_matches")
        elif cid in prev_by_child:
            known_entries.append(prev_by_child[cid])
            if cid not in told_by_child:
                _bump("child_usual_hidden_keep_prev")
            elif prev_by_child[cid] != told_by_child[cid]:
                _bump("child_usual_diff_keep_prev")
        else:
            _bump("child_usual_hidden_nothing")

    # Child known before and no longer in the usual: keep if told list still had it
    # or if a change for that day only kept the child off this run.
    for cid, p_entry in prev_by_child.items():
        if cid in usual_by_child:
            continue
        if cid in told_by_child:
            known_entries.append(p_entry)
            _bump("child_removed_kept_in_text")
        elif cid in today_only_off:
            known_entries.append(p_entry)
            _bump("child_removed_kept_by_exc")
            if today_only_off_reasons and cid in today_only_off_reasons:
                _bump(f"child_removed_exc_{today_only_off_reasons[cid]}")
        else:
            _bump("child_removed_gone")

    # Child on the told list for that day only that he never knew in the usual: omitted.
    for cid in told_by_child:
        if cid not in usual_by_child and cid not in prev_by_child:
            _bump("guest_ignored")

    return RunList(
        van=known_van,
        leaves=known_leaves,
        cancelled=False,
        entries=frozenset(known_entries),
    )


class Tracker:
    """Keeps the test's own record of computed lists, issues, and presses."""

    def __init__(self, academy: dict[str, Any]) -> None:
        self.base_academy = copy.deepcopy(academy)
        self.svc = Service(academy, f"{TODAY}T11:00:00+09:00", open_all_actions=True)
        self.now_dt = _ts(f"{TODAY}T11:00:00+09:00")
        self._pseq = 0
        self._iseq = 0
        self._log_seq = 0
        self.day_ver = 0
        self.issues: dict[str, _IssueRec] = {}
        self.press_log: list[tuple[str, str, dict[str, Any], Any, datetime]] = []
        self.press_seq: dict[str, int] = {}
        self.press_by_id: dict[str, dict[str, Any]] = {}
        self.undone: set[str] = set()
        self.day_is_closed = False

    def set_time(self, time_str: str) -> None:
        self.now_dt = _ts(time_str)
        self.svc.at(time_str)

    def next_press_id(self, prefix: str = "p") -> str:
        self._pseq += 1
        return f"{prefix}_{self._pseq:04d}"

    def next_issue_id(self, prefix: str = "is") -> str:
        self._iseq += 1
        return f"{prefix}_{self._iseq:04d}"

    def send(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        was: Any = None,
        press_id: str | None = None,
        pressed_at: str | None = None,
    ) -> dict[str, Any]:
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
        st, ans = self.svc.request(DEVICE, "POST", "/api/press", body)
        if st != 200:
            raise AssertionError(f"HTTP {st} for {action}: {ans}")
        if ans.get("result") == "done":
            if "day" in ans:
                self.day_ver = ans["day"]
            self._record(pid, action, inp, was, t_dt)
        return ans

    def _next_log_seq(self, pid: str) -> int:
        self._log_seq += 1
        self.press_seq[pid] = self._log_seq
        return self._log_seq

    def _undone_by(self, at_dt: datetime | None, at_seq: int | None = None) -> set[str]:
        return {
            inp["press"]
            for pid, act, inp, _was, p_dt in self.press_log
            if act == "undo" and _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq)
        }

    def _record(self, pid: str, action: str, inp: dict[str, Any], was: Any, t_dt: datetime) -> None:
        p_log_seq = self._next_log_seq(pid)
        self.press_by_id[pid] = {"action": action, "input": copy.deepcopy(inp), "was": copy.deepcopy(was), "at": t_dt}
        if action == "undo":
            target = inp["press"]
            self.undone.add(target)
            t_rec = self.press_by_id[target]
            if t_rec["action"] == "list_given":
                if "issues" in t_rec["input"]:
                    for iid in t_rec["input"]["issues"]:
                        if iid in self.issues:
                            rec = self.issues[iid]
                            rec.given_presses = [g for g in rec.given_presses if g[1] != target]
                            rec.given_at = min((g[0] for g in rec.given_presses), default=None)
                elif target in self.issues:
                    self.issues[target].withdrawn_at = t_dt
            elif t_rec["action"] == "driver_knows":
                if "issue" in t_rec["input"]:
                    iid = t_rec["input"]["issue"]
                    if iid in self.issues:
                        self.issues[iid].known = [k for k in self.issues[iid].known if k[2] != target]
                elif target in self.issues:
                    self.issues[target].withdrawn_at = t_dt
            else:
                self.press_log.append((pid, action, copy.deepcopy(inp), copy.deepcopy(was), t_dt))
            return

        if action == "list_handed":
            self._iseq += 1
            runs = {rt["run"]: (rt["van"], rt["leaves"]) for rt in inp["runs"]}
            ents: dict[str, frozenset[Entry]] = {rid: frozenset() for rid in runs}
            by_run: dict[str, list[Entry]] = {rid: [] for rid in runs}
            for e in inp["entries"]:
                by_run.setdefault(e["run"], []).append((e["child"], e["stop"], _recv_key(e["receive"]), e.get("at")))
            for rid, items in by_run.items():
                ents[rid] = frozenset(items)
            self.issues[inp["issue"]] = _IssueRec(
                issue=inp["issue"], date=inp["date"], seq=self._iseq,
                runs=runs, entries=ents, made_at=t_dt, made_seq=p_log_seq, handed_at=t_dt,
            )
            return

        if action == "list_given":
            if "issues" in inp:
                for iid in inp["issues"]:
                    if iid in self.issues:
                        rec = self.issues[iid]
                        rec.given_presses.append((t_dt, pid))
                        rec.given_at = min(g[0] for g in rec.given_presses)
            else:
                self._iseq += 1
                runs = {rt["run"]: (rt["van"], rt["leaves"]) for rt in inp["runs"]}
                by_run = {rid: [] for rid in runs}
                for e in inp["entries"]:
                    by_run.setdefault(e["run"], []).append((e["child"], e["stop"], _recv_key(e["receive"]), e.get("at")))
                self.issues[pid] = _IssueRec(
                    issue=pid, date=inp["date"], seq=self._iseq,
                    runs=runs, entries={rid: frozenset(v) for rid, v in by_run.items()},
                    made_at=t_dt, made_seq=p_log_seq, given_at=t_dt, given_presses=[(t_dt, pid)],
                )
            return

        if action == "list_withdrawn":
            for iid in inp["issues"]:
                if iid in self.issues and self.issues[iid].given_at is None and not self.issues[iid].known:
                    self.issues[iid].withdrawn_at = t_dt
            return

        if action == "driver_knows":
            if "issue" in inp:
                rec = self.issues.get(inp["issue"])
                if rec is not None:
                    # Rule: known counts for the van that the issue names for that run, not the van the run has now.
                    van_id = rec.runs[inp["run"]][0] if inp["run"] in rec.runs else ""
                    if van_id:
                        rec.known.append((van_id, t_dt, pid))
            else:
                self._iseq += 1
                runs = {rt["run"]: (rt["van"], rt["leaves"]) for rt in inp["runs"]}
                by_run = {rid: [] for rid in runs}
                for e in inp["entries"]:
                    by_run.setdefault(e["run"], []).append((e["child"], e["stop"], _recv_key(e["receive"]), e.get("at")))
                vans: list[str] = []
                for rid in runs:
                    vid = runs[rid][0]
                    if vid and vid not in vans:
                        vans.append(vid)
                self.issues[pid] = _IssueRec(
                    issue=pid, date=inp["date"], seq=self._iseq,
                    runs=runs, entries={rid: frozenset(v) for rid, v in by_run.items()},
                    made_at=t_dt, made_seq=p_log_seq, known=[(v, t_dt, pid) for v in vans],
                )
            return

        self.press_log.append((pid, action, copy.deepcopy(inp), copy.deepcopy(was), t_dt))

    def _closed_state_at(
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

    def _opened_by_press_at(
        self,
        target_date: str,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
    ) -> bool:
        """Point 14c: True when an un-undone day_closed(open) opened a closed/undecided day."""
        prev_state: str | None = None
        for cd in self.base_academy.get("closed_days", []):
            if cd["date"] == target_date:
                prev_state = cd["state"]
        opened = False
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "day_closed" and inp["date"] == target_date:
                new_state = inp["state"]
                if new_state == "closed":
                    opened = False
                elif new_state == "open" and prev_state in ("closed", "undecided"):
                    opened = True
                prev_state = new_state
        return opened

    def _closed_cancelled_runs_on(
        self,
        target_date: str,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        kinds_out: dict[str, str] | None = None,
    ) -> dict[str, tuple[str, str, str]]:
        """Point 14a: on a closed day, runs told today holding a child or copied and unanswered.

        Returns run_id -> (van, leaves, ends).
        If `kinds_out` is given, records run_id -> 'told' | 'copied'.
        """
        if not self._is_closed_day(target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt):
            return {}
        # Collect triggering issues per run (latest by (made_at, seq) supplies van/leaves).
        best: dict[str, tuple[datetime, int, str, str, str, int | None, str]] = {}
        for iss in self.issues.values():
            if iss.date != target_date:
                continue
            made_at = iss.made_at or iss.handed_at or iss.given_at or (iss.known[0][1] if iss.known else None)
            if made_at is None:
                continue
            if at_dt is not None and not _at_or_before(made_at, iss.made_seq or 0, at_dt, at_seq):
                continue
            if iss.withdrawn_at is not None and (at_dt is None or iss.withdrawn_at <= at_dt):
                continue
            for rid, (r_van, r_leaves) in iss.runs.items():
                given_ok = any(at_dt is None or g_dt <= at_dt for g_dt, _gp in iss.given_presses)
                van_known = any(k[0] == r_van and (at_dt is None or k[1] <= at_dt) for k in iss.known)
                is_told = given_ok or van_known
                is_unanswered_copy = (iss.handed_at is not None) and (not is_told)
                if not ((is_told and len(iss.entries[rid]) > 0) or is_unanswered_copy):
                    continue
                kind = "told" if (is_told and len(iss.entries[rid]) > 0) else "copied"
                # Ends: match usual if (van, leaves) equals usual at issue make time; else +20m.
                u_runs = self.compute_runs(at_dt=made_at, at_seq=iss.made_seq, target_date=target_date, usual_only=True)
                u_meta = u_runs.get(rid)
                if u_meta is not None and u_meta[0] == r_van and u_meta[1] == r_leaves:
                    ends = u_meta[2]
                else:
                    ends = (_at_min(target_date, r_leaves) + timedelta(minutes=20)).strftime("%H:%M")
                cand = (made_at, iss.seq, r_van, r_leaves, ends, iss.made_seq, kind)
                if rid not in best or cand[:2] > best[rid][:2]:
                    best[rid] = cand
        out: dict[str, tuple[str, str, str]] = {}
        for rid, (_m, _s, van, leaves, ends, _ms, kind) in best.items():
            out[rid] = (van, leaves, ends)
            if kinds_out is not None:
                kinds_out[rid] = kind
        return out

    def compute_runs(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = TODAY,
        usual_only: bool = False,
    ) -> dict[str, tuple[str, str, str, bool]]:
        """Return run_id -> (van, leaves, ends, cancelled) from base academy + presses <= (at_dt, at_seq)."""
        if (not usual_only) and self._is_closed_day(target_date, at_dt=at_dt, at_seq=at_seq, undone_at_dt=undone_at_dt):
            return {}
        acad = copy.deepcopy(self.base_academy)
        runs: dict[str, tuple[str, str, str, bool]] = {
            r["run"]: (r["van"], r["leaves"], r["ends"], False) for r in acad["runs"]
        }
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "run_set":
                is_usual = inp["kind"] == "usual"
                if usual_only and not is_usual:
                    continue
                if is_usual:
                    if inp["date"] <= target_date:
                        runs[inp["run"]] = (inp["van"], inp["leaves"], inp["ends"] or "16:30", False)
                elif inp["date"] == target_date:
                    runs[inp["run"]] = (inp["van"], inp["leaves"], inp["ends"] or "16:30", inp["kind"] == "cancelled")
        return runs

    def compute_lists(
        self,
        *,
        at_dt: datetime | None = None,
        at_seq: int | None = None,
        undone_at_dt: datetime | None = None,
        target_date: str = TODAY,
        usual_only: bool = False,
    ) -> dict[str, RunList]:
        """Compute RunList for every run on target_date from base academy + presses <= (at_dt, at_seq)."""
        acad = copy.deepcopy(self.base_academy)
        runs = self.compute_runs(
            at_dt=at_dt,
            at_seq=at_seq,
            undone_at_dt=undone_at_dt,
            target_date=target_date,
            usual_only=usual_only,
        )
        if not runs:
            return {}

        aliases: dict[str, str] = {}
        def _res(cid: str) -> str:
            while cid in aliases:
                cid = aliases[cid]
            return cid

        may_call: dict[tuple[str, str], bool] = {
            (cg["child"], cg["person"]): cg["may_call"] for cg in acad["child_guardians"]
        }
        ended_children: set[str] = set()
        enrol_owner = {en["enrolment"]: en["child"] for en in acad["enrolments"]}

        rides: dict[tuple[str, str], dict[str, Any]] = {}
        for ur in acad["usual_rides"]:
            rides[(ur["child"], ur["way"])] = {
                "mode": ur["mode"], "run": ur["run"], "stop": ur["stop"],
                "receive": _recv_key(ur["receive"]), "at": ur.get("at"),
            }

        absent: dict[str, bool] = {}
        came: set[str] = set()
        in_changed_after_absent: dict[str, bool] = {}
        last_absent_dt: dict[str, datetime] = {}
        undone = self._undone_by(undone_at_dt, None) if undone_at_dt is not None else self._undone_by(at_dt, at_seq)

        def _applies(action: str, inp: dict[str, Any]) -> bool:
            if action in ("child_absent", "child_back", "came", "came_undo"):
                return (not usual_only) and inp["date"] == target_date
            if action in ("ride_set", "stop_set", "receiver_set"):
                if inp["scope"] == "today":
                    return (not usual_only) and inp["date"] == target_date
                return inp["date"] <= target_date
            if action == "enrolment_end":
                return inp["left"] < target_date
            return True

        def _apply_change(action: str, inp: dict[str, Any], p_dt: datetime) -> None:
            if not _applies(action, inp):
                return
            if action == "child_absent":
                cid = _res(inp["child"])
                absent[cid] = True
                last_absent_dt[cid] = p_dt
                in_changed_after_absent[cid] = False
            elif action == "child_back":
                cid = _res(inp["child"])
                absent[cid] = False
            elif action == "came":
                came.add(_res(inp["child"]))
            elif action == "came_undo":
                cid = _res(inp["child"])
                came.discard(cid)
            elif action == "ride_set":
                way = inp["way"]
                for raw in inp["children"]:
                    cid = _res(raw)
                    cur = rides.setdefault((cid, way), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                    cur["mode"] = inp["mode"]
                    cur["run"] = inp.get("run")
                    if "stop" in inp:
                        cur["stop"] = inp["stop"]
                    if "receive" in inp:
                        cur["receive"] = _recv_key(inp["receive"])
                    if "at" in inp:
                        cur["at"] = inp["at"]
                    if way == "in" and cid in last_absent_dt and p_dt > last_absent_dt[cid]:
                        in_changed_after_absent[cid] = True
            elif action == "stop_set":
                cid = _res(inp["child"])
                cur = rides.setdefault((cid, inp["way"]), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                cur["stop"] = inp["stop"]
            elif action == "receiver_set":
                cid = _res(inp["child"])
                cur = rides.setdefault((cid, inp["way"]), {"mode": "none", "run": None, "stop": None, "receive": ("not_known", None), "at": None})
                cur["receive"] = _recv_key(inp["receive"])
            elif action == "person_set":
                if inp["child"] is not None:
                    may_call[(_res(inp["child"]), inp["person"])] = inp["may_call"]
            elif action == "same_child":
                keep = _res(inp["keep"])
                merge = inp["merge"]
                if keep != merge:
                    aliases[merge] = keep
                    for (c, p), mr in list(may_call.items()):
                        if c == merge and (keep, p) not in may_call:
                            may_call[(keep, p)] = mr
                    for (c, w), rv in list(rides.items()):
                        if c == merge:
                            rides.pop((c, w))
                            rides[(keep, w)] = rv
            elif action == "enrolment_end":
                cid = _res(enrol_owner[inp["enrolment"]])
                ended_children.add(cid)

        # Apply from_date / persistent changes first, skipping undone presses (Rule 5).
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action in ("person_set", "same_child", "enrolment_end"):
                _apply_change(action, inp, p_dt)
            elif action in ("ride_set", "stop_set", "receiver_set") and inp["scope"] == "from_date":
                _apply_change(action, inp, p_dt)

        # Apply today-only changes on top, skipping undone presses (Rule 5).
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action in ("person_set", "same_child", "enrolment_end"):
                continue
            if action in ("ride_set", "stop_set", "receiver_set") and inp["scope"] == "from_date":
                continue
            _apply_change(action, inp, p_dt)

        by_run: dict[str, list[Entry]] = {rid: [] for rid in runs}
        for (cid, way), rv in rides.items():
            if cid in ended_children or rv["mode"] != "run" or rv["run"] not in runs:
                continue
            if way == "in":
                is_abs = absent.get(cid, False) and not (cid in came and in_changed_after_absent.get(cid, False))
            else:
                is_abs = absent.get(cid, False) and (cid not in came)
            if is_abs:
                continue
            rk = rv["receive"]
            if way == "home" and rk[0] == "call" and may_call.get((cid, rk[1] or ""), True) is False:
                rk = ("not_known", None)
            by_run[rv["run"]].append((cid, rv["stop"], rk, rv.get("at")))

        out: dict[str, RunList] = {}
        for rid, (van, leaves, _ends, cancelled) in runs.items():
            out[rid] = RunList(
                van=van,
                leaves=leaves,
                cancelled=cancelled,
                entries=frozenset() if cancelled else frozenset(by_run[rid]),
            )
        return out

    def place_of(self, run_id: str, now_dt: datetime) -> str:
        runs = self.compute_runs(at_dt=now_dt)
        _, leaves, ends, _ = runs[run_id]
        leave_dt = _at_min(TODAY, leaves)
        end_dt = _at_min(TODAY, ends)
        if now_dt >= end_dt:
            return "over"
        if now_dt >= leave_dt:
            return "on_the_road"
        if now_dt >= leave_dt - timedelta(minutes=20):
            return "late"
        return "open"

    def issue_entries_input(self, run_ids: list[str], *, date_str: str = TODAY) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        lists = self.compute_lists(at_dt=self.now_dt, target_date=date_str)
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
            elif rid in closed_canc:
                van, leaves, _ends = closed_canc[rid]
                run_meta.append({"run": rid, "van": van, "leaves": leaves})
            else:
                raise KeyError(f"run {rid} not standing on {date_str}")
        return run_meta, entries

    def _run_way(
        self, rid: str, *, at_dt: datetime, at_seq: int | None = None, target_date: str
    ) -> str:
        way = "home"
        for r in self.base_academy["runs"]:
            if r["run"] == rid:
                way = r["way"]
        undone = self._undone_by(at_dt, at_seq)
        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone or action == "undo":
                continue
            if action == "run_set" and inp["run"] == rid:
                if (inp["kind"] == "usual" and inp["date"] <= target_date) or (
                    inp["kind"] != "usual" and inp["date"] == target_date
                ):
                    way = inp["way"]
        return way

    def _today_only_off_with_reasons(
        self, rid: str, *, at_dt: datetime, at_seq: int | None = None, target_date: str
    ) -> dict[str, str]:
        """Children kept off `rid` on `target_date` by a change for that day only <= (at_dt, at_seq)."""
        way = self._run_way(rid, at_dt=at_dt, at_seq=at_seq, target_date=target_date)
        undone_by_at = self._undone_by(at_dt, at_seq)
        aliases: dict[str, str] = {}

        def _res(cid: str) -> str:
            while cid in aliases:
                cid = aliases[cid]
            return cid

        absent: dict[str, bool] = {}
        came: set[str] = set()
        in_changed_after_absent: dict[str, bool] = {}
        last_absent_dt: dict[str, datetime] = {}
        today_ride: dict[str, tuple[str, str | None]] = {}

        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone_by_at or action == "undo":
                continue
            if action == "same_child":
                keep = _res(inp["keep"])
                merge = inp["merge"]
                if keep != merge:
                    aliases[merge] = keep

        for pid, action, inp, _was, p_dt in self.press_log:
            if not _at_or_before(p_dt, self.press_seq.get(pid, 0), at_dt, at_seq):
                continue
            if pid in undone_by_at or action == "undo":
                continue
            if action == "child_absent" and inp["date"] == target_date:
                cid = _res(inp["child"])
                absent[cid] = True
                last_absent_dt[cid] = p_dt
                in_changed_after_absent[cid] = False
            elif action == "child_back" and inp["date"] == target_date:
                absent[_res(inp["child"])] = False
            elif action == "came" and inp["date"] == target_date:
                came.add(_res(inp["child"]))
            elif action == "came_undo" and inp["date"] == target_date:
                came.discard(_res(inp["child"]))
            elif action == "ride_set" and inp["scope"] == "today" and inp["date"] == target_date and inp["way"] == way:
                for raw in inp["children"]:
                    cid = _res(raw)
                    today_ride[cid] = (inp["mode"], inp.get("run"))
                    if way == "in" and cid in last_absent_dt and p_dt > last_absent_dt[cid]:
                        in_changed_after_absent[cid] = True

        reasons: dict[str, str] = {}
        for cid, is_abs in absent.items():
            if not is_abs:
                continue
            if way == "in":
                eff_abs = not (cid in came and in_changed_after_absent.get(cid, False))
            else:
                eff_abs = cid not in came
            if eff_abs:
                reasons[cid] = "absent"
        for cid, (mode, run_id) in today_ride.items():
            if mode != "run" or run_id != rid:
                reasons.setdefault(cid, "other_run" if mode == "run" else mode)
        return reasons

    def _today_only_off(
        self, rid: str, *, at_dt: datetime, at_seq: int | None = None, target_date: str
    ) -> set[str]:
        return set(self._today_only_off_with_reasons(rid, at_dt=at_dt, at_seq=at_seq, target_date=target_date))

    def _build_told_for_run(
        self,
        rid: str,
        van: str,
        *,
        now_dt: datetime,
        target_date: str,
        point4_counters: dict[str, int] | None = None,
    ) -> tuple[list[_IssueRec], list[ToldIssue]]:
        """Return (active_for_run, told_issues) for (rid, van) on target_date following DESIGN 4.4."""
        active_for_run = [
            iss for iss in self.issues.values()
            if iss.withdrawn_at is None and rid in iss.runs and iss.date <= target_date
        ]
        raw_told: list[tuple[_IssueRec, datetime, datetime, datetime | None, str, RunList]] = []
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
            # Rule 1: tellings stand in the order in which their issues were MADE
            # (handed_at, or press time for an issue without a text), tie-broken by arrival order.
            made_at = iss.made_at or iss.handed_at or iss.given_at or (iss.known[0][1] if iss.known else now_dt)
            known_at = max(k[1] for k in van_known) if van_known else None
            raw_told.append((iss, made_at, first_told_at, known_at, "known" if van_known else "given", rl))

        raw_told.sort(key=lambda x: (x[0].date, x[1], x[0].seq))
        told: list[ToldIssue] = []
        prev_known_usual: RunList | None = None
        for iss, made_at, first_told_at, known_at, kind, rl in raw_told:
            # Rule 4: what one issue teaches is fixed when it is made (made_at, made_seq).
            u_all = self.compute_lists(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date, usual_only=True)
            usual_rl = u_all.get(rid)
            day_run = self.compute_runs(at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date).get(rid)
            # Point 14d: what is told on a closed day is a cancellation for that day and teaches nothing.
            closed_at_make = self._is_closed_day(iss.date, at_dt=made_at, at_seq=iss.made_seq)
            cancelled_today = closed_at_make or (day_run is not None and day_run[3]) or rl.cancelled
            today_off_reasons = self._today_only_off_with_reasons(
                rid, at_dt=made_at, at_seq=iss.made_seq, target_date=iss.date
            )
            count_here = point4_counters if iss.date < target_date else None
            known_usual = _reckon_known_usual(
                prev_known_usual,
                usual_rl,
                rl,
                cancelled_today=cancelled_today,
                today_only_off=set(today_off_reasons),
                counters=count_here,
                today_only_off_reasons=today_off_reasons,
            )
            if count_here is not None:
                # Track how often evaluating at read time (now_dt) instead of made_at would differ.
                u_now = self.compute_lists(at_dt=now_dt, target_date=iss.date, usual_only=True).get(rid)
                dr_now = self.compute_runs(at_dt=now_dt, target_date=iss.date).get(rid)
                canc_now = self._is_closed_day(iss.date, at_dt=now_dt) or (dr_now is not None and dr_now[3]) or rl.cancelled
                off_now = self._today_only_off(rid, at_dt=now_dt, target_date=iss.date)
                ku_if_now = _reckon_known_usual(
                    prev_known_usual,
                    u_now,
                    rl,
                    cancelled_today=canc_now,
                    today_only_off=off_now,
                )
                if ku_if_now != known_usual:
                    count_here["after_make_changed_result"] = count_here.get("after_make_changed_result", 0) + 1
            prev_known_usual = known_usual
            # Rule 4: a run cancelled at creation time teaches nothing, so it does not become
            # the last earlier-day telling that taught the driver what he has.
            eff_usual = None if (iss.date < target_date and cancelled_today) else known_usual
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
        return active_for_run, told

    def expected_all(self, now_dt: datetime) -> dict[str, tuple[set[str], bool, frozenset[str], str]]:
        """Return run_id -> (needs, missed, van_gone_children, place) reckoned from presses alone."""
        closed_now = self._is_closed_day(TODAY, at_dt=now_dt)
        closed_canc = self._closed_cancelled_runs_on(TODAY, at_dt=now_dt) if closed_now else {}
        if closed_now and not closed_canc:
            return {}
        cur_runs = {} if closed_now else self.compute_runs(at_dt=now_dt)
        cur_lists = {} if closed_now else self.compute_lists(at_dt=now_dt)
        usual_lists = self.compute_lists(at_dt=now_dt, target_date=TODAY, usual_only=True)
        opened_by_press = (not closed_now) and self._opened_by_press_at(TODAY, at_dt=now_dt)

        all_runs_meta: dict[str, tuple[str, str, str, bool, bool]] = {
            rid: (van, leaves, ends, cancelled, False)
            for rid, (van, leaves, ends, cancelled) in cur_runs.items()
        }
        for rid, (van, leaves, ends) in closed_canc.items():
            if rid not in all_runs_meta:
                all_runs_meta[rid] = (van, leaves, ends, True, True)

        out: dict[str, tuple[set[str], bool, frozenset[str], str]] = {}
        for rid, (van, leaves, ends, _cancelled, is_closed_canc) in all_runs_meta.items():
            cutoff_dt = _at_min(TODAY, leaves) - timedelta(minutes=20)
            leave_dt = _at_min(TODAY, leaves)
            end_dt = _at_min(TODAY, ends)
            if now_dt >= end_dt:
                place = "over"
            elif now_dt >= leave_dt:
                place = "on_the_road"
            elif now_dt >= cutoff_dt:
                place = "late"
            else:
                place = "open"

            # Rule 8 + 14e: the list at the cutoff holds every press made before it that was not undone before it.
            closed_at_cut = self._is_closed_day(TODAY, at_dt=cutoff_dt)
            if closed_at_cut:
                cc_cut = self._closed_cancelled_runs_on(TODAY, at_dt=cutoff_dt)
                if rid in cc_cut:
                    cv, cl, _ce = cc_cut[rid]
                    comp_cut = RunList(van=cv, leaves=cl, cancelled=True, entries=frozenset())
                else:
                    comp_cut = RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())
            else:
                at_cut_lists = self.compute_lists(at_dt=cutoff_dt)
                comp_cut = at_cut_lists.get(rid, RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset()))
            comp_now = (
                RunList(van=van, leaves=leaves, cancelled=True, entries=frozenset())
                if is_closed_canc
                else cur_lists[rid]
            )

            active_for_run, told = self._build_told_for_run(
                rid, van, now_dt=now_dt, target_date=TODAY
            )
            # Point 14c: when opened by a press, the driver takes it for a holiday -> has is None until told today.
            told_for_oracle = [t for t in told if t.date == TODAY] if opened_by_press else told

            today_active = [iss for iss in active_for_run if iss.date == TODAY]
            def _iss_time(iss: _IssueRec) -> tuple[datetime, int]:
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

            # Design 4.4 + points 7, 8, & 14e:
            exp_missed = False
            vg_children: set[str] = set()
            if place in ("on_the_road", "over"):
                leave_check_dt = leave_dt - timedelta(microseconds=1)
                closed_at_leave = self._is_closed_day(TODAY, at_dt=leave_check_dt)
                opened_at_leave = (not closed_at_leave) and self._opened_by_press_at(TODAY, at_dt=leave_check_dt)
                if closed_at_leave:
                    cc_leave = self._closed_cancelled_runs_on(TODAY, at_dt=leave_check_dt)
                    if rid in cc_leave:
                        lv, ll, _le = cc_leave[rid]
                        at_leave_rl = RunList(van=lv, leaves=ll, cancelled=True, entries=frozenset())
                        leave_van = lv or van
                        _, told_at_leave = self._build_told_for_run(
                            rid, leave_van, now_dt=leave_check_dt, target_date=TODAY
                        )
                        tl_today = sorted((t for t in told_at_leave if t.date == TODAY), key=lambda t: (t.order_at, t.seq))
                        tl_earlier = sorted(
                            (t for t in told_at_leave if t.date < TODAY and t.usual_list is not None),
                            key=lambda t: (t.date, t.order_at, t.seq),
                        )
                        has_at_leave = tl_today[-1] if tl_today else (tl_earlier[-1] if tl_earlier else None)
                        has_at_leave_rl = (
                            (has_at_leave.run_list if has_at_leave.date == TODAY else has_at_leave.usual_list)
                            if has_at_leave is not None
                            else None
                        )
                        exp_missed = not _same_run_list(
                            at_leave_rl,
                            has_at_leave_rl,
                            has_at_leave.date if has_at_leave is not None else None,
                            today=TODAY,
                        )
                    else:
                        # Point 14e: closed holiday at departure -> nobody was on the list then -> no miss.
                        exp_missed = False
                else:
                    at_leave_rl = self.compute_lists(at_dt=leave_check_dt).get(
                        rid, RunList(van=van, leaves=leaves, cancelled=False, entries=frozenset())
                    )
                    leave_van = at_leave_rl.van or van
                    _, told_at_leave = self._build_told_for_run(
                        rid, leave_van, now_dt=leave_check_dt, target_date=TODAY
                    )
                    tl_today = sorted((t for t in told_at_leave if t.date == TODAY), key=lambda t: (t.order_at, t.seq))
                    tl_earlier = [] if opened_at_leave else sorted(
                        (t for t in told_at_leave if t.date < TODAY and t.usual_list is not None),
                        key=lambda t: (t.date, t.order_at, t.seq),
                    )
                    has_at_leave = tl_today[-1] if tl_today else (tl_earlier[-1] if tl_earlier else None)
                    has_at_leave_rl = (
                        (has_at_leave.run_list if has_at_leave.date == TODAY else has_at_leave.usual_list)
                        if has_at_leave is not None
                        else None
                    )
                    exp_missed = not _same_run_list(
                        at_leave_rl,
                        has_at_leave_rl,
                        has_at_leave.date if has_at_leave is not None else None,
                        today=TODAY,
                    )

                if not comp_now.cancelled:
                    at_leave_vg = self.compute_lists(at_dt=leave_check_dt, undone_at_dt=now_dt).get(rid)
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
                                (act in ("child_absent", "child_back", "came") and p_inp.get("date") == TODAY and p_inp.get("child") == cid)
                                or (
                                    act == "ride_set"
                                    and cid in p_inp.get("children", [])
                                    and (
                                        (p_inp.get("scope") == "today" and p_inp.get("date") == TODAY)
                                        or (p_inp.get("scope") == "from_date" and p_inp.get("date", "") <= TODAY)
                                    )
                                )
                                or (act == "day_closed" and p_inp.get("date") == TODAY)
                                or (
                                    act == "undo"
                                    and self.press_by_id[p_inp["press"]]["input"].get("date") == TODAY
                                    and (
                                        _undo_touches_child(self.press_by_id[p_inp["press"]], cid)
                                        or self.press_by_id[p_inp["press"]]["action"] == "day_closed"
                                    )
                                )
                            )
                        ]
                        since_dt = max(put_on_times) if put_on_times else leave_dt
                        known_after = any(
                            iss.date == TODAY
                            and any(ent[0] == cid for ent in iss.entries[rid])
                            and any(k[0] == van and since_dt <= k[1] <= now_dt for k in iss.known)
                            for iss in active_for_run
                        )
                        if not known_after:
                            vg_children.add(cid)

            exp_needs = oracle_needs(
                comp_now, comp_cut, told_for_oracle, copied,
                usual_now=usual_lists.get(rid),
                today=TODAY, place=place, cutoff_dt=cutoff_dt, has_van_gone=bool(vg_children),
                opened_by_press=opened_by_press,
            )
            out[rid] = (exp_needs, exp_missed, frozenset(vg_children), place)
        return out

    def expected_needs_all(self, now_dt: datetime) -> dict[str, set[str]]:
        return {rid: vals[0] for rid, vals in self.expected_all(now_dt).items()}


@dataclass(frozen=True)
class EventSpec:
    name: str
    is_undo: bool = False
    base_name: str = ""
    undoable: bool = True
    pre_absent: bool = False
    pre_came: bool = False
    pre_not_called: bool = False
    pre_draft: bool = False
    pre_k_dup: bool = False
    pre_old_issue: bool = False
    needs_copied: bool = False
    needs_older: bool = False
    needs_undo_supported: bool = True


def _build_events() -> list[EventSpec]:
    """Every row of the second table (design 4.4), each kind for itself, plus undo."""
    base_specs = [
        # Row 1: names
        EventSpec("child_absent"),
        EventSpec("child_back", pre_absent=True),
        EventSpec("ride_set_self"),
        EventSpec("ride_set_fetched"),
        EventSpec("ride_set_other_run"),
        EventSpec("same_child", pre_k_dup=True, undoable=False),
        EventSpec("enrolment_end", undoable=False),
        # Row 2: stop, receiver
        EventSpec("stop_set"),
        EventSpec("receiver_set"),
        EventSpec("person_bar", undoable=False),
        EventSpec("person_allow", pre_not_called=True, undoable=False),
        # Row 3: time, van, cancelled, extra run
        EventSpec("run_time"),
        EventSpec("run_van"),
        EventSpec("run_cancelled"),
        EventSpec("run_extra"),
        # Row 4: "from now on", weekday confirmed, day closed
        EventSpec("ride_set_from_date"),
        EventSpec("stop_set_from_date"),
        EventSpec("receiver_set_from_date"),
        EventSpec("run_usual"),
        EventSpec("weekday_confirm", pre_draft=True, undoable=False),
        EventSpec("day_closed", undoable=False),
        # Row 5: telling
        EventSpec("list_handed", undoable=False),
        EventSpec("list_given_sent", needs_copied=True),
        EventSpec("list_withdrawn", needs_copied=True, undoable=False),
        EventSpec("list_given_without_text"),
        EventSpec("driver_knows_cur_answered", needs_copied=True),
        EventSpec("driver_knows_cur_called", needs_copied=True),
        EventSpec("driver_knows_old_answered", needs_older=True, pre_old_issue=True),
        EventSpec("driver_knows_old_called", needs_older=True, pre_old_issue=True),
        EventSpec("driver_knows_no_text_called"),
        # Row 7: arrivals
        EventSpec("came"),
        EventSpec("came_undo", pre_came=True, undoable=False),
    ]
    events: list[EventSpec] = []
    for sp in base_specs:
        events.append(sp)
        events.append(
            EventSpec(
                name=f"undo:{sp.name}",
                is_undo=True,
                base_name=sp.name,
                undoable=sp.undoable,
                pre_absent=sp.pre_absent,
                pre_came=sp.pre_came,
                pre_not_called=sp.pre_not_called,
                pre_draft=sp.pre_draft,
                pre_k_dup=sp.pre_k_dup,
                pre_old_issue=sp.pre_old_issue,
                needs_copied=sp.needs_copied,
                needs_older=sp.needs_older,
                needs_undo_supported=sp.undoable,
            )
        )
    return events


def _undo_touches_child(target_rec: dict[str, Any], cid: str) -> bool:
    t_inp = target_rec["input"]
    return t_inp.get("child") == cid or cid in t_inp.get("children", [])


def _impossibility_reason(ev: EventSpec, state: str, place: str) -> str | None:
    if ev.is_undo and not ev.needs_undo_supported:
        return "action is not undoable (undo: false)"
    if ev.needs_copied and state not in ("copied_fits", "copied_fits_equal", "copied_stale"):
        return "no unconfirmed copied text"
    if ev.needs_older and state == "never_told":
        return "no older issue exists"
    return None


def _setup_tracker(ev: EventSpec, state: str) -> tuple[Tracker, dict[str, Any]]:
    acad = _make_academy(
        g1_may_call=not ev.pre_not_called,
        mon_state="draft" if ev.pre_draft else "usual",
        include_k_dup_on_r1=ev.pre_k_dup,
    )
    tr = Tracker(acad)
    ctx: dict[str, Any] = {}

    # Pre-event state for actions that require a precondition (k1 absent, k1 came).
    if ev.pre_absent:
        tr.set_time(f"{TODAY}T11:40:00+09:00")
        tr.send("child_absent", {"child": "k1", "date": TODAY}, was="none")
    if ev.pre_came:
        tr.set_time(f"{TODAY}T11:41:00+09:00")
        p_came = tr.next_press_id("pcame")
        tr.send("came", {"child": "k1", "date": TODAY}, press_id=p_came)
        ctx["came_press"] = p_came

    if ev.pre_old_issue and state != "never_told":
        # Seed an older issue (11:50) with k2 at st1 so answering it differs from current (k2 at st2).
        tr.set_time(f"{TODAY}T11:50:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "today", "date": TODAY}, was="st2")
        rm, ents = tr.issue_entries_input(["r1"])
        old_iid = tr.next_issue_id("old")
        tr.send("list_handed", {"issue": old_iid, "date": TODAY, "runs": rm, "entries": ents, "text": "old"})
        tr.send("list_given", {"issues": [old_iid]})
        ctx["old_issue"] = old_iid
        tr.set_time(f"{TODAY}T11:51:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st2", "scope": "today", "date": TODAY}, was="st1")

    # Build the 9 telling states for r1 (using k2 so k1 stays untouched for events).
    if state == "never_told":
        pass
    elif state == "given_equal":
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
    elif state == "known_equal":
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("driver_knows", {"date": TODAY, "runs": rm, "entries": ents, "how": "i_called"})
    elif state == "copied_fits":
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "today", "date": TODAY}, was="st2")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:01:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st2", "scope": "today", "date": TODAY}, was="st1")
        tr.set_time(f"{TODAY}T12:02:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        iid = tr.next_issue_id("cpy")
        tr.send("list_handed", {"issue": iid, "date": TODAY, "runs": rm, "entries": ents, "text": "fit"})
        ctx["copied_issue"] = iid
    elif state == "copied_fits_equal":
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:02:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        iid = tr.next_issue_id("cpy")
        tr.send("list_handed", {"issue": iid, "date": TODAY, "runs": rm, "entries": ents, "text": "fit_eq"})
        ctx["copied_issue"] = iid
    elif state == "copied_stale":
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:01:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "today", "date": TODAY}, was="st2")
        tr.set_time(f"{TODAY}T12:02:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        iid = tr.next_issue_id("cpy")
        tr.send("list_handed", {"issue": iid, "date": TODAY, "runs": rm, "entries": ents, "text": "stale"})
        ctx["copied_issue"] = iid
        tr.set_time(f"{TODAY}T12:03:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st2", "scope": "today", "date": TODAY}, was="st1")
    elif state == "differs_no_copy":
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "today", "date": TODAY}, was="st2")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:01:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st2", "scope": "today", "date": TODAY}, was="st1")
    elif state == "usual_told":
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
    elif state == "exception_told_last_week":
        tr.set_time(f"{LAST_WEEK}T11:55:00+09:00")
        rm0, ents0 = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm0, "entries": ents0, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "today", "date": LAST_WEEK}, was="st2")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
    elif state == "first_told_with_exception":
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "today", "date": LAST_WEEK}, was="st2")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
    elif state == "removal_hidden_last_week":
        tr.set_time(f"{TWO_WEEKS_AGO}T12:00:00+09:00")
        rm0, ents0 = tr.issue_entries_input(["r1"], date_str=TWO_WEEKS_AGO)
        tr.send("list_given", {"date": TWO_WEEKS_AGO, "runs": rm0, "entries": ents0, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T11:55:00+09:00")
        was_k2 = [{"child": "k2", "mode": "run", "run": "r1", "stop": "st2", "receive": {"kind": "call", "who": "g2"}}]
        tr.send("ride_set", {"children": ["k2"], "way": "home", "mode": "self", "scope": "from_date", "date": LAST_WEEK, "weekdays": [WEEKDAY]}, was=was_k2)
        tr.set_time(f"{LAST_WEEK}T11:56:00+09:00")
        was_k2_t = [{"child": "k2", "mode": "self", "run": None, "stop": None, "receive": {"kind": "call", "who": "g2"}}]
        tr.send("ride_set", {"children": ["k2"], "way": "home", "mode": "run", "run": "r1", "stop": "st2", "receive": {"kind": "call", "who": "g2"}, "scope": "today", "date": LAST_WEEK}, was=was_k2_t)
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
    elif state == "time_hidden_last_week":
        tr.set_time(f"{TWO_WEEKS_AGO}T12:00:00+09:00")
        rm0, ents0 = tr.issue_entries_input(["r1"], date_str=TWO_WEEKS_AGO)
        tr.send("list_given", {"date": TWO_WEEKS_AGO, "runs": rm0, "entries": ents0, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T11:55:00+09:00")
        tr.send("run_set", {"run": "r1", "kind": "usual", "date": LAST_WEEK, "van": "va", "way": "home", "leaves": "15:40", "ends": "16:00", "period": PERIOD, "weekday": WEEKDAY}, was={"van": "va", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False})
        tr.set_time(f"{LAST_WEEK}T11:56:00+09:00")
        tr.send("run_set", {"run": "r1", "kind": "time_today", "date": LAST_WEEK, "van": "va", "way": "home", "leaves": "15:50", "ends": "16:10"}, was={"van": "va", "way": "home", "leaves": "15:40", "ends": "16:00", "cancelled": False})
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
    elif state == "stop_hidden_last_week":
        tr.set_time(f"{TWO_WEEKS_AGO}T12:00:00+09:00")
        rm0, ents0 = tr.issue_entries_input(["r1"], date_str=TWO_WEEKS_AGO)
        tr.send("list_given", {"date": TWO_WEEKS_AGO, "runs": rm0, "entries": ents0, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T11:55:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "from_date", "date": LAST_WEEK, "weekdays": [WEEKDAY]}, was="st2")
        tr.set_time(f"{LAST_WEEK}T11:56:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st2", "scope": "today", "date": LAST_WEEK}, was="st1")
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
    elif state == "usual_changed_since":
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T12:05:00+09:00")
        tr.send("stop_set", {"child": "k2", "way": "home", "stop": "st1", "scope": "from_date", "date": TODAY, "weekdays": [WEEKDAY]}, was="st2")

    return tr, ctx


def _fire_event(tr: Tracker, name: str, ctx: dict[str, Any]) -> tuple[str, dict[str, Any], list[str]]:
    """Press the base event; return (press_id, answer, press_summary)."""
    pid = tr.next_press_id("ev")
    t_str = _iso(tr.now_dt)

    if name == "child_absent":
        ans = tr.send("child_absent", {"child": "k1", "date": TODAY}, was="came" if ctx.get("came_press") else "none", press_id=pid)
        return pid, ans, [f"{t_str} child_absent(k1)"]
    if name == "child_back":
        ans = tr.send("child_back", {"child": "k1", "date": TODAY}, was="absent", press_id=pid)
        return pid, ans, [f"{t_str} child_back(k1)"]
    if name == "ride_set_self":
        was = [{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}]
        ans = tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "self", "scope": "today", "date": TODAY}, was=was, press_id=pid)
        return pid, ans, [f"{t_str} ride_set(k1, self, today)"]
    if name == "ride_set_fetched":
        was = [{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}]
        ans = tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "fetched", "scope": "today", "date": TODAY}, was=was, press_id=pid)
        return pid, ans, [f"{t_str} ride_set(k1, fetched, today)"]
    if name == "ride_set_other_run":
        was = [{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}]
        ans = tr.send("ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r2", "scope": "today", "date": TODAY}, was=was, press_id=pid)
        return pid, ans, [f"{t_str} ride_set(k1, r1->r2, today)"]
    if name == "same_child":
        ans = tr.send("same_child", {"keep": "k1", "merge": "k_dup", "decided": True}, press_id=pid)
        return pid, ans, [f"{t_str} same_child(keep=k1, merge=k_dup)"]
    if name == "enrolment_end":
        ans = tr.send("enrolment_end", {"enrolment": "e1", "left": TODAY, "reason": "moved"}, was=None, press_id=pid)
        return pid, ans, [f"{t_str} enrolment_end(e1, {TODAY})"]
    if name == "stop_set":
        ans = tr.send("stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "today", "date": TODAY}, was="st1", press_id=pid)
        return pid, ans, [f"{t_str} stop_set(k1, st1->st2, today)"]
    if name == "receiver_set":
        ans = tr.send("receiver_set", {"child": "k1", "way": "home", "receive": {"kind": "call", "who": "g1_alt"}, "scope": "today", "date": TODAY}, was={"kind": "call", "who": "g1"}, press_id=pid)
        return pid, ans, [f"{t_str} receiver_set(k1, g1->g1_alt, today)"]
    if name == "person_bar":
        was = {"label": "민수 어머니", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": True}
        inp = {"person": "g1", "label": "민수 어머니", "phone": "010-0000-0001", "child": "k1", "relation": "mother", "is_contact": True, "may_call": False}
        ans = tr.send("person_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} person_set(g1, may_call=False)"]
    if name == "person_allow":
        was = {"label": "민수 어머니", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": False}
        inp = {"person": "g1", "label": "민수 어머니", "phone": "010-0000-0001", "child": "k1", "relation": "mother", "is_contact": True, "may_call": True}
        ans = tr.send("person_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} person_set(g1, may_call=True)"]
    if name == "run_time":
        cur_van, cur_leaves, cur_ends, cur_cancelled = tr.compute_runs(at_dt=tr.now_dt)["r1"]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {"run": "r1", "kind": "time_today", "date": TODAY, "van": cur_van, "way": "home", "leaves": "16:05", "ends": "16:25"}
        ans = tr.send("run_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} run_set(r1, time_today 16:05-16:25)"]
    if name == "run_van":
        cur_van, cur_leaves, cur_ends, cur_cancelled = tr.compute_runs(at_dt=tr.now_dt)["r1"]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {"run": "r1", "kind": "time_today", "date": TODAY, "van": "vb", "way": "home", "leaves": cur_leaves, "ends": cur_ends}
        ans = tr.send("run_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} run_set(r1, van {cur_van}->vb)"]
    if name == "run_cancelled":
        cur_van, cur_leaves, cur_ends, cur_cancelled = tr.compute_runs(at_dt=tr.now_dt)["r1"]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {"run": "r1", "kind": "cancelled", "date": TODAY, "van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends}
        ans = tr.send("run_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} run_set(r1, cancelled)"]
    if name == "run_extra":
        inp = {"run": "r_extra", "kind": "extra_run", "date": TODAY, "van": "va", "way": "home", "leaves": "16:30", "ends": "16:50"}
        ans = tr.send("run_set", inp, was=None, press_id=pid)
        return pid, ans, [f"{t_str} run_set(r_extra, extra_run)"]
    if name == "ride_set_from_date":
        was = [{"child": "k1", "mode": "run", "run": "r1", "stop": "st1", "receive": {"kind": "call", "who": "g1"}}]
        inp = {"children": ["k1"], "way": "home", "mode": "self", "scope": "from_date", "date": TODAY, "weekdays": [WEEKDAY]}
        ans = tr.send("ride_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} ride_set(k1, self, from_date)"]
    if name == "stop_set_from_date":
        inp = {"child": "k1", "way": "home", "stop": "st2", "scope": "from_date", "date": TODAY, "weekdays": [WEEKDAY]}
        ans = tr.send("stop_set", inp, was="st1", press_id=pid)
        return pid, ans, [f"{t_str} stop_set(k1, st2, from_date)"]
    if name == "receiver_set_from_date":
        inp = {"child": "k1", "way": "home", "receive": {"kind": "call", "who": "g1_alt"}, "scope": "from_date", "date": TODAY, "weekdays": [WEEKDAY]}
        ans = tr.send("receiver_set", inp, was={"kind": "call", "who": "g1"}, press_id=pid)
        return pid, ans, [f"{t_str} receiver_set(k1, g1_alt, from_date)"]
    if name == "run_usual":
        cur_van, cur_leaves, cur_ends, cur_cancelled = tr.compute_runs(at_dt=tr.now_dt)["r1"]
        was = {"van": cur_van, "way": "home", "leaves": cur_leaves, "ends": cur_ends, "cancelled": cur_cancelled}
        inp = {"run": "r1", "kind": "usual", "date": TODAY, "van": cur_van, "way": "home", "leaves": "16:05", "ends": "16:25", "period": PERIOD, "weekday": WEEKDAY}
        ans = tr.send("run_set", inp, was=was, press_id=pid)
        return pid, ans, [f"{t_str} run_set(r1, usual 16:05-16:25)"]
    if name == "weekday_confirm":
        prev = tr.send("weekday_confirm", {"period": PERIOD, "weekday": WEEKDAY, "ways": ["home"], "first_day": TODAY, "moves": [], "preview": True, "digest": None}, was=None)
        digest = prev["preview"]["digest"]
        ans = tr.send("weekday_confirm", {"period": PERIOD, "weekday": WEEKDAY, "ways": ["home"], "first_day": TODAY, "moves": [], "preview": False, "digest": digest}, was=None, press_id=pid)
        return pid, ans, [f"{t_str} weekday_confirm(mon, home)"]
    if name == "day_closed":
        ans = tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None, press_id=pid)
        return pid, ans, [f"{t_str} day_closed({TODAY}, closed)"]
    if name == "list_handed":
        rm, ents = tr.issue_entries_input(["r1"])
        iid = tr.next_issue_id("ev_cpy")
        ans = tr.send("list_handed", {"issue": iid, "date": TODAY, "runs": rm, "entries": ents, "text": "hand"}, press_id=pid)
        return pid, ans, [f"{t_str} list_handed({iid}, r1)"]
    if name == "list_given_sent":
        iid = ctx["copied_issue"]
        ans = tr.send("list_given", {"issues": [iid]}, press_id=pid)
        return pid, ans, [f"{t_str} list_given([{iid}])"]
    if name == "list_withdrawn":
        iid = ctx["copied_issue"]
        ans = tr.send("list_withdrawn", {"issues": [iid]}, press_id=pid)
        return pid, ans, [f"{t_str} list_withdrawn([{iid}])"]
    if name == "list_given_without_text":
        rm, ents = tr.issue_entries_input(["r1"])
        ans = tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True}, press_id=pid)
        return pid, ans, [f"{t_str} list_given(without_text, r1)"]
    if name == "driver_knows_cur_answered":
        iid = ctx["copied_issue"]
        ans = tr.send("driver_knows", {"issue": iid, "run": "r1", "how": "he_answered"}, press_id=pid)
        return pid, ans, [f"{t_str} driver_knows({iid}, r1, he_answered)"]
    if name == "driver_knows_cur_called":
        iid = ctx["copied_issue"]
        ans = tr.send("driver_knows", {"issue": iid, "run": "r1", "how": "i_called"}, press_id=pid)
        return pid, ans, [f"{t_str} driver_knows({iid}, r1, i_called)"]
    if name == "driver_knows_old_answered":
        iid = ctx["old_issue"]
        ans = tr.send("driver_knows", {"issue": iid, "run": "r1", "how": "he_answered"}, press_id=pid)
        return pid, ans, [f"{t_str} driver_knows({iid}, r1, he_answered)"]
    if name == "driver_knows_old_called":
        iid = ctx["old_issue"]
        ans = tr.send("driver_knows", {"issue": iid, "run": "r1", "how": "i_called"}, press_id=pid)
        return pid, ans, [f"{t_str} driver_knows({iid}, r1, i_called)"]
    if name == "driver_knows_no_text_called":
        rm, ents = tr.issue_entries_input(["r1"])
        ans = tr.send("driver_knows", {"date": TODAY, "runs": rm, "entries": ents, "how": "i_called"}, press_id=pid)
        return pid, ans, [f"{t_str} driver_knows(no_text, r1, i_called)"]
    if name == "came":
        ans = tr.send("came", {"child": "k1", "date": TODAY}, press_id=pid)
        return pid, ans, [f"{t_str} came(k1)"]
    if name == "came_undo":
        ans = tr.send("came_undo", {"child": "k1", "date": TODAY, "arrival_press": ctx["came_press"]}, press_id=pid)
        return pid, ans, [f"{t_str} came_undo(k1)"]
    raise ValueError(f"unknown event: {name}")


def _compare_day(
    tr: Tracker,
    check_label: str,
    miss_stats: dict[str, int] | None = None,
) -> list[tuple[str, Any, Any]]:
    st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{TODAY}")
    if st != 200:
        raise AssertionError(f"GET /api/day/{TODAY} returned {st}: {day}")
    expected = tr.expected_all(tr.now_dt)
    actual_runs = {r["run"]: r for r in day["runs"]}
    actual_vg_by_run: dict[str, set[str]] = {}
    for a in day["attention"]:
        if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
            actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])
    diffs: list[tuple[str, Any, Any]] = []
    for rid in sorted(set(expected) | set(actual_runs)):
        exp_needs, exp_missed, exp_vg, place = expected.get(rid, (set(), False, frozenset(), "open"))
        r = actual_runs.get(rid)
        if r is None:
            diffs.append((f"{check_label}:{rid}:missing_run", True, False))
            continue
        act_needs = set(r["needs"]) - EXCLUDED_NEEDS
        if exp_needs != act_needs:
            diffs.append((f"{check_label}:{rid}", exp_needs, act_needs))
        if place in ("on_the_road", "over"):
            act_missed = bool(r["missed"])
            act_vg = frozenset(actual_vg_by_run.get(rid, set()))
            if miss_stats is not None:
                miss_stats["missed_checks"] = miss_stats.get("missed_checks", 0) + 1
                if exp_missed:
                    miss_stats["missed_true"] = miss_stats.get("missed_true", 0) + 1
                miss_stats["van_gone_checks"] = miss_stats.get("van_gone_checks", 0) + 1
                if exp_vg:
                    miss_stats["van_gone_true"] = miss_stats.get("van_gone_true", 0) + 1
                    miss_stats["van_gone_children"] = miss_stats.get("van_gone_children", 0) + len(exp_vg)
            if exp_missed != act_missed:
                diffs.append((f"{check_label}:{rid}:missed", exp_missed, act_missed))
            if exp_vg != act_vg:
                diffs.append((f"{check_label}:{rid}:van_gone", sorted(exp_vg), sorted(act_vg)))
    return diffs


def _cause_key(diffs: list[tuple[str, Any, Any]]) -> str:
    parts = []
    for where, exp, act in diffs:
        exp_s = sorted(exp) if isinstance(exp, set) else exp
        act_s = sorted(act) if isinstance(act, set) else act
        parts.append(f"{where} exp={exp_s} act={act_s}")
    return " | ".join(parts)


class TellingTableTests(unittest.TestCase):
    def test_every_event_place_and_state(self) -> None:
        events = _build_events()
        total_cells = 0
        impossible_cells: list[tuple[str, str, str, str]] = []
        passed_cells = 0
        failed_cells: list[tuple[str, str, str, str, list[str]]] = []
        stats: dict[tuple[str, str], list[int]] = {}  # (event, state) -> [passed, tested]
        causes: dict[str, tuple[int, str, list[str]]] = {}  # cause -> (count, label, steps)
        miss_stats: dict[str, int] = {}

        for ev in events:
            for state in STATES:
                stats[(ev.name, state)] = [0, 0]
                for place in PLACES:
                    total_cells += 1
                    reason = _impossibility_reason(ev, state, place)
                    if reason is not None:
                        impossible_cells.append((ev.name, place, state, reason))
                        continue

                    tr, ctx = _setup_tracker(ev, state)
                    ev_time = _ts(PLACE_TIMES[place])
                    tr.set_time(_iso(ev_time))

                    steps: list[str] = []
                    counted = False
                    refused_msg: str | None = None
                    try:
                        if ev.is_undo:
                            base_pid, base_ans, base_steps = _fire_event(tr, ev.base_name, ctx)
                            steps.extend(base_steps)
                            if base_ans.get("result") != "done" or not base_ans.get("undo"):
                                refused_msg = f"REFUSED base returned result={base_ans.get('result')} undo={base_ans.get('undo')} code={base_ans.get('code', '')}"
                            else:
                                undo_time = ev_time + timedelta(seconds=10)
                                tr.set_time(_iso(undo_time))
                                ev_ans = tr.send("undo", {"press": base_pid})
                                steps.append(f"{_iso(undo_time)} undo({base_pid})")
                                check_base_time = undo_time
                        else:
                            _, ev_ans, ev_steps = _fire_event(tr, ev.name, ctx)
                            steps.extend(ev_steps)
                            check_base_time = ev_time

                        if refused_msg is None and ev_ans.get("result") != "done":
                            refused_msg = f"REFUSED service returned {ev_ans.get('result')}:{ev_ans.get('code', '')}"

                        if refused_msg is not None:
                            stats[(ev.name, state)][1] += 1
                            counted = True
                            failed_cells.append((ev.name, place, state, refused_msg, steps))
                            if refused_msg not in causes:
                                causes[refused_msg] = (1, f"{ev.name} @ {place} / {state}", steps)
                            else:
                                cnt, lbl, stp = causes[refused_msg]
                                causes[refused_msg] = (cnt + 1, lbl, stp)
                            continue

                        stats[(ev.name, state)][1] += 1
                        counted = True
                        diffs: list[tuple[str, Any, Any]] = []
                        diffs.extend(_compare_day(tr, "now", miss_stats))
                        diffs.extend(_compare_day(tr, "read2", miss_stats))
                        tr.set_time(_iso(check_base_time + timedelta(hours=1)))
                        diffs.extend(_compare_day(tr, "+1h", miss_stats))
                    except Exception as exc:  # noqa: BLE001
                        if not counted:
                            stats[(ev.name, state)][1] += 1
                        ck = f"CRASH {type(exc).__name__}: {exc}"
                        failed_cells.append((ev.name, place, state, ck, steps))
                        if ck not in causes:
                            causes[ck] = (1, f"{ev.name} @ {place} / {state}", steps)
                        else:
                            cnt, lbl, stp = causes[ck]
                            causes[ck] = (cnt + 1, lbl, stp)
                        continue

                    if not diffs:
                        passed_cells += 1
                        stats[(ev.name, state)][0] += 1
                    else:
                        failed_cells.append((ev.name, place, state, _cause_key(diffs), steps))
                        ck = _cause_key(diffs)
                        if ck not in causes:
                            causes[ck] = (1, f"{ev.name} @ {place} / {state}", steps)
                        else:
                            cnt, lbl, stp = causes[ck]
                            causes[ck] = (cnt + 1, lbl, stp)

        # Print summary table: event by state, passed of all
        tested_cells = passed_cells + len(failed_cells)
        print(f"\nTotal cells: {total_cells}")
        print(f"Impossible cells: {len(impossible_cells)}")
        print(f"Tested cells: {tested_cells}")
        print(f"Passed cells: {passed_cells}")
        print(f"Failed cells: {len(failed_cells)}")
        print(
            f"Miss checks (at/after departure): {miss_stats.get('missed_checks', 0)} "
            f"(missed=True: {miss_stats.get('missed_true', 0)})"
        )
        print(
            f"Van-gone checks (at/after departure): {miss_stats.get('van_gone_checks', 0)} "
            f"(runs with van_gone: {miss_stats.get('van_gone_true', 0)}, "
            f"children: {miss_stats.get('van_gone_children', 0)})"
        )
        self.assertGreaterEqual(tested_cells, 2756, f"too few tested cells: {tested_cells} < 2756")

        header = f"{'event':<30}" + "".join(f"{st[:10]:>12}" for st in STATES)
        print("\n" + header)
        print("-" * len(header))
        for ev in events:
            row = f"{ev.name:<30}"
            for st in STATES:
                p, t = stats[(ev.name, st)]
                row += f"{'-':>12}" if t == 0 else f"{p}/{t}".rjust(12)
            print(row)

        if impossible_cells:
            imp_reasons: dict[str, int] = {}
            for _, _, _, r in impossible_cells:
                imp_reasons[r] = imp_reasons.get(r, 0) + 1
            print("\nImpossible reasons:")
            for r, cnt in sorted(imp_reasons.items(), key=lambda kv: -kv[1]):
                print(f"  {cnt:4d}x {r}")

        if failed_cells:
            print(f"\nFailure groups ({len(causes)}):")
            for ck, (cnt, lbl, stp) in sorted(causes.items(), key=lambda kv: -kv[1][0]):
                print(f"  {cnt:4d}x [{lbl}] {ck}")
                print(f"         presses: {' ; '.join(stp)}")
            self.fail(f"{len(failed_cells)} failing cells in {len(causes)} cause groups")


class Point14DayClosedTests(unittest.TestCase):
    """Named tests for each part (a, b, c, d, e) and each undo of point 14."""

    def _new_tr(self, closed_days: list[dict[str, Any]] | None = None) -> Tracker:
        ac = _make_academy()
        if closed_days is not None:
            ac["closed_days"] = closed_days
        return Tracker(ac)

    def _check(self, tr: Tracker, label: str, *, target_date: str = TODAY) -> None:
        st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{target_date}")
        self.assertEqual(st, 200, f"{label}: HTTP {st}: {day}")
        expected = tr.expected_all(tr.now_dt) if target_date == TODAY else {}
        actual_runs = {r["run"]: r for r in day["runs"]}
        actual_vg_by_run: dict[str, set[str]] = {}
        for a in day["attention"]:
            if a["code"] == "van_gone" and a.get("run") is not None and a.get("child") is not None:
                actual_vg_by_run.setdefault(a["run"], set()).add(a["child"])
        diffs = []
        for rid in sorted(set(expected) | set(actual_runs)):
            if rid not in expected:
                diffs.append(f"{rid}: unexpected_run")
                continue
            exp_needs, exp_missed, exp_vg, place = expected[rid]
            r = actual_runs.get(rid)
            if r is None:
                diffs.append(f"{rid}: missing_run (exp needs={sorted(exp_needs)})")
                continue
            act_needs = set(r["needs"]) - EXCLUDED_NEEDS
            if exp_needs != act_needs:
                diffs.append(f"{rid}: needs exp={sorted(exp_needs)} act={sorted(act_needs)}")
            if place in ("on_the_road", "over"):
                if exp_missed != bool(r["missed"]):
                    diffs.append(f"{rid}: missed exp={exp_missed} act={bool(r['missed'])}")
                act_vg = frozenset(actual_vg_by_run.get(rid, set()))
                if exp_vg != act_vg:
                    diffs.append(f"{rid}: van_gone exp={sorted(exp_vg)} act={sorted(act_vg)}")
        self.assertEqual(diffs, [], f"{label}: " + "; ".join(diffs))

    def _undo_press(self, tr: Tracker, ans: dict[str, Any], pid: str, label: str) -> None:
        self.assertEqual(ans.get("result"), "done", f"{label}: base press failed: {ans}")
        self.assertTrue(ans.get("undo"), f"{label}: day_closed must be undoable: {ans}")
        uans = tr.send("undo", {"press": pid})
        self.assertEqual(uans.get("result"), "done", f"{label}: undo refused: {uans}")

    def test_p14a_closed_after_given_holds_child(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T13:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14a_given")

    def test_p14a_closed_after_known_holds_child(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("driver_knows", {"date": TODAY, "runs": rm, "entries": ents, "how": "i_called"})
        tr.set_time(f"{TODAY}T13:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14a_known")

    def test_p14a_closed_after_copied_not_answered(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_handed", {"issue": "i1", "date": TODAY, "runs": rm, "entries": ents, "text": "t"})
        tr.set_time(f"{TODAY}T13:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14a_copied")

    def test_p14a_closed_after_given_then_told_cancelled_is_quiet(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T13:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        tr.set_time(f"{TODAY}T13:05:00+09:00")
        rm_c, ents_c = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm_c, "entries": ents_c, "without_text": True})
        self._check(tr, "14a_told_cancelled")

    def test_p14a_closed_after_given_empty_does_not_stand(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r2"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T13:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14a_empty_given")

    def test_p14b_closed_nothing_told_today_quiet(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T13:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14b_closed_last_week_told")

    def test_p14c_open_closed_holiday_resets_has_and_asks_give(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "closed"}])
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "open"}, was="closed")
        self._check(tr, "14c_open_closed_holiday")
        st, day = tr.svc.request(DEVICE, "GET", f"/api/day/{TODAY}")
        self.assertEqual(st, 200)
        r1 = next(r for r in day["runs"] if r["run"] == "r1")
        self.assertIsNone(r1["has"], f"14c: expected has=None until told today, got {r1['has']}")

    def test_p14c_open_closed_by_press_resets_has_and_asks_give(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T11:30:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "open"}, was="closed")
        self._check(tr, "14c_open_after_close_press")

    def test_p14c_open_undecided_holiday_resets_has_and_asks_give(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "undecided"}])
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "open"}, was="undecided")
        self._check(tr, "14c_open_undecided_holiday")

    def test_p14d_told_on_closed_day_teaches_nothing(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TWO_WEEKS_AGO}T12:00:00+09:00")
        rm0, ents0 = tr.issue_entries_input(["r1"], date_str=TWO_WEEKS_AGO)
        tr.send("list_given", {"date": TWO_WEEKS_AGO, "runs": rm0, "entries": ents0, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm1, ents1 = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm1, "entries": ents1, "without_text": True})
        tr.set_time(f"{LAST_WEEK}T13:00:00+09:00")
        tr.send("day_closed", {"date": LAST_WEEK, "state": "closed"}, was=None)
        tr.set_time(f"{LAST_WEEK}T13:05:00+09:00")
        rm_c, ents_c = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm_c, "entries": ents_c, "without_text": True})
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        self._check(tr, "14d_next_week_keeps_usual")

    def test_p14e_open_inside_cutoff_asks_driver(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "closed"}])
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T15:35:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "open"}, was="closed")
        self._check(tr, "14e_open_late")

    def test_p14e_open_after_departure_no_miss_and_van_gone(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "closed"}])
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T15:55:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "open"}, was="closed")
        self._check(tr, "14e_open_after_departure")

    def test_p14e_close_inside_cutoff_asks_driver(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T15:35:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14e_close_late")

    def test_p14e_close_after_departure_no_miss(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"])
        tr.send("list_given", {"date": TODAY, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T15:55:00+09:00")
        tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None)
        self._check(tr, "14e_close_after_departure")

    def test_p14_undo_close_before_cutoff(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        ans = tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None, press_id="p_cls")
        tr.set_time(f"{TODAY}T12:10:00+09:00")
        self._undo_press(tr, ans, "p_cls", "undo_close_before_cutoff")
        self._check(tr, "undo_close_before_cutoff")

    def test_p14_undo_close_between_cutoff_and_departure(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        ans = tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None, press_id="p_cls")
        tr.set_time(f"{TODAY}T15:35:00+09:00")
        self._undo_press(tr, ans, "p_cls", "undo_close_between")
        self._check(tr, "undo_close_between")

    def test_p14_undo_close_after_departure(self) -> None:
        tr = self._new_tr()
        tr.set_time(f"{LAST_WEEK}T12:00:00+09:00")
        rm, ents = tr.issue_entries_input(["r1"], date_str=LAST_WEEK)
        tr.send("list_given", {"date": LAST_WEEK, "runs": rm, "entries": ents, "without_text": True})
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        ans = tr.send("day_closed", {"date": TODAY, "state": "closed"}, was=None, press_id="p_cls")
        tr.set_time(f"{TODAY}T15:55:00+09:00")
        self._undo_press(tr, ans, "p_cls", "undo_close_after_dep")
        self._check(tr, "undo_close_after_dep")

    def test_p14_undo_open_from_closed(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "closed"}])
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        ans = tr.send("day_closed", {"date": TODAY, "state": "open"}, was="closed", press_id="p_opn")
        tr.set_time(f"{TODAY}T12:10:00+09:00")
        self._undo_press(tr, ans, "p_opn", "undo_open_from_closed")
        self._check(tr, "undo_open_from_closed")

    def test_p14_undo_open_from_undecided(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "undecided"}])
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        ans = tr.send("day_closed", {"date": TODAY, "state": "open"}, was="undecided", press_id="p_opn")
        tr.set_time(f"{TODAY}T12:10:00+09:00")
        self._undo_press(tr, ans, "p_opn", "undo_open_from_undecided")
        self._check(tr, "undo_open_from_undecided")

    def test_p14_undo_close_from_undecided(self) -> None:
        tr = self._new_tr([{"date": TODAY, "kind": "public_holiday", "state": "undecided"}])
        tr.set_time(f"{TODAY}T12:00:00+09:00")
        ans = tr.send("day_closed", {"date": TODAY, "state": "closed"}, was="undecided", press_id="p_cls")
        tr.set_time(f"{TODAY}T12:10:00+09:00")
        self._undo_press(tr, ans, "p_cls", "undo_close_from_undecided")
        self._check(tr, "undo_close_from_undecided")


if __name__ == "__main__":
    unittest.main()
