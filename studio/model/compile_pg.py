"""PostgreSQL 17 compiler for Studio S1 declared Ontology models (compiles only typed Model AST).
Corpus: L/K/S = corpus/{L,K,S}.md; [ours] = Studio extensions (MODEL-STEP.md s1-4).
"""
from __future__ import annotations
import hashlib, hmac, time
from studio.model.validate import ActionType, CritExpr, Model, ObjectType, Policy, PolicyClause, Prop, RefPath, TypeRef, ValExpr, WhereEq, expr_has_actor, parse_model

# Unicode visible-character whitelist via PG17 built-in pg_c_utf8 collation (Rule 24)
_VIS_SQL = """(pg_catalog.regexp_replace({v}, E'[\\\\u115f\\\\u1160\\\\u2800\\\\u3164\\\\uffa0]+', '', 'g') COLLATE pg_catalog."pg_c_utf8" ~ '[[:alnum:][:punct:]]')"""

def sign_token(secret: str, kid: str, org_id: str, actor_pid: str, roles: list[str], iat: int | None = None, exp: int | None = None) -> str:
    now = int(time.time()) if iat is None else iat; e = now + 120 if exp is None else exp  # [ours] Section 3
    body = f"v1|{kid}|{org_id}|{actor_pid}|{','.join(sorted(roles))}|{now}|{e}"
    return f"{body}|{hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()}"

_ident = lambda name: '"' + name.replace('"', '""') + '"'
_lit = lambda v: "NULL" if v is None else (("true" if v else "false") if isinstance(v, bool) else (str(v) if isinstance(v, int) else "'" + str(v).replace("'", "''") + "'"))
_pp_map = lambda ot: {pr: pp_id for pp_id, pp in ot.property_policies.items() for pr in pp.properties}
_where_sql = lambda w, alias, pmap=None: f"{alias}.{_ident(w.prop_id)} = {pmap[w.rhs_param] if (w.rhs_param is not None and pmap is not None) else _lit(w.rhs_lit)}"

def _pg_type(t: TypeRef, m: Model) -> tuple[str, list[str]]:  # L9, L12; base-types.md:13-27, value-type-constraints.md:11-31
    if t.kind != "value_type": return {"uuid": "uuid", "ref": "uuid", "string": "text", "integer": "integer"}[t.kind], []
    vt = m.value_types[t.target]
    if vt.base == "integer": return "integer", ([f"{{c}} >= {int(vt.min)}"] if vt.min is not None else []) + ([f"{{c}} <= {int(vt.max)}"] if vt.max is not None else [])
    return "text", [f"{{c}} IN ({', '.join(_lit(x) for x in vt.enum)})"]

def _col_def(pr: Prop, ot: ObjectType, m: Model) -> str:
    pgt, cks = _pg_type(pr.type, m); col = _ident(pr.id)
    cdef = f"{col} {pgt}" + (" NOT NULL" if pr.required else "") + (f" REFERENCES ont_data.{_ident(m.object_types[pr.type.target].id)}({_ident(m.object_types[pr.type.target].pk_id)})" if pr.type.kind == "ref" else "")
    if pr.max_bytes is not None: cks.append(f"pg_catalog.octet_length({col}) <= {int(pr.max_bytes)}")
    if pr.id == ot.title_prop and pr.type.kind == "string": cks.append(_VIS_SQL.format(v=col))
    return cdef + "".join(f" CHECK ({ck.format(c=col)})" for ck in cks)

def _topo_objects(m: Model) -> list[str]:
    seen, out = set(), []
    def visit(o: str):
        if o in seen: return
        seen.add(o)
        for p in m.object_types[o].properties.values():
            if p.type.kind == "ref" and p.type.target != o: visit(p.type.target)
        out.append(o)
    for o in m.object_types: visit(o)
    return out

def _path_helper_sql(fn: str, ot: ObjectType, cl: PolicyClause, m: Model) -> tuple[str, str]:
    # [ours] Finding 5: STABLE SECURITY DEFINER path helper owned by ont_policy_reader (BYPASSRLS)
    s0 = cl.path[0]; wheres = [f"ont_auth.has_role({_lit(cl.role)})"] if cl.role is not None else []
    lhs, ret = (ot.pk_id, f"h0.{_ident(s0.via_col)}") if s0.dir == "reverse" else (s0.via_col, f"h0.{_ident(s0.target_pk)}")
    joins, cur_ot, cur_a = [f"FROM ont_data.{_ident(s0.target_ot)} h0"], s0.target_ot, "h0"
    if s0.where: wheres.append(_where_sql(s0.where, "h0"))
    if s0.actor_match: wheres.append(f"h0.{_ident(s0.actor_match)} = ont_auth.actor_pid()")
    for idx, st in enumerate(cl.path[1:], 1):
        ha = f"h{idx}"; on = f"{ha}.{_ident(st.via_col)} = {cur_a}.{_ident(m.object_types[cur_ot].pk_id)}" if st.dir == "reverse" else f"{ha}.{_ident(st.target_pk)} = {cur_a}.{_ident(st.via_col)}"
        joins.append(f"JOIN ont_data.{_ident(st.target_ot)} {ha} ON {on}")
        if st.where: wheres.append(_where_sql(st.where, ha))
        if st.actor_match: wheres.append(f"{ha}.{_ident(st.actor_match)} = ont_auth.actor_pid()")
        cur_ot, cur_a = st.target_ot, ha
    return lhs, f"CREATE FUNCTION ont_pol.{_ident(fn)}() RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $$ SELECT {ret} {' '.join(joins)} WHERE {' AND '.join(wheres)}; $$;"

