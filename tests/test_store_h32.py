"""H32 tests for remaining actions, reads, deletion, restore-begins, host acts, and DB guarantees.

Runs against real PostgreSQL 17 via tests/pg.py (never skipped).
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.contract.play import format_result, load_case_files, play_case
from studio.fake.service import Service as FakeService
from studio.rules import SHUT_ACTIONS, parse_ts
from studio.service import OutcomeUnknown, StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"

P_TABLES = frozenset(
    {
        "child",
        "guardian",
        "place",
        "short_name",
        "press_private",
        "issue_text",
        "person_profile",
    }
)


def _load_academy_json() -> dict[str, Any]:
    return json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))


def _make_press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    pressed_at: str = "2027-02-08T12:40:00+09:00",
    line: bool = True,
    clock_off: int = 0,
    day: int = 0,
    gen: int = 1,
) -> dict[str, Any]:
    return {
        "press": pid,
        "action": action,
        "input": inp,
        "saw": {"gen": gen, "day": day},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": pressed_at,
        "clock_off": clock_off,
    }


def _dump_db_bytes(cluster: Cluster, dest: Path) -> None:
    cluster._run("pg_dump", "-U", "postgres", "-h", f"{cluster.dir}/run", "-d", "postgres", "--inserts", "-f", str(dest))


def _restore_db_from_file(cluster: Cluster, src: Path) -> None:
    cleaned = src.with_suffix(".clean.sql")
    lines = [
        ln for ln in src.read_text(encoding="utf-8").splitlines(True)
        if not ln.startswith(("\\restrict ", "\\unrestrict "))
    ]
    cleaned.write_text("".join(lines), encoding="utf-8")
    with db.connect(cluster.dsn) as conn:
        conn.exec_script("DROP SCHEMA IF EXISTS api CASCADE; DROP SCHEMA IF EXISTS app CASCADE; DROP SCHEMA IF EXISTS studio_meta CASCADE;")
    cluster._run("psql", "-U", "postgres", "-h", f"{cluster.dir}/run", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-f", str(cleaned))


class _H32ContractAdapter:
    """Full contract adapter supporting reset, at, request, host, and restore."""

    def __init__(
        self,
        cluster: Cluster,
        admin_dsn: str,
        svc_dsn: str,
        schema: dict[str, Any],
        mnu_path: Path,
    ) -> None:
        self.cluster = cluster
        self.admin_dsn = admin_dsn
        self.svc_dsn = svc_dsn
        self.schema = schema
        self.mnu_path = mnu_path
        self.service: StoreService | None = None
        self._facts: list[tuple[str, Any]] = []
        self._now = "2027-01-11T12:00:00+09:00"
        self._academy: dict[str, Any] = {}

    def _replay_host_act(self, act: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        from studio.app_host import host_device_approve, host_word_delete

        if act["kind"] == "approve_device":
            return host_device_approve(self.admin_dsn, act["device"], must_not_undo_path=self.mnu_path)
        if act["kind"] == "word" and act["action"] == "child_delete":
            return host_word_delete(self.admin_dsn, act["target"], must_not_undo_path=self.mnu_path)
        return 400, {"ok": False, "code": "invalid_input"}

    def _grant_pc_keeper_for_fixture(self) -> None:
        # academy.json does not assign a person to devices; contract cases invoke
        # device="pc" as both "head" and "keeper", so attach a dual-role fixture owner to pc.
        with db.connect(self.admin_dsn) as conn:
            conn.execute("INSERT INTO app.person(id) VALUES ('__pc_fixture__') ON CONFLICT (id) DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'head') ON CONFLICT DO NOTHING")
            conn.execute("INSERT INTO app.role_grant(person_id, role) VALUES ('__pc_fixture__', 'keeper') ON CONFLICT DO NOTHING")
            conn.execute("UPDATE app.device SET person_id = '__pc_fixture__' WHERE id = 'pc'")

    def reset(self, academy: dict[str, Any], now: str) -> dict[str, Any]:
        from studio.app_host import host_list_begin

        if self.service is not None:
            self.service.close()
        if self.mnu_path.exists():
            self.mnu_path.unlink()
        host_list_begin(self.mnu_path)
        self._academy = copy.deepcopy(academy)
        self._facts = []
        self._now = now
        load_academy(self.admin_dsn, academy, clear=True)
        self._grant_pc_keeper_for_fixture()
        self.cluster.set_clock(now)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.service = StoreService(
            self.svc_dsn,
            schema=self.schema,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=0.5,
            deletion_open=True,
            open_all_actions=True,
            device_cookies=test_device_cookies(self.admin_dsn),
        )
        return {"ok": True, "gen": 1, "now": now}

    def at(self, time_str: str) -> dict[str, Any]:
        self._now = time_str
        self.cluster.set_clock(time_str)
        return {"ok": True, "now": time_str}

    def host(self, act: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, res = self._replay_host_act(act)
        if status < 400:
            self._facts.append((self._now, ("host", copy.deepcopy(act))))
        return status, res

    def restore(self, target_time: str) -> dict[str, Any]:
        from studio.app_host import host_restore_begins

        to_dt = parse_ts(target_time)
        kept = [(ts, f) for ts, f in self._facts if parse_ts(ts) <= to_dt]
        load_academy(self.admin_dsn, self._academy, clear=True)
        self._grant_pc_keeper_for_fixture()
        saved_now = self._now
        for ts, fact in kept:
            self.cluster.set_clock(ts)
            kind = fact[0]
            if kind == "host":
                self._replay_host_act(fact[1])
            elif kind == "press":
                dev, method, path, body, role = fact[1]
                assert self.service is not None
                # Reapply without appending to outside list again
                old_mnu = self.service._must_not_undo_path
                self.service._must_not_undo_path = None
                try:
                    self.service.request(dev, method, path, body, role=role)
                finally:
                    self.service._must_not_undo_path = old_mnu
        self.cluster.set_clock(saved_now)
        _, res = host_restore_begins(self.admin_dsn, must_not_undo_path=self.mnu_path)
        return res

    def request(
        self,
        device: str | None,
        method: str,
        path: str,
        body: Any = None,
        role: str | None = None,
        *,
        contract: str | None = "2",
    ) -> tuple[int, Any]:
        assert self.service is not None
        status, ans = self.service.request(device, method, path, body, role=role, contract=contract)
        if method == "POST" and path == "/api/press" and status == 200 and ans.get("result") != "later":
            self._facts.append((self._now, ("press", (device, method, path, copy.deepcopy(body), role))))
        return status, ans

    def close(self) -> None:
        if self.service is not None:
            self.service.close()
            self.service = None


class StoreH32Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()
        cls.academy = _load_academy_json()
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="studio-h32-"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def setUp(self) -> None:
        from studio.app_host import host_list_begin

        self.mnu_path = self.tmp_dir / f"mnu-{self._testMethodName}.jsonl"
        if self.mnu_path.exists():
            self.mnu_path.unlink()
        host_list_begin(self.mnu_path)
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.cluster.set_deletion_open(False)
        self.cluster.set_clock("2027-02-08T12:00:00+09:00")
        self.svc = StoreService(
            self.svc_dsn,
            schema=self.schema,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=0.5,
            open_all_actions=True,
            device_cookies=test_device_cookies(self.admin_dsn),
        )

    def tearDown(self) -> None:
        self.svc.close()

    # ---- All 74 contract cases ----

    def test_01_all_74_contract_cases_match_fake_service(self) -> None:
        all_cases = load_case_files()
        self.assertGreaterEqual(len(all_cases), 74)
        adapter = _H32ContractAdapter(self.cluster, self.admin_dsn, self.svc_dsn, self.schema, self.mnu_path)
        fake = FakeService(schema=self.schema, long_poll_timeout=0.5, deletion_open=True, open_all_actions=True)
        try:
            for case in all_cases:
                with self.subTest(case=case["id"]):
                    res_fake = play_case(fake, case, schema=self.schema)
                    res_store = play_case(adapter, case, schema=self.schema)
                    self.assertTrue(res_fake["ok"], f"fake: {format_result(res_fake)}")
                    self.assertTrue(res_store["ok"], f"store: {format_result(res_store)}")
        finally:
            adapter.close()
            fake.close()

    # ---- same_child twice & cycle refused ----

    def test_02_same_child_twice_and_cycle_refused(self) -> None:
        self.svc.request("phone", "POST", "/api/press", _make_press("sc_a", "child_new", {"child": "c_cyc_a", "label": "별별", "tell": "가", "birth_year": 2020, "preschool": True}))
        self.svc.request("phone", "POST", "/api/press", _make_press("sc_b", "child_new", {"child": "c_cyc_b", "label": "별별", "tell": "나", "birth_year": 2020, "preschool": True}))
        self.svc.request("phone", "POST", "/api/press", _make_press("sc_c", "child_new", {"child": "c_cyc_c", "label": "별별", "tell": "다", "birth_year": 2020, "preschool": True}))

        # Join c_cyc_b into c_cyc_a twice (same press id -> already, new press id -> one effect)
        p1 = _make_press("sc_j1", "same_child", {"keep": "c_cyc_a", "merge": "c_cyc_b", "decided": True})
        _, a1 = self.svc.request("pc", "POST", "/api/press", p1)
        _, a1_dup = self.svc.request("pc", "POST", "/api/press", copy.deepcopy(p1))
        _, a1_again = self.svc.request("pc", "POST", "/api/press", _make_press("sc_j1b", "same_child", {"keep": "c_cyc_a", "merge": "c_cyc_b", "decided": True}))
        self.assertEqual(a1["result"], "done")
        self.assertFalse(a1["undo"])
        self.assertEqual(a1_dup["result"], "already")
        self.assertEqual(a1_again["result"], "done")

        # Undo of same_child refused
        _, au = self.svc.request("pc", "POST", "/api/press", _make_press("sc_undo", "undo", {"press": "sc_j1"}))
        self.assertEqual(au["result"], "refused")

        # Join c_cyc_c into c_cyc_b (resolves to c_cyc_a)
        _, a2 = self.svc.request("pc", "POST", "/api/press", _make_press("sc_j2", "same_child", {"keep": "c_cyc_b", "merge": "c_cyc_c", "decided": True}))
        self.assertEqual(a2["result"], "done")

        # Try circle: merge c_cyc_a into c_cyc_c (where c_cyc_c already resolves to c_cyc_a) -> refused
        _, acyc = self.svc.request("pc", "POST", "/api/press", _make_press("sc_cyc", "same_child", {"keep": "c_cyc_c", "merge": "c_cyc_a", "decided": True}))
        self.assertEqual(acyc["result"], "refused")

        with db.connect(self.admin_dsn) as conn:
            cnt = conn.one("SELECT count(*) FROM app.child_alias")[0]
        self.assertEqual(cnt, 2)

    # ---- same_name warning fires and clears with telling word ----

    def test_03_same_name_warning_and_cleared_by_telling_word(self) -> None:
        self.svc.request("phone", "POST", "/api/press", _make_press("sn_new", "child_new", {"child": "c_dup_n", "label": "누리", "tell": None, "birth_year": 2019, "preschool": False}))
        self.svc.request("phone", "POST", "/api/press", _make_press("sn_ride", "ride_set", {"children": ["c_dup_n"], "way": "home", "mode": "run", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "alone"}, "scope": "today", "date": "2027-02-08"}, was=[{"child": "c_dup_n", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}]))
        _, day1 = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        self.assertTrue(any(a["code"] == "same_name" for a in day1["attention"]))

        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.child SET tell = '2반' WHERE id = 'c_dup_n'")
        _, day2 = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        self.assertFalse(any(a["code"] == "same_name" for a in day2["attention"]))

    # ---- person marked not to be called after list told ----

    def test_04_person_not_called_after_list_told(self) -> None:
        self.cluster.set_clock("2027-02-08T16:40:00+09:00")
        _, d0 = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        r14 = next(r for r in d0["runs"] if r["run"] == "mon-r14")
        ents = [
            {
                "child": e["child"],
                "run": "mon-r14",
                "stop": e["stop"]["id"] if e["stop"] else None,
                "receive": {"kind": "call", "who": e["receive"]["who"]["id"]} if e["receive"]["kind"] == "call" else {"kind": e["receive"]["kind"]},
            }
            for e in r14["entries"]
        ]
        self.svc.request("phone", "POST", "/api/press", _make_press("pnc_lg", "list_given", {"date": "2027-02-08", "runs": [{"run": "mon-r14", "van": "v2", "leaves": "17:00"}], "entries": ents, "without_text": True}, pressed_at="2027-02-08T16:40:00+09:00"))
        self.cluster.set_clock("2027-02-08T16:45:00+09:00")
        self.svc.request("phone", "POST", "/api/press", _make_press("pnc_bar", "person_set", {"person": "p16", "label": "바람 어머니", "phone": "010-0000-0016", "child": "c16", "relation": "mother", "is_contact": True, "may_call": False}, was={"label": "바람 어머니", "phone": "010-0000-0016", "relation": "mother", "is_contact": True, "may_call": True}, pressed_at="2027-02-08T16:45:00+09:00"))
        _, d1 = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        r14_1 = next(r for r in d1["runs"] if r["run"] == "mon-r14")
        has_c16 = next(e for e in r14_1["has"]["entries"] if e["child"] == "c16")
        cur_c16 = next(e for e in r14_1["entries"] if e["child"] == "c16")
        self.assertEqual(has_c16["receive"]["kind"], "call")
        self.assertEqual(has_c16["receive"]["who"]["id"], "p16")
        self.assertEqual(cur_c16["receive"]["kind"], "not_known")
        self.assertIn("receiver_not_called", r14_1["needs"])

    # ---- service login refused host acts by the DB ----

    def test_05_service_login_refused_host_acts_by_db(self) -> None:
        with db.connect(self.svc_dsn) as conn:
            for call_sql, params in (
                ("SELECT api.read($1::jsonb, 'host_devices', NULL)", [{"host": True}]),
                ("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [{"host": True}, {"press": "h_l1", "action": "host_login_add"}, {"login": "a@example.test", "person": "u01", "role": "head"}]),
                ("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [{"host": True}, {"press": "h_w1", "action": "host_word"}, {"action": "child_delete", "target": "c45"}]),
                ("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [{"host": True}, {"press": "h_r1", "action": "host_restore_begins"}, {"deletions": [], "cut_offs": [], "stops": []}]),
                ("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [{"host": True}, {"press": "h_a1", "action": "host_device_approve"}, {"dev_num": 1}]),
            ):
                act = params[1].get("action") if len(params) > 1 else "read"
                with self.subTest(sql=call_sql, action=act):
                    with self.assertRaises(db.PGError) as ctx:
                        conn.query(call_sql, params)
                    self.assertIn(ctx.exception.code, ("P0404", "P0405", "42501"))
        # Real head-only device is refused keeper-only actions by the database.
        _, ans = self.svc.request("phone", "POST", "/api/press", _make_press("head_no_stop", "stop", {"level": "all", "reason": "incident"}, was=False))
        self.assertEqual((ans["result"], ans["code"]), ("refused", "role_denied"))

    # ---- delete a child; restore from before; restore-begins; old press -> gone; 0 hits ----

    def test_06_delete_child_restore_and_no_hits_anywhere(self) -> None:
        from studio.app_host import host_device_approve, host_restore_begins, host_word_delete

        # Assign keeper role to pc for keeper delete action
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")

        # Create a unique invented child + guardian + short name + handed list with its name
        secret_name = "솔방울특이이름"
        secret_tell = "노란별표식"
        secret_phone = "010-0000-9876"
        secret_short = "솔방이특이"
        self.svc.request("phone", "POST", "/api/press", _make_press("del_cn", "child_new", {"child": "c_del99", "label": secret_name, "tell": secret_tell, "birth_year": 2021, "preschool": True}))
        self.svc.request("phone", "POST", "/api/press", _make_press("del_pn", "person_new", {"person": "p_del99", "label": "솔방울보호자", "phone": secret_phone, "child": "c_del99", "relation": "mother", "is_contact": True, "may_call": True}))
        self.svc.request("phone", "POST", "/api/press", _make_press("del_sn", "short_name_set", {"short_name": "sn_del99", "word": secret_short, "child": "c_del99"}))
        self.svc.request("phone", "POST", "/api/press", _make_press("del_rs", "ride_set", {"children": ["c_del99"], "way": "home", "mode": "run", "run": "mon-r10", "stop": "pl03", "receive": {"kind": "call", "who": "p_del99"}, "scope": "today", "date": "2027-02-08"}, was=[{"child": "c_del99", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}]))
        _, d0 = self.svc.request("phone", "GET", "/api/day/2027-02-08")
        r10 = next(r for r in d0["runs"] if r["run"] == "mon-r10")
        ents = [
            {
                "child": e["child"],
                "run": "mon-r10",
                "stop": e["stop"]["id"] if e["stop"] else None,
                "receive": {"kind": "call", "who": e["receive"]["who"]["id"]} if e["receive"]["kind"] == "call" else {"kind": e["receive"]["kind"]},
            }
            for e in r10["entries"]
        ]
        self.svc.request("phone", "POST", "/api/press", _make_press("del_lh", "list_handed", {"issue": "iss_del99", "date": "2027-02-08", "runs": [{"run": "mon-r10", "van": "v2", "leaves": "15:50"}], "entries": ents, "text": f"15:50 {secret_name} 탑승"}))
        self.svc.freeze_day("phone", "2027-02-08")

        # Backup BEFORE deletion
        backup_sql = self.tmp_dir / "before_delete.sql"
        _dump_db_bytes(self.cluster, backup_sql)

        # Host word + keeper deletes child
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        self.svc.close()
        self.svc = StoreService(self.svc_dsn, schema=self.schema, must_not_undo_path=self.mnu_path, deletion_open=True, open_all_actions=True, device_cookies=test_device_cookies(self.admin_dsn))
        st, _ = host_word_delete(self.admin_dsn, "c_del99", must_not_undo_path=self.mnu_path)
        self.assertEqual(st, 200)
        st, ans = self.svc.request("pc", "POST", "/api/press", _make_press("del_exec", "child_delete", {"child": "c_del99"}), role="keeper")
        self.assertEqual((st, ans["result"]), (200, "done"))

        # Outside file MUST have a line with child number and time, and NO name
        mnu_text = self.mnu_path.read_text(encoding="utf-8")
        self.assertIn("c_del99", mnu_text)
        self.assertNotIn(secret_name, mnu_text)

        # Restore database from before deletion + run restore-begins (with deletion open)
        self.svc.close()
        _restore_db_from_file(self.cluster, backup_sql)
        self.cluster.set_deletion_open(True)
        st, rres = host_restore_begins(self.admin_dsn, must_not_undo_path=self.mnu_path)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(rres["gen"], 2)

        # Approve phone so we can send old press about deleted child
        host_device_approve(self.admin_dsn, "phone", must_not_undo_path=self.mnu_path)
        self.svc = StoreService(self.svc_dsn, schema=self.schema, must_not_undo_path=self.mnu_path, device_cookies=test_device_cookies(self.admin_dsn))
        _, old_ans = self.svc.request("phone", "POST", "/api/press", _make_press("del_old_press", "child_absent", {"child": "c_del99", "date": "2027-02-08"}, was="none", line=False))
        self.assertEqual((old_ans["result"], old_ans["child"]), ("gone", "c_del99"))

        # Search EVERY table in schema app for the deleted name, tell, phone, short name
        needles = (secret_name, secret_tell, secret_phone, secret_short, "솔방울보호자")
        with db.connect(self.admin_dsn) as conn:
            tables = [r[0] for r in conn.query("SELECT tablename FROM pg_tables WHERE schemaname = 'app' ORDER BY tablename")]
            for tbl in tables:
                cols = [r[0] for r in conn.query("SELECT column_name FROM information_schema.columns WHERE table_schema = 'app' AND table_name = $1 ORDER BY ordinal_position", [tbl])]
                for row in conn.query(f"SELECT {', '.join(f'quote_literal({c}::text)' for c in cols)} FROM app.{tbl}"):
                    joined = " ".join(x or "" for x in row)
                    for needle in needles:
                        self.assertNotIn(needle, joined, f"Found {needle} in app.{tbl}")

    # ---- cut off device stays cut off after restore-begins ----

    def test_07_cutoff_persists_across_restore_begins(self) -> None:
        from studio.app_host import host_restore_begins

        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")

        backup_sql = self.tmp_dir / "before_cutoff.sql"
        _dump_db_bytes(self.cluster, backup_sql)

        _, ans = self.svc.request("pc", "POST", "/api/press", _make_press("cut_p1", "device_off", {"device": "phone"}, was="approved"), role="keeper")
        self.assertEqual(ans["result"], "done")

        self.svc.close()
        _restore_db_from_file(self.cluster, backup_sql)
        st, _ = host_restore_begins(self.admin_dsn, must_not_undo_path=self.mnu_path)
        self.assertEqual(st, 200)

        with db.connect(self.admin_dsn) as conn:
            phone_state = conn.one("SELECT state FROM app.device WHERE id = 'phone'")[0]
            pc_state = conn.one("SELECT state FROM app.device WHERE id = 'pc'")[0]
        self.assertEqual(phone_state, "cut_off")
        self.assertEqual(pc_state, "waiting")

    # ---- migration idempotency & upgrade from first step ----

    def test_08_migration_twice_and_upgrade_keeps_rows(self) -> None:
        self.svc.request("phone", "POST", "/api/press", _make_press("mig_ca", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none"))
        with db.connect(self.admin_dsn) as conn:
            before_children = conn.one("SELECT count(*) FROM app.child")[0]
            before_presses = conn.one("SELECT count(*) FROM app.press")[0]
        apply_migration(self.admin_dsn)
        apply_migration(self.admin_dsn)
        with db.connect(self.admin_dsn) as conn:
            after_children = conn.one("SELECT count(*) FROM app.child")[0]
            after_presses = conn.one("SELECT count(*) FROM app.press")[0]
        self.assertEqual(before_children, after_children)
        self.assertEqual(before_presses, after_presses)

    # ---- no academy names/phones/places in non-P tables ----

    def test_09_no_academy_pii_in_non_p_tables(self) -> None:
        needles: set[str] = {"새 보호자", "010-0000-7711", "고친 보호자", "010-0000-7722"}
        for c in self.academy["children"]:
            needles.add(c["label"])
        for g in self.academy["guardians"]:
            if g.get("label"):
                needles.add(g["label"])
            if g.get("phone"):
                needles.add(g["phone"])
        for pl in self.academy["places"]:
            needles.add(pl["label"])
        for p in self.academy["persons"]:
            needles.add(p["label"])

        self.svc.request("phone", "POST", "/api/press", _make_press("pii_ca", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none"))
        p_new = _make_press(
            "pii_pnew",
            "person_new",
            {"person": "p_h56_32", "label": "새 보호자", "phone": "010-0000-7711", "child": "c01", "relation": "uncle", "is_contact": True, "may_call": True},
        )
        p_set = _make_press(
            "pii_pset",
            "person_set",
            {"person": "p_h56_32", "label": "고친 보호자", "phone": "010-0000-7722", "child": "c01", "relation": "uncle", "is_contact": True, "may_call": False},
            was={"label": "새 보호자", "phone": "010-0000-7711", "relation": "uncle", "is_contact": True, "may_call": True},
        )
        _, an = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_new))
        self.assertEqual(an["result"], "done", an)
        _, aset = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_set))
        self.assertEqual(aset["result"], "done", aset)
        _, aset2 = self.svc.request("phone", "POST", "/api/press", copy.deepcopy(p_set))
        self.assertEqual(aset2["result"], "already", aset2)
        self.svc.freeze_day("phone", "2027-02-08")

        with db.connect(self.admin_dsn) as conn:
            tables = [r[0] for r in conn.query("SELECT tablename FROM pg_tables WHERE schemaname = 'app' ORDER BY tablename")]
            for tbl in tables:
                if tbl in P_TABLES:
                    continue
                cols = [r[0] for r in conn.query("SELECT column_name FROM information_schema.columns WHERE table_schema = 'app' AND table_name = $1 ORDER BY ordinal_position", [tbl])]
                for row in conn.query(f"SELECT {', '.join(f'{c}::text' for c in cols)} FROM app.{tbl}"):
                    joined = " ".join(x or "" for x in row)
                    for needle in needles:
                        if len(needle) >= 2:
                            self.assertNotIn(needle, joined, f"PII {needle!r} leaked into non-P table app.{tbl}")

    # ---- DB gone and back -> OutcomeUnknown / works again without restart ----

    def test_10_db_gone_then_back_without_restart(self) -> None:
        c = Cluster()
        admin_dsn = c.start()
        try:
            apply_migration(admin_dsn)
            load_academy(admin_dsn, self.academy, clear=True)
            svc_dsn = service_dsn_from_admin(admin_dsn)
            c.set_clock("2027-02-08T12:00:00+09:00")
            svc = StoreService(svc_dsn, schema=self.schema, device_cookies=test_device_cookies(admin_dsn))
            try:
                # First request succeeds
                st, _ = svc.request("phone", "GET", "/api/session")
                self.assertEqual(st, 200)

                # Stop PG (simulate DB down)
                c._run("pg_ctl", "-D", f"{c.dir}/data", "-m", "immediate", "-w", "stop")
                with self.assertRaises(OutcomeUnknown):
                    svc.request("phone", "POST", "/api/press", _make_press("down_p1", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none"))

                # Restart PG
                c._run("pg_ctl", "-D", f"{c.dir}/data", "-w", "-l", f"{c.dir}/log", "-o", f"-c listen_addresses='' -c unix_socket_directories={c.dir}/run", "start")
                c.set_clock("2027-02-08T12:00:05+09:00")

                # Same service instance works again without restart!
                st2, ans2 = svc.request("phone", "POST", "/api/press", _make_press("down_p1", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none"))
                self.assertEqual((st2, ans2["result"]), (200, "done"))
                st3, ans3 = svc.request("phone", "POST", "/api/press", _make_press("down_p1", "child_absent", {"child": "c01", "date": "2027-02-08"}, was="none"))
                self.assertEqual((st3, ans3["result"]), (200, "already"))
            finally:
                svc.close()
        finally:
            c.stop()


if __name__ == "__main__":
    unittest.main()
