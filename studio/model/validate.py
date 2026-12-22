"""Single closed-shape consuming reader, typed AST & all 12 compiler refusals for Studio S1.
Corpus: L/K/S = corpus/{L,K,S}.md; [ours] = Studio extensions (MODEL-STEP.md s1).
"""
from __future__ import annotations
from collections import namedtuple
import json, re

ID_RE, PASCAL_RE, CAMEL_RE, LINK_RE = re.compile(r"^[a-z](?!.*__)[a-z0-9_]{0,26}$"), re.compile(r"^[A-Z][A-Za-z0-9]{0,99}$"), re.compile(r"^[a-z][A-Za-z0-9]{0,99}$"), re.compile(r"^[a-z][a-z0-9]{0,99}$")
STATUSES, RESERVED_IDS = {"experimental", "active", "deprecated", "hidden"}, {"action_log", "log_payload", "action_refusals"}  # L5; [ours]
RESERVED_API = {"ontology", "object", "property", "link", "relation", "rid", "primarykey", "typeid", "ontologyobject"}  # L7, L9
PROHIBITED_PK = {"float", "double", "decimal", "vector", "array", "struct", "media_reference", "time_series", "geotemporal_series", "attachment", "geopoint", "geoshape", "marking", "cipher"}  # L8
NOT_BUILT = {"effects", "outbox", "split", "rename", "functions", "link_properties", "backing_object", "sum", "list", "batch_for_each", "now", "time", "interval_overlap"}  # [ours] Refusal 11
UNENFORCED = {"pattern", "regex", "min_bytes", "min_length", "max_length", "multiple_of", "format_constraint", "unique_items"}  # [ours] unenforced -> not_built
RAW_SQL_KEYS = {"sql", "raw_sql", "where_sql", "expr_sql", "expression", "query", "ddl"}  # [ours] Refusal 1
NEG_MEMBER, ON_ERASE = {"role", "actor_role", "group", "marking", "org", "org_domain"}, {"delete", "detach", "keep_without_person"}  # S7 + [ours] Refusals 2, 6
CRIT_OPS, _MISS = {"all", "any", "none", "actor_role", "actor_match", "linked", "eq", "lt", "le", "gt", "ge"}, object()

class ModelValidationError(Exception):
    def __init__(self, errors: list[tuple[str, str]]): self.errors = errors; super().__init__("; ".join(f"{c}: {m}" for c, m in errors))
    @property
    def codes(self) -> set[str]: return {c for c, _ in self.errors}

# Typed immutable AST shared by validator and compiler (no raw dict reads in compile_pg)
TypeRef, ValueType = namedtuple("TypeRef", "kind target", defaults=(None,)), namedtuple("ValueType", "id base min max enum")
Prop, WhereEq = namedtuple("Prop", "id api_name type required status max_bytes is_person_id on_erase"), namedtuple("WhereEq", "prop_id rhs_param rhs_lit")
PathStep, PolicyClause, Policy = namedtuple("PathStep", "link_id dir target_ot via_col target_pk where actor_match"), namedtuple("PolicyClause", "role actor_match path"), namedtuple("Policy", "clauses")
PropPolicy, LinkType = namedtuple("PropPolicy", "id properties policy"), namedtuple("LinkType", "id from_ot via to_ot cardinality forward_name reverse_name status")
ObjectType = namedtuple("ObjectType", "id api_name display_name plural_display_name status pk_id pk_type title_prop unique append_only is_person properties object_policy property_policies")
Param, RefPath = namedtuple("Param", "name type required max_bytes is_person_id"), namedtuple("RefPath", "param steps leaf_type leaf_is_person")
ValExpr, CritExpr = namedtuple("ValExpr", "kind val_type lit ref from_ref link_id dir where", defaults=(None,) * 7), namedtuple("CritExpr", "op children role ref from_ref link_id dir where lhs rhs", defaults=((),) + (None,) * 8)
Criterion, RuleVal, Rule = namedtuple("Criterion", "code view expr"), namedtuple("RuleVal", "param lit", defaults=(None, None)), namedtuple("Rule", "kind ot_id target_param alias sets")
ActionType, Grant, Model = namedtuple("ActionType", "id api_name status locks parameters submission_criteria rules"), namedtuple("Grant", "role metadata read actions action_log_read"), namedtuple("Model", "org_domain version roles value_types object_types link_types action_types grants raw_json")

_is_int = lambda v: isinstance(v, int) and not isinstance(v, bool)
expr_has_actor = lambda e: e.op in ("actor_role", "actor_match") or any(expr_has_actor(c) for c in e.children)
_has_key = lambda n, ks: any(k in ks or _has_key(v, ks) for k, v in n.items()) if isinstance(n, dict) else (any(_has_key(x, ks) for x in n) if isinstance(n, list) else False)
_base_of = lambda t, vts: vts[t.target].base if t.kind == "value_type" else ("uuid" if t.kind == "ref" else t.kind)

class _Obj:
    __slots__ = ("_r", "_d", "_ptr", "_used")
    def __init__(self, r: _Reader, d: dict, ptr: str): self._r, self._d, self._ptr, self._used = r, d, ptr, set()
    has, unused = lambda self, k: k in self._d, lambda self: sorted(set(self._d) - self._used)
    def req(self, k: str, code: str = "missing_key"): return (self._used.add(k) or self._d[k]) if k in self._d else (self._r.err(code, f"{self._ptr}/{k}") or _MISS)
    def opt(self, k: str, default=None): return (self._used.add(k) or self._d[k]) if k in self._d else default
    def req_obj(self, k: str, code: str = "missing_key") -> _Obj | None: return None if (v := self.req(k, code)) is _MISS else self._r.wrap(v, f"{self._ptr}/{k}", code if code != "missing_key" else "invalid_model")
    def opt_obj(self, k: str) -> _Obj | None: return None if k not in self._d else self._r.wrap(self.opt(k), f"{self._ptr}/{k}")
    def req_bool(self, k: str, code: str = "invalid_model") -> bool: v = self.req(k); ok = isinstance(v, bool); (self._r.err(code, f"{self._ptr}/{k}") if not ok and v is not _MISS else None); return v if ok else False
    def req_str(self, k: str, code: str = "invalid_model") -> str: v = self.req(k); ok = isinstance(v, str) and bool(v.strip()) and "\x00" not in v; (self._r.err(code, f"{self._ptr}/{k}") if not ok and v is not _MISS else None); return v if ok else ""
    def status(self) -> str:
        if (st := self.req("status", "invalid_status")) is _MISS: return ""
        if not isinstance(st, str) or st not in STATUSES: self._r.err("invalid_status", f"{self._ptr}/status"); return ""
        if st != "active": self._r.err("not_built", f"status {st} at {self._ptr}/status")  # [ours] only active in S1
        return st
    def map_items(self):
        for k, v in self._d.items(): self._used.add(k); yield k, v

