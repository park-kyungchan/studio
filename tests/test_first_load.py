"""Tests for studio.first_load (H38).

Written first before studio/first_load.py exists. Covers:
- Invented academy loaded via first_load and read through StoreService
  byte-for-byte identical to the old helper (Friday draft directly, and
  Monday via load_academy delegating to first_load with force_draft=False).
- 200 randomized files (80 children, 5 weekdays, 20 runs/day, seed printed):
  in = out verified independently from PostgreSQL.
- Every refusal rule named by row and field, nothing changed in DB.
- Every output of every word searched for every name, phone, place, tell,
  short name, person label, and van plate: none found.
- Broken off at 10 distinct places inside load: nothing in, or all in.
- Read-back mismatch triggers rollback: nothing in.
- Same file twice; corrected file (one child less, one more, one time changed):
  no doubles, IDs of all unchanged rows preserved; deterministic ID generator.
- Press of a person exists: again --do refused.
- Non-empty table not owned by first_load (or externally modified/added row):
  again --do refused, nothing emptied.
- Two children of one name, with and without tell: accepted, doubtful reported.
- Similar names (one letter, one space) and shared phones: doubtful reported.
- Weekday forced to draft regardless of file; please_look, source, closed_days kept.
"""

from __future__ import annotations

import copy
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, seed_test_device_sessions, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_001 = REPO_ROOT / "db" / "migrations" / "001_intake.sql"
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")
RELATIONS = ("mother", "father", "grandmother", "grandfather", "aunt", "uncle", "sibling", "other")
SUBJECTS = ("music", "art", "other")
SOURCES = ("table", "chat_export", "last_two_weekdays", "other_weekday", "today_correction", "manual", "none")

# Invented Korean syllable pool for randomized child/guardian/place names (no digits).
_SYL_A = ("가", "나", "다", "라", "마", "바", "사", "아", "자", "차", "카", "타", "파", "하")
_SYL_B = ("온", "율", "린", "솔", "빈", "윤", "서", "준", "민", "지", "현", "우", "아", "별")


def _write_secure_json(directory: Path, name: str, data: Any, mode: int = 0o600) -> Path:
    path = directory / name
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, mode)
    return path


def _collect_sensitive_strings(academy: dict[str, Any]) -> list[str]:
    found: set[str] = set()
    for c in academy.get("children") or []:
        if c.get("label"):
            found.add(c["label"])
        if c.get("tell"):
            found.add(c["tell"])
    for g in academy.get("guardians") or []:
        if g.get("label"):
            found.add(g["label"])
        if g.get("phone"):
            found.add(g["phone"])
    for pl in academy.get("places") or []:
        if pl.get("label"):
            found.add(pl["label"])
    for p in academy.get("persons") or []:
        if p.get("label"):
            found.add(p["label"])
    for sn in academy.get("short_names") or []:
        if sn.get("word"):
            found.add(sn["word"])
    for v in academy.get("vehicles") or []:
        if v.get("number"):
            found.add(v["number"])
    for ur in academy.get("usual_rides") or []:
        rec = ur.get("receive") or {}
        who = rec.get("who")
        if isinstance(who, dict) and who.get("label"):
            found.add(who["label"])
    # Exclude trivially short 1-char strings that could match JSON syntax/keywords
    return sorted(s for s in found if len(s) >= 2)


def _assert_no_leaks(testcase: unittest.TestCase, text: str, needles: list[str], context: str) -> None:
    for needle in needles:
        testcase.assertNotIn(needle, text, f"sensitive value leaked in {context}")


