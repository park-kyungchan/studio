"""Engine-neutral studio-replay/v1 runner: strict closed-shape validator, fresh seeded DB per case & canary scanner."""
from __future__ import annotations
import json, secrets, threading, time
from urllib.parse import urlparse, urlunparse
from studio.db import PGError, connect
from studio.model.compile_pg import _ident, compile_pg, sign_token
from studio.model.validate import Model, parse_model

REFUSAL_WORDS, BAD_KINDS, DW_KINDS = {"not_visible", "not_allowed", "rule", "invalid"}, {"unbound", "forged", "expired", "revoked", "other_org"}, {"insert", "update", "delete", "truncate"}
_STEP_KEYS = {"read": ({"caller", "op", "type", "expect"}, {"caller", "op", "type", "expect"}), "action": ({"caller", "op", "name", "params", "expect"}, {"caller", "op", "name", "expect"}), "parallel": ({"op", "calls", "expect"}, {"op", "calls", "expect"}), "direct_write": ({"caller", "op", "type", "kind", "expect"}, {"caller", "op", "type", "kind", "expect"}), "read_log": ({"caller", "op", "expect"}, {"caller", "op", "expect"}), "read_refusals": ({"caller", "op", "expect"}, {"caller", "op", "expect"})}
_is_nni = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0

def _chk_keys(d, allowed: set[str], req: set[str], ctx: str):
    if not isinstance(d, dict) or (extra := sorted(set(d) - allowed)) or (miss := sorted(req - set(d))): raise ValueError(f"{ctx}: invalid keys")
def _chk_caller(c, actors: set[str], ctx: str):
    if isinstance(c, str):
        if c not in actors: raise ValueError(f"{ctx}: unknown caller {c}")
        return
    _chk_keys(c, {"bad", "as"}, {"bad"}, ctx)
    if c["bad"] not in BAD_KINDS or ("as" in c and (not isinstance(c["as"], str) or c["as"] not in actors)): raise ValueError(f"{ctx}: bad caller {c}")
def _chk_refused(val, ctx: str):
    if not (ws := val if isinstance(val, list) else [val]) or any(not isinstance(w, str) or w not in REFUSAL_WORDS for w in ws): raise ValueError(f"{ctx}: unknown refused {val!r}")

