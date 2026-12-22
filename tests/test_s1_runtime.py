import copy, json, os, secrets, threading, unittest, uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from studio.db import PGError, connect
from studio.model.compile_pg import compile_pg, sign_token
from studio.model.replay import run_replay
from studio.model.validate import validate_replay_coverage
from tests.test_s1_compiler import PROJECT_HUB

ROOT = Path(__file__).resolve().parent.parent
MODEL = json.loads((ROOT / "examples" / "civic_club.v1.json").read_text(encoding="utf-8"))
PID_STAFF, PID_HOST = "10000000-0000-0000-0000-000000000001", "10000000-0000-0000-0000-000000000002"
PID_MEM_A, PID_MEM_B, PID_OUT = "10000000-0000-0000-0000-000000000003", "10000000-0000-0000-0000-000000000004", "10000000-0000-0000-0000-000000000005"

def _swap_dsn(dsn: str, db: str, user: str | None = None, pw: str | None = None) -> str:
    u = urlparse(dsn); return urlunparse((u.scheme, f"{user or u.username}:{pw if pw is not None else (u.password or '')}@{u.hostname or '127.0.0.1'}:{u.port or 5432}", f"/{db}", u.params, u.query, u.fragment))

def _drop_db(admin_dsn: str, dbname: str):
    with connect(admin_dsn) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()", [dbname])
        c.execute(f'DROP DATABASE IF EXISTS "{dbname}"')

def _boot_db(admin_dsn: str, model: dict, principals: list[tuple[str, list[str]]], app_pw: str | None = None):
    db, pw, sec = f"s1_t_{secrets.token_hex(4)}", app_pw or secrets.token_hex(12), secrets.token_hex(16)
    with connect(admin_dsn) as c: c.execute(f'CREATE DATABASE "{db}"')
    adm, app = _swap_dsn(admin_dsn, db), _swap_dsn(admin_dsn, db, "ont_app", pw)
    try:
        with connect(adm) as c:
            c.exec_script(compile_pg(model)); c.execute(f"ALTER ROLE ont_app WITH LOGIN PASSWORD '{pw}'"); c.execute("SET ROLE ont_auth_owner")
            c.execute("INSERT INTO ont_auth.signing_keys(kid, secret, active) VALUES ('k1', $1, true)", [sec])
            for pid, roles in principals: c.execute("INSERT INTO ont_auth.principals(actor_pid, roles, active) VALUES ($1::uuid, $2::text[], true)", [pid, "{" + ",".join(roles) + "}"])
            c.execute("RESET ROLE")
    except Exception: _drop_db(admin_dsn, db); raise
    return db, adm, app, pw, sec

