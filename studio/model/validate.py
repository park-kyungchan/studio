"""AST validator & all 12 compiler refusals for Studio S1 models.
Corpus: L/K/S = corpus/{L,K,S}.md; [ours] = Studio extensions (MODEL-STEP.md s1).
"""
import re

ID_RE, PASCAL_RE, CAMEL_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$"), re.compile(r"^[A-Z][A-Za-z0-9]{0,99}$"), re.compile(r"^[a-z][A-Za-z0-9]{0,99}$")
STATUSES = {"experimental", "active", "deprecated", "hidden"}  # L5; [ours] drops promoted/example
RESERVED_API = {"ontology", "object", "property", "link", "relation", "rid", "primarykey", "typeid", "ontologyobject"}  # L7, L9
PROHIBITED_PK = {"float", "double", "decimal", "vector", "array", "struct", "media_reference", "time_series", "geotemporal_series", "attachment", "geopoint", "geoshape", "marking", "cipher"}  # L8
NOT_BUILT = {"effects", "outbox", "split", "rename", "functions", "link_properties", "backing_object", "sum", "list", "batch_for_each", "now", "time", "interval_overlap"}  # [ours] Refusal 11
RAW_SQL_KEYS = {"sql", "raw_sql", "where_sql", "expr_sql", "expression", "query", "ddl"}  # [ours] Refusal 1
NEG_MEMBER = {"role", "actor_role", "group", "marking", "org", "org_domain"}  # S7 + [ours] Refusal 2
ON_ERASE = {"delete", "detach", "keep_without_person"}  # [ours] Refusal 6
TOP_KEYS = {"format", "org_domain", "version", "roles", "value_types", "object_types", "link_types", "action_types", "grants", "migrations"}
CRIT_OPS = {"all", "any", "none", "actor_role", "actor_match", "linked", "eq", "lt", "le", "gt", "ge"}

class ModelValidationError(Exception):
    def __init__(self, errors: list[tuple[str, str]]):
        self.errors = errors; super().__init__("; ".join(f"{c}: {m}" for c, m in errors))
    @property
    def codes(self) -> set[str]: return {c for c, _ in self.errors}

def _has_key(n, keys: set[str]) -> bool:
    if isinstance(n, dict): return any(k in keys or _has_key(v, keys) for k, v in n.items())
    return any(_has_key(x, keys) for x in n) if isinstance(n, list) else False

def _scan_banned(n, errs: list[tuple[str, str]], path: str = "$"):
    if isinstance(n, dict):
        for k, v in n.items():
            if k in NOT_BUILT: errs.append(("not_built", f"not built: {k} at {path}"))
            elif k in RAW_SQL_KEYS: errs.append(("raw_sql", f"raw SQL key {k} at {path}"))
            if k in ("type", "base", "op") and isinstance(v, str) and v in NOT_BUILT: errs.append(("not_built", f"not built: {v}"))
            _scan_banned(v, errs, f"{path}.{k}")
    elif isinstance(n, list):
        for i, x in enumerate(n): _scan_banned(x, errs, f"{path}[{i}]")

def _walk_crit(n, ctx: str, errs: list[tuple[str, str]], cl_froms: list[str]):
    if not isinstance(n, dict): errs.append(("invalid_criterion", ctx)); return
    ops = set(n) - {"code", "view"}
    if not ops or not (ops <= CRIT_OPS): errs.append(("invalid_criterion", f"{ops - CRIT_OPS} in {ctx}"))
    for k, v in n.items():
        if k in ("not", "none") and _has_key(v, NEG_MEMBER): errs.append(("negated_membership", f"{k} in {ctx}"))
        if k in ("all", "any", "none") and isinstance(v, list):
            for ch in v: _walk_crit(ch, ctx, errs, cl_froms)
        elif k in ("eq", "lt", "le", "gt", "ge") and isinstance(v, list):
            for ch in v:
                if isinstance(ch, dict) and "count_linked" in ch and "from" in ch["count_linked"]: cl_froms.append(ch["count_linked"]["from"])

def _check_policy(pol, ctx: str, roles: set[str], ot: dict | None, lks: dict, errs: list[tuple[str, str]]):
    # S4, S7; object-security-policies.md:11-15,51-53; [ours] positive-only policies
    if not isinstance(pol, dict) or not isinstance(pol.get("any"), list) or not pol["any"]:
        errs.append(("missing_object_policy" if ot else "invalid_policy", ctx)); return
    if _has_key(pol, {"not", "none"}): errs.append(("negated_membership", ctx)); return
    allow = {"role", "actor_match", "path"} if ot else {"role"}
    for cl in pol["any"]:
        if not isinstance(cl, dict) or not cl or not (set(cl) <= allow): errs.append(("invalid_policy", ctx)); continue
        if "role" in cl and cl["role"] not in roles: errs.append(("invalid_policy", ctx))
        if "actor_match" in cl and ot and cl["actor_match"] not in ot["properties"]: errs.append(("invalid_policy", ctx))
        if "path" in cl and (not isinstance(cl["path"], list) or not cl["path"] or any(not isinstance(s, dict) or s.get("link") not in lks or s.get("dir") not in ("forward", "reverse") for s in cl["path"])):
            errs.append(("invalid_policy", ctx))

