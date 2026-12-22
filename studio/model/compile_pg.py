"""PostgreSQL 17 compiler for Studio S1 declared Ontology models (compiles only typed Model AST).
Corpus: L/K/S = corpus/{L,K,S}.md; [ours] = Studio extensions (MODEL-STEP.md s1-4).
"""
from __future__ import annotations
import hashlib, hmac, time
from studio.model.validate import ActionType, CritExpr, Model, ObjectType, Policy, PolicyClause, Prop, RefPath, TypeRef, ValExpr, WhereEq, expr_has_actor, parse_model

# Unicode visible-character whitelist via PG17 built-in pg_c_utf8 collation (Rule 24)
_vis_sql = lambda v: f"""(pg_catalog.regexp_replace({v}, E'[\\\\u115f\\\\u1160\\\\u2800\\\\u3164\\\\uffa0]+', '', 'g') COLLATE pg_catalog."pg_c_utf8" ~ '[[:alnum:][:punct:]]')"""

def sign_token(secret: str, kid: str, org_id: str, actor_pid: str, roles: list[str], iat: int | None = None, exp: int | None = None) -> str:
    now = int(time.time()) if iat is None else iat; e = now + 120 if exp is None else exp  # [ours] Section 3
    body = f"v1|{kid}|{org_id}|{actor_pid}|{','.join(sorted(roles))}|{now}|{e}"
    return f"{body}|{hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()}"

def _dq(body: str) -> str:
    tag = f"$_s_{hashlib.sha256(body.encode()).hexdigest()[:12]}$"
    while tag in body: tag = f"$_s_{hashlib.sha256((tag + body).encode()).hexdigest()[:12]}$"
    return f"{tag}{body}{tag}"

_ident = lambda name: '"' + name.replace('"', '""') + '"'
_lit = lambda v: "NULL" if v is None else (("true" if v else "false") if isinstance(v, bool) else (str(v) if isinstance(v, int) else "'" + str(v).replace("'", "''") + "'"))
_pp_map = lambda ot: {pr: pp_id for pp_id, pp in ot.property_policies.items() for pr in pp.properties}
_where_sql = lambda w, alias, pmap=None: f"{alias}.{_ident(w.prop_id)} = {pmap[w.rhs_param] if (w.rhs_param is not None and pmap is not None) else _lit(w.rhs_lit)}"

def _pg_type(t: TypeRef, m: Model, col: str = "") -> tuple[str, list[str]]:  # L9, L12; base-types.md:13-27, value-type-constraints.md:11-31
    if t.kind != "value_type": return {"uuid": "uuid", "ref": "uuid", "string": "text", "integer": "integer"}[t.kind], []
    vt = m.value_types[t.target]
    if vt.base == "integer": return "integer", ([f"{col} >= {int(vt.min)}"] if vt.min is not None else []) + ([f"{col} <= {int(vt.max)}"] if vt.max is not None else [])
    return "text", [f"{col} IN ({', '.join(_lit(x) for x in vt.enum)})"]

def _col_def(pr: Prop, ot: ObjectType, m: Model) -> str:
    col = _ident(pr.id); pgt, cks = _pg_type(pr.type, m, col)
    cdef = f"{col} {pgt}" + (" NOT NULL" if pr.required else "") + (f" REFERENCES ont_data.{_ident(m.object_types[pr.type.target].id)}({_ident(m.object_types[pr.type.target].pk_id)})" if pr.type.kind == "ref" else "")
    if pr.max_bytes is not None: cks.append(f"pg_catalog.octet_length({col}) <= {int(pr.max_bytes)}")
    if pr.id == ot.title_prop and pr.type.kind == "string": cks.append(_vis_sql(col))
    return cdef + "".join(f" CHECK ({ck})" for ck in cks)

def _topo_objects(m: Model) -> list[str]:
    seen, out = set(), []
    def visit(o: str):
        if o not in seen:
            seen.add(o); [visit(p.type.target) for p in m.object_types[o].properties.values() if p.type.kind == "ref" and p.type.target != o]; out.append(o)
    [visit(o) for o in m.object_types]; return out

def _path_helper_sql(fn: str, ot: ObjectType, cl: PolicyClause, m: Model) -> tuple[str, str]:
    # [ours] Finding 5: STABLE SECURITY DEFINER path helper owned by ont_policy_reader (BYPASSRLS)
    s0 = cl.path[0]; wheres = ([f"ont_auth.has_role({_lit(cl.role)})"] if cl.role is not None else []) + ([_where_sql(s0.where, "_h0")] if s0.where else []) + ([f"_h0.{_ident(s0.actor_match)} = ont_auth.actor_pid()"] if s0.actor_match else [])
    lhs, ret = (ot.pk_id, f"_h0.{_ident(s0.via_col)}") if s0.dir == "reverse" else (s0.via_col, f"_h0.{_ident(s0.target_pk)}")
    joins, cur_ot, cur_a = [f"FROM ont_data.{_ident(s0.target_ot)} _h0"], s0.target_ot, "_h0"
    for idx, st in enumerate(cl.path[1:], 1):
        ha = f"_h{idx}"; joins.append(f"JOIN ont_data.{_ident(st.target_ot)} {ha} ON " + (f"{ha}.{_ident(st.via_col)} = {cur_a}.{_ident(m.object_types[cur_ot].pk_id)}" if st.dir == "reverse" else f"{ha}.{_ident(st.target_pk)} = {cur_a}.{_ident(st.via_col)}"))
        wheres += ([_where_sql(st.where, ha)] if st.where else []) + ([f"{ha}.{_ident(st.actor_match)} = ont_auth.actor_pid()"] if st.actor_match else []); cur_ot, cur_a = st.target_ot, ha
    return lhs, f"CREATE FUNCTION ont_pol.{_ident(fn)}() RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS {_dq(f' SELECT {ret} ' + ' '.join(joins) + ' WHERE ' + ' AND '.join(wheres) + '; ')};"