def validate_replay(replay: dict, m: Model):
    _chk_keys(replay, {"format", "seed", "cases"}, {"format", "seed", "cases"}, "replay")
    if replay["format"] != "studio-replay/v1": raise ValueError(f"bad format: {replay['format']}")
    seed = replay["seed"]; _chk_keys(seed, {"actors", "objects"}, {"actors", "objects"}, "seed")
    if not isinstance(seed["actors"], dict) or not seed["actors"] or not isinstance(seed["objects"], dict): raise ValueError("bad seed")
    for an, info in seed["actors"].items():
        _chk_keys(info, {"pid", "roles"}, {"pid", "roles"}, f"seed.actors.{an}")
        if not isinstance(info["roles"], list) or any(rl not in m.roles for rl in info["roles"]): raise ValueError(f"seed.actors.{an}.roles")
    actors, ot_by, ac_by = set(seed["actors"]), {ot.api_name: ot for ot in m.object_types.values()}, {ac.api_name: ac for ac in m.action_types.values()}
    for tn, rows in seed["objects"].items():
        if tn not in ot_by or not isinstance(rows, list): raise ValueError(f"seed.objects.{tn}")
        al = {"oid"} | {pr.api_name for pr in ot_by[tn].properties.values()}
        for i, row in enumerate(rows): _chk_keys(row, al, {"oid"}, f"seed.objects.{tn}[{i}]")
    if not isinstance(replay["cases"], list) or not replay["cases"]: raise ValueError("replay.cases empty")
    for ci, case in enumerate(replay["cases"]):
        _chk_keys(case, {"id", "rules", "why", "steps", "forbid"}, {"id", "rules", "why", "steps"}, f"case[{ci}]")
        if ("forbid" in case and (not isinstance(case["forbid"], list) or any(not isinstance(x, str) or not x for x in case["forbid"]))) or not isinstance(case["steps"], list) or not case["steps"]: raise ValueError(f"case[{ci}]")
        for si, st in enumerate(case["steps"]):
            ctx = f"{case['id']}[{si}]"
            if not isinstance(st, dict) or st.get("op") not in _STEP_KEYS: raise ValueError(f"{ctx}: unknown op")
            op = st["op"]; _chk_keys(st, *_STEP_KEYS[op], ctx); ex = st["expect"]
            if "caller" in st: _chk_caller(st["caller"], actors, ctx)
            if op == "read":
                if st["type"] not in ot_by: raise ValueError(f"{ctx}.type")
                _chk_keys(ex, {"rows"}, {"rows"}, f"{ctx}.expect"); cols = {"oid"} | {pr.api_name for pr in ot_by[st["type"]].properties.values()}
                if not isinstance(ex["rows"], list): raise ValueError(f"{ctx}.expect.rows")
                for ri, row in enumerate(ex["rows"]): _chk_keys(row, cols, cols, f"{ctx}.expect.rows[{ri}]")
            elif op == "action":
                if st["name"] not in ac_by or ("params" in st and not isinstance(st["params"], dict)): raise ValueError(f"{ctx}: bad action")
                if isinstance(ex, dict) and "ok" in ex:
                    _chk_keys(ex, {"ok", "creates"}, {"ok"}, f"{ctx}.expect")
                    if ex["ok"] is not True or ("creates" in ex and (not isinstance(ex["creates"], str) or not ex["creates"])): raise ValueError(f"{ctx}.expect")
                else: _chk_keys(ex, {"refused"}, {"refused"}, f"{ctx}.expect"); _chk_refused(ex["refused"], f"{ctx}.expect")
            elif op == "parallel":
                if not isinstance(st["calls"], list) or not st["calls"]: raise ValueError(f"{ctx}.calls")
                for ki, cl in enumerate(st["calls"]):
                    _chk_keys(cl, {"caller", "op", "name", "params"}, {"caller", "name"}, f"{ctx}.calls[{ki}]"); _chk_caller(cl["caller"], actors, f"{ctx}.calls[{ki}]")
                    if ("op" in cl and cl["op"] != "action") or cl["name"] not in ac_by: raise ValueError(f"{ctx}.calls[{ki}]")
                _chk_keys(ex, {"ok_count", "refused_count"}, {"ok_count", "refused_count"}, f"{ctx}.expect")
                if not (_is_nni(ex["ok_count"]) and _is_nni(ex["refused_count"]) and ex["ok_count"] + ex["refused_count"] == len(st["calls"])): raise ValueError(f"{ctx}.expect")
            elif op == "direct_write":
                if (st["type"] not in ot_by and st["type"] not in ("action_log", "refusals")) or st["kind"] not in DW_KINDS: raise ValueError(f"{ctx}: direct_write")
                _chk_keys(ex, {"refused"}, {"refused"}, f"{ctx}.expect"); _chk_refused(ex["refused"], f"{ctx}.expect")
            elif op == "read_log":
                _chk_keys(ex, {"count", "actions"}, {"count"}, f"{ctx}.expect")
                if not _is_nni(ex["count"]) or ("actions" in ex and (not isinstance(ex["actions"], list) or any(a not in ac_by for a in ex["actions"]))): raise ValueError(f"{ctx}.expect")
            else:
                _chk_keys(ex, {"count"}, {"count"}, f"{ctx}.expect")
                if not _is_nni(ex["count"]): raise ValueError(f"{ctx}.expect")

def _swap_dsn(dsn: str, db: str, user: str | None = None, pw: str | None = None) -> str:
    u = urlparse(dsn); return urlunparse((u.scheme, f"{user or u.username}:{pw if pw is not None else (u.password or '')}@{u.hostname or '127.0.0.1'}:{u.port or 5432}", f"/{db}", u.params, u.query, u.fragment))
def _drop_db(admin_dsn: str, db: str):
    with connect(admin_dsn) as c: c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()", [db]); c.execute(f"DROP DATABASE IF EXISTS {_ident(db)}")
