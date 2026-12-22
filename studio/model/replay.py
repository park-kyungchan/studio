"""Engine-neutral studio-replay/v1 runner: fresh seeded DB per case + canary scanner."""
import json, secrets, threading, time
from urllib.parse import urlparse, urlunparse
from studio.db import PGError, connect
from studio.model.compile_pg import compile_pg, sign_token

def _swap_dsn(dsn: str, db: str, user: str | None = None, pw: str | None = None) -> str:
    u = urlparse(dsn)
    return urlunparse((u.scheme, f"{user or u.username}:{pw if pw is not None else (u.password or '')}@{u.hostname or '127.0.0.1'}:{u.port or 5432}", f"/{db}", u.params, u.query, u.fragment))

def _drop_db(admin_dsn: str, db: str):
    with connect(admin_dsn) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()", [db])
        c.execute(f'DROP DATABASE IF EXISTS "{db}"')

def _subst(val, aliases: dict[str, str], n2p: dict[str, str], pkeys: set[str]):
    if isinstance(val, dict):
        return {k: (n2p[v] if k in pkeys and isinstance(v, str) and v in n2p else _subst(v, aliases, n2p, pkeys)) for k, v in val.items()}
    if isinstance(val, list): return [_subst(x, aliases, n2p, pkeys) for x in val]
    return aliases[val[1:]] if isinstance(val, str) and val.startswith("$") and val[1:] in aliases else val

def _seed_template(admin_dsn: str, tpl: str, model: dict, seed: dict, app_pw: str, key_sec: str):
    sql = compile_pg(model)
    with connect(admin_dsn) as c: c.execute(f'CREATE DATABASE "{tpl}"')
    with connect(_swap_dsn(admin_dsn, tpl)) as c:
        c.exec_script(sql)
        c.execute(f"ALTER ROLE ont_app WITH LOGIN PASSWORD '{app_pw}'")
        c.execute("SET ROLE ont_auth_owner")
        c.execute("INSERT INTO ont_auth.signing_keys(kid, secret, active) VALUES ('k1', $1, true)", [key_sec])
        actors = seed.get("actors", {})
        for info in actors.values():
            c.execute("INSERT INTO ont_auth.principals(actor_pid, roles, active) VALUES ($1::uuid, $2::text[], true)", [info["pid"], "{" + ",".join(info["roles"]) + "}"])
        c.execute("RESET ROLE")
        n2p, objs = {n: i["pid"] for n, i in actors.items()}, seed.get("objects", {})
        for ot_id, ot in model["object_types"].items():
            pk = ot["primary_key"]["id"]
            ppm = {pr: pp for pp, spec in ot.get("property_policies", {}).items() for pr in spec["properties"]}
            for row in objs.get(ot["api_name"], []):
                bc, bv, ppr = [pk], [row["oid"]], {}
                for pr_id, pr in ot["properties"].items():
                    v = row.get(pr["api_name"])
                    if pr.get("is_person_id") and isinstance(v, str) and v in n2p: v = n2p[v]
                    if pr_id in ppm:
                        cs, vs = ppr.setdefault(ppm[pr_id], ([pk], [row["oid"]]))
                        cs.append(pr_id); vs.append(v)
                    else: bc.append(pr_id); bv.append(v)
                c.execute(f"INSERT INTO ont_data.{ot_id}({', '.join(bc)}) VALUES ({', '.join(f'${i}' for i in range(1, len(bc)+1))})", bv)
                for pp_id, (cs, vs) in ppr.items():
                    if any(x is not None for x in vs[1:]):
                        c.execute(f"INSERT INTO ont_data.{ot_id}__{pp_id}({', '.join(cs)}) VALUES ({', '.join(f'${i}' for i in range(1, len(cs)+1))})", vs)