class _Reader:
    def __init__(self): self.errs: list[tuple[str, str]] = []; self.objs: list[_Obj] = []
    def err(self, code: str, msg: str): self.errs.append((code, msg))
    def wrap(self, d, ptr: str, code: str = "invalid_model") -> _Obj | None:
        if not isinstance(d, dict): self.err(code, f"{ptr}: expected object"); return None
        o = _Obj(self, d, ptr); self.objs.append(o); return o
    def finish(self): [self.err("not_built" if k in UNENFORCED else "unknown_key", f"{o._ptr}/{k}") for o in self.objs for k in o.unused() if k not in NOT_BUILT and k not in RAW_SQL_KEYS]

def _scan_banned(n, r: _Reader, ptr: str = ""):
    if isinstance(n, dict):
        for k, v in n.items():
            p = f"{ptr}/{k}"
            if k in NOT_BUILT: r.err("not_built", f"{k} at {p}")
            elif k in RAW_SQL_KEYS: r.err("raw_sql", f"{k} at {p}")
            if k in ("type", "base", "op") and isinstance(v, str) and v in NOT_BUILT: r.err("not_built", f"{v} at {p}")
            _scan_banned(v, r, p)
    elif isinstance(n, list): [_scan_banned(x, r, f"{ptr}/{i}") for i, x in enumerate(n)]

def _check_name(rid: str, api, pat, seen: set[str], extra_res: set[str], r: _Reader, ptr: str) -> str:
    if not isinstance(api, str) or not pat.match(api): r.err("invalid_api_name", f"{ptr}: {rid}:{api}"); return ""
    if api.lower() in RESERVED_API or api in extra_res: r.err("reserved_api_name", f"{ptr}: {rid}:{api}")
    if api in seen: r.err("duplicate_api_name", f"{ptr}: {api}")
    seen.add(api); return api

def _parse_type(raw, vts: dict, ot_ids: set[str], r: _Reader, ptr: str) -> TypeRef | None:
    if isinstance(raw, str): return TypeRef(raw) if raw in ("string", "integer", "uuid") else (r.err("invalid_type", f"{ptr}: {raw}") or None)
    if (o := r.wrap(raw, ptr, "invalid_type")) is None: return None
    if o.has("value_type") and not o.has("ref"): return TypeRef("value_type", vt) if isinstance(vt := o.req("value_type"), str) and vt in vts else (r.err("invalid_type", f"{ptr}/value_type") or None)
    if o.has("ref") and not o.has("value_type"): return TypeRef("ref", ot) if isinstance(ot := o.req("ref"), str) and ot in ot_ids else (r.err("invalid_type", f"{ptr}/ref") or None)
    r.err("invalid_type", ptr); return None

def _parse_typed_attrs(o: _Obj, vts: dict, ot_ids: set[str], r: _Reader):
    pt, req = _parse_type(o.req("type"), vts, ot_ids, r, f"{o._ptr}/type"), o.req_bool("required")
    if pt is not None and pt.kind == "ref" and not req: r.err("not_built", f"{o._ptr}: optional ref")  # [ours] optional refs refused
    mb = o.req("max_bytes") if o.has("max_bytes") else None
    if o.has("max_bytes") and (pt is None or pt.kind != "string" or not _is_int(mb) or mb < 1): r.err("not_built", f"{o._ptr}/max_bytes")
    has_ipi, ipi = o.has("is_person_id"), o.opt("is_person_id", False)
    if has_ipi and (not isinstance(ipi, bool) or pt is None or pt.kind != "uuid"): r.err("invalid_type", f"{o._ptr}/is_person_id"); ipi = False
    return pt, req, (mb if _is_int(mb) else None), bool(ipi)

def _check_lit(lit, t: TypeRef, vts: dict, r: _Reader, ptr: str):
    if isinstance(lit, str) and "\x00" in lit: r.err("invalid_type", f"{ptr}: nul")
    elif t.kind == "ref": r.err("not_built", f"{ptr}: literal for ref")
    elif t.kind == "uuid" or (t.kind == "integer" and not _is_int(lit)) or (t.kind == "string" and not isinstance(lit, str)): r.err("invalid_type", ptr)
    elif t.kind == "value_type" and (((vt := vts[t.target]).base == "string" and (not isinstance(lit, str) or lit not in vt.enum)) or (vt.base == "integer" and (not _is_int(lit) or (vt.min is not None and lit < vt.min) or (vt.max is not None and lit > vt.max)))): r.err("invalid_type", f"{ptr}: {lit!r}")

