"""Standard-library player for studio/contract/cases/*.json.

Plays executable contract cases against any object implementing:
    reset(academy, now)
    at(time)
    request(device, method, path, body)
    restore(time)
    host(act)  # required when a case contains a host step

Also provides HttpAdapter for --url http://127.0.0.1:<port>. Refuses any host
other than 127.0.0.1 and sends X-Contract: 2 on API requests. Reports failures
by case id, step index, path, and code only, never instance values or names.
"""

from __future__ import annotations

import argparse
import copy
import inspect
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from studio.contract.check import _json_equal, load_schema, validate

CONTRACT_DIR = Path(__file__).resolve().parent
DEFAULT_CASES_DIR = CONTRACT_DIR / "cases"

_SEGMENT_RE = re.compile(
    r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\*|[0-9]+|\?([A-Za-z_][A-Za-z0-9_]*)=([^\]]+))\]"
)
_TIMESTAMP_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
    r"T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]+)?"
    r"(Z|[+-](0[0-9]|1[0-4]):[0-5][0-9])$"
)
_PATH_VAR_RE = re.compile(r"\{([A-Za-z0-9_-]{1,40})\}")


def _schema_refs_for(method: str, path: str) -> tuple[str | None, str | None]:
    base = path.split("?", 1)[0]
    if method == "POST" and base == "/api/press":
        return "#/$defs/press", "#/$defs/press_answer"
    if method == "POST" and base == "/api/held":
        return "#/$defs/held_request", "#/$defs/held_answer"
    if method == "GET":
        if base == "/api/session":
            return None, "#/$defs/session_answer"
        if base.startswith("/api/day/"):
            return None, "#/$defs/day_answer"
        if base == "/api/changes":
            return None, "#/$defs/changes_answer"
        if base.startswith("/api/usual/"):
            return None, "#/$defs/usual_answer"
        if base == "/api/periods":
            return None, "#/$defs/periods_answer"
        if base == "/api/keep":
            return None, "#/$defs/keep_answer"
        if base == "/api/devices":
            return None, "#/$defs/devices_answer"
        if base == "/api/enrolments":
            return None, "#/$defs/enrolments_answer"
    return None, None


def _parse_moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or _TIMESTAMP_RE.match(value) is None:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _value_equal(a: Any, b: Any) -> bool:
    da = _parse_moment(a)
    db = _parse_moment(b)
    if da is not None and db is not None:
        return da == db
    return _json_equal(a, b)


def _parse_filter_scalar(raw: str) -> Any:
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"-?[0-9]+", raw):
        return int(raw)
    return raw


def _parse_path(path: str) -> list[tuple[str, Any]]:
    if not path.startswith("$"):
        raise ValueError("path must start with $")
    tokens: list[tuple[str, Any]] = []
    pos = 1
    while pos < len(path):
        m = _SEGMENT_RE.match(path, pos)
        if m is None:
            raise ValueError("bad path syntax")
        field, bracket, filt_key, filt_raw = m.groups()
        if field is not None:
            tokens.append(("field", field))
        elif bracket == "*":
            tokens.append(("wildcard", None))
        elif filt_key is not None:
            tokens.append(("filter", (filt_key, _parse_filter_scalar(filt_raw))))
        else:
            tokens.append(("index", int(bracket)))
        pos = m.end()
    return tokens