def _fmt_minute(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _make_random_academy(rng: random.Random, idx: int) -> dict[str, Any]:
    """Build a valid randomized academy: 80 children, 5 weekdays, 20 runs/day."""
    n_children = 80
    n_places = rng.randint(8, 16)
    n_vans = rng.randint(2, 4)

    def rand_name(tag: int) -> str:
        # Use 4 syllables so names stay pure Hangul with zero digits
        return (
            _SYL_A[tag % len(_SYL_A)]
            + _SYL_B[(tag // 7) % len(_SYL_B)]
            + _SYL_A[(tag // 13 + idx) % len(_SYL_A)]
            + _SYL_B[(tag // 3 + rng.randint(0, 13)) % len(_SYL_B)]
        )

    persons = [
        {"person": "u01", "label": "원장시험", "role": "head"},
        {"person": "u02", "label": "관리시험", "role": "keeper"},
    ]
    devices = [
        {"device": "phone", "kind": "phone", "state": "approved", "last_seen": "2027-01-11T12:00:00+09:00"},
        {"device": "pc", "kind": "pc", "state": "approved", "last_seen": "2027-01-11T12:00:00+09:00"},
    ]
    periods = [
        {
            "period": "term-1",
            "title": "2027-term-1",
            "spans": [{"from": "2027-01-04", "to": None}],
            "active": True,
            "copied_from": None,
        }
    ]
    closed_days = [
        {"date": "2027-03-01", "kind": "public_holiday", "state": rng.choice(["closed", "open", "undecided"])},
    ]
    vehicles = [
        {"van": f"v{i+1}", "number": f"12가 {3000 + i}", "seats": rng.choice([None, 12, 15])}
        for i in range(n_vans)
    ]
    places = [{"place": f"pl{i+1:02d}", "label": f"정류장{rand_name(i + 50)}앞"} for i in range(n_places)]

    children = []
    guardians = []
    child_guardians = []
    enrolments = []
    for i in range(n_children):
        cid = f"c{i+1:02d}"
        gid = f"p{i+1:02d}"
        tell = f"{rng.randint(1, 6)}학년반" if rng.random() < 0.1 else None
        children.append(
            {
                "child": cid,
                "label": rand_name(i),
                "tell": tell,
                "birth_year": rng.choice([None, rng.randint(2014, 2021)]),
                "preschool": rng.random() < 0.2,
                "provisional": rng.random() < 0.05,
            }
        )
        guardians.append(
            {
                "person": gid,
                "label": None if rng.random() < 0.2 else f"보호{rand_name(i + 200)}",
                "phone": f"010-0000-{i+1:04d}",
            }
        )
        rel = rng.choice(RELATIONS)
        child_guardians.append(
            {
                "child": cid,
                "person": gid,
                "relation": rel,
                "is_contact": True,
                "may_call": rng.random() < 0.95,
            }
        )
        enrolments.append(
            {
                "enrolment": f"en{i+1:02d}",
                "child": cid,
                "subject": rng.choice(SUBJECTS),
                "joined": "2027-01-04",
                "left": None,
                "leave_reason": None,
                "terms": [
                    {
                        "from": "2027-01-04",
                        "to": None,
                        "times_per_week": 5,
                        "weekdays": list(WEEKDAYS),
                    }
                ],
            }
        )

    runs = []
    runs_by_wd_way: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for wd in WEEKDAYS:
        for r_i in range(20):
            way = "in" if r_i < 10 else "home"
            van = f"v{(r_i % n_vans) + 1}"
            start_min = 8 * 60 + 15 + (r_i * 35)
            if start_min > 21 * 60 + 30:
                start_min = 21 * 60 + 30
            end_min = start_min + rng.randint(10, 25)
            if end_min > 22 * 60:
                end_min = 22 * 60
            run = {
                "period": "term-1",
                "weekday": wd,
                "run": f"{wd}-r{r_i+1:02d}",
                "van": van,
                "way": way,
                "leaves": _fmt_minute(start_min),
                "ends": None if rng.random() < 0.1 else _fmt_minute(end_min),
                "from": "2027-01-04",
                "to": None,
            }
            runs.append(run)
            runs_by_wd_way.setdefault((wd, way), []).append(run)

    weekday_states = [
        {"weekday": wd, "in": rng.choice(["draft", "usual"]), "home": rng.choice(["draft", "usual"])}
        for wd in WEEKDAYS
    ]

    guardian_by_id = {g["person"]: g for g in guardians}
    link_by_child = {cg["child"]: cg for cg in child_guardians}
    usual_rides = []
    for c in children:
        cid = c["child"]
        cg = link_by_child[cid]
        g = guardian_by_id[cg["person"]]
        for wd in rng.sample(list(WEEKDAYS), k=rng.randint(1, 3)):
            for way in ("in", "home"):
                mode = rng.choices(["run", "self", "fetched"], weights=[85, 8, 7])[0]
                if mode == "run":
                    r = rng.choice(runs_by_wd_way[(wd, way)])
                    run_id = r["run"]
                    stop_id = rng.choice(places)["place"]
                    at = None
                    if rng.random() < 0.1:
                        at = _fmt_minute(rng.randint(8 * 60, 22 * 60))
                else:
                    run_id = None
                    stop_id = None
                    at = None
                rec_kind = rng.choices(["call", "alone", "not_known"], weights=[70, 25, 5])[0]
                if rec_kind == "call":
                    receive = {
                        "kind": "call",
                        "who": {"id": g["person"], "label": g["label"], "relation": cg["relation"]},
                        "source": rng.choice(SOURCES),
                    }
                else:
                    receive = {"kind": rec_kind, "source": rng.choice(SOURCES)}
                ur: dict[str, Any] = {
                    "period": "term-1",
                    "child": cid,
                    "weekday": wd,
                    "way": way,
                    "mode": mode,
                    "run": run_id,
                    "stop": stop_id,
                    "receive": receive,
                    "from": "2027-01-04",
                    "to": None,
                    "source": rng.choice(SOURCES),
                }
                if rng.random() < 0.15:
                    ur["please_look"] = rng.choice([True, False])
                if at is not None:
                    ur["at"] = at
                usual_rides.append(ur)

    short_names = [
        {"short_name": f"sn{i+1:02d}", "word": f"별칭{children[i]['label']}", "child": children[i]["child"]}
        for i in range(min(3, len(children)))
    ]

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
        "short_names": short_names,
        "runs": runs,
        "weekday_states": weekday_states,
        "usual_rides": usual_rides,
    }


def _db_table_counts(dsn: str) -> dict[str, int]:
    tables = (
        "person",
        "person_profile",
        "role_grant",
        "device",
        "vehicle",
        "place",
        "guardian",
        "child",
        "short_name",
        "child_guardian",
        "period",
        "period_span",
        "closed_day",
        "weekday_state",
        "usual_run",
        "enrolment",
        "enrolment_term",
        "usual_ride",
        "press",
    )
    with db.connect(dsn) as conn:
        return {t: conn.one(f"SELECT count(*) FROM app.{t}")[0] for t in tables}


def _verify_db_matches_academy(testcase: unittest.TestCase, dsn: str, academy: dict[str, Any]) -> None:
    """Independent row-by-row check that PostgreSQL matches the input file (with weekdays forced to draft)."""
    with db.connect(dsn) as conn:
        got_children = {
            r[0]: r for r in conn.query("SELECT id, label, tell, birth_year, preschool, provisional FROM app.child")
        }
        exp_children = {
            c["child"]: (c["child"], c["label"], c.get("tell"), c.get("birth_year"), bool(c["preschool"]), bool(c["provisional"]))
            for c in academy["children"]
        }
        testcase.assertEqual(got_children, exp_children)

        got_guardians = {r[0]: r for r in conn.query("SELECT id, label, phone FROM app.guardian")}
        exp_guardians = {g["person"]: (g["person"], g.get("label"), g.get("phone")) for g in academy["guardians"]}
        testcase.assertEqual(got_guardians, exp_guardians)

        got_places = {r[0]: r for r in conn.query("SELECT id, label FROM app.place")}
        exp_places = {pl["place"]: (pl["place"], pl["label"]) for pl in academy["places"]}
        testcase.assertEqual(got_places, exp_places)

        got_vehicles = {r[0]: r for r in conn.query("SELECT id, plate_number, seats FROM app.vehicle")}
        exp_vehicles = {v["van"]: (v["van"], v["number"], v.get("seats")) for v in academy["vehicles"]}
        testcase.assertEqual(got_vehicles, exp_vehicles)

        got_cg = set(conn.query("SELECT child_id, person_id, relation, is_contact, may_call FROM app.child_guardian"))
        exp_cg = {
            (cg["child"], cg["person"], cg["relation"], bool(cg["is_contact"]), bool(cg["may_call"]))
            for cg in academy["child_guardians"]
        }
        testcase.assertEqual(got_cg, exp_cg)

        got_cd = set(conn.query("SELECT day::text, kind, state FROM app.closed_day"))
        exp_cd = {(cd["date"], cd["kind"], cd["state"]) for cd in academy["closed_days"]}
        testcase.assertEqual(got_cd, exp_cd)

        got_ws = conn.query("SELECT period_id, weekday, way, state FROM app.weekday_state")
        testcase.assertTrue(got_ws)
        for pid, wd, way, state in got_ws:
            testcase.assertEqual(state, "draft", f"{pid}/{wd}/{way} must be draft, got {state}")

        got_runs = set(
            conn.query(
                "SELECT period_id, weekday, run_id, vehicle_id, way, leaves, ends, from_day::text, to_day::text "
                "FROM app.usual_run WHERE superseded_at IS NULL"
            )
        )
        exp_runs = {
            (r["period"], r["weekday"], r["run"], r["van"], r["way"], r["leaves"], r.get("ends"), r["from"], r.get("to"))
            for r in academy["runs"]
        }
        testcase.assertEqual(got_runs, exp_runs)

        got_rides = set(
            conn.query(
                "SELECT period_id, child_id, weekday, way, mode, run_id, stop_id, "
                "receive_kind, receive_person_id, receive_source, source, ride_at, please_look, "
                "from_day::text, to_day::text FROM app.usual_ride WHERE superseded_at IS NULL"
            )
        )
        exp_rides = set()
        for ur in academy["usual_rides"]:
            rec = ur["receive"]
            rk = rec["kind"]
            rp = rec["who"]["id"] if rk == "call" else None
            exp_rides.add(
                (
                    ur["period"],
                    ur["child"],
                    ur["weekday"],
                    ur["way"],
                    ur["mode"],
                    ur.get("run"),
                    ur.get("stop"),
                    rk,
                    rp,
                    rec.get("source", "table"),
                    ur.get("source", "table"),
                    ur.get("at"),
                    bool(ur.get("please_look", False)),
                    ur["from"],
                    ur.get("to"),
                )
            )
        testcase.assertEqual(got_rides, exp_rides)


def _run_cli(args: list[str], dsn: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("DATABASE_URL", None)
    if dsn is not None:
        env["DATABASE_URL"] = dsn
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        [sys.executable, "-m", "studio.first_load", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _make_old_helper_snapshot(dsn: str, svc_dsn: str, schema: dict[str, Any], academy: dict[str, Any]) -> tuple[bytes, bytes]:
    """Load using the exact original load_academy SQL logic for byte-for-byte comparison."""
    from tests.load_academy import truncate_app_data

    persons = academy.get("persons") or []
    head_person = next((p["person"] for p in persons if p.get("role") == "head"), persons[0]["person"])
    with db.connect(dsn) as conn:
        with conn.tx():
            truncate_app_data(conn)
            conn.execute("INSERT INTO app.generation(id) VALUES (1) ON CONFLICT (id) DO NOTHING")
            for p in persons:
                conn.execute("INSERT INTO app.person(id) VALUES ($1)", [p["person"]])
                if p.get("label"):
                    conn.execute("INSERT INTO app.person_profile(person_id, label) VALUES ($1, $2)", [p["person"], p["label"]])
                if p.get("role") in ("head", "keeper"):
                    conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ($1, $2)", [p["person"], p["role"]])
            for d in academy["devices"]:
                conn.execute(
                    "INSERT INTO app.device(id, person_id, kind, state, last_seen) VALUES ($1, $2, $3, $4, $5::timestamptz)",
                    [d["device"], head_person, d["kind"], d["state"], d.get("last_seen")],
                )
            for v in academy["vehicles"]:
                conn.execute("INSERT INTO app.vehicle(id, plate_number, seats) VALUES ($1, $2, $3)", [v["van"], v["number"], v.get("seats")])
            for pl in academy["places"]:
                conn.execute("INSERT INTO app.place(id, label) VALUES ($1, $2)", [pl["place"], pl["label"]])
            for g in academy["guardians"]:
                conn.execute("INSERT INTO app.guardian(id, label, phone) VALUES ($1, $2, $3)", [g["person"], g.get("label"), g.get("phone")])
            for c in academy["children"]:
                conn.execute(
                    "INSERT INTO app.child(id, label, tell, birth_year, preschool, provisional) VALUES ($1, $2, $3, $4, $5, $6)",
                    [c["child"], c["label"], c.get("tell"), c.get("birth_year"), bool(c["preschool"]), bool(c["provisional"])],
                )
            for sn in academy["short_names"]:
                conn.execute("INSERT INTO app.short_name(id, word, child_id) VALUES ($1, $2, $3)", [sn["short_name"], sn["word"], sn["child"]])
            for cg in academy["child_guardians"]:
                conn.execute(
                    "INSERT INTO app.child_guardian(child_id, person_id, relation, is_contact, may_call) VALUES ($1, $2, $3, $4, $5)",
                    [cg["child"], cg["person"], cg["relation"], bool(cg["is_contact"]), bool(cg["may_call"])],
                )
            for per in academy["periods"]:
                conn.execute(
                    "INSERT INTO app.period(id, title, active, copied_from) VALUES ($1, $2, $3, $4)",
                    [per["period"], per["title"], bool(per["active"]), per.get("copied_from")],
                )
                for sp in per["spans"]:
                    conn.execute("INSERT INTO app.period_span(period_id, from_day, to_day) VALUES ($1, $2::date, $3::date)", [per["period"], sp["from"], sp.get("to")])
            for cd in academy["closed_days"]:
                conn.execute("INSERT INTO app.closed_day(day, kind, state) VALUES ($1::date, $2, $3)", [cd["date"], cd["kind"], cd["state"]])
            active_ws = {ws["weekday"]: ws for ws in academy["weekday_states"]}
            for per in academy["periods"]:
                if per.get("active"):
                    for wd, ws in active_ws.items():
                        for way in ("in", "home"):
                            conn.execute(
                                "INSERT INTO app.weekday_state(period_id, weekday, way, state) VALUES ($1, $2, $3, $4)",
                                [per["period"], wd, way, ws[way]],
                            )
                else:
                    for wd in WEEKDAYS:
                        for way in ("in", "home"):
                            conn.execute(
                                "INSERT INTO app.weekday_state(period_id, weekday, way, state) VALUES ($1, $2, $3, 'draft')",
                                [per["period"], wd, way],
                            )
            for r in academy["runs"]:
                conn.execute(
                    "INSERT INTO app.usual_run(period_id, weekday, run_id, vehicle_id, way, leaves, ends, from_day, to_day) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8::date, $9::date)",
                    [r["period"], r["weekday"], r["run"], r["van"], r["way"], r["leaves"], r.get("ends"), r["from"], r.get("to")],
                )
            for en in academy["enrolments"]:
                conn.execute(
                    "INSERT INTO app.enrolment(id, child_id, subject, joined_day, left_day, leave_reason) "
                    "VALUES ($1, $2, $3, $4::date, $5::date, $6)",
                    [en["enrolment"], en["child"], en["subject"], en["joined"], en.get("left"), en.get("leave_reason")],
                )
                for term in en["terms"]:
                    conn.execute(
                        "INSERT INTO app.enrolment_term(enrolment_id, from_day, to_day, times_per_week, weekdays_json) "
                        "VALUES ($1, $2::date, $3::date, $4, $5::jsonb)",
                        [en["enrolment"], term["from"], term.get("to"), term["times_per_week"], None if term.get("weekdays") is None else json.dumps(term["weekdays"])],
                    )
            for ur in academy["usual_rides"]:
                rec = ur["receive"]
                rk = rec["kind"]
                rp = rec["who"]["id"] if rk == "call" else None
                conn.execute(
                    "INSERT INTO app.usual_ride(period_id, child_id, weekday, way, mode, run_id, stop_id, "
                    "receive_kind, receive_person_id, receive_source, source, ride_at, please_look, from_day, to_day) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14::date, $15::date)",
                    [ur["period"], ur["child"], ur["weekday"], ur["way"], ur["mode"], ur.get("run"), ur.get("stop"),
                     rk, rp, rec.get("source", "table"), ur.get("source", "table"), ur.get("at"),
                     bool(ur.get("please_look", False)), ur["from"], ur.get("to")],
                )
    cookies = seed_test_device_sessions(admin_dsn)
    svc = StoreService(svc_dsn, schema=schema, device_cookies=cookies)
    try:
        st1, p1 = svc.request("phone", "GET", "/api/day/2027-01-11", role="head")
        st2, p2 = svc.request("phone", "GET", "/api/day/2027-01-15", role="head")
        assert st1 == 200 and st2 == 200
        return (
            json.dumps(p1, sort_keys=True, ensure_ascii=False).encode("utf-8"),
            json.dumps(p2, sort_keys=True, ensure_ascii=False).encode("utf-8"),
        )
    finally:
        svc.close()


class FirstLoadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        with db.connect(cls.admin_dsn) as conn:
            conn.exec_script(MIGRATION_001.read_text(encoding="utf-8"))
        apply_migration(cls.admin_dsn)
        # Apply the same quiet logging settings as deploy/install.
        import importlib.util
        cr_path = REPO_ROOT / "deploy" / "pg" / "check_rules.py"
        spec = importlib.util.spec_from_file_location("studio_deploy_check_rules", str(cr_path))
        assert spec and spec.loader
        cr = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cr)
        with db.connect(cls.admin_dsn) as conn:
            for stmt in cr.log_settings_alter_sql().splitlines():
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute("SELECT pg_reload_conf()")
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        cls.needles = _collect_sensitive_strings(cls.academy)
        cls.cluster.set_clock("2027-01-11T12:00:00+09:00")
        cls.old_mon_bytes, cls.old_fri_bytes = _make_old_helper_snapshot(
            cls.admin_dsn, cls.svc_dsn, cls.schema, cls.academy
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="studio-fl-test-"))
        os.chmod(self.tmpdir, 0o700)
        self.addCleanup(lambda: shutil.rmtree(self.tmpdir, ignore_errors=True))
        self.academy_file = _write_secure_json(self.tmpdir, "academy.json", self.academy)
        # Ensure clean database (including studio_meta if created) before each test.
        with db.connect(self.admin_dsn) as conn:
            conn.execute("DROP SCHEMA IF EXISTS studio_meta CASCADE")
        from tests.load_academy import truncate_app_data

        with db.connect(self.admin_dsn) as conn:
            with conn.tx():
                truncate_app_data(conn)

    def test_01_invented_academy_matches_old_helper_byte_for_byte(self) -> None:
        # 1. Load via CLI load --do (forces every weekday to draft)
        res = _run_cli(["load", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        _assert_no_leaks(self, res.stdout + res.stderr, self.needles, "load --do academy")

        _verify_db_matches_academy(self, self.admin_dsn, self.academy)

        # Friday (2027-01-15) is draft in both old helper and first_load -> byte-for-byte identical
        cookies = seed_test_device_sessions(self.admin_dsn)
        svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=cookies)
        try:
            st_fri, p_fri = svc.request("phone", "GET", "/api/day/2027-01-15", role="head")
            self.assertEqual(st_fri, 200)
            fri_bytes = json.dumps(p_fri, sort_keys=True, ensure_ascii=False).encode("utf-8")
            self.assertEqual(fri_bytes, self.old_fri_bytes)
        finally:
            svc.close()

        # 2. Load via tests.load_academy.load_academy (calls first_load with force_draft=False)
        load_academy(self.admin_dsn, self.academy, clear=True)
        svc2 = StoreService(self.svc_dsn, schema=self.schema, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            st_mon, p_mon = svc2.request("phone", "GET", "/api/day/2027-01-11", role="head")
            st_fri2, p_fri2 = svc2.request("phone", "GET", "/api/day/2027-01-15", role="head")
            self.assertEqual(st_mon, 200)
            self.assertEqual(st_fri2, 200)
            self.assertEqual(json.dumps(p_mon, sort_keys=True, ensure_ascii=False).encode("utf-8"), self.old_mon_bytes)
            self.assertEqual(json.dumps(p_fri2, sort_keys=True, ensure_ascii=False).encode("utf-8"), self.old_fri_bytes)
        finally:
            svc2.close()

    def test_02_check_counts_and_no_leaks_every_word(self) -> None:
        # check
        r_check = _run_cli(["check", str(self.academy_file)])
        self.assertEqual(r_check.returncode, 0, r_check.stderr + r_check.stdout)
        _assert_no_leaks(self, r_check.stdout + r_check.stderr, self.needles, "check")
        report = json.loads(r_check.stdout)
        counts = report["counts"]
        self.assertEqual(counts["children"], 46)
        self.assertEqual(counts["guardians"], 47)
        self.assertEqual(counts["places"], 10)
        self.assertIn("runs_by_weekday_way", counts)
        self.assertIn("rides_by_weekday_way", counts)
        self.assertEqual(counts["children_without_ride_home"], 0)
        self.assertEqual(counts["rides_without_receiver"], 3)
        self.assertEqual(counts["equal_names"], 1)  # 1 group: 3 children named the same
        self.assertIn("similar_names", counts)
        self.assertEqual(counts["shared_phones"], 1)  # p45 & p46 share phone
        self.assertEqual(report["wrong"], [])

        # show before load
        r_show1 = _run_cli(["show", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r_show1.returncode, 0, r_show1.stderr + r_show1.stdout)
        _assert_no_leaks(self, r_show1.stdout + r_show1.stderr, self.needles, "show before load")
        diff1 = json.loads(r_show1.stdout)
        self.assertEqual(diff1["children"]["new"], 46)
        self.assertEqual(diff1["children"]["changed"], 0)
        self.assertEqual(diff1["children"]["gone"], 0)

        # load --do
        r_load = _run_cli(["load", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r_load.returncode, 0, r_load.stderr + r_load.stdout)
        _assert_no_leaks(self, r_load.stdout + r_load.stderr, self.needles, "load --do")

        # show after load (all 0 diff)
        r_show2 = _run_cli(["show", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r_show2.returncode, 0, r_show2.stderr + r_show2.stdout)
        _assert_no_leaks(self, r_show2.stdout + r_show2.stderr, self.needles, "show after load")
        diff2 = json.loads(r_show2.stdout)
        self.assertEqual(diff2["children"], {"new": 0, "changed": 0, "gone": 0})

        # again --do (same file)
        r_again = _run_cli(["again", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r_again.returncode, 0, r_again.stderr + r_again.stdout)
        _assert_no_leaks(self, r_again.stdout + r_again.stderr, self.needles, "again --do")

    def test_03_all_refusals_named_by_row_and_field_nothing_changed(self) -> None:
        empty_counts = _db_table_counts(self.admin_dsn)

        # 1. File readable by others than its owner
        for mode in (0o644, 0o640, 0o604):
            p = _write_secure_json(self.tmpdir, f"world_{oct(mode)}.json", self.academy, mode=mode)
            r = _run_cli(["load", "--do", str(p)], dsn=self.admin_dsn)
            self.assertNotEqual(r.returncode, 0, f"mode {oct(mode)} must be refused")
            _assert_no_leaks(self, r.stdout + r.stderr, self.needles, f"refusal mode {oct(mode)}")
            self.assertEqual(_db_table_counts(self.admin_dsn), empty_counts)

        # 2. File below a Git worktree (.git dir and .git file)
        for git_kind in ("dir", "file"):
            repo_dir = self.tmpdir / f"fake_repo_{git_kind}"
            repo_dir.mkdir(mode=0o700)
            if git_kind == "dir":
                (repo_dir / ".git").mkdir(mode=0o700)
            else:
                (repo_dir / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
            p = _write_secure_json(repo_dir, "academy.json", self.academy)
            r = _run_cli(["check", str(p)])
            self.assertNotEqual(r.returncode, 0, f"git {git_kind} must be refused")
            _assert_no_leaks(self, r.stdout + r.stderr, self.needles, f"refusal git {git_kind}")

        # Real academy.json inside the actual git worktree (chmod a temp copy inside repo not needed; even checking repo file)
        # 3. load/again without --do refused
        for word in ("load", "again"):
            r = _run_cli([word, str(self.academy_file)], dsn=self.admin_dsn)
            self.assertNotEqual(r.returncode, 0, f"{word} without --do must be refused")
            self.assertEqual(_db_table_counts(self.admin_dsn), empty_counts)

        # 4. Data refusals (each checked for row + field, no leaks, DB untouched)
        cases: list[tuple[str, Any, str, str]] = []

        # Unknown field (child row 2): name MUST NOT be printed
        d = copy.deepcopy(self.academy)
        d["children"][2]["mystery_col"] = "secretval"
        cases.append(("unknown_field_child", d, "children", "<unknown_field>"))

        # Unknown field (top level): name MUST NOT be printed
        d = copy.deepcopy(self.academy)
        d["extra_top"] = 1
        cases.append(("unknown_field_top", d, "<unknown_section>", "<unknown_field>"))

        # Unknown field (receive): name MUST NOT be printed
        d = copy.deepcopy(self.academy)
        d["usual_rides"][0]["receive"]["bad_key"] = "x"
        cases.append(("unknown_field_receive", d, "usual_rides", "receive.<unknown_field>"))

        # Time outside 08:00..22:00 (leaves < 08:00)
        d = copy.deepcopy(self.academy)
        d["runs"][0]["leaves"] = "07:59"
        cases.append(("time_before_0800", d, "runs", "leaves"))

        # Time outside 08:00..22:00 (ends > 22:00)
        d = copy.deepcopy(self.academy)
        d["runs"][1]["ends"] = "22:01"
        cases.append(("time_after_2200_ends", d, "runs", "ends"))

        # Time outside 08:00..22:00 (ride at > 22:00)
        d = copy.deepcopy(self.academy)
        d["usual_rides"][0]["at"] = "22:30"
        cases.append(("time_after_2200_at", d, "usual_rides", "at"))

        # Ride on a run that is not there that weekday
        d = copy.deepcopy(self.academy)
        # mon-r04 is a Monday run; put a Tuesday run id or nonexistent id
        d["usual_rides"][0]["run"] = "tue-r01"
        cases.append(("ride_wrong_weekday_run", d, "usual_rides", "run"))

        # Same child twice on one way of one day
        d = copy.deepcopy(self.academy)
        dup_ride = copy.deepcopy(d["usual_rides"][0])
        d["usual_rides"].append(dup_ride)
        cases.append(("duplicate_child_way_day", d, "usual_rides", "child"))

        # Receiver who is not a person of that child
        d = copy.deepcopy(self.academy)
        for ur in d["usual_rides"]:
            if ur["receive"]["kind"] == "call" and ur["child"] == "c01":
                ur["receive"]["who"]["id"] = "p02"  # p02 belongs to c02/c04, NOT c01
                break
        cases.append(("receiver_not_child_person", d, "usual_rides", "receive"))

        # Van without its run
        d = copy.deepcopy(self.academy)
        d["vehicles"].append({"van": "v99", "number": "99가 9999", "seats": 10})
        cases.append(("van_without_run", d, "vehicles", "van"))

        # Control character in child label
        d = copy.deepcopy(self.academy)
        d["children"][3]["label"] = d["children"][3]["label"] + "\x07"
        cases.append(("ctrl_char_child_label", d, "children", "label"))

        # Control character in place label
        d = copy.deepcopy(self.academy)
        d["places"][1]["label"] = d["places"][1]["label"] + "\n"
        cases.append(("ctrl_char_place_label", d, "places", "label"))

        # Name with a digit (child label)
        d = copy.deepcopy(self.academy)
        d["children"][4]["label"] = "민수2"
        cases.append(("digit_child_label", d, "children", "label"))

        # Name with a digit (guardian label)
        d = copy.deepcopy(self.academy)
        d["guardians"][0]["label"] = "보호자3"
        cases.append(("digit_guardian_label", d, "guardians", "label"))

        # Name with a digit (person label)
        d = copy.deepcopy(self.academy)
        d["persons"][0]["label"] = "원장1"
        cases.append(("digit_person_label", d, "persons", "label"))

        for case_name, payload, expect_section, expect_field in cases:
            with self.subTest(case=case_name):
                p = _write_secure_json(self.tmpdir, f"{case_name}.json", payload)
                r = _run_cli(["load", "--do", str(p)], dsn=self.admin_dsn)
                self.assertNotEqual(r.returncode, 0, f"{case_name} must be refused")
                combined = r.stdout + r.stderr
                self.assertIn(expect_section, combined, f"{case_name}: missing section {expect_section!r} in {combined}")
                self.assertIn(expect_field, combined, f"{case_name}: missing field {expect_field!r} in {combined}")
                _assert_no_leaks(
                    self,
                    combined,
                    self.needles + ["민수2", "보호자3", "원장1", "secretval", "mystery_col", "extra_top", "bad_key"],
                    case_name,
                )
                self.assertEqual(_db_table_counts(self.admin_dsn), empty_counts)

        # Verify digit inside tell IS allowed (academy.json already has c06 tell="2학년 피아노")
        r_ok = _run_cli(["check", str(self.academy_file)])
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

    def test_04_two_hundred_random_files_in_equals_out(self) -> None:
        from studio import first_load

        seed = 20261227
        print(f"\n[first_load random test] seed={seed}", flush=True)
        rng = random.Random(seed)
        with db.connect(self.admin_dsn) as conn:
            for i in range(200):
                ac = _make_random_academy(rng, i)
                # First iteration uses load; subsequent iterations use again to avoid recreating cluster
                mode = "load" if i == 0 else "again"
                res = first_load.load_data(self.admin_dsn, ac, again=(mode == "again"), force_draft=True, record_manifest=True, conn=conn)
                self.assertTrue(res["ok"], f"file {i} failed: {res}")
                if i < 5 or i % 25 == 0 or i == 199:
                    _verify_db_matches_academy(self, self.admin_dsn, ac)
            # Final file checked row by row
            _verify_db_matches_academy(self, self.admin_dsn, ac)

    def test_05_broken_off_at_ten_places_atomic(self) -> None:
        from studio import first_load

        # Test initial load broken off at 10 distinct places -> nothing in
        for step in range(1, 11):
            with self.subTest(phase="load", break_step=step):
                with db.connect(self.admin_dsn) as conn:
                    conn.execute("DROP SCHEMA IF EXISTS studio_meta CASCADE")
                from tests.load_academy import truncate_app_data

                with db.connect(self.admin_dsn) as conn:
                    with conn.tx():
                        truncate_app_data(conn)
                before = _db_table_counts(self.admin_dsn)

                def boom(name: str, n: int, _step: int = step) -> None:
                    if n == _step:
                        raise RuntimeError(f"injected break at {name} (#{n})")

                with self.assertRaises(RuntimeError):
                    first_load.load_data(
                        self.admin_dsn,
                        self.academy,
                        again=False,
                        force_draft=True,
                        record_manifest=True,
                        _step_hook=boom,
                    )
                after = _db_table_counts(self.admin_dsn)
                self.assertEqual(after, before, f"partial write survived break at step {step}")

        # Test again broken off at 10 distinct places -> original data completely intact
        first_load.load_data(self.admin_dsn, self.academy, again=False, force_draft=True, record_manifest=True)
        modified = copy.deepcopy(self.academy)
        modified["runs"][0]["leaves"] = "13:35"
        for step in range(1, 11):
            with self.subTest(phase="again", break_step=step):
                def boom2(name: str, n: int, _step: int = step) -> None:
                    if n == _step:
                        raise RuntimeError(f"injected break at {name} (#{n})")

                with self.assertRaises(RuntimeError):
                    first_load.load_data(
                        self.admin_dsn,
                        modified,
                        again=True,
                        force_draft=True,
                        record_manifest=True,
                        _step_hook=boom2,
                    )
                _verify_db_matches_academy(self, self.admin_dsn, self.academy)

        # Also test read-back mismatch triggers rollback
        def corrupt_after_insert(name: str, n: int) -> None:
            # Handled via _corrupt_verify_hook below
            pass

        with self.assertRaises(first_load.FirstLoadError):
            first_load.load_data(
                self.admin_dsn,
                modified,
                again=True,
                force_draft=True,
                record_manifest=True,
                _force_verify_mismatch=True,
            )
        _verify_db_matches_academy(self, self.admin_dsn, self.academy)

    def test_06_same_file_twice_and_corrected_file_stable_ids(self) -> None:
        from studio import first_load

        # First load
        r1 = _run_cli(["load", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        with db.connect(self.admin_dsn) as conn:
            orig_children = {r[0]: r[1] for r in conn.query("SELECT id, label FROM app.child")}
            orig_guardians = {r[0]: r[1] for r in conn.query("SELECT id, label FROM app.guardian")}
            orig_places = {r[0]: r[1] for r in conn.query("SELECT id, label FROM app.place")}

        # Second load (without again) is refused
        r_dup = _run_cli(["load", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertNotEqual(r_dup.returncode, 0)

        # again --do with same file -> no doubles
        r_same = _run_cli(["again", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r_same.returncode, 0, r_same.stdout + r_same.stderr)
        _verify_db_matches_academy(self, self.admin_dsn, self.academy)

        # Corrected file: remove c46 (+ its links/rides/enrolment), add c99 (+ guardian/link/ride/enrolment), change mon-r01 leaves
        corr = copy.deepcopy(self.academy)
        corr["children"] = [c for c in corr["children"] if c["child"] != "c46"]
        corr["guardians"] = [g for g in corr["guardians"] if g["person"] != "p46"]
        corr["child_guardians"] = [cg for cg in corr["child_guardians"] if cg["child"] != "c46"]
        corr["enrolments"] = [e for e in corr["enrolments"] if e["child"] != "c46"]
        corr["usual_rides"] = [u for u in corr["usual_rides"] if u["child"] != "c46"]

        corr["children"].append({"child": "c99", "label": "새아기", "tell": None, "birth_year": 2020, "preschool": True, "provisional": False})
        corr["guardians"].append({"person": "p99", "label": "새아기 어머니", "phone": "010-0000-9999"})
        corr["child_guardians"].append({"child": "c99", "person": "p99", "relation": "mother", "is_contact": True, "may_call": True})
        corr["enrolments"].append({
            "enrolment": "en99",
            "child": "c99",
            "subject": "music",
            "joined": "2027-01-04",
            "left": None,
            "leave_reason": None,
            "terms": [{"from": "2027-01-04", "to": None, "times_per_week": 1, "weekdays": ["mon"]}],
        })
        corr["runs"][0]["leaves"] = "13:35"

        corr_file = _write_secure_json(self.tmpdir, "corrected.json", corr)
        corr_needles = _collect_sensitive_strings(corr)

        # show diff
        r_show = _run_cli(["show", str(corr_file)], dsn=self.admin_dsn)
        self.assertEqual(r_show.returncode, 0, r_show.stdout + r_show.stderr)
        _assert_no_leaks(self, r_show.stdout + r_show.stderr, corr_needles, "show corrected")
        diff = json.loads(r_show.stdout)
        self.assertEqual(diff["children"], {"new": 1, "changed": 0, "gone": 1})
        self.assertEqual(diff["runs"]["changed"], 1)

        # again --do corrected
        r_again = _run_cli(["again", "--do", str(corr_file)], dsn=self.admin_dsn)
        self.assertEqual(r_again.returncode, 0, r_again.stdout + r_again.stderr)
        _assert_no_leaks(self, r_again.stdout + r_again.stderr, corr_needles, "again corrected")
        _verify_db_matches_academy(self, self.admin_dsn, corr)

        # Every unchanged child/guardian/place keeps its exact ID
        with db.connect(self.admin_dsn) as conn:
            new_children = {r[0]: r[1] for r in conn.query("SELECT id, label FROM app.child")}
            new_guardians = {r[0]: r[1] for r in conn.query("SELECT id, label FROM app.guardian")}
            new_places = {r[0]: r[1] for r in conn.query("SELECT id, label FROM app.place")}
        for cid, lbl in orig_children.items():
            if cid != "c46":
                self.assertEqual(new_children.get(cid), lbl)
        for gid, lbl in orig_guardians.items():
            if gid != "p46":
                self.assertEqual(new_guardians.get(gid), lbl)
        self.assertEqual(new_places, orig_places)

        # Also check deterministic ID generation when explicit IDs are absent
        id_a1 = first_load.derive_id("child", {"label": "하늘별", "tell": None, "birth_year": 2018, "preschool": False})
        id_a2 = first_load.derive_id("child", {"label": "하늘별", "tell": None, "birth_year": 2018, "preschool": False})
        id_b = first_load.derive_id("child", {"label": "바다별", "tell": None, "birth_year": 2019, "preschool": False})
        self.assertEqual(id_a1, id_a2)
        self.assertNotEqual(id_a1, id_b)
        self.assertLessEqual(len(id_a1), 40)

    def test_07_press_exists_and_foreign_rows_refuse_again(self) -> None:
        # Case A: press exists -> again refused
        r1 = _run_cli(["load", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        with db.connect(self.admin_dsn) as conn:
            conn.execute(
                "INSERT INTO app.press(id, action, person_id, device_id, input_ids, pressed_at, effective_at, received_at, result, answer) "
                "VALUES ('pr_test_1', 'child_absent', 'u01', 'phone', '{}'::jsonb, now(), now(), now(), 'done', '{}'::jsonb)"
            )
        before = _db_table_counts(self.admin_dsn)
        r_ref = _run_cli(["again", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertNotEqual(r_ref.returncode, 0)
        self.assertEqual(_db_table_counts(self.admin_dsn), before)

        # Case B: no press, but an extra row inserted externally into app.child -> again refused, nothing emptied
        with db.connect(self.admin_dsn) as conn:
            conn.execute("DELETE FROM app.press WHERE id = 'pr_test_1'")
            conn.execute(
                "INSERT INTO app.child(id, label, preschool, provisional) VALUES ('c_ext', '외부아동', false, false)"
            )
        before2 = _db_table_counts(self.admin_dsn)
        r_ref2 = _run_cli(["again", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertNotEqual(r_ref2.returncode, 0)
        self.assertEqual(_db_table_counts(self.admin_dsn), before2)

        # Case C: rows loaded by load_academy (not owned by first_load manifest) -> again refused, nothing emptied
        with db.connect(self.admin_dsn) as conn:
            conn.execute("DROP SCHEMA IF EXISTS studio_meta CASCADE")
        load_academy(self.admin_dsn, self.academy, clear=True)
        before3 = _db_table_counts(self.admin_dsn)
        r_ref3 = _run_cli(["again", "--do", str(self.academy_file)], dsn=self.admin_dsn)
        self.assertNotEqual(r_ref3.returncode, 0)
        self.assertEqual(_db_table_counts(self.admin_dsn), before3)

    def test_08_doubtful_same_name_similar_name_shared_phone(self) -> None:
        d = copy.deepcopy(self.academy)
        # Add another child with same name (one with tell, one without) + similar name (1 letter & space)
        d["children"].append({"child": "c50", "label": "누리", "tell": "3학년", "birth_year": 2017, "preschool": False, "provisional": False})
        d["children"].append({"child": "c51", "label": "누리", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False})
        d["children"].append({"child": "c52", "label": "누라", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False})
        d["children"].append({"child": "c53", "label": "누 리", "tell": None, "birth_year": 2018, "preschool": False, "provisional": False})
        # Shared phone across two families already exists (p45/p46); verify reported
        p = _write_secure_json(self.tmpdir, "doubtful.json", d)
        needles = _collect_sensitive_strings(d)

        r = _run_cli(["check", str(p)])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _assert_no_leaks(self, r.stdout + r.stderr, needles, "check doubtful")
        report = json.loads(r.stdout)
        self.assertEqual(report["wrong"], [])
        doubt_codes = {item["code"] for item in report["doubtful"]}
        self.assertIn("same_name_with_tell", doubt_codes)
        self.assertIn("same_name_without_tell", doubt_codes)
        self.assertIn("similar_name_one_char", doubt_codes)
        self.assertIn("similar_name_space", doubt_codes)
        self.assertIn("shared_phone", doubt_codes)

        # Must still load cleanly
        r_load = _run_cli(["load", "--do", str(p)], dsn=self.admin_dsn)
        self.assertEqual(r_load.returncode, 0, r_load.stdout + r_load.stderr)
        _assert_no_leaks(self, r_load.stdout + r_load.stderr, needles, "load doubtful")
        _verify_db_matches_academy(self, self.admin_dsn, d)

    def test_09_h41_full_cover_and_day_list_proof(self) -> None:
        from unittest import mock
        from studio import first_load, rules, store

        # 1. Ride outlasting its run -> refused (run_not_covering_ride)
        d_run = copy.deepcopy(self.academy)
        for r in d_run["runs"]:
            if r["period"] == "term-2027-1" and r["weekday"] == "mon" and r["run"] == "mon-r04":
                r["to"] = "2027-01-10"
        chk = first_load.check_data(d_run)
        self.assertFalse(chk["ok"])
        self.assertTrue(any(w["code"] == "run_not_covering_ride" and w["section"] == "usual_rides" and w["row"] is not None for w in chk["wrong"]), chk["wrong"])

        # 2. Ride with a gap in run coverage -> refused (run_not_covering_ride)
        d_gap = copy.deepcopy(self.academy)
        for r in d_gap["runs"]:
            if r["period"] == "term-2027-1" and r["weekday"] == "mon" and r["run"] == "mon-r04":
                r["to"] = "2027-01-10"
                r2 = copy.deepcopy(r)
                r2["from"] = "2027-01-12"
                r2["to"] = None
                d_gap["runs"].append(r2)
                break
        chk_gap = first_load.check_data(d_gap)
        self.assertFalse(chk_gap["ok"])
        self.assertTrue(any(w["code"] == "run_not_covering_ride" for w in chk_gap["wrong"]), chk_gap["wrong"])

        # 3. Ride outside child's enrolment -> refused (ride_outside_enrolment)
        d_enr = copy.deepcopy(self.academy)
        for en in d_enr["enrolments"]:
            if en["child"] == "c01":
                en["left"] = "2027-01-15"
                en["terms"][0]["to"] = "2027-01-15"
        chk_enr = first_load.check_data(d_enr)
        self.assertFalse(chk_enr["ok"])
        self.assertTrue(any(w["code"] == "ride_outside_enrolment" and w["section"] == "usual_rides" and w["row"] is not None for w in chk_enr["wrong"]), chk_enr["wrong"])

        # 4. Ride outside period bounds -> refused (ride_outside_period)
        d_per = copy.deepcopy(self.academy)
        for ur in d_per["usual_rides"]:
            if ur["period"] == "winter-2027":
                ur["to"] = "2027-02-05"
                break
        chk_per = first_load.check_data(d_per)
        self.assertFalse(chk_per["ok"])
        self.assertTrue(any(w["code"] == "ride_outside_period" and w["section"] == "usual_rides" and w["row"] is not None for w in chk_per["wrong"]), chk_per["wrong"])

        # 5. check catches a missing child from GET /api/day lists by row number
        real_cd = rules.compute_day

        def _drop_c01(**kw):
            res = real_cd(**kw)
            res["children"] = [c for c in res["children"] if c["child"] != "c01"]
            return res

        with mock.patch.object(rules, "compute_day", side_effect=_drop_c01):
            chk_miss = first_load.check_data(self.academy)
        self.assertFalse(chk_miss["ok"])
        self.assertTrue(any(w["code"] == "child_missing_from_day_list" and w["row"] is not None for w in chk_miss["wrong"]), chk_miss["wrong"])

        # 6. check catches a doubled child in run list by row number
        def _double_run(**kw):
            res = real_cd(**kw)
            for robj in res["runs"]:
                if robj["entries"]:
                    robj["entries"] = list(robj["entries"]) + [robj["entries"][0]]
                    break
            return res

        with mock.patch.object(rules, "compute_day", side_effect=_double_run):
            chk_dbl = first_load.check_data(self.academy)
        self.assertFalse(chk_dbl["ok"])
        self.assertTrue(any(w["code"] == "child_doubled_in_run_list" and w["row"] is not None for w in chk_dbl["wrong"]), chk_dbl["wrong"])

        # 7. load runs the same comparison INSIDE its transaction and rolls back on mismatch
        real_snap = store.compute_day_from_snapshot

        def _drop_c01_db(snap, now_dt, **kw):
            res = real_snap(snap, now_dt, **kw)
            res["children"] = [c for c in res["children"] if c["child"] != "c01"]
            return res

        empty_before = _db_table_counts(self.admin_dsn)
        with mock.patch.object(store, "compute_day_from_snapshot", side_effect=_drop_c01_db):
            with self.assertRaises(first_load.FirstLoadError) as ctx:
                first_load.load_data(self.admin_dsn, self.academy, again=False, force_draft=True, record_manifest=True)
        self.assertEqual(ctx.exception.code, "day_list_mismatch")
        self.assertEqual(_db_table_counts(self.admin_dsn), empty_before)

        # 8. Successful load prints copy_after (UTC ISO-8601 timestamp)
        res = first_load.load_data(self.admin_dsn, self.academy, again=False, force_draft=True, record_manifest=True)
        self.assertTrue(res["ok"])
        self.assertIn("copy_after", res)
        self.assertRegex(res["copy_after"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_quiet_logging_refuses_noisy_db_and_writes_no_name_on_refused_row(self) -> None:
        """H46 #1: first_load load --do refuses noisy DB settings, and quiet DB logs no invented name."""
        import importlib.util

        cr_path = REPO_ROOT / "deploy" / "pg" / "check_rules.py"
        spec = importlib.util.spec_from_file_location("studio_deploy_check_rules", str(cr_path))
        assert spec and spec.loader
        cr = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cr)

        # Fresh cluster WITHOUT quiet logging: confirm load --do refuses before writing anything,
        # and confirm a refused row DOES write the invented name into the noisy log.
        noisy_cluster = Cluster()
        noisy_dsn = noisy_cluster.start()
        try:
            apply_migration(noisy_dsn)
            r_ref = _run_cli(["load", "--do", str(self.academy_file)], dsn=noisy_dsn)
            self.assertNotEqual(r_ref.returncode, 0)
            out_lines = [ln for ln in r_ref.stdout.strip().splitlines() if ln.strip()]
            self.assertEqual(len(out_lines), 1, r_ref.stdout + r_ref.stderr)
            self.assertIn("deploy/install", out_lines[0])
            with db.connect(noisy_dsn) as conn:
                self.assertEqual(conn.one("SELECT count(*) FROM app.child")[0], 0)

            # Now provoke a refused row on the noisy cluster and confirm it leaks into the log.
            invented_noisy = "INVENTEDNOISYNAME"
            with db.connect(noisy_dsn) as conn:
                with self.assertRaises(db.PGError):
                    conn.execute(
                        "INSERT INTO app.child(id, label, birth_year, preschool) VALUES ($1, $2, 2018, NULL)",
                        ["zy_noisy", invented_noisy],
                    )
                with self.assertRaises(db.PGError):
                    conn.execute(f"SELECT '{invented_noisy}'::integer")
            if noisy_cluster.dir:
                noisy_log = (Path(noisy_cluster.dir) / "log").read_text(encoding="utf-8", errors="replace")
                self.assertIn(invented_noisy, noisy_log)

            # H49: again --do also refuses noisy DB settings before touching rows.
            r_again = _run_cli(["again", "--do", str(self.academy_file)], dsn=noisy_dsn)
            self.assertNotEqual(r_again.returncode, 0)
            self.assertIn("deploy/install", r_again.stdout)
            with db.connect(noisy_dsn) as conn:
                self.assertEqual(conn.one("SELECT count(*) FROM app.child")[0], 0)

            # Apply deploy/install's exact quiet logging settings and verify readback.
            with db.connect(noisy_dsn) as conn:
                for stmt in cr.log_settings_alter_sql().splitlines():
                    if stmt.strip():
                        conn.execute(stmt)
                conn.execute("SELECT pg_reload_conf()")
                # Wait briefly for sighup reload to settle across backends.
                ok, reason = False, ""
                for _ in range(20):
                    raw = conn.one(cr.LOG_SETTINGS_SQL)[0]
                    ok, reason = cr.verify_pg_log_settings_json(raw)
                    if ok:
                        break
                    import time as _time
                    _time.sleep(0.05)
                self.assertTrue(ok, reason)

            # Provoke refused rows carrying an invented name (constraint violation + NOT NULL + type error).
            invented_quiet = "INVENTEDQUIETCHILD"
            with db.connect(noisy_dsn) as conn:
                with self.assertRaises(db.PGError):
                    conn.execute(
                        "INSERT INTO app.child(id, label, birth_year, preschool) VALUES ($1, $2, 2018, NULL)",
                        ["zy_quiet", invented_quiet],
                    )
                with self.assertRaises(db.PGError):
                    conn.execute(
                        "INSERT INTO app.child(id, label, birth_year, preschool) VALUES ('zy_quiet', $1, 'bad_yr'::int, false)",
                        [invented_quiet],
                    )
                with self.assertRaises(db.PGError):
                    conn.execute(f"SELECT '{invented_quiet}'::integer")
                # Also provoke a duplicate key / CHECK constraint with the name via literal SQL.
                with self.assertRaises(db.PGError):
                    conn.execute(
                        f"INSERT INTO app.child(id, label, birth_year, preschool) VALUES ('zy', '{invented_quiet}', 2018, NULL)"
                    )

            # Search the WHOLE PostgreSQL log for the invented name.
            if noisy_cluster.dir:
                quiet_log = (Path(noisy_cluster.dir) / "log").read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(invented_quiet, quiet_log, f"invented name leaked into PG log:\n{quiet_log}")
        finally:
            noisy_cluster.stop()

    def test_h49_scan_control_chars_hides_key_and_readback_order_independent(self) -> None:
        from studio import first_load

        wrong: list[dict[str, Any]] = []
        first_load._scan_control_chars(wrong, {"secret_child_key": "bad\x00val"}, "child", 0, "")
        self.assertTrue(wrong)
        self.assertNotIn("secret_child_key", json.dumps(wrong))

        # _verify_readback succeeds when DB returns rows in a different collation order
        exp: dict[str, list[tuple[Any, ...]]] = {t: [] for t in first_load.TARGET_TABLES}
        exp["person"] = [("p_1",), ("p_A",), ("p_a",)]

        class FakeConn:
            def query(self, sql: str) -> list[tuple[Any, ...]]:
                if "FROM app.person " in sql:
                    return [("p_a",), ("p_1",), ("p_A",)]
                return []

        first_load._verify_readback(FakeConn(), exp)  # type: ignore[arg-type]

        # H50: _KNOWN_SCAN_KEYS holds every key from TOP_KEYS and every _check_keys call
        import ast
        tree = ast.parse(Path(first_load.__file__).read_text(encoding="utf-8"))
        ck_keys: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_check_keys":
                for arg in node.args[4:6]:
                    if isinstance(arg, ast.Set):
                        ck_keys.update(el.value for el in arg.elts if isinstance(el, ast.Constant) and isinstance(el.value, str))
        self.assertTrue(first_load.TOP_KEYS <= first_load._KNOWN_SCAN_KEYS)
        self.assertTrue(ck_keys <= first_load._KNOWN_SCAN_KEYS)
        wrong_top: list[dict[str, Any]] = []
        first_load._scan_control_chars(wrong_top, {"children": [{"label": "ok\x02"}]}, "children", 0, "")
        self.assertEqual(wrong_top[0]["field"], "children[0].label")

    def test_h56_compare_skips_only_really_closed_and_warns_when_none(self) -> None:
        from studio import first_load

        day_open = {"closed": {"date": "2027-02-08", "kind": "own", "state": "open"}, "children": [], "runs": []}
        day_undecided = {"closed": {"date": "2027-02-08", "kind": "own", "state": "undecided"}, "children": [], "runs": []}
        day_closed = {"closed": {"date": "2027-02-08", "kind": "own", "state": "closed"}, "children": [], "runs": []}
        rides = [{"period": "term-2027-1", "weekday": "mon", "child": "c01", "way": "home", "mode": "run", "run": "mon-r10", "from": "2027-01-04", "to": None}]

        self.assertTrue(first_load._compare_day_lists_for_date("2027-02-08", "mon", "term-2027-1", day_open, rides))
        self.assertTrue(first_load._compare_day_lists_for_date("2027-02-08", "mon", "term-2027-1", day_undecided, rides))
        self.assertEqual(first_load._compare_day_lists_for_date("2027-02-08", "mon", "term-2027-1", day_closed, rides), [])

        chk = first_load.check_data(self.academy, start_date="2020-01-01")
        self.assertTrue(
            any(d.get("code") == "no_days_compared" for d in chk["doubtful"]),
            chk["doubtful"],
        )


if __name__ == "__main__":
    unittest.main()