class StudioS1RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_url = os.environ["DATABASE_URL"]
        cls.dbname, cls.db_admin_url, cls.app_url, cls.app_pw, cls.key_secret = _boot_db(
            cls.admin_url, MODEL, [(PID_STAFF, ["staff"]), (PID_HOST, ["member"]), (PID_MEM_A, ["member"]), (PID_MEM_B, ["member"]), (PID_OUT, ["member"])])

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
                self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0]); self.assertFalse(c.one("SELECT ont_auth.has_role('staff')")[0])
                self.assertEqual(c.query('SELECT * FROM ont_api."Session"'), [])
                self.assertEqual(c.one("SELECT ont_api.act_ac_create_session($1::jsonb)", [{"title": "Forged", "capacity": 2, "hostActor": PID_HOST}])[0]["refused"], "not_visible")
            for stmt in ("SET LOCAL ROLE ont_owner", "SET LOCAL ROLE ont_policy_reader", "SET LOCAL ROLE ont_auth_owner", "SELECT * FROM ont_auth.signing_keys", "SELECT * FROM ont_auth.internal_secret"):
                with c.tx():
                    with self.assertRaises(PGError) as e: c.execute(stmt)
                    self.assertEqual(e.exception.code, "42501")

    def test_attack_03_bound_transaction_reused(self):
        with connect(self.app_url) as c:
            self.assertTrue(self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "ReuseSess", "capacity": 3, "hostActor": PID_HOST})["ok"])
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_STAFF, ["staff"])])
                captured = c.one("SELECT current_setting('ont.bound', true)")[0]; self.assertTrue(captured)
                c.execute("SET LOCAL TimeZone = 'Asia/Seoul'; SET LOCAL DateStyle = 'SQL, DMY'")
                self.assertEqual(c.one("SELECT ont_auth.actor_pid()")[0], PID_STAFF)  # UTC timestamp invariant to TZ/DateStyle
            with c.tx():
                c.execute("SET LOCAL TimeZone = 'UTC'"); c.execute("SELECT set_config('ont.bound', $1, true)", [captured])
                self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0]); self.assertEqual(c.query('SELECT * FROM ont_api."Session"'), [])
            c.execute("SELECT set_config('ont.bound', $1, false)", [captured])
            with c.tx(): self.assertIsNone(c.one("SELECT ont_auth.actor_pid()")[0])

    def test_attack_04_mutual_rls_policies(self):  # exp3: two-way Session <-> Enrolment with dual-hat member
        with connect(self.app_url) as c:
            s1 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "MutS1", "capacity": 3, "hostActor": PID_HOST, "staffNote": "N1"})["created_oid"]
            s2 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "MutS2", "capacity": 3, "hostActor": PID_MEM_B, "staffNote": "N2"})["created_oid"]
            e1 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_enrol", {"session": s1, "attendeeActor": PID_MEM_A})["created_oid"]
            e2 = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_enrol", {"session": s2, "attendeeActor": PID_HOST})["created_oid"]
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_HOST, ["member"])])
                rows, enr = c.query('SELECT oid, "staffNote" FROM ont_api."Session"'), {r[0] for r in c.query('SELECT oid FROM ont_api."Enrolment"')}
            self.assertTrue({s1, s2} <= {r[0] for r in rows}); self.assertEqual({r[1] for r in rows}, {None}); self.assertTrue({e1, e2} <= enr)
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_MEM_A, ["member"])])
                self.assertIn(s1, {r[0] for r in c.query('SELECT oid FROM ont_api."Session"')}); self.assertNotIn(s2, {r[0] for r in c.query('SELECT oid FROM ont_api."Session"')})
                self.assertEqual({r[0] for r in c.query('SELECT oid FROM ont_api."Enrolment" WHERE session IN ($1::uuid, $2::uuid)', [s1, s2])}, {e1})

    def test_attack_05_direct_write_and_append_only(self):
        with connect(self.app_url) as c:
            tok = self._tok(PID_STAFF, ["staff"])
            for sql in (f"INSERT INTO ont_data.ot_session(pr_se_title,pr_se_cap,pr_se_host) VALUES ('X',1,'{PID_HOST}')", "UPDATE ont_data.ot_session SET pr_se_cap = 9", "DELETE FROM ont_data.ot_session", "TRUNCATE ont_data.ot_session", "DELETE FROM ont_data.ot_enrolment", "DELETE FROM ont_data.ot_session__pp_staff_only", "DELETE FROM ont_data.action_log", "TRUNCATE ont_data.action_log", "DELETE FROM ont_data.action_refusals", f'INSERT INTO ont_api."Session"(title,capacity,"hostActor") VALUES (\'X\',1,\'{PID_HOST}\')'):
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
        db2, adm2, _, _, _ = _boot_db(self.admin_url, m2, [], self.app_pw)
        try:
            with connect(adm2) as a:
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
            self.assertTrue(ok["ok"]); self.assertEqual(dup["refused"], "rule"); self.assertEqual(bad["refused"], "invalid")
            for b in (json.dumps(ok), json.dumps(dup), json.dumps(bad)): self.assertNotIn(cn, b)
            self.assertNotIn(ct, json.dumps(dup))
        with connect(self.db_admin_url) as a:
            for tbl in ("ont_data.action_log", "ont_data.log_payload", "ont_data.action_refusals"):
                dump = json.dumps(a.query(f"SELECT row_to_json(t)::text FROM {tbl} t"))
                self.assertNotIn(cn, dump)
                if tbl == "ont_data.action_refusals": self.assertNotIn(ct, dump)

    def test_attack_07_wrong_uuid_against_hidden_uuid(self):
        with connect(self.app_url) as c:
            s_hid = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "HiddenSess", "capacity": 2, "hostActor": PID_HOST})["created_oid"]
            e_hid = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_enrol", {"session": s_hid, "attendeeActor": PID_MEM_A})["created_oid"]
            u_wrong, tok = str(uuid.uuid4()), self._tok(PID_OUT, ["member"])
            for fn, ph, pb in [("act_ac_enrol", {"session": s_hid, "attendeeActor": PID_OUT}, {"session": u_wrong, "attendeeActor": PID_OUT}), ("act_ac_change_cap", {"session": s_hid, "capacity": 5}, {"session": u_wrong, "capacity": 5}), ("act_ac_cancel", {"enrolment": e_hid}, {"enrolment": u_wrong}), ("act_ac_delete_enrol", {"enrolment": e_hid}, {"enrolment": u_wrong})]:
                rh, rb = self._act(c, tok, fn, ph), self._act(c, tok, fn, pb)
                self.assertEqual(rh, rb); self.assertEqual((rh["ok"], rh["refused"]), (False, "not_visible"))

    def test_08_unique_and_lock_race(self):
        with connect(self.app_url) as c:
            s_race = self._act(c, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "RaceSess", "capacity": 1, "hostActor": PID_HOST})["created_oid"]
            e_dup = self._act(c, self._tok(PID_HOST, ["member"]), "act_ac_enrol", {"session": s_race, "attendeeActor": PID_MEM_A})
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
                    cw.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_STAFF, ["staff"])]); bar.wait(timeout=10)
                    results.append(cw.one("SELECT ont_api.act_ac_enrol($1::jsonb)", [{"session": s_race, "attendeeActor": race_pids[i]}])[0])
            except Exception as ex: errs.append(ex)
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]; [t.start() for t in ts]; [t.join(timeout=20) for t in ts]
        self.assertEqual(errs, []); self.assertEqual(sum(1 for r in results if r["ok"]), 1); self.assertEqual(sum(1 for r in results if not r["ok"] and r["refused"] == "rule"), n - 1)

    def test_09_replay_runner_and_strict_failure(self):
        v1 = json.loads((ROOT / "examples" / "replay.v1.json").read_text(encoding="utf-8"))
        validate_replay_coverage(MODEL, v1)
        rep = run_replay(self.admin_url, MODEL, v1, app_pw=self.app_pw)
        self.assertEqual(rep["failed"], [], f"replay failures: {rep['failed']}")
        self.assertEqual(len(rep["passed"]), 43)
        # Prove runner catches a wrong direct_write refusal word and wrong read answer
        bad = {"format": "studio-replay/v1", "seed": v1["seed"], "cases": [
            {"id": "bad_dw", "rules": [7], "why": "wrong expected word", "steps": [{"caller": "sam", "op": "direct_write", "type": "Session", "kind": "delete", "expect": {"refused": "rule"}}]},
            {"id": "bad_rd", "rules": [8], "why": "wrong rows", "steps": [{"caller": "sam", "op": "read", "type": "Session", "expect": {"rows": []}}]},
        ]}
        brep = run_replay(self.admin_url, MODEL, bad, app_pw=self.app_pw)
        self.assertEqual({f["id"] for f in brep["failed"]}, {"bad_dw", "bad_rd"})

    def test_10_repeatable_read_isolation_attack(self):
        # Exact sequence from review Part 1/2/4 Finding 1: REPEATABLE READ snapshot must be refused by locked actions
        with connect(self.app_url) as c1, connect(self.app_url) as c2:
            s_iso = self._act(c1, self._tok(PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "IsoSess", "capacity": 1, "hostActor": PID_HOST})["created_oid"]
            htok = self._tok(PID_HOST, ["member"])
            c1.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
            try:
                c1.execute("SELECT ont_auth.bind_actor($1)", [htok])
                c1.query('SELECT * FROM ont_api."Session"')  # fixes T1 snapshot before T2 enrols
                r2 = self._act(c2, htok, "act_ac_enrol", {"session": s_iso, "attendeeActor": PID_MEM_A})
                self.assertTrue(r2["ok"])
                r1 = c1.one("SELECT ont_api.act_ac_enrol($1::jsonb)", [{"session": s_iso, "attendeeActor": PID_MEM_B}])[0]
                self.assertEqual((r1["ok"], r1["refused"], r1["code"]), (False, "rule", "isolation_not_read_committed"))
                r1c = c1.one("SELECT ont_api.act_ac_change_cap($1::jsonb)", [{"session": s_iso, "capacity": 1}])[0]
                self.assertEqual(r1c["code"], "isolation_not_read_committed")
            finally: c1.execute("ROLLBACK")
            with c2.tx():
                c2.execute("SELECT ont_auth.bind_actor($1)", [self._tok(PID_STAFF, ["staff"])])
                enr = c2.query('SELECT oid FROM ont_api."Enrolment" WHERE session = $1::uuid', [s_iso])
            self.assertEqual(len(enr), 1)

    def test_11_sibling_rls_none_null_log_payload_and_changed_policies(self):
        # (a) Member added to pp_staff_only must NOT leak hidden sessions via direct SELECT on sibling table
        m_pp = copy.deepcopy(MODEL); m_pp["object_types"]["ot_session"]["property_policies"]["pp_staff_only"]["policy"]["any"].append({"role": "member"})
        db, adm, app, _, sec = _boot_db(self.admin_url, m_pp, [(PID_STAFF, ["staff"]), (PID_HOST, ["member"]), (PID_OUT, ["member"])], self.app_pw)
        try:
            with connect(app) as c:
                s1 = self._act(c, sign_token(sec, "k1", "civic_club", PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "S_vis", "capacity": 2, "hostActor": PID_HOST, "staffNote": "NOTE_HOST"})["created_oid"]
                self._act(c, sign_token(sec, "k1", "civic_club", PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "S_hid", "capacity": 2, "hostActor": PID_STAFF, "staffNote": "NOTE_SECRET"})
                with c.tx():
                    c.execute("SELECT ont_auth.bind_actor($1)", [sign_token(sec, "k1", "civic_club", PID_HOST, ["member"])])
                    self.assertEqual(c.query('SELECT pr_se_oid, pr_se_note FROM ont_data."ot_session__pp_staff_only"'), [(s1, "NOTE_HOST")])
                with c.tx():
                    c.execute("SELECT ont_auth.bind_actor($1)", [sign_token(sec, "k1", "civic_club", PID_OUT, ["member"])])
                    self.assertEqual(c.query('SELECT pr_se_oid, pr_se_note FROM ont_data."ot_session__pp_staff_only"'), [])
        finally: _drop_db(self.admin_url, db)
        # (a2) Emptying member read grant on ot_session blocks sibling table even when member is in pp_staff_only
        m_nrd = copy.deepcopy(m_pp); m_nrd["grants"][1]["read"] = ["ot_enrolment"]
        dbn, _, appn, _, secn = _boot_db(self.admin_url, m_nrd, [(PID_STAFF, ["staff"]), (PID_HOST, ["member"])], self.app_pw)
        try:
            with connect(appn) as c:
                self._act(c, sign_token(secn, "k1", "civic_club", PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "S_nrd", "capacity": 2, "hostActor": PID_HOST, "staffNote": "NOTE_NRD"})
                with c.tx():
                    c.execute("SELECT ont_auth.bind_actor($1)", [sign_token(secn, "k1", "civic_club", PID_HOST, ["member"])])
                    self.assertEqual(c.query('SELECT * FROM ont_data."ot_session__pp_staff_only"'), [])
        finally: _drop_db(self.admin_url, dbn)
        # (b) Changed policy replay: drop attendee path clause -> active attendee sees 0 sessions; also empty member read grant -> sibling returns 0
        m_tight = copy.deepcopy(MODEL); m_tight["object_types"]["ot_session"]["object_policy"]["any"].pop(2)
        s_oid, e_oid = "20000000-0000-0000-0000-000000000001", "20000000-0000-0000-0000-000000000002"
        rep_t = run_replay(self.admin_url, m_tight, {"format": "studio-replay/v1", "seed": {"actors": {"st": {"pid": PID_STAFF, "roles": ["staff"]}, "ho": {"pid": PID_HOST, "roles": ["member"]}, "at": {"pid": PID_MEM_A, "roles": ["member"]}}, "objects": {"Session": [{"oid": s_oid, "title": "T1", "capacity": 2, "hostActor": "ho", "staffNote": "N"}], "Enrolment": [{"oid": e_oid, "session": s_oid, "attendeeActor": "at", "status": "active"}]}}, "cases": [{"id": "no_path", "rules": [9], "why": "tightened policy hides session from attendee", "steps": [{"caller": "at", "op": "read", "type": "Session", "expect": {"rows": []}}, {"caller": "ho", "op": "read", "type": "Session", "expect": {"rows": [{"oid": s_oid, "title": "T1", "capacity": 2, "hostActor": "ho", "staffNote": None}]}}]}]}, app_pw=self.app_pw)
        self.assertEqual(rep_t["failed"], [])
        # (c) Fail-closed `none` on NULL property & log_payload read-grant check
        m_nn = copy.deepcopy(MODEL); m_nn["object_types"]["ot_session"]["properties"]["pr_se_tag"] = {"api_name": "tag", "type": "string", "max_bytes": 40, "required": False, "status": "active"}
        m_nn["action_types"]["ac_change_cap"]["submission_criteria"].append({"code": "not_blocked", "view": "as_caller", "none": [{"eq": ["$session.pr_se_tag", "blocked"]}]})
        m_nn["roles"].append("auditor"); m_nn["grants"].append({"role": "auditor", "metadata": True, "read": [], "actions": [], "action_log_read": True})
        db3, adm3, app3, _, sec3 = _boot_db(self.admin_url, m_nn, [(PID_STAFF, ["staff"]), (PID_HOST, ["member"]), (PID_OUT, ["auditor"])], self.app_pw)
        try:
            with connect(app3) as c:
                s_null = self._act(c, sign_token(sec3, "k1", "civic_club", PID_STAFF, ["staff"]), "act_ac_create_session", {"title": "NullTag", "capacity": 2, "hostActor": PID_HOST})["created_oid"]
                res = self._act(c, sign_token(sec3, "k1", "civic_club", PID_STAFF, ["staff"]), "act_ac_change_cap", {"session": s_null, "capacity": 3})
                self.assertEqual((res["ok"], res["code"]), (False, "not_blocked"))  # NULL fails closed in none!
                with c.tx():
                    c.execute("SELECT ont_auth.bind_actor($1)", [sign_token(sec3, "k1", "civic_club", PID_OUT, ["auditor"])])
                    self.assertEqual(c.query("SELECT * FROM ont_api.log_payload"), [])  # auditor lacks Session read grant
        finally: _drop_db(self.admin_url, db3)

    def test_12_unicode_titles_and_lock_timeout(self):
        with connect(self.app_url) as c:
            stok = self._tok(PID_STAFF, ["staff"])
            for invis in ("", "   ", "\u00a0", "\u200b", "\u2060", "\u200e", "\u00ad", "\u3164", "\u2800", "\u0007", "\u0301"):
                r = self._act(c, stok, "act_ac_create_session", {"title": invis, "capacity": 2, "hostActor": PID_HOST})
                self.assertEqual((r["ok"], r["refused"]), (False, "invalid"), f"should reject {invis!r}")
            for vis in ("가나다", "中文", "★", "1"):
                self.assertTrue(self._act(c, stok, "act_ac_create_session", {"title": vis, "capacity": 2, "hostActor": PID_HOST})["ok"])
            s_lk = self._act(c, stok, "act_ac_create_session", {"title": "LockTmo", "capacity": 2, "hostActor": PID_HOST})["created_oid"]
            with connect(self.db_admin_url) as holder:
                holder.execute("BEGIN")
                try:
                    holder.execute('SELECT 1 FROM ont_data."ot_session" WHERE "pr_se_oid" = $1::uuid FOR UPDATE', [s_lk])
                    rt = self._act(c, stok, "act_ac_enrol", {"session": s_lk, "attendeeActor": PID_MEM_A})
                    self.assertEqual((rt["ok"], rt["refused"], rt["code"]), (False, "rule", "lock_timeout"))
                finally: holder.execute("ROLLBACK")
            with c.tx():
                c.execute("SELECT ont_auth.bind_actor($1)", [stok])
                self.assertTrue(any(r[0] == "lock_timeout" for r in c.query("SELECT code FROM ont_api.action_refusals")))

    def test_13_second_example_three_types_two_hop_path(self):
        w1, w2, t1, t2, a1 = "30000000-0000-0000-0000-000000000001", "30000000-0000-0000-0000-000000000002", "30000000-0000-0000-0000-000000000011", "30000000-0000-0000-0000-000000000012", "30000000-0000-0000-0000-000000000021"
        rep_spec = {
            "format": "studio-replay/v1",
            "seed": {
                "actors": {"dir": {"pid": PID_STAFF, "roles": ["director"]}, "l1": {"pid": PID_HOST, "roles": ["lead"]}, "l2": {"pid": PID_MEM_B, "roles": ["lead"]}, "an": {"pid": PID_MEM_A, "roles": ["analyst"]}, "an2": {"pid": PID_OUT, "roles": ["analyst"]}},
                "objects": {
                    "Workspace": [{"oid": w1, "name": "Alpha", "ownerActor": "l1", "budgetNote": "B1"}, {"oid": w2, "name": "Beta", "ownerActor": "l2", "budgetNote": "B2"}],
                    "Task": [{"oid": t1, "workspace": w1, "label": "T1", "slotLimit": 1}, {"oid": t2, "workspace": w2, "label": "T2", "slotLimit": 2}],
                    "Assignment": [{"oid": a1, "task": t1, "assigneeActor": "an", "state": "open"}],
                },
            },
            "cases": [
                {"id": "two_hop_vis_and_revoke", "rules": [1], "why": "2-hop reverse & forward paths + close revokes visibility", "forbid": ["B2"], "steps": [
                    {"caller": "an", "op": "read", "type": "Workspace", "expect": {"rows": [{"oid": w1, "name": "Alpha", "ownerActor": "l1", "budgetNote": None}]}},
                    {"caller": "l1", "op": "read", "type": "Workspace", "expect": {"rows": [{"oid": w1, "name": "Alpha", "ownerActor": "l1", "budgetNote": "B1"}]}},
                    {"caller": "l1", "op": "read", "type": "Assignment", "expect": {"rows": [{"oid": a1, "task": t1, "assigneeActor": "an", "state": "open"}]}},
                    {"caller": "l2", "op": "read", "type": "Assignment", "expect": {"rows": []}},
                    {"caller": "l1", "op": "action", "name": "closeAssignment", "params": {"assignment": a1}, "expect": {"ok": True}},
                    {"caller": "an", "op": "read", "type": "Workspace", "expect": {"rows": []}},
                    {"caller": "an", "op": "read", "type": "Task", "expect": {"rows": []}},
                ]},
                {"id": "actions_and_direct_writes", "rules": [2], "why": "cover create/assign/log/refusal/direct_write", "steps": [
                    {"caller": "dir", "op": "action", "name": "createWorkspace", "params": {"name": "Gamma", "ownerActor": "l2", "budgetNote": "B3"}, "expect": {"ok": True, "creates": "w3"}},
                    {"caller": "l2", "op": "action", "name": "createTask", "params": {"workspace": "$w3", "label": "T3", "slotLimit": 1}, "expect": {"ok": True, "creates": "t3"}},
                    {"caller": "l2", "op": "action", "name": "assignAnalyst", "params": {"task": "$t3", "assigneeActor": "an2"}, "expect": {"ok": True}},
                    {"caller": "l2", "op": "action", "name": "assignAnalyst", "params": {"task": "$t3", "assigneeActor": "an"}, "expect": {"refused": "rule"}},
                    {"caller": "dir", "op": "read_log", "expect": {"count": 3, "actions": ["createWorkspace", "createTask", "assignAnalyst"]}},
                    {"caller": "an", "op": "direct_write", "type": "Workspace", "kind": "delete", "expect": {"refused": "not_allowed"}},
                ]},
            ],
        }
        validate_replay_coverage(PROJECT_HUB, rep_spec)
        rep = run_replay(self.admin_url, PROJECT_HUB, rep_spec, app_pw=self.app_pw)
        self.assertEqual(rep["failed"], [], f"project_hub failures: {rep['failed']}")
        # Verify l1 querying sibling table directly NEVER sees l2's budgetNote B2
        dbp, _, appp, _, secp = _boot_db(self.admin_url, PROJECT_HUB, [(PID_STAFF, ["director"]), (PID_HOST, ["lead"]), (PID_MEM_B, ["lead"])], self.app_pw)
        try:
            with connect(appp) as c:
                self._act(c, sign_token(secp, "k1", "project_hub", PID_STAFF, ["director"]), "act_ac_new_ws", {"name": "W_L1", "ownerActor": PID_HOST, "budgetNote": "B_L1"})
                self._act(c, sign_token(secp, "k1", "project_hub", PID_STAFF, ["director"]), "act_ac_new_ws", {"name": "W_L2", "ownerActor": PID_MEM_B, "budgetNote": "B_L2"})
                with c.tx():
                    c.execute("SELECT ont_auth.bind_actor($1)", [sign_token(secp, "k1", "project_hub", PID_HOST, ["lead"])])
                    self.assertEqual([r[0] for r in c.query('SELECT pr_ws_budget FROM ont_data."ot_workspace__pp_lead_budget"')], ["B_L1"])
        finally: _drop_db(self.admin_url, dbp)
