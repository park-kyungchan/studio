"""PostgreSQL 17 compiler for Studio S1 declared Ontology models.
Corpus: L/K/S = corpus/{L,K,S}.md; [ours] = Studio extensions (MODEL-STEP.md s1-4).
"""
import hashlib, hmac, json, time
from studio.model.validate import validate_model

def sign_token(secret: str, kid: str, org_id: str, actor_pid: str, roles: list[str], iat: int | None = None, exp: int | None = None) -> str:
    now = int(time.time()) if iat is None else iat; e = now + 120 if exp is None else exp  # [ours] Section 3
    body = f"v1|{kid}|{org_id}|{actor_pid}|{','.join(sorted(roles))}|{now}|{e}"
    return f"{body}|{hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()}"

def _lit(v) -> str:
    if v is None: return "NULL"
    if isinstance(v, bool): return "true" if v else "false"
    return str(v) if isinstance(v, int) else "'" + str(v).replace("'", "''") + "'"

def _pg_type(ts, vts: dict) -> tuple[str, list[str]]:  # L9, L12; base-types.md:13-27, value-type-constraints.md:11-31
    if isinstance(ts, str): return {"uuid": "uuid", "string": "text", "integer": "integer"}[ts], []
    if "ref" in ts: return "uuid", []
    vt = vts[ts["value_type"]]
    if vt["base"] == "integer": return "integer", ([f"{{c}} >= {int(vt['min'])}"] if "min" in vt else []) + ([f"{{c}} <= {int(vt['max'])}"] if "max" in vt else [])
    return "text", [f"{{c}} IN ({', '.join(_lit(x) for x in vt['enum'])})"]

def _col_def(pr_id: str, pr: dict, vts: dict, ots: dict) -> str:
    pgt, checks = _pg_type(pr["type"], vts)
    cdef = f"{pr_id} {pgt}" + (" NOT NULL" if pr.get("required") else "")
    if isinstance(pr["type"], dict) and "ref" in pr["type"]:
        ref_ot = pr["type"]["ref"]; cdef += f" REFERENCES ont_data.{ref_ot}({ots[ref_ot]['primary_key']['id']})"
    if "max_bytes" in pr: checks.append(f"pg_catalog.octet_length({pr_id}) <= {int(pr['max_bytes'])}")
    return cdef + "".join(f" CHECK ({ck.format(c=pr_id)})" for ck in checks)

def _topo_objects(ots: dict) -> list[str]:
    seen, out = set(), []
    def visit(o: str):
        if o in seen: return
        seen.add(o)
        for p in ots[o]["properties"].values():
            if isinstance(p["type"], dict) and "ref" in p["type"] and p["type"]["ref"] != o: visit(p["type"]["ref"])
        out.append(o)
    for o in ots: visit(o)
    return out

def _has_actor(n) -> bool:
    if isinstance(n, dict): return ("actor_role" in n or "actor_match" in n) or any(_has_actor(v) for v in n.values())
    return any(_has_actor(x) for x in n) if isinstance(n, list) else False

def _where_sql(w: dict, alias: str, pmap: dict[str, str] | None = None) -> str:
    a, b = w["eq"]; return f"{alias}.{a} = {pmap[b] if (pmap and isinstance(b, str) and b.startswith('$')) else _lit(b)}"

def _path_helper_sql(fn: str, ot_id: str, clause: dict, model: dict) -> tuple[str, str]:
    # [ours] Finding 5: STABLE SECURITY DEFINER path helper owned by ont_policy_reader (BYPASSRLS)
    ots, lks, steps = model["object_types"], model["link_types"], clause["path"]
    wheres = [f"ont_auth.has_role({_lit(clause['role'])})"] if "role" in clause else []
    lk0 = lks[steps[0]["link"]]
    cur_ot, lhs, ret = (lk0["from"], ots[ot_id]["primary_key"]["id"], f"h0.{lk0['via']}") if steps[0]["dir"] == "reverse" else (lk0["to"], lk0["via"], f"h0.{ots[lk0['to']]['primary_key']['id']}")
    joins, cur_a = [f"FROM ont_data.{cur_ot} h0"], "h0"
    if "where" in steps[0]: wheres.append(_where_sql(steps[0]["where"], "h0"))
    if "actor_match" in steps[0]: wheres.append(f"h0.{steps[0]['actor_match']} = ont_auth.actor_pid()")
    for idx, st in enumerate(steps[1:], 1):
        lk, ha = lks[st["link"]], f"h{idx}"
        nxt, on = (lk["from"], f"{ha}.{lk['via']} = {cur_a}.{ots[cur_ot]['primary_key']['id']}") if st["dir"] == "reverse" else (lk["to"], f"{ha}.{ots[lk['to']]['primary_key']['id']} = {cur_a}.{lk['via']}")
        joins.append(f"JOIN ont_data.{nxt} {ha} ON {on}")
        if "where" in st: wheres.append(_where_sql(st["where"], ha))
        if "actor_match" in st: wheres.append(f"{ha}.{st['actor_match']} = ont_auth.actor_pid()")
        cur_ot, cur_a = nxt, ha
    return lhs, f"CREATE FUNCTION ont_pol.{fn}() RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $$ SELECT {ret} {' '.join(joins)} WHERE {' AND '.join(wheres)}; $$;"