def _bind(conn, admin_dsn: str, caller, actors: dict, org: str, key_sec: str) -> str | None:
    if isinstance(caller, str):
        info = actors[caller]
        conn.execute("SELECT ont_auth.bind_actor($1)", [sign_token(key_sec, "k1", org, info["pid"], info["roles"])])
        return None
    bad, who = caller["bad"], caller.get("as")
    if bad == "unbound": return None
    info, now = (actors[who] if who in actors else next(iter(actors.values()))), int(time.time())
    if bad == "forged": tok = sign_token("wrong_" + key_sec, "k1", org, info["pid"], info["roles"])
    elif bad == "expired": tok = sign_token(key_sec, "k1", org, info["pid"], info["roles"], iat=now - 400, exp=now - 100)
    elif bad == "other_org": tok = sign_token(key_sec, "k1", "other_" + org, info["pid"], info["roles"])
    elif bad == "revoked":
        with connect(admin_dsn) as a: a.execute("UPDATE ont_auth.principals SET active = false WHERE actor_pid = $1::uuid", [info["pid"]])
        tok = sign_token(key_sec, "k1", org, info["pid"], info["roles"])
    else: raise ValueError(f"unknown bad caller: {bad}")
    conn.execute("SAVEPOINT sp_bind")
    failed = False
    try: conn.execute("SELECT ont_auth.bind_actor($1)", [tok])
    except PGError as e:
        if e.code != "42501": raise
        conn.execute("ROLLBACK TO SAVEPOINT sp_bind"); failed = True
    finally: conn.execute("RELEASE SAVEPOINT sp_bind")
    if not failed: raise AssertionError(f"bad token ({bad}) bound")
    return info["pid"] if bad == "revoked" else None

def _dw(conn, tbl: str, kind: str, ot: dict | None):
    if kind == "truncate": conn.execute(f"TRUNCATE {tbl}")
    elif kind == "delete": conn.execute(f"DELETE FROM {tbl}")
    elif kind == "update":
        col = next(iter(ot["properties"])) if ot else ("action_type" if "action_log" in tbl else "code")
        conn.execute(f"UPDATE {tbl} SET {col} = {col}")
    elif kind == "insert": conn.execute(f"INSERT INTO {tbl} DEFAULT VALUES")
    else: raise ValueError(kind)

def run_replay(admin_dsn: str, model: dict, replay: dict, disputed: set[str] | None = None, app_pw: str | None = None) -> dict:
    disputed, tag = disputed or set(), secrets.token_hex(4)
    tpl, app_pw, key_sec = f"replay_tpl_{tag}", app_pw or secrets.token_hex(12), secrets.token_hex(16)
    actors = replay["seed"]["actors"]
    ctx = (model, actors, {n: i["pid"] for n, i in actors.items()}, {i["pid"]: n for n, i in actors.items()},
           {ot["api_name"]: (oid, ot) for oid, ot in model["object_types"].items()},
           {ac["api_name"]: (aid, ac) for aid, ac in model["action_types"].items()},
           {p for ac in model["action_types"].values() for p, ps in ac["parameters"].items() if ps.get("is_person_id")},
           model["org_domain"], key_sec)
    passed, failed, disp = [], [], []
    _seed_template(admin_dsn, tpl, model, replay["seed"], app_pw, key_sec)
    try:
        for i, case in enumerate(replay["cases"]):
            cdb = f"replay_{tag}_{i}"
            with connect(admin_dsn) as c: c.execute(f'CREATE DATABASE "{cdb}" TEMPLATE "{tpl}"')
            try:
                _run_case(_swap_dsn(admin_dsn, cdb, "ont_app", app_pw), _swap_dsn(admin_dsn, cdb), case, *ctx)
                passed.append(case["id"])
            except Exception as exc:
                (disp if case["id"] in disputed else failed).append({"id": case["id"], "error": str(exc)})
            finally: _drop_db(admin_dsn, cdb)
    finally: _drop_db(admin_dsn, tpl)
    return {"passed": passed, "failed": failed, "disputed": disp}