def _check_type(ts, vts: dict, ots: dict, ctx: str, errs: list[tuple[str, str]]):
    ok = (ts in ("string", "integer", "uuid")) if isinstance(ts, str) else (
        isinstance(ts, dict) and ((set(ts) == {"value_type"} and ts["value_type"] in vts) or (set(ts) == {"ref"} and ts["ref"] in ots))
    )
    if not ok: errs.append(("invalid_type", ctx))

def _check_name(rid: str, api: str, pat, seen_api: set[str], extra_res: set[str], errs: list[tuple[str, str]]):
    if not pat.match(api): errs.append(("invalid_api_name", f"{rid}:{api}"))
    if api.lower() in RESERVED_API or api in extra_res: errs.append(("reserved_api_name", f"{rid}:{api}"))
    if api in seen_api: errs.append(("duplicate_api_name", api))
    seen_api.add(api)

def validate_model(model: dict, previous_model: dict | None = None, retired_ids: set[str] | None = None,
                   allow_revive_hidden: bool = False, replay: dict | None = None):
    """Validate S1 model against all 12 compiler refusals; raise ModelValidationError on violation."""
    errs: list[tuple[str, str]] = []
    if not isinstance(model, dict): raise ModelValidationError([("invalid_model", "not dict")])
    _scan_banned(model, errs)
    if model.get("format") != "studio-model/v1": errs.append(("invalid_format", "format"))
    if set(model) - TOP_KEYS: errs.append(("unsupported_construct", str(sorted(set(model) - TOP_KEYS))))
    if not isinstance(model.get("org_domain"), str) or not ID_RE.match(model["org_domain"]): errs.append(("invalid_id", "org_domain"))
    roles, vts, ots = set(model.get("roles", [])), model.get("value_types", {}), model.get("object_types", {})
    lks, acs, grants = model.get("link_types", {}), model.get("action_types", {}), model.get("grants", [])

    for vt_id, vt in vts.items():  # L12
        if not ID_RE.match(vt_id): errs.append(("invalid_id", vt_id))
        if vt.get("base") not in ("integer", "string"): errs.append(("invalid_type", vt_id))

    all_ids, seen_ot = set(), set()
    for ot_id, ot in ots.items():  # L5, L7-L9, S4, S7, [ours]
        if not ID_RE.match(ot_id) or ot_id in all_ids: errs.append(("invalid_id", ot_id))
        all_ids.add(ot_id); _check_name(ot_id, ot.get("api_name", ""), PASCAL_RE, seen_ot, set(), errs)
        if ot.get("status") not in STATUSES: errs.append(("invalid_status", ot_id))
        pk_id, pk_t = ot.get("primary_key", {}).get("id", ""), ot.get("primary_key", {}).get("type", "")
        if not ID_RE.match(pk_id): errs.append(("invalid_id", pk_id))
        if pk_t in PROHIBITED_PK: errs.append(("prohibited_pk_type", pk_t))
        elif pk_t != "uuid": errs.append(("invalid_type", f"{ot_id} pk"))
        props = ot.get("properties", {})
        if not props or ot.get("title") not in props: errs.append(("invalid_model", f"{ot_id} props/title"))
        seen_p: set[str] = set()
        for pr_id, pr in props.items():
            if not ID_RE.match(pr_id) or pr_id == pk_id: errs.append(("invalid_id", pr_id))
            _check_name(pr_id, pr.get("api_name", ""), CAMEL_RE, seen_p, {"oid"}, errs)
            if pr.get("status") not in STATUSES: errs.append(("invalid_status", pr_id))
            _check_type(pr.get("type"), vts, ots, f"{ot_id}.{pr_id}", errs)
            if pr.get("is_person_id") or (isinstance(pr.get("type"), dict) and "ref" in pr["type"] and ots.get(pr["type"]["ref"], {}).get("is_person")):
                oe = pr.get("on_erase")  # Refusal 6 ([ours] Finding 6)
                if oe not in ON_ERASE: errs.append(("missing_on_erase", f"{ot_id}.{pr_id}"))
                elif oe == "detach" and pr.get("required"): errs.append(("detach_on_required", f"{ot_id}.{pr_id}"))
        for uc in ot.get("unique", []):
            if not uc or any(c not in props for c in uc): errs.append(("invalid_unique", ot_id))
        if "object_policy" not in ot: errs.append(("missing_object_policy", ot_id))  # Refusal 2
        else: _check_policy(ot["object_policy"], f"{ot_id}.object_policy", roles, ot, lks, errs)
        cov: set[str] = set()
        for pp_id, pp in ot.get("property_policies", {}).items():  # Refusal 3 (S4)
            if not ID_RE.match(pp_id) or not pp.get("properties"): errs.append(("invalid_policy", f"{ot_id}.{pp_id}"))
            for p in pp.get("properties", []):
                if p == pk_id: errs.append(("property_policy_pk", f"{ot_id}.{pp_id}"))
                elif p not in props: errs.append(("invalid_policy", f"{ot_id}.{pp_id}.{p}"))
                elif p in cov: errs.append(("property_policy_overlap", f"{ot_id}.{pp_id}.{p}"))
                cov.add(p)
            _check_policy(pp.get("policy"), f"{ot_id}.{pp_id}", roles, None, lks, errs)

    for lk_id, lk in lks.items():  # L13
        if not ID_RE.match(lk_id) or lk_id in all_ids: errs.append(("invalid_id", lk_id))
        all_ids.add(lk_id)
        if lk.get("status") not in STATUSES: errs.append(("invalid_status", lk_id))
        if lk.get("from") not in ots or lk.get("to") not in ots or lk.get("via") not in ots[lk["from"]]["properties"]: errs.append(("invalid_link", lk_id))

    seen_ac: set[str] = set()
    for ac_id, ac in acs.items():  # K3, K4, [ours] Refusals 4, 5, 7, 9, 10
        if not ID_RE.match(ac_id) or ac_id in all_ids: errs.append(("invalid_id", ac_id))
        all_ids.add(ac_id); _check_name(ac_id, ac.get("api_name", ""), CAMEL_RE, seen_ac, set(), errs)
        if ac.get("status") not in STATUSES: errs.append(("invalid_status", ac_id))
        params, locks = ac.get("parameters", {}), set(ac.get("locks", []))
        for pn, ps in params.items():
            if not CAMEL_RE.match(pn): errs.append(("invalid_id", pn))
            _check_type(ps.get("type"), vts, ots, f"{ac_id}.{pn}", errs)
        for crit in ac.get("submission_criteria", []):
            if crit.get("view") not in ("as_caller", "as_system"): errs.append(("missing_criterion_view", f"{ac_id}.{crit.get('code')}"))
            clf: list[str] = []; _walk_crit(crit, f"{ac_id}.{crit.get('code')}", errs, clf)
            for cf in clf:
                if cf not in locks: errs.append(("unlocked_count_linked", f"{ac_id}:{cf}"))
        created, deleted = set(), set()
        fut_c = {r.get("as") or r.get("target") for r in ac.get("rules", []) if "create_object" in r and (r.get("as") or r.get("target"))}
        for r in ac.get("rules", []):
            if "create_object" in r:
                ot_id, al = r["create_object"], r.get("as") or r.get("target")
                if al and (al in created or al in deleted): errs.append(("invalid_rule_order", f"{ac_id}:{al}"))
                if al: created.add(al)
                if ot_id not in ots: errs.append(("invalid_rule", ac_id)); continue
                ot, sets = ots[ot_id], r.get("set", {})
                if ot["primary_key"]["id"] in sets: errs.append(("pk_mutation", ac_id))
                for pr_id, pr in ot["properties"].items():
                    if pr.get("required") and (pr_id not in sets or sets[pr_id] is None or (isinstance(sets[pr_id], str) and sets[pr_id].startswith("$") and not params.get(sets[pr_id][1:], {}).get("required"))):
                        errs.append(("optional_param_for_required_prop", f"{ac_id}.{pr_id}"))
            elif "modify_object" in r:
                ot_id, tgt = r["modify_object"], r.get("target")
                if tgt in deleted or (tgt in fut_c and tgt not in created): errs.append(("invalid_rule_order", f"{ac_id}:{tgt}"))
                if ot_id not in ots: errs.append(("invalid_rule", ac_id)); continue
                ot, sets = ots[ot_id], r.get("set", {})
                if ot.get("append_only"): errs.append(("append_only_mutation", f"{ac_id}:{ot_id}"))
                if ot["primary_key"]["id"] in sets: errs.append(("pk_mutation", ac_id))
                for pr_id, v in sets.items():
                    if pr_id in ot["properties"] and ot["properties"][pr_id].get("required") and (v is None or (isinstance(v, str) and v.startswith("$") and not params.get(v[1:], {}).get("required"))):
                        errs.append(("optional_param_for_required_prop", f"{ac_id}.{pr_id}"))
            elif "delete_object" in r:
                ot_id, tgt = r["delete_object"], r.get("target")
                if tgt in deleted or (tgt in fut_c and tgt not in created): errs.append(("invalid_rule_order", f"{ac_id}:{tgt}"))
                deleted.add(tgt)
                if ot_id not in ots: errs.append(("invalid_rule", ac_id)); continue
                if ots[ot_id].get("append_only"): errs.append(("append_only_mutation", f"{ac_id}:{ot_id}"))
            else: errs.append(("invalid_rule", ac_id))

    for g in grants:  # Refusal 4 ([ours] Finding 3)
        if g.get("role") not in roles: errs.append(("invalid_grant", str(g.get("role"))))
        if g.get("role") != "staff":
            for ac_id in g.get("actions", []):
                if ac_id in acs and not any(c.get("view") == "as_caller" and _has_key(c, {"actor_match", "actor_role"}) for c in acs[ac_id].get("submission_criteria", [])):
                    errs.append(("unscoped_non_staff_action", f"{g['role']}:{ac_id}"))

    # Refusal 8: L5 (metadata-statuses.md:47-50) + [ours] Finding 7 (rollback revives hidden id)
    cur = _all_res(model); old = _all_res(previous_model) if previous_model else {}
    for rid, (st, api) in old.items():
        if st == "active" and (rid not in cur or cur[rid][1] != api): errs.append(("active_drop_or_rename", rid))
    for rid in (retired_ids or set()):
        if rid in cur and not (allow_revive_hidden and old.get(rid, ("", ""))[0] == "hidden"): errs.append(("retired_id_reused", rid))
    for mig in model.get("migrations", []):
        if isinstance(mig, dict) and mig.get("op") in ("drop", "rename") and cur.get(mig.get("target"), ("", ""))[0] == "active":
            errs.append(("active_drop_or_rename", str(mig.get("target"))))
    if replay is not None: _check_replay_cov(model, replay, errs)
    if errs: raise ModelValidationError(errs)

