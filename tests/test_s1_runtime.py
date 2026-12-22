import copy, json, os, secrets, threading, unittest, uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from studio.db import PGError, connect
from studio.model.compile_pg import compile_pg, sign_token
from studio.model.replay import run_replay
from studio.model.validate import validate_replay_coverage

ROOT = Path(__file__).resolve().parent.parent
MODEL = json.loads((ROOT / "examples" / "civic_club.v1.json").read_text(encoding="utf-8"))
PID_STAFF, PID_HOST = "10000000-0000-0000-0000-000000000001", "10000000-0000-0000-0000-000000000002"
PID_MEM_A, PID_MEM_B, PID_OUT = "10000000-0000-0000-0000-000000000003", "10000000-0000-0000-0000-000000000004", "10000000-0000-0000-0000-000000000005"

def _swap_dsn(dsn: str, db: str, user: str | None = None, pw: str | None = None) -> str:
    u = urlparse(dsn)
    return urlunparse((u.scheme, f"{user or u.username}:{pw if pw is not None else (u.password or '')}@{u.hostname or '127.0.0.1'}:{u.port or 5432}", f"/{db}", u.params, u.query, u.fragment))

def _drop_db(admin_dsn: str, dbname: str):
    with connect(admin_dsn) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()", [dbname])
        c.execute(f'DROP DATABASE IF EXISTS "{dbname}"')