def _parse_where(wo: _Obj, tgt: ObjectType, hidden: dict[str, set[str]], params: dict | None, vts: dict, r: _Reader) -> WhereEq | None:
    if len(wo._d) != 1 or not wo.has("eq") or not isinstance(pair := wo.req("eq"), list) or len(pair) != 2 or not isinstance(pair[0], str): r.err("invalid_criterion", f"{wo._ptr}/eq"); return None
    if (pr := tgt.properties.get(pair[0])) is None: r.err("invalid_property", f"{wo._ptr}/eq/0"); return None
    if pr.id in hidden.get(tgt.id, ()): r.err("not_built", f"{wo._ptr}/eq/0: hidden"); return None
    if isinstance(pair[1], str) and pair[1].startswith("$"):
        if params is None or pair[1][1:] not in params: r.err("invalid_criterion" if params is not None else "invalid_policy", f"{wo._ptr}/eq/1"); return None
        ps = params[pair[1][1:]]
        if not ps.required or _base_of(ps.type, vts) != _base_of(pr.type, vts) or (pr.is_person_id and not ps.is_person_id): r.err("not_built", f"{wo._ptr}/eq/1"); return None
        return WhereEq(pr.id, ps.name, None)
    _check_lit(pair[1], pr.type, vts, r, f"{wo._ptr}/eq/1"); return WhereEq(pr.id, None, pair[1])

def _check_person_prop(pr: Prop | None, hid: set[str], r: _Reader, ptr: str) -> str | None:
    return (r.err("invalid_policy", ptr) or None) if pr is None else ((r.err("not_built", f"{ptr}: hidden/non-person") or None) if (pr.id in hid or not pr.is_person_id) else pr.id)

def _parse_policy(po: _Obj | None, ot: ObjectType | None, roles: set[str], ots: dict, lks: dict, vts: dict, hidden: dict[str, set[str]], r: _Reader, ptr: str) -> Policy:
    # S4, S7; object-security-policies.md:11-15,51-53; [ours] positive-only closed-shape policies
    miss = "missing_object_policy" if ot else "invalid_policy"
    if po is None: r.err(miss, ptr); return Policy(())
    if _has_key(po._d, {"not", "none"}): r.err("negated_membership", po._ptr); return Policy(())
    if not isinstance(any_raw := po.req("any", miss), list) or not any_raw: r.err(miss, po._ptr); return Policy(())
    clauses = []
    for i, raw_cl in enumerate(any_raw):
        if (co := r.wrap(raw_cl, f"{po._ptr}/any/{i}", "invalid_policy")) is None or not co._d: r.err("invalid_policy", f"{po._ptr}/any/{i}"); continue
        role = (rv if isinstance(rv := co.req("role"), str) and rv in roles else (r.err("invalid_policy", f"{co._ptr}/role") or None)) if co.has("role") else None
        am = _check_person_prop(ot.properties.get(co.req("actor_match")), hidden[ot.id], r, f"{co._ptr}/actor_match") if (ot is not None and co.has("actor_match")) else None
        steps = []
        if ot is not None and co.has("path"):
            if not isinstance(p_raw := co.req("path"), list) or not p_raw: r.err("invalid_policy", f"{co._ptr}/path")
            else:
                cur_ot, has_tie = ot.id, False
                for si, raw_st in enumerate(p_raw):
                    if (so := r.wrap(raw_st, f"{co._ptr}/path/{si}", "invalid_policy")) is None: continue
                    lid, d = so.req("link", "invalid_policy"), so.req("dir", "invalid_policy"); lk = lks.get(lid) if isinstance(lid, str) else None
                    if lk is None or d not in ("forward", "reverse") or (d == "forward" and lk.from_ot != cur_ot) or (d == "reverse" and lk.to_ot != cur_ot): r.err("invalid_policy", so._ptr); continue
                    nxt = lk.to_ot if d == "forward" else lk.from_ot; nxt_ot = ots[nxt]; wo = so.opt_obj("where"); wh = _parse_where(wo, nxt_ot, hidden, None, vts, r) if wo is not None else None
                    sam = _check_person_prop(nxt_ot.properties.get(so.req("actor_match")), hidden[nxt], r, f"{so._ptr}/actor_match") if so.has("actor_match") else None
                    has_tie = has_tie or (sam is not None); steps.append(PathStep(lk.id, d, nxt, lk.via, nxt_ot.pk_id, wh, sam)); cur_ot = nxt
                if steps and not has_tie: r.err("not_built", f"{co._ptr}/path: missing actor_match")
        if role is None and am is None and not steps: r.err("invalid_policy", co._ptr)
        clauses.append(PolicyClause(role, am, tuple(steps)))
    return Policy(tuple(clauses))

def _policy_reads(ot: ObjectType) -> set[tuple[str, str]]:
    out = {(ot.id, cl.actor_match) for cl in ot.object_policy.clauses if cl.actor_match}
    for cl in ot.object_policy.clauses:
        cur = ot.id
        for st in cl.path:
            out.update({(cur if st.dir == "forward" else st.target_ot, st.via_col)} | ({(st.target_ot, st.where.prop_id)} if st.where else set()) | ({(st.target_ot, st.actor_match)} if st.actor_match else set())); cur = st.target_ot
    return out

def _resolve_ref(expr, params: dict, ots: dict, hidden: dict[str, set[str]], r: _Reader, ptr: str, in_cond: bool = True) -> RefPath | None:
    if not isinstance(expr, str) or not expr.startswith("$"): r.err("invalid_criterion", ptr); return None
    parts = expr[1:].split(".")
    if (ps := params.get(parts[0])) is None: r.err("invalid_criterion", f"{ptr}: unknown ${parts[0]}"); return None
    if in_cond and not ps.required: r.err("not_built", f"{ptr}: optional param in condition"); return None
    cur_t, steps, is_p = ps.type, [], ps.is_person_id
    for seg in parts[1:]:
        if cur_t.kind != "ref" or cur_t.target not in ots: r.err("invalid_criterion", f"{ptr}: .{seg}"); return None
        ot = ots[cur_t.target]
        if (pr := ot.properties.get(seg)) is None: r.err("invalid_property", f"{ptr}: {seg}"); return None
        if pr.id in hidden[ot.id]: r.err("not_built", f"{ptr}: hidden {seg}"); return None
        steps.append((ot.id, pr.id)); cur_t, is_p = pr.type, pr.is_person_id
    return RefPath(ps.name, tuple(steps), cur_t, is_p)