def _subst(val, aliases: dict[str, str], n2p: dict[str, str], pkeys: set[str]):
    if isinstance(val, dict): return {k: (n2p[v] if k in pkeys and isinstance(v, str) and v in n2p else _subst(v, aliases, n2p, pkeys)) for k, v in val.items()}
    return [_subst(x, aliases, n2p, pkeys) for x in val] if isinstance(val, list) else (aliases[val[1:]] if isinstance(val, str) and val.startswith("$") and val[1:] in aliases else val)

def _seed_template(admin_dsn: str, tpl: str, m: Model, seed: dict, app_pw: str, key_sec: str):
    sql = compile_pg(m)
    with connect(admin_dsn) as c: c.execute(f"CREATE DATABASE {_ident(tpl)}")
    with connect(_swap_dsn(admin_dsn, tpl)) as c:
        c.exec_script(sql); c.execute(f"ALTER ROLE ont_app WITH LOGIN PASSWORD '{app_pw}'"); c.execute("SET ROLE ont_auth_owner"); c.execute("INSERT INTO ont_auth.signing_keys(kid, secret, active) VALUES ('k1', $1, true)", [key_sec])
        for info in seed["actors"].values(): c.execute("INSERT INTO ont_auth.principals(actor_pid, roles, active) VALUES ($1::uuid, $2::text[], true)", [info["pid"], "{" + ",".join(info["roles"]) + "}"])
        c.execute("RESET ROLE"); n2p, objs = {n: i["pid"] for n, i in seed["actors"].items()}, seed["objects"]
        for ot in m.object_types.values():
            ppm = {pr: pp for pp, spec in ot.property_policies.items() for pr in spec.properties}
            for row in objs.get(ot.api_name, []):
                bc, bv, ppr = [ot.pk_id], [row["oid"]], {}
                for pr_id, pr in ot.properties.items():
                    v = n2p[row[pr.api_name]] if pr.is_person_id and isinstance(row.get(pr.api_name), str) and row[pr.api_name] in n2p else row.get(pr.api_name)
                    if pr_id in ppm: cs, vs = ppr.setdefault(ppm[pr_id], ([ot.pk_id], [row["oid"]])); cs.append(pr_id); vs.append(v)
                    else: bc.append(pr_id); bv.append(v)
                c.execute(f"INSERT INTO ont_data.{_ident(ot.id)}({', '.join(_ident(x) for x in bc)}) VALUES ({', '.join(f'${i}' for i in range(1, len(bc)+1))})", bv)
                for pp_id, (cs, vs) in ppr.items():
                    if any(x is not None for x in vs[1:]): c.execute(f"INSERT INTO ont_data.{_ident(f'{ot.id}__{pp_id}')}({', '.join(_ident(x) for x in cs)}) VALUES ({', '.join(f'${i}' for i in range(1, len(cs)+1))})", vs)

def _bind(conn, admin_dsn: str, caller, actors: dict, org: str, key_sec: str) -> str | None:
    if isinstance(caller, str): info = actors[caller]; conn.execute("SELECT ont_auth.bind_actor($1)", [sign_token(key_sec, "k1", org, info["pid"], info["roles"])]); return None
    bad, who = caller["bad"], caller.get("as")
    if bad == "unbound": return None
    info, now = (actors[who] if who in actors else next(iter(actors.values()))), int(time.time())
    if bad == "revoked":
        with connect(admin_dsn) as a: a.execute("UPDATE ont_auth.principals SET active = false WHERE actor_pid = $1::uuid", [info["pid"]])
    tok = sign_token(("wrong_" if bad == "forged" else "") + key_sec, "k1", ("other_" if bad == "other_org" else "") + org, info["pid"], info["roles"], iat=(now - 400 if bad == "expired" else None), exp=(now - 100 if bad == "expired" else None))
    conn.execute("SAVEPOINT sp_bind"); failed = False
    try: conn.execute("SELECT ont_auth.bind_actor($1)", [tok])
    except PGError as e:
        if e.code != "42501": raise
        conn.execute("ROLLBACK TO SAVEPOINT sp_bind"); failed = True
    finally: conn.execute("RELEASE SAVEPOINT sp_bind")
    if not failed: raise AssertionError(f"bad token ({bad}) bound")
    return info["pid"] if bad == "revoked" else None

