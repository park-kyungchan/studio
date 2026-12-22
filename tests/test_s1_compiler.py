import copy, json, re, unittest
from pathlib import Path
from studio.model.compile_pg import compile_pg
from studio.model.replay import validate_replay
from studio.model.validate import NOT_BUILT, ModelValidationError, parse_model, validate_model

ROOT = Path(__file__).resolve().parent.parent
BASE = json.loads((ROOT / "examples" / "civic_club.v1.json").read_text(encoding="utf-8"))

# Second example: 3 object types, 2 links, 2-hop forward & reverse paths, non-admin property policy, no civic_club names
PROJECT_HUB = {
    "format": "studio-model/v1", "org_domain": "project_hub", "version": 1, "roles": ["director", "lead", "analyst"],
    "value_types": {"vt_slots": {"base": "integer", "min": 1, "max": 50}, "vt_assign_state": {"base": "string", "enum": ["open", "done"]}},
    "object_types": {
        "ot_workspace": {
            "api_name": "Workspace", "display_name": "Workspace", "plural_display_name": "Workspaces", "status": "active",
            "primary_key": {"id": "pr_ws_oid", "type": "uuid"}, "title": "pr_ws_name", "unique": [["pr_ws_name"]], "append_only": False,
            "properties": {
                "pr_ws_name": {"api_name": "name", "type": "string", "max_bytes": 80, "required": True, "status": "active"},
                "pr_ws_owner": {"api_name": "ownerActor", "type": "uuid", "is_person_id": True, "on_erase": "keep_without_person", "required": True, "status": "active"},
                "pr_ws_budget": {"api_name": "budgetNote", "type": "string", "max_bytes": 200, "required": False, "status": "active"},
            },
            "object_policy": {"any": [
                {"role": "director"}, {"role": "lead", "actor_match": "pr_ws_owner"},
                {"role": "analyst", "path": [{"link": "lk_tk_ws", "dir": "reverse"}, {"link": "lk_as_tk", "dir": "reverse", "where": {"eq": ["pr_as_state", "open"]}, "actor_match": "pr_as_person"}]},
            ]},
            "property_policies": {"pp_lead_budget": {"properties": ["pr_ws_budget"], "policy": {"any": [{"role": "director"}, {"role": "lead"}]}}},
        },
        "ot_task": {
            "api_name": "Task", "display_name": "Task", "plural_display_name": "Tasks", "status": "active",
            "primary_key": {"id": "pr_tk_oid", "type": "uuid"}, "title": "pr_tk_label", "unique": [["pr_tk_ws", "pr_tk_label"]], "append_only": False,
            "properties": {
                "pr_tk_ws": {"api_name": "workspace", "type": {"ref": "ot_workspace"}, "required": True, "status": "active"},
                "pr_tk_label": {"api_name": "label", "type": "string", "max_bytes": 80, "required": True, "status": "active"},
                "pr_tk_limit": {"api_name": "slotLimit", "type": {"value_type": "vt_slots"}, "required": True, "status": "active"},
            },
            "object_policy": {"any": [
                {"role": "director"},
                {"role": "lead", "path": [{"link": "lk_tk_ws", "dir": "forward", "actor_match": "pr_ws_owner"}]},
                {"role": "analyst", "path": [{"link": "lk_as_tk", "dir": "reverse", "where": {"eq": ["pr_as_state", "open"]}, "actor_match": "pr_as_person"}]},
            ]},
            "property_policies": {},
        },
        "ot_assignment": {
            "api_name": "Assignment", "display_name": "Assignment", "plural_display_name": "Assignments", "status": "active",
            "primary_key": {"id": "pr_as_oid", "type": "uuid"}, "title": "pr_as_state", "unique": [["pr_as_tk", "pr_as_person"]], "append_only": False,
            "properties": {
                "pr_as_tk": {"api_name": "task", "type": {"ref": "ot_task"}, "required": True, "status": "active"},
                "pr_as_person": {"api_name": "assigneeActor", "type": "uuid", "is_person_id": True, "on_erase": "delete", "required": True, "status": "active"},
                "pr_as_state": {"api_name": "state", "type": {"value_type": "vt_assign_state"}, "required": True, "status": "active"},
            },
            "object_policy": {"any": [
                {"role": "director"}, {"role": "analyst", "actor_match": "pr_as_person"},
                {"role": "lead", "path": [{"link": "lk_as_tk", "dir": "forward"}, {"link": "lk_tk_ws", "dir": "forward", "actor_match": "pr_ws_owner"}]},
            ]},
            "property_policies": {},
        },
    },
    "link_types": {
        "lk_tk_ws": {"from": "ot_task", "via": "pr_tk_ws", "to": "ot_workspace", "cardinality": "many_to_one", "names": {"forward": "workspace", "reverse": "tasks"}, "status": "active"},
        "lk_as_tk": {"from": "ot_assignment", "via": "pr_as_tk", "to": "ot_task", "cardinality": "many_to_one", "names": {"forward": "task", "reverse": "assignments"}, "status": "active"},
    },
    "action_types": {
        "ac_new_ws": {
            "api_name": "createWorkspace", "status": "active", "locks": [],
            "parameters": {"name": {"type": "string", "max_bytes": 80, "required": True}, "ownerActor": {"type": "uuid", "is_person_id": True, "required": True}, "budgetNote": {"type": "string", "max_bytes": 200, "required": False}},
            "submission_criteria": [{"code": "director_only", "view": "as_caller", "all": [{"actor_role": "director"}]}],
            "rules": [{"create_object": "ot_workspace", "set": {"pr_ws_name": "$name", "pr_ws_owner": "$ownerActor", "pr_ws_budget": "$budgetNote"}}],
        },
        "ac_new_task": {
            "api_name": "createTask", "status": "active", "locks": ["$workspace"],
            "parameters": {"workspace": {"type": {"ref": "ot_workspace"}, "required": True}, "label": {"type": "string", "max_bytes": 80, "required": True}, "slotLimit": {"type": {"value_type": "vt_slots"}, "required": True}},
            "submission_criteria": [{"code": "not_owner_or_director", "view": "as_caller", "any": [{"actor_role": "director"}, {"all": [{"actor_role": "lead"}, {"actor_match": "$workspace.pr_ws_owner"}]}]}],
            "rules": [{"create_object": "ot_task", "set": {"pr_tk_ws": "$workspace", "pr_tk_label": "$label", "pr_tk_limit": "$slotLimit"}}],
        },
        "ac_assign": {
            "api_name": "assignAnalyst", "status": "active", "locks": ["$task"],
            "parameters": {"task": {"type": {"ref": "ot_task"}, "required": True}, "assigneeActor": {"type": "uuid", "is_person_id": True, "required": True}},
            "submission_criteria": [
                {"code": "not_lead_or_director", "view": "as_caller", "any": [{"actor_role": "director"}, {"all": [{"actor_role": "lead"}, {"actor_match": "$task.pr_tk_ws.pr_ws_owner"}]}]},
                {"code": "dup_assign", "view": "as_system", "none": [{"linked": {"from": "$task", "link": "lk_as_tk", "dir": "reverse", "where": {"eq": ["pr_as_person", "$assigneeActor"]}}}]},
                {"code": "task_full", "view": "as_system", "all": [{"lt": [{"count_linked": {"from": "$task", "link": "lk_as_tk", "dir": "reverse", "where": {"eq": ["pr_as_state", "open"]}}}, "$task.pr_tk_limit"]}]},
            ],
            "rules": [{"create_object": "ot_assignment", "set": {"pr_as_tk": "$task", "pr_as_person": "$assigneeActor", "pr_as_state": "open"}}],
        },
        "ac_close_assign": {
            "api_name": "closeAssignment", "status": "active", "locks": ["$assignment.pr_as_tk"],
            "parameters": {"assignment": {"type": {"ref": "ot_assignment"}, "required": True}},
            "submission_criteria": [
                {"code": "not_allowed_close", "view": "as_caller", "any": [{"actor_role": "director"}, {"all": [{"actor_role": "analyst"}, {"actor_match": "$assignment.pr_as_person"}]}, {"all": [{"actor_role": "lead"}, {"actor_match": "$assignment.pr_as_tk.pr_tk_ws.pr_ws_owner"}]}]},
                {"code": "not_open", "view": "as_caller", "all": [{"eq": ["$assignment.pr_as_state", "open"]}]},
            ],
            "rules": [{"modify_object": "ot_assignment", "target": "$assignment", "set": {"pr_as_state": "done"}}],
        },
    },
    "grants": [
        {"role": "director", "metadata": True, "read": ["ot_workspace", "ot_task", "ot_assignment"], "actions": ["ac_new_ws", "ac_new_task", "ac_assign", "ac_close_assign"], "action_log_read": True},
        {"role": "lead", "metadata": True, "read": ["ot_workspace", "ot_task", "ot_assignment"], "actions": ["ac_new_task", "ac_assign", "ac_close_assign"], "action_log_read": False},
        {"role": "analyst", "metadata": True, "read": ["ot_workspace", "ot_task", "ot_assignment"], "actions": ["ac_close_assign"], "action_log_read": False},
    ],
    "migrations": [],
}

