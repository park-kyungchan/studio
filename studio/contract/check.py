"""Standard-library validator for studio/contract/api.schema.json.

Supports exactly the JSON Schema 2020-12 keywords used by api.schema.json.
Unknown keywords are reported as errors, never ignored.
Errors never include instance values.
"""

from __future__ import annotations

from datetime import date
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).with_name("api.schema.json")

SUPPORTED_KEYWORDS: frozenset[str] = frozenset(
    {
        "$schema",
        "$id",
        "$defs",
        "$ref",
        "title",
        "description",
        "x-personal",
        "type",
        "const",
        "enum",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minLength",
        "maxLength",
        "pattern",
        "minimum",
        "maximum",
        "oneOf",
        "anyOf",
    }
)

_DISCRIMINATORS = ("action", "result", "operation", "kind")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}
_DEFAULT_CACHE: tuple[tuple[int, int], _SchemaCache] | None = None
_CACHE_BY_ID: dict[int, _SchemaCache] = {}
_CACHE_MAX = 8


def load_schema(path: Path | None = None) -> dict[str, Any]:
    target = path or SCHEMA_PATH
    with target.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("schema root must be an object")
    return data


def _err(path: str, code: str) -> dict[str, str]:
    return {"path": path, "code": code}


def _join(base: str, segment: str | int) -> str:
    if isinstance(segment, int):
        return f"{base}[{segment}]"
    if _IDENT_RE.fullmatch(segment):
        return f"{base}.{segment}"
    escaped = segment.replace("\\", "\\\\").replace('"', '\\"')
    return f'{base}["{escaped}"]'


def _format_stack(stack: list[str | int]) -> str:
    out = "$"
    for seg in stack:
        out = _join(out, seg)
    return out


def _json_equal(a: Any, b: Any) -> bool:
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def _is_type(value: Any, type_name: str) -> bool:
    if type_name == "null":
        return value is None
    if type_name == "boolean":
        return type(value) is bool
    if type_name == "integer":
        return type(value) is int
    if type_name == "number":
        return type(value) in (int, float)
    if type_name == "string":
        return type(value) is str
    if type_name == "array":
        return type(value) is list
    if type_name == "object":
        return type(value) is dict
    return False


def _compile_pattern(pattern: str) -> re.Pattern[str]:
    cached = _PATTERN_CACHE.get(pattern)
    if cached is not None:
        return cached
    adjusted = pattern
    if adjusted.startswith("^"):
        adjusted = r"\A" + adjusted[1:]
    if adjusted.endswith("$") and not adjusted.endswith(r"\$"):
        adjusted = adjusted[:-1] + r"\Z"
    compiled = re.compile(adjusted)
    _PATTERN_CACHE[pattern] = compiled
    return compiled


def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any] | None:
    if ref == "#":
        return root
    if not ref.startswith("#/$defs/"):
        return None
    parts = ref[len("#/$defs/") :].split("/")
    if len(parts) != 1 or not parts[0]:
        return None
    name = parts[0].replace("~1", "/").replace("~0", "~")
    defs = root.get("$defs")
    if not isinstance(defs, dict) or name not in defs:
        return None
    node = defs[name]
    return node if isinstance(node, dict) else None