def resolve_path(doc: Any, path: str) -> tuple[bool, Any]:
    """Resolve a case_path expression against doc.

    Returns (found, value). When a wildcard [*] is used, value is a list of
    matching values gathered from all array elements.
    """
    try:
        tokens = _parse_path(path)
    except ValueError:
        return False, None

    current: list[Any] = [doc]
    multi = False
    for kind, arg in tokens:
        nxt: list[Any] = []
        if kind == "field":
            for node in current:
                if isinstance(node, dict) and arg in node:
                    nxt.append(node[arg])
        elif kind == "index":
            for node in current:
                if isinstance(node, list) and 0 <= arg < len(node):
                    nxt.append(node[arg])
        elif kind == "wildcard":
            multi = True
            for node in current:
                if isinstance(node, list):
                    nxt.extend(node)
        elif kind == "filter":
            fk, fv = arg
            for node in current:
                if isinstance(node, list):
                    for item in node:
                        if isinstance(item, dict) and fk in item and _value_equal(item[fk], fv):
                            nxt.append(item)
        if not nxt:
            if kind == "wildcard" and any(isinstance(node, list) for node in current):
                return True, []
            return False, None
        current = nxt

    if multi:
        return True, current
    return True, current[0]


def _set_path(doc: Any, path: str, value: Any) -> bool:
    """Assign value at a concrete field/index case_path inside doc."""
    try:
        tokens = _parse_path(path)
    except ValueError:
        return False
    if not tokens:
        return False
    node = doc
    for kind, arg in tokens[:-1]:
        if kind == "field":
            if not isinstance(node, dict) or arg not in node:
                return False
            node = node[arg]
        elif kind == "index":
            if not isinstance(node, list) or not (0 <= arg < len(node)):
                return False
            node = node[arg]
        elif kind == "filter":
            fk, fv = arg
            if not isinstance(node, list):
                return False
            matched = [
                item for item in node
                if isinstance(item, dict) and fk in item and _value_equal(item[fk], fv)
            ]
            if len(matched) != 1:
                return False
            node = matched[0]
        else:
            return False
    last_kind, last_arg = tokens[-1]
    if last_kind == "field" and isinstance(node, dict):
        node[last_arg] = copy.deepcopy(value)
        return True
    if last_kind == "index" and isinstance(node, list) and 0 <= last_arg < len(node):
        node[last_arg] = copy.deepcopy(value)
        return True
    return False


def _resolve_var(value: Any, saved: dict[str, Any] | None) -> tuple[bool, Any]:
    if isinstance(value, dict) and set(value.keys()) == {"$var"} and isinstance(value["$var"], str):
        name = value["$var"]
        if saved is None or name not in saved:
            return False, None
        return True, saved[name]
    return True, value


def _substitute_url_path(path: str, saved: dict[str, Any]) -> tuple[str | None, str | None]:
    missing: list[str] = []

    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in saved:
            missing.append(name)
            return match.group(0)
        raw = saved[name]
        return urllib.parse.quote(str(raw), safe="")

    out = _PATH_VAR_RE.sub(repl, path)
    if missing:
        return None, "missing_var"
    return out, None


def _apply_saves(doc: Any, saves: list[dict[str, Any]], saved: dict[str, Any]) -> dict[str, str] | None:
    for item in saves:
        found, value = resolve_path(doc, item["path"])
        if not found:
            return {"path": item["path"], "code": "save_missing"}
        saved[item["name"]] = copy.deepcopy(value)
    return None


def _apply_puts(body: Any, puts: list[dict[str, Any]], saved: dict[str, Any]) -> tuple[Any, dict[str, str] | None]:
    patched = copy.deepcopy(body)
    for item in puts:
        name = item["from"]
        if name not in saved:
            return None, {"path": item["to"], "code": "missing_var"}
        if not isinstance(patched, (dict, list)) or not _set_path(patched, item["to"], saved[name]):
            return None, {"path": item["to"], "code": "put_path"}
    return patched, None