def _policy_sql(pol: Policy, ot: ObjectType | None, helpers: list[tuple[str, str]], m: Model) -> str:
    # S3, S4, S7; object-security-policies.md:11-15,51-53,78-84
    parts = []
    for i, cl in enumerate(pol.clauses):
        cs = ([f"ont_auth.has_role({_lit(cl.role)})"] if cl.role else []) + ([f"{_ident(cl.actor_match)} = ont_auth.actor_pid()"] if cl.actor_match else [])
        if cl.path: fn = f"pol_{ot.id}_path_{i}"; lhs, hsql = _path_helper_sql(fn, ot, cl, m); helpers.append((fn, hsql)); cs.append(f"({_ident(lhs)} IN (SELECT ont_pol.{_ident(fn)}()))")
        parts.append("(" + " AND ".join(cs) + ")")
    return "(" + " OR ".join(parts) + ")" if parts else "false"

def _ref_sql(rp: RefPath, m: Model, pmap: dict[str, str], in_sys: bool) -> str:
    if not rp.steps: return pmap[rp.param]
    cur = pmap[rp.param] if in_sys else f"{_ident('v_rec_' + rp.param)}.{_ident(rp.steps[0][1])}"
    for ot_id, pr_id in rp.steps[(0 if in_sys else 1):]: cur = f"(SELECT t.{_ident(pr_id)} FROM ont_data.{_ident(ot_id)} t WHERE t.{_ident(m.object_types[ot_id].pk_id)} = {cur})"
    return cur

def _val_sql(v: ValExpr, m: Model, pmap: dict[str, str], in_sys: bool) -> str:
    if v.kind != "count_linked": return _lit(v.lit) if v.kind == "lit" else _ref_sql(v.ref, m, pmap, in_sys)
    lk = m.link_types[v.link_id]; tgt = lk.from_ot if v.dir == "reverse" else lk.to_ot; fr = _ref_sql(v.from_ref, m, pmap, in_sys)
    jc = f"e.{_ident(lk.via)} = {fr}" if v.dir == "reverse" else f"e.{_ident(m.object_types[tgt].pk_id)} = {fr}"
    return f"(SELECT pg_catalog.count(*)::integer FROM ont_data.{_ident(tgt)} e WHERE {jc}" + (f" AND {_where_sql(v.where, 'e', pmap)}" if v.where else "") + ")"

def _crit_sql(e: CritExpr, m: Model, pmap: dict[str, str], in_sys: bool) -> str:
    # K4; submission-criteria.md:15-67 (tri-state fail-closed: none uses COALESCE(..., true))
    if e.op == "all": return "(" + " AND ".join(f"COALESCE(({_crit_sql(c, m, pmap, in_sys)}), false)" for c in e.children) + ")"
    if e.op == "any": return "(" + " OR ".join(f"COALESCE(({_crit_sql(c, m, pmap, in_sys)}), false)" for c in e.children) + ")"
    if e.op == "none": return "(NOT (" + " OR ".join(f"COALESCE(({_crit_sql(c, m, pmap, in_sys)}), true)" for c in e.children) + "))"
    if e.op == "actor_role": return f"ont_auth.has_role({_lit(e.role)})"
    if e.op == "actor_match": return f"({_ref_sql(e.ref, m, pmap, in_sys)} = ont_auth.actor_pid())"
    if e.op == "linked":
        lk = m.link_types[e.link_id]; tgt = lk.from_ot if e.dir == "reverse" else lk.to_ot; fr = _ref_sql(e.from_ref, m, pmap, in_sys)
        jc = f"e.{_ident(lk.via)} = {fr}" if e.dir == "reverse" else f"e.{_ident(m.object_types[tgt].pk_id)} = {fr}"
        return f"EXISTS (SELECT 1 FROM ont_data.{_ident(tgt)} e WHERE {jc}" + (f" AND {_where_sql(e.where, 'e', pmap)}" if e.where else "") + ")"
    return f"({_val_sql(e.lhs, m, pmap, in_sys)} { {'eq':'=','lt':'<','le':'<=','gt':'>','ge':'>='}[e.op] } {_val_sql(e.rhs, m, pmap, in_sys)})"

def _rls_setup(tbl: str, sel: str, allow_dml: bool = True, grants: str = "ont_app, ont_policy_reader") -> str:
    qt = _ident(tbl)
    dml = f"CREATE POLICY {_ident('p_' + tbl + '_ins')} ON ont_data.{qt} FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL); CREATE POLICY {_ident('p_' + tbl + '_upd')} ON ont_data.{qt} FOR UPDATE TO ont_owner USING (ont_auth.actor_pid() IS NOT NULL) WITH CHECK (true); CREATE POLICY {_ident('p_' + tbl + '_del')} ON ont_data.{qt} FOR DELETE TO ont_owner USING (ont_auth.actor_pid() IS NOT NULL);" if allow_dml else ""
    return f"ALTER TABLE ont_data.{qt} ENABLE ROW LEVEL SECURITY; ALTER TABLE ont_data.{qt} FORCE ROW LEVEL SECURITY; CREATE POLICY {_ident('p_' + tbl + '_sel')} ON ont_data.{qt} FOR SELECT USING ({sel}); {dml} REVOKE ALL ON ont_data.{qt} FROM PUBLIC; GRANT SELECT ON ont_data.{qt} TO {grants};"

