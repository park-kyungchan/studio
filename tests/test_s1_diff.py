"""Six-kind random-model differential tests (200 random models/kind = 1,200 live PG17 models + refusals).
Compiles each model, loads into throw-away PG17, runs real ont_app queries/actions, and compares
every answer with an independent simple Python reference evaluator over the same rows.
"""
from __future__ import annotations
import json, os, random, secrets, unittest
from urllib.parse import urlparse, urlunparse
from studio.db import connect
from studio.model.compile_pg import compile_pg, sign_token
from studio.model.validate import ModelValidationError, parse_model

N_PER_KIND = 200
P1, P2, P3 = "10000000-0000-0000-0000-000000000001", "10000000-0000-0000-0000-000000000002", "10000000-0000-0000-0000-000000000003"
O1, O2, O3, O4, O5 = [f"20000000-0000-0000-0000-00000000000{i}" for i in range(1, 6)]

# Independent simple Python reference evaluator directly over raw JSON model dicts
def _py_pol(pol: dict, ot_id: str | None, row: dict | None, pid: str, roles: set[str], rows: dict, m: dict) -> bool:
    for cl in pol["any"]:
        if ("role" in cl and cl["role"] not in roles) or ("actor_match" in cl and row.get(cl["actor_match"]) != pid): continue
        if "path" in cl:
            cur_ot, cur = ot_id, [row]
            for st in cl["path"]:
                lk = m["link_types"][st["link"]]; nxt = lk["to"] if st["dir"] == "forward" else lk["from"]
                pk_c, pk_n = m["object_types"][cur_ot]["primary_key"]["id"], m["object_types"][nxt]["primary_key"]["id"]
                ks = {c.get(lk["via"]) if st["dir"] == "forward" else c[pk_c] for c in cur}
                cur = [r for r in rows[nxt].values() if (r[pk_n] if st["dir"] == "forward" else r.get(lk["via"])) in ks]
                if "where" in st: wc, wv = st["where"]["eq"]; cur = [r for r in cur if r.get(wc) is not None and r.get(wc) == wv]
                if "actor_match" in st: cur = [r for r in cur if r.get(st["actor_match"]) == pid]
                cur_ot = nxt
            if not cur: continue
        return True
    return False

def _py_vis(ot_id: str, pid: str, roles: set[str], rows: dict, m: dict) -> dict[str, dict]:
    return {} if not any(g["role"] in roles and ot_id in g["read"] for g in m["grants"]) else {oid: r for oid, r in rows[ot_id].items() if _py_pol(m["object_types"][ot_id]["object_policy"], ot_id, r, pid, roles, rows, m)}

def _py_read(ot_id: str, pid: str, roles: set[str], rows: dict, m: dict) -> dict[str, dict]:
    ot, vis = m["object_types"][ot_id], _py_vis(ot_id, pid, roles, rows, m)
    pp_ok = {p: _py_pol(pp["policy"], None, None, pid, roles, rows, m) for pp in ot["property_policies"].values() for p in pp["properties"]}
    return {oid: {"oid": oid, **{pr["api_name"]: (r.get(pk) if pp_ok.get(pk, True) else None) for pk, pr in ot["properties"].items()}} for oid, r in vis.items()}

