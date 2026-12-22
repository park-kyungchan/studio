#!/usr/bin/env python3
"""Compare ontology/studio.ontology.json against live PostgreSQL 17 database.
Fails non-zero whenever either side has what the other lacks.
"""
import json, os, subprocess, sys

def q(db_url: str, sql: str) -> list[list[str]]:
    r = subprocess.run(["psql", db_url, "-X", "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"psql failed: {r.stderr.strip()}")
    return [line.split("\t") for line in r.stdout.splitlines() if line]

def main() -> int:
    if len(sys.argv) != 2 or not os.environ.get("DATABASE_URL"):
        sys.stderr.write("usage: DATABASE_URL=... check_ontology.py <ontology.json>\n"); return 2
    db_url, spec, errs = os.environ["DATABASE_URL"], json.load(open(sys.argv[1])), []

    # 1. Domain, version, interfaces, and grant consistency
    meta = q(db_url, "SELECT domain, version FROM ontology_meta WHERE id = true")
    if meta != [[spec["domain"], str(spec["version"])]]:
        errs.append(f"ontology_meta mismatch: db={meta} spec={(spec['domain'], spec['version'])}")
    for oname, odef in spec["object_types"].items():
        for iface in odef.get("implements", []):
            for pname in spec["interfaces"][iface]["properties"]:
                if pname not in odef["properties"]:
                    errs.append(f"object {oname} implements {iface} without property {pname}")
    grant_actions = {g["principal"]: set(g["actions"]) for g in spec["grants"]}
    for aname, adef in spec["action_types"].items():
        spec_roles = set(adef["allowed_roles"])
        g_roles = {r for r, acts in grant_actions.items() if aname in acts}
        if spec_roles != g_roles:
            errs.append(f"action {aname} grants mismatch: allowed={sorted(spec_roles)} grants={sorted(g_roles)}")

    # 2. Object types <-> public base tables & columns + NOT NULL
    db_tables = {r[0] for r in q(db_url, "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")}
    spec_tables = {o["table"] for o in spec["object_types"].values()}
    for extra in sorted(db_tables - spec_tables - {"ontology_meta"}): errs.append(f"undeclared db table: {extra}")
    for miss in sorted(spec_tables - db_tables): errs.append(f"missing db table: {miss}")
    db_cols: dict[str, dict[str, bool]] = {}
    for t, c, nf in q(db_url, "SELECT table_name, column_name, is_nullable FROM information_schema.columns WHERE table_schema='public'"):
        db_cols.setdefault(t, {})[c] = (nf == "NO")
    for odef in spec["object_types"].values():
        t = odef["table"]
        if t not in db_cols: continue
        for extra in sorted(set(db_cols[t]) - set(odef["properties"])): errs.append(f"undeclared column: {t}.{extra}")
        for miss in sorted(set(odef["properties"]) - set(db_cols[t])): errs.append(f"missing column: {t}.{miss}")
        for c, p in odef["properties"].items():
            if c in db_cols[t] and bool(p["required"]) != db_cols[t][c]:
                errs.append(f"{t}.{c} NOT NULL mismatch: db={db_cols[t][c]} spec={p['required']}")

    # 3. Link types <-> foreign keys
    db_fks = {tuple(r) for r in q(db_url, """
        SELECT conrelid::regclass::text, a.attname, confrelid::regclass::text FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
        WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace""")}
    spec_fks = {(spec["object_types"][l["from"]]["table"], l["via"], spec["object_types"][l["to"]]["table"]) for l in spec["link_types"].values()}
    for extra in sorted(db_fks - spec_fks): errs.append(f"undeclared FK: {extra}")
    for miss in sorted(spec_fks - db_fks): errs.append(f"missing FK: {miss}")

    # 4. Views (security_invoker), actions (SECURITY DEFINER + params), functions, needed_fact
    db_views = {r[0]: r[1] for r in q(db_url, "SELECT c.relname, COALESCE(array_to_string(c.reloptions,','),'') FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='v'")}
    for extra in sorted(set(db_views) - set(spec["views"])): errs.append(f"undeclared view: {extra}")
    for v, vd in spec["views"].items():
        if v not in db_views: errs.append(f"missing view: {v}")
        elif vd.get("security_invoker") and "security_invoker=true" not in db_views[v]: errs.append(f"view {v} lacks security_invoker=true")

    db_acts = {r[0]: (r[1].split(",") if r[1] else []) for r in q(db_url, """
        SELECT p.proname, COALESCE(array_to_string(p.proargnames,','),'') FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.prosecdef AND p.prorettype='jsonb'::regtype AND p.proname NOT LIKE 'core_%'""")}
    spec_acts = {a["db_function"]: [p["name"] for p in a["parameters"]] for a in spec["action_types"].values()}
    for extra in sorted(set(db_acts) - set(spec_acts)): errs.append(f"undeclared action: {extra}")
    for a, ps in spec_acts.items():
        if a not in db_acts: errs.append(f"missing action: {a}")
        elif db_acts[a] != ps: errs.append(f"action {a} params mismatch: db={db_acts[a]} spec={ps}")

    db_fns = {r[0]: int(r[1]) for r in q(db_url, "SELECT p.proname, p.pronargs FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'")}
    for fd in spec["functions"].values():
        fn = fd["db_function"]
        if fn not in db_fns: errs.append(f"missing function: {fn}")
        elif db_fns[fn] != len(fd["parameters"]): errs.append(f"function {fn} arity mismatch")

    db_nf = {tuple(r) for r in q(db_url, "SELECT action_name, fact_name, requirement FROM needed_fact")}
    spec_nf = {(an, nf["fact_name"], nf["requirement"]) for an, ad in spec["action_types"].items() for nf in ad.get("needed_facts", [])}
    if db_nf != spec_nf: errs.append(f"needed_fact mismatch: db={sorted(db_nf)} spec={sorted(spec_nf)}")

    # 5. Security policies: RLS + SELECT policy + zero direct DML grants
    rls = {r[0]: (r[1] == "t") for r in q(db_url, "SELECT c.relname, c.relrowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r'")}
    pols = {r[0] for r in q(db_url, "SELECT tablename FROM pg_policies WHERE schemaname='public' AND cmd='SELECT'")}
    for o in spec["object_types"].values():
        t, want = o["table"], bool(o["security_policy"]["rls"])
        if rls.get(t) != want: errs.append(f"{t} RLS mismatch: db={rls.get(t)} spec={want}")
        if want and t not in pols: errs.append(f"{t} lacks SELECT RLS policy")
    dml = q(db_url, "SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants WHERE table_schema='public' AND grantee IN ('studio_app','owner','manager','desk','teacher','guardian','agent') AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE')")
    if dml: errs.append(f"forbidden direct DML grants: {dml}")

    if errs:
        for e in errs: sys.stderr.write(f"ONTOLOGY DRIFT: {e}\n")
        return 1
    print(f"OK: {spec['domain']} v{spec['version']} matches DB ({len(spec_tables)} tables, {len(spec_fks)} links, {len(spec_acts)} actions, {len(spec['functions'])} functions)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
