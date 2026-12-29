"""Full-year load and bar tests for the PostgreSQL van store (H30/H31).

Seeds 200 lesson days of 40 presses each (8,000 presses) INCLUDING real
app.issue_entry rows, app.issue_text rows, and app.driver_known rows.
Measures separately: child_absent/back, list_handed, list_given, driver_knows,
ride_set, weekday_confirm (45 children), and GET /api/day lookups:
  - Alone: every action <= 100 ms p95, GET /api/day <= 60 ms p95.
  - With 4 busy CPU processes beside it: every action <= 300 ms p95.
Also verifies:
  - A correction 40 days ago in a 60-day span is read by weekday_confirm (no 28-day cutoff)
    and matches the invented service preview byte for byte.
  - With 45 children and 2 years of days, GET /api/day is not slower than with 1 year
    by more than a tenth.
"""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from studio import db
from studio.fake.service import Service as FakeService
from studio.rules import WEEKDAYS, parse_ts
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"


def _bars_print_only() -> bool:
    return os.environ.get("STUDIO_LOAD_PRINT_ONLY", "") == "1"


def _busy_loop(stop_event: Any) -> None:
    x = 0
    while not stop_event.is_set():
        x = (x + 1) * 3 % 1_000_000_007


def _percentile(samples_ms: list[float], p: float) -> float:
    ordered = sorted(samples_ms)
    idx = max(0, math.ceil(len(ordered) * p) - 1)
    return ordered[idx]