def _dw(conn, tbl: str, kind: str, ot):
    if kind == "truncate": conn.execute(f"TRUNCATE {tbl}")
    elif kind == "delete": conn.execute(f"DELETE FROM {tbl}")
    elif kind == "update": col = _ident(next(iter(ot.properties))) if ot else ("action_type" if "action_log" in tbl else "code"); conn.execute(f"UPDATE {tbl} SET {col} = {col}")
    else: conn.execute(f"INSERT INTO {tbl} DEFAULT VALUES")

def run_replay(admin_dsn: str, model: dict | Model, replay: dict, disputed: set[str] | None = None, app_pw: str | None = None) -> dict:
    m = parse_model(model) if isinstance(model, dict) else model; validate_replay(replay, m)
    disputed, tag, actors = disputed or set(), secrets.token_hex(4), replay["seed"]["actors"]
    tpl, app_pw, key_sec = f"replay_tpl_{tag}", app_pw or secrets.token_hex(12), secrets.token_hex(16)
    ctx = (actors, {n: i["pid"] for n, i in actors.items()}, {i["pid"]: n for n, i in actors.items()}, {ot.api_name: ot for ot in m.object_types.values()}, {ac.api_name: ac for ac in m.action_types.values()}, {p for ac in m.action_types.values() for p, ps in ac.parameters.items() if ps.is_person_id}, m.org_domain, key_sec)
    passed, failed, disp = [], [], []
    _seed_template(admin_dsn, tpl, m, replay["seed"], app_pw, key_sec)
    try:
        for i, case in enumerate(replay["cases"]):
            cdb = f"replay_{tag}_{i}"
            with connect(admin_dsn) as c: c.execute(f"CREATE DATABASE {_ident(cdb)} TEMPLATE {_ident(tpl)}")
            try: _run_case(_swap_dsn(admin_dsn, cdb, "ont_app", app_pw), _swap_dsn(admin_dsn, cdb), case, *ctx); passed.append(case["id"])
            except Exception as exc: (disp if case["id"] in disputed else failed).append({"id": case["id"], "error": str(exc)})
            finally: _drop_db(admin_dsn, cdb)
    finally: _drop_db(admin_dsn, tpl)
    return {"passed": passed, "failed": failed, "disputed": disp}