def _parse_link_spec(lo: _Obj, params: dict, ots: dict, lks: dict, vts: dict, hidden: dict[str, set[str]], r: _Reader):
    fr, lid, d = _resolve_ref(lo.req("from", "invalid_criterion"), params, ots, hidden, r, f"{lo._ptr}/from"), lo.req("link", "invalid_criterion"), lo.req("dir", "invalid_criterion")
    lk = lks.get(lid) if isinstance(lid, str) else None
    if fr is None or lk is None or d not in ("forward", "reverse") or fr.leaf_type.kind != "ref" or (d == "forward" and lk.from_ot != fr.leaf_type.target) or (d == "reverse" and lk.to_ot != fr.leaf_type.target): r.err("invalid_criterion", lo._ptr); return None
    wo = lo.opt_obj("where"); return fr, lk, d, (_parse_where(wo, ots[lk.to_ot if d == "forward" else lk.from_ot], hidden, params, vts, r) if wo is not None else None)

def _parse_val(raw, params: dict, ots: dict, lks: dict, vts: dict, hidden: dict[str, set[str]], locks: set[str], r: _Reader, ptr: str) -> ValExpr | None:
    if isinstance(raw, dict):
        if (vo := r.wrap(raw, ptr, "invalid_criterion")) is None or len(vo._d) != 1 or not vo.has("count_linked") or (clo := vo.req_obj("count_linked", "invalid_criterion")) is None: r.err("invalid_criterion", ptr); return None
        raw_from = clo._d.get("from")
        if (spec := _parse_link_spec(clo, params, ots, lks, vts, hidden, r)) is None: return None
        if not isinstance(raw_from, str) or raw_from not in locks: r.err("unlocked_count_linked", f"{clo._ptr}: {raw_from}")
        return ValExpr("count_linked", TypeRef("integer"), from_ref=spec[0], link_id=spec[1].id, dir=spec[2], where=spec[3])
    if isinstance(raw, str) and raw.startswith("$"): return ValExpr("ref", rp.leaf_type, ref=rp) if (rp := _resolve_ref(raw, params, ots, hidden, r, ptr)) else None
    if isinstance(raw, str): return (r.err("invalid_type", f"{ptr}: nul") or None) if "\x00" in raw else ValExpr("lit", TypeRef("string"), lit=raw)
    return ValExpr("lit", TypeRef("integer"), lit=raw) if _is_int(raw) else (r.err("invalid_criterion", ptr) or None)

def _parse_crit(co: _Obj, roles: set[str], params: dict, ots: dict, lks: dict, vts: dict, hidden: dict[str, set[str]], locks: set[str], r: _Reader) -> CritExpr | None:
    # K4; submission-criteria.md:15-67; [ours] exactly one operator per node
    ops = co.unused()
    if any(k in ("not", "none") and _has_key(co._d[k], NEG_MEMBER) for k in ops): r.err("negated_membership", co._ptr)
    if len(ops) != 1 or ops[0] not in CRIT_OPS: r.err("invalid_criterion", f"{co._ptr}: ops={ops}"); return None
    op, val = ops[0], co.req(ops[0])
    if op in ("all", "any", "none"):
        if not isinstance(val, list) or not val: r.err("invalid_criterion", f"{co._ptr}/{op}"); return None
        return CritExpr(op, children=tuple(ce for i, ch in enumerate(val) if (cho := r.wrap(ch, f"{co._ptr}/{op}/{i}", "invalid_criterion")) and (ce := _parse_crit(cho, roles, params, ots, lks, vts, hidden, locks, r))))
    if op == "actor_role": return CritExpr(op, role=val) if isinstance(val, str) and val in roles else (r.err("invalid_criterion", f"{co._ptr}/actor_role") or None)
    if op == "actor_match": return None if (rp := _resolve_ref(val, params, ots, hidden, r, f"{co._ptr}/actor_match")) is None else (CritExpr(op, ref=rp) if rp.leaf_is_person else (r.err("not_built", f"{co._ptr}/actor_match: non-person") or None))
    if op == "linked": return None if (lo := r.wrap(val, f"{co._ptr}/linked", "invalid_criterion")) is None or (sp := _parse_link_spec(lo, params, ots, lks, vts, hidden, r)) is None else CritExpr(op, from_ref=sp[0], link_id=sp[1].id, dir=sp[2], where=sp[3])
    if not isinstance(val, list) or len(val) != 2: r.err("invalid_criterion", f"{co._ptr}/{op}"); return None
    lhs, rhs = _parse_val(val[0], params, ots, lks, vts, hidden, locks, r, f"{co._ptr}/{op}/0"), _parse_val(val[1], params, ots, lks, vts, hidden, locks, r, f"{co._ptr}/{op}/1")
    if lhs is None or rhs is None: return None
    lb, rb = _base_of(lhs.val_type, vts), _base_of(rhs.val_type, vts)
    if (op in ("lt", "le", "gt", "ge") and (lb != "integer" or rb != "integer")) or lb != rb: r.err("invalid_type", f"{co._ptr}/{op}"); return None
    if lhs.kind == "lit" and rhs.val_type.kind == "value_type": _check_lit(lhs.lit, rhs.val_type, vts, r, f"{co._ptr}/{op}/0")
    if rhs.kind == "lit" and lhs.val_type.kind == "value_type": _check_lit(rhs.lit, lhs.val_type, vts, r, f"{co._ptr}/{op}/1")
    return CritExpr(op, lhs=lhs, rhs=rhs)