def _run_case(c_app: str, c_admin: str, case: dict, model: dict, actors: dict, n2p: dict, p2n: dict, ot_by: dict, ac_by: dict, pp: set[str], org: str, key_sec: str):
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
                _, ot = ot_by[st["type"]]
                cols = ["oid"] + [pr["api_name"] for pr in ot["properties"].values()]
                pcols = {pr["api_name"] for pr in ot["properties"].values() if pr.get("is_person_id")}
                sel = ", ".join(f'"{c}"' for c in cols)
                raw = run_as(conn, st["caller"], lambda: conn.query(f'SELECT {sel} FROM ont_api."{st["type"]}"'))
                got = [{c: (p2n.get(v, v) if c in pcols and isinstance(v, str) else v) for c, v in zip(cols, r)} for r in raw]
                exp = _subst(st["expect"]["rows"], aliases, {}, set())
                es = json.dumps(exp, sort_keys=True, ensure_ascii=False)
                for fb in forbid:
                    if fb not in es and fb in json.dumps(got, ensure_ascii=False): raise AssertionError(f"step {si}: forbid {fb!r} in read")
                if sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in got) != sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in exp):
                    raise AssertionError(f"step {si} read {st['type']}: {got} != {exp}")
            elif op == "action":
                ac_id, _ = ac_by[st["name"]]
                params = _subst(st.get("params", {}), aliases, n2p, pp)
                res = run_as(conn, st["caller"], lambda: conn.one(f"SELECT ont_api.act_{ac_id}($1::jsonb)", [params])[0])
                trace.append(json.dumps(res, ensure_ascii=False)); exp = st["expect"]
                if exp.get("ok"):
                    if not res.get("ok"): raise AssertionError(f"step {si} {st['name']} refused: {res}")
                    if "creates" in exp: aliases[exp["creates"]] = res["created_oid"]
                else:
                    want = exp["refused"]
                    if res.get("ok") or (res.get("refused") not in want if isinstance(want, list) else res.get("refused") != want):
                        raise AssertionError(f"step {si} {st['name']} got {res} != {want}")
            elif op == "parallel":
                calls, bar, rl, errs = st["calls"], threading.Barrier(len(st["calls"])), [], []
                def _w(call):
                    try:
                        aid, _ = ac_by[call["name"]]
                        ps = _subst(call.get("params", {}), aliases, n2p, pp)
                        with connect(c_app) as cw, cw.tx(): _bind(cw, c_admin, call["caller"], actors, org, key_sec); bar.wait(timeout=10); rl.append(cw.one(f"SELECT ont_api.act_{aid}($1::jsonb)", [ps])[0])
                    except Exception as ex: errs.append(ex)
                ts = [threading.Thread(target=_w, args=(c,)) for c in calls]
                for t in ts: t.start()
                for t in ts: t.join(timeout=20)
                if errs: raise AssertionError(f"step {si} parallel: {errs}")
                trace.append(json.dumps(rl, ensure_ascii=False))
                if sum(1 for r in rl if r.get("ok")) != st["expect"]["ok_count"] or sum(1 for r in rl if not r.get("ok")) != st["expect"]["refused_count"]:
                    raise AssertionError(f"step {si} parallel mismatch: {rl}")
            elif op == "direct_write":
                t = st["type"]
                tbl, ot = ("ont_data.action_log", None) if t == "action_log" else (("ont_data.action_refusals", None) if t == "refusals" else (f"ont_data.{ot_by[t][0]}", ot_by[t][1]))
                code = None
                try: run_as(conn, st["caller"], lambda: _dw(conn, tbl, st["kind"], ot))
                except PGError as e: code = e.code; trace.append(f"{e.code} {e.message} {e.detail}")
                if code not in ("42501", "55000", "0A000"): raise AssertionError(f"step {si} direct_write {t}.{st['kind']} code={code}")
            elif op == "read_log":
                rows = run_as(conn, st["caller"], lambda: conn.query("SELECT action_api_name, actor_pid, edited_oids, decision_meta FROM ont_api.action_log ORDER BY occurred_at, action_id"))
                trace.append(json.dumps(rows, ensure_ascii=False))
                if len(rows) != st["expect"]["count"] or ("actions" in st["expect"] and [r[0] for r in rows] != st["expect"]["actions"]):
                    raise AssertionError(f"step {si} read_log: {rows} != {st['expect']}")
            elif op == "read_refusals":
                rows = run_as(conn, st["caller"], lambda: conn.query("SELECT action_api_name, actor_pid, code, failed_criteria FROM ont_api.action_refusals ORDER BY occurred_at, refusal_id"))
                trace.append(json.dumps(rows, ensure_ascii=False))
                if len(rows) != st["expect"]["count"]: raise AssertionError(f"step {si} read_refusals: {len(rows)} != {st['expect']['count']}")
            else: raise ValueError(op)
    if forbid:
        with connect(c_admin) as a:
            for tbl in ("ont_data.action_log", "ont_data.log_payload", "ont_data.action_refusals"):
                trace.append(json.dumps(a.query(f"SELECT row_to_json(t)::text FROM {tbl} t"), ensure_ascii=False))
        joined = "\n".join(trace)
        for fb in forbid:
            if fb in joined: raise AssertionError(f"forbid {fb!r} leaked")