def compile_pg(model: dict | Model) -> str:
    """Parse/validate S1 model through one closed-shape reader and compile PostgreSQL 17 SQL."""
    m = parse_model(model) if isinstance(model, dict) else model
    meta_c = " OR ".join(f"ont_auth.has_role({_lit(g.role)})" for g in m.grants if g.metadata) or "false"
    log_c = " OR ".join(f"ont_auth.has_role({_lit(g.role)})" for g in m.grants if g.action_log_read) or "false"
    ot_rc = {ot_id: (" OR ".join(f"ont_auth.has_role({_lit(g.role)})" for g in m.grants if ot_id in g.read) or "false") for ot_id in m.object_types}
    # 1. Roles, DB hardening & ont_auth (S1, S3; [ours] Finding 1 & Section 3)
    out = [f"""DO $$ DECLARE r text; BEGIN FOREACH r IN ARRAY ARRAY['ont_auth_owner','ont_owner','ont_policy_reader','ont_migrator','ont_app'] LOOP IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = r) THEN EXECUTE pg_catalog.format('CREATE ROLE %I', r); END IF; END LOOP; EXECUTE pg_catalog.format('REVOKE TEMP ON DATABASE %I FROM PUBLIC', pg_catalog.current_database()); END $$;
ALTER ROLE ont_auth_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS; ALTER ROLE ont_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE ont_policy_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS; ALTER ROLE ont_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT BYPASSRLS; GRANT ont_owner TO ont_migrator;
ALTER ROLE ont_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS; REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE ont_auth_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC; ALTER DEFAULT PRIVILEGES FOR ROLE ont_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC; ALTER DEFAULT PRIVILEGES FOR ROLE ont_policy_reader REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
CREATE SCHEMA ont_auth AUTHORIZATION ont_auth_owner; CREATE SCHEMA ont_meta AUTHORIZATION ont_owner; CREATE SCHEMA ont_data AUTHORIZATION ont_owner; CREATE SCHEMA ont_pol AUTHORIZATION ont_policy_reader; CREATE SCHEMA ont_api AUTHORIZATION ont_owner;
REVOKE ALL ON SCHEMA ont_auth, ont_meta, ont_data, ont_pol, ont_api FROM PUBLIC;
GRANT USAGE ON SCHEMA ont_auth TO ont_app, ont_owner, ont_policy_reader; GRANT USAGE ON SCHEMA ont_meta, ont_api TO ont_app; GRANT USAGE ON SCHEMA ont_data TO ont_app, ont_policy_reader; GRANT USAGE ON SCHEMA ont_pol TO ont_app, ont_owner;
SET ROLE ont_auth_owner;
CREATE TABLE ont_auth.org_config (org_id text PRIMARY KEY); INSERT INTO ont_auth.org_config VALUES ({_lit(m.org_domain)});
CREATE TABLE ont_auth.signing_keys (kid text PRIMARY KEY, secret text NOT NULL, active boolean NOT NULL DEFAULT true);
CREATE TABLE ont_auth.internal_secret (id smallint PRIMARY KEY CHECK (id = 1), secret text NOT NULL); INSERT INTO ont_auth.internal_secret VALUES (1, pg_catalog.encode(pg_catalog.sha256((pg_catalog.gen_random_uuid()::text || pg_catalog.clock_timestamp()::text)::bytea), 'hex'));
CREATE TABLE ont_auth.principals (actor_pid uuid PRIMARY KEY, roles text[] NOT NULL, active boolean NOT NULL DEFAULT true);
REVOKE ALL ON TABLE ont_auth.org_config, ont_auth.signing_keys, ont_auth.internal_secret, ont_auth.principals FROM PUBLIC;
CREATE FUNCTION ont_auth._hmac_sha256(p_key text, p_msg text) RETURNS text LANGUAGE plpgsql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE v_k bytea := pg_catalog.convert_to(p_key, 'UTF8'); v_i bytea := ''::bytea; v_o bytea := ''::bytea; v_b int; i int;
BEGIN IF pg_catalog.octet_length(v_k) > 64 THEN v_k := pg_catalog.sha256(v_k); END IF;
  FOR i IN 0..63 LOOP v_b := CASE WHEN i < pg_catalog.octet_length(v_k) THEN pg_catalog.get_byte(v_k, i) ELSE 0 END; v_i := v_i || pg_catalog.set_byte('\\x00'::bytea, 0, v_b # 54); v_o := v_o || pg_catalog.set_byte('\\x00'::bytea, 0, v_b # 92); END LOOP;
  RETURN pg_catalog.encode(pg_catalog.sha256(v_o || pg_catalog.sha256(v_i || pg_catalog.convert_to(p_msg, 'UTF8'))), 'hex'); END; $$;
CREATE FUNCTION ont_auth.bind_actor(p_token text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE p text[]; v_org text; v_sec text; v_isec text; v_pid uuid; v_roles text[]; v_stored text[]; v_iat bigint; v_exp bigint; v_now bigint; v_pay text;
BEGIN PERFORM pg_catalog.set_config('ont.bound', '', true); IF p_token IS NULL THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END IF;
  p := pg_catalog.string_to_array(p_token, '|'); IF pg_catalog.array_length(p, 1) IS DISTINCT FROM 8 OR p[1] <> 'v1' THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END IF;
  BEGIN v_pid := p[4]::uuid; v_iat := p[6]::bigint; v_exp := p[7]::bigint; EXCEPTION WHEN others THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END;
  v_now := pg_catalog.floor(pg_catalog.date_part('epoch', pg_catalog.clock_timestamp()))::bigint;
  IF (v_exp - v_iat) <= 0 OR (v_exp - v_iat) > 300 OR v_iat > v_now + 5 OR v_now >= v_exp THEN RAISE EXCEPTION 'expired_token' USING ERRCODE = '42501'; END IF;
  SELECT org_id INTO v_org FROM ont_auth.org_config LIMIT 1; IF v_org IS DISTINCT FROM p[3] THEN RAISE EXCEPTION 'bad_org' USING ERRCODE = '42501'; END IF;
  SELECT secret INTO v_sec FROM ont_auth.signing_keys WHERE kid = p[2] AND active; IF v_sec IS NULL THEN RAISE EXCEPTION 'bad_kid' USING ERRCODE = '42501'; END IF;
  IF ont_auth._hmac_sha256(v_sec, p[1]||'|'||p[2]||'|'||p[3]||'|'||p[4]||'|'||p[5]||'|'||p[6]||'|'||p[7]) <> p[8] THEN RAISE EXCEPTION 'bad_sig' USING ERRCODE = '42501'; END IF;
  SELECT roles INTO v_stored FROM ont_auth.principals WHERE actor_pid = v_pid AND active; IF NOT FOUND THEN RAISE EXCEPTION 'bad_principal' USING ERRCODE = '42501'; END IF;
  v_roles := CASE WHEN p[5] = '' THEN ARRAY[]::text[] ELSE pg_catalog.string_to_array(p[5], ',') END; IF NOT (v_roles <@ v_stored) THEN RAISE EXCEPTION 'bad_roles' USING ERRCODE = '42501'; END IF;
  SELECT secret INTO v_isec FROM ont_auth.internal_secret WHERE id = 1;
  v_pay := v_pid::text||'|'||pg_catalog.array_to_string(v_roles, ',')||'|'||pg_catalog.pg_backend_pid()::text||'|'||pg_catalog.transaction_timestamp()::text||'|'||v_exp::text;
  PERFORM pg_catalog.set_config('ont.bound', v_pay || '|' || ont_auth._hmac_sha256(v_isec, v_pay), true); END; $$;
CREATE FUNCTION ont_auth.actor_pid() RETURNS uuid LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$
DECLARE raw text := pg_catalog.current_setting('ont.bound', true); p text[]; v_isec text; v_pid uuid; v_roles text[]; v_ok boolean;
BEGIN IF raw IS NULL OR raw = '' THEN RETURN NULL; END IF; p := pg_catalog.string_to_array(raw, '|');
  IF pg_catalog.array_length(p, 1) IS DISTINCT FROM 6 OR p[3] <> pg_catalog.pg_backend_pid()::text OR p[4] <> pg_catalog.transaction_timestamp()::text OR pg_catalog.floor(pg_catalog.date_part('epoch', pg_catalog.clock_timestamp()))::bigint >= p[5]::bigint THEN RETURN NULL; END IF;
  SELECT secret INTO v_isec FROM ont_auth.internal_secret WHERE id = 1; IF ont_auth._hmac_sha256(v_isec, p[1]||'|'||p[2]||'|'||p[3]||'|'||p[4]||'|'||p[5]) <> p[6] THEN RETURN NULL; END IF;
  v_pid := p[1]::uuid; v_roles := CASE WHEN p[2] = '' THEN ARRAY[]::text[] ELSE pg_catalog.string_to_array(p[2], ',') END;
  SELECT EXISTS(SELECT 1 FROM ont_auth.principals pr WHERE pr.actor_pid = v_pid AND pr.active AND v_roles <@ pr.roles) INTO v_ok; RETURN CASE WHEN v_ok THEN v_pid ELSE NULL END;
EXCEPTION WHEN others THEN RETURN NULL; END; $$;
CREATE FUNCTION ont_auth.has_role(p_role text) RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$ DECLARE raw text := pg_catalog.current_setting('ont.bound', true); p text[]; BEGIN IF ont_auth.actor_pid() IS NULL THEN RETURN false; END IF; p := pg_catalog.string_to_array(raw, '|'); RETURN p[2] <> '' AND p_role = ANY(pg_catalog.string_to_array(p[2], ',')); END; $$;
CREATE FUNCTION ont_auth.is_live_principal(p_pid uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $$ SELECT EXISTS(SELECT 1 FROM ont_auth.principals pr WHERE pr.actor_pid = p_pid AND pr.active); $$;
REVOKE ALL ON FUNCTION ont_auth._hmac_sha256(text, text), ont_auth.bind_actor(text), ont_auth.actor_pid(), ont_auth.has_role(text), ont_auth.is_live_principal(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ont_auth.bind_actor(text) TO ont_app; GRANT EXECUTE ON FUNCTION ont_auth.actor_pid(), ont_auth.has_role(text) TO ont_app, ont_owner, ont_policy_reader; GRANT EXECUTE ON FUNCTION ont_auth.is_live_principal(uuid) TO ont_owner; RESET ROLE;"""]

    # 2. ont_meta + ont_data tables & log tables (L5, L7-L9, L12-L13, S1, S4, K12, L44, [ours])
    out.append(f"""SET ROLE ont_owner; CREATE TABLE ont_meta.model_metadata (org_domain text PRIMARY KEY, version integer NOT NULL, model_json jsonb NOT NULL);
INSERT INTO ont_meta.model_metadata VALUES ({_lit(m.org_domain)}, {int(m.version)}, {_lit(m.raw_json)}::jsonb);
ALTER TABLE ont_meta.model_metadata ENABLE ROW LEVEL SECURITY; ALTER TABLE ont_meta.model_metadata FORCE ROW LEVEL SECURITY; CREATE POLICY p_meta_sel ON ont_meta.model_metadata FOR SELECT USING ({meta_c}); REVOKE ALL ON ont_meta.model_metadata FROM PUBLIC; GRANT SELECT ON ont_meta.model_metadata TO ont_app;
CREATE FUNCTION ont_data._block_append_only() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, pg_temp AS $$ BEGIN RAISE EXCEPTION 'append_only_violation' USING ERRCODE = '42501'; END; $$; REVOKE ALL ON FUNCTION ont_data._block_append_only() FROM PUBLIC;""")
    for ot_id in _topo_objects(m):
        ot, pk, ppm = m.object_types[ot_id], m.object_types[ot_id].pk_id, _pp_map(m.object_types[ot_id])
        cols = [f"{_ident(pk)} uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid()"] + [_col_def(pr, ot, m) for p, pr in ot.properties.items() if p not in ppm] + [f"CONSTRAINT {_ident(f'uq_{ot.id}_{i}')} UNIQUE ({', '.join(_ident(c) for c in uc)})" for i, uc in enumerate(ot.unique)]
        out.append(f"CREATE TABLE ont_data.{_ident(ot.id)} ({', '.join(cols)});")
        if ot.append_only: out.append(f"CREATE TRIGGER {_ident('tr_ao_' + ot.id)} BEFORE UPDATE OR DELETE OR TRUNCATE ON ont_data.{_ident(ot.id)} FOR EACH STATEMENT EXECUTE FUNCTION ont_data._block_append_only();")
        out += [f"CREATE TABLE ont_data.{_ident(f'{ot.id}__{pp_id}')} ({_ident(pk)} uuid PRIMARY KEY REFERENCES ont_data.{_ident(ot.id)}({_ident(pk)}) ON DELETE CASCADE, {', '.join(_col_def(ot.properties[p], ot, m) for p in pp.properties)});" for pp_id, pp in ot.property_policies.items()]
        out += [f"COMMENT ON COLUMN ont_data.{_ident(f'{ot.id}__{ppm[pr.id]}' if pr.id in ppm else ot.id)}.{_ident(pr.id)} IS {_lit(f'person on_erase={pr.on_erase}')};" for pr in ot.properties.values() if pr.on_erase is not None]
    out += [f"COMMENT ON COLUMN ont_data.{_ident(lk.from_ot)}.{_ident(lk.via)} IS {_lit(f'link {lk.id} -> {lk.to_ot} ({lk.forward_name}/{lk.reverse_name})')};" for lk in m.link_types.values()]
    lp_g = [f"({log_c})"] + [f"(NOT (recorded_props && ARRAY[{','.join(_lit(p) for p in ot.properties)}]::text[]) OR ({ot_rc[ot.id]}))" for ot in m.object_types.values()] + [f"(NOT (recorded_props && ARRAY[{','.join(_lit(p) for p in pp.properties)}]::text[]) OR {_policy_sql(pp.policy, None, [], m)})" for ot in m.object_types.values() for pp in ot.property_policies.values()]
    if (p_ots := [ot for ot in m.object_types.values() if ot.is_person]): lp_g.append("(subject_oid = ont_auth.actor_pid() OR " + " OR ".join(f"EXISTS (SELECT 1 FROM ont_data.{_ident(ot.id)} _sp WHERE _sp.{_ident(ot.pk_id)} = subject_oid)" for ot in p_ots) + ")")
    out.append(f"""CREATE TABLE ont_data.action_log (action_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), request_id uuid UNIQUE, action_type text NOT NULL, action_api_name text NOT NULL, actor_pid uuid NOT NULL, edited_oids uuid[] NOT NULL, decision_meta jsonb NOT NULL DEFAULT '{{}}'::jsonb, occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp());
CREATE TRIGGER tr_ao_action_log BEFORE UPDATE OR DELETE OR TRUNCATE ON ont_data.action_log FOR EACH STATEMENT EXECUTE FUNCTION ont_data._block_append_only(); {_rls_setup("action_log", log_c, False)} CREATE POLICY p_al_ins ON ont_data.action_log FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
CREATE TABLE ont_data.log_payload (payload_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), action_id uuid NOT NULL REFERENCES ont_data.action_log(action_id), subject_oid uuid NOT NULL, recorded_props text[] NOT NULL, body jsonb NOT NULL); {_rls_setup("log_payload", " AND ".join(lp_g), False)} CREATE POLICY p_lp_ins ON ont_data.log_payload FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
CREATE TABLE ont_data.action_refusals (refusal_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), action_type text NOT NULL, action_api_name text NOT NULL, actor_pid uuid, code text NOT NULL, failed_criteria text[] NOT NULL, occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp()); {_rls_setup("action_refusals", log_c, False, "ont_app")} CREATE POLICY p_ar_ins ON ont_data.action_refusals FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL); RESET ROLE;""")

    # 3. ont_pol BYPASSRLS path helpers & as_system boolean helpers ([ours] Finding 5 & 6)
    path_helpers: list[tuple[str, str]] = []
    pol_sqls = {ot_id: _policy_sql(ot.object_policy, ot, path_helpers, m) for ot_id, ot in m.object_types.items()}
    sys_helpers, sys_map = [], {}
    for ac_id, ac in m.action_types.items():
        for ci, crit in enumerate(ac.submission_criteria):
            if crit.view != "as_system": continue
            fn, pnames = f"crit_{ac_id}_{ci}", list(ac.parameters); pmap = {p: _ident("p_" + p) for p in pnames}
            types = [_pg_type(ac.parameters[p].type, m)[0] for p in pnames]; args = ", ".join(f"{pmap[p]} {t}" for p, t in zip(pnames, types))
            sys_helpers.append((fn, ", ".join(types), f"CREATE FUNCTION ont_pol.{_ident(fn)}({args}) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $$ SELECT COALESCE(({_crit_sql(crit.expr, m, pmap, True)}), false); $$;"))
            sys_map[(ac_id, ci)] = (fn, pnames)
    out += ["SET ROLE ont_policy_reader;"] + [f"{sql} REVOKE ALL ON FUNCTION ont_pol.{_ident(fn)}() FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_pol.{_ident(fn)}() TO ont_app, ont_owner;" for fn, sql in path_helpers] + [f"{sql} REVOKE ALL ON FUNCTION ont_pol.{_ident(fn)}({sig}) FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_pol.{_ident(fn)}({sig}) TO ont_owner;" for fn, sig, sql in sys_helpers] + ["RESET ROLE; SET ROLE ont_owner;"]

    # 4. Base & sibling RLS (requiring parent row visibility & read grant) + views + actions (S4, S5, K1-K6)
    for ot_id, ot in m.object_types.items():
        rc, pk, ppm, ppa = ot_rc[ot_id], ot.pk_id, _pp_map(ot), {pp_id: f"p{i}" for i, pp_id in enumerate(ot.property_policies)}
        out += [_rls_setup(ot_id, f"({rc}) AND {pol_sqls[ot_id]}")] + [_rls_setup(f"{ot_id}__{pp_id}", f"({rc}) AND ({_policy_sql(pp.policy, None, [], m)}) AND EXISTS (SELECT 1 FROM ont_data.{_ident(ot_id)} _p WHERE _p.{_ident(pk)} = ont_data.{_ident(f'{ot_id}__{pp_id}')}.{_ident(pk)})") for pp_id, pp in ot.property_policies.items()]
        sel = [f'b.{_ident(pk)} AS "oid"'] + [f'{(ppa[ppm[p]] if p in ppm else "b")}.{_ident(p)} AS {_ident(pr.api_name)}' for p, pr in ot.properties.items()]
        jns = " ".join(f"LEFT JOIN ont_data.{_ident(f'{ot_id}__{pp_id}')} {a} ON {a}.{_ident(pk)} = b.{_ident(pk)}" for pp_id, a in ppa.items())
        out.append(f"CREATE VIEW ont_api.{_ident(ot.api_name)} WITH (security_invoker = true) AS SELECT {', '.join(sel)} FROM ont_data.{_ident(ot_id)} b {jns}; COMMENT ON VIEW ont_api.{_ident(ot.api_name)} IS {_lit(f'{ot.display_name} / {ot.plural_display_name}')}; REVOKE ALL ON ont_api.{_ident(ot.api_name)} FROM PUBLIC; GRANT SELECT ON ont_api.{_ident(ot.api_name)} TO ont_app;")
    out.append("""CREATE VIEW ont_api.metadata WITH (security_invoker = true) AS SELECT org_domain, version, model_json FROM ont_meta.model_metadata; CREATE VIEW ont_api.action_log WITH (security_invoker = true) AS SELECT action_id, request_id, action_type, action_api_name, actor_pid, edited_oids, decision_meta, occurred_at FROM ont_data.action_log; CREATE VIEW ont_api.log_payload WITH (security_invoker = true) AS SELECT payload_id, action_id, subject_oid, recorded_props, body FROM ont_data.log_payload; CREATE VIEW ont_api.action_refusals WITH (security_invoker = true) AS SELECT refusal_id, action_type, action_api_name, actor_pid, code, failed_criteria, occurred_at FROM ont_data.action_refusals;
REVOKE ALL ON ont_api.metadata, ont_api.action_log, ont_api.log_payload, ont_api.action_refusals FROM PUBLIC; GRANT SELECT ON ont_api.metadata, ont_api.action_log, ont_api.log_payload, ont_api.action_refusals TO ont_app;
CREATE FUNCTION ont_api._refuse(p_ac text, p_api text, p_actor uuid, p_ref text, p_code text, p_fail text[]) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $$ BEGIN INSERT INTO ont_data.action_refusals(action_type, action_api_name, actor_pid, code, failed_criteria) VALUES (p_ac, p_api, p_actor, p_code, p_fail); RETURN pg_catalog.jsonb_build_object('ok', false, 'refused', p_ref, 'code', p_code); END; $$; REVOKE ALL ON FUNCTION ont_api._refuse(text, text, uuid, text, text, text[]) FROM PUBLIC;""")
    return "\n".join(out + [_compile_action(ac, m, sys_map) for ac in m.action_types.values()] + ["RESET ROLE;"]) + "\n"