def check_schema(schema: Any, path: str = "$") -> list[dict[str, str]]:
    """Verify a schema uses only SUPPORTED_KEYWORDS and valid keyword shapes."""
    errors: list[dict[str, str]] = []
    if not isinstance(schema, dict):
        return [_err(path, "schema_not_object")]

    for key, val in schema.items():
        if key not in SUPPORTED_KEYWORDS:
            errors.append(_err(_join(path, key), "unknown_keyword"))
            continue
        if key == "$defs":
            if not isinstance(val, dict):
                errors.append(_err(_join(path, key), "bad_defs"))
            else:
                for def_name, subschema in val.items():
                    errors.extend(check_schema(subschema, _join(_join(path, "$defs"), def_name)))
        elif key == "properties":
            if not isinstance(val, dict):
                errors.append(_err(_join(path, key), "bad_properties"))
            else:
                for prop_name, subschema in val.items():
                    errors.extend(
                        check_schema(subschema, _join(_join(path, "properties"), prop_name))
                    )
        elif key == "items":
            errors.extend(check_schema(val, _join(path, "items")))
        elif key in ("oneOf", "anyOf"):
            if not isinstance(val, list) or not val:
                errors.append(
                    _err(_join(path, key), "bad_one_of" if key == "oneOf" else "bad_any_of")
                )
            else:
                for idx, branch in enumerate(val):
                    errors.extend(check_schema(branch, _join(_join(path, key), idx)))
        elif key == "x-personal":
            if val is not True:
                errors.append(_err(_join(path, key), "bad_x_personal"))
        elif key == "additionalProperties":
            if val is not False:
                errors.append(_err(_join(path, key), "bad_additional_properties"))
        elif key == "pattern":
            if not isinstance(val, str):
                errors.append(_err(_join(path, key), "bad_pattern"))
            else:
                try:
                    _compile_pattern(val)
                except re.error:
                    errors.append(_err(_join(path, key), "bad_pattern"))
        elif key == "type":
            if not isinstance(val, str) or val not in {
                "null",
                "boolean",
                "integer",
                "number",
                "string",
                "array",
                "object",
            }:
                errors.append(_err(_join(path, key), "bad_type"))
    return errors


def _branch_const_value(
    branch: dict[str, Any], root: dict[str, Any], field: str
) -> tuple[bool, Any]:
    target = branch
    if "$ref" in target:
        resolved = _resolve_ref(target["$ref"], root)
        if resolved is None:
            return False, None
        target = resolved
    props = target.get("properties")
    if not isinstance(props, dict) or field not in props:
        return False, None
    prop = props[field]
    if isinstance(prop, dict) and "const" in prop:
        return True, prop["const"]
    return False, None