def _policy_sql(pol: Policy, ot: ObjectType | None, helpers: list[tuple[str, str]], m: Model) -> str:
    # S3, S4, S7; object-security-policies.md:11-15,51-53,78-84
    parts = []
    for i, cl in enumerate(pol.clauses):
        cs = ([f"ont_auth.has_role({_lit(cl.role)})"] if cl.role else []) + ([f"{_ident(cl.actor_match)} = ont_auth.actor_pid()"] if cl.actor_match else [])
        if cl.path: fn = f"pol_{ot.id}_path_{i}"; lhs, hsql = _path_helper_sql(fn, ot, cl, m); helpers.append((fn, hsql)); cs.append(f"({_ident(lhs)} IN (SELECT ont_pol.{_ident(fn)}()))")
        parts.append("(" + " AND ".join(cs) + ")")
    return "(" + " OR ".join(parts) + ")" if parts else "false"

def _ref_sql(rp: RefPath, m: Model, pmap: dict[str, str], rmap: dict[str, str], in_sys: bool) -> str:
    if not rp.steps: return pmap[rp.param]
    cur = pmap[rp.param] if in_sys else f"{rmap[rp.param]}.{_ident(rp.steps[0][1])}"
    for ot_id, pr_id in rp.steps[(0 if in_sys else 1):]: cur = f"(SELECT _t.{_ident(pr_id)} FROM ont_data.{_ident(ot_id)} _t WHERE _t.{_ident(m.object_types[ot_id].pk_id)} = {cur})"
    return cur

def _link_q(fr: RefPath, lid: str, d: str, wh_n: WhereEq | None, m: Model, pmap: dict[str, str], rmap: dict[str, str], in_sys: bool, is_cnt: bool) -> str:
    lk = m.link_types[lid]; tgt = lk.from_ot if d == "reverse" else lk.to_ot; fsql = _ref_sql(fr, m, pmap, rmap, in_sys)
    jc = f"_e.{_ident(lk.via)} = _fr._f" if d == "reverse" else f"_e.{_ident(m.object_types[tgt].pk_id)} = _fr._f"
    qt, wh = f"ont_data.{_ident(tgt)} _e", (_where_sql(wh_n, "_e", pmap) if wh_n else None)
    if is_cnt: expr = f"WHEN EXISTS (SELECT 1 FROM {qt} WHERE {jc} AND ({wh}) IS NULL) THEN NULL ELSE (SELECT pg_catalog.count(*)::integer FROM {qt} WHERE {jc} AND ({wh}))" if wh else f"ELSE (SELECT pg_catalog.count(*)::integer FROM {qt} WHERE {jc})"
    else: expr = f"WHEN EXISTS (SELECT 1 FROM {qt} WHERE {jc} AND ({wh})) THEN true WHEN EXISTS (SELECT 1 FROM {qt} WHERE {jc} AND ({wh}) IS NULL) THEN NULL ELSE false" if wh else f"ELSE EXISTS (SELECT 1 FROM {qt} WHERE {jc})"
    return f"(SELECT CASE WHEN _fr._f IS NULL THEN NULL {expr} END FROM (SELECT {fsql} AS _f) _fr)"

def _val_sql(v: ValExpr, m: Model, pmap: dict[str, str], rmap: dict[str, str], in_sys: bool) -> str:
    return _link_q(v.from_ref, v.link_id, v.dir, v.where, m, pmap, rmap, in_sys, True) if v.kind == "count_linked" else (_lit(v.lit) if v.kind == "lit" else _ref_sql(v.ref, m, pmap, rmap, in_sys))