def _compile_action(ac: ActionType, m: Model, sys_map: dict) -> str:
    # K1, K3, K4, K6, K12, L44; [ours] READ COMMITTED enforcement + locks + count_linked + refusal separation
    ref = lambda cat, code: f"RETURN ont_api._refuse({_lit(ac.id)}, {_lit(ac.api_name)}, v_actor, {_lit(cat)}, {_lit(code)}, ARRAY[{_lit(code)}]);"
    gc = " OR ".join(f"ont_auth.has_role({_lit(g.role)})" for g in m.grants if ac.id in g.actions) or "false"
    title_params = {rv.param for r in ac.rules for pr_id, rv in r.sets if rv.param is not None and pr_id == m.object_types[r.ot_id].title_prop}
    decls = ["v_actor uuid; v_req_id uuid; v_action_id uuid; v_created_oid uuid; v_edited_oids uuid[] := ARRAY[]::uuid[]; v_ok boolean; v_sub uuid;"]
    body = [
        f"v_actor := ont_auth.actor_pid(); IF v_actor IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok', false, 'refused', 'not_visible', 'code', 'unauthenticated'); END IF; IF NOT ({gc}) THEN {ref('not_allowed', 'grant_denied')} END IF; IF p_params IS NULL OR pg_catalog.jsonb_typeof(p_params) <> 'object' THEN {ref('invalid', 'invalid_params')} END IF;",
        f"IF (p_params ? '_request_id') AND pg_catalog.jsonb_typeof(p_params->'_request_id') = 'string' THEN BEGIN v_req_id := (p_params->>'_request_id')::uuid; EXCEPTION WHEN others THEN {ref('invalid', 'invalid_request_id')} END; END IF;",
    ] + ([f"IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN {ref('rule', 'isolation_not_read_committed')} END IF;"] if ac.locks else [])
    refs, pmap = [], {}
    for pn, ps in ac.parameters.items():
        pgt, _ = _pg_type(ps.type, m); vn = pmap[pn] = _ident("v_p_" + pn); decls.append(f"{vn} {pgt};"); inv = ref("invalid", f"invalid_{pn}")
        chk = f"IF NOT (p_params ? {_lit(pn)}) OR pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) = 'null' THEN " + (ref("invalid", f"missing_{pn}") if ps.required else f"{vn} := NULL;") + " ELSE "
        if ps.type.kind == "string":
            chk += f"IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'string' THEN {inv} END IF; {vn} := p_params->>{_lit(pn)};" + (f" IF NOT {_VIS_SQL.format(v=vn)} THEN {inv} END IF;" if pn in title_params else "") + (f" IF pg_catalog.octet_length({vn}) > {int(ps.max_bytes)} THEN {inv} END IF;" if ps.max_bytes is not None else "")
        elif ps.type.kind in ("uuid", "ref"):
            chk += f"IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'string' OR NOT ((p_params->>{_lit(pn)}) ~* '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') THEN {inv} END IF; {vn} := (p_params->>{_lit(pn)})::uuid;" + (f" IF NOT ont_auth.is_live_principal({vn}) THEN {inv} END IF;" if ps.is_person_id else "")
            if ps.type.kind == "ref": refs.append((pn, ps.type.target)); decls.append(f"{_ident('v_rec_' + pn)} ont_data.{_ident(ps.type.target)}%ROWTYPE;")
        elif ps.type.kind == "integer" or m.value_types[ps.type.target].base == "integer":
            vt = m.value_types[ps.type.target] if ps.type.kind == "value_type" else None
            chk += f"IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'number' OR NOT ((p_params->>{_lit(pn)}) ~ '^-?[0-9]+$') THEN {inv} END IF; BEGIN {vn} := (p_params->>{_lit(pn)})::integer; EXCEPTION WHEN others THEN {inv} END;" + (f" IF {vn} < {int(vt.min)} THEN {inv} END IF;" if vt and vt.min is not None else "") + (f" IF {vn} > {int(vt.max)} THEN {inv} END IF;" if vt and vt.max is not None else "")
        else: chk += f"IF pg_catalog.jsonb_typeof(p_params->{_lit(pn)}) <> 'string' OR NOT ((p_params->>{_lit(pn)}) IN ({', '.join(_lit(x) for x in m.value_types[ps.type.target].enum)})) THEN {inv} END IF; {vn} := p_params->>{_lit(pn)};"
        body.append(chk + " END IF;")
    load_refs = lambda: [f"SELECT * INTO {_ident('v_rec_' + pn)} FROM ont_data.{_ident(ot_id)} WHERE {_ident(m.object_types[ot_id].pk_id)} = {_ident('v_p_' + pn)}; IF NOT FOUND THEN {ref('not_visible', 'target_not_visible')} END IF;" for pn, ot_id in refs]
    body += load_refs()
    if ac.locks:
        decls.append("v_lock_oid uuid;")
        lks = ["SET LOCAL lock_timeout = '2s';"] + [f"v_lock_oid := {oe}; PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended({_lit(ot_id + ':')} || v_lock_oid::text, 0)); PERFORM 1 FROM ont_data.{_ident(ot_id)} WHERE {_ident(m.object_types[ot_id].pk_id)} = v_lock_oid FOR NO KEY UPDATE;" for ot_id, oe in sorted((rp.leaf_type.target, _ref_sql(rp, m, pmap, False)) for rp in ac.locks)]
        body += ["BEGIN " + " ".join(lks) + f" EXCEPTION WHEN lock_not_available THEN {ref('rule', 'lock_timeout')} END;"] + load_refs()
    for ci, crit in enumerate(ac.submission_criteria):  # K4
        ev = f"ont_pol.{_ident(sys_map[(ac.id, ci)][0])}({', '.join(_ident('v_p_' + p) for p in sys_map[(ac.id, ci)][1])})" if crit.view == "as_system" else f"COALESCE(({_crit_sql(crit.expr, m, pmap, False)}), false)"
        body.append(f"v_ok := {ev}; IF NOT v_ok THEN {ref('not_allowed' if expr_has_actor(crit.expr) else 'rule', crit.code)} END IF;")

    hidden_p, rec_props, rsqls = set(), [], []
    subjs = ["v_actor"] + [_ident("v_p_" + p) for p, ps in ac.parameters.items() if ps.is_person_id] + [f"{_ident('v_rec_' + pn)}.{_ident(pr_id)}" for pn, ot_id in refs for pr_id, pr in m.object_types[ot_id].properties.items() if pr.is_person_id]
    for r in ac.rules:
        ot = m.object_types[r.ot_id]; pk, ppm = _ident(ot.pk_id), _pp_map(ot)
        if r.kind == "delete_object":
            tv = pmap[r.target_param]; rsqls.append(f"DELETE FROM ont_data.{_ident(ot.id)} WHERE {pk} = {tv}; IF NOT FOUND THEN RAISE EXCEPTION 'target_gone' USING ERRCODE = 'P0002'; END IF; v_edited_oids := pg_catalog.array_append(v_edited_oids, {tv});"); continue
        bc, bv, bs, pps = [], [], [], {}
        for pr_id, rv in r.sets:
            ve = pmap[rv.param] if rv.param is not None else _lit(rv.lit)
            if pr_id in ppm: pps.setdefault(ppm[pr_id], []).append((pr_id, ve)); (hidden_p.add(rv.param) if rv.param is not None else None)
            else: bc.append(_ident(pr_id)); bv.append(ve); bs.append(f"{_ident(pr_id)} = {ve}"); rec_props.append(pr_id)
        if r.kind == "create_object":
            rsqls += [f"v_created_oid := pg_catalog.gen_random_uuid(); INSERT INTO ont_data.{_ident(ot.id)}({pk}, {', '.join(bc)}) VALUES (v_created_oid, {', '.join(bv)}); v_edited_oids := pg_catalog.array_append(v_edited_oids, v_created_oid);"] + [f"IF {' OR '.join(f'{ve} IS NOT NULL' for _, ve in ps)} THEN INSERT INTO ont_data.{_ident(f'{ot.id}__{pp_id}')}({pk}, {', '.join(_ident(p) for p, _ in ps)}) VALUES (v_created_oid, {', '.join(ve for _, ve in ps)}); END IF;" for pp_id, ps in pps.items()]
        else:
            tv = pmap[r.target_param]
            if bs: rsqls.append(f"UPDATE ont_data.{_ident(ot.id)} SET {', '.join(bs)} WHERE {pk} = {tv}; IF NOT FOUND THEN RAISE EXCEPTION 'target_gone' USING ERRCODE = 'P0002'; END IF;")
            rsqls += [f"INSERT INTO ont_data.{_ident(f'{ot.id}__{pp_id}')}({pk}, {', '.join(_ident(p) for p, _ in ps)}) VALUES ({tv}, {', '.join(ve for _, ve in ps)}) ON CONFLICT ({pk}) DO UPDATE SET {', '.join(f'{_ident(p)} = EXCLUDED.{_ident(p)}' for p, _ in ps)};" for pp_id, ps in pps.items()] + [f"v_edited_oids := pg_catalog.array_append(v_edited_oids, {tv});"]
    safe_kv = [f"'action', {_lit(ac.api_name)}"] + [f"{_lit(p)}, {_ident('v_p_' + p)}" for p in ac.parameters if p not in hidden_p]
    rpa = "ARRAY[" + ",".join(_lit(p) for p in sorted(set(rec_props))) + "]::text[]"
    body.append("BEGIN\n  " + "\n  ".join(rsqls) + f"\n  v_action_id := pg_catalog.gen_random_uuid(); INSERT INTO ont_data.action_log(action_id, request_id, action_type, action_api_name, actor_pid, edited_oids, decision_meta) VALUES (v_action_id, v_req_id, {_lit(ac.id)}, {_lit(ac.api_name)}, v_actor, v_edited_oids, pg_catalog.jsonb_build_object('edited_count', pg_catalog.cardinality(v_edited_oids)));\n  FOR v_sub IN SELECT DISTINCT x FROM pg_catalog.unnest(ARRAY[{', '.join(subjs)}]::uuid[]) AS x WHERE x IS NOT NULL LOOP INSERT INTO ont_data.log_payload(action_id, subject_oid, recorded_props, body) VALUES (v_action_id, v_sub, {rpa}, pg_catalog.jsonb_build_object({', '.join(safe_kv)})); END LOOP;\nEXCEPTION WHEN no_data_found THEN {ref('not_visible', 'target_not_visible')} WHEN unique_violation THEN {ref('rule', 'unique_violation')} WHEN check_violation OR not_null_violation OR invalid_text_representation THEN {ref('invalid', 'constraint_violation')} WHEN lock_not_available THEN {ref('rule', 'lock_timeout')} WHEN foreign_key_violation THEN {ref('rule', 'fk_violation')} END;\nRETURN pg_catalog.jsonb_build_object('ok', true, 'action_id', v_action_id, 'created_oid', v_created_oid, 'edited_oids', v_edited_oids);")
    return f"CREATE FUNCTION ont_api.{_ident('act_' + ac.id)}(p_params jsonb) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_pol, ont_auth, ont_api, pg_temp AS $$\nDECLARE {' '.join(decls)}\nBEGIN\n  " + "\n  ".join(body) + f"\nEND; $$;\nREVOKE ALL ON FUNCTION ont_api.{_ident('act_' + ac.id)}(jsonb) FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_api.{_ident('act_' + ac.id)}(jsonb) TO ont_app;"