def _py_crit(node: dict, ac: dict, view: str, pid: str, roles: set[str], params: dict, rows: dict, m: dict) -> bool | None:
    vis = rows if view == "as_system" else {tid: _py_vis(tid, pid, roles, rows, m) for tid in m["object_types"]}
    def res(expr: str):
        ps = expr[1:].split("."); v, ct = params[ps[0]], ac["parameters"][ps[0]]["type"]
        for seg in ps[1:]:
            if v is None or (r := vis[ct["ref"]].get(v)) is None: return None
            v, ct = r.get(seg), m["object_types"][ct["ref"]]["properties"][seg]["type"]
        return v
    def lrows(sp: dict):
        if (fv := res(sp["from"])) is None: return None, None
        lk = m["link_types"][sp["link"]]; tgt = lk["from"] if sp["dir"] == "reverse" else lk["to"]; pk_t = m["object_types"][tgt]["primary_key"]["id"]
        return [r for r in vis[tgt].values() if (r.get(lk["via"]) if sp["dir"] == "reverse" else r[pk_t]) == fv], sp.get("where")
    def val(x):
        if isinstance(x, dict) and "count_linked" in x:
            lrs, wh = lrows(x["count_linked"])
            if lrs is None: return None
            if not wh: return len(lrs)
            wc, wr = wh["eq"]; rv = params[wr[1:]] if isinstance(wr, str) and wr.startswith("$") else wr
            return None if (rv is None or any(r.get(wc) is None for r in lrs)) else sum(1 for r in lrs if r.get(wc) == rv)
        return res(x) if isinstance(x, str) and x.startswith("$") else x
    op = next(k for k in node if k not in ("code", "view"))
    if op == "all": vs = [_py_crit(c, ac, view, pid, roles, params, rows, m) for c in node["all"]]; return False if any(x is False for x in vs) else (True if all(x is True for x in vs) else None)
    if op == "any": vs = [_py_crit(c, ac, view, pid, roles, params, rows, m) for c in node["any"]]; return True if any(x is True for x in vs) else (False if all(x is False for x in vs) else None)
    if op == "none": v = _py_crit({"any": node["none"]}, ac, view, pid, roles, params, rows, m); return None if v is None else (not v)
    if op == "actor_role": return node["actor_role"] in roles
    if op == "actor_match": v = res(node["actor_match"]); return None if v is None else (v == pid)
    if op == "linked":
        lrs, wh = lrows(node["linked"])
        if lrs is None: return None
        if not wh: return bool(lrs)
        wc, wr = wh["eq"]; rv = params[wr[1:]] if isinstance(wr, str) and wr.startswith("$") else wr
        return (None if lrs else False) if rv is None else (True if any(r.get(wc) == rv for r in lrs) else (None if any(r.get(wc) is None for r in lrs) else False))
    a, b = val(node[op][0]), val(node[op][1])
    return None if (a is None or b is None) else {"eq": a == b, "lt": a < b, "le": a <= b, "gt": a > b, "ge": a >= b}[op]

def _py_act_ok(ac_id: str, pid: str, roles: set[str], params: dict, rows: dict, m: dict) -> bool:
    ac = m["action_types"][ac_id]
    return any(g["role"] in roles and ac_id in g["actions"] for g in m["grants"]) and not any(isinstance(ps["type"], dict) and "ref" in ps["type"] and params.get(pn) not in _py_vis(ps["type"]["ref"], pid, roles, rows, m) for pn, ps in ac["parameters"].items()) and all(_py_crit(c, ac, c["view"], pid, roles, params, rows, m) is True for c in ac["submission_criteria"])

def _py_lp_vis(orefs: list[tuple[str, str]], rps: set[str], pid: str, roles: set[str], rows: dict, m: dict) -> bool:
    return bool(orefs) and any(g["role"] in roles and g["action_log_read"] for g in m["grants"]) and all(oid in _py_vis(ot_id, pid, roles, rows, m) for ot_id, oid in orefs) and all(_py_pol(pp["policy"], None, None, pid, roles, rows, m) for ot in m["object_types"].values() for pp in ot["property_policies"].values() if rps & set(pp["properties"]))

def _mk_base(ppk="pr_p_oid", cpk="pr_c_oid", p_tit="pr_p_tit", p_own="pr_p_own", p_num="pr_p_num", p_tag="pr_p_tag", c_par="pr_c_par", c_who="pr_c_who", c_st="pr_c_st", c_opt="pr_c_opt", enums=("on", "off")):
    return {
        "format": "studio-model/v1", "org_domain": "diff_org", "version": 1, "roles": ["adm", "usr", "aud"], "migrations": [],
        "value_types": {"vt_num": {"base": "integer", "min": 0, "max": 100}, "vt_st": {"base": "string", "enum": list(enums)}},
        "object_types": {
            "ot_par": {"api_name": "Parent", "display_name": "Parent", "plural_display_name": "Parents", "status": "active", "primary_key": {"id": ppk, "type": "uuid"}, "title": p_tit, "unique": [], "append_only": False, "properties": {p_tit: {"api_name": "title", "type": "string", "max_bytes": 120, "required": True, "status": "active"}, p_own: {"api_name": "owner", "type": "uuid", "is_person_id": True, "on_erase": "keep_without_person", "required": True, "status": "active"}, p_num: {"api_name": "num", "type": {"value_type": "vt_num"}, "required": False, "status": "active"}, p_tag: {"api_name": "tag", "type": "string", "max_bytes": 120, "required": False, "status": "active"}}, "object_policy": {"any": [{"role": "adm"}, {"role": "usr", "actor_match": p_own}]}, "property_policies": {}},
            "ot_chi": {"api_name": "Child", "display_name": "Child", "plural_display_name": "Children", "status": "active", "primary_key": {"id": cpk, "type": "uuid"}, "title": c_st, "unique": [], "append_only": False, "properties": {c_par: {"api_name": "parent", "type": {"ref": "ot_par"}, "required": True, "status": "active"}, c_who: {"api_name": "who", "type": "uuid", "is_person_id": True, "on_erase": "delete", "required": True, "status": "active"}, c_st: {"api_name": "state", "type": {"value_type": "vt_st"}, "required": True, "status": "active"}, c_opt: {"api_name": "optTag", "type": "string", "max_bytes": 120, "required": False, "status": "active"}}, "object_policy": {"any": [{"role": "adm"}, {"role": "usr", "actor_match": c_who}, {"role": "usr", "path": [{"link": "lk_cp", "dir": "forward", "actor_match": p_own}]}]}, "property_policies": {}},
        },
        "link_types": {"lk_cp": {"from": "ot_chi", "via": c_par, "to": "ot_par", "cardinality": "many_to_one", "names": {"forward": "parent", "reverse": "children"}, "status": "active"}},
        "action_types": {"ac_act": {"api_name": "runAct", "status": "active", "locks": ["$par"], "parameters": {"par": {"type": {"ref": "ot_par"}, "required": True}, "chi": {"type": {"ref": "ot_chi"}, "required": True}, "val": {"type": {"value_type": "vt_num"}, "required": True}, "who": {"type": "uuid", "is_person_id": True, "required": True}}, "submission_criteria": [{"code": "auth", "view": "as_caller", "any": [{"actor_role": "adm"}, {"actor_role": "usr"}]}], "rules": [{"modify_object": "ot_par", "target": "$par", "set": {p_num: "$val"}}]}},
        "grants": [{"role": "adm", "metadata": True, "read": ["ot_par", "ot_chi"], "actions": ["ac_act"], "action_log_read": True}, {"role": "usr", "metadata": True, "read": ["ot_par", "ot_chi"], "actions": ["ac_act"], "action_log_read": False}, {"role": "aud", "metadata": True, "read": [], "actions": [], "action_log_read": True}],
    }