def _all_res(m: dict) -> dict[str, tuple[str, str]]:
    r = {rid: (o.get("status", ""), o.get("api_name", "")) for k in ("object_types", "action_types") for rid, o in m.get(k, {}).items()}
    r.update({pid: (p.get("status", ""), p.get("api_name", "")) for ot in m.get("object_types", {}).values() for pid, p in ot.get("properties", {}).items()})
    r.update({lid: (lk.get("status", ""), f"{lk.get('names', {}).get('forward','')}/{lk.get('names', {}).get('reverse','')}") for lid, lk in m.get("link_types", {}).items()})
    return r

def _check_replay_cov(model: dict, replay: dict, errs: list[tuple[str, str]]):
    # Refusal 12: DECIDED.md cond (b)
    actors = replay.get("seed", {}).get("actors", {})
    sr, st, sa, sm = set(), set(), set(), set()
    for case in replay.get("cases", []):
        for s in case.get("steps", []):
            for c in (s.get("calls", [s]) if s.get("op") == "parallel" else [s]):
                if isinstance(c.get("caller"), str) and c["caller"] in actors: sr.update(actors[c["caller"]].get("roles", []))
                op = c.get("op")
                if op == "read":
                    st.add(c.get("type"))
                    for row in c.get("expect", {}).get("rows", []): sm.update((c.get("type"), k) for k, v in row.items() if v is None)
                elif op == "action" or (s.get("op") == "parallel" and "name" in c): sa.add(c.get("name"))
                elif op == "direct_write": st.add(c.get("type"))
    for r in model.get("roles", []):
        if r not in sr: errs.append(("replay_coverage_gap", f"role {r}"))
    for ot in model.get("object_types", {}).values():
        if ot["api_name"] not in st: errs.append(("replay_coverage_gap", f"type {ot['api_name']}"))
        for pp_id, pp in ot.get("property_policies", {}).items():
            if not any((ot["api_name"], ot["properties"][p]["api_name"]) in sm for p in pp["properties"]): errs.append(("replay_coverage_gap", f"pp {pp_id}"))
    for ac in model.get("action_types", {}).values():
        if ac["api_name"] not in sa: errs.append(("replay_coverage_gap", f"action {ac['api_name']}"))

def validate_replay_coverage(model: dict, replay: dict):
    errs: list[tuple[str, str]] = []; _check_replay_cov(model, replay, errs)
    if errs: raise ModelValidationError(errs)