def _policy_sql(pol: dict, ot_id: str | None, helpers: list[tuple[str, str]], model: dict) -> str:
    # S3, S4, S7; object-security-policies.md:11-15,51-53,78-84
    parts = []
    for i, cl in enumerate(pol["any"]):
        if "path" in cl:
            fn = f"pol_{ot_id}_path_{i}"; lhs, hsql = _path_helper_sql(fn, ot_id, cl, model)  # type: ignore[arg-type]
            helpers.append((fn, hsql)); parts.append(f"({lhs} IN (SELECT ont_pol.{fn}()))")
        else:
            cs = ([f"ont_auth.has_role({_lit(cl['role'])})"] if "role" in cl else []) + ([f"{cl['actor_match']} = ont_auth.actor_pid()"] if "actor_match" in cl else [])
            parts.append("(" + " AND ".join(cs) + ")")
    return "(" + " OR ".join(parts) + ")" if parts else "false"

def _val_expr(expr, ac: dict, model: dict, pmap: dict[str, str], in_sys: bool) -> str:
    ots, lks = model["object_types"], model["link_types"]
    if isinstance(expr, dict) and "count_linked" in expr:
        cl = expr["count_linked"]; lk = lks[cl["link"]]
        tgt = lk["from"] if cl["dir"] == "reverse" else lk["to"]
        jc = f"e.{lk['via']} = {pmap[cl['from']]}" if cl["dir"] == "reverse" else f"e.{ots[tgt]['primary_key']['id']} = {pmap[cl['from']]}"
        w = f" AND {_where_sql(cl['where'], 'e', pmap)}" if "where" in cl else ""
        return f"(SELECT pg_catalog.count(*)::integer FROM ont_data.{tgt} e WHERE {jc}{w})"
    if isinstance(expr, str) and expr.startswith("$"):
        ps = expr[1:].split(".")
        if len(ps) == 1: return pmap[expr]
        pn, chain = ps[0], ps[1:]; cur_ot = ac["parameters"][pn]["type"]["ref"]
        if not in_sys and len(chain) == 1: return f"v_rec_{pn}.{chain[0]}"
        cur_e = pmap[f"${pn}"] if in_sys else f"v_rec_{pn}.{chain[0]}"
        if not in_sys: cur_ot = ots[cur_ot]["properties"][chain[0]]["type"]["ref"]
        for pr in chain[(0 if in_sys else 1):-1]:
            cur_e = f"(SELECT t.{pr} FROM ont_data.{cur_ot} t WHERE t.{ots[cur_ot]['primary_key']['id']} = {cur_e})"; cur_ot = ots[cur_ot]["properties"][pr]["type"]["ref"]
        return f"(SELECT t.{chain[-1]} FROM ont_data.{cur_ot} t WHERE t.{ots[cur_ot]['primary_key']['id']} = {cur_e})"
    return _lit(expr)

def _crit_sql(n: dict, ac: dict, model: dict, pmap: dict[str, str], in_sys: bool) -> str:
    # K4; submission-criteria.md:15-67 (tri-state fail-closed via COALESCE)
    if "all" in n: return "(" + " AND ".join(f"COALESCE({_crit_sql(x, ac, model, pmap, in_sys)}, false)" for x in n["all"]) + ")"
    if "any" in n: return "(" + " OR ".join(f"COALESCE({_crit_sql(x, ac, model, pmap, in_sys)}, false)" for x in n["any"]) + ")"
    if "none" in n: return "(NOT (" + " OR ".join(f"COALESCE({_crit_sql(x, ac, model, pmap, in_sys)}, false)" for x in n["none"]) + "))"
    if "actor_role" in n: return f"ont_auth.has_role({_lit(n['actor_role'])})"
    if "actor_match" in n: return f"({_val_expr(n['actor_match'], ac, model, pmap, in_sys)} = ont_auth.actor_pid())"
    if "linked" in n:
        ls = n["linked"]; lk = model["link_types"][ls["link"]]
        tgt = lk["from"] if ls["dir"] == "reverse" else lk["to"]
        jc = f"e.{lk['via']} = {pmap[ls['from']]}" if ls["dir"] == "reverse" else f"e.{model['object_types'][tgt]['primary_key']['id']} = {pmap[ls['from']]}"
        return f"EXISTS (SELECT 1 FROM ont_data.{tgt} e WHERE {jc}" + (f" AND {_where_sql(ls['where'], 'e', pmap)}" if "where" in ls else "") + ")"
    for op, sop in (("eq", "="), ("lt", "<"), ("le", "<="), ("gt", ">"), ("ge", ">=")):
        if op in n: return f"({_val_expr(n[op][0], ac, model, pmap, in_sys)} {sop} {_val_expr(n[op][1], ac, model, pmap, in_sys)})"
    raise ValueError(n)

def _pp_map(ot: dict) -> dict[str, str]:
    return {pr: pp_id for pp_id, pp in ot.get("property_policies", {}).items() for pr in pp["properties"]}

def _rls_setup(tbl: str, sel: str, allow_dml: bool = True, grants: str = "ont_app, ont_policy_reader") -> str:
    dml = (f"CREATE POLICY p_{tbl}_ins ON ont_data.{tbl} FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL); "
           f"CREATE POLICY p_{tbl}_upd ON ont_data.{tbl} FOR UPDATE TO ont_owner USING (ont_auth.actor_pid() IS NOT NULL) WITH CHECK (true); "
           f"CREATE POLICY p_{tbl}_del ON ont_data.{tbl} FOR DELETE TO ont_owner USING (ont_auth.actor_pid() IS NOT NULL);") if allow_dml else ""
    return f"ALTER TABLE ont_data.{tbl} ENABLE ROW LEVEL SECURITY; ALTER TABLE ont_data.{tbl} FORCE ROW LEVEL SECURITY; CREATE POLICY p_{tbl}_sel ON ont_data.{tbl} FOR SELECT USING ({sel}); {dml} REVOKE ALL ON ont_data.{tbl} FROM PUBLIC; GRANT SELECT ON ont_data.{tbl} TO {grants};"