def _parse_set(so: _Obj, ot: ObjectType, params: dict, vts: dict, r: _Reader, non_empty: bool):
    if non_empty and not so._d: r.err("invalid_rule", so._ptr)
    sets_l, seen_s = [], set()
    for pr_id, raw in so.map_items():
        ptr = f"{so._ptr}/{pr_id}"
        if pr_id == ot.pk_id: r.err("pk_mutation", ptr); continue
        if (pr := ot.properties.get(pr_id)) is None: r.err("invalid_property", ptr); continue
        seen_s.add(pr_id)
        if raw is None: (r.err("optional_param_for_required_prop", ptr) if pr.required else sets_l.append((pr_id, RuleVal(lit=None))))
        elif isinstance(raw, str) and raw.startswith("$"):
            if (ps := params.get(raw[1:])) is None: r.err("invalid_rule", f"{ptr}: unknown {raw}"); continue
            if pr.required and not ps.required: r.err("optional_param_for_required_prop", ptr)
            if pr.is_person_id and not ps.is_person_id: r.err("not_built", f"{ptr}: person prop fed by non-person")
            if pr.type.kind in ("ref", "value_type") and ps.type != pr.type: r.err("not_built", f"{ptr}: type mismatch")
            elif _base_of(ps.type, vts) != _base_of(pr.type, vts): r.err("invalid_type", f"{ptr}: base mismatch")
            sets_l.append((pr_id, RuleVal(param=ps.name)))
        elif pr.is_person_id: r.err("not_built", f"{ptr}: person prop fed by literal")
        else:
            _check_lit(raw, pr.type, vts, r, ptr)
            if pr.max_bytes is not None and isinstance(raw, str) and len(raw.encode("utf-8")) > pr.max_bytes: r.err("invalid_type", ptr)
            sets_l.append((pr_id, RuleVal(lit=raw)))
    return tuple(sets_l), seen_s