def check_assertions(
    doc: Any,
    expects: list[dict[str, Any]],
    *,
    saved: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Check a list of case_assert items, returning failures without values."""
    failures: list[dict[str, str]] = []
    for assertion in expects:
        path = assertion["path"]
        found, value = resolve_path(doc, path)
        if "exists" in assertion:
            if bool(found) is not assertion["exists"]:
                failures.append({"path": path, "code": "exists"})
        elif "eq" in assertion:
            ok_var, needle = _resolve_var(assertion["eq"], saved)
            if not ok_var:
                failures.append({"path": path, "code": "missing_var"})
            elif not found or not _value_equal(value, needle):
                failures.append({"path": path, "code": "eq"})
        elif "ne" in assertion:
            ok_var, needle = _resolve_var(assertion["ne"], saved)
            if not ok_var:
                failures.append({"path": path, "code": "missing_var"})
            elif not found:
                failures.append({"path": path, "code": "missing"})
            elif _value_equal(value, needle):
                failures.append({"path": path, "code": "ne"})
        elif "contains" in assertion:
            ok_var, needle = _resolve_var(assertion["contains"], saved)
            if not ok_var:
                failures.append({"path": path, "code": "missing_var"})
            elif not found:
                failures.append({"path": path, "code": "missing"})
            elif isinstance(value, list):
                if not any(_value_equal(item, needle) for item in value):
                    failures.append({"path": path, "code": "contains"})
            elif isinstance(value, str) and isinstance(needle, str):
                if needle not in value:
                    failures.append({"path": path, "code": "contains"})
            else:
                failures.append({"path": path, "code": "type"})
        elif "not_contains" in assertion:
            ok_var, needle = _resolve_var(assertion["not_contains"], saved)
            if not ok_var:
                failures.append({"path": path, "code": "missing_var"})
            elif not found:
                failures.append({"path": path, "code": "missing"})
            elif isinstance(value, list):
                if any(_value_equal(item, needle) for item in value):
                    failures.append({"path": path, "code": "not_contains"})
            elif isinstance(value, str) and isinstance(needle, str):
                if needle in value:
                    failures.append({"path": path, "code": "not_contains"})
            else:
                failures.append({"path": path, "code": "type"})
        elif "len" in assertion:
            if not found or not isinstance(value, (list, dict, str)):
                failures.append({"path": path, "code": "len"})
            elif len(value) != assertion["len"]:
                failures.append({"path": path, "code": "len"})
        elif "one_of" in assertion:
            resolved_opts: list[Any] = []
            missing = False
            for opt in assertion["one_of"]:
                ok_var, rv = _resolve_var(opt, saved)
                if not ok_var:
                    missing = True
                    break
                resolved_opts.append(rv)
            if missing:
                failures.append({"path": path, "code": "missing_var"})
            elif not found or not any(_value_equal(value, opt) for opt in resolved_opts):
                failures.append({"path": path, "code": "one_of"})
    return failures


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


_UNSET: Any = object()


def _call_request(
    target: Any,
    device: str,
    method: str,
    path: str,
    body: Any,
    role: str | None = None,
    contract: Any = _UNSET,
) -> tuple[int, Any]:
    kwargs: dict[str, Any] = {}
    if role is not None and _accepts_kwarg(target.request, "role"):
        kwargs["role"] = role
    if contract is not _UNSET and _accepts_kwarg(target.request, "contract"):
        kwargs["contract"] = contract
    res = target.request(device, method, path, body, **kwargs)
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], int):
        return res[0], res[1]
    return 200, res


def _call_host(target: Any, act: dict[str, Any]) -> tuple[int, Any]:
    fn = getattr(target, "host", None)
    if fn is None:
        raise RuntimeError("target does not implement host(act)")
    res = fn(copy.deepcopy(act))
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], int):
        return res[0], res[1]
    return 200, res


def _fail(case_id: str, step_index: int, path: str, code: str) -> dict[str, Any]:
    return {"id": case_id, "ok": False, "step": step_index, "path": path, "code": code}


def _run_checked_request(
    target: Any,
    schema: dict[str, Any],
    case_id: str,
    step_index: int,
    device: str,
    method: str,
    path: str,
    body: Any,
    role: str | None,
    expected_status: int | None,
    expects: list[dict[str, Any]],
    *,
    saved: dict[str, Any] | None = None,
    saves: list[dict[str, Any]] | None = None,
    puts: list[dict[str, Any]] | None = None,
    contract: Any = _UNSET,
) -> tuple[dict[str, Any] | None, Any]:
    store = saved if saved is not None else {}
    resolved_path, path_err = _substitute_url_path(path, store)
    if path_err is not None or resolved_path is None:
        return _fail(case_id, step_index, "$.path", path_err or "missing_var"), None

    req_body = body
    if puts:
        req_body, put_err = _apply_puts(req_body, puts, store)
        if put_err is not None:
            return _fail(case_id, step_index, put_err["path"], put_err["code"]), None

    req_ref, ans_ref = _schema_refs_for(method, resolved_path)
    if req_ref is not None:
        errs = validate(req_body, req_ref, schema=schema)
        if errs:
            return _fail(case_id, step_index, errs[0]["path"], f"request_schema:{errs[0]['code']}"), None

    status, answer = _call_request(target, device, method, resolved_path, copy.deepcopy(req_body), role=role, contract=contract)

    if expected_status is not None and status != expected_status:
        return _fail(case_id, step_index, "$", f"http_status:{status}"), answer

    if expected_status is None and status >= 400:
        return _fail(case_id, step_index, "$", f"http_status:{status}"), answer

    if status >= 400:
        errs = validate(answer, "#/$defs/error_answer", schema=schema)
        if errs:
            return _fail(case_id, step_index, errs[0]["path"], f"answer_schema:{errs[0]['code']}"), answer
    elif ans_ref is not None:
        errs = validate(answer, ans_ref, schema=schema)
        if errs:
            return _fail(case_id, step_index, errs[0]["path"], f"answer_schema:{errs[0]['code']}"), answer

    if expects:
        assert_errs = check_assertions(answer, expects, saved=store)
        if assert_errs:
            return _fail(case_id, step_index, assert_errs[0]["path"], assert_errs[0]["code"]), answer

    if saves:
        save_err = _apply_saves(answer, saves, store)
        if save_err is not None:
            return _fail(case_id, step_index, save_err["path"], save_err["code"]), answer

    return None, answer


def play_case(
    target: Any,
    case: dict[str, Any],
    *,
    base_dir: Path = CONTRACT_DIR,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Play a single case spec against target, stopping at the first mismatch."""
    root_schema = schema if schema is not None else load_schema()
    case_id = case["id"]

    schema_errs = validate(case, "#/$defs/case_spec", schema=root_schema)
    if schema_errs:
        return _fail(case_id, -1, schema_errs[0]["path"], f"case_schema:{schema_errs[0]['code']}")

    prev_moment = _parse_moment(case["start"]["time"])
    if prev_moment is None:
        return _fail(case_id, -1, "$.start.time", "bad_timestamp")

    academy_path = (base_dir / case["start"]["academy"]).resolve()
    academy = json.loads(academy_path.read_text(encoding="utf-8"))
    target.reset(copy.deepcopy(academy), case["start"]["time"])

    saved: dict[str, Any] = {}

    for idx, seed in enumerate(case["start"]["presses"]):
        err, _ = _run_checked_request(
            target,
            root_schema,
            case_id,
            -(idx + 1),
            seed["device"],
            "POST",
            "/api/press",
            seed["press"],
            seed.get("role"),
            None,
            [{"path": "$.result", "eq": "done"}],
            saved=saved,
        )
        if err is not None:
            return err

    offline: set[str] = set()
    outbox: dict[str, list[tuple[int, dict[str, Any]]]] = {}

    for step_index, step in enumerate(case["steps"]):
        kind = step["kind"]
        at = step["at"]

        step_moment = _parse_moment(at)
        if step_moment is None:
            return _fail(case_id, step_index, "$.at", "bad_timestamp")
        if step_moment < prev_moment:
            return _fail(case_id, step_index, "$.at", "clock_back")
        prev_moment = step_moment

        if kind == "host":
            target.at(at)
            try:
                status, res = _call_host(target, step["act"])
            except RuntimeError:
                return _fail(case_id, step_index, "$", "host_unsupported")
            if status >= 400:
                return _fail(case_id, step_index, "$", f"http_status:{status}")
            if step["expect"]:
                assert_errs = check_assertions(res, step["expect"], saved=saved)
                if assert_errs:
                    return _fail(case_id, step_index, assert_errs[0]["path"], assert_errs[0]["code"])
            if step.get("save"):
                save_err = _apply_saves(res, step["save"], saved)
                if save_err is not None:
                    return _fail(case_id, step_index, save_err["path"], save_err["code"])
            continue

        device = step["device"]

        if kind == "offline":
            offline.add(device)
            outbox.setdefault(device, [])
            continue

        if kind == "online":
            offline.discard(device)
            target.at(at)
            queued = outbox.get(device, [])
            outbox[device] = []
            held_body: Any = None
            answers: list[Any] = []
            if queued:
                ids = [s["body"]["press"] for _, s in queued]
                held_err, held_body = _run_checked_request(
                    target,
                    root_schema,
                    case_id,
                    step_index,
                    device,
                    "POST",
                    "/api/held",
                    {"presses": ids},
                    None,
                    None,
                    [],
                    saved=saved,
                )
                if held_err is not None:
                    return held_err
                for orig_idx, qstep in queued:
                    err, ans = _run_checked_request(
                        target,
                        root_schema,
                        case_id,
                        orig_idx,
                        device,
                        qstep["method"],
                        qstep["path"],
                        qstep["body"],
                        qstep.get("as"),
                        qstep.get("http_status"),
                        qstep["expect"],
                        saved=saved,
                        saves=qstep.get("save"),
                        puts=qstep.get("put"),
                    )
                    if err is not None:
                        return err
                    answers.append(ans)
            bundle = {"held": held_body, "answers": answers}
            if step["expect"]:
                assert_errs = check_assertions(bundle, step["expect"], saved=saved)
                if assert_errs:
                    return _fail(case_id, step_index, assert_errs[0]["path"], assert_errs[0]["code"])
            if step.get("save"):
                save_err = _apply_saves(bundle, step["save"], saved)
                if save_err is not None:
                    return _fail(case_id, step_index, save_err["path"], save_err["code"])
            continue

        if kind == "restore":
            target.at(at)
            res = target.restore(step["to"])
            if step["expect"]:
                assert_errs = check_assertions(res, step["expect"], saved=saved)
                if assert_errs:
                    return _fail(case_id, step_index, assert_errs[0]["path"], assert_errs[0]["code"])
            if step.get("save"):
                save_err = _apply_saves(res, step["save"], saved)
                if save_err is not None:
                    return _fail(case_id, step_index, save_err["path"], save_err["code"])
            continue

        if kind == "look":
            target.at(at)
            err, _ = _run_checked_request(
                target,
                root_schema,
                case_id,
                step_index,
                device,
                "GET",
                step["path"],
                None,
                step.get("as"),
                step.get("http_status"),
                step["expect"],
                saved=saved,
                saves=step.get("save"),
                contract=step["contract"] if "contract" in step else _UNSET,
            )
            if err is not None:
                return err
            continue

        if kind == "request":
            if device in offline and step["method"] == "POST" and step["path"] == "/api/press":
                if not step.get("put"):
                    errs = validate(step["body"], "#/$defs/press", schema=root_schema)
                    if errs:
                        return _fail(case_id, step_index, errs[0]["path"], f"request_schema:{errs[0]['code']}")
                outbox.setdefault(device, []).append((step_index, step))
                continue
            target.at(at)
            err, _ = _run_checked_request(
                target,
                root_schema,
                case_id,
                step_index,
                device,
                step["method"],
                step["path"],
                step["body"],
                step.get("as"),
                step.get("http_status"),
                step["expect"],
                saved=saved,
                saves=step.get("save"),
                puts=step.get("put"),
                contract=step["contract"] if "contract" in step else _UNSET,
            )
            if err is not None:
                return err
            continue

        return _fail(case_id, step_index, "$.kind", "unknown_step_kind")

    for queued in outbox.values():
        if queued:
            return _fail(case_id, queued[0][0], "$.outbox", "queued_left")
    return {"id": case_id, "ok": True}


def load_case_files(cases_dir: Path = DEFAULT_CASES_DIR) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for path in sorted(cases_dir.glob("*.json")):
        if path.name == "text.json":
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        cases.extend(doc["cases"])
    return cases


def load_text_cases(path: Path = DEFAULT_CASES_DIR / "text.json") -> list[dict[str, Any]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    return list(doc["cases"])


def play_all(
    target: Any,
    *,
    cases_dir: Path = DEFAULT_CASES_DIR,
    base_dir: Path = CONTRACT_DIR,
    schema: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    root_schema = schema if schema is not None else load_schema()
    return [
        play_case(target, case, base_dir=base_dir, schema=root_schema)
        for case in load_case_files(cases_dir)
    ]


class HttpAdapter:
    """HTTP adapter targeting a local invented service on 127.0.0.1 only."""

    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self,
            req: urllib.request.Request,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
            newurl: str,
        ) -> None:
            raise urllib.error.HTTPError(req.full_url, code, "redirects refused", headers, fp)

    def __init__(self, url: str, *, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("only http/https URLs on 127.0.0.1 are allowed")
        if parsed.hostname != "127.0.0.1":
            raise ValueError("refusing host other than 127.0.0.1")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("credentials are not allowed in --url")
        if parsed.query or parsed.fragment:
            raise ValueError("query and fragment are not allowed in --url")
        self.base_url = url.rstrip("/")
        self.timeout = timeout
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            self._NoRedirectHandler(),
        )

    def _send(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        req_headers = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=req_headers,
            method=method,
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                parsed = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                parsed = None
            return exc.code, parsed

    def reset(self, academy: dict[str, Any], now: str) -> Any:
        status, body = self._send("POST", "/test/reset", {"academy": academy, "now": now})
        if status >= 300:
            raise RuntimeError(f"reset failed with status {status}")
        return body

    def at(self, time: str) -> Any:
        status, body = self._send("POST", "/test/at", {"time": time})
        if status >= 300:
            raise RuntimeError(f"at failed with status {status}")
        return body

    def restore(self, time: str) -> Any:
        status, body = self._send("POST", "/test/restore", {"time": time})
        if status >= 300:
            raise RuntimeError(f"restore failed with status {status}")
        return body

    def host(self, act: dict[str, Any]) -> Any:
        status, body = self._send("POST", "/test/host", act)
        if status >= 300:
            raise RuntimeError(f"host failed with status {status}")
        return body

    def request(
        self,
        device: str,
        method: str,
        path: str,
        body: Any = None,
        *,
        role: str | None = None,
        contract: str | None = "2",
    ) -> tuple[int, Any]:
        headers = {"X-Device": device}
        if contract is not None:
            headers["X-Contract"] = contract
        if role is not None:
            headers["X-Role"] = role
        return self._send(method, path, body, headers=headers)


def format_result(result: dict[str, Any]) -> str:
    if result["ok"]:
        return f"PASS {result['id']}"
    return f"FAIL {result['id']} step={result['step']} path={result['path']} code={result['code']}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Play contract cases against a local service.")
    parser.add_argument("--url", required=True, help="Local server URL (must be 127.0.0.1)")
    parser.add_argument("--cases", default=str(DEFAULT_CASES_DIR), help="Directory of case JSON files")
    args = parser.parse_args(argv)

    try:
        adapter = HttpAdapter(args.url)
    except ValueError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1

    results = play_all(adapter, cases_dir=Path(args.cases))
    if not results:
        print("ERROR no cases played", file=sys.stderr)
        return 1
    ok = True
    for res in results:
        print(format_result(res))
        if not res["ok"]:
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