def _swap_dsn(dsn: str, db: str, user: str | None = None, pw: str | None = None) -> str:
    u = urlparse(dsn); return urlunparse((u.scheme, f"{user or u.username}:{pw if pw is not None else (u.password or '')}@{u.hostname or '127.0.0.1'}:{u.port or 5432}", f"/{db}", u.params, u.query, u.fragment))

class StudioS1DifferentialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.admin_url, cls.pw, cls.sec, cls.db, cls.adm_conn, cls.app_conn, cls.loads = os.environ["DATABASE_URL"], secrets.token_hex(12), secrets.token_hex(16), None, None, None, 0; cls._rotate_db()
    @classmethod
    def _drop_cur(cls):
        for cn in (cls.app_conn, cls.adm_conn): (cn.close() if cn else None)
        cls.app_conn = cls.adm_conn = None
        if cls.db:
            with connect(cls.admin_url) as c: c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()", [cls.db]); c.execute(f'DROP DATABASE IF EXISTS "{cls.db}"')
    @classmethod
    def _rotate_db(cls):
        cls._drop_cur(); cls.db, cls.loads = f"s1_diff_{secrets.token_hex(4)}", 0
        with connect(cls.admin_url) as c: c.execute(f'CREATE DATABASE "{cls.db}"')
        cls.adm_conn = connect(_swap_dsn(cls.admin_url, cls.db)); cls.adm_conn.exec_script(compile_pg(_mk_base())); cls.adm_conn.execute(f"ALTER ROLE ont_app WITH LOGIN PASSWORD '{cls.pw}'")
        cls.app_conn = connect(_swap_dsn(cls.admin_url, cls.db, "ont_app", cls.pw))
    @classmethod
    def tearDownClass(cls): cls._drop_cur()

    def _load(self, m: dict, principals: list[tuple[str, list[str]]], rows: dict[str, dict[str, dict]]):
        if self.__class__.loads >= 45: self.__class__._rotate_db()
        self.__class__.loads += 1
        boot = f"DROP SCHEMA IF EXISTS ont_api, ont_pol, ont_data, ont_meta, ont_auth CASCADE;\n{compile_pg(m)}\nSET ROLE ont_auth_owner; INSERT INTO ont_auth.signing_keys(kid, secret, active) VALUES ('k1', '{self.sec}', true); " + " ".join(f"INSERT INTO ont_auth.principals(actor_pid, roles, active) VALUES ('{pid}'::uuid, ARRAY[{','.join(repr(x) for x in rls)}]::text[], true);" for pid, rls in principals) + " RESET ROLE;"
        self.adm_conn.exec_script(boot)
        for ot_id, ot in m["object_types"].items():
            pk, ppm = ot["primary_key"]["id"], {p: pp for pp, spec in ot["property_policies"].items() for p in spec["properties"]}
            for r in rows.get(ot_id, {}).values():
                bc = [pk] + [p for p in ot["properties"] if p not in ppm]
                self.adm_conn.execute(f'INSERT INTO ont_data."{ot_id}"({", ".join(chr(34)+c+chr(34) for c in bc)}) VALUES ({", ".join(f"${i}" for i in range(1, len(bc)+1))})', [r.get(c) for c in bc])
                for pp_id, spec in ot["property_policies"].items():
                    if any(r.get(p) is not None for p in spec["properties"]):
                        sc = [pk] + list(spec["properties"]); self.adm_conn.execute(f'INSERT INTO ont_data."{ot_id}__{pp_id}"({", ".join(chr(34)+c+chr(34) for c in sc)}) VALUES ({", ".join(f"${i}" for i in range(1, len(sc)+1))})', [r.get(c) for c in sc])

    def _pg_act(self, pid: str, roles: list[str], ac_id: str, params: dict) -> dict:
        with self.app_conn.tx(): self.app_conn.execute("SELECT ont_auth.bind_actor($1)", [sign_token(self.sec, "k1", "diff_org", pid, roles)]); return self.app_conn.one(f'SELECT ont_api."act_{ac_id}"($1::jsonb)', [params])[0]

    def _pg_read(self, pid: str, roles: list[str], ot: dict) -> dict[str, dict]:
        cols = ["oid"] + [p["api_name"] for p in ot["properties"].values()]
        with self.app_conn.tx(): self.app_conn.execute("SELECT ont_auth.bind_actor($1)", [sign_token(self.sec, "k1", "diff_org", pid, roles)]); res = self.app_conn.query(f'SELECT {", ".join(chr(34)+c+chr(34) for c in cols)} FROM ont_api."{ot["api_name"]}"')
        return {r[0]: dict(zip(cols, r)) for r in res}

    def test_kind_1_conditions_3vl(self):
        rng = random.Random(101)
        def gen(d: int, in_n: bool) -> dict:
            if d > 0 and rng.random() < 0.65: op = rng.choice(["all", "any", "none"]); return {op: [gen(d - 1, in_n or op == "none") for _ in range(rng.randint(1, 3))]}
            k = rng.choice(["eq_t", "eq_s", "cmp", "cnt", "lnk", "am1", "am2"] + ([] if in_n else ["role"]))
            if k == "eq_t": return {"eq": ["$par.pr_p_tag", rng.choice(["x", "y"])]}
            if k == "eq_s": return {"eq": ["$chi.pr_c_st", rng.choice(["on", "off"])]}
            if k == "cmp": return {rng.choice(["eq", "lt", "le", "gt", "ge"]): ["$par.pr_p_num", rng.choice([5, "$val"])]}
            if k == "cnt": wh = {"eq": rng.choice([["pr_c_st", "on"], ["pr_c_opt", "k"]])} if rng.random() < 0.7 else None; return {rng.choice(["eq", "lt", "le", "gt", "ge"]): [{"count_linked": {"from": "$par", "link": "lk_cp", "dir": "reverse", **({"where": wh} if wh else {})}}, rng.choice([1, "$par.pr_p_num", "$val"])]}
            if k == "lnk": wh = {"eq": rng.choice([["pr_c_who", "$who"], ["pr_c_opt", "k"], ["pr_c_st", "on"]])} if rng.random() < 0.7 else None; return {"linked": {"from": "$par", "link": "lk_cp", "dir": "reverse", **({"where": wh} if wh else {})}}
            return {"actor_match": "$par.pr_p_own" if k == "am1" else "$chi.pr_c_par.pr_p_own"} if k in ("am1", "am2") else {"actor_role": rng.choice(["adm", "usr"])}
        for i in range(N_PER_KIND):
            m = _mk_base(); m["action_types"]["ac_act"]["submission_criteria"].append({"code": "rnd_c", "view": rng.choice(["as_caller", "as_system"]), **gen(rng.randint(1, 3), False)})
            rows = {"ot_par": {O1: {"pr_p_oid": O1, "pr_p_tit": "P1", "pr_p_own": rng.choice([P1, P2]), "pr_p_num": rng.choice([None, 0, 1, 5, 10]), "pr_p_tag": rng.choice([None, "x", "y"])}}, "ot_chi": {oid: {"pr_c_oid": oid, "pr_c_par": O1, "pr_c_who": rng.choice([P1, P2, P3]), "pr_c_st": rng.choice(["on", "off"]), "pr_c_opt": rng.choice([None, "k", "m"])} for oid in [O2, O3][:rng.randint(1, 2)]}}
            self._load(m, [(P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"])], rows); params = {"par": O1, "chi": O2, "val": rng.choice([0, 1, 5, 10]), "who": rng.choice([P1, P2])}
            for pid, rls in ((P1, ["adm"]), (P2, ["usr"])):
                pg_ok = self._pg_act(pid, rls, "ac_act", params)["ok"]; self.assertEqual(pg_ok, _py_act_ok("ac_act", pid, set(rls), params, rows, m), f"k1[{i}]")
                if pg_ok: rows["ot_par"][O1]["pr_p_num"] = params["val"]
        for _ in range(30):
            m = _mk_base(); m["action_types"]["ac_act"]["parameters"]["optp"] = {"type": "string", "required": False}
            m["action_types"]["ac_act"]["submission_criteria"].append({"code": "bad_opt", "view": rng.choice(["as_caller", "as_system"]), **rng.choice([{"eq": ["$par.pr_p_tag", "$optp"]}, {"none": [{"linked": {"from": "$par", "link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_opt", "$optp"]}}}]}])})
            with self.assertRaises(ModelValidationError) as ctx: parse_model(m)
            self.assertIn("not_built", ctx.exception.codes)

    def test_kind_2_name_isolation(self):
        rng = random.Random(202); traps = ["p_par", "p_chi", "p_val", "p_who", "v_actor", "v_ok", "v_sub", "p_params", "e", "t", "b", "h0", "h1", "o", "r", "x", "f", "p_x"]
        for i in range(N_PER_KIND):
            c_par, c_who, c_st, c_opt, p_tit, p_own, p_num, p_tag, ppk, cpk = rng.sample(traps, 10)
            m = _mk_base(ppk=ppk, cpk=cpk, p_tit=p_tit, p_own=p_own, p_num=p_num, p_tag=p_tag, c_par=c_par, c_who=c_who, c_st=c_st, c_opt=c_opt)
            m["action_types"]["ac_act"]["submission_criteria"] += [{"code": "c_l", "view": "as_system", rng.choice(["all", "none"]): [{"linked": {"from": "$par", "link": "lk_cp", "dir": "reverse", "where": {"eq": [c_who, "$who"]}}}]}, {"code": "c_c", "view": "as_system", "all": [{"ge": ["$val", {"count_linked": {"from": "$par", "link": "lk_cp", "dir": "reverse", "where": {"eq": [c_st, "on"]}}}]}]}]
            rows = {"ot_par": {O1: {ppk: O1, p_tit: "A", p_own: P2, p_num: 3, p_tag: "t1"}, O4: {ppk: O4, p_tit: "B", p_own: P3, p_num: 3, p_tag: "t2"}}, "ot_chi": {O2: {cpk: O2, c_par: O1, c_who: rng.choice([P1, P2]), c_st: rng.choice(["on", "off"]), c_opt: "k"}, O3: {cpk: O3, c_par: O4, c_who: P3, c_st: "on", c_opt: "k"}}}
            self._load(m, [(P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"])], rows); params = {"par": O1, "chi": O2, "val": rng.choice([0, 1, 2]), "who": rng.choice([P1, P2, P3])}
            self.assertEqual(self._pg_read(P2, ["usr"], m["object_types"]["ot_par"]), _py_read("ot_par", P2, {"usr"}, rows, m))
            self.assertEqual(self._pg_act(P2, ["usr"], "ac_act", params)["ok"], _py_act_ok("ac_act", P2, {"usr"}, params, rows, m), f"k2[{i}]")

    def test_kind_3_literal_quoting(self):
        rng = random.Random(303); lits = ["a$$b", "x$$; ALTER ROLE ont_app BYPASSRLS; --", "x'$$; SELECT 1; --", "{c}", "{x}", "{0}", "a$_s_0$", "a$_fn$", "a$_boot$", "O'Brien", "a''b", "val$tag$1", "가나다$$", "100%"]
        for i in range(N_PER_KIND):
            e1, e2 = rng.sample(lits, 2); tg = rng.choice(lits); m = _mk_base(enums=(e1, e2, "$$"))
            m["object_types"]["ot_par"]["object_policy"]["any"].append({"role": "usr", "path": [{"link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_st", e1]}, "actor_match": "pr_c_who"}]})
            m["action_types"]["ac_act"]["submission_criteria"].append({"code": "lit_c", "view": rng.choice(["as_caller", "as_system"]), "all": [{"eq": ["$chi.pr_c_st", e1]}, {"eq": ["$par.pr_p_tag", tg]}]})
            rows = {"ot_par": {O1: {"pr_p_oid": O1, "pr_p_tit": e1, "pr_p_own": P1, "pr_p_num": 1, "pr_p_tag": rng.choice([tg, e2])}}, "ot_chi": {O2: {"pr_c_oid": O2, "pr_c_par": O1, "pr_c_who": P2, "pr_c_st": rng.choice([e1, e2, "$$"]), "pr_c_opt": e2}}}
            self._load(m, [(P1, ["adm"]), (P2, ["usr"])], rows); self.assertFalse(self.adm_conn.one("SELECT rolbypassrls FROM pg_roles WHERE rolname = 'ont_app'")[0])
            self.assertEqual(self._pg_read(P2, ["usr"], m["object_types"]["ot_par"]), _py_read("ot_par", P2, {"usr"}, rows, m), f"k3[{i}]r")
            params = {"par": O1, "chi": O2, "val": 2, "who": P2}; self.assertEqual(self._pg_act(P1, ["adm"], "ac_act", params)["ok"], _py_act_ok("ac_act", P1, {"adm"}, params, rows, m), f"k3[{i}]a")

    def test_kind_4_hidden_properties(self):
        rng = random.Random(404)
        for i in range(N_PER_KIND):
            m = _mk_base(); pp_r = rng.choice([["adm"], ["adm", "usr"], ["usr"]]); m["object_types"]["ot_par"]["property_policies"] = {"pp_sec": {"properties": ["pr_p_tag"], "policy": {"any": [{"role": r} for r in pp_r]}}}
            m["action_types"]["ac_new"] = {"api_name": "newPar", "status": "active", "locks": [], "parameters": {"tit": {"type": "string", "required": True}, "own": {"type": "uuid", "is_person_id": True, "required": True}, "tag": {"type": "string", "required": False}}, "submission_criteria": [{"code": "a", "view": "as_caller", "all": [{"actor_role": "adm"}]}], "rules": [{"create_object": "ot_par", "set": {"pr_p_tit": "$tit", "pr_p_own": "$own", "pr_p_tag": "$tag"}}]}
            m["grants"][0]["actions"].append("ac_new")
            if rng.random() < 0.35: m["grants"][1]["read"] = ["ot_chi"]
            rows = {"ot_par": {O1: {"pr_p_oid": O1, "pr_p_tit": "P1", "pr_p_own": P2, "pr_p_num": 1, "pr_p_tag": "S1"}, O4: {"pr_p_oid": O4, "pr_p_tit": "P2", "pr_p_own": P3, "pr_p_num": 2, "pr_p_tag": "S2"}}, "ot_chi": {}}
            self._load(m, [(P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"])], rows)
            c_oid = self._pg_act(P1, ["adm"], "ac_new", {"tit": "P3", "own": P2, "tag": "CANARY_HID_77"})["created_oid"]
            rows["ot_par"][c_oid] = {"pr_p_oid": c_oid, "pr_p_tit": "P3", "pr_p_own": P2, "pr_p_num": None, "pr_p_tag": "CANARY_HID_77"}
            self.assertNotIn("CANARY_HID_77", json.dumps(self.adm_conn.query("SELECT body::text FROM ont_data.log_payload")))
            for pid, rls in ((P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"])):
                self.assertEqual(self._pg_read(pid, rls, m["object_types"]["ot_par"]), _py_read("ot_par", pid, set(rls), rows, m), f"k4[{i}]api")
                with self.app_conn.tx(): self.app_conn.execute("SELECT ont_auth.bind_actor($1)", [sign_token(self.sec, "k1", "diff_org", pid, rls)]); sib = dict(self.app_conn.query('SELECT pr_p_oid, pr_p_tag FROM ont_data."ot_par__pp_sec"'))
                self.assertEqual(sib, {oid: r["pr_p_tag"] for oid, r in _py_vis("ot_par", pid, set(rls), rows, m).items() if r["pr_p_tag"] is not None and any(r2 in pp_r for r2 in rls)}, f"k4[{i}]sib")
        for i in range(42):
            m = _mk_base(); k = i % 7; pp = lambda ot, p: m["object_types"][ot]["property_policies"].__setitem__("pp", {"properties": [p], "policy": {"any": [{"role": "adm"}]}})
            if k == 0: pp("ot_par", "pr_p_tag"); m["action_types"]["ac_act"]["submission_criteria"].append({"code": "hc", "view": "as_caller", "all": [{"eq": ["$par.pr_p_tag", "x"]}]})
            elif k == 1: pp("ot_chi", "pr_c_opt"); m["object_types"]["ot_par"]["object_policy"]["any"].append({"role": "usr", "path": [{"link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_opt", "x"]}, "actor_match": "pr_c_who"}]})
            elif k == 2: pp("ot_par", "pr_p_own")
            elif k == 3: pp("ot_chi", "pr_c_par")
            elif k == 4: pp("ot_par", "pr_p_num")
            elif k == 5: pp("ot_chi", "pr_c_opt"); m["action_types"]["ac_act"]["submission_criteria"].append({"code": "hw", "view": "as_system", "all": [{"linked": {"from": "$par", "link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_opt", "x"]}}}]})
            else: pp("ot_par", "pr_p_tag"); m["action_types"]["ac_m"] = {"api_name": "mixP", "status": "active", "locks": [], "parameters": {"s": {"type": "string", "required": True}, "own": {"type": "uuid", "is_person_id": True, "required": True}}, "submission_criteria": [{"code": "a", "view": "as_caller", "all": [{"actor_role": "adm"}]}], "rules": [{"create_object": "ot_par", "set": {"pr_p_tit": "$s", "pr_p_own": "$own", "pr_p_tag": "$s"}}]}
            with self.assertRaises(ModelValidationError) as ctx: parse_model(m)
            self.assertIn("not_built", ctx.exception.codes)

    def test_kind_5_log_payload_and_grants(self):
        rng = random.Random(505)
        for i in range(N_PER_KIND):
            m = _mk_base(); m["grants"][1]["action_log_read"] = rng.choice([True, False]); m["grants"][2]["read"] = rng.choice([[], ["ot_par"], ["ot_par", "ot_chi"]])
            if rng.random() < 0.5: m["object_types"]["ot_par"]["object_policy"]["any"].append({"role": "usr", "path": [{"link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_st", "on"]}, "actor_match": "pr_c_who"}]})
            if rng.random() < 0.3: m["object_types"]["ot_par"]["object_policy"]["any"].append({"role": "aud", "actor_match": "pr_p_own"})
            m["action_types"]["ac_flip"] = {"api_name": "flip", "status": "active", "locks": [], "parameters": {"chi": {"type": {"ref": "ot_chi"}, "required": True}}, "submission_criteria": [{"code": "a", "view": "as_caller", "all": [{"actor_role": "adm"}]}], "rules": [{"modify_object": "ot_chi", "target": "$chi", "set": {"pr_c_st": "off"}}]}
            m["grants"][0]["actions"].append("ac_flip")
            rows = {"ot_par": {O1: {"pr_p_oid": O1, "pr_p_tit": "P1", "pr_p_own": P2, "pr_p_num": 1, "pr_p_tag": "a"}, O4: {"pr_p_oid": O4, "pr_p_tit": "P2", "pr_p_own": P3, "pr_p_num": 2, "pr_p_tag": "b"}}, "ot_chi": {O2: {"pr_c_oid": O2, "pr_c_par": O1, "pr_c_who": P3, "pr_c_st": "on", "pr_c_opt": None}, O3: {"pr_c_oid": O3, "pr_c_par": O4, "pr_c_who": P2, "pr_c_st": "on", "pr_c_opt": None}}}
            self._load(m, [(P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"]), (O5, ["aud"])], rows)
            a1, a2 = self._pg_act(P1, ["adm"], "ac_act", {"par": O1, "chi": O2, "val": 9, "who": P2})["action_id"], self._pg_act(P1, ["adm"], "ac_act", {"par": O4, "chi": O3, "val": 8, "who": P3})["action_id"]
            payloads = [(a1, [("ot_par", O1), ("ot_chi", O2)], {"pr_p_num"}), (a2, [("ot_par", O4), ("ot_chi", O3)], {"pr_p_num"})]
            for flip in (False, True):
                if flip: af = self._pg_act(P1, ["adm"], "ac_flip", {"chi": O2})["action_id"]; rows["ot_chi"][O2]["pr_c_st"] = "off"; payloads.append((af, [("ot_chi", O2)], {"pr_c_st"}))
                for pid, rls in ((P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"]), (O5, ["aud"])):
                    with self.app_conn.tx(): self.app_conn.execute("SELECT ont_auth.bind_actor($1)", [sign_token(self.sec, "k1", "diff_org", pid, rls)]); got = {r[0] for r in self.app_conn.query("SELECT action_id FROM ont_api.log_payload")}
                    self.assertEqual(got, {aid for aid, orefs, rps in payloads if _py_lp_vis(orefs, rps, pid, set(rls), rows, m)}, f"k5[{i}]")
        for _ in range(30):
            m = _mk_base(); m["grants"][1]["action_log_read"] = True; m["action_types"]["ac_act"]["submission_criteria"] = [{"code": "no_tie", "view": "as_caller", "all": [{"eq": ["$val", 1]}]}]
            with self.assertRaises(ModelValidationError) as ctx: parse_model(m)
            self.assertIn("unscoped_non_staff_action", ctx.exception.codes)

    def test_kind_6_actions_and_refused_shapes(self):
        rng = random.Random(606)
        for i in range(N_PER_KIND):
            m = _mk_base(); mode = rng.choice(["create", "modify", "delete"])
            if rng.random() < 0.5: m["object_types"]["ot_par"]["object_policy"]["any"].append({"role": "usr", "path": [{"link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_st", "on"]}, "actor_match": "pr_c_who"}]})
            m["action_types"]["ac_op"] = {"api_name": "opAct", "status": "active", "locks": [], "parameters": {"par": {"type": {"ref": "ot_par"}, "required": True}, "who": {"type": "uuid", "is_person_id": True, "required": True}} if mode == "create" else {"chi": {"type": {"ref": "ot_chi"}, "required": True}}, "submission_criteria": [{"code": "a", "view": "as_caller", "any": [{"actor_role": "adm"}, {"actor_match": "$par.pr_p_own" if mode == "create" else "$chi.pr_c_who"}]}], "rules": [{"create_object": "ot_chi", "set": {"pr_c_par": "$par", "pr_c_who": "$who", "pr_c_st": "on"}} if mode == "create" else ({"modify_object": "ot_chi", "target": "$chi", "set": {"pr_c_st": "off"}} if mode == "modify" else {"delete_object": "ot_chi", "target": "$chi"})]}
            m["grants"][0]["actions"].append("ac_op"); m["grants"][1]["actions"].append("ac_op")
            rows = {"ot_par": {O1: {"pr_p_oid": O1, "pr_p_tit": "P1", "pr_p_own": P2, "pr_p_num": 1, "pr_p_tag": None}}, "ot_chi": {O2: {"pr_c_oid": O2, "pr_c_par": O1, "pr_c_who": P3, "pr_c_st": "on", "pr_c_opt": None}}}
            self._load(m, [(P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"])], rows); caller = rng.choice([(P1, ["adm"]), (P2, ["usr"]), (P3, ["usr"])])
            params = {"par": O1, "who": P3} if mode == "create" else {"chi": O2}; res = self._pg_act(caller[0], caller[1], "ac_op", params)
            self.assertEqual(res["ok"], _py_act_ok("ac_op", caller[0], set(caller[1]), params, rows, m), f"k6[{i}]")
            if res["ok"]:
                if mode == "create": rows["ot_chi"][res["created_oid"]] = {"pr_c_oid": res["created_oid"], "pr_c_par": O1, "pr_c_who": P3, "pr_c_st": "on", "pr_c_opt": None}
                elif mode == "modify": rows["ot_chi"][O2]["pr_c_st"] = "off"
                else: del rows["ot_chi"][O2]
            for pid, rls in ((P2, ["usr"]), (P3, ["usr"])): self.assertEqual(self._pg_read(pid, rls, m["object_types"]["ot_par"]), _py_read("ot_par", pid, set(rls), rows, m), f"k6[{i}]post")
        for i in range(42):
            m = _mk_base(); k = i % 7
            if k == 0: m["action_types"]["ac_act"]["parameters"]["optref"] = {"type": {"ref": "ot_par"}, "required": False}
            elif k == 1: m["object_types"]["ot_chi"]["properties"]["pr_c_par"]["required"] = False
            elif k == 2: m["action_types"]["ac_act"]["rules"].insert(0, {"create_object": "ot_par", "set": {"pr_p_tit": "N", "pr_p_own": "$who"}})
            elif k == 3: m["action_types"]["ac_act"]["rules"] = [{"create_object": "ot_par", "as": "$n", "set": {"pr_p_tit": "N", "pr_p_own": "$who"}}, {"modify_object": "ot_par", "target": "$n", "set": {"pr_p_num": "$val"}}]
            elif k == 4: m["action_types"]["ac_act"]["rules"] = [{"modify_object": "ot_par", "target": "$par", "set": {"pr_p_own": "$who"}}]
            elif k == 5: m["object_types"]["ot_par"]["object_policy"]["any"].append({"role": "usr", "path": [{"link": "lk_cp", "dir": "reverse", "where": {"eq": ["pr_c_st", "on"]}, "actor_match": "pr_c_who"}]}); m["action_types"]["ac_act"]["rules"].append({"delete_object": "ot_chi", "target": "$chi"})
            else: m["object_types"]["ot_par"]["object_policy"]["any"][0]["role"] = None
            with self.assertRaises(ModelValidationError): parse_model(m)