def parse_model(raw: dict, previous_model: dict | None = None, retired_ids: set[str] | None = None, allow_revive_hidden: bool = False, replay: dict | None = None) -> Model:
    """Parse, resolve & validate S1 model through one closed-shape consuming reader."""
    if not isinstance(raw, dict): raise ModelValidationError([("invalid_model", "not dict")])
    r = _Reader(); _scan_banned(raw, r); root = r.wrap(raw, ""); assert root is not None
    if root.req("format") != "studio-model/v1": r.err("invalid_format", "/format")
    org, ver, roles_raw, roles_l = root.req("org_domain"), root.req("version"), root.req("roles"), []
    if not isinstance(org, str) or not ID_RE.match(org): r.err("invalid_id", "/org_domain")
    if not _is_int(ver) or ver < 1: r.err("invalid_model", "/version")
    if not isinstance(roles_raw, list) or not roles_raw: r.err("invalid_model", "/roles")
    else: [roles_l.append(rl) if isinstance(rl, str) and ID_RE.match(rl) and rl not in roles_l else r.err("invalid_id", f"/roles/{i}") for i, rl in enumerate(roles_raw)]
    roles, vts = set(roles_l), {}
    if (vts_o := root.req_obj("value_types")) is not None:  # L12
        for vt_id, vt_raw in vts_o.map_items():
            if not ID_RE.match(vt_id): r.err("invalid_id", f"/value_types/{vt_id}")
            if (vo := r.wrap(vt_raw, f"/value_types/{vt_id}")) is None: continue
            base = vo.req("base")
            if base == "integer":
                if vo.has("enum"): vo.opt("enum"); r.err("not_built", f"{vo._ptr}/enum")
                mn, mx = (vo.req("min") if vo.has("min") else None), (vo.req("max") if vo.has("max") else None)
                if (vo.has("min") and not _is_int(mn)) or (vo.has("max") and not _is_int(mx)) or (_is_int(mn) and _is_int(mx) and mn > mx): r.err("invalid_type", vo._ptr)
                vts[vt_id] = ValueType(vt_id, "integer", mn if _is_int(mn) else None, mx if _is_int(mx) else None, ())
            elif base == "string":
                [(vo.opt(bk), r.err("not_built", f"{vo._ptr}/{bk}")) for bk in ("min", "max") if vo.has(bk)]
                en = vo.req("enum")
                if not isinstance(en, list) or not en or len(set(en)) != len(en) or any(not isinstance(x, str) or not x or "\x00" in x for x in en): r.err("invalid_type", f"{vo._ptr}/enum"); en = []
                vts[vt_id] = ValueType(vt_id, "string", None, None, tuple(en))
            else: r.err("invalid_type", f"{vo._ptr}/base")
    ots_o = root.req_obj("object_types"); ot_objs = {k: oo for k, v in (ots_o.map_items() if ots_o else ()) if (oo := r.wrap(v, f"/object_types/{k}")) is not None}
    ot_ids, all_ids, seen_ot, ot_drafts = set(ot_objs), set(), set(), {}
    for ot_id, oo in ot_objs.items():  # L5, L7-L9, [ours]
        if not ID_RE.match(ot_id) or ot_id in all_ids or ot_id in RESERVED_IDS: r.err("invalid_id", oo._ptr)
        all_ids.add(ot_id); api, dn, pdn, st = _check_name(ot_id, oo.req("api_name"), PASCAL_RE, seen_ot, set(), r, f"{oo._ptr}/api_name"), oo.req_str("display_name"), oo.req_str("plural_display_name"), oo.status()
        pko = oo.req_obj("primary_key"); pk_id, pk_t = (pko.req("id"), pko.req("type")) if pko else ("", "")
        if not isinstance(pk_id, str) or not ID_RE.match(pk_id): r.err("invalid_id", f"{oo._ptr}/primary_key/id"); pk_id = ""
        if pk_t in PROHIBITED_PK: r.err("prohibited_pk_type", f"{oo._ptr}/primary_key/type: {pk_t}")
        elif pk_t != "uuid": r.err("invalid_type", f"{oo._ptr}/primary_key/type")
        ao, is_p_ot, props, seen_p = oo.req_bool("append_only"), oo.opt("is_person", False), {}, set()
        if not isinstance(is_p_ot, bool): r.err("invalid_model", f"{oo._ptr}/is_person"); is_p_ot = False
        if (po_map := oo.req_obj("properties")) is not None:
            for pr_id, pr_raw in po_map.map_items():
                if (pro := r.wrap(pr_raw, f"{po_map._ptr}/{pr_id}")) is None: continue
                if not ID_RE.match(pr_id) or pr_id == pk_id: r.err("invalid_id", pro._ptr)
                papi, pst = _check_name(pr_id, pro.req("api_name"), CAMEL_RE, seen_p, {"oid"}, r, f"{pro._ptr}/api_name"), pro.status()
                pt, req, mb, ipi = _parse_typed_attrs(pro, vts, ot_ids, r); oe = pro.req("on_erase") if pro.has("on_erase") else None
                if pro.has("on_erase") and not isinstance(oe, str): r.err("missing_on_erase", f"{pro._ptr}/on_erase")
                if pt is not None: props[pr_id] = Prop(pr_id, papi, pt, req, pst, mb, ipi, oe if isinstance(oe, str) else None)
        title_p = oo.req("title")
        if not props or not isinstance(title_p, str) or title_p not in props or not props[title_p].required or _base_of(props[title_p].type, vts) != "string": r.err("invalid_model", f"{oo._ptr}/title"); title_p = ""
        uq_raw, uqs = oo.req("unique"), []
        if not isinstance(uq_raw, list): r.err("invalid_unique", f"{oo._ptr}/unique")
        else: [uqs.append(tuple(uc)) if isinstance(uc, list) and uc and len(set(uc)) == len(uc) and all(isinstance(c, str) and c in props for c in uc) else r.err("invalid_unique", f"{oo._ptr}/unique/{ui}") for ui, uc in enumerate(uq_raw)]
        ot_drafts[ot_id] = (ObjectType(ot_id, api, dn, pdn, st, pk_id, "uuid", title_p, tuple(uqs), ao, is_p_ot, props, Policy(()), {}), oo.req_obj("object_policy", "missing_object_policy"), oo.req_obj("property_policies"))
    ots_pre, hidden, pps_map = {k: v[0] for k, v in ot_drafts.items()}, {}, {}
    for ot_id, (ot, _, pp_o) in ot_drafts.items():  # Refusals 3 & 6 ([ours]): parse property_policies BEFORE links & object_policies
        for pr in ot.properties.values():
            is_p = pr.is_person_id or (pr.type.kind == "ref" and pr.type.target in ots_pre and ots_pre[pr.type.target].is_person)
            if is_p and pr.on_erase not in ON_ERASE: r.err("missing_on_erase", f"/object_types/{ot.id}/properties/{pr.id}")
            elif is_p and pr.on_erase == "detach" and pr.required: r.err("detach_on_required", f"/object_types/{ot.id}/properties/{pr.id}")
            elif not is_p and pr.on_erase is not None: r.err("invalid_model", f"/object_types/{ot.id}/properties/{pr.id}/on_erase")
        pps, cov = {}, set()
        if pp_o is not None:
            for pp_id, pp_raw in pp_o.map_items():
                if (po := r.wrap(pp_raw, f"{pp_o._ptr}/{pp_id}")) is None: continue
                if not ID_RE.match(pp_id): r.err("invalid_id", po._ptr)
                pl, cp = po.req("properties"), []
                if not isinstance(pl, list) or not pl: r.err("invalid_policy", f"{po._ptr}/properties"); pl = []
                for p in pl:
                    if p == ot.pk_id: r.err("property_policy_pk", f"{po._ptr}/properties")
                    elif not isinstance(p, str) or p not in ot.properties: r.err("invalid_policy", f"{po._ptr}/properties:{p}")
                    elif p in cov: r.err("property_policy_overlap", f"{po._ptr}/properties:{p}")
                    elif p == ot.title_prop or ot.properties[p].is_person_id or (ot.properties[p].type.kind == "ref" and ots_pre[ot.properties[p].type.target].is_person): r.err("not_built", f"{po._ptr}/properties: hidden title/person")
                    else: cov.add(p); cp.append(p)
                pps[pp_id] = PropPolicy(pp_id, tuple(cp), _parse_policy(po.req_obj("policy", "invalid_policy"), None, roles, ots_pre, {}, vts, {}, r, f"{po._ptr}/policy"))
        if any(c in cov for uc in ot.unique for c in uc): r.err("not_built", f"/object_types/{ot_id}/unique: hidden prop")
        hidden[ot_id], pps_map[ot_id] = cov, pps
    lks = {}  # L13
    if (lks_o := root.req_obj("link_types")) is not None:
        for lk_id, lk_raw in lks_o.map_items():
            if (lo := r.wrap(lk_raw, f"/link_types/{lk_id}")) is None: continue
            if not ID_RE.match(lk_id) or lk_id in all_ids: r.err("invalid_id", lo._ptr)
            all_ids.add(lk_id); lst, fr, via, to, card = lo.status(), lo.req("from"), lo.req("via"), lo.req("to"), lo.req("cardinality")
            if card in ("one_to_one", "many_to_many"): r.err("not_built", f"{lo._ptr}/cardinality: {card}")
            elif card != "many_to_one": r.err("invalid_link", f"{lo._ptr}/cardinality")
            no = lo.req_obj("names"); fn, rn = (no.req("forward"), no.req("reverse")) if no else ("", "")
            [r.err("invalid_api_name", f"{lo._ptr}/names/{side}") for nm, side in ((fn, "forward"), (rn, "reverse")) if not isinstance(nm, str) or not LINK_RE.match(nm) or nm.lower() in RESERVED_API]
            if fr not in ots_pre or to not in ots_pre or via not in ots_pre[fr].properties or ots_pre[fr].properties[via].type != TypeRef("ref", to): r.err("invalid_link", lo._ptr)
            elif via in hidden[fr]: r.err("not_built", f"{lo._ptr}/via: hidden")
            else: lks[lk_id] = LinkType(lk_id, fr, via, to, "many_to_one", fn if isinstance(fn, str) else "", rn if isinstance(rn, str) else "", lst)
    ots = {ot_id: ot._replace(object_policy=_parse_policy(op_o, ot, roles, ots_pre, lks, vts, hidden, r, f"/object_types/{ot_id}/object_policy"), property_policies=pps_map[ot_id]) for ot_id, (ot, op_o, _) in ot_drafts.items()}
    acs, seen_ac = {}, set()  # K3, K4, [ours] Refusals 4, 5, 7, 9, 10
    if (acs_o := root.req_obj("action_types")) is not None:
        for ac_id, ac_raw in acs_o.map_items():
            if (ao := r.wrap(ac_raw, f"/action_types/{ac_id}")) is None: continue
            if not ID_RE.match(ac_id) or ac_id in all_ids: r.err("invalid_id", ao._ptr)
            all_ids.add(ac_id); aapi, ast, params = _check_name(ac_id, ao.req("api_name"), CAMEL_RE, seen_ac, set(), r, f"{ao._ptr}/api_name"), ao.status(), {}
            if (pmo := ao.req_obj("parameters")) is not None:
                for pn, ps_raw in pmo.map_items():
                    if not CAMEL_RE.match(pn): r.err("invalid_id", f"{pmo._ptr}/{pn}")
                    if (pso := r.wrap(ps_raw, f"{pmo._ptr}/{pn}")) is not None and (t := _parse_typed_attrs(pso, vts, ot_ids, r))[0] is not None: params[pn] = Param(pn, *t)
            locks_raw, lock_paths, lock_strs = ao.req("locks"), [], set()
            if not isinstance(locks_raw, list): r.err("invalid_model", f"{ao._ptr}/locks")
            else:
                for li, lk_s in enumerate(locks_raw):
                    if (rp := _resolve_ref(lk_s, params, ots, hidden, r, f"{ao._ptr}/locks/{li}", False)) is not None:
                        if rp.leaf_type.kind != "ref" or lk_s in lock_strs: r.err("invalid_model", f"{ao._ptr}/locks/{li}")
                        elif not params[rp.param].required: r.err("optional_param_for_required_prop", f"{ao._ptr}/locks/{li}")
                        else: lock_paths.append(rp); lock_strs.add(lk_s)
            crits_raw, crits, seen_c = ao.req("submission_criteria"), [], set()
            if not isinstance(crits_raw, list): r.err("invalid_criterion", f"{ao._ptr}/submission_criteria")
            else:
                for ci, c_raw in enumerate(crits_raw):
                    if (co := r.wrap(c_raw, f"{ao._ptr}/submission_criteria/{ci}", "invalid_criterion")) is None: continue
                    code, view = co.req("code", "invalid_criterion"), co.req("view", "missing_criterion_view")
                    if not isinstance(code, str) or not ID_RE.match(code) or code in seen_c: r.err("invalid_criterion", f"{co._ptr}/code"); code = ""
                    else: seen_c.add(code)
                    if view not in ("as_caller", "as_system"): r.err("missing_criterion_view", f"{co._ptr}/view"); view = "as_caller"
                    if (expr := _parse_crit(co, roles, params, ots, lks, vts, hidden, lock_strs, r)) is not None: crits.append(Criterion(code, view, expr))
            rules_raw, rules = ao.req("rules"), []
            if not isinstance(rules_raw, list) or not rules_raw: r.err("invalid_rule", f"{ao._ptr}/rules")
            else:
                created, deleted, fut_c = set(), set(), {x.get("as") or x.get("target") for x in rules_raw if isinstance(x, dict) and "create_object" in x and (x.get("as") or x.get("target"))}
                for ri, r_raw in enumerate(rules_raw):
                    if (ro := r.wrap(r_raw, f"{ao._ptr}/rules/{ri}", "invalid_rule")) is None: continue
                    kinds = [k for k in ("create_object", "modify_object", "delete_object") if ro.has(k)]
                    if len(kinds) != 1 or not isinstance(ot_id := ro.req(kinds[0]), str) or ot_id not in ots: r.err("invalid_rule", ro._ptr); continue
                    rk, ot = kinds[0], ots[ot_id]
                    if rk == "create_object":
                        al = ro.req("as") if ro.has("as") else None
                        if ro.has("as"): (r.err("invalid_rule", f"{ro._ptr}/as") if not isinstance(al, str) or not al.startswith("$") else (r.err("invalid_rule_order", f"{ro._ptr}/as") if al in created or al in deleted else created.add(al)))
                        sets_t, seen_s = _parse_set(so, ot, params, vts, r, False) if (so := ro.req_obj("set", "invalid_rule")) else ((), set())
                        [r.err("optional_param_for_required_prop", f"{ro._ptr}/set/{pid}") for pid, pr in ot.properties.items() if pr.required and pid not in seen_s]
                        rules.append(Rule(rk, ot_id, None, al if isinstance(al, str) else None, sets_t))
                    else:
                        tgt, tp = ro.req("target", "invalid_rule"), None
                        if tgt in deleted or (tgt in fut_c and tgt not in created): r.err("invalid_rule_order", f"{ro._ptr}/target")
                        if rk == "delete_object" and isinstance(tgt, str): deleted.add(tgt)
                        if ot.append_only: r.err("append_only_mutation", f"{ro._ptr}: {ot_id}")
                        if isinstance(tgt, str) and tgt.startswith("$") and tgt[1:] in params:
                            ps = params[tgt[1:]]
                            if ps.type != TypeRef("ref", ot_id): r.err("not_built", f"{ro._ptr}/target: target of another type")
                            elif not ps.required: r.err("optional_param_for_required_prop", f"{ro._ptr}/target")
                            else: tp = ps.name
                        elif tgt in created or tgt not in fut_c: r.err("not_built", f"{ro._ptr}/target: bad/alias target")
                        sets_t = _parse_set(so, ot, params, vts, r, True)[0] if (rk == "modify_object" and (so := ro.req_obj("set", "invalid_rule"))) else ()
                        rules.append(Rule(rk, ot_id, tp, None, sets_t))
                if {"create_object", "modify_object"} <= {x.kind for x in rules}: r.err("not_built", f"{ao._ptr}/rules: create+modify")
                pol_deps = {p for x in rules if x.kind == "modify_object" for p in _policy_reads(ots[x.ot_id])}
                [r.err("not_built", f"{ao._ptr}/rules: handover/hidden") for x in rules if (x.kind == "modify_object" and any((x.ot_id, pid) in pol_deps or pid in hidden[x.ot_id] for pid, _ in x.sets)) or (x.kind == "delete_object" and any(x.ot_id == d[0] for d in pol_deps))]
                if {rv.param for x in rules for pid, rv in x.sets if rv.param and pid in hidden[x.ot_id]} & {rv.param for x in rules for pid, rv in x.sets if rv.param and pid not in hidden[x.ot_id]}: r.err("not_built", f"{ao._ptr}/rules: mixed hidden/visible param")
            acs[ac_id] = ActionType(ac_id, aapi, ast, tuple(lock_paths), params, tuple(crits), tuple(rules))

    grants, seen_gr, gr_raw = [], set(), root.req("grants")  # Refusal 4 ([ours]: every granted action requires an as_caller actor tie)
    if not isinstance(gr_raw, list) or not gr_raw: r.err("invalid_grant", "/grants")
    else:
        for gi, g_raw in enumerate(gr_raw):
            if (go := r.wrap(g_raw, f"/grants/{gi}", "invalid_grant")) is None: continue
            rl = go.req("role", "invalid_grant")
            if not isinstance(rl, str) or rl not in roles or rl in seen_gr: r.err("invalid_grant", f"{go._ptr}/role"); continue
            seen_gr.add(rl); md, alr, rd, act = go.req_bool("metadata", "invalid_grant"), go.req_bool("action_log_read", "invalid_grant"), go.req("read", "invalid_grant"), go.req("actions", "invalid_grant")
            if not isinstance(rd, list) or len(set(rd)) != len(rd) or any(not isinstance(x, str) or x not in ots for x in rd): r.err("invalid_grant", f"{go._ptr}/read"); continue
            if not isinstance(act, list) or len(set(act)) != len(act) or any(not isinstance(x, str) or x not in acs for x in act): r.err("invalid_grant", f"{go._ptr}/actions"); continue
            [r.err("unscoped_non_staff_action", f"{rl}:{ac_id}") for ac_id in act if not any(c.view == "as_caller" and expr_has_actor(c.expr) for c in acs[ac_id].submission_criteria)]
            grants.append(Grant(rl, md, tuple(rd), tuple(act), alr))

    migs, cur_res = root.req("migrations"), _all_res(raw)
    if not isinstance(migs, list): r.err("invalid_model", "/migrations")
    else: [(r.err("active_drop_or_rename", f"/migrations/{mi}") if isinstance(mig, dict) and mig.get("op") in ("drop", "rename") and cur_res.get(mig.get("target"), ("", ""))[0] == "active" else None, r.err("not_built", f"/migrations/{mi}: migrations not built")) for mi, mig in enumerate(migs)]
    r.finish()  # Fail on ANY unconsumed key anywhere in the model with its JSON pointer
    old = _all_res(previous_model) if previous_model else {}  # Refusal 8: L5 + [ours] Finding 7
    [r.err("active_drop_or_rename", rid) for rid, (st, api) in old.items() if st == "active" and (rid not in cur_res or cur_res[rid][1] != api)]
    [r.err("retired_id_reused", rid) for rid in (retired_ids or set()) if rid in cur_res and not (allow_revive_hidden and old.get(rid, ("", ""))[0] == "hidden")]
    if replay is not None: _check_replay_cov(raw, replay, r.errs)
    if r.errs: raise ModelValidationError(r.errs)
    return Model(org, ver, tuple(roles_l), vts, ots, lks, acs, tuple(grants), json.dumps(raw, sort_keys=True))