def strip_stored_model(sql: str) -> str:
    return re.sub(r"(INSERT INTO ont_meta\.model_metadata VALUES \([^,]+, [^,]+, )'([^']|'')*'::jsonb\);", r"\1'<MODEL>'::jsonb);", sql)

def run_mutations(model: dict) -> tuple[int, int, int, list[str]]:
    base_sql = strip_stored_model(compile_pg(model))
    total = refused = changed = 0
    silent: list[str] = []
    def chk(lbl: str, mut: dict):
        nonlocal total, refused, changed
        total += 1
        try: s = strip_stored_model(compile_pg(mut))
        except ModelValidationError: refused += 1; return
        if s != base_sql: changed += 1
        else: silent.append(lbl)
    def alt(v):
        if isinstance(v, bool): return not v
        if isinstance(v, int): return v + 1
        return {"active": "hidden", "many_to_one": "one_to_one", "as_caller": "as_system", "as_system": "as_caller", "forward": "reverse", "reverse": "forward", "keep_without_person": "delete", "delete": "keep_without_person"}.get(v, v + "_x")
    def walk(node, path):
        if isinstance(node, dict):
            for k, v in list(node.items()):
                for mode in ("del", "typo"):
                    m = copy.deepcopy(model); cur = m
                    for p in path: cur = cur[p]
                    if mode == "del": del cur[k]
                    else: cur[k + "_typo"] = cur.pop(k)
                    chk(f"{mode}:{path}/{k}", m)
                if isinstance(v, (str, int, bool)) or v in ([], {}):
                    m = copy.deepcopy(model); cur = m
                    for p in path: cur = cur[p]
                    cur[k] = alt(v) if isinstance(v, (str, int, bool)) else (["bad"] if v == [] else {"bad": 1})
                    chk(f"chg:{path}/{k}", m)
                else: walk(v, path + [k])
        elif isinstance(node, list):
            for i, v in enumerate(node):
                m = copy.deepcopy(model); cur = m
                for p in path: cur = cur[p]
                del cur[i]; chk(f"del_item:{path}[{i}]", m)
                if isinstance(v, (str, int, bool)):
                    m = copy.deepcopy(model); cur = m
                    for p in path: cur = cur[p]
                    cur[i] = alt(v); chk(f"chg_item:{path}[{i}]", m)
                else: walk(v, path + [i])
    walk(model, [])
    return total, refused, changed, silent