def _validate_node(
    value: Any,
    schema: dict[str, Any],
    root: dict[str, Any],
    path: str,
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []

    for key in schema:
        if key not in SUPPORTED_KEYWORDS:
            errors.append(_err(path, "unknown_keyword"))
            return errors

    if "x-personal" in schema and schema["x-personal"] is not True:
        errors.append(_err(path, "bad_x_personal"))
        return errors

    if "$ref" in schema:
        ref = schema["$ref"]
        if not isinstance(ref, str):
            errors.append(_err(path, "bad_ref"))
            return errors
        target = _resolve_ref(ref, root)
        if target is None:
            errors.append(_err(path, "unknown_ref"))
            return errors
        errors.extend(_validate_node(value, target, root, path))

    if "type" in schema:
        expected_type = schema["type"]
        if not isinstance(expected_type, str):
            errors.append(_err(path, "bad_type"))
            return errors
        if not _is_type(value, expected_type):
            errors.append(_err(path, "type"))
            return errors

    if "const" in schema:
        if not _json_equal(value, schema["const"]):
            errors.append(_err(path, "const"))

    if "enum" in schema:
        choices = schema["enum"]
        if not isinstance(choices, list):
            errors.append(_err(path, "bad_enum"))
        elif not any(_json_equal(value, c) for c in choices):
            errors.append(_err(path, "enum"))

    if type(value) is str:
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(_err(path, "min_length"))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(_err(path, "max_length"))
        if "pattern" in schema:
            pat = schema["pattern"]
            if not isinstance(pat, str):
                errors.append(_err(path, "bad_pattern"))
            elif _compile_pattern(pat).search(value) is None:
                errors.append(_err(path, "pattern"))

    if type(value) in (int, float):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(_err(path, "minimum"))
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(_err(path, "maximum"))

    if type(value) is list:
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(_err(path, "min_items"))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(_err(path, "max_items"))
        if schema.get("uniqueItems") is True:
            for i in range(len(value)):
                for j in range(i + 1, len(value)):
                    if _json_equal(value[i], value[j]):
                        errors.append(_err(_join(path, j), "unique_items"))
                        break
        if "items" in schema:
            item_schema = schema["items"]
            if not isinstance(item_schema, dict):
                errors.append(_err(path, "bad_items"))
            else:
                for idx, item in enumerate(value):
                    errors.extend(_validate_node(item, item_schema, root, _join(path, idx)))

    if type(value) is dict:
        props = schema.get("properties")
        req = schema.get("required")
        if req is not None:
            if not isinstance(req, list):
                errors.append(_err(path, "bad_required"))
            else:
                for name in req:
                    if name not in value:
                        errors.append(_err(_join(path, name), "required"))
        if props is not None:
            if not isinstance(props, dict):
                errors.append(_err(path, "bad_properties"))
            else:
                for name, prop_schema in props.items():
                    if name in value:
                        errors.extend(
                            _validate_node(value[name], prop_schema, root, _join(path, name))
                        )
        if "additionalProperties" in schema:
            if schema["additionalProperties"] is not False:
                errors.append(_err(path, "bad_additional_properties"))
            else:
                allowed = set(props.keys()) if isinstance(props, dict) else set()
                for name in value:
                    if name not in allowed:
                        errors.append(_err(_join(path, name), "additional_property"))

    if "oneOf" in schema:
        branches = schema["oneOf"]
        if not isinstance(branches, list) or not branches:
            errors.append(_err(path, "bad_one_of"))
        else:
            branch_errors = [_validate_node(value, br, root, path) for br in branches]
            valid_count = sum(1 for errs in branch_errors if not errs)
            if valid_count == 0:
                matched_errors: list[dict[str, str]] | None = None
                if isinstance(value, dict):
                    for field in _DISCRIMINATORS:
                        if field in value:
                            matches = []
                            for idx, br in enumerate(branches):
                                has_const, expected = _branch_const_value(br, root, field)
                                if has_const and _json_equal(value[field], expected):
                                    matches.append(idx)
                            if len(matches) == 1:
                                matched_errors = branch_errors[matches[0]]
                                break
                if matched_errors is not None:
                    errors.extend(matched_errors)
                else:
                    errors.append(_err(path, "one_of_no_match"))
            elif valid_count > 1:
                errors.append(_err(path, "one_of_multiple"))

    if "anyOf" in schema:
        branches = schema["anyOf"]
        if not isinstance(branches, list) or not branches:
            errors.append(_err(path, "bad_any_of"))
        elif not any(not _validate_node(value, br, root, path) for br in branches):
            errors.append(_err(path, "any_of_no_match"))

    return errors


def validate_with_schema(
    value: Any,
    subschema: dict[str, Any],
    *,
    root_schema: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Validate a value against an arbitrary schema dict; unknown keywords fail."""
    root = root_schema if root_schema is not None else subschema
    schema_errors = check_schema(subschema)
    if root is not subschema:
        schema_errors.extend(check_schema(root))
    if schema_errors:
        return schema_errors
    return _validate_node(value, subschema, root, "$")


def _const_key(value: Any) -> tuple[bool, Any] | None:
    if value is None or type(value) in (str, int, float, bool):
        return (type(value) is bool, value)
    return None


class _Node:
    """Pre-compiled validator node with all $refs, regexes, sets, and discriminators resolved."""

    __slots__ = (
        "ref_target",
        "type_check",
        "has_const",
        "const_val",
        "enum_set",
        "enum_list",
        "bad_enum",
        "min_len",
        "max_len",
        "pattern",
        "bad_pattern",
        "minimum",
        "maximum",
        "min_items",
        "max_items",
        "unique_items",
        "items",
        "bad_items",
        "required",
        "bad_required",
        "properties",
        "bad_properties",
        "no_extra",
        "bad_additional",
        "allowed_keys",
        "one_of",
        "one_of_disc",
        "one_of_raw",
        "bad_one_of",
        "any_of",
        "bad_any_of",
        "bad_ref",
        "unknown_ref",
        "bad_type",
        "date_check",
    )

    def __init__(self) -> None:
        self.ref_target: _Node | None = None
        self.type_check: str | None = None
        self.date_check: str | None = None
        self.has_const = False
        self.const_val: Any = None
        self.enum_set: frozenset[tuple[bool, Any]] | None = None
        self.enum_list: list[Any] | None = None
        self.bad_enum = False
        self.min_len: int | None = None
        self.max_len: int | None = None
        self.pattern: re.Pattern[str] | None = None
        self.bad_pattern = False
        self.minimum: int | float | None = None
        self.maximum: int | float | None = None
        self.min_items: int | None = None
        self.max_items: int | None = None
        self.unique_items = False
        self.items: _Node | None = None
        self.bad_items = False
        self.required: tuple[str, ...] | None = None
        self.bad_required = False
        self.properties: tuple[tuple[str, _Node], ...] | None = None
        self.bad_properties = False
        self.no_extra = False
        self.bad_additional = False
        self.allowed_keys: frozenset[str] = frozenset()
        self.one_of: tuple[_Node, ...] | None = None
        self.one_of_disc: tuple[str, dict[tuple[bool, Any], _Node]] | None = None
        self.one_of_raw: list[dict[str, Any]] | None = None
        self.bad_one_of = False
        self.any_of: tuple[_Node, ...] | None = None
        self.bad_any_of = False
        self.bad_ref = False
        self.unknown_ref = False
        self.bad_type = False


_META_KEYS = frozenset({"$ref", "title", "description", "x-personal"})


class _SchemaCache:
    """Pre-checked schema with compiled _Node graphs and cached $ref resolutions."""

    __slots__ = ("root", "schema_errors", "refs", "compiled_refs")

    def __init__(self, root: dict[str, Any]) -> None:
        self.root = root
        self.schema_errors = check_schema(root)
        self.refs: dict[str, dict[str, Any] | None] = {}
        self.compiled_refs: dict[str, _Node | None] = {}
        if not self.schema_errors:
            for name in root.get("$defs") or ():
                self.compile_ref(f"#/$defs/{name.replace('~', '~0').replace('/', '~1')}")
            self.compile_ref("#")

    def resolve_ref(self, ref: str) -> dict[str, Any] | None:
        if ref in self.refs:
            return self.refs[ref]
        target = _resolve_ref(ref, self.root)
        self.refs[ref] = target
        return target

    def compile_ref(self, ref: str) -> _Node | None:
        if ref in self.compiled_refs:
            return self.compiled_refs[ref]
        target = self.resolve_ref(ref)
        if target is None:
            self.compiled_refs[ref] = None
            return None
        node = _Node()
        self.compiled_refs[ref] = node
        self._populate_node(node, target)
        if ref == "#/$defs/day_date":
            node.date_check = "date"
        elif ref == "#/$defs/timestamp":
            node.date_check = "timestamp"
        return node

    def _compile_sub(self, schema: dict[str, Any]) -> _Node:
        if "$ref" in schema and isinstance(schema["$ref"], str):
            if all(k in _META_KEYS for k in schema):
                target = self.compile_ref(schema["$ref"])
                if target is not None:
                    return target
        node = _Node()
        self._populate_node(node, schema)
        return node

    def _populate_node(self, node: _Node, schema: dict[str, Any]) -> None:
        if "$ref" in schema:
            ref = schema["$ref"]
            if not isinstance(ref, str):
                node.bad_ref = True
                return
            target = self.compile_ref(ref)
            if target is None:
                node.unknown_ref = True
                return
            node.ref_target = target

        if "type" in schema:
            et = schema["type"]
            if not isinstance(et, str):
                node.bad_type = True
                return
            node.type_check = et

        if "const" in schema:
            node.has_const = True
            node.const_val = schema["const"]

        if "enum" in schema:
            choices = schema["enum"]
            if not isinstance(choices, list):
                node.bad_enum = True
            else:
                cks: list[tuple[bool, Any]] = []
                all_hashable = True
                for c in choices:
                    ck = _const_key(c)
                    if ck is None:
                        all_hashable = False
                        break
                    cks.append(ck)
                if all_hashable:
                    node.enum_set = frozenset(cks)
                else:
                    node.enum_list = choices

        if "minLength" in schema:
            node.min_len = schema["minLength"]
        if "maxLength" in schema:
            node.max_len = schema["maxLength"]
        if "pattern" in schema:
            pat = schema["pattern"]
            if not isinstance(pat, str):
                node.bad_pattern = True
            else:
                node.pattern = _compile_pattern(pat)

        if "minimum" in schema:
            node.minimum = schema["minimum"]
        if "maximum" in schema:
            node.maximum = schema["maximum"]

        if "minItems" in schema:
            node.min_items = schema["minItems"]
        if "maxItems" in schema:
            node.max_items = schema["maxItems"]
        if schema.get("uniqueItems") is True:
            node.unique_items = True
        if "items" in schema:
            item_s = schema["items"]
            if not isinstance(item_s, dict):
                node.bad_items = True
            else:
                node.items = self._compile_sub(item_s)

        if "required" in schema:
            req = schema["required"]
            if not isinstance(req, list):
                node.bad_required = True
            else:
                node.required = tuple(req)

        if "properties" in schema:
            props = schema["properties"]
            if not isinstance(props, dict):
                node.bad_properties = True
            else:
                node.properties = tuple((k, self._compile_sub(v)) for k, v in props.items())
                node.allowed_keys = frozenset(props.keys())

        if "additionalProperties" in schema:
            if schema["additionalProperties"] is not False:
                node.bad_additional = True
            else:
                node.no_extra = True

        if "oneOf" in schema:
            branches = schema["oneOf"]
            if not isinstance(branches, list) or not branches:
                node.bad_one_of = True
            else:
                compiled_br = tuple(self._compile_sub(br) for br in branches)
                node.one_of = compiled_br
                node.one_of_raw = branches
                for field in _DISCRIMINATORS:
                    mapping: dict[tuple[bool, Any], _Node] = {}
                    ok = True
                    for raw_br, c_br in zip(branches, compiled_br):
                        has_const, expected = _branch_const_value(raw_br, self.root, field)
                        if not has_const:
                            ok = False
                            break
                        ck = _const_key(expected)
                        if ck is None or ck in mapping:
                            ok = False
                            break
                        mapping[ck] = c_br
                    if ok and mapping:
                        node.one_of_disc = (field, mapping)
                        break

        if "anyOf" in schema:
            branches = schema["anyOf"]
            if not isinstance(branches, list) or not branches:
                node.bad_any_of = True
            else:
                node.any_of = tuple(self._compile_sub(br) for br in branches)


def get_schema_cache(schema: dict[str, Any] | None = None) -> _SchemaCache:
    """Return a cached _SchemaCache for schema (or the default api.schema.json)."""
    global _DEFAULT_CACHE
    if schema is None:
        st = SCHEMA_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
        if _DEFAULT_CACHE is not None and _DEFAULT_CACHE[0] == sig:
            return _DEFAULT_CACHE[1]
        loaded = load_schema()
        cache = _SchemaCache(loaded)
        _DEFAULT_CACHE = (sig, cache)
        return cache
    sid = id(schema)
    existing = _CACHE_BY_ID.get(sid)
    if existing is not None and existing.root is schema:
        return existing
    if len(_CACHE_BY_ID) >= _CACHE_MAX:
        _CACHE_BY_ID.pop(next(iter(_CACHE_BY_ID)))
    cache = _SchemaCache(schema)
    _CACHE_BY_ID[sid] = cache
    return cache


def _validate_compiled(
    value: Any,
    node: _Node,
    cache: _SchemaCache,
    stack: list[str | int],
    errors: list[dict[str, str]] | None,
) -> bool:
    """Validate value against a pre-compiled _Node. Returns True iff valid."""
    collect = errors is not None

    def fail(code: str, extra: str | int | None = None) -> bool:
        if collect:
            assert errors is not None
            if extra is not None:
                stack.append(extra)
                errors.append(_err(_format_stack(stack), code))
                stack.pop()
            else:
                errors.append(_err(_format_stack(stack), code))
        return False

    ok = True
    if node.bad_ref:
        return fail("bad_ref")
    if node.unknown_ref:
        return fail("unknown_ref")
    if node.ref_target is not None:
        if not _validate_compiled(value, node.ref_target, cache, stack, errors):
            if not collect:
                return False
            ok = False

    if node.bad_type:
        return fail("bad_type")
    if node.type_check is not None and not _is_type(value, node.type_check):
        return fail("type")

    if node.has_const and not _json_equal(value, node.const_val):
        if not collect:
            return False
        fail("const")
        ok = False

    if node.bad_enum:
        if not collect:
            return False
        fail("bad_enum")
        ok = False
    elif node.enum_set is not None:
        ck = _const_key(value)
        if ck is None or ck not in node.enum_set:
            if not collect:
                return False
            fail("enum")
            ok = False
    elif node.enum_list is not None:
        if not any(_json_equal(value, c) for c in node.enum_list):
            if not collect:
                return False
            fail("enum")
            ok = False

    vt = type(value)
    if vt is str:
        if node.min_len is not None and len(value) < node.min_len:
            if not collect:
                return False
            fail("min_length")
            ok = False
        if node.max_len is not None and len(value) > node.max_len:
            if not collect:
                return False
            fail("max_length")
            ok = False
        if node.bad_pattern:
            if not collect:
                return False
            fail("bad_pattern")
            ok = False
        elif node.pattern is not None and node.pattern.search(value) is None:
            if not collect:
                return False
            fail("pattern")
            ok = False
        elif node.date_check is not None:
            try:
                date.fromisoformat(value[:10])
            except ValueError:
                if not collect:
                    return False
                fail("invalid_date" if node.date_check == "date" else "invalid_timestamp")
                ok = False

    elif vt is int or vt is float:
        if node.minimum is not None and value < node.minimum:
            if not collect:
                return False
            fail("minimum")
            ok = False
        if node.maximum is not None and value > node.maximum:
            if not collect:
                return False
            fail("maximum")
            ok = False

    elif vt is list:
        n = len(value)
        if node.min_items is not None and n < node.min_items:
            if not collect:
                return False
            fail("min_items")
            ok = False
        if node.max_items is not None and n > node.max_items:
            if not collect:
                return False
            fail("max_items")
            ok = False
        if node.unique_items and n > 1:
            for i in range(n):
                vi = value[i]
                for j in range(i + 1, n):
                    if _json_equal(vi, value[j]):
                        if not collect:
                            return False
                        fail("unique_items", j)
                        ok = False
                        break
        if node.bad_items:
            if not collect:
                return False
            fail("bad_items")
            ok = False
        elif node.items is not None:
            item_node = node.items
            for idx in range(n):
                stack.append(idx)
                if not _validate_compiled(value[idx], item_node, cache, stack, errors):
                    stack.pop()
                    if not collect:
                        return False
                    ok = False
                else:
                    stack.pop()

    elif vt is dict:
        if node.bad_required:
            if not collect:
                return False
            fail("bad_required")
            ok = False
        elif node.required is not None:
            for name in node.required:
                if name not in value:
                    if not collect:
                        return False
                    fail("required", name)
                    ok = False
        if node.bad_properties:
            if not collect:
                return False
            fail("bad_properties")
            ok = False
        elif node.properties is not None:
            for name, prop_node in node.properties:
                if name in value:
                    stack.append(name)
                    if not _validate_compiled(value[name], prop_node, cache, stack, errors):
                        stack.pop()
                        if not collect:
                            return False
                        ok = False
                    else:
                        stack.pop()
        if node.bad_additional:
            if not collect:
                return False
            fail("bad_additional_properties")
            ok = False
        elif node.no_extra:
            allowed = node.allowed_keys
            for name in value:
                if name not in allowed:
                    if not collect:
                        return False
                    fail("additional_property", name)
                    ok = False

    if node.bad_one_of:
        if not collect:
            return False
        fail("bad_one_of")
        ok = False
    elif node.one_of is not None:
        if node.one_of_disc is not None and vt is dict:
            field, mapping = node.one_of_disc
            ck = _const_key(value[field]) if field in value else None
            target_br = mapping.get(ck) if ck is not None else None
            if target_br is not None:
                if not _validate_compiled(value, target_br, cache, stack, errors):
                    if not collect:
                        return False
                    ok = False
            else:
                if not collect:
                    return False
                fail("one_of_no_match")
                ok = False
        else:
            valid_count = 0
            for br in node.one_of:
                if _validate_compiled(value, br, cache, stack, None):
                    valid_count += 1
                    if valid_count > 1:
                        break
            if valid_count == 0:
                if not collect:
                    return False
                matched_br: _Node | None = None
                if vt is dict and node.one_of_raw is not None:
                    for field in _DISCRIMINATORS:
                        if field in value:
                            matches = []
                            for raw_br, c_br in zip(node.one_of_raw, node.one_of):
                                has_const, expected = _branch_const_value(raw_br, cache.root, field)
                                if has_const and _json_equal(value[field], expected):
                                    matches.append(c_br)
                            if len(matches) == 1:
                                matched_br = matches[0]
                                break
                if matched_br is not None:
                    _validate_compiled(value, matched_br, cache, stack, errors)
                else:
                    fail("one_of_no_match")
                ok = False
            elif valid_count > 1:
                if not collect:
                    return False
                fail("one_of_multiple")
                ok = False

    if node.bad_any_of:
        if not collect:
            return False
        fail("bad_any_of")
        ok = False
    elif node.any_of is not None:
        if not any(_validate_compiled(value, br, cache, stack, None) for br in node.any_of):
            if not collect:
                return False
            fail("any_of_no_match")
            ok = False

    return ok


def validate(
    value: Any,
    ref: str = "#",
    *,
    schema: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Validate value against a definition ref (e.g. '#/$defs/press') in api.schema.json."""
    cache = get_schema_cache(schema)
    if cache.schema_errors:
        return list(cache.schema_errors)
    target = cache.compile_ref(ref)
    if target is None:
        return [_err("$", "unknown_ref")]
    errors: list[dict[str, str]] = []
    _validate_compiled(value, target, cache, [], errors)
    return errors


def _check_entry(entry: Any, schema: dict[str, Any], index: int | None) -> list[dict[str, Any]]:
    if not isinstance(entry, dict) or set(entry.keys()) != {"def", "value"}:
        item: dict[str, Any] = {"path": "$", "code": "bad_entry"}
        if index is not None:
            item["index"] = index
        return [item]
    ref = entry["def"]
    if not isinstance(ref, str):
        item = {"path": "$.def", "code": "type"}
        if index is not None:
            item["index"] = index
        return [item]
    errs = validate(entry["value"], ref, schema=schema)
    out: list[dict[str, Any]] = []
    for err in errs:
        rec: dict[str, Any] = {"def": ref, "path": err["path"], "code": err["code"]}
        if index is not None:
            rec["index"] = index
        out.append(rec)
    return out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python3 -m studio.contract.check <file.json>", file=sys.stderr)
        return 1
    file_path = Path(args[0])
    try:
        with file_path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except OSError:
        print(json.dumps([{"path": "$", "code": "file_error"}]))
        return 1
    except json.JSONDecodeError:
        print(json.dumps([{"path": "$", "code": "invalid_json"}]))
        return 1

    try:
        schema = load_schema()
    except (OSError, json.JSONDecodeError, ValueError):
        print(json.dumps([{"path": "$", "code": "schema_error"}]))
        return 1

    if isinstance(payload, list):
        if not payload:
            errors = [{"path": "$", "code": "empty_list"}]
        else:
            errors = []
            for idx, entry in enumerate(payload):
                errors.extend(_check_entry(entry, schema, idx))
    else:
        errors = _check_entry(payload, schema, None)

    print(json.dumps({"ok": not errors, "errors": errors}, ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
