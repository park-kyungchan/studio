import copy, json, unittest
from pathlib import Path
from studio.model.compile_pg import compile_pg
from studio.model.validate import NOT_BUILT, ModelValidationError, validate_model

ROOT = Path(__file__).resolve().parent.parent
BASE = json.loads((ROOT / "examples" / "civic_club.v1.json").read_text(encoding="utf-8"))

class StudioS1CompilerTests(unittest.TestCase):
    def _refuse(self, model: dict, expected_code: str, **kw):
        with self.assertRaises(ModelValidationError) as ctx:
            validate_model(model, **kw)
        self.assertIn(expected_code, ctx.exception.codes, f"got {ctx.exception.errors}")
        if not kw:
            with self.assertRaises(ModelValidationError):
                compile_pg(model)

    def test_valid_example_compiles(self):
        validate_model(BASE)
        sql = compile_pg(BASE)
        self.assertIn("CREATE TABLE ont_data.ot_session", sql)
        self.assertIn("FORCE ROW LEVEL SECURITY", sql)
        self.assertIn("SET search_path = pg_catalog, ont_auth, pg_temp", sql)

    def test_refusal_01_raw_sql(self):
        m = copy.deepcopy(BASE)
        m["object_types"]["ot_session"]["object_policy"]["any"][0]["raw_sql"] = "1=1"
        self._refuse(m, "raw_sql")

    def test_refusal_02_missing_policy_and_negated_membership(self):
        m1 = copy.deepcopy(BASE)
        del m1["object_types"]["ot_session"]["object_policy"]
        self._refuse(m1, "missing_object_policy")
        m2 = copy.deepcopy(BASE)
        m2["object_types"]["ot_session"]["object_policy"] = {"any": [{"not": {"role": "member"}}]}
        self._refuse(m2, "negated_membership")
        m3 = copy.deepcopy(BASE)
        m3["action_types"]["ac_cancel"]["submission_criteria"].append(
            {"code": "no_member", "view": "as_caller", "none": [{"actor_role": "member"}]}
        )
        self._refuse(m3, "negated_membership")

    def test_refusal_03_property_policy_pk_and_overlap(self):
        m1 = copy.deepcopy(BASE)
        m1["object_types"]["ot_session"]["property_policies"]["pp_pk"] = {"properties": ["pr_se_oid"], "policy": {"any": [{"role": "staff"}]}}
        self._refuse(m1, "property_policy_pk")
        m2 = copy.deepcopy(BASE)
        m2["object_types"]["ot_session"]["property_policies"]["pp_dup"] = {"properties": ["pr_se_note"], "policy": {"any": [{"role": "staff"}]}}
        self._refuse(m2, "property_policy_overlap")

    def test_refusal_04_missing_view_and_unscoped_non_staff(self):
        m1 = copy.deepcopy(BASE)
        del m1["action_types"]["ac_cancel"]["submission_criteria"][0]["view"]
        self._refuse(m1, "missing_criterion_view")
        m2 = copy.deepcopy(BASE)
        m2["action_types"]["ac_cancel"]["submission_criteria"] = [
            {"code": "not_active", "view": "as_caller", "all": [{"eq": ["$enrolment.pr_en_status", "active"]}]}
        ]
        self._refuse(m2, "unscoped_non_staff_action")

    def test_refusal_05_append_only_mutation(self):
        m = copy.deepcopy(BASE)
        m["object_types"]["ot_session"]["append_only"] = True
        self._refuse(m, "append_only_mutation")
        m2 = copy.deepcopy(BASE)
        m2["object_types"]["ot_enrolment"]["append_only"] = True
        self._refuse(m2, "append_only_mutation")

    def test_refusal_06_on_erase_and_detach_required(self):
        m1 = copy.deepcopy(BASE)
        del m1["object_types"]["ot_enrolment"]["properties"]["pr_en_att"]["on_erase"]
        self._refuse(m1, "missing_on_erase")
        m2 = copy.deepcopy(BASE)
        m2["object_types"]["ot_enrolment"]["properties"]["pr_en_att"]["on_erase"] = "detach"
        self._refuse(m2, "detach_on_required")

    def test_refusal_07_ids_names_prohibited_pk_and_pk_mutation(self):
        m1 = copy.deepcopy(BASE); m1["object_types"]["ot_session"]["api_name"] = "Ontology"
        self._refuse(m1, "reserved_api_name")
        m2 = copy.deepcopy(BASE); m2["object_types"]["ot_enrolment"]["api_name"] = "Session"
        self._refuse(m2, "duplicate_api_name")
        for bad_pk in ("float", "double", "array", "struct"):
            m3 = copy.deepcopy(BASE); m3["object_types"]["ot_session"]["primary_key"]["type"] = bad_pk
            self._refuse(m3, "prohibited_pk_type")
        m4 = copy.deepcopy(BASE); m4["action_types"]["ac_change_cap"]["rules"][0]["set"]["pr_se_oid"] = "$session"
        self._refuse(m4, "pk_mutation")

    def test_refusal_08_active_drop_rename_and_retired_id(self):
        m1 = copy.deepcopy(BASE); m1["object_types"]["ot_session"]["api_name"] = "Workshop"
        self._refuse(m1, "active_drop_or_rename", previous_model=BASE)
        m2 = copy.deepcopy(BASE); del m2["object_types"]["ot_session"]["properties"]["pr_se_note"]
        del m2["object_types"]["ot_session"]["property_policies"]["pp_staff_only"]
        del m2["action_types"]["ac_create_session"]["rules"][0]["set"]["pr_se_note"]
        self._refuse(m2, "active_drop_or_rename", previous_model=BASE)
        self._refuse(BASE, "retired_id_reused", previous_model=BASE, retired_ids={"ot_session"})
        # Reviving a hidden id on rollback IS allowed
        prev_hid = copy.deepcopy(BASE); prev_hid["object_types"]["ot_session"]["properties"]["pr_se_note"]["status"] = "hidden"
        validate_model(BASE, previous_model=prev_hid, retired_ids={"pr_se_note"}, allow_revive_hidden=True)

    def test_refusal_09_rule_order_and_optional_to_required(self):
        m1 = copy.deepcopy(BASE)
        m1["action_types"]["ac_delete_enrol"]["rules"].append(
            {"modify_object": "ot_enrolment", "target": "$enrolment", "set": {"pr_en_status": "cancelled"}}
        )
        self._refuse(m1, "invalid_rule_order")
        m2 = copy.deepcopy(BASE)
        m2["action_types"]["ac_create_session"]["rules"] = [
            {"modify_object": "ot_session", "target": "$new_s", "set": {"pr_se_cap": "$capacity"}},
            {"create_object": "ot_session", "as": "$new_s", "set": {"pr_se_title": "$title", "pr_se_cap": "$capacity", "pr_se_host": "$hostActor"}},
        ]
        self._refuse(m2, "invalid_rule_order")
        m3 = copy.deepcopy(BASE)
        m3["action_types"]["ac_create_session"]["parameters"]["title"]["required"] = False
        self._refuse(m3, "optional_param_for_required_prop")

    def test_refusal_10_unlocked_count_linked(self):
        m = copy.deepcopy(BASE)
        m["action_types"]["ac_enrol"]["locks"] = []
        self._refuse(m, "unlocked_count_linked")

    def test_refusal_11_reserved_not_built_words(self):
        for word in sorted(NOT_BUILT):
            m = copy.deepcopy(BASE)
            m["action_types"]["ac_enrol"][word] = True
            self._refuse(m, "not_built")

    def test_refusal_12_replay_coverage_gap(self):
        incomplete = {"format": "studio-replay/v1", "seed": {"actors": {"s": {"pid": "10000000-0000-0000-0000-000000000001", "roles": ["staff"]}}, "objects": {}},
                      "cases": [{"id": "c1", "rules": [8], "why": "only staff", "steps": [{"caller": "s", "op": "read", "type": "Session", "expect": {"rows": []}}]}]}
        self._refuse(BASE, "replay_coverage_gap", replay=incomplete)