class StudioS1CompilerTests(unittest.TestCase):
    def _refuse(self, model: dict, expected_code: str, **kw):
        with self.assertRaises(ModelValidationError) as ctx: validate_model(model, **kw)
        self.assertIn(expected_code, ctx.exception.codes, f"got {ctx.exception.errors}")
        if not kw:
            with self.assertRaises(ModelValidationError): compile_pg(model)
        return ctx.exception

    def test_valid_example_compiles(self):
        sql = compile_pg(validate_model(BASE))
        self.assertIn('CREATE TABLE ont_data."ot_session"', sql)
        self.assertIn("FORCE ROW LEVEL SECURITY", sql)
        self.assertIn("SET search_path = pg_catalog, ont_auth, pg_temp", sql)
        self.assertIn("transaction_isolation", sql)
        self.assertIn('COALESCE((EXISTS (SELECT 1 FROM ont_data."ot_enrolment"', sql)
        self.assertIn("), true)", sql)  # fail-closed none

    def test_refusals_01_to_12(self):
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"]["any"][0]["raw_sql"] = "1=1"; self._refuse(m, "raw_sql")
        m = copy.deepcopy(BASE); del m["object_types"]["ot_session"]["object_policy"]; self._refuse(m, "missing_object_policy")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"] = {"any": [{"not": {"role": "member"}}]}; self._refuse(m, "negated_membership")
        m = copy.deepcopy(BASE); m["action_types"]["ac_cancel"]["submission_criteria"].append({"code": "no_m", "view": "as_caller", "none": [{"actor_role": "member"}]}); self._refuse(m, "negated_membership")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["property_policies"]["pp_pk"] = {"properties": ["pr_se_oid"], "policy": {"any": [{"role": "staff"}]}}; self._refuse(m, "property_policy_pk")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["property_policies"]["pp_dup"] = {"properties": ["pr_se_note"], "policy": {"any": [{"role": "staff"}]}}; self._refuse(m, "property_policy_overlap")
        m = copy.deepcopy(BASE); del m["action_types"]["ac_cancel"]["submission_criteria"][0]["view"]; self._refuse(m, "missing_criterion_view")
        m = copy.deepcopy(BASE); m["action_types"]["ac_cancel"]["submission_criteria"] = [{"code": "na", "view": "as_caller", "all": [{"eq": ["$enrolment.pr_en_status", "active"]}]}]; self._refuse(m, "unscoped_non_staff_action")
        for ot_id in ("ot_session", "ot_enrolment"):
            m = copy.deepcopy(BASE); m["object_types"][ot_id]["append_only"] = True; self._refuse(m, "append_only_mutation")
        m = copy.deepcopy(BASE); del m["object_types"]["ot_enrolment"]["properties"]["pr_en_att"]["on_erase"]; self._refuse(m, "missing_on_erase")
        m = copy.deepcopy(BASE); m["object_types"]["ot_enrolment"]["properties"]["pr_en_att"]["on_erase"] = "detach"; self._refuse(m, "detach_on_required")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["api_name"] = "Ontology"; self._refuse(m, "reserved_api_name")
        m = copy.deepcopy(BASE); m["object_types"]["ot_enrolment"]["api_name"] = "Session"; self._refuse(m, "duplicate_api_name")
        for bad_pk in ("float", "double", "array", "struct"):
            m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["primary_key"]["type"] = bad_pk; self._refuse(m, "prohibited_pk_type")
        m = copy.deepcopy(BASE); m["action_types"]["ac_change_cap"]["rules"][0]["set"]["pr_se_oid"] = "$session"; self._refuse(m, "pk_mutation")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["api_name"] = "Workshop"; self._refuse(m, "active_drop_or_rename", previous_model=BASE)
        self._refuse(BASE, "retired_id_reused", previous_model=BASE, retired_ids={"ot_session"})
        prev_hid = copy.deepcopy(BASE); prev_hid["object_types"]["ot_session"]["properties"]["pr_se_note"]["status"] = "hidden"
        validate_model(BASE, previous_model=prev_hid, retired_ids={"pr_se_note"}, allow_revive_hidden=True)
        m = copy.deepcopy(BASE); m["action_types"]["ac_delete_enrol"]["rules"].append({"modify_object": "ot_enrolment", "target": "$enrolment", "set": {"pr_en_status": "cancelled"}}); self._refuse(m, "invalid_rule_order")
        m = copy.deepcopy(BASE); m["action_types"]["ac_create_session"]["rules"] = [{"modify_object": "ot_session", "target": "$new_s", "set": {"pr_se_cap": "$capacity"}}, {"create_object": "ot_session", "as": "$new_s", "set": {"pr_se_title": "$title", "pr_se_cap": "$capacity", "pr_se_host": "$hostActor"}}]; self._refuse(m, "invalid_rule_order")
        m = copy.deepcopy(BASE); m["action_types"]["ac_create_session"]["parameters"]["title"]["required"] = False; self._refuse(m, "optional_param_for_required_prop")
        m = copy.deepcopy(BASE); m["action_types"]["ac_enrol"]["locks"] = []; self._refuse(m, "unlocked_count_linked")
        for w in sorted(NOT_BUILT): m = copy.deepcopy(BASE); m["action_types"]["ac_enrol"][w] = True; self._refuse(m, "not_built")
        inc = {"format": "studio-replay/v1", "seed": {"actors": {"s": {"pid": "10000000-0000-0000-0000-000000000001", "roles": ["staff"]}}, "objects": {}}, "cases": [{"id": "c1", "rules": [8], "why": "x", "steps": [{"caller": "s", "op": "read", "type": "Session", "expect": {"rows": []}}]}]}
        self._refuse(BASE, "replay_coverage_gap", replay=inc)

    def test_review_findings_closed_shape_and_not_built(self):
        # 1. Multi-operator criterion nodes refused
        m = copy.deepcopy(BASE); m["action_types"]["ac_enrol"]["submission_criteria"][0]["any"][1] = {"actor_role": "member", "actor_match": "$session.pr_se_host"}; self._refuse(m, "invalid_criterion")
        m = copy.deepcopy(BASE); m["action_types"]["ac_delete_enrol"]["submission_criteria"][0]["all"] = [{"actor_role": "member"}]; self._refuse(m, "invalid_criterion")
        # 2. Unknown keys fail with pointer; path without actor_match, raw SQL in where/actor_match refused
        m = copy.deepcopy(BASE); st = m["object_types"]["ot_session"]["object_policy"]["any"][2]["path"][0]; st["actor_matches"] = st.pop("actor_match")
        exc = self._refuse(m, "unknown_key"); self.assertIn("/object_types/ot_session/object_policy/any/2/path/0/actor_matches", str(exc))
        self.assertIn("not_built", exc.codes)
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"]["any"][2]["path"][0]["where"]["eq"][0] = "pr_en_status IS NOT NULL OR h0.pr_en_status"; self._refuse(m, "invalid_property")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"]["any"][2]["path"][0]["actor_match"] = "pr_en_att IS NOT NULL OR h0.pr_en_att"; self._refuse(m, "invalid_policy")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"]["any"][2]["path"][0]["where"]["ne"] = ["pr_en_status", "cancelled"]; self._refuse(m, "invalid_criterion")
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"]["all"] = [{"role": "staff"}]; self._refuse(m, "unknown_key")
        # 3. Clause combining actor_match + path actually changes SQL (ANDs both)
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["object_policy"]["any"][2]["actor_match"] = "pr_se_host"
        self.assertNotEqual(strip_stored_model(compile_pg(m)), strip_stored_model(compile_pg(BASE)))
        # 4. Target of another type, non-ref param for ref prop, non-person feeding person prop -> not_built
        m = copy.deepcopy(BASE); m["action_types"]["ac_change_cap"]["parameters"]["enrolment"] = {"type": {"ref": "ot_enrolment"}, "required": True}; m["action_types"]["ac_change_cap"]["rules"][0]["target"] = "$enrolment"; self._refuse(m, "not_built")
        m = copy.deepcopy(BASE); m["action_types"]["ac_enrol"]["parameters"]["session"]["type"] = "uuid"; m["action_types"]["ac_enrol"]["locks"] = []; m["action_types"]["ac_enrol"]["submission_criteria"] = [{"code": "s", "view": "as_caller", "all": [{"actor_role": "staff"}]}]; self._refuse(m, "not_built")
        m = copy.deepcopy(BASE); del m["action_types"]["ac_create_session"]["parameters"]["hostActor"]["is_person_id"]; self._refuse(m, "not_built")
        # 5. hidden, one_to_one, unenforced constraints (multiple_of, pattern, min_bytes, integer enum) -> not_built
        m = copy.deepcopy(BASE); m["object_types"]["ot_session"]["properties"]["pr_se_note"]["status"] = "hidden"; self._refuse(m, "not_built")
        m = copy.deepcopy(BASE); m["action_types"]["ac_delete_enrol"]["status"] = "hidden"; self._refuse(m, "not_built")
        m = copy.deepcopy(BASE); m["link_types"]["lk_en_se"]["cardinality"] = "one_to_one"; self._refuse(m, "not_built")
        for k, v in (("multiple_of", 5), ("pattern", "^a"), ("min_bytes", 1)):
            m = copy.deepcopy(BASE); m["value_types"]["vt_pos_int"][k] = v; self._refuse(m, "not_built")
        m = copy.deepcopy(BASE); m["value_types"]["vt_pos_int"]["enum"] = [1, 2]; self._refuse(m, "not_built")

    def test_exhaustive_mutation_civic_club_and_project_hub(self):
        tot1, ref1, chg1, sil1 = run_mutations(BASE)
        self.assertEqual(sil1, [], f"silent mutations in civic_club: {sil1[:10]}")
        self.assertGreater(tot1, 500); self.assertGreater(ref1, 0); self.assertGreater(chg1, 0)
        tot2, ref2, chg2, sil2 = run_mutations(PROJECT_HUB)
        self.assertEqual(sil2, [], f"silent mutations in project_hub: {sil2[:10]}")
        self.assertGreater(tot2, 500); self.assertGreater(ref2, 0); self.assertGreater(chg2, 0)

    def test_runner_refuses_unknown_steps_keys_words(self):
        m = parse_model(BASE)
        v1 = json.loads((ROOT / "examples" / "replay.v1.json").read_text(encoding="utf-8"))
        validate_replay(v1, m)
        bad_variants = [
            lambda r: r["cases"][0].__setitem__("forbidd", ["x"]),
            lambda r: r["cases"][0]["steps"].append({"caller": "sam", "op": "bogus", "expect": {}}),
            lambda r: r["cases"][0]["steps"].append({"caller": "sam", "op": "read_log", "expect": {"count": 0, "actors": ["sam"]}}),
            lambda r: r["cases"][0]["steps"].append({"caller": "sam", "op": "read_refusals", "expect": {"count": 0, "codes": ["x"]}}),
            lambda r: r["cases"][0]["steps"].append({"caller": "sam", "op": "direct_write", "type": "Session", "kind": "delete", "expect": {"ok": True}}),
            lambda r: r["cases"][0]["steps"].append({"caller": "sam", "op": "action", "name": "cancelEnrolment", "params": {}, "expect": {"refused": "denied"}}),
        ]
        for mut in bad_variants:
            rc = copy.deepcopy(v1); mut(rc)
            with self.assertRaises(ValueError): validate_replay(rc, m)