def _crit_sql(e: CritExpr, m: Model, pmap: dict[str, str], rmap: dict[str, str], in_sys: bool) -> str:
    # K4; submission-criteria.md:15-67 (pure 3-valued logic to root; coalesced once at root)
    if e.op == "all": return "(" + " AND ".join(f"({_crit_sql(c, m, pmap, rmap, in_sys)})" for c in e.children) + ")"
    if e.op == "any": return "(" + " OR ".join(f"({_crit_sql(c, m, pmap, rmap, in_sys)})" for c in e.children) + ")"
    if e.op == "none": return "(NOT (" + " OR ".join(f"({_crit_sql(c, m, pmap, rmap, in_sys)})" for c in e.children) + "))"
    if e.op == "actor_role": return f"ont_auth.has_role({_lit(e.role)})"
    if e.op == "actor_match": return f"({_ref_sql(e.ref, m, pmap, rmap, in_sys)} = ont_auth.actor_pid())"
    if e.op == "linked": return _link_q(e.from_ref, e.link_id, e.dir, e.where, m, pmap, rmap, in_sys, False)
    return f"({_val_sql(e.lhs, m, pmap, rmap, in_sys)} { {'eq':'=','lt':'<','le':'<=','gt':'>','ge':'>='}[e.op] } {_val_sql(e.rhs, m, pmap, rmap, in_sys)})"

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
    # 1. Roles, DB hardening & ont_auth (S1, S3; [ours] Finding 1 & Section 3; UTC tx timestamp)
    out = [f"""DO $_boot$ DECLARE _r text; BEGIN FOREACH _r IN ARRAY ARRAY['ont_auth_owner','ont_owner','ont_policy_reader','ont_migrator','ont_app'] LOOP IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = _r) THEN EXECUTE pg_catalog.format('CREATE ROLE %I', _r); END IF; END LOOP; EXECUTE pg_catalog.format('REVOKE TEMP ON DATABASE %I FROM PUBLIC', pg_catalog.current_database()); END $_boot$;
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
CREATE FUNCTION ont_auth._hmac_sha256(_p_key text, _p_msg text) RETURNS text LANGUAGE plpgsql IMMUTABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $_fn$
DECLARE _v_k bytea := pg_catalog.convert_to(_p_key, 'UTF8'); _v_i bytea := ''::bytea; _v_o bytea := ''::bytea; _v_b int; _i int;
BEGIN IF pg_catalog.octet_length(_v_k) > 64 THEN _v_k := pg_catalog.sha256(_v_k); END IF;
  FOR _i IN 0..63 LOOP _v_b := CASE WHEN _i < pg_catalog.octet_length(_v_k) THEN pg_catalog.get_byte(_v_k, _i) ELSE 0 END; _v_i := _v_i || pg_catalog.set_byte('\\x00'::bytea, 0, _v_b # 54); _v_o := _v_o || pg_catalog.set_byte('\\x00'::bytea, 0, _v_b # 92); END LOOP;
  RETURN pg_catalog.encode(pg_catalog.sha256(_v_o || pg_catalog.sha256(_v_i || pg_catalog.convert_to(_p_msg, 'UTF8'))), 'hex'); END; $_fn$;
CREATE FUNCTION ont_auth.bind_actor(_p_token text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $_fn$
DECLARE _p text[]; _v_org text; _v_sec text; _v_isec text; _v_pid uuid; _v_roles text[]; _v_stored text[]; _v_iat bigint; _v_exp bigint; _v_now bigint; _v_pay text;
BEGIN PERFORM pg_catalog.set_config('ont.bound', '', true); IF _p_token IS NULL THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END IF;
  _p := pg_catalog.string_to_array(_p_token, '|'); IF pg_catalog.array_length(_p, 1) IS DISTINCT FROM 8 OR _p[1] <> 'v1' THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END IF;
  BEGIN _v_pid := _p[4]::uuid; _v_iat := _p[6]::bigint; _v_exp := _p[7]::bigint; EXCEPTION WHEN others THEN RAISE EXCEPTION 'invalid_token' USING ERRCODE = '42501'; END;
  _v_now := pg_catalog.floor(pg_catalog.date_part('epoch', pg_catalog.clock_timestamp()))::bigint;
  IF (_v_exp - _v_iat) <= 0 OR (_v_exp - _v_iat) > 300 OR _v_iat > _v_now + 5 OR _v_now >= _v_exp THEN RAISE EXCEPTION 'expired_token' USING ERRCODE = '42501'; END IF;
  SELECT org_id INTO _v_org FROM ont_auth.org_config LIMIT 1; IF _v_org IS DISTINCT FROM _p[3] THEN RAISE EXCEPTION 'bad_org' USING ERRCODE = '42501'; END IF;
  SELECT secret INTO _v_sec FROM ont_auth.signing_keys WHERE kid = _p[2] AND active; IF _v_sec IS NULL THEN RAISE EXCEPTION 'bad_kid' USING ERRCODE = '42501'; END IF;
  IF ont_auth._hmac_sha256(_v_sec, _p[1]||'|'||_p[2]||'|'||_p[3]||'|'||_p[4]||'|'||_p[5]||'|'||_p[6]||'|'||_p[7]) <> _p[8] THEN RAISE EXCEPTION 'bad_sig' USING ERRCODE = '42501'; END IF;
  SELECT roles INTO _v_stored FROM ont_auth.principals WHERE actor_pid = _v_pid AND active; IF NOT FOUND THEN RAISE EXCEPTION 'bad_principal' USING ERRCODE = '42501'; END IF;
  _v_roles := CASE WHEN _p[5] = '' THEN ARRAY[]::text[] ELSE pg_catalog.string_to_array(_p[5], ',') END; IF NOT (_v_roles <@ _v_stored) THEN RAISE EXCEPTION 'bad_roles' USING ERRCODE = '42501'; END IF;
  SELECT secret INTO _v_isec FROM ont_auth.internal_secret WHERE id = 1;
  _v_pay := _v_pid::text||'|'||pg_catalog.array_to_string(_v_roles, ',')||'|'||pg_catalog.pg_backend_pid()::text||'|'||pg_catalog.to_char(pg_catalog.transaction_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')||'|'||_v_exp::text;
  PERFORM pg_catalog.set_config('ont.bound', _v_pay || '|' || ont_auth._hmac_sha256(_v_isec, _v_pay), true); END; $_fn$;
CREATE FUNCTION ont_auth.actor_pid() RETURNS uuid LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $_fn$
DECLARE _raw text := pg_catalog.current_setting('ont.bound', true); _p text[]; _v_isec text; _v_pid uuid; _v_roles text[]; _v_ok boolean;
BEGIN IF _raw IS NULL OR _raw = '' THEN RETURN NULL; END IF; _p := pg_catalog.string_to_array(_raw, '|');
  IF pg_catalog.array_length(_p, 1) IS DISTINCT FROM 6 OR _p[3] <> pg_catalog.pg_backend_pid()::text OR _p[4] <> pg_catalog.to_char(pg_catalog.transaction_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US') OR pg_catalog.floor(pg_catalog.date_part('epoch', pg_catalog.clock_timestamp()))::bigint >= _p[5]::bigint THEN RETURN NULL; END IF;
  SELECT secret INTO _v_isec FROM ont_auth.internal_secret WHERE id = 1; IF ont_auth._hmac_sha256(_v_isec, _p[1]||'|'||_p[2]||'|'||_p[3]||'|'||_p[4]||'|'||_p[5]) <> _p[6] THEN RETURN NULL; END IF;
  _v_pid := _p[1]::uuid; _v_roles := CASE WHEN _p[2] = '' THEN ARRAY[]::text[] ELSE pg_catalog.string_to_array(_p[2], ',') END;
  SELECT EXISTS(SELECT 1 FROM ont_auth.principals _pr WHERE _pr.actor_pid = _v_pid AND _pr.active AND _v_roles <@ _pr.roles) INTO _v_ok; RETURN CASE WHEN _v_ok THEN _v_pid ELSE NULL END;
EXCEPTION WHEN others THEN RETURN NULL; END; $_fn$;
CREATE FUNCTION ont_auth.has_role(_p_role text) RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $_fn$ DECLARE _raw text := pg_catalog.current_setting('ont.bound', true); _p text[]; BEGIN IF ont_auth.actor_pid() IS NULL THEN RETURN false; END IF; _p := pg_catalog.string_to_array(_raw, '|'); RETURN _p[2] <> '' AND _p_role = ANY(pg_catalog.string_to_array(_p[2], ',')); END; $_fn$;
CREATE FUNCTION ont_auth.is_live_principal(_p_pid uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_auth, pg_temp AS $_fn$ SELECT EXISTS(SELECT 1 FROM ont_auth.principals _pr WHERE _pr.actor_pid = $1 AND _pr.active); $_fn$;
REVOKE ALL ON FUNCTION ont_auth._hmac_sha256(text, text), ont_auth.bind_actor(text), ont_auth.actor_pid(), ont_auth.has_role(text), ont_auth.is_live_principal(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ont_auth.bind_actor(text) TO ont_app; GRANT EXECUTE ON FUNCTION ont_auth.actor_pid(), ont_auth.has_role(text) TO ont_app, ont_owner, ont_policy_reader; GRANT EXECUTE ON FUNCTION ont_auth.is_live_principal(uuid) TO ont_owner; RESET ROLE;"""]

    # 2. ont_meta + ont_data tables & log tables (L5, L7-L9, L12-L13, S1, S4, K12, L44, [ours])
    out.append(f"""SET ROLE ont_owner; CREATE TABLE ont_meta.model_metadata (org_domain text PRIMARY KEY, version integer NOT NULL, model_json jsonb NOT NULL);
INSERT INTO ont_meta.model_metadata VALUES ({_lit(m.org_domain)}, {int(m.version)}, {_lit(m.raw_json)}::jsonb);
ALTER TABLE ont_meta.model_metadata ENABLE ROW LEVEL SECURITY; ALTER TABLE ont_meta.model_metadata FORCE ROW LEVEL SECURITY; CREATE POLICY p_meta_sel ON ont_meta.model_metadata FOR SELECT USING ({meta_c}); REVOKE ALL ON ont_meta.model_metadata FROM PUBLIC; GRANT SELECT ON ont_meta.model_metadata TO ont_app;
CREATE FUNCTION ont_data._block_append_only() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, pg_temp AS $_fn$ BEGIN RAISE EXCEPTION 'append_only_violation' USING ERRCODE = '42501'; END; $_fn$; REVOKE ALL ON FUNCTION ont_data._block_append_only() FROM PUBLIC;""")
    for ot_id in _topo_objects(m):
        ot, pk, ppm = m.object_types[ot_id], m.object_types[ot_id].pk_id, _pp_map(m.object_types[ot_id])
        cols = [f"{_ident(pk)} uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid()"] + [_col_def(pr, ot, m) for p, pr in ot.properties.items() if p not in ppm] + [f"CONSTRAINT {_ident(f'uq_{ot.id}_{i}')} UNIQUE ({', '.join(_ident(c) for c in uc)})" for i, uc in enumerate(ot.unique)]
        out.append(f"CREATE TABLE ont_data.{_ident(ot.id)} ({', '.join(cols)});")
        if ot.append_only: out.append(f"CREATE TRIGGER {_ident('tr_ao_' + ot.id)} BEFORE UPDATE OR DELETE OR TRUNCATE ON ont_data.{_ident(ot.id)} FOR EACH STATEMENT EXECUTE FUNCTION ont_data._block_append_only();")
        out += [f"CREATE TABLE ont_data.{_ident(f'{ot.id}__{pp_id}')} ({_ident(pk)} uuid PRIMARY KEY REFERENCES ont_data.{_ident(ot.id)}({_ident(pk)}) ON DELETE CASCADE, {', '.join(_col_def(ot.properties[p], ot, m) for p in pp.properties)});" for pp_id, pp in ot.property_policies.items()]
        out += [f"COMMENT ON COLUMN ont_data.{_ident(ot.id)}.{_ident(pr.id)} IS {_lit(f'person on_erase={pr.on_erase}')};" for pr in ot.properties.values() if pr.on_erase is not None]
    out += [f"COMMENT ON COLUMN ont_data.{_ident(lk.from_ot)}.{_ident(lk.via)} IS {_lit(f'link {lk.id} -> {lk.to_ot} ({lk.forward_name}/{lk.reverse_name})')};" for lk in m.link_types.values()]
    obj_vis = " || ".join(f"ARRAY(SELECT {_lit(ot.id + ':')} || _o.{_ident(ot.pk_id)}::text FROM ont_data.{_ident(ot.id)} _o)" for ot in m.object_types.values()) or "ARRAY[]::text[]"
    lp_g = [f"({log_c})", f"(pg_catalog.cardinality(object_refs) > 0 AND object_refs <@ ({obj_vis}))"] + [f"(NOT (recorded_props && ARRAY[{','.join(_lit(p) for p in pp.properties)}]::text[]) OR {_policy_sql(pp.policy, None, [], m)})" for ot in m.object_types.values() for pp in ot.property_policies.values()]
    if (p_ots := [ot for ot in m.object_types.values() if ot.is_person]): lp_g.append("(subject_oid = ont_auth.actor_pid() OR " + " OR ".join(f"EXISTS (SELECT 1 FROM ont_data.{_ident(ot.id)} _sp WHERE _sp.{_ident(ot.pk_id)} = subject_oid)" for ot in p_ots) + ")")
    out.append(f"""CREATE TABLE ont_data.action_log (action_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), request_id uuid UNIQUE, action_type text NOT NULL, action_api_name text NOT NULL, actor_pid uuid NOT NULL, edited_oids uuid[] NOT NULL, decision_meta jsonb NOT NULL DEFAULT '{{}}'::jsonb, occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp());
CREATE TRIGGER tr_ao_action_log BEFORE UPDATE OR DELETE OR TRUNCATE ON ont_data.action_log FOR EACH STATEMENT EXECUTE FUNCTION ont_data._block_append_only(); {_rls_setup("action_log", log_c, False, "ont_app")} CREATE POLICY p_al_ins ON ont_data.action_log FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
CREATE TABLE ont_data.log_payload (payload_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), action_id uuid NOT NULL REFERENCES ont_data.action_log(action_id), subject_oid uuid NOT NULL, object_refs text[] NOT NULL, recorded_props text[] NOT NULL, body jsonb NOT NULL); {_rls_setup("log_payload", " AND ".join(lp_g), False, "ont_app")} CREATE POLICY p_lp_ins ON ont_data.log_payload FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL);
CREATE TABLE ont_data.action_refusals (refusal_id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(), action_type text NOT NULL, action_api_name text NOT NULL, actor_pid uuid, code text NOT NULL, failed_criteria text[] NOT NULL, occurred_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp()); {_rls_setup("action_refusals", log_c, False, "ont_app")} CREATE POLICY p_ar_ins ON ont_data.action_refusals FOR INSERT TO ont_owner WITH CHECK (ont_auth.actor_pid() IS NOT NULL); RESET ROLE;""")

    # 3. ont_pol BYPASSRLS path helpers & positional-arg as_system boolean helpers ([ours] Finding 5 & 6)
    path_helpers: list[tuple[str, str]] = []
    pol_sqls = {ot_id: _policy_sql(ot.object_policy, ot, path_helpers, m) for ot_id, ot in m.object_types.items()}
    sys_helpers, sys_map = [], {}
    for ac_id, ac in m.action_types.items():
        for ci, crit in enumerate(ac.submission_criteria):
            if crit.view != "as_system": continue
            fn, pnames = f"crit_{ac_id}_{ci}", list(ac.parameters); pmap = {p: f"${i + 1}" for i, p in enumerate(pnames)}; sig = ", ".join(_pg_type(ac.parameters[p].type, m)[0] for p in pnames)
            sys_helpers.append((fn, sig, f"CREATE FUNCTION ont_pol.{_ident(fn)}({sig}) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS {_dq(f' SELECT COALESCE(({_crit_sql(crit.expr, m, pmap, {}, True)}), false); ')};"))
            sys_map[(ac_id, ci)] = (fn, pnames)
    out += ["SET ROLE ont_policy_reader;"] + [f"{sql} REVOKE ALL ON FUNCTION ont_pol.{_ident(fn)}() FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_pol.{_ident(fn)}() TO ont_app, ont_owner;" for fn, sql in path_helpers] + [f"{sql} REVOKE ALL ON FUNCTION ont_pol.{_ident(fn)}({sig}) FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_pol.{_ident(fn)}({sig}) TO ont_owner;" for fn, sig, sql in sys_helpers] + ["RESET ROLE; SET ROLE ont_owner;"]

    # 4. Base & sibling RLS (requiring parent row visibility & read grant) + views + actions (S4, S5, K1-K6)
    for ot_id, ot in m.object_types.items():
        rc, pk, ppm, ppa = ot_rc[ot_id], ot.pk_id, _pp_map(ot), {pp_id: f"_p{i}" for i, pp_id in enumerate(ot.property_policies)}
        out += [_rls_setup(ot_id, f"({rc}) AND {pol_sqls[ot_id]}")] + [_rls_setup(f"{ot_id}__{pp_id}", f"({rc}) AND ({_policy_sql(pp.policy, None, [], m)}) AND EXISTS (SELECT 1 FROM ont_data.{_ident(ot_id)} _p WHERE _p.{_ident(pk)} = ont_data.{_ident(f'{ot_id}__{pp_id}')}.{_ident(pk)})") for pp_id, pp in ot.property_policies.items()]
        sel = [f'_b.{_ident(pk)} AS "oid"'] + [f'{(ppa[ppm[p]] if p in ppm else "_b")}.{_ident(p)} AS {_ident(pr.api_name)}' for p, pr in ot.properties.items()]
        jns = " ".join(f"LEFT JOIN ont_data.{_ident(f'{ot_id}__{pp_id}')} {a} ON {a}.{_ident(pk)} = _b.{_ident(pk)}" for pp_id, a in ppa.items())
        out.append(f"CREATE VIEW ont_api.{_ident(ot.api_name)} WITH (security_invoker = true) AS SELECT {', '.join(sel)} FROM ont_data.{_ident(ot_id)} _b {jns}; COMMENT ON VIEW ont_api.{_ident(ot.api_name)} IS {_lit(f'{ot.display_name} / {ot.plural_display_name}')}; REVOKE ALL ON ont_api.{_ident(ot.api_name)} FROM PUBLIC; GRANT SELECT ON ont_api.{_ident(ot.api_name)} TO ont_app;")
    out.append("""CREATE VIEW ont_api.metadata WITH (security_invoker = true) AS SELECT org_domain, version, model_json FROM ont_meta.model_metadata; CREATE VIEW ont_api.action_log WITH (security_invoker = true) AS SELECT action_id, request_id, action_type, action_api_name, actor_pid, edited_oids, decision_meta, occurred_at FROM ont_data.action_log; CREATE VIEW ont_api.log_payload WITH (security_invoker = true) AS SELECT payload_id, action_id, subject_oid, recorded_props, body FROM ont_data.log_payload; CREATE VIEW ont_api.action_refusals WITH (security_invoker = true) AS SELECT refusal_id, action_type, action_api_name, actor_pid, code, failed_criteria, occurred_at FROM ont_data.action_refusals;
REVOKE ALL ON ont_api.metadata, ont_api.action_log, ont_api.log_payload, ont_api.action_refusals FROM PUBLIC; GRANT SELECT ON ont_api.metadata, ont_api.action_log, ont_api.log_payload, ont_api.action_refusals TO ont_app;
CREATE FUNCTION ont_api._refuse(_p_ac text, _p_api text, _p_actor uuid, _p_ref text, _p_code text, _p_fail text[]) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_auth, pg_temp AS $_fn$ BEGIN INSERT INTO ont_data.action_refusals(action_type, action_api_name, actor_pid, code, failed_criteria) VALUES (_p_ac, _p_api, _p_actor, _p_code, _p_fail); RETURN pg_catalog.jsonb_build_object('ok', false, 'refused', _p_ref, 'code', _p_code); END; $_fn$; REVOKE ALL ON FUNCTION ont_api._refuse(text, text, uuid, text, text, text[]) FROM PUBLIC;""")
    return "\n".join(out + [_compile_action(ac, m, sys_map) for ac in m.action_types.values()] + ["RESET ROLE;"]) + "\n"