def compile_pg(model: dict) -> str:
    """Validate S1 model and compile PostgreSQL 17 DDL/SQL. Emits 0 SQL on refusal."""
    validate_model(model)
    ots, vts, acs, grants, org = model["object_types"], model["value_types"], model["action_types"], model["grants"], model["org_domain"]
    meta_c = " OR ".join(f"ont_auth.has_role({_lit(g['role'])})" for g in grants if g.get("metadata")) or "false"
    log_c = " OR ".join(f"ont_auth.has_role({_lit(g['role'])})" for g in grants if g.get("action_log_read")) or "false"
    # 1. Roles, DB hardening & ont_auth (S1, S3; [ours] Finding 1 & Section 3)
    out = [f"""DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['ont_auth_owner','ont_owner','ont_policy_reader','ont_migrator','ont_app'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = r) THEN EXECUTE pg_catalog.format('CREATE ROLE %I', r); END IF;
  END LOOP;
  EXECUTE pg_catalog.format('REVOKE TEMP ON DATABASE %I FROM PUBLIC', pg_catalog.current_database());
END $$;
ALTER ROLE ont_auth_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE ont_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE ont_policy_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS;
ALTER ROLE ont_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT BYPASSRLS; GRANT ont_owner TO ont_migrator;
ALTER ROLE ont_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE ont_auth_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE ont_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE ont_policy_reader REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
CREATE SCHEMA ont_auth AUTHORIZATION ont_auth_owner; CREATE SCHEMA ont_meta AUTHORIZATION ont_owner; CREATE SCHEMA ont_data AUTHORIZATION ont_owner; CREATE SCHEMA ont_pol AUTHORIZATION ont_policy_reader; CREATE SCHEMA ont_api AUTHORIZATION ont_owner;
REVOKE ALL ON SCHEMA ont_auth, ont_meta, ont_data, ont_pol, ont_api FROM PUBLIC;
GRANT USAGE ON SCHEMA ont_auth TO ont_app, ont_owner, ont_policy_reader; GRANT USAGE ON SCHEMA ont_meta, ont_api TO ont_app; GRANT USAGE ON SCHEMA ont_data TO ont_app, ont_policy_reader; GRANT USAGE ON SCHEMA ont_pol TO ont_app, ont_owner;
SET ROLE ont_auth_owner;
CREATE TABLE ont_auth.org_config (org_id text PRIMARY KEY); INSERT INTO ont_auth.org_config VALUES ({_lit(org)});
CREATE TABLE ont_auth.signing_keys (kid text PRIMARY KEY, secret text NOT NULL, active boolean NOT NULL DEFAULT true);
CREATE TABLE ont_auth.internal_secret (id smallint PRIMARY KEY CHECK (id = 1), secret text NOT NULL);
INSERT INTO ont_auth.internal_secret VALUES (1, pg_catalog.encode(pg_catalog.sha256((pg_catalog.gen_random_uuid()::text || pg_catalog.clock_timestamp()::text)::bytea), 'hex'));
CREATE TABLE ont_auth.principals (actor_pid uuid PRIMARY KEY, roles text[] NOT NULL, active boolean NOT NULL DEFAULT true);
REVOKE ALL ON TABLE ont_auth.org_config, ont_auth.signing_keys, ont_auth.internal_secret, ont_auth.principals FROM PUBLIC;
CREATE FUNCTION ont_auth._hmac_sha256(p_key text, p_msg text) RETURNS text LANGUAGE plpgsql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE v_k bytea := pg_catalog.convert_to(p_key, 'UTF8'); v_i bytea := ''::bytea; v_o bytea := ''::bytea; v_b int; i int;
BEGIN
  IF pg_catalog.octet_length(v_k) > 64 THEN v_k := pg_catalog.sha256(v_k); END IF;
  FOR i IN 0..63 LOOP v_b := CASE WHEN i < pg_catalog.octet_length(v_k) THEN pg_catalog.get_byte(v_k, i) ELSE 0 END; v_i := v_i || pg_catalog.set_byte('\\x00'::bytea, 0, v_b # 54); v_o := v_o || pg_catalog.set_byte('\\x00'::bytea, 0, v_b # 92); END LOOP;
  RETURN pg_catalog.encode(pg_catalog.sha256(v_o || pg_catalog.sha256(v_i || pg_catalog.convert_to(p_msg, 'UTF8'))), 'hex');
END; $$;
CREATE FUNCTION ont_auth.bind_actor(p_token text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE p text[]; v_org text; v_sec text; v_isec text; v_pid uuid; v_roles text[]; v_stored text[]; v_iat bigint; v_exp bigint; v_now bigint; v_pay text;
BEGIN
  PERFORM pg_catalog.set_config('ont.bound', '', true);
  IF p_token IS NULL THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END IF;
  p := pg_catalog.string_to_array(p_token, '|');
  IF pg_catalog.array_length(p, 1) IS DISTINCT FROM 8 OR p[1] <> 'v1' THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END IF;
  BEGIN v_pid := p[4]::uuid; v_iat := p[6]::bigint; v_exp := p[7]::bigint; EXCEPTION WHEN others THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END;
  v_now := pg_catalog.floor(pg_catalog.date_part('epoch', pg_catalog.clock_timestamp()))::bigint;
  IF (v_exp - v_iat) <= 0 OR (v_exp - v_iat) > 300 OR v_iat > v_now + 5 OR v_now >= v_exp THEN RAISE EXCEPTION 'expired_token' USING ERRCODE = '42501'; END IF;
  SELECT org_id INTO v_org FROM ont_auth.org_config LIMIT 1; IF v_org IS DISTINCT FROM p[3] THEN RAISE EXCEPTION 'bad_org' USING ERRCODE = '42501'; END IF;
  SELECT secret INTO v_sec FROM ont_auth.signing_keys WHERE kid = p[2] AND active; IF v_sec IS NULL THEN RAISE EXCEPTION 'bad_kid' USING ERRCODE = '42501'; END IF;
  IF ont_auth._hmac_sha256(v_sec, p[1]||'|'||p[2]||'|'||p[3]||'|'||p[4]||'|'||p[5]||'|'||p[6]||'|'||p[7]) <> p[8] THEN RAISE EXCEPTION 'bad_sig' USING ERRCODE = '42501'; END IF;
  SELECT roles INTO v_stored FROM ont_auth.principals WHERE actor_pid = v_pid AND active; IF NOT FOUND THEN RAISE EXCEPTION 'bad_principal' USING ERRCODE = '42501'; END IF;
  v_roles := CASE WHEN p[5] = '' THEN ARRAY[]::text[] ELSE pg_catalog.string_to_array(p[5], ',') END;
  IF NOT (v_roles <@ v_stored) THEN RAISE EXCEPTION 'bad_roles' USING ERRCODE = '42501'; END IF;
  SELECT secret INTO v_isec FROM ont_auth.internal_secret WHERE id = 1;
  v_pay := v_pid::text||'|'||pg_catalog.array_to_string(v_roles, ',')||'|'||pg_catalog.pg_backend_pid()::text||'|'||pg_catalog.transaction_timestamp()::text||'|'||v_exp::text;
  PERFORM pg_catalog.set_config('ont.bound', v_pay || '|' || ont_auth._hmac_sha256(v_isec, v_pay), true);
END; $$;
CREATE FUNCTION ont_auth.actor_pid() RETURNS uuid LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE raw text := pg_catalog.current_setting('ont.bound', true); p text[]; v_isec text; v_pid uuid; v_roles text[]; v_ok boolean;
BEGIN
  IF raw IS NULL OR raw = '' THEN RETURN NULL; END IF;
  p := pg_catalog.string_to_array(raw, '|');
  IF pg_catalog.array_length(p, 1) IS DISTINCT FROM 6 OR p[3] <> pg_catalog.pg_backend_pid()::text OR p[4] <> pg_catalog.transaction_timestamp()::text OR pg_catalog.floor(pg_catalog.date_part('epoch', pg_catalog.clock_timestamp()))::bigint >= p[5]::bigint THEN RETURN NULL; END IF;
  SELECT secret INTO v_isec FROM ont_auth.internal_secret WHERE id = 1;
  IF ont_auth._hmac_sha256(v_isec, p[1]||'|'||p[2]||'|'||p[3]||'|'||p[4]||'|'||p[5]) <> p[6] THEN RETURN NULL; END IF;
  v_pid := p[1]::uuid; v_roles := CASE WHEN p[2] = '' THEN ARRAY[]::text[] ELSE pg_catalog.string_to_array(p[2], ',') END;
  SELECT EXISTS(SELECT 1 FROM ont_auth.principals pr WHERE pr.actor_pid = v_pid AND pr.active AND v_roles <@ pr.roles) INTO v_ok;
  RETURN CASE WHEN v_ok THEN v_pid ELSE NULL END;
EXCEPTION WHEN others THEN RETURN NULL;
END; $$;
CREATE FUNCTION ont_auth.has_role(p_role text) RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE raw text := pg_catalog.current_setting('ont.bound', true); p text[];
BEGIN IF ont_auth.actor_pid() IS NULL THEN RETURN false; END IF; p := pg_catalog.string_to_array(raw, '|'); RETURN p[2] <> '' AND p_role = ANY(pg_catalog.string_to_array(p[2], ',')); END; $$;
CREATE FUNCTION ont_auth.is_live_principal(p_pid uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$ SELECT EXISTS(SELECT 1 FROM ont_auth.principals pr WHERE pr.actor_pid = p_pid AND pr.active); $$;
REVOKE ALL ON FUNCTION ont_auth._hmac_sha256(text, text), ont_auth.bind_actor(text), ont_auth.actor_pid(), ont_auth.has_role(text), ont_auth.is_live_principal(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ont_auth.bind_actor(text) TO ont_app; GRANT EXECUTE ON FUNCTION ont_auth.actor_pid(), ont_auth.has_role(text) TO ont_app, ont_owner, ont_policy_reader; GRANT EXECUTE ON FUNCTION ont_auth.is_live_principal(uuid) TO ont_owner;
RESET ROLE;"""]

    # 2. ont_meta + ont_data tables & log tables (L5, L7-L9, L12-L13, S1, S4, K12, L44, [ours])
    pp_guards = [f"(NOT (recorded_props && ARRAY[{','.join(_lit(p) for p in pp['properties'])}]::text[]) OR {_policy_sql(pp['policy'], None, [], model)})"
                 for ot in ots.values() for pp in ot.get("property_policies", {}).values()]
    lp_c = f"({log_c})" + ("" if not pp_guards else " AND " + " AND ".join(pp_guards))
    out.append(f"""SET ROLE ont_owner;
CREATE TABLE ont_meta.model_metadata (org_domain text PRIMARY KEY, version integer NOT NULL, model_json jsonb NOT NULL);
INSERT INTO ont_meta.model_metadata VALUES ({_lit(org)}, {int(model['version'])}, {_lit(json.dumps(model))}::jsonb);
ALTER TABLE ont_meta.model_metadata ENABLE ROW LEVEL SECURITY; ALTER TABLE ont_meta.model_metadata FORCE ROW LEVEL SECURITY;
CREATE POLICY p_meta_sel ON ont_meta.model_metadata FOR SELECT USING ({meta_c}); REVOKE ALL ON ont_meta.model_metadata FROM PUBLIC; GRANT SELECT ON ont_meta.model_metadata TO ont_app;
CREATE FUNCTION ont_data._block_append_only() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, pg_temp AS $$ BEGIN RAISE EXCEPTION 'append_only_violation' USING ERRCODE = '42501'; END; $$;
REVOKE ALL ON FUNCTION ont_data._block_append_only() FROM PUBLIC;""")
    for ot_id in _topo_objects(ots):
        ot, pk, ppm = ots[ot_id], ots[ot_id]["primary_key"]["id"], _pp_map(ots[ot_id])
        cols = [f"{pk} uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid()"] + [_col_def(p, pr, vts, ots) for p, pr in ot["properties"].items() if p not in ppm] + [f"CONSTRAINT uq_{ot_id}_{i} UNIQUE ({', '.join(uc)})" for i, uc in enumerate(ot.get("unique", []))]
        out.append(f"CREATE TABLE ont_data.{ot_id} ({', '.join(cols)});")
        if ot.get("append_only"): out.append(f"CREATE TRIGGER tr_ao_{ot_id} BEFORE UPDATE OR DELETE OR TRUNCATE ON ont_data.{ot_id} FOR EACH STATEMENT EXECUTE FUNCTION ont_data._block_append_only();")
        for pp_id, pp in ot.get("property_policies", {}).items():
            pcols = [f"{pk} uuid PRIMARY KEY REFERENCES ont_data.{ot_id}({pk}) ON DELETE CASCADE"] + [_col_def(p, ot["properties"][p], vts, ots) for p in pp["properties"]]
            out.append(f"CREATE TABLE ont_data.{ot_id}__{pp_id} ({', '.join(pcols)});")
    out.append(f"""CREATE TABLE ont_data.action_log (action_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), request_id uuid UNIQUE, action_type text NOT NULL, action_api_name text NOT NULL, actor_pid uuid NOT NULL, edited_oids uuid[] NOT NULL, decision_meta jsonb NOT NULL DEFAULT '{{}}'::jsonb, occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp());
CREATE TRIGGER tr_ao_action_log BEFORE UPDATE OR DELETE OR TRUNCATE ON ont_data.action_log FOR EACH STATEMENT EXECUTE FUNCTION ont_data._block_append_only();
{_rls_setup("action_log", log_c, False)} CREATE POLICY p_al_ins ON ont_data.action_log FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
CREATE TABLE ont_data.log_payload (payload_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), action_id uuid NOT NULL REFERENCES ont_data.action_log(action_id), subject_oid uuid NOT NULL, recorded_props text[] NOT NULL, body jsonb NOT NULL);
{_rls_setup("log_payload", lp_c, False)} CREATE POLICY p_lp_ins ON ont_data.log_payload FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
CREATE TABLE ont_data.action_refusals (refusal_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), action_type text NOT NULL, action_api_name text NOT NULL, actor_pid uuid, code text NOT NULL, failed_criteria text[] NOT NULL, occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp());
{_rls_setup("action_refusals", log_c, False, "ont_app")} CREATE POLICY p_ar_ins ON ont_data.action_refusals FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
RESET ROLE;""")

    # 3. ont_pol BYPASSRLS path helpers & as_system boolean helpers ([ours] Finding 5 & 6)
    path_helpers: list[tuple[str, str]] = []
    pol_sqls = {ot_id: _policy_sql(ot["object_policy"], ot_id, path_helpers, model) for ot_id, ot in ots.items()}
    sys_helpers, sys_map = [], {}
    for ac_id, ac in acs.items():
        for ci, crit in enumerate(ac["submission_criteria"]):
            if crit["view"] != "as_system": continue
            fn, pnames = f"crit_{ac_id}_{ci}", list(ac["parameters"])
            pmap = {f"${p}": f"p_{p}" for p in pnames}
            types = [_pg_type(ac["parameters"][p]["type"], vts)[0] for p in pnames]
            args = ", ".join(f"p_{p} {t}" for p, t in zip(pnames, types))
            sys_helpers.append((fn, ", ".join(types), f"CREATE FUNCTION ont_pol.{fn}({args}) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $$ SELECT COALESCE(({_crit_sql(crit, ac, model, pmap, True)}), false); $$;"))
            sys_map[(ac_id, ci)] = (fn, pnames)
    out.append("SET ROLE ont_policy_reader;")
    out += [f"{sql} REVOKE ALL ON FUNCTION ont_pol.{fn}() FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_pol.{fn}() TO ont_app, ont_owner;" for fn, sql in path_helpers]
    out += [f"{sql} REVOKE ALL ON FUNCTION ont_pol.{fn}({sig}) FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_pol.{fn}({sig}) TO ont_owner;" for fn, sig, sql in sys_helpers]
    out.append("RESET ROLE; SET ROLE ont_owner;")

    # 4. RLS policies + SECURITY INVOKER views + SECURITY DEFINER actions (S4, S5, K1-K6)
    for ot_id, ot in ots.items():
        rc = " OR ".join(f"ont_auth.has_role({_lit(g['role'])})" for g in grants if ot_id in g.get("read", [])) or "false"
        out.append(_rls_setup(ot_id, f"({rc}) AND {pol_sqls[ot_id]}"))
        out += [_rls_setup(f"{ot_id}__{pp_id}", _policy_sql(pp["policy"], None, [], model)) for pp_id, pp in ot.get("property_policies", {}).items()]
        pk, ppm, ppa = ot["primary_key"]["id"], _pp_map(ot), {pp_id: f"p{i}" for i, pp_id in enumerate(ot.get("property_policies", {}))}
        sel = [f'b.{pk} AS "oid"'] + [f'{(ppa[ppm[p]] if p in ppm else "b")}.{p} AS "{pr["api_name"]}"' for p, pr in ot["properties"].items()]
        jns = " ".join(f"LEFT JOIN ont_data.{ot_id}__{pp_id} {a} ON {a}.{pk} = b.{pk}" for pp_id, a in ppa.items())
        out.append(f'CREATE VIEW ont_api."{ot["api_name"]}" WITH (security_invoker = true) AS SELECT {", ".join(sel)} FROM ont_data.{ot_id} b {jns}; REVOKE ALL ON ont_api."{ot["api_name"]}" FROM PUBLIC; GRANT SELECT ON ont_api."{ot["api_name"]}" TO ont_app;')
    out.append("""CREATE VIEW ont_api.metadata WITH (security_invoker = true) AS SELECT org_domain, version, model_json FROM ont_meta.model_metadata;
CREATE VIEW ont_api.action_log WITH (security_invoker = true) AS SELECT action_id, request_id, action_type, action_api_name, actor_pid, edited_oids, decision_meta, occurred_at FROM ont_data.action_log;
CREATE VIEW ont_api.log_payload WITH (security_invoker = true) AS SELECT payload_id, action_id, subject_oid, recorded_props, body FROM ont_data.log_payload;
CREATE VIEW ont_api.action_refusals WITH (security_invoker = true) AS SELECT refusal_id, action_type, action_api_name, actor_pid, code, failed_criteria, occurred_at FROM ont_data.action_refusals;
REVOKE ALL ON ont_api.metadata, ont_api.action_log, ont_api.log_payload, ont_api.action_refusals FROM PUBLIC; GRANT SELECT ON ont_api.metadata, ont_api.action_log, ont_api.log_payload, ont_api.action_refusals TO ont_app;
CREATE FUNCTION ont_api._refuse(p_ac text, p_api text, p_actor uuid, p_ref text, p_code text, p_fail text[]) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $$
BEGIN INSERT INTO ont_data.action_refusals(action_type, action_api_name, actor_pid, code, failed_criteria) VALUES (p_ac, p_api, p_actor, p_code, p_fail); RETURN pg_catalog.jsonb_build_object('ok', false, 'refused', p_ref, 'code', p_code); END; $$;
REVOKE ALL ON FUNCTION ont_api._refuse(text, text, uuid, text, text, text[]) FROM PUBLIC;""")
    out += [_compile_action(ac_id, ac, model, sys_map) for ac_id, ac in acs.items()]
    return "\n".join(out + ["RESET ROLE;"]) + "\n"