validate_model = parse_model
def _all_res(m: dict) -> dict[str, tuple[str, str]]:
    out = {rid: (o.get("status", ""), o.get("api_name", "")) for k in ("object_types", "action_types") for rid, o in m.get(k, {}).items() if isinstance(o, dict)}
    out.update({pid: (p.get("status", ""), p.get("api_name", "")) for ot in m.get("object_types", {}).values() if isinstance(ot, dict) for pid, p in ot.get("properties", {}).items() if isinstance(p, dict)})
    out.update({lid: (lk.get("status", ""), f"{lk.get('names', {}).get('forward','')}/{lk.get('names', {}).get('reverse','')}") for lid, lk in m.get("link_types", {}).items() if isinstance(lk, dict)})
    return out
def _check_replay_cov(model: dict, replay: dict, errs: list[tuple[str, str]]):  # Refusal 12: DECIDED.md cond (b)
    actors, sr, st, sa, sm = replay.get("seed", {}).get("actors", {}), set(), set(), set(), set()
    for case in replay.get("cases", []):
        for s in case.get("steps", []):
            for c in (s.get("calls", [s]) if s.get("op") == "parallel" else [s]):
                if isinstance(c.get("caller"), str) and c["caller"] in actors: sr.update(actors[c["caller"]].get("roles", []))
                if c.get("op") == "read": st.add(c.get("type")); [sm.update((c.get("type"), k) for k, v in row.items() if v is None) for row in c.get("expect", {}).get("rows", [])]
                elif c.get("op") == "action" or (s.get("op") == "parallel" and "name" in c): sa.add(c.get("name"))
                elif c.get("op") == "direct_write": st.add(c.get("type"))
    errs += [("replay_coverage_gap", f"role {rl}") for rl in model.get("roles", []) if rl not in sr] + [("replay_coverage_gap", f"action {ac['api_name']}") for ac in model.get("action_types", {}).values() if ac["api_name"] not in sa]
    for ot in model.get("object_types", {}).values():
        if ot["api_name"] not in st: errs.append(("replay_coverage_gap", f"type {ot['api_name']}"))
        errs += [("replay_coverage_gap", f"pp {pid}") for pid, pp in ot.get("property_policies", {}).items() if not any((ot["api_name"], ot["properties"][p]["api_name"]) in sm for p in pp["properties"])]
def validate_replay_coverage(model: dict, replay: dict):
    errs: list[tuple[str, str]] = []; _check_replay_cov(model, replay, errs)
    if errs: raise ModelValidationError(errs)
