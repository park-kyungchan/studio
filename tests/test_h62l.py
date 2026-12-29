"""H62l tests for DESIGN 4.4 points 15 and 18 on BOTH fake and real PostgreSQL."""

from __future__ import annotations

import copy
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable

from studio import db
from studio.app_host import host_list_begin
from studio.fake.service import Service as FakeService
from studio.rules import entries_differ
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster
from tests.test_table import DEVICE, EXCLUDED_NEEDS, PERIOD, WEEKDAY

MON0 = "2027-02-01"
MON1 = "2027-02-08"


def _make_academy(
    *,
    extra_children: list[dict[str, Any]] | None = None,
    extra_guardians: list[dict[str, Any]] | None = None,
    extra_links: list[dict[str, Any]] | None = None,
    extra_enrolments: list[dict[str, Any]] | None = None,
    extra_rides: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Invented academy for H62l tests (phones 010-0000-NNNN)."""
    children = [
        {"child": "k1", "label": "민수", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False},
        {"child": "k2", "label": "지우", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False},
        {"child": "k3", "label": "서연", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False},
    ]
    guardians = [
        {"person": "g1a", "label": "민수 어머니", "phone": "010-0000-0101"},
        {"person": "g2a", "label": "지우 할머니", "phone": "010-0000-0201"},
        {"person": "g3a", "label": "서연 어머니", "phone": "010-0000-0301"},
    ]
    links = [
        {"child": "k1", "person": "g1a", "relation": "mother", "is_contact": True, "may_call": True},
        {"child": "k2", "person": "g2a", "relation": "grandmother", "is_contact": True, "may_call": True},
        {"child": "k3", "person": "g3a", "relation": "mother", "is_contact": True, "may_call": True},
    ]
    enrolments = [
        {
            "enrolment": "e1", "child": "k1", "subject": "music",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        },
        {
            "enrolment": "e2", "child": "k2", "subject": "art",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        },
        {
            "enrolment": "e3", "child": "k3", "subject": "music",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        },
    ]
    usual_rides = [
        {
            "period": PERIOD, "child": "k1", "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": "r1", "stop": "st1",
            "receive": {"kind": "call", "who": {"id": "g1a", "label": "민수 어머니", "relation": "mother"}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        },
        {
            "period": PERIOD, "child": "k2", "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": "r1", "stop": "st2",
            "receive": {"kind": "call", "who": {"id": "g2a", "label": "지우 할머니", "relation": "grandmother"}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        },
        {
            "period": PERIOD, "child": "k3", "weekday": WEEKDAY, "way": "home",
            "mode": "run", "run": "r2", "stop": "st3",
            "receive": {"kind": "call", "who": {"id": "g3a", "label": "서연 어머니", "relation": "mother"}, "source": "table"},
            "from": "2027-01-01", "to": None, "source": "table",
        },
    ]
    if extra_children:
        children.extend(extra_children)
    if extra_guardians:
        guardians.extend(extra_guardians)
    if extra_links:
        links.extend(extra_links)
    if extra_enrolments:
        enrolments.extend(extra_enrolments)
    if extra_rides:
        usual_rides.extend(extra_rides)
    return {
        "contract": 2,
        "persons": [{"person": "acc_h", "label": "원장", "role": "head"}],
        "devices": [
            {"device": DEVICE, "kind": "phone", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"},
            {"device": "dev_pc", "kind": "pc", "state": "approved", "last_seen": "2027-01-01T12:00:00+09:00"},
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
        "weekday_states": [{"weekday": WEEKDAY, "in": "usual", "home": "usual"}],
        "usual_rides": usual_rides,
    }


def _with_dup(
    dup_id: str,
    *,
    ride_run: str | None = "r2",
    ride_stop: str | None = "st3",
    ride_from: str = "2027-01-01",
    ride_mode: str = "run",
    receive_kind: str = "call",
) -> dict[str, Any]:
    gid = f"g_{dup_id}"
    rec: dict[str, Any] = (
        {"kind": "call", "who": {"id": gid, "label": "민수 아버지", "relation": "father"}, "source": "table"}
        if receive_kind == "call"
        else {"kind": receive_kind, "source": "table"}
    )
    extra_rides = []
    if ride_mode != "none":
        extra_rides.append({
            "period": PERIOD, "child": dup_id, "weekday": WEEKDAY, "way": "home",
            "mode": ride_mode, "run": ride_run if ride_mode == "run" else None,
            "stop": ride_stop if ride_mode == "run" else None,
            "receive": rec,
            "from": ride_from, "to": None, "source": "table",
        })
    return _make_academy(
        extra_children=[{
            "child": dup_id, "label": "민수", "tell": "별칭",
            "birth_year": 2018, "preschool": False, "provisional": True,
        }],
        extra_guardians=[{"person": gid, "label": "민수 아버지", "phone": "010-0000-0101"}],
        extra_links=[{"child": dup_id, "person": gid, "relation": "father", "is_contact": True, "may_call": True}],
        extra_enrolments=[{
            "enrolment": f"e_{dup_id}", "child": dup_id, "subject": "art",
            "joined": "2027-01-01", "left": None, "leave_reason": None,
            "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": [WEEKDAY]}],
        }],
        extra_rides=extra_rides,
    )


class _PgEnv:
    def __init__(self) -> None:
        self.cluster = Cluster()
        self.admin_dsn = self.cluster.start()
        apply_migration(self.admin_dsn)
        self.svc_dsn = service_dsn_from_admin(self.admin_dsn)
        self.tmp = Path(tempfile.mkdtemp(prefix="h62l-pg-"))
        self.mnu = self.tmp / "must_not_undo.jsonl"

    def make_service(
        self, academy: dict[str, Any], start_time: str
    ) -> tuple[StoreService, Callable[[str], None], Callable[[], None]]:
        if self.mnu.exists():
            self.mnu.unlink()
        host_list_begin(self.mnu)
        load_academy(self.admin_dsn, academy, clear=True)
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.person(id) VALUES ('__pc_fixture__') ON CONFLICT (id) DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'head') ON CONFLICT DO NOTHING")
            conn.execute(f"UPDATE app.device SET person_id = '__pc_fixture__' WHERE id = '{DEVICE}'")
            conn.execute("UPDATE app.device SET person_id = '__pc_fixture__' WHERE id = 'dev_pc'")
        self.cluster.set_clock(start_time)
        svc = StoreService(self.svc_dsn, must_not_undo_path=self.mnu, device_cookies=test_device_cookies(self.admin_dsn))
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


class _Client:
    def __init__(self, svc: Any, set_clock: Callable[[str], None], now: str) -> None:
        self.svc = svc
        self._set_clock = set_clock
        self.now = now
        self.seq = 0
        self.day_ver = 0

    def at(self, ts: str) -> None:
        self.now = ts
        self._set_clock(ts)

    def press(
        self,
        action: str,
        inp: dict[str, Any],
        *,
        pid: str | None = None,
        was: Any = None,
        device: str = DEVICE,
        line: bool = True,
        pressed_at: str | None = None,
    ) -> dict[str, Any]:
        self.seq += 1
        press_id = pid or f"p{self.seq:04d}"
        st, ans = self.svc.request(
            device,
            "POST",
            "/api/press",
            {
                "press": press_id,
                "action": action,
                "input": inp,
                "saw": {"gen": 1, "day": self.day_ver},
                "was": was,
                "proposal": None,
                "line": line,
                "pressed_at": pressed_at or self.now,
                "clock_off": 0,
            },
            role="head",
        )
        assert st == 200, f"HTTP {st} for {action}: {ans}"
        if ans.get("day") is not None:
            self.day_ver = max(self.day_ver, int(ans["day"]))
        return ans

    def day(self, date_str: str = MON0) -> dict[str, Any]:
        st, d = self.svc.request(DEVICE, "GET", f"/api/day/{date_str}", None, role="head")
        assert st == 200, f"HTTP {st} for GET /api/day/{date_str}: {d}"
        self.day_ver = max(self.day_ver, int(d["version"]))
        return d

    def run_obj(self, run_id: str, date_str: str = MON0) -> dict[str, Any]:
        d = self.day(date_str)
        return next(r for r in d["runs"] if r["run"] == run_id)

    def issue_payload(self, run_ids: list[str], date_str: str = MON0) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        d = self.day(date_str)
        rm: list[dict[str, str]] = []
        ents: list[dict[str, Any]] = []
        for r in d["runs"]:
            if r["run"] not in run_ids:
                continue
            rm.append({"run": r["run"], "van": r["van"], "leaves": r["leaves"]})
            for e in r["entries"]:
                rec = e["receive"]
                rec_inp: dict[str, Any] = (
                    {"kind": "call", "who": rec["who"]["id"]} if rec["kind"] == "call" else {"kind": rec["kind"]}
                )
                stop = e["stop"]["id"] if isinstance(e.get("stop"), dict) else e.get("stop")
                item: dict[str, Any] = {"run": r["run"], "child": e["child"], "stop": stop, "receive": rec_inp}
                if e.get("at") is not None:
                    item["at"] = e["at"]
                ents.append(item)
        return rm, ents


class H62lTests(unittest.TestCase):
    def _for_both(
        self,
        academy_fn: Callable[[], dict[str, Any]],
        start_time: str,
        fn: Callable[[str, _Client], None],
    ) -> None:
        for sk in ("fake", "real"):
            with self.subTest(service=sk):
                acad = academy_fn()
                if sk == "fake":
                    svc = FakeService(copy.deepcopy(acad), start_time)
                    cli = _Client(svc, svc.at, start_time)
                    fn(sk, cli)
                else:
                    env = _get_pg_env()
                    svc, set_clock, close = env.make_service(copy.deepcopy(acad), start_time)
                    try:
                        cli = _Client(svc, set_clock, start_time)
                        fn(sk, cli)
                    finally:
                        close()

    # ---- Point 15a: two presses made the same text given or known ----
    def test_15a_two_list_given_undo_first_keeps_second(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            rm, ents = c.issue_payload(["r1"])
            c.press("list_handed", {"issue": "i1", "date": MON0, "runs": rm, "entries": ents, "text": "t"}, pid="lh")
            c.at(f"{MON0}T09:01:00+09:00")
            c.press("list_given", {"issues": ["i1"]}, pid="lg1")
            c.at(f"{MON0}T09:02:00+09:00")
            c.press("list_given", {"issues": ["i1"]}, pid="lg2", device="dev_pc")
            c.at(f"{MON0}T09:03:00+09:00")
            au = c.press("undo", {"press": "lg1"}, pid="u1")
            self.assertEqual(au["result"], "done", au)
            r1 = c.run_obj("r1")
            self.assertIsNotNone(r1["has"], f"[{sk}] undo(lg1) wiped lg2")
            self.assertEqual(r1["has"]["issue"], "i1")
            self.assertEqual(set(r1["needs"]) - EXCLUDED_NEEDS, set())

        self._for_both(_make_academy, f"{MON0}T09:00:00+09:00", _check)

    def test_15a_two_driver_knows_undo_first_keeps_second(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            rm, ents = c.issue_payload(["r1"])
            c.press("list_handed", {"issue": "i1", "date": MON0, "runs": rm, "entries": ents, "text": "t"}, pid="lh")
            c.at(f"{MON0}T09:01:00+09:00")
            c.press("driver_knows", {"issue": "i1", "run": "r1", "how": "i_called"}, pid="dk1")
            c.at(f"{MON0}T09:02:00+09:00")
            c.press("driver_knows", {"issue": "i1", "run": "r1", "how": "he_answered"}, pid="dk2", device="dev_pc")
            c.at(f"{MON0}T09:03:00+09:00")
            au = c.press("undo", {"press": "dk1"}, pid="u1")
            self.assertEqual(au["result"], "done", au)
            r1 = c.run_obj("r1")
            self.assertIsNotNone(r1["has"], f"[{sk}] undo(dk1) wiped dk2")
            self.assertEqual(r1["has"]["issue"], "i1")

        self._for_both(_make_academy, f"{MON0}T09:00:00+09:00", _check)

    # ---- Point 15b: creator issue referenced by a later standing press ----
    def test_15b_creator_undo_refused_while_later_press_stands(self) -> None:
        cases = (
            ("list_given", "list_given"),
            ("list_given", "driver_knows"),
            ("driver_knows", "list_given"),
            ("driver_knows", "driver_knows"),
        )
        for creator, follower in cases:
            with self.subTest(creator=creator, follower=follower):
                def _check(sk: str, c: _Client, _cr: str = creator, _fl: str = follower) -> None:
                    rm, ents = c.issue_payload(["r2"])
                    if _cr == "list_given":
                        c.press("list_given", {"date": MON0, "runs": rm, "entries": ents, "without_text": True}, pid="p1")
                    else:
                        c.press("driver_knows", {"date": MON0, "runs": rm, "entries": ents, "how": "i_called"}, pid="p1")
                    c.at(f"{MON0}T09:01:00+09:00")
                    if _fl == "list_given":
                        c.press("list_given", {"issues": ["p1"]}, pid="p2", device="dev_pc")
                    else:
                        c.press("driver_knows", {"issue": "p1", "run": "r2", "how": "he_answered"}, pid="p2", device="dev_pc")
                    c.at(f"{MON0}T09:02:00+09:00")
                    au = c.press("undo", {"press": "p1"}, pid="u1")
                    self.assertEqual((au["result"], au.get("code")), ("refused", "changed_since"), f"[{sk}] {au}")
                    if not (_cr == "driver_knows" and _fl == "list_given"):
                        # Once the later press is undone, undoing the creator succeeds.
                        c.at(f"{MON0}T09:03:00+09:00")
                        au2 = c.press("undo", {"press": "p2"}, pid="u2")
                        self.assertEqual(au2["result"], "done", f"[{sk}] {au2}")
                        c.at(f"{MON0}T09:04:00+09:00")
                        au3 = c.press("undo", {"press": "p1"}, pid="u3")
                        self.assertEqual(au3["result"], "done", f"[{sk}] {au3}")

                self._for_both(_make_academy, f"{MON0}T09:00:00+09:00", _check)

    # ---- Point 15c: waiting given/known vs withdrawn -> last pressed holds ----
    def test_15c_waiting_last_pressed_holds(self) -> None:
        scenarios = [
            ("dk_then_wd", [("dk", "09:00:00"), ("wd", "09:01:00")], False, None),
            ("lg_then_wd", [("lg", "09:00:00"), ("wd", "09:01:00")], False, None),
            ("wd_then_dk", [("wd", "09:00:00"), ("dk", "09:01:00")], True, f"{MON0}T09:01:00+09:00"),
            ("wd_then_lg", [("wd", "09:00:00"), ("lg", "09:01:00")], True, f"{MON0}T09:01:00+09:00"),
            ("lg_wd_dk", [("lg", "09:00:00"), ("wd", "09:01:00"), ("dk", "09:02:00")], True, f"{MON0}T09:02:00+09:00"),
            ("lg_wd_lg2", [("lg", "09:00:00"), ("wd", "09:01:00"), ("lg", "09:02:00")], True, f"{MON0}T09:02:00+09:00"),
            ("wd_lg_wd2", [("wd", "09:00:00"), ("lg", "09:01:00"), ("wd", "09:02:00")], False, None),
        ]
        for name, steps, expect_has, expect_time in scenarios:
            with self.subTest(scenario=name):
                def _check(
                    sk: str,
                    c: _Client,
                    _steps: list[tuple[str, str]] = steps,
                    _eh: bool = expect_has,
                    _et: str | None = expect_time,
                ) -> None:
                    for idx, (kind, hhmmss) in enumerate(_steps, 1):
                        c.at(f"{MON0}T{hhmmss}+09:00")
                        if kind == "dk":
                            ans = c.press("driver_knows", {"issue": "m1", "run": "r1", "how": "i_called"}, pid=f"w{idx}")
                        elif kind == "lg":
                            ans = c.press("list_given", {"issues": ["m1"]}, pid=f"w{idx}")
                        else:
                            ans = c.press("list_withdrawn", {"issues": ["m1"]}, pid=f"w{idx}")
                        self.assertTrue(ans.get("waiting"), f"[{sk}] {ans}")
                    c.at(f"{MON0}T09:05:00+09:00")
                    rm, ents = c.issue_payload(["r1"])
                    c.press("list_handed", {"issue": "m1", "date": MON0, "runs": rm, "entries": ents, "text": "t"}, pid="lh")
                    r1 = c.run_obj("r1")
                    if _eh:
                        self.assertIsNotNone(r1["has"], f"[{sk}] expected m1 to hold")
                        self.assertEqual(r1["has"]["issue"], "m1")
                        self.assertEqual(r1["has"]["time"], _et, f"[{sk}] {r1['has']}")
                        self.assertEqual(set(r1["needs"]) - EXCLUDED_NEEDS, set())
                    else:
                        self.assertIsNone(r1["has"], f"[{sk}] expected m1 withdrawn: {r1['has']}")
                        self.assertEqual(set(r1["needs"]) - EXCLUDED_NEEDS, {"give"})

                self._for_both(_make_academy, f"{MON0}T09:00:00+09:00", _check)

    def test_15c_online_withdrawn_after_given_stays_refused(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            rm, ents = c.issue_payload(["r1"])
            c.press("list_handed", {"issue": "i1", "date": MON0, "runs": rm, "entries": ents, "text": "t"}, pid="lh")
            c.at(f"{MON0}T09:01:00+09:00")
            c.press("list_given", {"issues": ["i1"]}, pid="lg")
            c.at(f"{MON0}T09:02:00+09:00")
            aw = c.press("list_withdrawn", {"issues": ["i1"]}, pid="wd")
            self.assertEqual((aw["result"], aw.get("code")), ("refused", "changed_since"), f"[{sk}] {aw}")

        self._for_both(_make_academy, f"{MON0}T09:00:00+09:00", _check)

    # ---- Point 15d: undo of waiting press works before and after arrival ----
    def test_15d_undo_waiting_press_after_and_before_arrival(self) -> None:
        for order in ("after", "before"):
            with self.subTest(undo_order=order):
                def _check(sk: str, c: _Client, _ord: str = order) -> None:
                    c.press("list_given", {"issues": ["mw"]}, pid="lg1")
                    c.at(f"{MON0}T09:01:00+09:00")
                    rm, ents = c.issue_payload(["r2"])
                    if _ord == "after":
                        c.press("list_handed", {"issue": "mw", "date": MON0, "runs": rm, "entries": ents, "text": "t"}, pid="lh")
                        c.at(f"{MON0}T09:02:00+09:00")
                        au = c.press("undo", {"press": "lg1"}, pid="u1")
                    else:
                        au = c.press("undo", {"press": "lg1"}, pid="u1")
                        c.at(f"{MON0}T09:02:00+09:00")
                        c.press("list_handed", {"issue": "mw", "date": MON0, "runs": rm, "entries": ents, "text": "t"}, pid="lh")
                    self.assertEqual(au["result"], "done", f"[{sk}] {au}")
                    r2 = c.run_obj("r2")
                    self.assertIsNone(r2["has"], f"[{sk}] undo(waiting lg1) did not end it: {r2['has']}")

                self._for_both(_make_academy, f"{MON0}T09:00:00+09:00", _check)

    # ---- Point 18a: kept child's usual ride & day changes win in BOTH directions ----
    def test_18a_usual_ride_kept_wins_both_id_directions(self) -> None:
        # dup_id sorts before k1 ('a_dup') and after k1 ('z_dup'); keep/merge tested both ways.
        for dup_id in ("a_dup", "z_dup"):
            for keep, merge, expect_run, expect_stop in (
                ("k1", dup_id, "r1", "st1"),
                (dup_id, "k1", "r2", "st3"),
            ):
                with self.subTest(dup=dup_id, keep=keep, merge=merge):
                    def _check(
                        sk: str,
                        c: _Client,
                        _k: str = keep,
                        _m: str = merge,
                        _er: str = expect_run,
                        _es: str = expect_stop,
                    ) -> None:
                        c.press("same_child", {"keep": _k, "merge": _m, "decided": True}, pid="sc")
                        d = c.day()
                        r_exp = next(r for r in d["runs"] if r["run"] == _er)
                        r_other = next(r for r in d["runs"] if r["run"] != _er)
                        ent = next((e for e in r_exp["entries"] if e["child"] == _k), None)
                        self.assertIsNotNone(ent, f"[{sk}] {_k} missing on {_er}: {d['runs']}")
                        self.assertEqual(ent["stop"]["id"], _es)
                        self.assertNotIn(_k, [e["child"] for e in r_other["entries"]])

                    self._for_both(
                        lambda _d=dup_id: _with_dup(_d, ride_run="r2", ride_stop="st3", ride_from="2027-01-15"),
                        f"{MON0}T10:00:00+09:00",
                        _check,
                    )

    def test_18a_merge_fills_only_where_kept_has_none(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            c.press("same_child", {"keep": "a_dup", "merge": "k1", "decided": True}, pid="sc")
            r1 = c.run_obj("r1")
            ent = next((e for e in r1["entries"] if e["child"] == "a_dup"), None)
            self.assertIsNotNone(ent, f"[{sk}] merged child's whole ride should fill empty kept ride")
            self.assertEqual(ent["stop"]["id"], "st1")
            self.assertEqual(ent["receive"]["who"]["id"], "g1a")

        self._for_both(
            lambda: _with_dup("a_dup", ride_mode="none"),
            f"{MON0}T10:00:00+09:00",
            _check,
        )

    def test_18a_day_change_same_aspect_kept_wins_and_undo_falls_through(self) -> None:
        def _check_kept(sk: str, c: _Client) -> None:
            # Kept k1 sets stop=st2 at 10:00; merged z_dup sets stop=st3 LATER at 10:01.
            c.press("stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "today", "date": MON0}, was="st1", pid="ps1")
            c.at(f"{MON0}T10:01:00+09:00")
            c.press("stop_set", {"child": "z_dup", "way": "home", "stop": "st3", "scope": "today", "date": MON0}, was="st3", pid="ps2")
            c.at(f"{MON0}T10:02:00+09:00")
            c.press("same_child", {"keep": "k1", "merge": "z_dup", "decided": True}, pid="sc")
            r1 = c.run_obj("r1")
            k1_ent = next(e for e in r1["entries"] if e["child"] == "k1")
            self.assertEqual(k1_ent["stop"]["id"], "st2", f"[{sk}] kept stop should hold over later merged stop")

        def _check_fallthrough(sk: str, c: _Client) -> None:
            # Undo k1's own stop_set before joining -> k1 has no stop change, so z_dup's stop=st3 applies.
            c.press("stop_set", {"child": "k1", "way": "home", "stop": "st2", "scope": "today", "date": MON0}, was="st1", pid="ps1")
            c.at(f"{MON0}T10:01:00+09:00")
            au = c.press("undo", {"press": "ps1"}, pid="u1")
            self.assertEqual(au["result"], "done", au)
            c.at(f"{MON0}T10:02:00+09:00")
            c.press("stop_set", {"child": "z_dup", "way": "home", "stop": "st3", "scope": "today", "date": MON0}, was="st3", pid="ps2")
            c.at(f"{MON0}T10:03:00+09:00")
            c.press("same_child", {"keep": "k1", "merge": "z_dup", "decided": True}, pid="sc")
            r1b = c.run_obj("r1")
            k1_ent_b = next(e for e in r1b["entries"] if e["child"] == "k1")
            self.assertEqual(k1_ent_b["stop"]["id"], "st3", f"[{sk}] after undo of kept stop, merged stop should apply")

        self._for_both(lambda: _with_dup("z_dup", ride_run="r1", ride_stop="st3"), f"{MON0}T10:00:00+09:00", _check_kept)
        self._for_both(lambda: _with_dup("z_dup", ride_run="r1", ride_stop="st3"), f"{MON0}T10:00:00+09:00", _check_fallthrough)

    # ---- Point 18b: told text naming both numbers asks give; has shows child once with kept entry ----
    def test_18b_told_both_numbers_asks_give_and_has_shows_kept_once(self) -> None:
        for dup_id in ("a_dup", "z_dup"):
            with self.subTest(dup=dup_id):
                def _check(sk: str, c: _Client, _d: str = dup_id) -> None:
                    rm, ents = c.issue_payload(["r1"])
                    c.press("list_given", {"date": MON0, "runs": rm, "entries": ents, "without_text": True}, pid="lg1")
                    c.at(f"{MON0}T10:05:00+09:00")
                    c.press("same_child", {"keep": "k1", "merge": _d, "decided": True}, pid="sc")
                    r1 = c.run_obj("r1")
                    k1_in_has = [e for e in r1["has"]["entries"] if e["child"] == "k1"]
                    self.assertEqual(len(k1_in_has), 1, f"[{sk}] duplicate in has: {r1['has']['entries']}")
                    self.assertEqual(k1_in_has[0]["stop"]["id"], "st1", f"[{sk}] has must keep kept child's entry")
                    self.assertIn("give", r1["needs"], f"[{sk}] told text named two children, must ask give: {r1['needs']}")

                    # Telling again with one child clears give.
                    c.at(f"{MON0}T10:10:00+09:00")
                    rm2, ents2 = c.issue_payload(["r1"])
                    c.press("list_given", {"date": MON0, "runs": rm2, "entries": ents2, "without_text": True}, pid="lg2")
                    r1_after = c.run_obj("r1")
                    self.assertEqual(set(r1_after["needs"]) - EXCLUDED_NEEDS, set())

                self._for_both(
                    lambda _d=dup_id: _with_dup(_d, ride_run="r1", ride_stop="st3"),
                    f"{MON0}T10:00:00+09:00",
                    _check,
                )

    def test_18b_earlier_week_told_both_numbers_next_monday(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            rm, ents = c.issue_payload(["r1"], date_str=MON0)
            c.press("list_given", {"date": MON0, "runs": rm, "entries": ents, "without_text": True}, pid="lg1")
            c.at(f"{MON1}T10:00:00+09:00")
            c.press("same_child", {"keep": "k1", "merge": "z_dup", "decided": True}, pid="sc")
            r1 = c.run_obj("r1", date_str=MON1)
            k1_in_has = [e for e in r1["has"]["entries"] if e["child"] == "k1"]
            self.assertEqual(len(k1_in_has), 1, f"[{sk}] {r1['has']['entries']}")
            self.assertEqual(k1_in_has[0]["stop"]["id"], "st1")
            self.assertIn("give", r1["needs"], f"[{sk}] {r1['needs']}")

        self._for_both(
            lambda: _with_dup("z_dup", ride_run="r1", ride_stop="st3"),
            f"{MON0}T10:00:00+09:00",
            _check,
        )

    # ---- Point 18c: merged number on list at departure -> no van_gone ----
    def test_18c_same_child_after_departure_no_van_gone(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            c.press(
                "ride_set",
                {"children": ["z_dup"], "way": "home", "mode": "run", "run": "r2", "stop": "st1", "receive": {"kind": "alone"}, "scope": "today", "date": MON0},
                was=[{"child": "z_dup", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )
            rm, ents = c.issue_payload(["r2"])
            c.press("list_given", {"date": MON0, "runs": rm, "entries": ents, "without_text": True})
            c.at(f"{MON0}T17:40:00+09:00")
            c.press("same_child", {"keep": "k1", "merge": "z_dup", "decided": True})
            d = c.day()
            vg = [a for a in d["attention"] if a["code"] == "van_gone"]
            self.assertEqual(vg, [], f"[{sk}] false van_gone: {vg}")

        self._for_both(
            lambda: _with_dup("z_dup", ride_mode="none"),
            f"{MON0}T14:00:00+09:00",
            _check,
        )

    # ---- Point 18d: empty stop / receiver / at beside filled ones ----
    def test_18d_entries_differ_empty_stop_receiver_at_no_crash(self) -> None:
        a = [
            {"child": "k1", "stop": None, "receive": {"kind": "alone"}, "at": None},
            {"child": "k2", "stop": {"id": "st1", "label": "s1"}, "receive": {"kind": "call", "who": {"id": "g1a"}}, "at": "15:50"},
        ]
        b = [
            {"child": "k2", "stop": {"id": "st1", "label": "s1"}, "receive": {"kind": "call", "who": {"id": "g1a"}}, "at": "15:50"},
            {"child": "k1", "stop": None, "receive": {"kind": "alone"}, "at": None},
        ]
        self.assertFalse(entries_differ(a, "15:50", {"van": "va", "leaves": "15:50", "entries": b, "from_date": MON0}, computed_van="va", date_str=MON0))
        c = [
            {"child": "k1", "stop": {"id": "st1", "label": "s1"}, "receive": {"kind": "alone"}, "at": None},
            {"child": "k2", "stop": None, "receive": {"kind": "call", "who": {"id": "g1a"}}, "at": "15:50"},
        ]
        self.assertTrue(entries_differ(a, "15:50", {"van": "va", "leaves": "15:50", "entries": c, "from_date": MON0}, computed_van="va", date_str=MON0))

    def test_18d_empty_stop_beside_filled_stop_day_read_200(self) -> None:
        def _check(sk: str, c: _Client) -> None:
            c.press(
                "ride_set",
                {"children": ["z_dup"], "way": "home", "mode": "run", "run": "r1", "scope": "today", "date": MON0},
                was=[{"child": "z_dup", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )
            rm, ents = c.issue_payload(["r1"])
            c.press("list_handed", {"issue": "is_empty", "date": MON0, "runs": rm, "entries": ents, "text": "t"})
            c.at(f"{MON0}T10:05:00+09:00")
            c.press("same_child", {"keep": "k1", "merge": "z_dup", "decided": True})
            d = c.day()
            r1 = next(r for r in d["runs"] if r["run"] == "r1")
            self.assertIn("k1", [e["child"] for e in r1["entries"]], f"[{sk}] {r1['entries']}")

        self._for_both(
            lambda: _with_dup("z_dup", ride_mode="none"),
            f"{MON0}T10:00:00+09:00",
            _check,
        )


if __name__ == "__main__":
    unittest.main()