def _compile_action(ac_id: str, ac: dict, model: dict, sys_map: dict) -> str:
    # K1, K3, K4, K6, K12, L44; [ours] READ COMMITTED + locks + count_linked + refusal separation
    ots, vts, grants, api = model["object_types"], model["value_types"], model["grants"], ac["api_name"]
    ref = lambda cat, code: f"RETURN ont_api._refuse({_lit(ac_id)}, {_lit(api)}, v_actor, {_lit(cat)}, {_lit(code)}, ARRAY[{_lit(code)}]);"
    gc = " OR ".join(f"ont_auth.has_role({_lit(g['role'])})" for g in grants if ac_id in g.get("actions", [])) or "false"
    decls = ["v_actor uuid; v_req_id uuid; v_action_id uuid; v_created_oid uuid; v_edited_oids uuid[] := ARRAY[]::uuid[]; v_ok boolean; v_sub uuid;"]
    body = [
        "v_actor := ont_auth.actor_pid();",
        "IF v_actor IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok', false, 'refused', 'not_visible', 'code', 'unauthenticated'); END IF;",
        f"IF NOT ({gc}) THEN {ref('not_allowed', 'grant_denied')} END IF;",
        f"IF p_params IS NULL OR pg_catalog.jsonb_typeof(p_params) <> 'object' THEN {ref('invalid', 'invalid_params')} END IF;",
        f"IF (p_params ? '_request_id') AND pg_catalog.jsonb_typeof(p_params->'_request_id') = 'string' THEN BEGIN v_req_id := (p_params->>'_request_id')::uuid; EXCEPTION WHEN others THEN {ref('invalid', 'invalid_request_id')} END; END IF;",
    ]
    refs, pmap = [], {}
    for pn, ps in ac["parameters"].items():
        pgt, _ = _pg_type(ps["type"], vts); vn = pmap[f"${pn}"] = f"v_p_{pn}"; decls.append(f"{vn} {pgt};")
        req, ts, inv = ps.get("required", False), ps["type"], ref("invalid", f"invalid_{pn}")
        body.append(f"IF NOT (p_params ? {_lit(pn)}) OR pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) = 'null' THEN " + (ref("invalid", f"missing_{pn}") if req else f"{vn} := NULL;") + " ELSE")
        if ts == "string":
            body.append(f"  IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'string' THEN {inv} END IF; {vn} := p_params->>{_lit(pn)};")
            if req: body.append(f"  IF pg_catalog.regexp_replace({vn}, E'[\\\\s\\\\u00a0\\\\u200b-\\\\u200d\\\\ufeff]+', '', 'g') = '' THEN {inv} END IF;")
            if "max_bytes" in ps: body.append(f"  IF pg_catalog.octet_length({vn}) > {int(ps['max_bytes'])} THEN {inv} END IF;")
        elif ts == "uuid" or (isinstance(ts, dict) and "ref" in ts):
            body.append(f"  IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'string' OR NOT ((p_params->>{_lit(pn)}) ~* '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') THEN {inv} END IF; {vn} := (p_params->>{_lit(pn)})::uuid;")
            if ps.get("is_person_id"): body.append(f"  IF NOT ont_auth.is_live_principal({vn}) THEN {inv} END IF;")
            if isinstance(ts, dict) and "ref" in ts: refs.append((pn, ts["ref"])); decls.append(f"v_rec_{pn} ont_data.{ts['ref']}%ROWTYPE;")
        elif ts == "integer" or (isinstance(ts, dict) and "value_type" in ts and vts[ts["value_type"]]["base"] == "integer"):
            body.append(f"  IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'number' OR NOT ((p_params->>{_lit(pn)}) ~ '^-?[0-9]+$') THEN {inv} END IF; BEGIN {vn} := (p_params->>{_lit(pn)})::integer; EXCEPTION WHEN others THEN {inv} END;")
            if isinstance(ts, dict) and "value_type" in ts:
                vt = vts[ts["value_type"]]
                if "min" in vt: body.append(f"  IF {vn} < {int(vt['min'])} THEN {inv} END IF;")
                if "max" in vt: body.append(f"  IF {vn} > {int(vt['max'])} THEN {inv} END IF;")
        elif isinstance(ts, dict) and "value_type" in ts and vts[ts["value_type"]]["base"] == "string":
            vals = ", ".join(_lit(x) for x in vts[ts["value_type"]]["enum"])
            body.append(f"  IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'string' OR NOT ((p_params->>{_lit(pn)}) IN ({vals})) THEN {inv} END IF; {vn} := p_params->>{_lit(pn)};")
        body.append("END IF;")

    for pn, ot_id in refs: body.append(f"SELECT * INTO v_rec_{pn} FROM ont_data.{ot_id} WHERE {ots[ot_id]['primary_key']['id']} = v_p_{pn}; IF NOT FOUND THEN {ref('not_visible', 'target_not_visible')} END IF;")
    if ac.get("locks"):  # Deterministic locks in READ COMMITTED ([ours] Section 4)
        decls.append("v_lock_oid uuid;"); body.append("SET LOCAL lock_timeout = '2s';")
        rl = [(ac["parameters"][p[0]]["type"]["ref"], f"v_p_{p[0]}") if len(p) == 1 else (ots[ac["parameters"][p[0]]["type"]["ref"]]["properties"][p[1]]["type"]["ref"], f"v_rec_{p[0]}.{p[1]}") for lk in ac["locks"] for p in [lk[1:].split(".")]]
        for ot_id, oe in sorted(rl): body.append(f"v_lock_oid := {oe}; PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended({_lit(ot_id + ':')} || v_lock_oid::text, 0)); PERFORM 1 FROM ont_data.{ot_id} WHERE {ots[ot_id]['primary_key']['id']} = v_lock_oid FOR NO KEY UPDATE;")
        for pn, ot_id in refs: body.append(f"SELECT * INTO v_rec_{pn} FROM ont_data.{ot_id} WHERE {ots[ot_id]['primary_key']['id']} = v_p_{pn}; IF NOT FOUND THEN {ref('not_visible', 'target_not_visible')} END IF;")
    for ci, crit in enumerate(ac["submission_criteria"]):  # K4
        cat = "not_allowed" if _has_actor(crit) else "rule"
        ev = f"ont_pol.{sys_map[(ac_id, ci)][0]}({', '.join('v_p_' + p for p in sys_map[(ac_id, ci)][1])})" if crit["view"] == "as_system" else f"COALESCE(({_crit_sql(crit, ac, model, pmap, False)}), false)"
        body.append(f"v_ok := {ev}; IF NOT v_ok THEN {ref(cat, crit['code'])} END IF;")

    hidden_p, rec_props, rsqls = set(), [], []
    subjs = ["v_actor"] + [f"v_p_{p}" for p, ps in ac["parameters"].items() if ps.get("is_person_id")] + [f"v_rec_{pn}.{pr_id}" for pn, ot_id in refs for pr_id, pr in ots[ot_id]["properties"].items() if pr.get("is_person_id")]
    for r in ac["rules"]:
        if "create_object" in r:
            ot_id = r["create_object"]; pk, ppm = ots[ot_id]["primary_key"]["id"], _pp_map(ots[ot_id]); bc, bv, pps = [], [], {}
            for pr_id, v in r["set"].items():
                ve = pmap[v] if (isinstance(v, str) and v.startswith("$")) else _lit(v)
                if pr_id in ppm:
                    pps.setdefault(ppm[pr_id], []).append((pr_id, ve))
                    if isinstance(v, str) and v.startswith("$"): hidden_p.add(v[1:])
                else: bc.append(pr_id); bv.append(ve); rec_props.append(pr_id)
            rsqls.append(f"v_created_oid := pg_catalog.gen_random_uuid(); INSERT INTO ont_data.{ot_id}({pk}, {', '.join(bc)}) VALUES (v_created_oid, {', '.join(bv)}); v_edited_oids := pg_catalog.array_append(v_edited_oids, v_created_oid);")
            rsqls += [f"IF {' OR '.join(f'{ve} IS NOT NULL' for _, ve in ps)} THEN INSERT INTO ont_data.{ot_id}__{pp_id}({pk}, {', '.join(p for p, _ in ps)}) VALUES (v_created_oid, {', '.join(ve for _, ve in ps)}); END IF;" for pp_id, ps in pps.items()]
        elif "modify_object" in r:
            ot_id = r["modify_object"]; pk, ppm, tv = ots[ot_id]["primary_key"]["id"], _pp_map(ots[ot_id]), pmap[r["target"]]; bs, pps = [], {}
            for pr_id, v in r["set"].items():
                ve = pmap[v] if (isinstance(v, str) and v.startswith("$")) else _lit(v)
                if pr_id in ppm:
                    pps.setdefault(ppm[pr_id], []).append((pr_id, ve))
                    if isinstance(v, str) and v.startswith("$"): hidden_p.add(v[1:])
                else: bs.append(f"{pr_id} = {ve}"); rec_props.append(pr_id)
            if bs: rsqls.append(f"UPDATE ont_data.{ot_id} SET {', '.join(bs)} WHERE {pk} = {tv};")
            rsqls += [f"INSERT INTO ont_data.{ot_id}__{pp_id}({pk}, {', '.join(p for p, _ in ps)}) VALUES ({tv}, {', '.join(ve for _, ve in ps)}) ON CONFLICT ({pk}) DO UPDATE SET {', '.join(f'{p} = EXCLUDED.{p}' for p, _ in ps)};" for pp_id, ps in pps.items()]
            rsqls.append(f"v_edited_oids := pg_catalog.array_append(v_edited_oids, {tv});")
        elif "delete_object" in r:
            ot_id, tv = r["delete_object"], pmap[r["target"]]
            rsqls.append(f"DELETE FROM ont_data.{ot_id} WHERE {ots[ot_id]['primary_key']['id']} = {tv}; v_edited_oids := pg_catalog.array_append(v_edited_oids, {tv});")

    safe_kv = [f"'action', {_lit(api)}"] + [f"{_lit(p)}, v_p_{p}" for p in ac["parameters"] if p not in hidden_p]
    rpa = "ARRAY[" + ",".join(_lit(p) for p in sorted(set(rec_props))) + "]::text[]"
    body.append("BEGIN\n  " + "\n  ".join(rsqls) + f"""
  v_action_id := pg_catalog.gen_random_uuid();
  INSERT INTO ont_data.action_log(action_id, request_id, action_type, action_api_name, actor_pid, edited_oids, decision_meta) VALUES (v_action_id, v_req_id, {_lit(ac_id)}, {_lit(api)}, v_actor, v_edited_oids, pg_catalog.jsonb_build_object('edited_count', pg_catalog.cardinality(v_edited_oids)));
  FOR v_sub IN SELECT DISTINCT x FROM pg_catalog.unnest(ARRAY[{', '.join(subjs)}]::uuid[]) AS x WHERE x IS NOT NULL LOOP
    INSERT INTO ont_data.log_payload(action_id, subject_oid, recorded_props, body) VALUES (v_action_id, v_sub, {rpa}, pg_catalog.jsonb_build_object({', '.join(safe_kv)}));
  END LOOP;
EXCEPTION
  WHEN unique_violation THEN {ref('rule', 'unique_violation')}
  WHEN check_violation OR not_null_violation OR invalid_text_representation THEN {ref('invalid', 'constraint_violation')}
  WHEN lock_not_available THEN {ref('rule', 'lock_timeout')}
  WHEN foreign_key_violation THEN {ref('rule', 'fk_violation')}
END;
RETURN pg_catalog.jsonb_build_object('ok', true, 'action_id', v_action_id, 'created_oid', v_created_oid, 'edited_oids', v_edited_oids);""")
    return f"CREATE FUNCTION ont_api.act_{ac_id}(p_params jsonb) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_pol, ont_auth, ont_api, pg_temp AS $$\nDECLARE {' '.join(decls)}\nBEGIN\n  " + "\n  ".join(body) + f"\nEND; $$;\nREVOKE ALL ON FUNCTION ont_api.act_{ac_id}(jsonb) FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_api.act_{ac_id}(jsonb) TO ont_app;"