def _compile_action(ac: ActionType, m: Model, sys_map: dict) -> str:
    # K1, K3, K4, K6, K12, L44; [ours] READ COMMITTED enforcement + deterministic locks + positional vars + safe dollar quote
    ref = lambda cat, code: f"RETURN ont_api._refuse({_lit(ac.id)}, {_lit(ac.api_name)}, _v_actor, {_lit(cat)}, {_lit(code)}, ARRAY[{_lit(code)}]);"
    gc = " OR ".join(f"ont_auth.has_role({_lit(g.role)})" for g in m.grants if ac.id in g.actions) or "false"
    title_params = {rv.param for r in ac.rules for pr_id, rv in r.sets if rv.param is not None and pr_id == m.object_types[r.ot_id].title_prop}
    decls = ["_v_actor uuid; _v_req_id uuid; _v_action_id uuid; _v_created_oid uuid; _v_edited_oids uuid[] := ARRAY[]::uuid[]; _v_obj_refs text[] := ARRAY[]::text[]; _v_ok boolean; _v_sub uuid;"]
    body = [
        f"_v_actor := ont_auth.actor_pid(); IF _v_actor IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok', false, 'refused', 'not_visible', 'code', 'unauthenticated'); END IF; IF NOT ({gc}) THEN {ref('not_allowed', 'grant_denied')} END IF; IF _p_params IS NULL OR pg_catalog.jsonb_typeof(_p_params) <> 'object' THEN {ref('invalid', 'invalid_params')} END IF;",
        f"IF (_p_params ? '_request_id') AND pg_catalog.jsonb_typeof(_p_params->'_request_id') = 'string' THEN BEGIN _v_req_id := (_p_params->>'_request_id')::uuid; EXCEPTION WHEN others THEN {ref('invalid', 'invalid_request_id')} END; END IF;",
    ] + ([f"IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN {ref('rule', 'isolation_not_read_committed')} END IF;"] if ac.locks else [])
    refs, pmap, rmap = [], {}, {}
    for pi, (pn, ps) in enumerate(ac.parameters.items()):
        pgt, _ = _pg_type(ps.type, m); vn = pmap[pn] = f"_vp_{pi}"; decls.append(f"{vn} {pgt};"); inv = ref("invalid", f"invalid_{pn}")
        chk = f"IF NOT (_p_params ? {_lit(pn)}) OR pg_catalog.jsonb_typeof(_p_params->{_lit(pn)}) = 'null' THEN " + (ref("invalid", f"missing_{pn}") if ps.required else f"{vn} := NULL;") + " ELSE "
        if ps.type.kind == "string":
            chk += f"IF pg_catalog.jsonb_typeof(_p_params->{_lit(pn)}) <> 'string' THEN {inv} END IF; {vn} := _p_params->>{_lit(pn)};" + (f" IF NOT {_vis_sql(vn)} THEN {inv} END IF;" if pn in title_params else "") + (f" IF pg_catalog.octet_length({vn}) > {int(ps.max_bytes)} THEN {inv} END IF;" if ps.max_bytes is not None else "")
        elif ps.type.kind in ("uuid", "ref"):
            chk += f"IF pg_catalog.jsonb_typeof(_p_params->{_lit(pn)}) <> 'string' OR NOT ((_p_params->>{_lit(pn)}) ~* '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') THEN {inv} END IF; {vn} := (_p_params->>{_lit(pn)})::uuid;" + (f" IF NOT ont_auth.is_live_principal({vn}) THEN {inv} END IF;" if ps.is_person_id else "")
            if ps.type.kind == "ref": rn = rmap[pn] = f"_vr_{pi}"; refs.append((pn, ps.type.target)); decls.append(f"{rn} ont_data.{_ident(ps.type.target)}%ROWTYPE;")
        elif ps.type.kind == "integer" or m.value_types[ps.type.target].base == "integer":
            vt = m.value_types[ps.type.target] if ps.type.kind == "value_type" else None
            chk += f"IF pg_catalog.jsonb_typeof(_p_params->{_lit(pn)}) <> 'number' OR NOT ((_p_params->>{_lit(pn)}) ~ '^-?[0-9]+$') THEN {inv} END IF; BEGIN {vn} := (_p_params->>{_lit(pn)})::integer; EXCEPTION WHEN others THEN {inv} END;" + (f" IF {vn} < {int(vt.min)} THEN {inv} END IF;" if vt and vt.min is not None else "") + (f" IF {vn} > {int(vt.max)} THEN {inv} END IF;" if vt and vt.max is not None else "")
        else: chk += f"IF pg_catalog.jsonb_typeof(_p_params->{_lit(pn)}) <> 'string' OR NOT ((_p_params->>{_lit(pn)}) IN ({', '.join(_lit(x) for x in m.value_types[ps.type.target].enum)})) THEN {inv} END IF; {vn} := _p_params->>{_lit(pn)};"
        body.append(chk + " END IF;")
    load_refs = lambda: [f"SELECT * INTO {rmap[pn]} FROM ont_data.{_ident(ot_id)} WHERE {_ident(m.object_types[ot_id].pk_id)} = {pmap[pn]}; IF NOT FOUND THEN {ref('not_visible', 'target_not_visible')} END IF;" for pn, ot_id in refs]
    body += load_refs()
    if ac.locks:
        decls.append("_v_lock_oid uuid; _v_lk uuid[];"); by_ot: dict[str, list[str]] = {}
        for rp in ac.locks: by_ot.setdefault(rp.leaf_type.target, []).append(_ref_sql(rp, m, pmap, rmap, False))
        lks = ["SET LOCAL lock_timeout = '2s';"] + [f"_v_lk := ARRAY[{', '.join(oes)}]::uuid[]; IF pg_catalog.array_position(_v_lk, NULL) IS NOT NULL THEN {ref('not_visible', 'target_not_visible')} END IF; FOR _v_lock_oid IN SELECT DISTINCT _x FROM pg_catalog.unnest(_v_lk) AS _x ORDER BY _x LOOP PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended({_lit(ot_id + ':')} || _v_lock_oid::text, 0)); PERFORM 1 FROM ont_data.{_ident(ot_id)} WHERE {_ident(m.object_types[ot_id].pk_id)} = _v_lock_oid FOR NO KEY UPDATE; END LOOP;" for ot_id, oes in sorted(by_ot.items())]
        body += ["BEGIN " + " ".join(lks) + f" EXCEPTION WHEN lock_not_available THEN {ref('rule', 'lock_timeout')} END;"] + load_refs()
    for ci, crit in enumerate(ac.submission_criteria):  # K4
        ev = f"ont_pol.{_ident(sys_map[(ac.id, ci)][0])}({', '.join(pmap[p] for p in sys_map[(ac.id, ci)][1])})" if crit.view == "as_system" else f"COALESCE(({_crit_sql(crit.expr, m, pmap, rmap, False)}), false)"
        body.append(f"_v_ok := {ev}; IF NOT _v_ok THEN {ref('not_allowed' if expr_has_actor(crit.expr) else 'rule', crit.code)} END IF;")

    hidden_p, rec_props, rsqls = set(), [], ([f"_v_obj_refs := ARRAY[{', '.join(f'{_lit(ot_id + chr(58))} || {pmap[pn]}::text' for pn, ot_id in refs)}]::text[];"] if refs else [])
    subjs = ["_v_actor"] + [pmap[p] for p, ps in ac.parameters.items() if ps.is_person_id] + [f"{rmap[pn]}.{_ident(pr_id)}" for pn, ot_id in refs for pr_id, pr in m.object_types[ot_id].properties.items() if pr.is_person_id]
    for r in ac.rules:
        ot = m.object_types[r.ot_id]; pk, ppm = _ident(ot.pk_id), _pp_map(ot)
        if r.kind == "delete_object":
            tv = pmap[r.target_param]; rsqls.append(f"DELETE FROM ont_data.{_ident(ot.id)} WHERE {pk} = {tv}; IF NOT FOUND THEN RAISE EXCEPTION 'target_gone' USING ERRCODE = 'P0002'; END IF; _v_edited_oids := pg_catalog.array_append(_v_edited_oids, {tv});"); continue
        bc, bv, bs, pps = [], [], [], {}
        for pr_id, rv in r.sets:
            ve = pmap[rv.param] if rv.param is not None else _lit(rv.lit)
            if pr_id in ppm: pps.setdefault(ppm[pr_id], []).append((pr_id, ve)); (hidden_p.add(rv.param) if rv.param is not None else None)
            else: bc.append(_ident(pr_id)); bv.append(ve); bs.append(f"{_ident(pr_id)} = {ve}"); rec_props.append(pr_id)
        if r.kind == "create_object":
            rsqls += [f"_v_created_oid := pg_catalog.gen_random_uuid(); INSERT INTO ont_data.{_ident(ot.id)}({pk}, {', '.join(bc)}) VALUES (_v_created_oid, {', '.join(bv)}); _v_edited_oids := pg_catalog.array_append(_v_edited_oids, _v_created_oid); _v_obj_refs := pg_catalog.array_append(_v_obj_refs, {_lit(ot.id + ':')} || _v_created_oid::text);"] + [f"IF {' OR '.join(f'{ve} IS NOT NULL' for _, ve in ps)} THEN INSERT INTO ont_data.{_ident(f'{ot.id}__{pp_id}')}({pk}, {', '.join(_ident(p) for p, _ in ps)}) VALUES (_v_created_oid, {', '.join(ve for _, ve in ps)}); END IF;" for pp_id, ps in pps.items()]
        else:
            tv = pmap[r.target_param]; rsqls.append(f"UPDATE ont_data.{_ident(ot.id)} SET {', '.join(bs)} WHERE {pk} = {tv}; IF NOT FOUND THEN RAISE EXCEPTION 'target_gone' USING ERRCODE = 'P0002'; END IF; _v_edited_oids := pg_catalog.array_append(_v_edited_oids, {tv});")
    safe_kv = [f"'action', {_lit(ac.api_name)}"] + [f"{_lit(p)}, {pmap[p]}" for p in ac.parameters if p not in hidden_p]
    rpa = "ARRAY[" + ",".join(_lit(p) for p in sorted(set(rec_props))) + "]::text[]"
    body.append("BEGIN\n  " + "\n  ".join(rsqls) + f"\n  _v_action_id := pg_catalog.gen_random_uuid(); INSERT INTO ont_data.action_log(action_id, request_id, action_type, action_api_name, actor_pid, edited_oids, decision_meta) VALUES (_v_action_id, _v_req_id, {_lit(ac.id)}, {_lit(ac.api_name)}, _v_actor, _v_edited_oids, pg_catalog.jsonb_build_object('edited_count', pg_catalog.cardinality(_v_edited_oids)));\n  FOR _v_sub IN SELECT DISTINCT _x FROM pg_catalog.unnest(ARRAY[{', '.join(subjs)}]::uuid[]) AS _x WHERE _x IS NOT NULL LOOP INSERT INTO ont_data.log_payload(action_id, subject_oid, object_refs, recorded_props, body) VALUES (_v_action_id, _v_sub, _v_obj_refs, {rpa}, pg_catalog.jsonb_build_object({', '.join(safe_kv)})); END LOOP;\nEXCEPTION WHEN no_data_found THEN {ref('not_visible', 'target_not_visible')} WHEN unique_violation THEN {ref('rule', 'unique_violation')} WHEN check_violation OR not_null_violation OR invalid_text_representation THEN {ref('invalid', 'constraint_violation')} WHEN lock_not_available THEN {ref('rule', 'lock_timeout')} WHEN foreign_key_violation THEN {ref('rule', 'fk_violation')} END;\nRETURN pg_catalog.jsonb_build_object('ok', true, 'action_id', _v_action_id, 'created_oid', _v_created_oid, 'edited_oids', _v_edited_oids);")
    fn_body = "\nDECLARE " + " ".join(decls) + "\nBEGIN\n  " + "\n  ".join(body) + "\nEND; "
    return f"CREATE FUNCTION ont_api.{_ident('act_' + ac.id)}(_p_params jsonb) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ont_data, ont_pol, ont_auth, ont_api, pg_temp AS {_dq(fn_body)};\nREVOKE ALL ON FUNCTION ont_api.{_ident('act_' + ac.id)}(jsonb) FROM PUBLIC; GRANT EXECUTE ON FUNCTION ont_api.{_ident('act_' + ac.id)}(jsonb) TO ont_app;"