def _lesson_days(start: date, count: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        ds = cur.isoformat()
        if cur.weekday() < 5 and not ("2027-01-18" <= ds <= "2027-01-29") and ds not in ("2027-03-01", "2027-05-05"):
            out.append(ds)
        cur += timedelta(days=1)
    return out


class StoreLoadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        load_academy(cls.admin_dsn, cls.academy, clear=True)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.days = _lesson_days(date(2027, 2, 1), 200)
        cls._year_loaded = False

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def _preload_days(self, days: list[str], *, start_index: int = 0) -> None:
        """Seed len(days) lesson days × 40 presses each with real issue_entry rows."""
        child_by_wd: dict[str, list[str]] = {}
        run_by_wd: dict[str, list[dict[str, Any]]] = {}
        entries_by_run: dict[str, list[dict[str, Any]]] = {}

        for r in self.academy["runs"]:
            if r["period"] == "term-2027-1":
                run_by_wd.setdefault(r["weekday"], []).append(r)
        for ur in self.academy["usual_rides"]:
            if ur["period"] == "term-2027-1":
                lst = child_by_wd.setdefault(ur["weekday"], [])
                if ur["child"] not in lst:
                    lst.append(ur["child"])
                if ur.get("mode") == "run" and ur.get("run"):
                    rec = ur["receive"]
                    rec_kind = rec["kind"]
                    rec_who = None
                    if rec_kind == "call":
                        w = rec["who"]
                        rec_who = w["id"] if isinstance(w, dict) else w
                    entries_by_run.setdefault(ur["run"], []).append(
                        {
                            "run": ur["run"],
                            "child": ur["child"],
                            "stop": ur.get("stop"),
                            "rec_kind": rec_kind,
                            "rec_who": rec_who,
                            "at": ur.get("at"),
                        }
                    )

        with db.connect(self.admin_dsn) as conn:
            with conn.tx():
                for offset, ds in enumerate(days):
                    di = start_index + offset
                    wd = WEEKDAYS[date.fromisoformat(ds).weekday()]
                    children = child_by_wd.get(wd, ["c01"])
                    runs = run_by_wd.get(wd, [])
                    for pi in range(40):
                        pid = f"hist_{di:03d}_{pi:02d}"
                        minute = 10 + (pi % 45)
                        ts = f"{ds}T13:{minute:02d}:00+09:00"
                        if pi < 30:
                            cid = children[pi % len(children)]
                            act = "child_absent" if (pi % 2 == 0) else "child_back"
                            val = "absent" if act == "child_absent" else "back"
                            inp = {"child": cid, "date": ds, "who_said": "mother"}
                            conn.execute(
                                "INSERT INTO app.press(id, action, person_id, device_id, input_ids, was_val, pressed_at, clock_off, effective_at, received_at, came_late, result, answer, meta) "
                                "VALUES ($1, $2, 'u01', 'phone', $3::jsonb, $4::jsonb, $5::timestamptz, 0, $5::timestamptz, $5::timestamptz, false, 'done', $6::jsonb, $7::jsonb)",
                                [
                                    pid,
                                    act,
                                    inp,
                                    json.dumps("none" if act == "child_absent" else "absent"),
                                    ts,
                                    {"press": pid, "result": "done", "scope": "today", "day": pi + 1, "runs": [], "undo": True},
                                    {"date": ds, "child": cid, "aspect": "presence"},
                                ],
                            )
                            conn.execute(
                                "INSERT INTO app.day_change(press_id, day, child_id, aspect, value_json, who_said, effective_at, received_at) "
                                "VALUES ($1, $2::date, $3, 'presence', $4::jsonb, 'mother', $5::timestamptz, $5::timestamptz)",
                                [pid, ds, cid, json.dumps(val), ts],
                            )
                        else:
                            r = runs[pi % len(runs)]
                            iid = f"hiss_{di:03d}_{pi:02d}"
                            r_meta = [{"run": r["run"], "van": r["van"], "leaves": r["leaves"]}]
                            r_entries = entries_by_run.get(r["run"], [])
                            conn.execute(
                                "INSERT INTO app.press(id, action, person_id, device_id, input_ids, was_val, pressed_at, clock_off, effective_at, received_at, came_late, result, answer, meta) "
                                "VALUES ($1, 'list_handed', 'u01', 'phone', $2::jsonb, NULL, $3::timestamptz, 0, $3::timestamptz, $3::timestamptz, false, 'done', $4::jsonb, $5::jsonb)",
                                [
                                    pid,
                                    {"issue": iid, "date": ds, "runs": r_meta, "entries": []},
                                    ts,
                                    {"press": pid, "result": "done", "scope": "today", "day": pi + 1, "runs": [], "undo": False},
                                    {"date": ds},
                                ],
                            )
                            conn.execute(
                                "INSERT INTO app.list_issue(id, day, runs_json, handed_at, given_at, by_person_id, out_json, in_json, usual_runs_json, press_id, received_at) "
                                "VALUES ($1, $2::date, $3::jsonb, $4::timestamptz, $4::timestamptz, 'u01', '[]'::jsonb, '[]'::jsonb, $5::jsonb, $6, $4::timestamptz)",
                                [
                                    iid,
                                    ds,
                                    r_meta,
                                    ts,
                                    {r["run"]: {"run": r["run"], "van": r["van"], "leaves": r["leaves"], "entries": []}},
                                    pid,
                                ],
                            )
                            for ent in r_entries:
                                conn.execute(
                                    "INSERT INTO app.issue_entry(issue_id, run_id, child_id, stop_id, receive_kind, receive_person_id, entry_at) "
                                    "VALUES ($1, $2, $3, $4, $5, $6, $7)",
                                    [iid, ent["run"], ent["child"], ent["stop"], ent["rec_kind"], ent["rec_who"], ent["at"]],
                                )
                            conn.execute(
                                "INSERT INTO app.issue_text(issue_id, body) VALUES ($1, $2)",
                                [iid, f"{r['leaves']} 목록"],
                            )
                            if pi % 2 == 0:
                                conn.execute(
                                    "INSERT INTO app.driver_known(issue_id, run_id, vehicle_id, how, effective_at, received_at, press_id) "
                                    "VALUES ($1, $2, $3, 'he_answered', $4::timestamptz, $4::timestamptz, $5)",
                                    [iid, r["run"], r["van"], ts, pid],
                                )
                    conn.execute(
                        "INSERT INTO app.day_version(day, version) VALUES ($1::date, 40) "
                        "ON CONFLICT (day) DO UPDATE SET version = EXCLUDED.version",
                        [ds],
                    )
                # Include changes of period inside the seeded year(s) so load tests exercise cross-period look-backs.
                if start_index == 0:
                    conn.execute(
                        "UPDATE app.period_span SET to_day = '2027-07-18'::date "
                        "WHERE period_id = 'term-2027-1' AND to_day IS NULL"
                    )
                    conn.execute(
                        "INSERT INTO app.period(id, title, active, copied_from) "
                        "VALUES ('vac-2027-summer', 'Summer Vacation', true, 'term-2027-1') "
                        "ON CONFLICT (id) DO NOTHING"
                    )
                    conn.execute(
                        "INSERT INTO app.period_span(period_id, from_day, to_day) "
                        "VALUES ('vac-2027-summer', '2027-07-19'::date, '2027-08-01'::date)"
                    )
                    conn.execute(
                        "INSERT INTO app.period_span(period_id, from_day, to_day) "
                        "VALUES ('term-2027-1', '2027-08-02'::date, NULL)"
                    )
                else:
                    conn.execute(
                        "UPDATE app.period_span SET to_day = '2028-01-16'::date "
                        "WHERE period_id = 'term-2027-1' AND to_day IS NULL"
                    )
                    conn.execute(
                        "INSERT INTO app.period(id, title, active, copied_from) "
                        "VALUES ('vac-2028-winter', 'Winter Vacation', true, 'term-2027-1') "
                        "ON CONFLICT (id) DO NOTHING"
                    )
                    conn.execute(
                        "INSERT INTO app.period_span(period_id, from_day, to_day) "
                        "VALUES ('vac-2028-winter', '2028-01-17'::date, '2028-01-30'::date)"
                    )
                    conn.execute(
                        "INSERT INTO app.period_span(period_id, from_day, to_day) "
                        "VALUES ('term-2027-1', '2028-01-31'::date, NULL)"
                    )
            conn.execute("VACUUM ANALYZE")

    def _preload_year(self) -> None:
        if not self.__class__._year_loaded:
            self._preload_days(self.days, start_index=0)
            self.__class__._year_loaded = True

    def _measure_suite(
        self,
        svc: StoreService,
        *,
        tag: str,
        target_day: str,
        wd_children: list[str],
        sample_run: dict[str, Any],
        sample_child: str,
        run_entries_in: list[dict[str, Any]],
        day0: dict[str, Any],
    ) -> dict[str, list[float]]:
        fri_day = "2027-02-12"
        timings: dict[str, list[float]] = {
            "presence": [],
            "ride_set": [],
            "list_handed": [],
            "list_given": [],
            "driver_knows": [],
            "weekday_confirm": [],
            "look": [],
        }

        # Warm DB + Python caches minimally (one read)
        svc.request("phone", "GET", f"/api/day/{target_day}")

        # 1. presence (100 presses)
        for i in range(100):
            cid = wd_children[i % len(wd_children)]
            act = "child_absent" if (i // len(wd_children)) % 2 == 0 else "child_back"
            ts = f"{target_day}T16:00:{i % 60:02d}+09:00"
            body = {
                "press": f"{tag}_bp_{i:03d}",
                "action": act,
                "input": {"child": cid, "date": target_day, "who_said": "mother"},
                "saw": {"gen": 1, "day": 40},
                "was": "none" if act == "child_absent" else "absent",
                "proposal": None,
                "line": True,
                "pressed_at": ts,
                "clock_off": 0,
            }
            t0 = time.perf_counter()
            st, ans = svc.request("phone", "POST", "/api/press", body)
            timings["presence"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(st, 200)
            self.assertIn(ans["result"], ("done", "choose"))

        # 2. ride_set (40 presses)
        sc_obj = next(c for c in day0["children"] if c["child"] == sample_child)
        sc_rec = sc_obj["receive"]
        sc_rec_in = (
            {"kind": "call", "who": sc_rec["who"]["id"]}
            if sc_rec["kind"] == "call"
            else {"kind": sc_rec["kind"]}
        )
        sc_was = [
            {
                "child": sample_child,
                "mode": sc_obj["home"]["mode"],
                "run": sc_obj["home"]["run"],
                "stop": sc_obj["stop"]["id"] if sc_obj["stop"] else None,
                "receive": sc_rec_in,
            }
        ]
        for i in range(40):
            mode = "self" if i % 2 == 0 else "fetched"
            body = {
                "press": f"{tag}_brs_{i:03d}",
                "action": "ride_set",
                "input": {
                    "children": [sample_child],
                    "way": "home",
                    "mode": mode,
                    "scope": "today",
                    "date": target_day,
                },
                "saw": {"gen": 1, "day": 40},
                "was": sc_was,
                "proposal": None,
                "line": True,
                "pressed_at": f"{target_day}T16:01:{i % 60:02d}+09:00",
                "clock_off": 0,
            }
            t0 = time.perf_counter()
            st, ans = svc.request("phone", "POST", "/api/press", body)
            timings["ride_set"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(st, 200)
            self.assertIn(ans["result"], ("done", "choose"))

        # 3. list_handed -> list_given -> driver_knows (25 cycles each, measured separately)
        for i in range(25):
            iid = f"{tag}_biss_{i:03d}"
            bh = {
                "press": f"{tag}_blh_{i:03d}",
                "action": "list_handed",
                "input": {
                    "issue": iid,
                    "date": target_day,
                    "runs": [{"run": sample_run["run"], "van": sample_run["van"], "leaves": sample_run["leaves"]}],
                    "entries": run_entries_in,
                    "text": f"목록 {i}",
                },
                "saw": {"gen": 1, "day": 40},
                "was": None,
                "proposal": None,
                "line": False,
                "pressed_at": f"{target_day}T16:02:{i % 60:02d}+09:00",
                "clock_off": 0,
            }
            t0 = time.perf_counter()
            st, ans = svc.request("phone", "POST", "/api/press", bh)
            timings["list_handed"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual((st, ans["result"]), (200, "done"))

            bg = {
                "press": f"{tag}_blg_{i:03d}",
                "action": "list_given",
                "input": {"issues": [iid]},
                "saw": {"gen": 1, "day": 40},
                "was": None,
                "proposal": None,
                "line": True,
                "pressed_at": f"{target_day}T16:03:{i % 60:02d}+09:00",
                "clock_off": 0,
            }
            t0 = time.perf_counter()
            st, ans = svc.request("phone", "POST", "/api/press", bg)
            timings["list_given"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual((st, ans["result"]), (200, "done"))

            bk = {
                "press": f"{tag}_bdk_{i:03d}",
                "action": "driver_knows",
                "input": {"issue": iid, "run": sample_run["run"], "how": "he_answered"},
                "saw": {"gen": 1, "day": 40},
                "was": None,
                "proposal": None,
                "line": True,
                "pressed_at": f"{target_day}T16:04:{i % 60:02d}+09:00",
                "clock_off": 0,
            }
            t0 = time.perf_counter()
            st, ans = svc.request("phone", "POST", "/api/press", bk)
            timings["driver_knows"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual((st, ans["result"]), (200, "done"))

        # 4. weekday_confirm (45 children, 10 runs of preview+confirm on fri)
        for i in range(10):
            _, pv = svc.request(
                "phone",
                "POST",
                "/api/press",
                {
                    "press": f"{tag}_bwcp_{i:03d}",
                    "action": "weekday_confirm",
                    "input": {
                        "period": "term-2027-1",
                        "weekday": "fri",
                        "ways": ["in", "home"],
                        "first_day": fri_day,
                        "moves": [],
                        "preview": True,
                        "digest": None,
                    },
                    "saw": {"gen": 1, "day": 0},
                    "was": None,
                    "proposal": None,
                    "line": True,
                    "pressed_at": f"{target_day}T16:05:{i:02d}+09:00",
                    "clock_off": 0,
                },
            )
            digest = pv["preview"]["digest"]
            t0 = time.perf_counter()
            st, ans = svc.request(
                "phone",
                "POST",
                "/api/press",
                {
                    "press": f"{tag}_bwcc_{i:03d}",
                    "action": "weekday_confirm",
                    "input": {
                        "period": "term-2027-1",
                        "weekday": "fri",
                        "ways": ["in", "home"],
                        "first_day": fri_day,
                        "moves": [],
                        "preview": False,
                        "digest": digest,
                    },
                    "saw": {"gen": 1, "day": 0},
                    "was": None,
                    "proposal": None,
                    "line": True,
                    "pressed_at": f"{target_day}T16:06:{i:02d}+09:00",
                    "clock_off": 0,
                },
            )
            timings["weekday_confirm"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(st, 200)
            self.assertIn(ans["result"], ("done", "stale"))

        # 5. GET /api/day (100 looks)
        for _ in range(100):
            t0 = time.perf_counter()
            st, _ = svc.request("phone", "GET", f"/api/day/{target_day}")
            timings["look"].append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(st, 200)

        return timings

    def test_01_full_year_alone_and_four_busy(self) -> None:
        self._preload_year()
        with db.connect(self.admin_dsn) as conn:
            total_presses = conn.one("SELECT count(*) FROM app.press")[0]
            total_entries = conn.one("SELECT count(*) FROM app.issue_entry")[0]
        self.assertGreaterEqual(total_presses, 8000)
        self.assertGreater(total_entries, 4000)

        target_day = self.days[-1]
        wd = WEEKDAYS[date.fromisoformat(target_day).weekday()]
        wd_children = sorted(
            {ur["child"] for ur in self.academy["usual_rides"] if ur["period"] == "term-2027-1" and ur["weekday"] == wd}
        )
        wd_runs = [r for r in self.academy["runs"] if r["period"] == "term-2027-1" and r["weekday"] == wd]
        sample_run = wd_runs[0]
        sample_child = wd_children[0]

        self.cluster.set_clock(f"{target_day}T16:00:00+09:00")
        svc = StoreService(self.svc_dsn, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            st, day0 = svc.request("phone", "GET", f"/api/day/{target_day}")
            self.assertEqual(st, 200)
            sample_run_day = next(r for r in day0["runs"] if r["run"] == sample_run["run"])
            run_entries_in = [
                {
                    "child": e["child"],
                    "run": sample_run["run"],
                    "stop": e["stop"]["id"] if e["stop"] else None,
                    "receive": (
                        {"kind": "call", "who": e["receive"]["who"]["id"]}
                        if e["receive"]["kind"] == "call"
                        else {"kind": e["receive"]["kind"]}
                    ),
                }
                for e in sample_run_day["entries"]
            ]

            alone = self._measure_suite(
                svc,
                tag="a",
                target_day=target_day,
                wd_children=wd_children,
                sample_run=sample_run,
                sample_child=sample_child,
                run_entries_in=run_entries_in,
                day0=day0,
            )
            print_only = _bars_print_only()
            mode = "print-only" if print_only else "judged"
            print(f"\nLOAD_RESULTS_H31_ALONE ({mode}) seeded_presses={total_presses} seeded_issue_entries={total_entries}")
            for name, samples in alone.items():
                p95 = _percentile(samples, 0.95)
                mx = max(samples)
                bar = 60.0 if name == "look" else 100.0
                flag = " OVER_BAR" if p95 > bar else ""
                print(f"  {name:16s} n={len(samples):3d} p95_ms={p95:6.2f} max_ms={mx:6.2f} (bar <= {bar:.0f}){flag}")
                if not print_only:
                    self.assertLessEqual(p95, bar, f"alone {name} p95 {p95:.2f} ms > {bar:.0f} ms")

            stop_event = multiprocessing.Event()
            workers = [multiprocessing.Process(target=_busy_loop, args=(stop_event,)) for _ in range(4)]
            for w in workers:
                w.start()
            try:
                time.sleep(0.2)
                busy = self._measure_suite(
                    svc,
                    tag="b",
                    target_day=target_day,
                    wd_children=wd_children,
                    sample_run=sample_run,
                    sample_child=sample_child,
                    run_entries_in=run_entries_in,
                    day0=day0,
                )
            finally:
                stop_event.set()
                for w in workers:
                    w.join(timeout=5)
                    if w.is_alive():
                        w.terminate()

            print(f"\nLOAD_RESULTS_H31_FOUR_BUSY ({mode})")
            for name, samples in busy.items():
                p95 = _percentile(samples, 0.95)
                mx = max(samples)
                flag = " OVER_BAR" if p95 > 300.0 else ""
                print(f"  {name:16s} n={len(samples):3d} p95_ms={p95:6.2f} max_ms={mx:6.2f} (bar <= 300){flag}")
                if not print_only:
                    self.assertLessEqual(p95, 300.0, f"four_busy {name} p95 {p95:.2f} ms > 300 ms")
        finally:
            svc.close()

    def test_02_two_years_get_day_within_one_tenth_of_one_year(self) -> None:
        self._preload_year()
        # Use a pristine lesson day (not the day test_01 piled ~300 extra presses onto)
        # so both 1-year and 2-year days have the exact same 40 presses on the measured day.
        target_wd = WEEKDAYS[date.fromisoformat(self.days[-1]).weekday()]
        day_1y = next(
            d for d in reversed(self.days[:-1]) if WEEKDAYS[date.fromisoformat(d).weekday()] == target_wd
        )
        self.cluster.set_clock(f"{day_1y}T16:00:00+09:00")
        svc = StoreService(self.svc_dsn, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            # Warm + measure 1-year GET /api/day
            for _ in range(10):
                st, _ = svc.request("phone", "GET", f"/api/day/{day_1y}")
                self.assertEqual(st, 200)
            samples_1y: list[float] = []
            for _ in range(100):
                t0 = time.perf_counter()
                st, _ = svc.request("phone", "GET", f"/api/day/{day_1y}")
                samples_1y.append((time.perf_counter() - t0) * 1000.0)
                self.assertEqual(st, 200)
            p95_1y = _percentile(samples_1y, 0.95)

            # Seed second year (200 more lesson days -> 400 total)
            start_2y = date.fromisoformat(self.days[-1]) + timedelta(days=1)
            days_2 = _lesson_days(start_2y, 200)
            self._preload_days(days_2, start_index=200)
            day_2y = next(
                d for d in reversed(days_2) if WEEKDAYS[date.fromisoformat(d).weekday()] == target_wd
            )
            self.cluster.set_clock(f"{day_2y}T16:00:00+09:00")

            for _ in range(10):
                st, _ = svc.request("phone", "GET", f"/api/day/{day_2y}")
                self.assertEqual(st, 200)
            samples_2y: list[float] = []
            for _ in range(100):
                t0 = time.perf_counter()
                st, _ = svc.request("phone", "GET", f"/api/day/{day_2y}")
                samples_2y.append((time.perf_counter() - t0) * 1000.0)
                self.assertEqual(st, 200)
            p95_2y = _percentile(samples_2y, 0.95)

            print_only = _bars_print_only()
            mode = "print-only" if print_only else "judged"
            flag = " OVER_BAR" if p95_2y > p95_1y * 1.10 else ""
            print(
                f"\nLOAD_RESULTS_H31_2Y_VS_1Y ({mode}) day_1y={day_1y} day_2y={day_2y} "
                f"1y_p95_ms={p95_1y:.2f} 2y_p95_ms={p95_2y:.2f} "
                f"ratio={p95_2y / p95_1y:.3f} (bar <= 1.100){flag}"
            )
            if not print_only:
                self.assertLessEqual(
                    p95_2y,
                    p95_1y * 1.10,
                    f"2-year GET /api/day p95 {p95_2y:.2f} ms > 1.10 × 1-year {p95_1y:.2f} ms",
                )
        finally:
            svc.close()

    def test_03_weekday_confirm_lookback_40_days_in_60_day_span(self) -> None:
        c = Cluster()
        admin_dsn = c.start()
        try:
            apply_migration(admin_dsn)
            academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
            load_academy(admin_dsn, academy, clear=True)
            svc_dsn = service_dsn_from_admin(admin_dsn)

            # Create a 60-day span starting 2027-03-01 (no overlap with term-2027-1 if we close/recreate a dedicated period)
            with db.connect(admin_dsn) as conn:
                with conn.tx():
                    conn.execute("UPDATE app.period_span SET to_day = '2027-02-28'::date WHERE period_id = 'term-2027-1' AND to_day IS NULL")
                    conn.execute("INSERT INTO app.period(id, title, active) VALUES ('span60', '60-day span', true)")
                    conn.execute("INSERT INTO app.period_span(period_id, from_day, to_day) VALUES ('span60', '2027-03-01'::date, '2027-04-29'::date)")

            # Correction 40 days ago (Friday 2027-03-05 -> 42 days before Friday 2027-04-16)
            corr_day = "2027-03-05"
            confirm_day = "2027-04-16"
            fake_academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
            for p in fake_academy["periods"]:
                if p["period"] == "term-2027-1":
                    for sp in p["spans"]:
                        if sp["to"] is None:
                            sp["to"] = "2027-02-28"
            fake_academy["periods"].append(
                {
                    "period": "span60",
                    "title": "60-day span",
                    "active": True,
                    "copied_from": None,
                    "spans": [{"from": "2027-03-01", "to": "2027-04-29"}],
                }
            )
            fake = FakeService(fake_academy, f"{corr_day}T15:00:00+09:00")
            c.set_clock(f"{corr_day}T15:00:00+09:00")
            svc = StoreService(svc_dsn, device_cookies=test_device_cookies(admin_dsn))
            try:
                corr_press = {
                    "press": "old_corr_40d",
                    "action": "child_absent",
                    "input": {"child": "c01", "date": corr_day, "who_said": "mother"},
                    "saw": {"gen": 1, "day": 0},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": f"{corr_day}T15:00:00+09:00",
                    "clock_off": 0,
                }
                self.assertEqual(fake.request("phone", "POST", "/api/press", corr_press)[0], 200)
                st, _ = svc.request("phone", "POST", "/api/press", corr_press)
                self.assertEqual(st, 200)

                # Advance 42 days (still inside the 60-day span, well beyond old 28-day cutoff)
                c.set_clock(f"{confirm_day}T15:00:00+09:00")
                fake._now = parse_ts(f"{confirm_day}T15:00:00+09:00")
                wc_press = {
                    "press": "wc_span60_pv",
                    "action": "weekday_confirm",
                    "input": {
                        "period": "span60",
                        "weekday": "fri",
                        "ways": ["in", "home"],
                        "first_day": confirm_day,
                        "moves": [],
                        "preview": True,
                        "digest": None,
                    },
                    "saw": {"gen": 1, "day": 0},
                    "was": None,
                    "proposal": None,
                    "line": True,
                    "pressed_at": f"{confirm_day}T15:00:00+09:00",
                    "clock_off": 0,
                }

                # Confirm api.begin reads from 2027-03-01 (beginning of the present span)
                # and includes the correction from 2027-03-05 (42 days earlier).
                with db.connect(svc_dsn) as sconn:
                    begin_res = sconn.one(
                        "SELECT api.begin($1::jsonb, $2::jsonb)",
                        [
                            {"device": "phone", "cookie_hash": test_device_cookies(admin_dsn)["phone"]},
                            dict(wc_press, press="wc_span60_check"),
                        ],
                    )[0]
                self.assertEqual(begin_res["extra"]["span_from"], "2027-03-01")
                seen_presses = {ch["press"] for ch in begin_res["extra"]["all_day_changes"]}
                self.assertIn("old_corr_40d", seen_presses)

                fst, fans = fake.request("phone", "POST", "/api/press", wc_press)
                sst, sans = svc.request("phone", "POST", "/api/press", wc_press)
                self.assertEqual((fst, sst), (200, 200))
                self.assertEqual(
                    json.dumps(sans["preview"], sort_keys=True, ensure_ascii=False),
                    json.dumps(fans["preview"], sort_keys=True, ensure_ascii=False),
                )
            finally:
                svc.close()
        finally:
            c.stop()


if __name__ == "__main__":
    unittest.main()
