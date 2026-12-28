"""Contract tests for studio/contract (api.schema.json, check.py, academy.json)."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from typing import Any

from studio.contract.check import (
    SUPPORTED_KEYWORDS,
    check_schema,
    load_schema,
    validate,
    validate_with_schema,
)

ROOT = Path(__file__).resolve().parent.parent
ACADEMY_PATH = ROOT / "studio" / "contract" / "invented" / "academy.json"
README_PATH = ROOT / "studio" / "contract" / "README.md"

EXPECTED_OPERATIONS = [
    "GET /api/session",
    "GET /api/day/{date}",
    "GET /api/changes?date={date}&gen={gen}&after={version}",
    "GET /api/usual/{period}/{weekday}",
    "GET /api/periods",
    "GET /api/keep",
    "POST /api/held",
    "GET /api/devices",
    "GET /api/enrolments",
    "POST /api/press",
]

EXPECTED_ACTIONS = [
    "child_absent",
    "child_back",
    "ride_set",
    "receiver_set",
    "stop_set",
    "weekday_confirm",
    "list_handed",
    "list_given",
    "list_withdrawn",
    "driver_knows",
    "run_set",
    "period_open",
    "period_close",
    "period_again",
    "child_new",
    "child_tell",
    "person_new",
    "person_set",
    "place_new",
    "short_name_set",
    "same_child",
    "enrolment_set",
    "enrolment_end",
    "came",
    "came_undo",
    "undo",
    "choice_set",
    "stop",
    "go_on",
    "device_ok",
    "device_off",
    "day_closed",
    "child_delete",
]

EXPECTED_PERSONAL_FIELDS = {
    "id_label.label",
    "person_who.label",
    "person_ref.label",
    "academy_person.label",
    "ready_child.label",
    "ready_child.tell",
    "ready_change.label",
    "ready_change.tell",
    "day_child.label",
    "day_child.tell",
    "list_issue.text",
    "place.label",
    "guardian_record.label",
    "guardian_record.phone",
    "child_record.label",
    "child_record.tell",
    "child_record.birth_year",
    "short_name.word",
    "keep_guardian.label",
    "keep_guardian.phone",
    "keep_child.label",
    "keep_child.tell",
    "input_list_handed.text",
    "input_child_new.label",
    "input_child_new.tell",
    "input_child_new.birth_year",
    "input_child_tell.tell",
    "press_child_tell.was",
    "input_person_new.label",
    "input_person_new.phone",
    "input_person_set.label",
    "input_person_set.phone",
    "was_person.label",
    "was_person.phone",
    "input_place_new.label",
    "input_short_name_set.word",
    "text_entry.label",
    "text_entry.tell",
    "text_not_called.label",
    "text_must_item.any_of",
    "text_must_not_item.literal",
}


def _envelope(action: str, input_obj: dict[str, Any], was: Any = None, *, line: bool = True) -> dict[str, Any]:
    return {
        "press": f"pr_{action}_01",
        "action": action,
        "input": input_obj,
        "saw": {"gen": 3, "day": 318},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": "2027-01-11T12:40:21+09:00",
        "clock_off": -2,
    }


def _sample_presses() -> dict[str, dict[str, Any]]:
    entry = {
        "child": "c01",
        "run": "r04",
        "stop": "pl01",
        "receive": {"kind": "call", "who": "p01"},
    }
    return {
        "child_absent": _envelope("child_absent", {"child": "c17", "date": "2027-01-11"}, "none"),
        "child_back": _envelope("child_back", {"child": "c17", "date": "2027-01-11"}, "absent"),
        "ride_set": _envelope(
            "ride_set",
            {
                "children": ["c01"],
                "way": "home",
                "mode": "run",
                "run": "r10",
                "scope": "today",
                "date": "2027-01-11",
            },
            [
                {
                    "child": "c01",
                    "mode": "run",
                    "run": "r08",
                    "stop": "pl01",
                    "receive": {"kind": "call", "who": "p01"},
                }
            ],
        ),
        "receiver_set": _envelope(
            "receiver_set",
            {
                "child": "c02",
                "way": "home",
                "receive": {"kind": "call", "who": "p02g"},
                "scope": "today",
                "date": "2027-01-11",
            },
            {"kind": "call", "who": "p02"},
        ),
        "stop_set": _envelope(
            "stop_set",
            {
                "child": "c02",
                "way": "home",
                "stop": "pl03",
                "scope": "today",
                "date": "2027-01-11",
            },
            "pl02",
        ),
        "weekday_confirm": _envelope(
            "weekday_confirm",
            {
                "period": "term-2027-1",
                "weekday": "fri",
                "ways": ["in", "home"],
                "first_day": "2027-01-15",
                "moves": [{"child": "c45", "way": "home", "to": "leave_out"}],
                "preview": False,
                "digest": "abc123_digest",
            },
            {"in": "draft", "home": "draft"},
        ),
        "list_handed": _envelope(
            "list_handed",
            {
                "issue": "is01",
                "date": "2027-01-11",
                "runs": [{"run": "r04", "van": "v2", "leaves": "14:10"}, {"run": "r10", "van": "v2", "leaves": "15:50"}],
                "entries": [entry],
                "text": "오늘만 / 빠짐: 누리",
            },
        ),
        "list_given": _envelope("list_given", {"issues": ["is01"]}),
        "list_withdrawn": _envelope("list_withdrawn", {"issues": ["is01"]}),
        "driver_knows": _envelope(
            "driver_knows",
            {"issue": "is01", "run": "r10", "how": "he_answered"},
        ),
        "run_set": _envelope(
            "run_set",
            {
                "run": "r10",
                "kind": "time_today",
                "date": "2027-01-11",
                "van": "v2",
                "way": "home",
                "leaves": "15:55",
                "ends": "16:15",
            },
            {
                "van": "v2",
                "way": "home",
                "leaves": "15:50",
                "ends": "16:10",
                "cancelled": False,
            },
        ),
        "period_open": _envelope(
            "period_open",
            {
                "period": "winter-2027",
                "title": "winter-holidays",
                "from": "2027-01-25",
                "to": "2027-02-19",
                "copy_runs_from": "term-2027-1",
            },
        ),
        "period_close": _envelope(
            "period_close",
            {"period": "term-2027-1", "to": "2027-01-22"},
        ),
        "period_again": _envelope(
            "period_again",
            {"period": "term-2027-1", "from": "2027-02-22", "to": None},
        ),
        "child_new": _envelope(
            "child_new",
            {
                "child": "c99",
                "label": "달빛",
                "tell": "새 친구",
                "birth_year": 2020,
                "preschool": True,
            },
        ),
        "child_tell": _envelope(
            "child_tell",
            {
                "child": "c01",
                "tell": "1반 파랑",
            },
            None,
        ),
        "person_new": _envelope(
            "person_new",
            {
                "person": "p99",
                "label": "달빛 할머니",
                "phone": "010-0000-0099",
                "child": "c99",
                "relation": "grandmother",
                "is_contact": True,
                "may_call": True,
            },
        ),
        "person_set": _envelope(
            "person_set",
            {
                "person": "p99",
                "label": "달빛 어머니",
                "phone": "010-0000-0100",
                "child": "c99",
                "relation": "mother",
                "is_contact": True,
                "may_call": True,
            },
            {
                "label": "달빛 할머니",
                "phone": "010-0000-0099",
                "relation": "grandmother",
                "is_contact": True,
                "may_call": True,
            },
        ),
        "place_new": _envelope(
            "place_new",
            {"place": "pl99", "label": "별빛놀이터 앞"},
        ),
        "short_name_set": _envelope(
            "short_name_set",
            {"short_name": "sn99", "word": "달빛이", "child": "c99"},
        ),
        "same_child": _envelope(
            "same_child",
            {"keep": "c01", "merge": "c99", "decided": True},
        ),
        "enrolment_set": _envelope(
            "enrolment_set",
            {
                "enrolment": "en01",
                "child": "c01",
                "subject": "music",
                "times_per_week": 2,
                "weekdays": ["mon", "wed"],
                "from": "2027-01-04",
                "preview": False,
            },
            {"times_per_week": 3, "weekdays": ["mon", "wed", "fri"]},
        ),
        "enrolment_end": _envelope(
            "enrolment_end",
            {"enrolment": "en01", "left": "2027-02-28", "reason": "moved"},
        ),
        "came": _envelope("came", {"child": "c01", "date": "2027-01-11"}),
        "came_undo": _envelope(
            "came_undo",
            {"child": "c01", "date": "2027-01-11", "arrival_press": "pr_came_01"},
        ),
        "undo": _envelope("undo", {"press": "pr_child_absent_01"}),
        "choice_set": _envelope(
            "choice_set",
            {"press": "pr_receiver_set_01", "child": "c02", "aspect": "receiver", "pick": "mine"},
        ),
        "stop": _envelope("stop", {"level": "all", "reason": "incident"}, False),
        "go_on": _envelope("go_on", {"level": "all", "reason": "maintenance"}, True),
        "device_ok": _envelope("device_ok", {"device": "phone"}, "waiting"),
        "device_off": _envelope("device_off", {"device": "phone"}, "approved"),
        "day_closed": _envelope("day_closed", {"date": "2027-05-05", "state": "closed"}, "undecided"),
        "child_delete": _envelope("child_delete", {"child": "c99"}),
    }


def _collect_keywords(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            out.add(k)
            if k in ("$defs", "properties") and isinstance(v, dict):
                for sv in v.values():
                    _collect_keywords(sv, out)
            elif k == "items":
                _collect_keywords(v, out)
            elif k in ("oneOf", "anyOf") and isinstance(v, list):
                for sv in v:
                    _collect_keywords(sv, out)


def _walk_objects(node: Any, path: str, out: list[tuple[str, dict[str, Any]]]) -> None:
    if isinstance(node, dict):
        if node.get("type") == "object":
            out.append((path, node))
        if "properties" in node and isinstance(node["properties"], dict):
            for pn, pv in node["properties"].items():
                _walk_objects(pv, f"{path}.{pn}", out)
        if "items" in node:
            _walk_objects(node["items"], f"{path}[]", out)
        for branch_key in ("oneOf", "anyOf"):
            if branch_key in node and isinstance(node[branch_key], list):
                for idx, bv in enumerate(node[branch_key]):
                    _walk_objects(bv, f"{path}.{branch_key}[{idx}]", out)


def _to_minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


class ContractSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = load_schema()
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))

    def test_schema_valid_and_keywords_exact(self) -> None:
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["$defs"]["contract_version"]["const"], 2)
        self.assertEqual(check_schema(self.schema), [])

        used: set[str] = set()
        _collect_keywords(self.schema, used)
        self.assertEqual(used, set(SUPPORTED_KEYWORDS))

    def test_all_defs_reachable_and_single_sentence_descriptions(self) -> None:
        defs = self.schema["$defs"]
        self.assertIsInstance(self.schema.get("description"), str)
        self.assertTrue(self.schema["description"].endswith("."))

        visited: set[str] = set()
        broken: list[str] = []

        def visit(node: Any) -> None:
            if isinstance(node, dict):
                if "$ref" in node:
                    ref = node["$ref"]
                    if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
                        broken.append(str(ref))
                    else:
                        name = ref[len("#/$defs/") :]
                        if name not in defs:
                            broken.append(ref)
                        elif name not in visited:
                            visited.add(name)
                            visit(defs[name])
                for k, v in node.items():
                    if k == "properties" and isinstance(v, dict):
                        for sv in v.values():
                            visit(sv)
                    elif k == "items":
                        visit(v)
                    elif k in ("oneOf", "anyOf") and isinstance(v, list):
                        for sv in v:
                            visit(sv)

        root_no_defs = {k: v for k, v in self.schema.items() if k != "$defs"}
        visit(root_no_defs)

        self.assertEqual(broken, [])
        self.assertEqual(sorted(set(defs.keys()) - visited), [])

        for name, def_schema in defs.items():
            desc = def_schema.get("description")
            self.assertIsInstance(desc, str, f"missing description on {name}")
            self.assertTrue(desc.endswith("."), f"description must end with period on {name}")
            self.assertEqual(desc.count("."), 1, f"description must be one sentence on {name}")

    def test_all_objects_closed_with_required_and_no_money_placeholders(self) -> None:
        objects: list[tuple[str, dict[str, Any]]] = []
        for name, def_schema in self.schema["$defs"].items():
            _walk_objects(def_schema, f"$defs.{name}", objects)

        for path, obj in objects:
            self.assertIs(obj.get("additionalProperties"), False, f"open object at {path}")
            self.assertIn("required", obj, f"missing required at {path}")
            self.assertIsInstance(obj["required"], list, f"bad required at {path}")

        raw_text = json.dumps(self.schema).lower()
        for forbidden in ('"money"', '"fee"', '"bill"', '"payment"', '"pays"', '"price"', '"unpaid"'):
            self.assertNotIn(forbidden, raw_text)

    def test_operations_actions_results_and_named_codes(self) -> None:
        self.assertEqual(self.schema["$defs"]["operation"]["enum"], EXPECTED_OPERATIONS)
        self.assertEqual(self.schema["$defs"]["role"]["enum"], ["head", "keeper"])
        self.assertEqual(
            self.schema["$defs"]["press_result"]["enum"],
            ["done", "already", "choose", "gone", "later", "refused", "stale"],
        )
        self.assertIn("changed_since", self.schema["$defs"]["error_code"]["enum"])
        self.assertIn("here_but_absent", self.schema["$defs"]["attention_code"]["enum"])
        self.assertIn("receiver_not_called", self.schema["$defs"]["attention_code"]["enum"])
        self.assertIn("van_gone", self.schema["$defs"]["attention_code"]["enum"])
        self.assertIn("same_name", self.schema["$defs"]["attention_code"]["enum"])
        self.assertNotIn("double_run", self.schema["$defs"]["attention_code"]["enum"])
        self.assertIn("undo_not_possible", self.schema["$defs"]["error_code"]["enum"])

        press_actions = []
        for branch in self.schema["$defs"]["press"]["oneOf"]:
            target = self.schema["$defs"][branch["$ref"].split("/")[-1]]
            press_actions.append(target["properties"]["action"]["const"])
        self.assertEqual(press_actions, EXPECTED_ACTIONS)

    def test_section_15_2_example_valid(self) -> None:
        req = {
            "press": "01JG0000000000000000000001",
            "action": "child_absent",
            "input": {"child": "c17", "date": "2027-01-11"},
            "saw": {"gen": 3, "day": 318},
            "was": "none",
            "proposal": None,
            "line": True,
            "pressed_at": "2027-01-11T12:40:21+09:00",
            "clock_off": -2,
        }
        ans = {
            "press": "01JG0000000000000000000001",
            "result": "done",
            "scope": "today",
            "day": 319,
            "runs": [
                {"run": "r3", "version": 4, "out": ["c17"], "in": [], "needs": ["give"]},
                {"run": "r8", "version": 6, "out": ["c17"], "in": [], "needs": ["give"]},
            ],
            "undo": True,
        }
        self.assertEqual(validate(req, "#/$defs/press"), [])
        self.assertEqual(validate(ans, "#/$defs/press_answer"), [])

    def test_every_action_valid_and_refused_variants(self) -> None:
        samples = _sample_presses()
        self.assertEqual(sorted(samples.keys()), sorted(EXPECTED_ACTIONS))

        for action, valid_press in samples.items():
            with self.subTest(action=action):
                self.assertEqual(validate(valid_press, "#/$defs/press"), [])
                first_key = next(iter(valid_press["input"].keys()))
                missing = copy.deepcopy(valid_press)
                del missing["input"][first_key]
                self.assertTrue(validate(missing, "#/$defs/press"))

                surplus = copy.deepcopy(valid_press)
                surplus["input"]["unexpected_extra"] = "x"
                self.assertTrue(validate(surplus, "#/$defs/press"))

                wrong = copy.deepcopy(valid_press)
                val = wrong["input"][first_key]
                wrong["input"][first_key] = 12345 if not isinstance(val, int) else "not_an_int"
                self.assertTrue(validate(wrong, "#/$defs/press"))

        for action in ("came", "came_undo", "list_handed", "list_given", "list_withdrawn", "driver_knows", "child_new", "person_new", "place_new"):
            bad = copy.deepcopy(samples[action])
            bad["was"] = "none"
            self.assertTrue(validate(bad, "#/$defs/press"), f"{action} must reject non-null was")
        for was_v in (None, "absent", "pl02", {"mode": "run", "run": "r04"}, {"mode": "fetched", "run": None, "stop": "pl02", "receive": {"kind": "alone"}}, {"kind": "call", "who": "p02"}):
            ok_cs = copy.deepcopy(samples["choice_set"])
            ok_cs["was"] = was_v
            self.assertEqual(validate(ok_cs, "#/$defs/press"), [], f"choice_set must accept was={was_v!r}")

        alt_given = _envelope(
            "list_given",
            {
                "date": "2027-01-11",
                "runs": [{"run": "r04", "van": "v2", "leaves": "14:10"}],
                "entries": [
                    {
                        "child": "c01",
                        "run": "r04",
                        "stop": "pl01",
                        "receive": {"kind": "alone"},
                    }
                ],
                "without_text": True,
            },
        )
        alt_knows = _envelope(
            "driver_knows",
            {
                "date": "2027-01-11",
                "runs": [{"run": "r10", "van": "v2", "leaves": "15:50"}],
                "entries": [
                    {
                        "child": "c01",
                        "run": "r10",
                        "stop": None,
                        "receive": {"kind": "not_known"},
                    }
                ],
                "how": "i_called",
            },
        )
        self.assertEqual(validate(alt_given, "#/$defs/press"), [])
        self.assertEqual(validate(alt_knows, "#/$defs/press"), [])

    def test_operation_answers_validate(self) -> None:
        session = {
            "contract": 2,
            "person": {"person": "u01", "label": "원장"},
            "device": {"device": "phone", "kind": "phone", "state": "approved"},
            "role": "head",
            "now": "2027-01-11T12:40:00+09:00",
            "generation": 3,
            "practice": False,
            "late_minutes": 20,
            "ready_minutes": 10,
            "stop": None,
        }
        self.assertEqual(validate(session, "#/$defs/session_answer"), [])

        held_req = {"presses": ["p1", "p2", "p3"]}
        held_ans = {
            "contract": 2,
            "held": [
                {"press": "p1", "state": "unknown"},
                {"press": "p2", "state": "in_database"},
                {"press": "p3", "state": "in_copy"},
            ],
        }
        self.assertEqual(validate(held_req, "#/$defs/held_request"), [])
        self.assertEqual(validate(held_ans, "#/$defs/held_answer"), [])

        day_ready = {
            "run": "r10",
            "van": "v2",
            "number": "12가 3402",
            "leaves": "15:50",
            "phase": "ready",
            "ready_at": "2027-01-11T15:40:00+09:00",
            "children": [{"child": "c02", "label": "다솔", "tell": None}],
            "changed_since": [
                {"child": "c01", "label": "누리", "tell": None, "change": "out"}
            ],
        }
        self.assertEqual(validate(day_ready, "#/$defs/ready_run"), [])
        self.assertEqual(
            validate(
                {
                    "press": "p1",
                    "action": "stop_set",
                    "children": ["c01"],
                    "pressed_at": "2027-01-11T14:00:00+09:00",
                    "undone": False,
                    "undo": True,
                },
                "#/$defs/day_press",
            ),
            [],
        )

        done = {"press": "p1", "result": "done", "scope": "today", "day": 10, "runs": [], "undo": False, "waiting": True}
        already = {"press": "p1", "result": "already", "first": done}
        choose = {
            "press": "p2",
            "result": "choose",
            "day": 10,
            "conflicts": [
                {
                    "child": "c01",
                    "way": "home",
                    "aspect": "receiver",
                    "mine": {"kind": "alone"},
                    "current": {"kind": "call", "who": "p01"},
                }
            ],
            "kept": "driver_last_told",
            "runs": [],
        }
        gone = {"press": "p3", "result": "gone", "child": "c99", "day": 10}
        later = {"press": "p6", "result": "later", "reason": "incident"}
        refused = {"press": "p4", "result": "refused", "code": "changed_since"}
        stale = {"press": "p5", "result": "stale", "reason": "digest_changed", "gen": 3, "day": 11, "preview": {"digest": "new_d", "items": []}, "runs": []}
        for ans in (done, already, choose, gone, later, refused, stale):
            self.assertEqual(validate(ans, "#/$defs/press_answer"), [])

        self.assertEqual(validate({"contract": 2, "periods": self.academy["periods"]}, "#/$defs/periods_answer"), [])

    def test_personal_fields_marked_and_listed(self) -> None:
        found: set[str] = set()
        for def_name, def_schema in self.schema["$defs"].items():
            if "properties" in def_schema:
                for prop_name, prop_schema in def_schema["properties"].items():
                    if prop_schema.get("x-personal") is True:
                        found.add(f"{def_name}.{prop_name}")
            for branch in def_schema.get("oneOf", []):
                if isinstance(branch, dict) and "properties" in branch:
                    for prop_name, prop_schema in branch["properties"].items():
                        if prop_schema.get("x-personal") is True:
                            found.add(f"{def_name}.{prop_name}")
        self.assertEqual(found, EXPECTED_PERSONAL_FIELDS)

    # --- Per-finding regression tests (wrong form refused, right form accepted) ---

    def test_finding_01_ride_set_optional_stop_receive(self) -> None:
        right = _envelope(
            "ride_set",
            {"children": ["c02", "c03"], "way": "home", "mode": "run", "run": "r10", "scope": "today", "date": "2027-01-11"},
            [{"child": "c02", "mode": "run", "run": "r08", "stop": "pl02", "receive": {"kind": "call", "who": "p02g"}}],
        )
        self.assertEqual(validate(right, "#/$defs/press"), [])
        right_null = copy.deepcopy(right)
        right_null["input"]["stop"] = None
        right_null["input"]["receive"] = {"kind": "not_known"}
        self.assertEqual(validate(right_null, "#/$defs/press"), [])
        wrong = copy.deepcopy(right)
        wrong["input"]["stop"] = 123
        self.assertTrue(validate(wrong, "#/$defs/press"))

    def test_finding_02_not_called_receiver_stands_as_not_known(self) -> None:
        self.assertIn("not_known", self.schema["$defs"]["run_entry"]["description"])
        self.assertIn("as it was told", self.schema["$defs"]["issue_entry"]["description"])
        self.assertIn("way home by van only", self.schema["$defs"]["day_child"]["description"])
        right = {"child": "c16", "run": "r14", "stop": "pl01", "receive": {"kind": "not_known"}}
        self.assertEqual(validate(right, "#/$defs/issue_entry"), [])
        wrong = {"child": "c16", "run": "r14", "stop": "pl01", "receive": {"kind": "not_called"}}
        self.assertTrue(validate(wrong, "#/$defs/issue_entry"))

    def test_finding_03_run_times_leaves_and_cancelled(self) -> None:
        right_handed = _envelope(
            "list_handed",
            {"issue": "is1", "date": "2027-01-11", "runs": [{"run": "r14", "van": "v2", "leaves": "16:40"}], "entries": [], "text": "변경"},
        )
        wrong_handed = copy.deepcopy(right_handed)
        wrong_handed["input"]["runs"] = [{"run": "r14", "leaves": "16:40"}]
        self.assertEqual(validate(right_handed, "#/$defs/press"), [])
        self.assertTrue(validate(wrong_handed, "#/$defs/press"))

        right_has = {"issue": "is1", "van": "v2", "leaves": "16:40", "entries": [], "time": "2027-01-11T16:25:00+09:00", "from_date": "2027-01-11"}
        wrong_has = copy.deepcopy(right_has)
        del wrong_has["van"]
        self.assertEqual(validate(right_has, "#/$defs/run_has"), [])
        self.assertTrue(validate(wrong_has, "#/$defs/run_has"))

        right_run = {
            "run": "r14", "van": "v2", "way": "home", "leaves": "17:00", "ends": "17:20",
            "cancelled": True, "missed": False, "state": "usual", "phase": "open", "version": 1,
            "entries": [], "needs": ["give"], "proposal": None, "told": None, "has": None, "ready_snapshot": None,
        }
        wrong_run = copy.deepcopy(right_run)
        del wrong_run["cancelled"]
        self.assertEqual(validate(right_run, "#/$defs/day_run"), [])
        self.assertTrue(validate(wrong_run, "#/$defs/day_run"))

    def test_finding_04_weekday_confirm_moves_and_two_forms(self) -> None:
        preview_ok = _envelope(
            "weekday_confirm",
            {"period": "term-2027-1", "weekday": "fri", "ways": ["home"], "first_day": "2027-01-15", "moves": [], "preview": True, "digest": None},
            {"in": "draft", "home": "draft"},
        )
        confirm_ok = _envelope(
            "weekday_confirm",
            {"period": "term-2027-1", "weekday": "fri", "ways": ["home"], "first_day": "2027-01-15", "moves": [{"child": "c02", "way": "home", "to": "only_today"}], "preview": False, "digest": "dg_1"},
            {"in": "draft", "home": "draft"},
        )
        confirm_null_digest = copy.deepcopy(confirm_ok)
        confirm_null_digest["input"]["digest"] = None
        preview_with_digest = copy.deepcopy(preview_ok)
        preview_with_digest["input"]["digest"] = "dg_1"
        old_fields = copy.deepcopy(preview_ok)
        old_fields["input"]["only_today"] = []
        self.assertEqual(validate(preview_ok, "#/$defs/press"), [])
        self.assertEqual(validate(confirm_ok, "#/$defs/press"), [])
        self.assertTrue(validate(confirm_null_digest, "#/$defs/press"))
        self.assertTrue(validate(preview_with_digest, "#/$defs/press"))
        self.assertTrue(validate(old_fields, "#/$defs/press"))

        item_ok = {
            "part": "only_today", "child": "c02", "way": "home",
            "today": {"mode": "run", "run": "r08", "stop": "pl02", "receive": {"kind": "alone", "source": "manual"}},
            "usual": None, "source": "today_correction",
        }
        item_bad = copy.deepcopy(item_ok)
        del item_bad["usual"]
        self.assertEqual(validate(item_ok, "#/$defs/confirm_preview_item"), [])
        self.assertTrue(validate(item_bad, "#/$defs/confirm_preview_item"))

    def test_finding_05_list_issue_known_per_van_and_run_diffs(self) -> None:
        right = {
            "issue": "is1",
            "runs": [{"run": "r10", "van": "v2", "leaves": "15:50"}, {"run": "r11", "van": "v1", "leaves": "16:15"}],
            "date": "2027-01-11",
            "entries": [],
            "text": "명단",
            "handed_at": "2027-01-11T15:00:00+09:00",
            "given_at": "2027-01-11T15:00:10+09:00",
            "known": [{"van": "v2", "at": "2027-01-11T15:01:00+09:00", "how": "he_answered"}],
            "by": "u01",
            "out": [{"run": "r11", "child": "c24"}],
            "in": [{"run": "r13", "child": "c24"}],
        }
        self.assertEqual(validate(right, "#/$defs/list_issue"), [])
        wrong_state = copy.deepcopy(right)
        wrong_state["state"] = "known"
        self.assertTrue(validate(wrong_state, "#/$defs/list_issue"))
        wrong_out = copy.deepcopy(right)
        wrong_out["out"] = ["c24"]
        self.assertTrue(validate(wrong_out, "#/$defs/list_issue"))

    def test_finding_06_open_choices_conflicts_and_choice_set(self) -> None:
        choice_ok = {
            "press": "pr1", "child": "c02", "way": "home", "aspect": "receiver",
            "mine": {"kind": "call", "who": "p02"}, "current": {"kind": "call", "who": "p02a"},
            "since": "2027-01-13T20:00:00+09:00",
        }
        choice_bad = copy.deepcopy(choice_ok)
        del choice_bad["since"]
        self.assertEqual(validate(choice_ok, "#/$defs/open_choice"), [])
        self.assertTrue(validate(choice_bad, "#/$defs/open_choice"))

        choose_ok = {
            "press": "pr1", "result": "choose", "day": 2, "kept": "driver_last_told", "runs": [],
            "conflicts": [{"child": "c02", "way": "home", "aspect": "receiver", "mine": {"kind": "alone"}, "current": {"kind": "call", "who": "p02a"}}],
        }
        choose_old = {"press": "pr1", "result": "choose", "day": 2, "child": "c02", "aspect": "receiver", "mine": {"kind": "alone"}, "current": {"kind": "call", "who": "p02a"}, "kept": "driver_last_told", "runs": []}
        self.assertEqual(validate(choose_ok, "#/$defs/press_answer"), [])
        self.assertTrue(validate(choose_old, "#/$defs/press_answer"))

        act_ok = _envelope("choice_set", {"press": "pr1", "child": "c02", "aspect": "receiver", "pick": "current"})
        act_bad = copy.deepcopy(act_ok)
        act_bad["input"]["pick"] = "other"
        self.assertEqual(validate(act_ok, "#/$defs/press"), [])
        self.assertTrue(validate(act_bad, "#/$defs/press"))

    def test_finding_08_person_who_relation_and_nullable_phone(self) -> None:
        who_ok = {"kind": "call", "who": {"id": "p06", "label": None, "relation": "mother"}, "source": "table"}
        who_bad = {"kind": "call", "who": {"id": "p06", "label": "어머니"}, "source": "table"}
        self.assertEqual(validate(who_ok, "#/$defs/receiver"), [])
        self.assertTrue(validate(who_bad, "#/$defs/receiver"))

        person_ok = _envelope("person_new", {"person": "p_aunt", "label": None, "phone": None, "child": "c02", "relation": "aunt", "is_contact": False, "may_call": True})
        person_bad = copy.deepcopy(person_ok)
        person_bad["input"]["phone"] = "bad-phone"
        self.assertEqual(validate(person_ok, "#/$defs/press"), [])
        self.assertTrue(validate(person_bad, "#/$defs/press"))

    def test_finding_09_clock_off_sign_defined(self) -> None:
        desc = self.schema["$defs"]["clock_off"]["description"]
        self.assertIn("Server minus device", desc)
        self.assertIn("pressed_at plus clock_off", desc)
        self.assertEqual(validate(-300, "#/$defs/clock_off"), [])
        self.assertTrue(validate("300", "#/$defs/clock_off"))

    def test_finding_11_host_step_schema(self) -> None:
        ok = {"at": "2027-01-11T12:00:00+09:00", "kind": "host", "act": {"kind": "approve_device", "device": "pc"}, "expect": []}
        bad = {"at": "2027-01-11T12:00:00+09:00", "kind": "host", "act": {"kind": "unknown_act"}, "expect": []}
        self.assertEqual(validate(ok, "#/$defs/case_step"), [])
        self.assertTrue(validate(bad, "#/$defs/case_step"))

    def test_finding_12_was_presence_enum(self) -> None:
        for ok_val in ("none", "absent", "came"):
            self.assertEqual(validate(_envelope("child_absent", {"child": "c01", "date": "2027-01-11"}, ok_val), "#/$defs/press"), [])
        for bad_val in ("expected", "on_the_way", "not_known_yet"):
            self.assertTrue(validate(_envelope("child_absent", {"child": "c01", "date": "2027-01-11"}, bad_val), "#/$defs/press"))

    def test_finding_14_no_host_confirmed_in_inputs(self) -> None:
        self.assertEqual(validate(_envelope("child_delete", {"child": "c99"}), "#/$defs/press"), [])
        self.assertTrue(validate(_envelope("child_delete", {"child": "c99", "host_confirmed": True}), "#/$defs/press"))

    def test_finding_15_stop_only_all(self) -> None:
        self.assertEqual(validate(_envelope("stop", {"level": "all", "reason": "restore"}, False), "#/$defs/press"), [])
        self.assertTrue(validate(_envelope("stop", {"level": "outgoing", "reason": "restore"}, False), "#/$defs/press"))
        self.assertTrue(validate(_envelope("go_on", {"level": "outgoing", "reason": "restore"}, True), "#/$defs/press"))
        st_ok = {"active": True, "level": "all", "reason": "restore", "since": "2027-01-11T12:00:00+09:00", "by": "u02"}
        st_bad = copy.deepcopy(st_ok)
        st_bad["level"] = "outgoing"
        self.assertEqual(validate(st_ok, "#/$defs/stop_state"), [])
        self.assertTrue(validate(st_bad, "#/$defs/stop_state"))

    def test_finding_17_devices_enrolments_and_came_press(self) -> None:
        self.assertEqual(validate({"contract": 2, "devices": self.academy["devices"]}, "#/$defs/devices_answer"), [])
        self.assertTrue(validate({"contract": 2, "devices": [{"device": "phone"}]}, "#/$defs/devices_answer"))
        self.assertEqual(validate({"contract": 2, "enrolments": self.academy["enrolments"]}, "#/$defs/enrolments_answer"), [])
        self.assertTrue(validate({"contract": 2, "enrolments": [{"enrolment": "en01"}]}, "#/$defs/enrolments_answer"))

        child_ok = {
            "child": "c01", "label": "누리", "tell": None, "presence": "came", "came_at": "2027-01-11T15:25:00+09:00", "came_press": "pr1",
            "in": {"mode": "run", "run": "r04"}, "home": {"mode": "run", "run": "r10"}, "stop": {"id": "pl01", "label": "햇살초 정문"},
            "receive": {"kind": "alone", "source": "table"}, "today_only": [], "fresh": False, "attention": [], "provisional": False,
        }
        child_bad = copy.deepcopy(child_ok)
        del child_bad["came_press"]
        self.assertEqual(validate(child_ok, "#/$defs/day_child"), [])
        self.assertTrue(validate(child_bad, "#/$defs/day_child"))

    def test_finding_18_error_answer_and_device_cut_off(self) -> None:
        self.assertEqual(validate({"contract": 2, "code": "device_cut_off"}, "#/$defs/error_answer"), [])
        self.assertEqual(validate({"contract": 2, "code": "unauthenticated"}, "#/$defs/error_answer"), [])
        self.assertTrue(validate({"contract": 2, "code": "made_up"}, "#/$defs/error_answer"))

    def test_finding_19_replay_ignores_line(self) -> None:
        desc = self.schema["$defs"]["press_answer_already"]["description"]
        self.assertIn("action, input, was, and pressed_at", desc)
        self.assertIn("regardless of line", desc)
        ans = {"press": "p1", "result": "already", "first": {"press": "p1", "result": "done", "scope": "today", "day": 1, "runs": [], "undo": False}}
        self.assertEqual(validate(ans, "#/$defs/press_answer"), [])
        self.assertTrue(validate({"press": "p1", "result": "already"}, "#/$defs/press_answer"))

    def test_finding_20_changes_date_gen_after(self) -> None:
        op_ok = {
            "operation": "GET /api/changes?date={date}&gen={gen}&after={version}",
            "date": "2027-01-11", "gen": 2, "after": 5,
            "answer": {"contract": 2, "gen": 2, "date": "2027-01-11", "after": 5, "version": 5, "changed": False, "day": None},
        }
        op_bad = {"operation": "GET /api/changes?after={version}", "after": 5, "answer": op_ok["answer"]}
        self.assertEqual(validate(op_ok, "#/$defs/op_changes"), [])
        self.assertTrue(validate(op_bad, "#/$defs/op_changes"))

    def test_finding_21_enrolment_preview(self) -> None:
        done_ok = {
            "press": "p1", "result": "done", "scope": "from_date", "day": 1, "runs": [], "undo": False,
            "preview": {"from": "2027-01-18", "ends": [{"weekday": "tue", "way": "home", "run": "r10"}]},
        }
        done_bad = copy.deepcopy(done_ok)
        done_bad["preview"] = {"from": "2027-01-18"}
        self.assertEqual(validate(done_ok, "#/$defs/press_answer"), [])
        self.assertTrue(validate(done_bad, "#/$defs/press_answer"))

    def test_finding_22_proposal_home_draft_and_same_child(self) -> None:
        p_draft = {"proposal": "pr1", "kind": "home_draft", "run": "r10", "date": "2027-01-15", "created_at": "2027-01-15T08:00:00+09:00", "outcome": None}
        p_same = {"proposal": "pr2", "kind": "same_child", "child": "c_pc", "other_child": "c_ph", "created_at": "2027-01-11T12:10:00+09:00", "outcome": None}
        p_same_bad = copy.deepcopy(p_same)
        del p_same_bad["other_child"]
        self.assertEqual(validate(p_draft, "#/$defs/proposal"), [])
        self.assertEqual(validate(p_same, "#/$defs/proposal"), [])
        self.assertTrue(validate(p_same_bad, "#/$defs/proposal"))

    def test_finding_23_keep_minutes(self) -> None:
        keep_ok = {
            "contract": 2, "generated_at": "2027-01-11T12:00:00+09:00", "valid_until": "2027-01-15",
            "gen": 1, "late_minutes": 20, "ready_minutes": 10,
            "days": [], "children": [], "places": [], "vehicles": self.academy["vehicles"], "periods": self.academy["periods"], "usual": [],
        }
        keep_bad = copy.deepcopy(keep_ok)
        del keep_bad["late_minutes"]
        self.assertEqual(validate(keep_ok, "#/$defs/keep_answer"), [])
        self.assertTrue(validate(keep_bad, "#/$defs/keep_answer"))

    def test_finding_24_smaller_form_gaps(self) -> None:
        # ride_set separate forms
        self.assertTrue(validate(_envelope("ride_set", {"children": ["c01"], "way": "in", "mode": "self", "run": "r01", "scope": "today", "date": "2027-01-11"}, [{"child": "c01", "mode": "run", "run": "r04", "stop": "pl01", "receive": {"kind": "alone"}}]), "#/$defs/press"))
        self.assertTrue(validate(_envelope("ride_set", {"children": ["c01"], "way": "in", "mode": "run", "run": "r01", "scope": "from_date", "date": "2027-01-11"}, [{"child": "c01", "mode": "run", "run": "r04", "stop": "pl01", "receive": {"kind": "alone"}}]), "#/$defs/press"))
        self.assertEqual(validate(_envelope("ride_set", {"children": ["c01"], "way": "in", "mode": "fetched", "scope": "from_date", "date": "2027-01-11", "weekdays": ["mon"]}, [{"child": "c01", "mode": "run", "run": "r04", "stop": "pl01", "receive": {"kind": "alone"}}]), "#/$defs/press"), [])

        # online-only actions reject line: false
        samples = _sample_presses()
        for act in ("weekday_confirm", "period_open", "period_close", "period_again", "same_child", "stop", "go_on", "device_ok", "device_off", "child_delete"):
            bad = copy.deepcopy(samples[act])
            bad["line"] = False
            self.assertTrue(validate(bad, "#/$defs/press"), f"{act} must reject line=False")

        # vehicle.number required
        self.assertTrue(validate({"van": "v1", "seats": 12}, "#/$defs/vehicle"))
        # stale carries preview instead of digest
        stale_bad = {"press": "p1", "result": "stale", "reason": "digest_changed", "gen": 1, "day": 1, "digest": "x", "runs": []}
        self.assertTrue(validate(stale_bad, "#/$defs/press_answer"))
        # X-Contract documented on schema root
        self.assertIn("X-Contract", self.schema["description"])
        # day_child / day_answer / keep_answer descriptions
        self.assertIn("way home", self.schema["$defs"]["day_child"]["description"])
        self.assertIn("enrolled on that day", self.schema["$defs"]["day_answer"]["description"])
        self.assertIn("PC", self.schema["$defs"]["keep_answer"]["description"])

    def test_finding_25_birth_year_personal(self) -> None:
        self.assertIs(self.schema["$defs"]["child_record"]["properties"]["birth_year"].get("x-personal"), True)
        self.assertIs(self.schema["$defs"]["input_child_new"]["properties"]["birth_year"].get("x-personal"), True)

    def test_finding_27_version_changed_removed(self) -> None:
        self.assertNotIn("version_changed", self.schema["$defs"]["stale_reason"]["enum"])
        self.assertTrue(validate("version_changed", "#/$defs/stale_reason"))
        self.assertEqual(validate("digest_changed", "#/$defs/stale_reason"), [])

    def test_finding_31_academy_repaired(self) -> None:
        self.assertEqual(validate(self.academy, "#/$defs/academy"), [])
        self.assertEqual([(p["person"], p["role"]) for p in self.academy["persons"]], [("u01", "head"), ("u02", "keeper")])
        self.assertEqual({d["device"] for d in self.academy["devices"]}, {"phone", "pc"})
        self.assertNotIn("gates", self.academy)
        self.assertEqual(len(self.academy["enrolments"]), 46)
        self.assertEqual({p["period"] for p in self.academy["periods"]}, {"term-2027-1", "winter-2027"})
        winter = next(p for p in self.academy["periods"] if p["period"] == "winter-2027")
        self.assertEqual(winter["spans"], [{"from": "2027-01-18", "to": "2027-01-29"}])

        # Every ride with unnamed guardian has label null and relation
        gmap = {g["person"]: g for g in self.academy["guardians"]}
        for r in self.academy["usual_rides"]:
            if r["receive"]["kind"] == "call":
                who = r["receive"]["who"]
                self.assertIn("relation", who)
                self.assertEqual(who["label"], gmap[who["id"]]["label"])
                self.assertNotEqual(who["label"], "어머니")

        # 25..32 children per weekday, home never before in
        run_map = {(r["period"], r["weekday"], r["run"]): r for r in self.academy["runs"]}
        by_wd: dict[str, set[str]] = defaultdict(set)
        by_pcw: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
        for r in self.academy["usual_rides"]:
            if r["period"] == "term-2027-1":
                by_wd[r["weekday"]].add(r["child"])
            by_pcw[(r["period"], r["child"], r["weekday"])][r["way"]] = r
        for wd in ("mon", "tue", "wed", "thu", "fri"):
            self.assertGreaterEqual(len(by_wd[wd]), 25)
            self.assertLessEqual(len(by_wd[wd]), 32)
        for (pid, cid, wd), pair in by_pcw.items():
            ri, rh = pair.get("in"), pair.get("home")
            if ri and rh and ri["mode"] == "run" and rh["mode"] == "run":
                self.assertLessEqual(
                    _to_minutes(run_map[(pid, wd, ri["run"])]["ends"]),
                    _to_minutes(run_map[(pid, wd, rh["run"])]["leaves"]),
                    f"{pid} {cid} {wd}",
                )

        # Draft weekday has >= 3 no way home and 2 please_look
        fri_in = {r["child"] for r in self.academy["usual_rides"] if r["period"] == "term-2027-1" and r["weekday"] == "fri" and r["way"] == "in"}
        fri_home = {r["child"] for r in self.academy["usual_rides"] if r["period"] == "term-2027-1" and r["weekday"] == "fri" and r["way"] == "home"}
        self.assertGreaterEqual(len(fri_in - fri_home), 3)
        self.assertEqual(sum(1 for r in self.academy["usual_rides"] if r["period"] == "term-2027-1" and r["weekday"] == "fri" and r.get("please_look")), 2)

        # Wrong academy without persons is refused
        bad = copy.deepcopy(self.academy)
        del bad["persons"]
        self.assertTrue(validate(bad, "#/$defs/academy"))

    def test_finding_35_later_result(self) -> None:
        self.assertEqual(validate({"press": "p1", "result": "later", "reason": "incident"}, "#/$defs/press_answer"), [])
        self.assertTrue(validate({"press": "p1", "result": "later"}, "#/$defs/press_answer"))

    def test_academy_valid_and_contains_all_cases(self) -> None:
        self.assertEqual(validate(self.academy, "#/$defs/academy"), [])
        children = self.academy["children"]
        links = self.academy["child_guardians"]
        runs = [r for r in self.academy["runs"] if r["period"] == "term-2027-1"]
        rides = [r for r in self.academy["usual_rides"] if r["period"] == "term-2027-1"]
        states = {s["weekday"]: (s["in"], s["home"]) for s in self.academy["weekday_states"]}

        self.assertEqual(len(children), 46)
        self.assertEqual([c["label"] for c in children[:7]], ["누리", "다솔", "라온", "가온", "보람", "별이", "나래"])
        for g in self.academy["guardians"]:
            self.assertRegex(g["phone"], r"^010-0000-[0-9]{4}$")

        self.assertEqual(len(self.academy["vehicles"]), 2)
        all_run_ids = [r["run"] for r in self.academy["runs"]]
        self.assertEqual(len(all_run_ids), len(set(all_run_ids)), "duplicate run id in academy.json")
        self.assertEqual(len({r["run"] for r in runs}), 90)
        valid_run_slots = {(r["period"], r["weekday"], r["run"]) for r in self.academy["runs"]}
        for ride in self.academy["usual_rides"]:
            if ride["run"] is not None:
                self.assertIn((ride["period"], ride["weekday"], ride["run"]), valid_run_slots)
        by_van_wd: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
        for r in self.academy["runs"]:
            by_van_wd[(r["period"], r["weekday"] + ":" + r["van"])].append((_to_minutes(r["leaves"]), _to_minutes(r["ends"])))
        for key, intervals in by_van_wd.items():
            intervals.sort()
            for (_, e1), (s2, _) in zip(intervals, intervals[1:]):
                self.assertLessEqual(e1, s2, f"overlap in {key}")

        self.assertEqual(len([d for d, st in states.items() if st == ("draft", "draft")]), 1)
        for r in rides:
            if r["weekday"] == "fri":
                self.assertNotEqual(r["source"], "none")

        seen_slots: set[tuple[str, str, str, str]] = set()
        for r in self.academy["usual_rides"]:
            slot = (r["period"], r["child"], r["weekday"], r["way"])
            self.assertNotIn(slot, seen_slots)
            seen_slots.add(slot)

        rel_of = {(lk["child"], lk["person"]): lk["relation"] for lk in links}
        not_called = {(lk["child"], lk["person"]) for lk in links if not lk["may_call"]}
        self.assertTrue(not_called)
        rels, alone_set, nk_set = set(), set(), set()
        for r in rides:
            recv = r["receive"]
            if recv["kind"] == "call":
                self.assertNotIn((r["child"], recv["who"]["id"]), not_called)
                rels.add(rel_of[(r["child"], recv["who"]["id"])])
            elif recv["kind"] == "alone":
                alone_set.add(r["child"])
            elif recv["kind"] == "not_known":
                nk_set.add(r["child"])
        self.assertTrue({"grandmother", "aunt", "father"}.issubset(rels))
        self.assertGreaterEqual(len(alone_set), 3)
        self.assertEqual(len(nk_set), 1)

        in_runs_by_child: dict[str, set[str | None]] = defaultdict(set)
        for r in rides:
            if r["way"] == "in" and r["mode"] == "run":
                in_runs_by_child[r["child"]].add(r["run"])
        self.assertGreaterEqual(len([c for c, rs in in_runs_by_child.items() if len(rs) >= 2]), 10)

    def test_validator_refuses_unknown_keyword_and_edge_cases(self) -> None:
        self.assertEqual(validate_with_schema("2027-01-11", {"type": "string", "format": "date"}), [{"path": "$.format", "code": "unknown_keyword"}])
        self.assertEqual(check_schema({"type": "object", "patternProperties": {}}), [{"path": "$.patternProperties", "code": "unknown_keyword"}])
        self.assertTrue(validate("2027-01-11\n", "#/$defs/day_date"))
        self.assertTrue(validate(True, "#/$defs/counter"))
        self.assertEqual(validate(2, "#/$defs/contract_version"), [])
        self.assertTrue(validate(1, "#/$defs/contract_version"))
        self.assertTrue(validate(True, "#/$defs/contract_version"))
        self.assertEqual(validate_with_schema([1, True], {"type": "array", "uniqueItems": True}), [])

    def test_errors_never_print_value_and_cli_works(self) -> None:
        canary = "SECRET_CANARY_998877"
        errs = validate(canary, "#/$defs/day_date")
        self.assertTrue(errs)
        self.assertNotIn(canary, json.dumps(errs))
        with tempfile.TemporaryDirectory() as tmp:
            single_ok = Path(tmp) / "ok.json"
            single_ok.write_text(json.dumps({"def": "#/$defs/academy", "value": self.academy}), encoding="utf-8")
            res_ok = subprocess.run([sys.executable, "-m", "studio.contract.check", str(single_ok)], cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

            list_bad = Path(tmp) / "bad.json"
            list_bad.write_text(json.dumps([{"def": "#/$defs/day_date", "value": "2027-01-11"}, {"def": "#/$defs/day_date", "value": canary}]), encoding="utf-8")
            res_bad = subprocess.run([sys.executable, "-m", "studio.contract.check", str(list_bad)], cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertEqual(res_bad.returncode, 1)
            self.assertNotIn(canary, res_bad.stdout)
            self.assertNotIn(canary, res_bad.stderr)

            empty_list = Path(tmp) / "empty.json"
            empty_list.write_text("[]", encoding="utf-8")
            res_empty = subprocess.run([sys.executable, "-m", "studio.contract.check", str(empty_list)], cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertEqual(res_empty.returncode, 1, res_empty.stdout + res_empty.stderr)
            out_empty = json.loads(res_empty.stdout)
            self.assertFalse(out_empty["ok"])
            self.assertEqual(out_empty["errors"], [{"path": "$", "code": "empty_list"}])

            for bad_ref in ("#/$defs", "#/$defs/press/properties"):
                with self.subTest(bad_ref=bad_ref):
                    self.assertEqual(validate({}, bad_ref), [{"path": "$", "code": "unknown_ref"}])
                    ref_file = Path(tmp) / "bad_ref.json"
                    ref_file.write_text(json.dumps({"def": bad_ref, "value": {}}), encoding="utf-8")
                    res_ref = subprocess.run(
                        [sys.executable, "-m", "studio.contract.check", str(ref_file)],
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(res_ref.returncode, 1, res_ref.stdout + res_ref.stderr)
                    out_ref = json.loads(res_ref.stdout)
                    self.assertFalse(out_ref["ok"])
                    self.assertEqual(
                        out_ref["errors"],
                        [{"def": bad_ref, "path": "$", "code": "unknown_ref"}],
                    )

    def test_h22_contract_additions_and_removals(self) -> None:
        # usual_run requires from and to
        run_ok = {"period": "term-2027-1", "weekday": "mon", "run": "mon-r10", "van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10", "from": "2027-01-04", "to": None}
        run_bad = copy.deepcopy(run_ok)
        del run_bad["from"]
        self.assertEqual(validate(run_ok, "#/$defs/usual_run"), [])
        self.assertTrue(validate(run_bad, "#/$defs/usual_run"))

        # run_set of kind usual requires period, weekday, and date
        rs_ok = _envelope("run_set", {"run": "mon-r10", "kind": "usual", "date": "2027-03-08", "period": "term-2027-1", "weekday": "mon", "van": "v2", "way": "home", "leaves": "16:20", "ends": "16:40"}, {"van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False})
        rs_bad = copy.deepcopy(rs_ok)
        del rs_bad["input"]["period"]
        self.assertEqual(validate(rs_ok, "#/$defs/press"), [])
        self.assertTrue(validate(rs_bad, "#/$defs/press"))

        # optional at on run_entry, issue_entry, usual_ride, ride_set
        ent = {"child": "c11", "run": "tue-r01", "stop": "pl01", "receive": {"kind": "alone"}, "at": "13:30"}
        self.assertEqual(validate(ent, "#/$defs/issue_entry"), [])
        ent_null = dict(ent, at=None)
        self.assertEqual(validate(ent_null, "#/$defs/issue_entry"), [])
        ent_bad = dict(ent, at="bad")
        self.assertTrue(validate(ent_bad, "#/$defs/issue_entry"))

        # closed_day uses state: closed | open | undecided; day_closed accepts closed | open
        self.assertEqual(validate({"date": "2027-05-05", "kind": "public_holiday", "state": "undecided"}, "#/$defs/closed_day"), [])
        self.assertTrue(validate({"date": "2027-05-05", "kind": "public_holiday", "confirmed": True}, "#/$defs/closed_day"))
        self.assertEqual(validate(_envelope("day_closed", {"date": "2027-05-05", "state": "open"}, "undecided"), "#/$defs/press"), [])
        self.assertTrue(validate(_envelope("day_closed", {"date": "2027-05-05", "state": "undecided"}, None), "#/$defs/press"))

        # academy H22 fixtures: two of one name on same van/weekday (one with tell, one without), multi-school at times, confirmed + undecided holiday
        tue_v1_runs = {r["run"] for r in self.academy["runs"] if r["period"] == "term-2027-1" and r["weekday"] == "tue" and r["van"] == "v1"}
        cmap = {c["child"]: c for c in self.academy["children"]}
        tue_v1_stars = [u["child"] for u in self.academy["usual_rides"] if u["period"] == "term-2027-1" and u["run"] in tue_v1_runs and cmap[u["child"]]["label"] == "별이"]
        tells = [cmap[cid]["tell"] for cid in set(tue_v1_stars)]
        self.assertTrue(any(t is not None for t in tells))
        self.assertTrue(any(t is None for t in tells))
        at_times = [u["at"] for u in self.academy["usual_rides"] if u["period"] == "term-2027-1" and u["run"] == "tue-r01" and u.get("at")]
        self.assertEqual(len(set(at_times)), 2)
        states = {cd["state"] for cd in self.academy["closed_days"] if cd["kind"] == "public_holiday"}
        self.assertTrue({"closed", "undecided"}.issubset(states))

        # cases/text.json validates against text_case_file with >= 12 cases
        text_doc = json.loads((ROOT / "studio" / "contract" / "cases" / "text.json").read_text(encoding="utf-8"))
        self.assertEqual(validate(text_doc, "#/$defs/text_case_file"), [])
        self.assertGreaterEqual(len(text_doc["cases"]), 12)
        self.assertEqual(len({c["id"] for c in text_doc["cases"]}), len(text_doc["cases"]))

    def test_readme_line_limit(self) -> None:
        lines = README_PATH.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 80)

    def test_h57_schema_cache_compiles_all_defs_in_init(self) -> None:
        from studio.contract.check import _SchemaCache, load_schema

        schema = load_schema()
        cache = _SchemaCache(schema)
        self.assertEqual(cache.schema_errors, [])
        self.assertIn("#", cache.compiled_refs)
        for name in schema["$defs"]:
            esc = name.replace("~", "~0").replace("/", "~1")
            self.assertIn(f"#/$defs/{esc}", cache.compiled_refs)

    def test_rejects_impossible_calendar_dates(self) -> None:
        for bad in ("2027-02-31", "2027-02-29", "2027-04-31", "2027-06-31", "2027-09-31", "2027-11-31"):
            with self.subTest(bad_date=bad):
                errs = validate(bad, "#/$defs/day_date")
                self.assertEqual(errs, [{"path": "$", "code": "invalid_date"}])
                self.assertNotIn(bad, json.dumps(errs))
        for good in ("2024-02-29", "2027-02-28", "2027-01-31", "2027-12-31"):
            with self.subTest(good_date=good):
                self.assertEqual(validate(good, "#/$defs/day_date"), [])

        bad_ts = "2027-02-31T09:00:00+09:00"
        errs_ts = validate(bad_ts, "#/$defs/timestamp")
        self.assertEqual(errs_ts, [{"path": "$", "code": "invalid_timestamp"}])
        self.assertNotIn(bad_ts, json.dumps(errs_ts))
        self.assertEqual(validate("2024-02-29T09:00:00+09:00", "#/$defs/timestamp"), [])
        self.assertEqual(validate("2027-02-08T12:00:00.123456789Z", "#/$defs/timestamp"), [])

        press_bad = _envelope("child_absent", {"child": "c01", "date": "2027-02-31"}, "none")
        self.assertEqual(validate(press_bad, "#/$defs/press"), [{"path": "$.input.date", "code": "invalid_date"}])


if __name__ == "__main__":
    unittest.main()
