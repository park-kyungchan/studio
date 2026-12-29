"""Trial H54: winter period change before she needs it.

Exercises all six period-transition scenarios on the real PostgreSQL 17-backed
StoreService (and compares key scenarios on FakeService). All children,
guardians, phone numbers (010-0000-NNNN), places, and times are invented.
"""

from __future__ import annotations

import copy
import json
import unittest
from typing import Any

from studio import db, first_load
from studio.fake.service import Service as FakeService
from studio.rules import SHUT_ACTIONS, weekday_of
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, seed_test_device_sessions, service_dsn_from_admin, test_device_cookies, truncate_app_data
from tests.pg import Cluster

TERM_ID = "term-2026-w"
WINTER_ID = "winter-2027"
WDS = ("mon", "tue", "wed", "thu", "fri")


def _alpha_code(n: int) -> str:
    """Convert 1..99 to two lowercase letters (no digits allowed in names)."""
    hi, lo = divmod(n - 1, 26)
    return f"{chr(ord('A') + hi)}{chr(ord('a') + lo)}"


def build_invented_academy() -> dict[str, Any]:
    """Invent 73 children, 58 runs, 282 usual rides starting 2026-12-28."""
    persons = [
        {"person": "u01", "label": "Head", "role": "head"},
        {"person": "u02", "label": "Keeper", "role": "keeper"},
    ]
    devices = [
        {"device": "pc", "kind": "pc", "state": "approved", "last_seen": "2026-12-30T09:00:00+09:00"},
        {"device": "phone", "kind": "phone", "state": "approved", "last_seen": "2026-12-30T09:00:00+09:00"},
    ]
    vehicles = [
        {"van": "v1", "number": "00A 1001", "seats": 12},
        {"van": "v2", "number": "00A 1002", "seats": 12},
    ]
    places = [{"place": f"pl{i:02d}", "label": f"Stop{_alpha_code(i)}"} for i in range(1, 11)]

    periods = [
        {
            "period": TERM_ID,
            "title": "Term 2026 Winter",
            "spans": [{"from": "2026-12-28", "to": None}],
            "active": True,
            "copied_from": None,
        }
    ]
    closed_days = [
        {"date": "2027-01-01", "kind": "public_holiday", "state": "closed"},
        {"date": "2027-02-08", "kind": "public_holiday", "state": "closed"},
        {"date": "2027-03-01", "kind": "public_holiday", "state": "closed"},
    ]
    weekday_states = [{"weekday": wd, "in": "usual", "home": "usual"} for wd in WDS]

    # 58 runs total: mon/tue/wed have 12 (6 in, 6 home), thu/fri have 11 (6 in, 5 home).
    runs: list[dict[str, Any]] = []
    runs_by_wd_way: dict[tuple[str, str], list[str]] = {}
    for wd in WDS:
        in_count = 6
        home_count = 6 if wd in ("mon", "tue", "wed") else 5
        idx = 1
        for way, cnt in (("in", in_count), ("home", home_count)):
            runs_by_wd_way[(wd, way)] = []
            for j in range(cnt):
                rid = f"{wd}-r{idx:02d}"
                van = "v1" if j % 2 == 0 else "v2"
                base_h = 13 + (j // 2) if way == "in" else 16 + (j // 2)
                base_m = "00" if j % 2 == 0 else "30"
                end_m = "20" if j % 2 == 0 else "50"
                runs.append(
                    {
                        "period": TERM_ID,
                        "weekday": wd,
                        "run": rid,
                        "van": van,
                        "way": way,
                        "leaves": f"{base_h:02d}:{base_m}",
                        "ends": f"{base_h:02d}:{end_m}",
                        "from": "2026-12-28",
                        "to": None,
                    }
                )
                runs_by_wd_way[(wd, way)].append(rid)
                idx += 1
    assert len(runs) == 58, len(runs)

    children: list[dict[str, Any]] = []
    guardians: list[dict[str, Any]] = []
    child_guardians: list[dict[str, Any]] = []
    enrolments: list[dict[str, Any]] = []
    usual_rides: list[dict[str, Any]] = []

    for i in range(1, 74):
        cid = f"c{i:02d}"
        gid = f"p{i:02d}"
        ac = _alpha_code(i)
        preschool = i in (5, 10, 15, 20, 25)
        children.append(
            {
                "child": cid,
                "label": f"Kid{ac}",
                "tell": None,
                "birth_year": 2021 if preschool else 2018,
                "preschool": preschool,
                "provisional": False,
            }
        )
        guardians.append(
            {
                "person": gid,
                "label": f"Mom{ac}" if i % 2 == 1 else f"Dad{ac}",
                "phone": f"010-0000-{1000 + i:04d}",
            }
        )
        child_guardians.append(
            {
                "child": cid,
                "person": gid,
                "relation": "mother" if i % 2 == 1 else "father",
                "is_contact": True,
                "may_call": True,
            }
        )
        # First 68 children attend 2 days (4 rides), last 5 attend 1 day (2 rides): 68*4 + 5*2 = 282 rides.
        if i <= 68:
            pair_idx = (i - 1) % 5
            wds = [WDS[pair_idx], WDS[(pair_idx + 2) % 5]]
            # Ensure c01, c02, c03, c04, c05 cover the exact days tested in scenarios 1, 3, 4, 6.
            if i == 1:
                wds = ["mon", "thu"]
            elif i == 2:
                wds = ["tue", "fri"]
            elif i == 3:
                wds = ["mon", "wed"]
            elif i == 4:
                wds = ["mon", "fri"]
            elif i == 5:
                wds = ["mon", "fri"]
        else:
            wds = [WDS[(i - 69) % 5]]

        enrolments.append(
            {
                "enrolment": f"en{i:02d}",
                "child": cid,
                "subject": "music" if i % 2 == 1 else "art",
                "joined": "2026-12-28",
                "left": None,
                "leave_reason": None,
                "terms": [
                    {
                        "from": "2026-12-28",
                        "to": None,
                        "times_per_week": len(wds),
                        "weekdays": list(wds),
                    }
                ],
            }
        )
        stop = places[(i - 1) % len(places)]["place"]
        for wd in wds:
            in_runs = runs_by_wd_way[(wd, "in")]
            home_runs = runs_by_wd_way[(wd, "home")]
            in_run = in_runs[(i - 1) % len(in_runs)]
            home_run = home_runs[(i - 1) % len(home_runs)]
            # Include all three modes; keep c01..c05 on van runs for clear tracking.
            if i > 5 and i % 15 == 0:
                in_mode, in_r = "self", None
                home_mode, home_r = "self", None
            elif i > 5 and i % 11 == 0:
                in_mode, in_r = "fetched", None
                home_mode, home_r = "fetched", None
            else:
                in_mode, in_r = "run", in_run
                home_mode, home_r = "run", home_run
            rec = (
                {"kind": "call", "who": {"id": gid, "label": f"Mom{ac}" if i % 2 == 1 else f"Dad{ac}", "relation": "mother" if i % 2 == 1 else "father"}, "source": "table"}
                if home_mode == "run"
                else {"kind": "not_known", "source": "none"}
            )
            usual_rides.append(
                {
                    "period": TERM_ID,
                    "child": cid,
                    "weekday": wd,
                    "way": "in",
                    "mode": in_mode,
                    "run": in_r,
                    "stop": stop if in_mode == "run" else None,
                    "receive": {"kind": "not_known", "source": "none"},
                    "from": "2026-12-28",
                    "to": None,
                    "source": "table",
                }
            )
            usual_rides.append(
                {
                    "period": TERM_ID,
                    "child": cid,
                    "weekday": wd,
                    "way": "home",
                    "mode": home_mode,
                    "run": home_r,
                    "stop": stop if home_mode == "run" else None,
                    "receive": rec,
                    "from": "2026-12-28",
                    "to": None,
                    "source": "table",
                }
            )

    assert len(children) == 73, len(children)
    assert len(usual_rides) == 282, len(usual_rides)
    return {
        "contract": 2,
        "persons": persons,
        "devices": devices,
        "periods": periods,
        "closed_days": closed_days,
        "vehicles": vehicles,
        "places": places,
        "guardians": guardians,
        "children": children,
        "child_guardians": child_guardians,
        "enrolments": enrolments,
        "short_names": [],
        "runs": runs,
        "weekday_states": weekday_states,
        "usual_rides": usual_rides,
    }


def build_winter_rides(academy: dict[str, Any]) -> list[dict[str, Any]]:
    """Build a winter table of the same size (282 rides) with shifted runs."""
    runs_by_wd_way: dict[tuple[str, str], list[str]] = {}
    for r in academy["runs"]:
        runs_by_wd_way.setdefault((r["weekday"], r["way"]), []).append(r["run"])

    out: list[dict[str, Any]] = []
    for ur in academy["usual_rides"]:
        w = copy.deepcopy(ur)
        w["period"] = WINTER_ID
        w["from"] = "2027-01-08"
        w["to"] = None
        if w["mode"] == "run" and w["run"] is not None:
            pool = runs_by_wd_way[(w["weekday"], w["way"])]
            pos = pool.index(w["run"])
            w["run"] = pool[(pos + 1) % len(pool)]
        out.append(w)
    return out


def _press_body(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    saw: dict[str, int] | None = None,
    was: Any = None,
    line: bool = True,
    pressed_at: str = "2026-12-30T10:00:00+09:00",
) -> dict[str, Any]:
    return {
        "press": pid,
        "action": action,
        "input": inp,
        "saw": saw if saw is not None else {"gen": 1, "day": 0},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": pressed_at,
        "clock_off": 0,
    }


def _was_entry(cid: str, mode: str = "none", run: str | None = None, stop: str | None = None, receive: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return [
        {
            "child": cid,
            "mode": mode,
            "run": run,
            "stop": stop,
            "receive": receive if receive is not None else {"kind": "not_known"},
        }
    ]


def _day_summary(day: dict[str, Any], child_id: str | None = None) -> dict[str, Any]:
    entries = sum(len(r["entries"]) for r in day["runs"])
    att: dict[str, int] = {}
    for a in day["attention"]:
        att[a["code"]] = att.get(a["code"], 0) + 1
    out: dict[str, Any] = {
        "date": day["date"],
        "weekday": day["weekday"],
        "period": day["period"],
        "closed": day["closed"],
        "plan": day["plan"],
        "runs": len(day["runs"]),
        "run_entries": entries,
        "children": len(day["children"]),
        "attention": att,
        "version": day["version"],
    }
    if child_id is not None:
        c = next((x for x in day["children"] if x["child"] == child_id), None)
        if c is None:
            out[child_id] = None
        else:
            out[child_id] = {
                "in": {"mode": c["in"]["mode"], "run": c["in"]["run"]},
                "home": {"mode": c["home"]["mode"], "run": c["home"]["run"]},
                "stop": c["stop"],
                "attention": c["attention"],
            }
    return out


class PeriodChangeTrialTest(unittest.TestCase):
    cluster: Cluster
    admin_dsn: str
    service_dsn: str
    academy: dict[str, Any]
    winter_rides: list[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.service_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.academy = build_invented_academy()
        cls.winter_rides = build_winter_rides(cls.academy)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        self.cluster.set_clock("2026-12-30T10:00:00+09:00")
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.svc = StoreService(self.service_dsn, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
        self.fake = FakeService(copy.deepcopy(self.academy), now="2026-12-30T10:00:00+09:00", open_all_actions=True)

    def tearDown(self) -> None:
        self.svc.close()

    def _get(self, path: str, device: str = "pc") -> dict[str, Any]:
        st, body = self.svc.request(device, "GET", path)
        self.assertEqual(st, 200, (path, st, body))
        return body

    def _fake_get(self, path: str, device: str = "pc") -> dict[str, Any]:
        st, body = self.fake.request(device, "GET", path)
        self.assertEqual(st, 200, (path, st, body))
        return body

    def _press(
        self,
        pid: str,
        action: str,
        inp: dict[str, Any],
        *,
        device: str = "pc",
        saw: dict[str, int] | None = None,
        was: Any = None,
        line: bool = True,
        pressed_at: str = "2026-12-30T10:00:00+09:00",
    ) -> dict[str, Any]:
        body = _press_body(pid, action, inp, saw=saw, was=was, line=line, pressed_at=pressed_at)
        st, ans = self.svc.request(device, "POST", "/api/press", body=body)
        self.assertEqual(st, 200, (pid, action, st, ans))
        return ans

    def _fake_press(
        self,
        pid: str,
        action: str,
        inp: dict[str, Any],
        *,
        device: str = "pc",
        saw: dict[str, int] | None = None,
        was: Any = None,
        line: bool = True,
        pressed_at: str = "2026-12-30T10:00:00+09:00",
    ) -> dict[str, Any]:
        body = _press_body(pid, action, inp, saw=saw, was=was, line=line, pressed_at=pressed_at)
        st, ans = self.fake.request(device, "POST", "/api/press", body=body)
        self.assertEqual(st, 200, (pid, action, st, ans))
        return ans

    def _open_winter_clean(self, *, to_date: str | None = "2027-02-21", copy_runs: bool = True) -> None:
        a1 = self._press("pc_close_term", "period_close", {"period": TERM_ID, "to": "2027-01-07"})
        self.assertEqual(a1["result"], "done", a1)
        a2 = self._press(
            "pc_open_winter",
            "period_open",
            {
                "period": WINTER_ID,
                "title": "Winter 2027",
                "from": "2027-01-08",
                "to": to_date,
                "copy_runs_from": TERM_ID if copy_runs else None,
            },
        )
        self.assertEqual(a2["result"], "done", a2)

    def _apply_ride_set_from_date(self, pid: str, ride: dict[str, Any], date_str: str, *, was: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        inp: dict[str, Any] = {
            "children": [ride["child"]],
            "way": ride["way"],
            "mode": ride["mode"],
            "scope": "from_date",
            "date": date_str,
            "weekdays": [ride["weekday"]],
        }
        if ride["mode"] == "run":
            inp["run"] = ride["run"]
            inp["stop"] = ride["stop"]
        else:
            inp["run"] = None
        if ride["way"] == "home":
            rec = ride["receive"]
            if rec["kind"] == "call":
                who = rec["who"]["id"] if isinstance(rec["who"], dict) else rec["who"]
                inp["receive"] = {"kind": "call", "who": who}
            else:
                inp["receive"] = {"kind": rec["kind"]}
        return self._press(pid, "ride_set", inp, was=was if was is not None else _was_entry(ride["child"]))

    def test_1_open_winter_while_term_runs(self) -> None:
        # First check the academy file passes studio.first_load.check_data cleanly.
        chk = first_load.check_data(self.academy)
        print("Q1 check_data:", chk["ok"], chk["counts"]["children"], chk["counts"]["runs"], chk["counts"]["usual_rides"])
        self.assertTrue(chk["ok"], chk["wrong"])

        # Try opening winter WITHOUT closing term first.
        overlap_ans = self._press(
            "q1_open_overlap",
            "period_open",
            {
                "period": WINTER_ID,
                "title": "Winter 2027",
                "from": "2027-01-08",
                "to": "2027-02-21",
                "copy_runs_from": TERM_ID,
            },
        )
        fake_overlap = self._fake_press(
            "q1_open_overlap",
            "period_open",
            {
                "period": WINTER_ID,
                "title": "Winter 2027",
                "from": "2027-01-08",
                "to": "2027-02-21",
                "copy_runs_from": TERM_ID,
            },
        )
        print("Q1 open_without_close PG:", overlap_ans, "Fake:", fake_overlap)
        self.assertEqual(overlap_ans["result"], "refused")
        self.assertEqual(overlap_ans["code"], "period_overlap")
        self.assertEqual(fake_overlap, overlap_ans)

        # Now close term to 2027-01-07 and open winter from 2027-01-08 copying runs only.
        self._open_winter_clean()
        self._fake_press("pc_close_term", "period_close", {"period": TERM_ID, "to": "2027-01-07"})
        self._fake_press(
            "pc_open_winter",
            "period_open",
            {
                "period": WINTER_ID,
                "title": "Winter 2027",
                "from": "2027-01-08",
                "to": "2027-02-21",
                "copy_runs_from": TERM_ID,
            },
        )

        # c01 has mon and thu; c02 has tue and fri.
        for ds in ("2026-12-31", "2027-01-07", "2027-01-08", "2027-01-11"):
            d_pg = self._get(f"/api/day/{ds}")
            d_fake = self._fake_get(f"/api/day/{ds}")
            s_pg = _day_summary(d_pg, child_id="c01")
            s_fake = _day_summary(d_fake, child_id="c01")
            print(f"Q1 day {ds} PG:", json.dumps(s_pg, sort_keys=True))
            if s_pg != s_fake:
                print(f"Q1 day {ds} DIFF fake:", json.dumps(s_fake, sort_keys=True))
            self.assertEqual(s_pg["period"], s_fake["period"])
            self.assertEqual(s_pg["runs"], s_fake["runs"])
            self.assertEqual(s_pg["run_entries"], s_fake["run_entries"])
            self.assertEqual(s_pg["c01"], s_fake["c01"])
            self.assertEqual(s_pg["version"], s_fake["version"])

        # Also check c02 (which attends on Fri) on 2027-01-08.
        d08 = self._get("/api/day/2027-01-08")
        print("Q1 day 2027-01-08 c02:", _day_summary(d08, child_id="c02")["c02"])
        u_fri = self._get(f"/api/usual/{WINTER_ID}/fri")
        print(
            "Q1 usual winter fri:",
            {"state": u_fri["state"], "runs": len(u_fri["runs"]), "rides": len(u_fri["rides"]), "unassigned": len(u_fri["unassigned_children"])},
        )
        u_mon = self._get(f"/api/usual/{WINTER_ID}/mon")
        print(
            "Q1 usual winter mon:",
            {"state": u_mon["state"], "runs": len(u_mon["runs"]), "rides": len(u_mon["rides"]), "unassigned": len(u_mon["unassigned_children"])},
        )
        periods = self._get("/api/periods")
        print("Q1 periods:", json.dumps(periods["periods"], sort_keys=True))

    def test_2_bulk_load_presses_and_first_load(self) -> None:
        # Part A: presses only on opened future period
        self._open_winter_clean(copy_runs=True)

        # Does ride_set schema reject an explicit `period` field?
        bad_body = _press_body(
            "q2_bad_period_field",
            "ride_set",
            {
                "children": ["c02"],
                "way": "in",
                "mode": "run",
                "run": "fri-r02",
                "stop": "pl02",
                "scope": "from_date",
                "date": "2027-01-08",
                "weekdays": ["fri"],
                "period": WINTER_ID,
            },
        )
        st_bad, ans_bad = self.svc.request("pc", "POST", "/api/press", body=bad_body)
        print("Q2 ride_set with explicit period:", st_bad, ans_bad)
        self.assertEqual(st_bad, 400)
        self.assertEqual(ans_bad["code"], "invalid_input")

        # Test run_set (kind=usual) into the future period while clock is 2026-12-30.
        rs_ans = self._press(
            "q2_run_set_winter",
            "run_set",
            {
                "run": "fri-r01",
                "kind": "usual",
                "date": "2027-01-08",
                "van": "v1",
                "way": "in",
                "leaves": "13:10",
                "ends": "13:30",
                "period": WINTER_ID,
                "weekday": "fri",
            },
        )
        print("Q2 run_set usual future winter:", rs_ans)
        self.assertEqual(rs_ans["result"], "done")

        # Load ALL 282 winter rides via ride_set presses while clock is 2026-12-30.
        for idx, wr in enumerate(self.winter_rides, start=1):
            ans = self._apply_ride_set_from_date(f"q2_wr_{idx:03d}", wr, "2027-01-08")
            self.assertEqual(ans["result"], "done", (idx, wr, ans))

        # Test ride_set with a non-existent run ID in winter: refused with not_found, nothing written.
        c73_w = next(r for r in self.winter_rides if r["child"] == "c73" and r["weekday"] == "fri" and r["way"] == "in")
        dangling_ans = self._press(
            "q2_dangling_run",
            "ride_set",
            {
                "children": ["c73"],
                "way": "in",
                "mode": "run",
                "run": "no-such-run",
                "stop": "pl01",
                "scope": "from_date",
                "date": "2027-01-08",
                "weekdays": ["fri"],
            },
            was=_was_entry("c73", c73_w["mode"], c73_w["run"], c73_w["stop"]),
        )
        print("Q2 ride_set from_date dangling run_id:", dangling_ans)
        self.assertEqual(dangling_ans, {"press": "q2_dangling_run", "result": "refused", "code": "not_found"})

        # Compute minimum presses if rides sharing (way, mode, run, stop, receive, weekday) were batched.
        groups: set[tuple[Any, ...]] = set()
        for wr in self.winter_rides:
            rec = wr["receive"]
            rk = (rec["kind"], rec["who"]["id"] if rec["kind"] == "call" else None)
            groups.add((wr["weekday"], wr["way"], wr["mode"], wr.get("run"), wr.get("stop"), rk))
        print(
            "Q2 press_counts:",
            {
                "rides": len(self.winter_rides),
                "distinct_ride_batches": len(groups),
                "runs_if_no_copy": len(self.academy["runs"]),
            },
        )

        # Confirm Mon and Fri of winter while clock is 2026-12-30 (preview first to get digest).
        wc_fri_p = self._press(
            "q2_wc_fri_p",
            "weekday_confirm",
            {"period": WINTER_ID, "weekday": "fri", "ways": ["in", "home"], "first_day": "2027-01-08", "moves": [], "preview": True, "digest": None},
        )
        self.assertEqual(wc_fri_p["result"], "done", wc_fri_p)
        wc_fri = self._press(
            "q2_wc_fri",
            "weekday_confirm",
            {"period": WINTER_ID, "weekday": "fri", "ways": ["in", "home"], "first_day": "2027-01-08", "moves": [], "preview": False, "digest": wc_fri_p["preview"]["digest"]},
        )
        wc_mon_p = self._press(
            "q2_wc_mon_p",
            "weekday_confirm",
            {"period": WINTER_ID, "weekday": "mon", "ways": ["in", "home"], "first_day": "2027-01-11", "moves": [], "preview": True, "digest": None},
        )
        self.assertEqual(wc_mon_p["result"], "done", wc_mon_p)
        wc_mon = self._press(
            "q2_wc_mon",
            "weekday_confirm",
            {"period": WINTER_ID, "weekday": "mon", "ways": ["in", "home"], "first_day": "2027-01-11", "moves": [], "preview": False, "digest": wc_mon_p["preview"]["digest"]},
        )
        print("Q2 weekday_confirm future winter:", {"fri": wc_fri["result"], "mon": wc_mon["result"]})
        self.assertEqual(wc_fri["result"], "done")
        self.assertEqual(wc_mon["result"], "done")

        # Verify term Mon 2027-01-04 is untouched and winter Fri 2027-01-08 / Mon 2027-01-11 got all rides.
        d04 = self._get("/api/day/2027-01-04")
        d08 = self._get("/api/day/2027-01-08")
        d11 = self._get("/api/day/2027-01-11")
        print("Q2 after_bulk_press 2027-01-04:", json.dumps(_day_summary(d04, "c01"), sort_keys=True))
        print("Q2 after_bulk_press 2027-01-08:", json.dumps(_day_summary(d08, "c02"), sort_keys=True))
        print("Q2 after_bulk_press 2027-01-11:", json.dumps(_day_summary(d11, "c01"), sort_keys=True))

        # Check c01's ride actually shifted in winter and stayed the same in term.
        c01_term = next(c for c in d04["children"] if c["child"] == "c01")
        c01_win = next(c for c in d11["children"] if c["child"] == "c01")
        self.assertNotEqual(c01_term["in"]["run"], c01_win["in"]["run"])

        # Part B: studio.first_load load & again
        with db.connect(self.admin_dsn) as conn:
            truncate_app_data(conn)
        r_load = first_load.load_data(self.admin_dsn, self.academy, record_manifest=True, force_draft=False)
        print("Q2 first_load initial:", {"ok": r_load["ok"], "mode": r_load["mode"]})
        self.assertTrue(r_load["ok"])

        with self.assertRaises(first_load.FirstLoadError) as ctx_load2:
            first_load.load_data(self.admin_dsn, self.academy, again=False, record_manifest=True, force_draft=False)
        print("Q2 first_load load_second_time:", ctx_load2.exception.code, ctx_load2.exception.issues[0]["field"])

        # Before any press or read, again=True succeeds.
        r_again_clean = first_load.load_data(self.admin_dsn, self.academy, again=True, record_manifest=True, force_draft=False)
        print("Q2 first_load again_before_activity:", {"ok": r_again_clean["ok"], "mode": r_again_clean["mode"]})
        self.assertTrue(r_again_clean["ok"])

        # Even a single GET /api/day/ (which writes access_record) blocks again=True!
        svc_ro = StoreService(self.service_dsn, device_cookies=seed_test_device_sessions(self.admin_dsn))
        try:
            st_ro, _ = svc_ro.request("pc", "GET", "/api/day/2026-12-30")
            self.assertEqual(st_ro, 200)
        finally:
            svc_ro.close()
        with self.assertRaises(first_load.FirstLoadError) as ctx_after_read:
            first_load.load_data(self.admin_dsn, self.academy, again=True, record_manifest=True, force_draft=False)
        print("Q2 first_load again_after_read_only:", ctx_after_read.exception.code, ctx_after_read.exception.issues)

        # After a press, again=True refuses with press_or_activity_exists (press table).
        with db.connect(self.admin_dsn) as conn:
            truncate_app_data(conn)
        first_load.load_data(self.admin_dsn, self.academy, record_manifest=True, force_draft=False)
        svc_p = StoreService(self.service_dsn, device_cookies=seed_test_device_sessions(self.admin_dsn))
        try:
            ans_p = svc_p.request(
                "pc",
                "POST",
                "/api/press",
                body=_press_body("q2_one_press", "child_absent", {"child": "c01", "date": "2026-12-30"}, was="none"),
            )[1]
            self.assertEqual(ans_p["result"], "done", ans_p)
        finally:
            svc_p.close()
        with self.assertRaises(first_load.FirstLoadError) as ctx_after_press:
            first_load.load_data(self.admin_dsn, self.academy, again=True, record_manifest=True, force_draft=False)
        print("Q2 first_load again_after_press:", ctx_after_press.exception.code, ctx_after_press.exception.issues)

        # A winter-only file fails check_data (missing required sections).
        winter_only = {
            "contract": 2,
            "periods": [{"period": WINTER_ID, "title": "Winter", "spans": [{"from": "2027-01-08", "to": "2027-02-21"}], "active": False, "copied_from": TERM_ID}],
            "runs": [dict(r, period=WINTER_ID, **{"from": "2027-01-08"}) for r in self.academy["runs"]],
            "usual_rides": self.winter_rides,
            "weekday_states": self.academy["weekday_states"],
        }
        chk_wo = first_load.check_data(winter_only)
        print("Q2 winter_only check_data:", chk_wo["ok"], [w["field"] for w in chk_wo["wrong"][:10]])
        self.assertFalse(chk_wo["ok"])

    def test_3_staggered_vacation_starts(self) -> None:
        # Setup: term ends 01-07, winter runs 01-08..02-21 with all winter rides loaded.
        self._open_winter_clean(copy_runs=True)
        for idx, wr in enumerate(self.winter_rides, start=1):
            # Skip c02's winter ride so we can give c02 a delayed start of 2027-01-13.
            if wr["child"] == "c02":
                continue
            self._apply_ride_set_from_date(f"q3_wr_{idx:03d}", wr, "2027-01-08")

        # Child c01 (mon, thu) starts vacation early on 2027-01-05 (Tue).
        # Give c01 a Tuesday ride from 2027-01-05 (which lands in term-2026-w!) and also check
        # overwriting c01's existing Thu ride from 2027-01-05 (inside term-2026-w!).
        orig_c01_thu_in = next(r for r in self.academy["usual_rides"] if r["child"] == "c01" and r["weekday"] == "thu" and r["way"] == "in")
        early_thu_in_run = "thu-r05"
        self.assertNotEqual(orig_c01_thu_in["run"], early_thu_in_run)
        a_early = self._press(
            "q3_c01_early_thu",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": early_thu_in_run,
                "stop": orig_c01_thu_in["stop"],
                "scope": "from_date",
                "date": "2027-01-05",
                "weekdays": ["thu"],
            },
            was=_was_entry("c01", orig_c01_thu_in["mode"], orig_c01_thu_in["run"], orig_c01_thu_in["stop"]),
        )
        print("Q3 c01 early_from_2027-01-05:", a_early["result"], a_early)

        # Also test scope=today on 2027-01-05 for c01 with a run that exists only in winter.
        self._press(
            "q3_winter_only_run",
            "run_set",
            {
                "run": "tue-w99",
                "kind": "usual",
                "date": "2027-01-08",
                "van": "v1",
                "way": "in",
                "leaves": "10:00",
                "ends": "10:20",
                "period": WINTER_ID,
                "weekday": "tue",
            },
        )
        a_today_winter_run = self._press(
            "q3_c01_today_winter_run",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "tue-w99",
                "stop": "pl01",
                "scope": "today",
                "date": "2027-01-05",
            },
            was=_was_entry("c01"),
        )
        print("Q3 c01 scope=today_01-05_with_winter_only_run:", a_today_winter_run)

        # Also try from_date on 2027-01-05 with that winter-only run (does it accept a foreign run?!).
        a_from_winter_run = self._press(
            "q3_c01_from_winter_run",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "tue-w99",
                "stop": "pl01",
                "scope": "from_date",
                "date": "2027-01-05",
                "weekdays": ["tue"],
            },
            was=_was_entry("c01"),
        )
        print("Q3 c01 scope=from_date_01-05_with_winter_only_run:", a_from_winter_run)
        self.assertEqual(a_from_winter_run, {"press": "q3_c01_from_winter_run", "result": "refused", "code": "not_found"})

        # Child c02 (tue, fri) starts vacation late on 2027-01-13 (Wed).
        # Give c02 its winter rides with from_date=2027-01-13.
        for idx, wr in enumerate(self.winter_rides, start=1):
            if wr["child"] != "c02":
                continue
            ans = self._apply_ride_set_from_date(f"q3_c02_late_{idx:03d}", wr, "2027-01-13")
            self.assertEqual(ans["result"], "done", ans)

        # Also show that c02 has NO ride on 2027-01-08 (Fri) and 2027-01-12 (Tue) unless seeded in winter from 01-08!
        for ds in ("2027-01-05", "2027-01-07", "2027-01-08", "2027-01-12", "2027-01-13", "2027-01-15", "2027-01-19"):
            d = self._get(f"/api/day/{ds}")
            s1 = _day_summary(d, "c01")
            s2 = _day_summary(d, "c02")
            print(f"Q3 day {ds} ({d['weekday']}, {d['period']}): c01={s1['c01']} c02={s2['c02']}")

        # Resume term on 2027-02-22 and check whether c01's term Thu ride stayed poisoned by the 01-05 press!
        self._press("q3_again", "period_again", {"period": TERM_ID, "from": "2027-02-22", "to": None})
        d_res_thu = self._get("/api/day/2027-02-25")
        c01_res = _day_summary(d_res_thu, "c01")["c01"]
        print(f"Q3 after_period_again 2027-02-25 (thu): orig_c01_in={orig_c01_thu_in['run']} got={c01_res}")
        self.assertEqual(c01_res["in"]["run"], early_thu_in_run)

    def test_4_resume_term_and_left_child_and_late_kindergarten(self) -> None:
        self._open_winter_clean(copy_runs=True)
        for idx, wr in enumerate(self.winter_rides, start=1):
            self._apply_ride_set_from_date(f"q4_wr_{idx:03d}", wr, "2027-01-08")

        orig_c03_mon_in = next(r for r in self.academy["usual_rides"] if r["child"] == "c03" and r["weekday"] == "mon" and r["way"] == "in")
        # Change c03 "every week" during winter (2027-01-18 Mon).
        winter_c03_mon_in = next(r for r in self.winter_rides if r["child"] == "c03" and r["weekday"] == "mon" and r["way"] == "in")
        a_c03 = self._press(
            "q4_c03_winter_change",
            "ride_set",
            {
                "children": ["c03"],
                "way": "in",
                "mode": "run",
                "run": "mon-r06",
                "stop": "pl09",
                "scope": "from_date",
                "date": "2027-01-18",
                "weekdays": ["mon"],
            },
            was=_was_entry("c03", winter_c03_mon_in["mode"], winter_c03_mon_in["run"], winter_c03_mon_in["stop"]),
        )
        self.assertEqual(a_c03["result"], "done", a_c03)

        # Child c04 leaves on 2027-01-15 (Fri).
        a_c04 = self._press(
            "q4_c04_left",
            "enrolment_end",
            {"enrolment": "en04", "left": "2027-01-15", "reason": "moved"},
        )
        print("Q4 c04 enrolment_end:", a_c04)
        self.assertEqual(a_c04["result"], "done")

        # Kindergarten c05 (mon, fri) finishes winter on 2027-02-26 (Fri) instead of 2027-02-22 (Mon).
        orig_c05_mon_in = next(r for r in self.academy["usual_rides"] if r["child"] == "c05" and r["weekday"] == "mon" and r["way"] == "in")
        winter_c05_mon_in = next(r for r in self.winter_rides if r["child"] == "c05" and r["weekday"] == "mon" and r["way"] == "in")
        self.assertNotEqual(orig_c05_mon_in["run"], winter_c05_mon_in["run"])

        # Resume term on 2027-02-22.
        a_again = self._press("q4_period_again", "period_again", {"period": TERM_ID, "from": "2027-02-22", "to": None})
        print("Q4 period_again:", a_again)
        self.assertEqual(a_again["result"], "done")

        # Record c05 staying on winter ride during Mon 02-22 using from_date=02-22 then reverting on 02-26?
        # (Wait: 02-26 is Fri, so to revert Mon ride after 02-26 we pass date="2027-02-26", weekdays=["mon"].)
        a_c05_ext = self._press(
            "q4_c05_ext",
            "ride_set",
            {
                "children": ["c05"],
                "way": "in",
                "mode": "run",
                "run": winter_c05_mon_in["run"],
                "stop": winter_c05_mon_in["stop"],
                "scope": "from_date",
                "date": "2027-02-22",
                "weekdays": ["mon"],
            },
            was=_was_entry("c05", orig_c05_mon_in["mode"], orig_c05_mon_in["run"], orig_c05_mon_in["stop"]),
        )
        a_c05_back = self._press(
            "q4_c05_back",
            "ride_set",
            {
                "children": ["c05"],
                "way": "in",
                "mode": "run",
                "run": orig_c05_mon_in["run"],
                "stop": orig_c05_mon_in["stop"],
                "scope": "from_date",
                "date": "2027-02-26",
                "weekdays": ["mon"],
            },
            was=_was_entry("c05", winter_c05_mon_in["mode"], winter_c05_mon_in["run"], winter_c05_mon_in["stop"]),
        )
        self.assertEqual(a_c05_ext["result"], "done")
        self.assertEqual(a_c05_back["result"], "done")

        # Check overlap refused on period_again too.
        a_again_ov = self._press("q4_period_again_ov", "period_again", {"period": TERM_ID, "from": "2027-02-20", "to": None})
        print("Q4 period_again_overlap:", a_again_ov)
        self.assertEqual(a_again_ov["code"], "period_overlap")

        # Check c03 (winter change), c04 (left 01-15), c05 (kindergarten) before, during, and after resume.
        for ds in ("2027-01-14", "2027-01-15", "2027-01-18", "2027-02-22", "2027-03-01", "2027-03-08"):
            d = self._get(f"/api/day/{ds}")
            print(
                f"Q4 day {ds} ({d['weekday']}, {d['period']}):",
                {
                    "closed": d["closed"],
                    "c03": _day_summary(d, "c03")["c03"],
                    "c04": _day_summary(d, "c04")["c04"],
                    "c05": _day_summary(d, "c05")["c05"],
                },
            )
        print("Q4 orig_c03_mon_in:", orig_c03_mon_in["run"], "orig_c05_mon_in:", orig_c05_mon_in["run"], "winter_c05_mon_in:", winter_c05_mon_in["run"])

        # Check c04 in GET /api/usual/term-2026-w/mon and /api/enrolments.
        u_term_mon = self._get(f"/api/usual/{TERM_ID}/mon")
        c04_usual_rides = [r for r in u_term_mon["rides"] if r["child"] == "c04"]
        c04_unassigned = [c for c in u_term_mon["unassigned_children"] if c["child"] == "c04"]
        enrs = self._get("/api/enrolments")
        en04 = next(e for e in enrs["enrolments"] if e["enrolment"] == "en04")
        print("Q4 c04 usual_term_mon:", {"rides": c04_usual_rides, "unassigned": c04_unassigned})
        print("Q4 en04:", en04)

        # Verify c03's term ride returned unchanged.
        d22 = self._get("/api/day/2027-02-22")
        self.assertEqual(_day_summary(d22, "c03")["c03"]["in"]["run"], orig_c03_mon_in["run"])
        # Verify c04 is NOT in 2027-02-22.
        self.assertIsNone(_day_summary(d22, "c04")["c04"])
        # Verify c04's term usual rides ended ON left (2027-01-15), not the day before.
        self.assertTrue(c04_usual_rides)
        for ur in c04_usual_rides:
            self.assertEqual(ur["to"], "2027-01-15", ur)
        # Verify c04's last day 2027-01-15: still rides its usual winter rides on PG.
        winter_c04_fri_in = next(r for r in self.winter_rides if r["child"] == "c04" and r["weekday"] == "fri" and r["way"] == "in")
        winter_c04_fri_home = next(r for r in self.winter_rides if r["child"] == "c04" and r["weekday"] == "fri" and r["way"] == "home")
        d15 = self._get("/api/day/2027-01-15")
        c04_d15 = _day_summary(d15, "c04")["c04"]
        print("Q4 c04 on its left_day 2027-01-15:", c04_d15)
        self.assertEqual(c04_d15["in"], {"mode": "run", "run": winter_c04_fri_in["run"]})
        self.assertEqual(c04_d15["home"], {"mode": "run", "run": winter_c04_fri_home["run"]})

        # Check FakeService parity for c04 on 2027-01-15 and 2027-02-22 (with term rides on 01-15 via term resume / direct check).
        self._fake_press("pc_close_term", "period_close", {"period": TERM_ID, "to": "2027-01-07"})
        self._fake_press("pc_open_winter", "period_open", {"period": WINTER_ID, "title": "Winter 2027", "from": "2027-01-08", "to": "2027-02-21", "copy_runs_from": TERM_ID})
        for idx, wr in enumerate(self.winter_rides, start=1):
            if wr["child"] == "c04":
                inp_w: dict[str, Any] = {
                    "children": [wr["child"]],
                    "way": wr["way"],
                    "mode": wr["mode"],
                    "run": wr["run"],
                    "stop": wr["stop"],
                    "scope": "from_date",
                    "date": "2027-01-08",
                    "weekdays": [wr["weekday"]],
                }
                if wr["way"] == "home":
                    rec = wr["receive"]
                    who = rec["who"]["id"] if isinstance(rec["who"], dict) else rec["who"]
                    inp_w["receive"] = {"kind": "call", "who": who}
                self._fake_press(f"q4_f_wr_{idx:03d}", "ride_set", inp_w, was=_was_entry("c04"))
        self._fake_press("q4_c04_left", "enrolment_end", {"enrolment": "en04", "left": "2027-01-15", "reason": "moved"})
        self._fake_press("q4_period_again", "period_again", {"period": TERM_ID, "from": "2027-02-22", "to": None})
        fd15 = self._fake_get("/api/day/2027-01-15")
        fd22 = self._fake_get("/api/day/2027-02-22")
        fake_c04_d15 = _day_summary(fd15, "c04")["c04"]
        fake_c04_d22 = _day_summary(fd22, "c04")["c04"]
        print("Q4 Fake c04 2027-01-15:", fake_c04_d15, "2027-02-22:", fake_c04_d22)
        self.assertEqual(fake_c04_d15["in"], c04_d15["in"])
        self.assertEqual(fake_c04_d15["home"], c04_d15["home"])
        self.assertIsNone(fake_c04_d22)

    def test_5_day_closed_and_public_holiday(self) -> None:
        self._open_winter_clean(copy_runs=True)
        for idx, wr in enumerate(self.winter_rides, start=1):
            self._apply_ride_set_from_date(f"q5_wr_{idx:03d}", wr, "2027-01-08")

        own_day = "2027-01-20"  # Wed inside winter
        hol_day = "2027-02-08"  # Mon public_holiday closed

        d_own_0 = self._get(f"/api/day/{own_day}")
        a_close = self._press("q5_close_own", "day_closed", {"date": own_day, "state": "closed"})
        d_own_1 = self._get(f"/api/day/{own_day}")
        a_undo = self._press("q5_undo_close", "undo", {"press": "q5_close_own"})
        a_open = self._press("q5_open_own", "day_closed", {"date": own_day, "state": "open"})
        d_own_2 = self._get(f"/api/day/{own_day}")

        print("Q5 own before:", _day_summary(d_own_0))
        print("Q5 own close_ans:", a_close)
        print("Q5 own after_close:", _day_summary(d_own_1))
        print("Q5 own undo_attempt:", a_undo)
        print("Q5 own open_ans:", a_open)
        print("Q5 own after_open:", _day_summary(d_own_2))

        # A closing can be undone (H61-rule 14c).
        self.assertEqual(a_close["undo"], True)
        self.assertEqual(a_undo["result"], "done")
        self.assertEqual(d_own_1["closed"], {"date": own_day, "kind": "own", "state": "closed"})
        self.assertEqual(d_own_1["runs"], [])
        self.assertEqual(d_own_2["closed"], {"date": own_day, "kind": "own", "state": "open"})
        self.assertEqual(len(d_own_2["runs"]), len(d_own_0["runs"]))

        d_hol_0 = self._get(f"/api/day/{hol_day}")
        a_hol_open = self._press("q5_hol_open", "day_closed", {"date": hol_day, "state": "open"})
        d_hol_1 = self._get(f"/api/day/{hol_day}")
        a_hol_close = self._press("q5_hol_close", "day_closed", {"date": hol_day, "state": "closed"})
        d_hol_2 = self._get(f"/api/day/{hol_day}")

        print("Q5 hol before:", _day_summary(d_hol_0))
        print("Q5 hol open_ans:", a_hol_open)
        print("Q5 hol after_open:", _day_summary(d_hol_1))
        print("Q5 hol close_ans:", a_hol_close)
        print("Q5 hol after_close:", _day_summary(d_hol_2))

        self.assertEqual(d_hol_0["closed"], {"date": hol_day, "kind": "public_holiday", "state": "closed"})
        self.assertEqual(d_hol_1["closed"], {"date": hol_day, "kind": "public_holiday", "state": "open"})
        self.assertGreater(len(d_hol_1["runs"]), 0)
        self.assertEqual(d_hol_2["closed"], {"date": hol_day, "kind": "public_holiday", "state": "closed"})
        self.assertEqual(d_hol_2["runs"], [])

    def test_6_two_devices_pc_opens_period_phone_offline(self) -> None:
        orig_c01_mon_in = next(r for r in self.academy["usual_rides"] if r["child"] == "c01" and r["weekday"] == "mon" and r["way"] == "in")
        saw_before = self._get("/api/day/2027-01-04", device="phone")
        saw = {"gen": saw_before["gen"], "day": saw_before["version"]}
        was_c01 = _was_entry("c01", orig_c01_mon_in["mode"], orig_c01_mon_in["run"], orig_c01_mon_in["stop"])

        # Sub-case 6a: PC closes term at 2027-01-03 and opens winter starting 2027-01-04
        # (so 2027-01-04 is now in winter-2027!). Phone delivers offline ride_set for 2027-01-04.
        self._press("q6a_pc_close", "period_close", {"period": TERM_ID, "to": "2027-01-03"}, device="pc")
        self._press(
            "q6a_pc_open",
            "period_open",
            {"period": WINTER_ID, "title": "Winter 2027", "from": "2027-01-04", "to": "2027-02-21", "copy_runs_from": TERM_ID},
            device="pc",
        )
        ans_6a = self._press(
            "q6a_phone_offline",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "mon-r05",
                "stop": "pl05",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            device="phone",
            saw=saw,
            was=was_c01,
            line=False,
            pressed_at="2026-12-30T10:01:00+09:00",
        )
        print("Q6a phone_offline_after_pc_moved_01-04_to_winter PG:", json.dumps(ans_6a, sort_keys=True))

        # Check Fake parity for 6a.
        self._fake_press("q6a_pc_close", "period_close", {"period": TERM_ID, "to": "2027-01-03"}, device="pc")
        self._fake_press(
            "q6a_pc_open",
            "period_open",
            {"period": WINTER_ID, "title": "Winter 2027", "from": "2027-01-04", "to": "2027-02-21", "copy_runs_from": TERM_ID},
            device="pc",
        )
        fake_6a = self._fake_press(
            "q6a_phone_offline",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "mon-r05",
                "stop": "pl05",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            device="phone",
            saw=saw,
            was=was_c01,
            line=False,
            pressed_at="2026-12-30T10:01:00+09:00",
        )
        print("Q6a phone_offline_after_pc_moved_01-04_to_winter Fake:", json.dumps(fake_6a, sort_keys=True))

        # Sub-case 6b: reset, PC closes term at 2027-01-07 and opens winter at 2027-01-08
        # (2027-01-04 stays in term). Phone delivers offline ride_set for 2027-01-04.
        load_academy(self.admin_dsn, self.academy, clear=True)
        self._press("q6b_pc_close", "period_close", {"period": TERM_ID, "to": "2027-01-07"}, device="pc")
        self._press(
            "q6b_pc_open",
            "period_open",
            {"period": WINTER_ID, "title": "Winter 2027", "from": "2027-01-08", "to": "2027-02-21", "copy_runs_from": TERM_ID},
            device="pc",
        )
        ans_6b = self._press(
            "q6b_phone_offline",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "mon-r05",
                "stop": "pl05",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            device="phone",
            saw=saw,
            was=was_c01,
            line=False,
            pressed_at="2026-12-30T10:01:00+09:00",
        )
        d_6b_04 = self._get("/api/day/2027-01-04")
        d_6b_11 = self._get("/api/day/2027-01-11")
        print("Q6b phone_offline_01-04_still_in_term:", json.dumps(ans_6b, sort_keys=True))
        print("Q6b 01-04:", _day_summary(d_6b_04, "c01")["c01"], "01-11:", _day_summary(d_6b_11, "c01")["c01"])

        # Sub-case 6c: reset, PC leaves a gap on 2027-01-04 (term ends 01-03, winter starts 01-05).
        # Offline phone delivers ride_set(from_date, 2027-01-04)!
        load_academy(self.admin_dsn, self.academy, clear=True)
        self._press("q6c_pc_close", "period_close", {"period": TERM_ID, "to": "2027-01-03"}, device="pc")
        self._press(
            "q6c_pc_open",
            "period_open",
            {"period": WINTER_ID, "title": "Winter 2027", "from": "2027-01-05", "to": "2027-02-21", "copy_runs_from": TERM_ID},
            device="pc",
        )
        ans_6c = self._press(
            "q6c_phone_offline_gap",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "mon-r05",
                "stop": "pl05",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            device="phone",
            saw=saw,
            was=was_c01,
            line=False,
            pressed_at="2026-12-30T10:01:00+09:00",
        )
        d_6c_04 = self._get("/api/day/2027-01-04")
        print("Q6c phone_offline_in_period_gap:", json.dumps(ans_6c, sort_keys=True))
        print("Q6c 01-04 after:", _day_summary(d_6c_04, "c01"))

        # Check Fake parity for 6c.
        self.fake = FakeService(copy.deepcopy(self.academy), now="2026-12-30T10:00:00+09:00", open_all_actions=True)
        self._fake_press("q6c_pc_close", "period_close", {"period": TERM_ID, "to": "2027-01-03"}, device="pc")
        self._fake_press(
            "q6c_pc_open",
            "period_open",
            {"period": WINTER_ID, "title": "Winter 2027", "from": "2027-01-05", "to": "2027-02-21", "copy_runs_from": TERM_ID},
            device="pc",
        )
        fake_6c = self._fake_press(
            "q6c_phone_offline_gap",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "mon-r05",
                "stop": "pl05",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            device="phone",
            saw=saw,
            was=was_c01,
            line=False,
            pressed_at="2026-12-30T10:01:00+09:00",
        )
        print("Q6c phone_offline_in_period_gap Fake:", json.dumps(fake_6c, sort_keys=True))

        # Sub-case 6d: online phone in a gap -> should refuse not_found.
        ans_6d = self._press(
            "q6d_phone_online_gap",
            "ride_set",
            {
                "children": ["c01"],
                "way": "in",
                "mode": "run",
                "run": "mon-r05",
                "stop": "pl05",
                "scope": "from_date",
                "date": "2027-01-04",
                "weekdays": ["mon"],
            },
            device="phone",
            was=was_c01,
            line=True,
        )
        print("Q6d phone_online_in_period_gap:", json.dumps(ans_6d, sort_keys=True))
        self.assertEqual(ans_6d["code"], "not_found")
        self.assertEqual(ans_6c["result"], "refused")
        self.assertEqual(ans_6c["code"], "not_found")
        self.assertEqual(fake_6c, ans_6c)
        self.assertEqual(_day_summary(d_6c_04)["version"], 0)
        self.assertEqual(ans_6a["result"], "choose")
        self.assertEqual(ans_6a["day"], fake_6a["day"])
        self.assertEqual(ans_6b["result"], "done")


if __name__ == "__main__":
    unittest.main()