def _run_case(c_app: str, c_admin: str, case: dict, actors: dict, n2p: dict, p2n: dict, ot_by: dict, ac_by: dict, pp: set[str], org: str, key_sec: str):
    aliases, forbid, trace = {}, case.get("forbid", []), []
    def run_as(conn, caller, fn):
        rpid = None
        try:
            with conn.tx(): rpid = _bind(conn, c_admin, caller, actors, org, key_sec); return fn()
        finally:
            if rpid:
                with connect(c_admin) as a: a.execute("UPDATE ont_auth.principals SET active = true WHERE actor_pid = $1::uuid", [rpid])
    with connect(c_app) as conn:
        for si, st in enumerate(case["steps"]):
            op = st["op"]
            if op == "read":
                ot = ot_by[st["type"]]; cols = ["oid"] + [pr.api_name for pr in ot.properties.values()]; pcols = {pr.api_name for pr in ot.properties.values() if pr.is_person_id}
                raw = run_as(conn, st["caller"], lambda: conn.query(f"SELECT {', '.join(_ident(c) for c in cols)} FROM ont_api.{_ident(st['type'])}"))
                got = [{c: (p2n.get(v, v) if c in pcols and isinstance(v, str) else v) for c, v in zip(cols, r)} for r in raw]
                exp = _subst(st["expect"]["rows"], aliases, {}, set()); es = json.dumps(exp, sort_keys=True, ensure_ascii=False)
                for fb in forbid:
                    if fb not in es and fb in json.dumps(got, ensure_ascii=False): raise AssertionError(f"step {si}: forbid {fb!r} in read")
                if sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in got) != sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in exp): raise AssertionError(f"step {si} read {st['type']}: {got} != {exp}")
            elif op == "action":
                ac = ac_by[st["name"]]; res = run_as(conn, st["caller"], lambda: conn.one(f"SELECT ont_api.{_ident('act_' + ac.id)}($1::jsonb)", [_subst(st.get("params", {}), aliases, n2p, pp)])[0])
                trace.append(json.dumps(res, ensure_ascii=False)); exp = st["expect"]
                if exp.get("ok"):
                    if not res.get("ok"): raise AssertionError(f"step {si} {st['name']} refused: {res}")
                    if "creates" in exp: aliases[exp["creates"]] = res["created_oid"]
                elif res.get("ok") or (res.get("refused") not in exp["refused"] if isinstance(exp["refused"], list) else res.get("refused") != exp["refused"]): raise AssertionError(f"step {si} {st['name']} got {res} != {exp['refused']}")
            elif op == "parallel":
                calls, bar, rl, errs = st["calls"], threading.Barrier(len(st["calls"])), [], []
                def _w(call):
                    try:
                        ac = ac_by[call["name"]]; ps = _subst(call.get("params", {}), aliases, n2p, pp)
                        with connect(c_app) as cw, cw.tx(): _bind(cw, c_admin, call["caller"], actors, org, key_sec); bar.wait(timeout=10); rl.append(cw.one(f"SELECT ont_api.{_ident('act_' + ac.id)}($1::jsonb)", [ps])[0])
                    except Exception as ex: errs.append(ex)
                ts = [threading.Thread(target=_w, args=(c,)) for c in calls]; [t.start() for t in ts]; [t.join(timeout=20) for t in ts]
                if errs: raise AssertionError(f"step {si} parallel: {errs}")
                trace.append(json.dumps(rl, ensure_ascii=False))
                if sum(1 for r in rl if r.get("ok")) != st["expect"]["ok_count"] or sum(1 for r in rl if not r.get("ok")) != st["expect"]["refused_count"]: raise AssertionError(f"step {si} parallel: {rl}")
            elif op == "direct_write":
                t = st["type"]; tbl, ot = ("ont_data.action_log", None) if t == "action_log" else (("ont_data.action_refusals", None) if t == "refusals" else (f"ont_data.{_ident(ot_by[t].id)}", ot_by[t])); code = None
                try: run_as(conn, st["caller"], lambda: _dw(conn, tbl, st["kind"], ot))
                except PGError as e: code = e.code; trace.append(f"{e.code} {e.message} {getattr(e, 'detail', '')}")
                got, want = ("not_allowed" if code == "42501" else f"pg:{code}"), st["expect"]["refused"]
                if (got not in want if isinstance(want, list) else got != want): raise AssertionError(f"step {si} direct_write {t}.{st['kind']} got={got} != {want}")
            elif op == "read_log":
                rows = run_as(conn, st["caller"], lambda: conn.query("SELECT action_api_name, actor_pid, edited_oids, decision_meta FROM ont_api.action_log ORDER BY occurred_at, action_id")); trace.append(json.dumps(rows, ensure_ascii=False))
                if len(rows) != st["expect"]["count"] or ("actions" in st["expect"] and [r[0] for r in rows] != st["expect"]["actions"]): raise AssertionError(f"step {si} read_log: {rows} != {st['expect']}")
            else:
                rows = run_as(conn, st["caller"], lambda: conn.query("SELECT action_api_name, actor_pid, code, failed_criteria FROM ont_api.action_refusals ORDER BY occurred_at, refusal_id")); trace.append(json.dumps(rows, ensure_ascii=False))
                if len(rows) != st["expect"]["count"]: raise AssertionError(f"step {si} read_refusals: {len(rows)} != {st['expect']['count']}")
    if forbid:
        with connect(c_admin) as a:
            for tbl in ("ont_data.action_log", "ont_data.log_payload", "ont_data.action_refusals"): trace.append(json.dumps(a.query(f"SELECT row_to_json(t)::text FROM {tbl} t"), ensure_ascii=False))
        for fb in forbid:
            if fb in "\n".join(trace): raise AssertionError(f"forbid {fb!r} leaked")