class StudioS1RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_url, cls.dbname = os.environ["DATABASE_URL"], f"s1_rt_{secrets.token_hex(4)}"
        cls.app_pw, cls.key_secret = secrets.token_hex(12), secrets.token_hex(16)
        with connect(cls.admin_url) as c: c.execute(f'CREATE DATABASE "{cls.dbname}"')
        cls.db_admin_url, cls.app_url = _swap_dsn(cls.admin_url, cls.dbname), _swap_dsn(cls.admin_url, cls.dbname, "ont_app", cls.app_pw)
        try:
            with connect(cls.db_admin_url) as c:
                c.exec_script(compile_pg(MODEL))
                c.execute(f"ALTER ROLE ont_app WITH LOGIN PASSWORD '{cls.app_pw}'")
                c.execute("SET ROLE ont_auth_owner")
                c.execute("INSERT INTO ont_auth.signing_keys(kid, secret, active) VALUES ('k1', $1, true)", [cls.key_secret])
                for pid, roles in [(PID_STAFF, ["staff"]), (PID_HOST, ["member"]), (PID_MEM_A, ["member"]), (PID_MEM_B, ["member"]), (PID_OUT, ["member"])]:
                    c.execute("INSERT INTO ont_auth.principals(actor_pid, roles, active) VALUES ($1::uuid, $2::text[], true)", [pid, "{" + ",".join(roles) + "}"])
                c.execute("RESET ROLE")
        except Exception: _drop_db(cls.admin_url, cls.dbname); raise

    @classmethod
    def tearDownClass(cls): _drop_db(cls.admin_url, cls.dbname)

    def _tok(self, pid: str, roles: list[str], secret: str | None = None, org: str = "civic_club", kid: str = "k1") -> str:
        return sign_token(secret or self.key_secret, kid, org, pid, roles)

    def _act(self, conn, tok: str | None, fn: str, params: dict) -> dict:
        with conn.tx():
            if tok is not None: conn.execute("SELECT ont_auth.bind_actor($1)", [tok])
            return conn.one(f"SELECT ont_api.{fn}($1::jsonb)", [params])[0]

    def test_attack_01_temp_table_before_definer(self):
        with connect(self.app_url) as c, c.tx():
            with self.assertRaises(PGError) as e: c.execute("CREATE TEMP TABLE signing_keys(kid text, secret text, active boolean)")
            self.assertEqual(e.exception.code, "42501")
        with connect(self.db_admin_url) as a: a.execute(f'GRANT TEMP ON DATABASE "{self.dbname}" TO ont_app')
        try:  # exp1 defense-in-depth: pg_temp last + qualified names block shadowing even with TEMP
            with connect(self.app_url) as c, c.tx():
                c.exec_script(f"CREATE TEMP TABLE org_config(org_id text); INSERT INTO org_config VALUES ('civic_club'); CREATE TEMP TABLE signing_keys(kid text, secret text, active boolean); INSERT INTO signing_keys VALUES ('k_evil','evil',true); CREATE TEMP TABLE principals(actor_pid uuid, roles text[], active boolean); INSERT INTO principals VALUES ('{PID_OUT}'::uuid, ARRAY['staff'], true); GRANT SELECT ON org_config, signing_keys, principals TO ont_auth_owner;")
                with self.assertRaises(PGError) as e: c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_OUT, ["staff"], "evil", kid="k_evil")])
                self.assertEqual(e.exception.code, "42501")
        finally:
            with connect(self.db_admin_url) as a: a.execute(f'REVOKE TEMP ON DATABASE "{self.dbname}" FROM ont_app')

    def test_attack_02_self_set_identity(self):
        with connect(self.app_url) as c:
            with c.tx():
                c.execute("SELECT set_config('ont.bound', $1, true)", [f"{PID_STAFF}|staff|1|2099-01-01|4102444800|deadbeef"])
                self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0])
                self.assertFalse(c.one("SELECT ont_auth.has_role('staff')")[0])
                self.assertEqual(c.query('SELECT * FROM ont_api."Session"'), [])
                res = c.one("SELECT ont_api.act_ac_create_session($1::jsonb)", [{"title": "Forged", "capacity": 2, "hostActor": PID_HOST}])[0]
                self.assertEqual((res["ok"], res["refused"]), (False, "not_visible"))
            for stmt in ("SET LOCAL ROLE ont_owner", "SET LOCAL ROLE ont_policy_reader", "SET LOCAL ROLE ont_auth_owner", "SELECT * FROM ont_auth.signing_keys", "SELECT * FROM ont_auth.internal_secret"):
                with c.tx():
                    with self.assertRaises(PGError) as e: c.execute(stmt)
                    self.assertEqual(e.exception.code, "42501")

    def test_attack_03_bound_transaction_reused(self):
        with connect(self.app_url) as c:
            self.assertTrue(self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "ReuseSess", "capacity": 3, "hostActor": PID_HOST})["ok"])
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_STAFF, ["staff"])])
                captured = c.one("SELECT current_setting('ont.bound', true)")[0]
                self.assertTrue(captured); self.assertGreaterEqual(len(c.query('SELECT * FROM ont_api."Session"')), 1)
            with c.tx():
                self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0]); self.assertEqual(c.query('SELECT * FROM ont_api."Session"'), [])
            with c.tx():  # Replaying captured valid ont.bound in next TX fails TX-timestamp check
                c.execute("SELECT set_config('ont.bound', $1, true)", [captured])
                self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0]); self.assertFalse(c.one("SELECT ont_auth.has_role('staff')")[0])
                self.assertEqual(c.query('SELECT * FROM ont_api."Session"'), [])
                self.assertEqual(self._act_unbound(c, "act_ac_create_session", {"title": "Replayed", "capacity": 2, "hostActor": PID_HOST})["refused"], "not_visible")
            c.execute("SELECT set_config('ont.bound', $1, false)", [captured])
            with c.tx():
                self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0]); self.assertEqual(c.query('SELECT * FROM ont_api."Session"'), [])

    def _act_unbound(self, conn, fn: str, params: dict) -> dict:
        return conn.one(f"SELECT ont_api.{fn}($1::jsonb)", [params])[0]

    def test_attack_04_mutual_rls_policies(self):  # exp3: two-way Session <-> Enrolment with dual-hat member
        with connect(self.app_url) as c:
            s1 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "MutS1", "capacity": 3, "hostActor": PID_HOST, "staffNote": "N1"})["created_oid"]
            s2 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "MutS2", "capacity": 3, "hostActor": PID_MEM_B, "staffNote": "N2"})["created_oid"]
            e1 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_enrol", {"session": s1, "attendeeActor": PID_MEM_A})["created_oid"]
            e2 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_enrol", {"session": s2, "attendeeActor": PID_HOST})["created_oid"]
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_HOST, ["member"])])
                rows = c.query('SELECT oid, "staffNote" FROM ont_api."Session"')
                enr = {r[0] for r in c.query('SELECT oid FROM ont_api."Enrolment"')}
            self.assertTrue({s1, s2} <= {r[0] for r in rows}); self.assertEqual({r[1] for r in rows}, {None}); self.assertTrue({e1, e2} <= enr)
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_MEM_A, ["member"])])
                sids = {r[0] for r in c.query('SELECT oid FROM ont_api."Session"')}
                self.assertIn(s1, sids); self.assertNotIn(s2, sids)
                self.assertEqual({r[0] for r in c.query('SELECT oid FROM ont_api."Enrolment"')}, {e1})

    def test_attack_05_direct_write_and_append_only(self):
        with connect(self.app_url) as c:
            tok = self._tok(PID_STAFF, ["staff"])
            for sql in (f"INSERT INTO ont_data.ot_session(pr_se_title,pr_se_cap,pr_se_host) VALUES ('X',1,'{PID_HOST}')",
                        "UPDATE ont_data.ot_session SET pr_se_cap = 9", "DELETE FROM ont_data.ot_session", "TRUNCATE ont_data.ot_session",
                        "DELETE FROM ont_data.ot_enrolment", "DELETE FROM ont_data.ot_session__pp_staff_only",
                        "DELETE FROM ont_data.action_log", "TRUNCATE ont_data.action_log", "DELETE FROM ont_data.action_refusals",
                        f'INSERT INTO ont_api."Session"(title,capacity,"hostActor") VALUES (\'X\',1,\'{PID_HOST}\')'):
                with c.tx():
                    c.execute("SELECT ont_auth.bind_actor($1)", [tok])
                    with self.assertRaises(PGError) as e: c.execute(sql)
                    self.assertIn(e.exception.code, ("42501", "55000"))
        with connect(self.db_admin_url) as a:
            for sql in ("UPDATE ont_data.action_log SET action_type='x'", "DELETE FROM ont_data.action_log", "TRUNCATE ont_data.action_log CASCADE"):
                with a.tx():
                    with self.assertRaises(PGError) as e: a.execute(sql)
                    self.assertEqual(e.exception.code, "42501")
        m2 = copy.deepcopy(MODEL); m2["object_types"]["ot_session"]["append_only"] = True; m2["action_types"].pop("ac_change_cap")
        for g in m2["grants"]: g["actions"] = [x for x in g["actions"] if x != "ac_change_cap"]
        db2 = f"s1_ao_{secrets.token_hex(4)}"
        with connect(self.admin_url) as a: a.execute(f'CREATE DATABASE "{db2}"')
        try:
            with connect(_swap_dsn(self.admin_url, db2)) as a:
                a.exec_script(compile_pg(m2))
                for sql in ("UPDATE ont_data.ot_session SET pr_se_cap=2", "DELETE FROM ont_data.ot_session", "TRUNCATE ont_data.ot_session CASCADE"):
                    with a.tx():
                        with self.assertRaises(PGError) as e: a.execute(sql)
                        self.assertEqual(e.exception.code, "42501")
        finally: _drop_db(self.admin_url, db2)

    def test_attack_06_hidden_value_in_unique_check_refusals_log(self):
        cn, ct = "CANARY_SECRET_NOTE_987654", "CANARY_HIDDEN_TITLE_54321"
        with connect(self.app_url) as c:
            ok = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": ct, "capacity": 2, "hostActor": PID_HOST, "staffNote": cn})
            dup = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": ct, "capacity": 2, "hostActor": PID_HOST, "staffNote": cn})
            bad = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "BadCap", "capacity": 0, "hostActor": PID_HOST, "staffNote": cn})
            self.assertTrue(ok["ok"]); self.assertEqual((dup["ok"], dup["refused"]), (False, "rule")); self.assertEqual((bad["ok"], bad["refused"]), (False, "invalid"))
            for blob in (json.dumps(ok), json.dumps(dup), json.dumps(bad)): self.assertNotIn(cn, blob)
            self.assertNotIn(ct, json.dumps(dup))
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_HOST, ["member"])])
                self.assertNotIn(cn, json.dumps(c.query('SELECT * FROM ont_api."Session"')))
        with connect(self.db_admin_url) as a:
            for tbl in ("ont_data.action_log", "ont_data.log_payload", "ont_data.action_refusals"):
                dump = json.dumps(a.query(f"SELECT row_to_json(t)::text FROM {tbl} t"))
                self.assertNotIn(cn, dump, f"canary in {tbl}")
                if tbl == "ont_data.action_refusals": self.assertNotIn(ct, dump)

    def test_attack_07_wrong_uuid_against_hidden_uuid(self):
        with connect(self.app_url) as c:
            s_hid = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "HiddenSess", "capacity": 2, "hostActor": PID_HOST})["created_oid"]
            e_hid = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_enrol", {"session": s_hid, "attendeeActor": PID_MEM_A})["created_oid"]
            u_wrong, tok = str(uuid.uuid4()), self._tok(PID_OUT, ["member"])
            for fn, ph, pb in [("act_ac_enrol", {"session": s_hid, "attendeeActor": PID_OUT}, {"session": u_wrong, "attendeeActor": PID_OUT}),
                               ("act_ac_change_cap", {"session": s_hid, "capacity": 5}, {"session": u_wrong, "capacity": 5}),
                               ("act_ac_cancel", {"enrolment": e_hid}, {"enrolment": u_wrong}),
                               ("act_ac_delete_enrol", {"enrolment": e_hid}, {"enrolment": u_wrong})]:
                rh, rb = self._act(c, tok, fn, ph), self._act(c, tok, fn, pb)
                self.assertEqual(rh, rb); self.assertEqual((rh["ok"], rh["refused"]), (False, "not_visible"))

    def test_08_unique_and_lock_race(self):
        with connect(self.app_url) as c:
            s_race = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "RaceSess", "capacity": 1, "hostActor": PID_HOST})["created_oid"]
            e_dup = self._act(c, self._tok(PID_HOST, ["member"]), "act_ac_enrol", {"session": s_race, "attendeeActor": PID_MEM_A})
            self.assertTrue(e_dup["ok"])
            self.assertTrue(self._act(c, self._tok(PID_MEM_A, ["member"]), "act_ac_cancel", {"enrolment": e_dup["created_oid"]})["ok"])
            self.assertEqual(self._act(c, self._tok(PID_HOST, ["member"]), "act_ac_enrol", {"session": s_race, "attendeeActor": PID_MEM_A})["refused"], "rule")
            self.assertTrue(self._act(c, self._tok(PID_MEM_A, ["member"]), "act_ac_delete_enrol", {"enrolment": e_dup["created_oid"]})["ok"])
        n, race_pids = 8, [str(uuid.uuid4()) for _ in range(8)]
        with connect(self.db_admin_url) as a:
            a.execute("SET ROLE ont_auth_owner")
            for rp in race_pids: a.execute("INSERT INTO ont_auth.principals(actor_pid, roles, active) VALUES ($1::uuid, ARRAY['member'], true)", [rp])
            a.execute("RESET ROLE")
        bar, results, errs = threading.Barrier(n), [], []
        def worker(i: int):
            try:
                with connect(self.app_url) as cw, cw.tx():
                    cw.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_STAFF, ["staff"])])
                    bar.wait(timeout=10)
                    results.append(cw.one("SELECT ont_api.act_ac_enrol($1::jsonb)", [{"session": s_race, "attendeeActor": race_pids[i]}])[0])
            except Exception as ex: errs.append(ex)
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in ts: t.start()
        for t in ts: t.join(timeout=20)
        self.assertEqual(errs, [])
        self.assertEqual(sum(1 for r in results if r["ok"]), 1)
        self.assertEqual(sum(1 for r in results if not r["ok"] and r["refused"] == "rule"), n - 1)

    def test_09_replay_runner(self):
        v1 = json.loads((ROOT / "examples" / "replay.v1.json").read_text(encoding="utf-8"))
        validate_replay_coverage(MODEL, v1)
        rep = run_replay(self.admin_url, MODEL, v1, app_pw=self.app_pw)
        self.assertEqual(rep["failed"], [], f"replay failures: {rep['failed']}")
        self.assertGreaterEqual(len(rep["passed"]), 30)
