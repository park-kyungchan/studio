"""Security & Durability Gate tests (W1-P0-4, Gates 1-5: R18-R23, A-07, A-08, A-09, R2-01).

Imported and re-exported by tests/test_store.py so CI runs every gate under store_a
without editing .github/workflows/rust.yml. Every test runs on real PostgreSQL 17.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.rules import SHUT_ACTIONS
from studio.service import OutcomeUnknown, StoreService
from studio.undo_list import (
    init_must_not_undo,
    read_entries,
    read_must_not_undo,
)
from tests.load_academy import (
    apply_migration,
    load_academy,
    service_dsn_from_admin,
    test_cookie_hash,
    test_device_cookies,
)
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_001 = REPO_ROOT / "db" / "migrations" / "001_intake.sql"
MIGRATION_002 = REPO_ROOT / "db" / "migrations" / "002_van.sql"
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"


def _make_press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    pressed_at: str = "2027-02-08T12:40:00+09:00",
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
        "line": True,
        "pressed_at": pressed_at,
        "clock_off": 0,
    }


def _dump_db_sql(cluster: Cluster, dest: Path) -> None:
    cluster._run(
        "pg_dump",
        "-U",
        "postgres",
        "-h",
        f"{cluster.dir}/run",
        "-d",
        "postgres",
        "--inserts",
        "-f",
        str(dest),
    )


def _restore_db_sql(cluster: Cluster, src: Path) -> None:
    cleaned = src.with_suffix(".clean.sql")
    lines = [
        ln
        for ln in src.read_text(encoding="utf-8").splitlines(True)
        if not ln.startswith(("\\restrict ", "\\unrestrict "))
    ]
    cleaned.write_text("".join(lines), encoding="utf-8")
    with db.connect(cluster.dsn) as conn:
        conn.exec_script(
            "DROP SCHEMA IF EXISTS api CASCADE; "
            "DROP SCHEMA IF EXISTS app CASCADE; "
            "DROP SCHEMA IF EXISTS raw CASCADE; "
            "DROP SCHEMA IF EXISTS studio_meta CASCADE;"
        )
    cluster._run(
        "psql",
        "-U",
        "postgres",
        "-h",
        f"{cluster.dir}/run",
        "-d",
        "postgres",
        "-v",
        "ON_ERROR_STOP=1",
        "-f",
        str(cleaned),
    )


class SecurityGateTests(unittest.TestCase):
    """Positive & negative adversarial tests for Studio Security & Durability Gates 1-5."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        with db.connect(cls.admin_dsn) as conn:
            conn.exec_script(MIGRATION_001.read_text(encoding="utf-8"))
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn, user="studio_app")
        cls.host_dsn = service_dsn_from_admin(cls.admin_dsn, user="studio_app_host")
        cls.schema = load_schema()
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="studio-secgate-"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def setUp(self) -> None:
        load_academy(self.admin_dsn, copy.deepcopy(self.academy), clear=True)
        # Ensure all 12 SHUT_ACTIONS start closed before every test.
        self.cluster.set_actions_open(SHUT_ACTIONS, False)
        self.cluster.set_clock("2027-02-08T12:00:00+09:00")
        self.cookies = test_device_cookies(self.admin_dsn)

    # ---- Gate 1 (R18, A-09, R2-01) ----

    def test_zero_superuser_objects_raw_temp_studio_app_host_and_postgres_exec(self) -> None:
        # Use a clean cluster with ONLY production migrations (001 + 002, no test_clock fixture)
        # so zero superuser objects is proven directly on the production schema.
        clean = Cluster()
        try:
            clean_admin = clean.start()
            with db.connect(clean_admin) as conn:
                conn.exec_script(MIGRATION_001.read_text(encoding="utf-8"))
            apply_migration(clean_admin)
            clean_svc = service_dsn_from_admin(clean_admin, user="studio_app")
            clean_host = service_dsn_from_admin(clean_admin, user="studio_app_host")

            with db.connect(clean_admin) as conn:
                # 1. Zero superuser-owned tables, views, or functions in raw, app, api.
                bad_tables = conn.query(
                    "SELECT t.schemaname, t.tablename, t.tableowner "
                    "FROM pg_tables t JOIN pg_roles r ON r.rolname = t.tableowner "
                    "WHERE t.schemaname IN ('raw', 'app', 'api') AND r.rolsuper"
                )
                bad_views = conn.query(
                    "SELECT v.schemaname, v.viewname, v.viewowner "
                    "FROM pg_views v JOIN pg_roles r ON r.rolname = v.viewowner "
                    "WHERE v.schemaname IN ('raw', 'app', 'api') AND r.rolsuper"
                )
                bad_funcs = conn.query(
                    "SELECT n.nspname, p.proname, r.rolname "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "JOIN pg_roles r ON r.oid = p.proowner "
                    "WHERE n.nspname IN ('raw', 'app', 'api') AND r.rolsuper"
                )
                self.assertEqual(bad_tables, [], f"superuser tables: {bad_tables}")
                self.assertEqual(bad_views, [], f"superuser views: {bad_views}")
                self.assertEqual(bad_funcs, [], f"superuser funcs: {bad_funcs}")

                # Verify all 5 raw views exist and are owned by studio_app_owner.
                raw_views = dict(
                    conn.query(
                        "SELECT viewname, viewowner FROM pg_views WHERE schemaname = 'raw'"
                    )
                )
                for vn in (
                    "v_look_imports",
                    "v_committed_imports",
                    "v_look_files",
                    "v_look_tables",
                    "v_look_findings",
                ):
                    self.assertEqual(raw_views.get(vn), "studio_app_owner", f"raw.{vn} owner")

                # 2. GRANT TEMP ON DATABASE to studio_app_owner (A-09), revoked from PUBLIC/studio_app/studio_app_host.
                has_temp_owner = conn.one(
                    "SELECT has_database_privilege('studio_app_owner', current_database(), 'TEMP')"
                )[0]
                has_temp_app = conn.one(
                    "SELECT has_database_privilege('studio_app', current_database(), 'TEMP')"
                )[0]
                has_temp_host = conn.one(
                    "SELECT has_database_privilege('studio_app_host', current_database(), 'TEMP')"
                )[0]
                self.assertTrue(has_temp_owner)
                self.assertFalse(has_temp_app)
                self.assertFalse(has_temp_host)

                # 3. studio_app_host role attributes (R2-01): LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOREPLICATION.
                role_row = conn.one(
                    "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, rolbypassrls "
                    "FROM pg_roles WHERE rolname = 'studio_app_host'"
                )
                self.assertEqual(role_row, (True, False, False, False, False, False, False))

            # 4. studio_app can run raw.analyze_import + raw.recompare_import (CREATE TEMP TABLE under studio_app_owner).
            with db.connect(clean_svc) as conn, conn.tx():
                conn.execute("SET LOCAL ROLE studio_intake_writer")
                imp_id = conn.one("SELECT raw.open_import('secgate', 'tester', 'gate1')")[0]
                fid = conn.one(
                    "SELECT raw.add_file($1::uuid, 'a.xlsx', $2, 10, 'xlsx', 'read', now(), NULL, 'present', NULL, '{}'::jsonb)",
                    [imp_id, "0" * 64],
                )[0]
                sid = conn.one(
                    "SELECT raw.add_sheet($1::uuid, $2::bigint, 0, 'S1', 0, '[]'::jsonb, false, false)",
                    [imp_id, fid],
                )[0]
                conn.execute(
                    "SELECT raw.add_cells($1::uuid, $2::bigint, $3::jsonb)",
                    [
                        imp_id,
                        sid,
                        [
                            {"r": 1, "c": 1, "ref": "A1", "v": "key", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                            {"r": 2, "c": 1, "ref": "A2", "v": "v1", "f": None, "isf": False, "ism": False, "mr": None, "ish": False},
                        ],
                    ],
                )
                conn.execute("SELECT raw.analyze_import($1::uuid)", [imp_id])
                conn.execute("SELECT raw.set_header($1::uuid, 'a.xlsx', 'S1', '[1]'::jsonb, 'tester')", [imp_id])
                conn.execute("SELECT raw.recompare_import($1::uuid, NULL)", [imp_id])
                conn.execute("SELECT raw.abort_import($1::uuid)", [imp_id])

            # 5. studio_app_host has ONLY api.{read,begin,commit} execute (no app.* access), and host session works.
            with db.connect(clean_host) as conn:
                with self.assertRaises(db.PGError) as e_app:
                    conn.query("SELECT * FROM app.child")
                self.assertEqual(e_app.exception.code, "42501")

                devs = conn.one("SELECT api.read($1::jsonb, 'host_devices', NULL)", [{"host": True}])[0]
                self.assertIn("devices", devs)

            # 5b. studio.first_load works end-to-end strictly via clean_host (studio_app_host -> SET LOCAL ROLE studio_app_owner)
            #     while default studio_app_host sessions remain denied on app.* (R18(d),(e)).
            from deploy.pg import check_rules
            from studio import first_load

            old_db_url = os.environ.pop("DATABASE_URL", None)
            try:
                _, _, _, parsed_dsn = first_load._parse_cli(["show", "academy.json"])
                self.assertEqual(parsed_dsn, first_load.DEFAULT_HOST_DSN)
            finally:
                if old_db_url is not None:
                    os.environ["DATABASE_URL"] = old_db_url

            with db.connect(clean_admin) as conn:
                for stmt in check_rules.log_settings_alter_sql().splitlines():
                    if stmt.strip():
                        conn.execute(stmt)
                conn.execute("SELECT pg_reload_conf()")

            with db.connect(clean_host) as conn:
                first_load.check_db_log_settings(conn)
                # After check_db_log_settings transaction finishes, SET LOCAL ROLE reverted -> direct SELECT still 42501!
                with self.assertRaises(db.PGError) as e_after_log:
                    conn.query("SELECT * FROM app.child")
                self.assertEqual(e_after_log.exception.code, "42501")

            diff = first_load.show_diff(clean_host, copy.deepcopy(self.academy))
            self.assertGreater(diff["children"]["new"], 0)

            load_res = first_load.load_data(
                clean_host,
                copy.deepcopy(self.academy),
                again=False,
                force_draft=True,
                record_manifest=True,
            )
            self.assertTrue(load_res["ok"])

            again_res = first_load.load_data(
                clean_host,
                copy.deepcopy(self.academy),
                again=True,
                force_draft=True,
                record_manifest=True,
            )
            self.assertTrue(again_res["ok"])

            # Clear data and simulate deploy/app-install --trial mark -> first_load as studio_app_host refuses with trial_database_marked (not 42501).
            with db.connect(clean_admin) as conn, conn.tx():
                conn.execute("TRUNCATE TABLE " + ", ".join(f"app.{t}" for t in first_load.ALL_TRUNCATE_TABLES) + " RESTART IDENTITY CASCADE")
                conn.execute("DROP TABLE IF EXISTS studio_meta.first_load_manifest")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS studio_meta.trial_mark ("
                    "  id boolean PRIMARY KEY CHECK (id),"
                    "  marked_at timestamptz NOT NULL DEFAULT now()"
                    ");"
                )
                conn.execute("REVOKE ALL ON TABLE studio_meta.trial_mark FROM PUBLIC, studio_app, studio_app_host")
                conn.execute("GRANT SELECT ON TABLE studio_meta.trial_mark TO studio_app_owner")
                conn.execute("INSERT INTO studio_meta.trial_mark(id) VALUES (true) ON CONFLICT (id) DO NOTHING")

            with self.assertRaises(first_load.FirstLoadError) as e_trial:
                first_load.load_data(
                    clean_host,
                    copy.deepcopy(self.academy),
                    again=False,
                    force_draft=True,
                    record_manifest=True,
                )
            self.assertEqual(e_trial.exception.code, "trial_database_marked")

            # studio_app_host (even with SET LOCAL ROLE studio_app_owner) cannot tamper with studio_meta.trial_mark.
            with db.connect(clean_host) as conn:
                with self.assertRaises(db.PGError) as e_tamper:
                    with conn.tx():
                        conn.execute("SET LOCAL ROLE studio_app_owner")
                        conn.execute("DELETE FROM studio_meta.trial_mark")
                self.assertEqual(e_tamper.exception.code, "42501")
        finally:
            clean.stop()

        # 6. deploy/pg rules align with R2 (no studio_root superuser mapping).
        from deploy.pg import check_rules

        src_hba, src_ident = check_rules.load_expected_rules(REPO_ROOT / "deploy" / "pg")
        self.assertEqual(src_hba, check_rules.EXPECTED_HBA_RULES)
        self.assertEqual(src_ident, check_rules.EXPECTED_IDENT_MAPPINGS)
        self.assertNotIn("studio_root", json.dumps(src_ident))
        self.assertIn(("studio_admin", "postgres", "studio"), src_ident)
        self.assertIn(("studio_host", "root", "studio_app_host"), src_ident)

        # 7. When PR #20 deploy/copies files exist in this branch, verify -u postgres and studio_app_host DSNs.
        copies_py = REPO_ROOT / "studio" / "copies.py"
        if copies_py.is_file():
            txt = copies_py.read_text(encoding="utf-8")
            self.assertNotIn('"-u", "root"', txt)
            self.assertIn('"-u", "postgres"', txt)
        for rel in ("deploy/app-install", "deploy/app-trial-end"):
            p = REPO_ROOT / rel
            if p.is_file():
                txt = p.read_text(encoding="utf-8")
                self.assertIn('"-u", "postgres"', txt, rel)
                self.assertNotIn('"-u", "root"', txt, rel)
        readme = REPO_ROOT / "deploy" / "README.md"
        if readme.is_file() and "first_load" in readme.read_text(encoding="utf-8"):
            rtxt = readme.read_text(encoding="utf-8")
            self.assertNotIn("postgres://studio@/", rtxt)
            self.assertIn("postgres://studio_app_host@/studio?host=/var/lib/studio/run", rtxt)

    # ---- Gate 2 (R19, A-07) ----

    def test_check_session_rejects_wrong_cookie_and_handles_multiple_session_rows(self) -> None:
        good_cookie = self.cookies["phone"]
        bad_cookie = hashlib.sha256(b"wrong-cookie").hexdigest()

        with db.connect(self.svc_dsn) as conn:
            # Positive: valid cookie_hash + active device_session succeeds.
            res = conn.one(
                "SELECT api.read($1::jsonb, 'session', NULL)",
                [{"device": "phone", "role": "head", "cookie_hash": good_cookie}],
            )[0]
            self.assertEqual(res["device"]["device"], "phone")

            # Negative: missing cookie_hash -> P0401.
            with self.assertRaises(db.PGError) as e_miss:
                conn.query("SELECT api.read($1::jsonb, 'session', NULL)", [{"device": "phone", "role": "head"}])
            self.assertEqual(e_miss.exception.code, "P0401")

            # Negative: malformed cookie_hash -> P0401.
            with self.assertRaises(db.PGError) as e_badfmt:
                conn.query(
                    "SELECT api.read($1::jsonb, 'session', NULL)",
                    [{"device": "phone", "role": "head", "cookie_hash": "not-hex"}],
                )
            self.assertEqual(e_badfmt.exception.code, "P0401")

            # Negative: mismatched 64-hex cookie_hash -> P0401.
            with self.assertRaises(db.PGError) as e_wrong:
                conn.query(
                    "SELECT api.read($1::jsonb, 'session', NULL)",
                    [{"device": "phone", "role": "head", "cookie_hash": bad_cookie}],
                )
            self.assertEqual(e_wrong.exception.code, "P0401")

            # Negative: ended session -> P0401 session_expired.
            with db.connect(self.admin_dsn) as aconn:
                aconn.execute("UPDATE app.device_session SET ended_at = '2027-02-08T11:00:00+09:00' WHERE device_id = 'phone'")
            with self.assertRaises(db.PGError) as e_ended:
                conn.query(
                    "SELECT api.read($1::jsonb, 'session', NULL)",
                    [{"device": "phone", "role": "head", "cookie_hash": good_cookie}],
                )
            self.assertEqual(e_ended.exception.code, "P0401")

            # Negative: expired session (expires_at < _db_now()) -> P0401 session_expired.
            with db.connect(self.admin_dsn) as aconn:
                aconn.execute(
                    "UPDATE app.device_session SET ended_at = NULL, expires_at = '2027-02-08T11:59:59+09:00' "
                    "WHERE device_id = 'phone'"
                )
            with self.assertRaises(db.PGError) as e_exp:
                conn.query(
                    "SELECT api.read($1::jsonb, 'session', NULL)",
                    [{"device": "phone", "role": "head", "cookie_hash": good_cookie}],
                )
            self.assertEqual(e_exp.exception.code, "P0401")

            # Positive: re-opened unexpired session succeeds again (A-07 EXISTS semantics).
            with db.connect(self.admin_dsn) as aconn:
                aconn.execute(
                    "UPDATE app.device_session SET ended_at = NULL, expires_at = '2027-03-08T12:00:00+09:00' "
                    "WHERE device_id = 'phone'"
                )
            res_ok = conn.one(
                "SELECT api.read($1::jsonb, 'session', NULL)",
                [{"device": "phone", "role": "head", "cookie_hash": good_cookie}],
            )[0]
            self.assertEqual(res_ok["device"]["device"], "phone")

    # ---- Gate 3a (R20) ----

    def test_pg_blocks_all_12_shut_actions_even_when_python_bypassed(self) -> None:
        # Give pc keeper role so keeper-only actions reach the action_gate check (not role_denied).
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")
        pc_sess = {"device": "pc", "role": "keeper", "cookie_hash": self.cookies["pc"]}
        ph_sess = {"device": "phone", "role": "head", "cookie_hash": self.cookies["phone"]}

        keeper_actions = {"device_ok", "device_off", "stop", "go_on", "child_delete"}
        self.assertEqual(len(SHUT_ACTIONS), 12)

        with db.connect(self.svc_dsn) as conn:
            # studio_app cannot read or tamper with app.action_gate.
            with self.assertRaises(db.PGError) as e_ag:
                conn.execute("UPDATE app.action_gate SET is_open = true")
            self.assertEqual(e_ag.exception.code, "42501")

            for act in sorted(SHUT_ACTIONS):
                sess = pc_sess if act in keeper_actions else ph_sess
                press = _make_press(f"shut_{act}", act, {})
                with self.subTest(action=act):
                    # Direct api.begin bypassed Python -> must return refused/not_open.
                    bres = conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, press])[0]
                    self.assertEqual(bres.get("status"), "refused", f"api.begin {act}: {bres}")
                    self.assertEqual(bres.get("code"), "not_open", f"api.begin {act}: {bres}")

                    # Direct api.commit bypassed Python -> must raise P0404 not_open.
                    with self.assertRaises(db.PGError) as e_c:
                        conn.query("SELECT api.commit($1::jsonb, $2::jsonb, '{}'::jsonb)", [sess, press])
                    self.assertEqual(e_c.exception.code, "P0404")
                    self.assertIn("not_open", e_c.exception.message)

        # Production startup forbids open_all_actions=True.
        old_env = os.environ.get("STUDIO_ENV")
        os.environ["STUDIO_ENV"] = "production"
        try:
            with self.assertRaises(PermissionError):
                StoreService(self.svc_dsn, open_all_actions=True)
        finally:
            if old_env is None:
                os.environ.pop("STUDIO_ENV", None)
            else:
                os.environ["STUDIO_ENV"] = old_env

    # ---- Gate 3b (R21, A-08) ----

    def test_api_commit_rejects_direct_or_cross_tx_call(self) -> None:
        sess = {"device": "phone", "role": "head", "cookie_hash": self.cookies["phone"]}
        press = _make_press("direct_c1", "child_absent", {"child": "c01", "date": "2027-02-08", "who_said": "mother"})
        rows = {
            "day_change": [{"day": "2027-02-08", "child": "c01", "aspect": "presence", "value": "absent", "who_said": "mother"}],
            "day_version": [{"day": "2027-02-08", "expected_day_version": 0}],
            "_answer": {"press": "direct_c1", "result": "done", "day": 1},
            "_meta": {"date": "2027-02-08", "child": "c01"},
        }

        with db.connect(self.svc_dsn) as conn:
            # 1. Direct api.commit without api.begin -> P0409 begin_required.
            with self.assertRaises(db.PGError) as e_dir:
                conn.query("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press, rows])
            self.assertEqual(e_dir.exception.code, "P0409")
            self.assertIn("begin_required", e_dir.exception.message)

            # 2. Cross-transaction api.begin (tx1) -> api.commit (tx2) -> P0409 begin_required.
            with conn.tx():
                bres = conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, press])[0]
                self.assertEqual(bres["status"], "new")
            with self.assertRaises(db.PGError) as e_xtx:
                with conn.tx():
                    conn.query("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press, rows])
            self.assertEqual(e_xtx.exception.code, "P0409")
            self.assertIn("begin_required", e_xtx.exception.message)

            # 3. Same-tx mismatched press_id or action -> P0409 begin_required.
            with self.assertRaises(db.PGError) as e_mis:
                with conn.tx():
                    conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, press])
                    other_press = dict(press, press="forged_press_id")
                    conn.query("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, other_press, rows])
            self.assertEqual(e_mis.exception.code, "P0409")
            self.assertIn("begin_required", e_mis.exception.message)

            # 4. Positive: matching same-tx api.begin -> api.commit succeeds; second commit in same tx fails.
            with conn.tx():
                bres = conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, press])[0]
                self.assertEqual(bres["status"], "new")
                cres = conn.one("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press, rows])[0]
                self.assertEqual(cres["status"], "committed")
                press2 = dict(press, press="second_in_same_tx")
                with self.assertRaises(db.PGError) as e_reuse:
                    conn.query("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press2, rows])
                self.assertEqual(e_reuse.exception.code, "P0409")

    def test_day_freeze_writes_press_audit_and_rejects_stale_version(self) -> None:
        svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=self.cookies)
        try:
            # First press bumps day_version for 2027-02-08 to 1.
            st, ans = svc.request(
                "phone",
                "POST",
                "/api/press",
                _make_press("df_p1", "child_absent", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="none"),
            )
            self.assertEqual((st, ans["result"]), (200, "done"), ans)

            # Positive: freeze_day writes app.day_record with non-NULL trigger_press_id backed by app.press audit row.
            fr = svc.freeze_day("phone", "2027-02-08")
            self.assertEqual(fr["day"], "2027-02-08")
            self.assertEqual(fr["version"], 1)

            with db.connect(self.admin_dsn) as conn:
                dr_row = conn.one(
                    "SELECT version, day_version, trigger_press_id FROM app.day_record "
                    "WHERE day = '2027-02-08' ORDER BY version DESC LIMIT 1"
                )
                self.assertIsNotNone(dr_row)
                self.assertEqual(dr_row[0], 1)
                self.assertEqual(dr_row[1], 1)
                self.assertIsNotNone(dr_row[2], "day_record.trigger_press_id must not be NULL")
                audit_press = conn.one("SELECT action, result FROM app.press WHERE id = $1", [dr_row[2]])
                self.assertEqual(audit_press, ("day_freeze", "done"))

            # Negative: attempting day_freeze with stale day_version (0 when current is 1) fails P0409.
            sess = {"device": "phone", "role": "head", "cookie_hash": self.cookies["phone"]}
            stale_press = {"press": "freeze_stale_01", "action": "day_freeze", "input": {"date": "2027-02-08"}}
            stale_rows = {
                "day_record": [{
                    "day": "2027-02-08",
                    "day_version": 0,
                    "expected_day_version": 0,
                    "rules_version": "rules-v2",
                    "snapshot": {"date": "2027-02-08", "runs": []},
                    "misses": [],
                }]
            }
            with db.connect(self.svc_dsn) as conn:
                with self.assertRaises(db.PGError) as e_stale:
                    with conn.tx():
                        conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, stale_press])
                        conn.one("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, stale_press, stale_rows])
                self.assertEqual(e_stale.exception.code, "P0409")
                self.assertIn("stale_day_version", e_stale.exception.message)
        finally:
            svc.close()

    def test_api_commit_rejects_stale_per_row_day_version(self) -> None:
        svc = StoreService(self.svc_dsn, schema=self.schema, device_cookies=self.cookies)
        try:
            st, ans = svc.request(
                "phone",
                "POST",
                "/api/press",
                _make_press("dv_p1", "child_absent", {"child": "c01", "date": "2027-02-08", "who_said": "mother"}, was="none"),
            )
            self.assertEqual((st, ans["result"]), (200, "done"), ans)
        finally:
            svc.close()

        # Current day_version for 2027-02-08 is now 1; sending expected_day_version=0 must fail P0409.
        sess = {"device": "phone", "role": "head", "cookie_hash": self.cookies["phone"]}
        press = _make_press("dv_stale", "child_absent", {"child": "c02", "date": "2027-02-08", "who_said": "mother"})
        stale_rows = {
            "day_change": [{"day": "2027-02-08", "child": "c02", "aspect": "presence", "value": "absent", "who_said": "mother", "expected_day_version": 0}],
            "day_version": [{"day": "2027-02-08", "expected_day_version": 0}],
            "_answer": {"press": "dv_stale", "result": "done", "day": 1},
            "_meta": {"date": "2027-02-08", "child": "c02"},
        }
        with db.connect(self.svc_dsn) as conn:
            with self.assertRaises(db.PGError) as e_dv:
                with conn.tx():
                    conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, press])
                    conn.one("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press, stale_rows])
            self.assertEqual(e_dv.exception.code, "P0409")
            self.assertIn("stale_day_version", e_dv.exception.message)

    # ---- Gate 4 (R22) ----

    def test_prod_migrations_contain_no_test_clock(self) -> None:
        mig_dir = REPO_ROOT / "db" / "migrations"
        for sql_file in sorted(mig_dir.glob("*.sql")):
            text = sql_file.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"test_clock", text, re.IGNORECASE),
                f"production migration {sql_file.name} must not reference test_clock",
            )

        # Fresh PG cluster with ONLY production migrations (no test_clock fixture) has NO app.test_clock table.
        fresh = Cluster()
        try:
            fresh_dsn = fresh.start()
            apply_migration(fresh_dsn)
            with db.connect(fresh_dsn) as conn:
                reg = conn.one("SELECT to_regclass('app.test_clock')")[0]
                self.assertIsNone(reg, "production 002_van.sql must not create app.test_clock")
                db_now = conn.one("SELECT app._db_now()")[0]
                self.assertIsNotNone(db_now)
                del_open = conn.one("SELECT app._deletion_open()")[0]
                self.assertFalse(del_open)
        finally:
            fresh.stop()

    # ---- Gate 5 (R23) ----

    def test_must_not_undo_rollback_leaves_zero_phantom_records(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        mnu = self.tmp_dir / "mnu_rollback.jsonl"
        if mnu.exists():
            mnu.unlink()
        init_must_not_undo(mnu)

        # Grant host word for c01, then force api.commit to fail/rollback inside PG.
        with db.connect(self.admin_dsn) as conn, conn.tx():
            conn.one(
                "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                [{"host": True}, {"press": "hw_rb", "action": "host_word"}, {"action": "child_delete", "target": "c01"}],
            )

        class FailCommitConn:
            def __init__(self, inner: db.PGConn) -> None:
                self._inner = inner

            def execute(self, sql: str, params: list | None = None):
                if sql.strip().upper() == "COMMIT":
                    raise db.PGError("40001", "simulated_serialization_failure")
                return self._inner.execute(sql, params)

            def one(self, sql: str, params: list | None = None):
                return self._inner.one(sql, params)

            def query(self, sql: str, params: list | None = None):
                return self._inner.query(sql, params)

            def close(self) -> None:
                self._inner.close()

        svc = StoreService(
            self.svc_dsn,
            schema=self.schema,
            must_not_undo_path=mnu,
            deletion_open=True,
            open_all_actions=True,
            device_cookies=self.cookies,
            conn_factory=lambda d: FailCommitConn(db.connect(d)),
        )
        try:
            with self.assertRaises(db.PGError):
                svc.request(
                    "pc",
                    "POST",
                    "/api/press",
                    _make_press("del_rb_1", "child_delete", {"child": "c01"}, was=None),
                    role="keeper",
                )
        finally:
            svc.close()

        # Verify ZERO phantom entries on disk AND ZERO rows in app.must_not_undo_log AND child c01 still intact!
        dels, cuts, stop = read_must_not_undo(mnu)
        self.assertEqual(dels, [])
        self.assertEqual(cuts, [])
        self.assertIsNone(stop)
        with db.connect(self.admin_dsn) as conn:
            cnt_log = conn.one("SELECT count(*) FROM app.must_not_undo_log")[0]
            self.assertEqual(cnt_log, 0)
            c_del = conn.one("SELECT deleted_at FROM app.child WHERE id = 'c01'")[0]
            self.assertIsNone(c_del)

    def test_must_not_undo_commit_fsyncs_before_200_and_survives_older_backup_restore(self) -> None:
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET person_id = 'u02' WHERE id = 'pc'")
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        mnu = self.tmp_dir / "mnu_durable.jsonl"
        if mnu.exists():
            mnu.unlink()
        init_must_not_undo(mnu)

        # Take an older PG backup BEFORE child_delete / device_off / stop.
        backup_sql = self.tmp_dir / "before_mnu.sql"
        _dump_db_sql(self.cluster, backup_sql)

        # Grant host word for c01.
        with db.connect(self.admin_dsn) as conn, conn.tx():
            conn.one(
                "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                [{"host": True}, {"press": "hw_dur", "action": "host_word"}, {"action": "child_delete", "target": "c01"}],
            )

        svc = StoreService(
            self.svc_dsn,
            schema=self.schema,
            must_not_undo_path=mnu,
            deletion_open=True,
            open_all_actions=True,
            device_cookies=self.cookies,
        )
        try:
            # 1. Commit child_delete -> MUST fsync to mnu and stamp synced_at BEFORE returning HTTP 200.
            st, ans = svc.request(
                "pc",
                "POST",
                "/api/press",
                _make_press("del_dur_1", "child_delete", {"child": "c01"}, was=None),
                role="keeper",
            )
            self.assertEqual((st, ans["result"]), (200, "done"))

            # Verify both PG app.must_not_undo_log (synced_at IS NOT NULL) and disk JSONL immediately.
            dels, cuts, stop = read_must_not_undo(mnu)
            self.assertIn("c01", dels)
            with db.connect(self.admin_dsn) as conn:
                row = conn.one("SELECT kind, synced_at FROM app.must_not_undo_log WHERE press_id = 'del_dur_1'")
                self.assertEqual(row[0], "delete")
                self.assertIsNotNone(row[1])
                # Append-only: studio_app cannot UPDATE or DELETE app.must_not_undo_log.
            with db.connect(self.svc_dsn) as sconn:
                with self.assertRaises(db.PGError) as e_del:
                    sconn.execute("DELETE FROM app.must_not_undo_log")
                self.assertEqual(e_del.exception.code, "42501")

            # 2. If post-commit fsync fails (e.g. unwritable/missing path), MUST raise OutcomeUnknown (503), NOT 200!
            broken_mnu = self.tmp_dir / "missing_dir" / "mnu.jsonl"
            svc_fail = StoreService(
                self.svc_dsn,
                schema=self.schema,
                must_not_undo_path=broken_mnu,
                deletion_open=True,
                open_all_actions=True,
                device_cookies=self.cookies,
            )
            try:
                with self.assertRaises(OutcomeUnknown):
                    svc_fail.request(
                        "pc",
                        "POST",
                        "/api/press",
                        _make_press("stop_fail_sync", "stop", {"level": "all", "reason": "incident"}, was=False),
                        role="keeper",
                    )
            finally:
                svc_fail.close()

            # PG holds the unsynced stop row and disk mnu does NOT have it yet.
            _, _, stop_before_restart = read_must_not_undo(mnu)
            self.assertIsNone(stop_before_restart)
            with db.connect(self.admin_dsn) as conn:
                unsynced = conn.one(
                    "SELECT count(*) FROM app.must_not_undo_log WHERE press_id = 'stop_fail_sync' AND synced_at IS NULL"
                )[0]
                self.assertEqual(unsynced, 1)

            # Simulating restart: creating a new StoreService with the healthy mnu path MUST replay
            # unsynced rows on startup BEFORE any press arrives, and subsequent syncs are idempotent (R23).
            restarted_svc = StoreService(
                self.svc_dsn,
                schema=self.schema,
                must_not_undo_path=mnu,
                deletion_open=True,
                open_all_actions=True,
                device_cookies=self.cookies,
            )
            try:
                _, _, stop_after_restart = read_must_not_undo(mnu)
                self.assertIsNotNone(stop_after_restart)
                self.assertTrue(stop_after_restart["active"])
                with db.connect(self.admin_dsn) as conn:
                    unsynced_after = conn.one(
                        "SELECT count(*) FROM app.must_not_undo_log WHERE press_id = 'stop_fail_sync' AND synced_at IS NULL"
                    )[0]
                    self.assertEqual(unsynced_after, 0)
                entries_before = read_entries(mnu)
                # Re-running sync is idempotent (0 new lines).
                self.assertEqual(restarted_svc.sync_pending_must_not_undo(press_id="replay2"), 0)
                self.assertEqual(len(read_entries(mnu)), len(entries_before))
            finally:
                restarted_svc.close()
        finally:
            svc.close()

        # 3. Restore the OLDER backup (where c01 was NOT deleted and stop was NOT active) -> replay mnu tombstones!
        _restore_db_sql(self.cluster, backup_sql)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        dels, cuts, stop_st = read_must_not_undo(mnu)
        self.assertIn("c01", dels)
        self.assertIsNotNone(stop_st)
        self.assertTrue(stop_st["active"])

        payload: dict[str, Any] = {"deletions": dels, "cut_offs": cuts, "stop": stop_st}
        with db.connect(self.host_dsn) as conn, conn.tx():
            rres = conn.one(
                "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                [{"host": True}, {"press": "host_restore_begins", "action": "host_restore_begins"}, payload],
            )[0]
        self.assertGreaterEqual(int(rres["gen"]), 2)

        with db.connect(self.admin_dsn) as conn:
            c_del_at = conn.one("SELECT deleted_at FROM app.child WHERE id = 'c01'")[0]
            self.assertIsNotNone(c_del_at, "deleted child must NOT resurrect after older backup restore")
            stop_now = conn.one("SELECT active, level FROM app.stop ORDER BY seq DESC LIMIT 1")
            self.assertEqual(stop_now, (True, "all"))

        # 4. When studio/app_host.py exists (PR #19/#20), verify _env_dsn default and copy_place sync on host_stop/host_go_on.
        if (REPO_ROOT / "studio" / "app_host.py").is_file():
            from studio import app_host

            old_db_url = os.environ.pop("DATABASE_URL", None)
            try:
                self.assertEqual(app_host._env_dsn(), app_host.DEFAULT_HOST_DSN)
            finally:
                if old_db_url is not None:
                    os.environ["DATABASE_URL"] = old_db_url

            if (REPO_ROOT / "studio" / "copies.py").is_file():
                copy_dir = self.tmp_dir / "copy_place"
                copy_dir.mkdir(exist_ok=True)
                old_cp = os.environ.get("STUDIO_COPY_PLACE")
                os.environ["STUDIO_COPY_PLACE"] = str(copy_dir)
                try:
                    st_go, _ = app_host.host_go_on(self.host_dsn, level="all", reason="done", must_not_undo_path=mnu)
                    self.assertEqual(st_go, 200)
                    copy_mnu = copy_dir / "must-not-undo.jsonl"
                    self.assertTrue(copy_mnu.is_file(), "host_go_on must sync must-not-undo to STUDIO_COPY_PLACE")
                    _, _, copy_stop = read_must_not_undo(copy_mnu)
                    self.assertIsNone(copy_stop)
                finally:
                    if old_cp is None:
                        os.environ.pop("STUDIO_COPY_PLACE", None)
                    else:
                        os.environ["STUDIO_COPY_PLACE"] = old_cp
            else:
                st_go, _ = app_host.host_go_on(self.host_dsn, level="all", reason="done", must_not_undo_path=mnu)
                self.assertEqual(st_go, 200)
                _, _, host_stop = read_must_not_undo(mnu)
                self.assertIsNone(host_stop)
