"""Check, preview, and atomically load the initial academy JSON file (H38).

Usage:
    python3 -m studio.first_load check <file>
    python3 -m studio.first_load show <file> [--dsn <dsn>]
    python3 -m studio.first_load load --do <file> [--dsn <dsn>]
    python3 -m studio.first_load again --do <file> [--dsn <dsn>]

Never prints any name, phone number, place, tell phrase, short name word,
vehicle plate, or field value in any output or error message.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from studio import db

CONTRACT_VERSION = 2
DEFAULT_HOST_DSN = "postgres://studio_app_host@/studio?host=/var/lib/studio/run"

TOP_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "persons",
        "devices",
        "periods",
        "closed_days",
        "vehicles",
        "places",
        "guardians",
        "children",
        "child_guardians",
        "enrolments",
        "short_names",
        "runs",
        "weekday_states",
        "usual_rides",
    }
)

REQUIRED_NON_EMPTY_SECTIONS: tuple[str, ...] = (      # no device: each one asks at the door and is approved there
    "persons",
    "periods",
    "vehicles",
    "places",
    "guardians",
    "children",
    "runs",
    "weekday_states",
)

WEEKDAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_SET = frozenset(WEEKDAYS)
DEFAULT_WEEKDAYS_DRAFT = ("mon", "tue", "wed", "thu", "fri")
WAYS = frozenset({"in", "home"})
ROLES = frozenset({"head", "keeper"})
DEVICE_KINDS = frozenset({"phone", "pc"})
DEVICE_STATES = frozenset({"approved", "waiting", "cut_off"})
CLOSED_KINDS = frozenset({"public_holiday", "own"})
CLOSED_STATES = frozenset({"closed", "open", "undecided"})
PLAN_STATES = frozenset({"draft", "usual"})
RELATIONS = frozenset({"mother", "father", "grandmother", "grandfather", "aunt", "uncle", "sibling", "other"})
SUBJECTS = frozenset({"music", "art", "other"})
LEAVE_REASONS = frozenset({"moved", "schedule", "graduated", "other"})
RIDE_MODES = frozenset({"run", "self", "fetched"})
RECEIVER_KINDS = frozenset({"call", "alone", "not_known"})
SOURCES = frozenset(
    {"table", "chat_export", "last_two_weekdays", "other_weekday", "today_correction", "manual", "none"}
)

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
DATE_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
CLOCK_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
PHONE_RE = re.compile(r"^[0-9]{2,4}-[0-9]{3,4}-[0-9]{4}$")
TS_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(\.[0-9]+)?(Z|[+-](0[0-9]|1[0-4]):[0-5][0-9])$"
)

TIME_MIN = "08:00"
TIME_MAX = "22:00"

# Tables written and owned by first_load (in FK-safe insert order).
TARGET_TABLES: tuple[str, ...] = (
    "person",
    "person_profile",
    "role_grant",
    "device",
    "vehicle",
    "place",
    "guardian",
    "child",
    "short_name",
    "child_guardian",
    "period",
    "period_span",
    "closed_day",
    "weekday_state",
    "usual_run",
    "enrolment",
    "enrolment_term",
    "usual_ride",
)

# Tables holding presses or human/operational activity; if any has rows, again --do refuses.
ACTIVITY_TABLES: tuple[str, ...] = (
    "press",
    "press_private",
    "arrival",
    "day_change",
    "list_issue",
    "issue_entry",
    "issue_text",
    "driver_known",
    "open_choice",
    "run_day",
    "day_record",
    "stop",
    "child_alias",
    "child_guardian_log",
    "access_record",
    "host_word",
    "login",
    "device_session",
    "day_version",
    "must_not_undo_log",
)

ALL_TRUNCATE_TABLES: tuple[str, ...] = (
    "must_not_undo_log",
    "access_record",
    "host_word",
    "stop",
    "child_alias",
    "short_name",
    "day_record",
    "open_choice",
    "arrival",
    "enrolment_term",
    "enrolment",
    "driver_known",
    "issue_text",
    "issue_entry",
    "list_issue",
    "day_change",
    "run_day",
    "usual_ride",
    "usual_run",
    "press_private",
    "press",
    "day_version",
    "closed_day",
    "weekday_state",
    "period_span",
    "period",
    "vehicle",
    "place",
    "child_guardian_log",
    "child_guardian",
    "guardian",
    "child",
    "role_grant",
    "device",
    "login",
    "person_profile",
    "person",
    "generation",
)

# Row projection queries for hashing, manifest ownership checks, and row-by-row readback.
_TABLE_SELECTS: dict[str, str] = {
    "person": "SELECT id FROM app.person ORDER BY id",
    "person_profile": "SELECT person_id, label FROM app.person_profile ORDER BY person_id",
    "role_grant": "SELECT person_id, role FROM app.role_grant WHERE revoked_at IS NULL ORDER BY person_id, role",
    "device": (
        "SELECT id, person_id, kind, state, "
        "CASE WHEN last_seen IS NULL THEN NULL ELSE to_char(last_seen AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') END "
        "FROM app.device ORDER BY id"
    ),
    "vehicle": "SELECT id, plate_number, seats FROM app.vehicle ORDER BY id",
    "place": "SELECT id, label FROM app.place ORDER BY id",
    "guardian": "SELECT id, label, phone FROM app.guardian ORDER BY id",
    "child": "SELECT id, label, tell, birth_year, preschool, provisional FROM app.child ORDER BY id",
    "short_name": "SELECT id, word, child_id FROM app.short_name ORDER BY id",
    "child_guardian": (
        "SELECT child_id, person_id, relation, is_contact, may_call "
        "FROM app.child_guardian ORDER BY child_id, person_id"
    ),
    "period": "SELECT id, title, active, copied_from FROM app.period ORDER BY id",
    "period_span": (
        "SELECT period_id, from_day::text, to_day::text "
        "FROM app.period_span ORDER BY period_id, from_day, to_day NULLS LAST"
    ),
    "closed_day": "SELECT day::text, kind, state FROM app.closed_day ORDER BY day",
    "weekday_state": "SELECT period_id, weekday, way, state FROM app.weekday_state ORDER BY period_id, weekday, way",
    "usual_run": (
        "SELECT period_id, weekday, run_id, vehicle_id, way, leaves, ends, from_day::text, to_day::text "
        "FROM app.usual_run WHERE superseded_at IS NULL "
        "ORDER BY period_id, weekday, run_id, from_day, to_day NULLS LAST"
    ),
    "enrolment": (
        "SELECT id, child_id, subject, joined_day::text, left_day::text, leave_reason "
        "FROM app.enrolment ORDER BY id"
    ),
    "enrolment_term": (
        "SELECT enrolment_id, from_day::text, to_day::text, times_per_week, weekdays_json::text "
        "FROM app.enrolment_term WHERE superseded_at IS NULL "
        "ORDER BY enrolment_id, from_day, to_day NULLS LAST"
    ),
    "usual_ride": (
        "SELECT period_id, child_id, weekday, way, mode, run_id, stop_id, "
        "receive_kind, receive_person_id, receive_source, source, ride_at, please_look, "
        "from_day::text, to_day::text "
        "FROM app.usual_ride WHERE superseded_at IS NULL "
        "ORDER BY period_id, child_id, weekday, way, from_day, to_day NULLS LAST"
    ),
}

_TABLE_RAW_COUNT_SQL: dict[str, str] = {
    t: f"SELECT count(*) FROM app.{t}" for t in TARGET_TABLES
}

# Raw table SELECT including potentially revoked/superseded rows for ownership check.
_OWNERSHIP_SELECTS: dict[str, str] = {
    "person": _TABLE_SELECTS["person"],
    "person_profile": _TABLE_SELECTS["person_profile"],
    "role_grant": "SELECT person_id, role, (revoked_at IS NOT NULL) FROM app.role_grant ORDER BY person_id, role",
    "device": _TABLE_SELECTS["device"],
    "vehicle": _TABLE_SELECTS["vehicle"],
    "place": _TABLE_SELECTS["place"],
    "guardian": _TABLE_SELECTS["guardian"],
    "child": "SELECT id, label, tell, birth_year, preschool, provisional, (deleted_at IS NOT NULL) FROM app.child ORDER BY id",
    "short_name": _TABLE_SELECTS["short_name"],
    "child_guardian": _TABLE_SELECTS["child_guardian"],
    "period": _TABLE_SELECTS["period"],
    "period_span": _TABLE_SELECTS["period_span"],
    "closed_day": _TABLE_SELECTS["closed_day"],
    "weekday_state": _TABLE_SELECTS["weekday_state"],
    "usual_run": (
        "SELECT period_id, weekday, run_id, vehicle_id, way, leaves, ends, from_day::text, to_day::text, "
        "press_id, (superseded_at IS NOT NULL) "
        "FROM app.usual_run ORDER BY period_id, weekday, run_id, from_day, to_day NULLS LAST"
    ),
    "enrolment": (
        "SELECT id, child_id, subject, joined_day::text, left_day::text, leave_reason, press_id "
        "FROM app.enrolment ORDER BY id"
    ),
    "enrolment_term": (
        "SELECT enrolment_id, from_day::text, to_day::text, times_per_week, weekdays_json::text, "
        "press_id, (superseded_at IS NOT NULL) "
        "FROM app.enrolment_term ORDER BY enrolment_id, from_day, to_day NULLS LAST"
    ),
    "usual_ride": (
        "SELECT period_id, child_id, weekday, way, mode, run_id, stop_id, "
        "receive_kind, receive_person_id, receive_source, source, ride_at, please_look, "
        "from_day::text, to_day::text, press_id, (superseded_at IS NOT NULL) "
        "FROM app.usual_ride ORDER BY period_id, child_id, weekday, way, from_day, to_day NULLS LAST"
    ),
}

_DELETE_ORDER: tuple[str, ...] = (
    "usual_ride",
    "enrolment_term",
    "enrolment",
    "usual_run",
    "weekday_state",
    "closed_day",
    "period_span",
    "period",
    "child_guardian",
    "short_name",
    "child",
    "guardian",
    "place",
    "vehicle",
    "device",
    "role_grant",
    "person_profile",
    "person",
)


class FirstLoadError(RuntimeError):
    """Raised on validation, safety, ownership, or verification refusal (never holds PII)."""

    def __init__(self, code: str, issues: list[dict[str, Any]] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.issues = issues or []


def derive_id(kind: str, fields: dict[str, Any], occurrence: int = 0) -> str:
    """Create a deterministic ID (<= 40 chars) from natural identity fields."""
    prefix_map = {"child": "ch", "guardian": "gp", "person": "gp", "place": "pl"}
    prefix = prefix_map.get(kind, kind[:2].lower() or "id")
    norm: dict[str, Any] = {}
    for k in sorted(fields.keys()):
        v = fields[k]
        if isinstance(v, str):
            norm[k] = unicodedata.normalize("NFC", v.strip())
        else:
            norm[k] = v
    raw = json.dumps(norm, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:16]
    base = f"{prefix}-{digest}"
    return base if occurrence == 0 else f"{base}-{occurrence}"


def _norm_str(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _has_control_char(s: str) -> bool:
    for ch in s:
        o = ord(ch)
        if o < 0x20 or 0x7F <= o <= 0x9F or unicodedata.category(ch) == "Cc":
            return True
    return False


def _has_digit(s: str) -> bool:
    return any(ch.isdigit() for ch in s)


def _is_bool(v: Any) -> bool:
    return isinstance(v, bool)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _parse_date(v: Any) -> date | None:
    if not isinstance(v, str) or not DATE_RE.match(v):
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        return None


def _parse_ts_utc_str(v: str | None) -> str | None:
    if v is None:
        return None
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt.utctimetuple()[:6] and dt.astimezone(datetime.fromisoformat("1970-01-01T00:00:00+00:00").tzinfo).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _ranges_overlap(a_from: date, a_to: date | None, b_from: date, b_to: date | None) -> bool:
    # Closed inclusive ranges [from, to] where None means +infinity.
    if a_to is not None and b_from > a_to:
        return False
    if b_to is not None and a_from > b_to:
        return False
    return True


def _levenshtein_is_one(a: str, b: str) -> bool:
    """Return True iff Levenshtein edit distance between a and b is exactly 1."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = 0
        for ca, cb in zip(a, b):
            if ca != cb:
                diffs += 1
                if diffs > 1:
                    return False
        return diffs == 1
    # Ensure a is shorter
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = diffs = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def _inside_git_worktree(path: Path) -> bool:
    """Return True if path (resolved or absolute) lies beneath a directory with .git."""
    seen: set[Path] = set()
    for base in (Path(os.path.abspath(str(path))), Path(os.path.realpath(str(path)))):
        cur = base.parent
        while True:
            if cur in seen:
                break
            seen.add(cur)
            if (cur / ".git").exists():
                return True
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    return False


def _no_dup_object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise FirstLoadError("duplicate_json_key", [{"section": None, "row": None, "field": "json", "code": "duplicate_json_key"}])
        obj[k] = v
    return obj


def read_secure_json_file(path: Path | str) -> tuple[Any, str]:
    """Read a JSON file after checking permissions and git worktree rules.

    Returns (parsed_json, sha256_hex). Never leaks file contents on error.
    """
    p = Path(path)
    if _inside_git_worktree(p):
        raise FirstLoadError(
            "file_inside_git_worktree",
            [{"section": None, "row": None, "field": "file", "code": "file_inside_git_worktree"}],
        )
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(p), flags)
    except OSError:
        raise FirstLoadError(
            "file_unreadable_or_symlink",
            [{"section": None, "row": None, "field": "file", "code": "file_unreadable_or_symlink"}],
        )
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FirstLoadError(
                "file_not_regular",
                [{"section": None, "row": None, "field": "file", "code": "file_not_regular"}],
            )
        if (st.st_mode & 0o077) != 0:
            raise FirstLoadError(
                "file_mode_too_open",
                [{"section": None, "row": None, "field": "file", "code": "file_mode_too_open"}],
            )
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)

    file_sha = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FirstLoadError(
            "file_invalid_utf8",
            [{"section": None, "row": None, "field": "file", "code": "file_invalid_utf8"}],
        )
    try:
        data = json.loads(text, object_pairs_hook=_no_dup_object_pairs_hook)
    except json.JSONDecodeError as exc:
        raise FirstLoadError(
            "file_invalid_json",
            [{"section": None, "row": exc.lineno, "field": f"col:{exc.colno}", "code": "file_invalid_json"}],
        )
    return data, file_sha


def _issue(section: str | None, row: int | None, field: str, code: str, **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"section": section, "row": row, "field": field, "code": code}
    item.update(extra)
    return item


def _merge_intervals(intervals: list[tuple[date, date | None]]) -> list[tuple[date, date | None]]:
    """Merge overlapping or adjacent inclusive date intervals (None end means unbounded)."""
    valid = [(s, e) for s, e in intervals if e is None or s <= e]
    if not valid:
        return []
    valid.sort(key=lambda iv: (iv[0], iv[1] is not None, iv[1] or date.max))
    merged: list[tuple[date, date | None]] = [valid[0]]
    for s, e in valid[1:]:
        ms, me = merged[-1]
        if me is None or s <= me + timedelta(days=1):
            new_e = None if (me is None or e is None) else max(me, e)
            merged[-1] = (ms, new_e)
        else:
            merged.append((s, e))
    return merged


def _intervals_cover(
    target_from: date,
    target_to: date | None,
    cover: list[tuple[date, date | None]],
) -> bool:
    """Return True iff every day in [target_from, target_to] is covered by cover."""
    if target_to is not None and target_from > target_to:
        return False
    for ms, me in _merge_intervals(cover):
        if ms <= target_from and (me is None or (target_to is not None and me >= target_to)):
            return True
    return False


def _within_outer_bounds(
    target_from: date,
    target_to: date | None,
    spans: list[tuple[date, date | None]],
) -> bool:
    """Return True iff [target_from, target_to] lies within [min(start), max(end)] of spans."""
    if not spans:
        return False
    min_s = min(s for s, _ in spans)
    if target_from < min_s:
        return False
    if any(e is None for _, e in spans):
        return True
    if target_to is None:
        return False
    max_e = max(e for _, e in spans if e is not None)
    return target_to <= max_e


def _intersect_interval(
    a_from: date,
    a_to: date | None,
    b_from: date,
    b_to: date | None,
) -> tuple[date, date | None] | None:
    s = max(a_from, b_from)
    if a_to is None:
        e = b_to
    elif b_to is None:
        e = a_to
    else:
        e = min(a_to, b_to)
    if e is not None and s > e:
        return None
    return (s, e)


def _check_keys(
    wrong: list[dict[str, Any]],
    section: str | None,
    row: int | None,
    obj: dict[str, Any],
    required: set[str],
    optional: set[str] | None = None,
    prefix: str = "",
) -> None:
    allowed = required | (optional or set())
    for k in obj:
        if k not in allowed:
            # Never print unknown field names (a misplaced name could be revealed).
            wrong.append(_issue(section, row, f"{prefix}<unknown_field>", "unknown_field"))
    for k in sorted(required):
        if k not in obj:
            wrong.append(_issue(section, row, f"{prefix}{k}", "missing_field"))


_KNOWN_SCAN_KEYS = TOP_KEYS | frozenset({
    "person", "label", "role", "device", "kind", "state", "last_seen",
    "period", "title", "spans", "active", "copied_from", "from", "to",
    "date", "van", "number", "seats", "place", "phone", "child", "tell",
    "birth_year", "preschool", "provisional", "relation", "is_contact",
    "may_call", "enrolment", "subject", "joined", "left", "leave_reason",
    "terms", "times_per_week", "weekdays", "short_name", "word", "weekday",
    "run", "way", "leaves", "ends", "in", "home", "mode", "stop", "receive",
    "source", "please_look", "at", "who", "id",
})


def _scan_control_chars(
    wrong: list[dict[str, Any]],
    value: Any,
    section: str | None,
    row: int | None,
    field: str,
) -> None:
    if isinstance(value, str):
        if _has_control_char(value):
            wrong.append(_issue(section, row, field, "control_char"))
    elif isinstance(value, dict):
        for k, v in value.items():
            safe_k = k if (isinstance(k, str) and k in _KNOWN_SCAN_KEYS) else "<key>"
            sub_field = f"{field}.{safe_k}" if field else safe_k
            if isinstance(k, str) and _has_control_char(k):
                wrong.append(_issue(section, row, sub_field, "control_char"))
            _scan_control_chars(wrong, v, section, row, sub_field)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            sub_row = i if row is None else row
            sub_field = field if row is None else f"{field}[{i}]"
            _scan_control_chars(wrong, v, section, sub_row, sub_field)


def _check_id(wrong: list[dict[str, Any]], section: str, row: int, field: str, v: Any) -> bool:
    if not isinstance(v, str) or not ID_RE.match(v):
        wrong.append(_issue(section, row, field, "invalid_id"))
        return False
    return True


def _check_text(
    wrong: list[dict[str, Any]],
    section: str,
    row: int,
    field: str,
    v: Any,
    *,
    allow_null: bool = False,
    max_len: int = 80,
    forbid_digits: bool = False,
) -> bool:
    if v is None:
        if allow_null:
            return True
        wrong.append(_issue(section, row, field, "invalid_text"))
        return False
    if not isinstance(v, str) or len(v) < 1 or len(v) > max_len:
        wrong.append(_issue(section, row, field, "invalid_text"))
        return False
    if forbid_digits and _has_digit(v):
        wrong.append(_issue(section, row, field, "digit_in_name"))
        return False
    return True


def _check_clock(
    wrong: list[dict[str, Any]],
    section: str,
    row: int,
    field: str,
    v: Any,
    *,
    allow_null: bool = False,
) -> bool:
    if v is None:
        if allow_null:
            return True
        wrong.append(_issue(section, row, field, "invalid_time"))
        return False
    if not isinstance(v, str) or not CLOCK_RE.match(v):
        wrong.append(_issue(section, row, field, "invalid_time"))
        return False
    if v < TIME_MIN or v > TIME_MAX:
        wrong.append(_issue(section, row, field, "time_outside_window"))
        return False
    return True


def _check_ts(
    wrong: list[dict[str, Any]],
    section: str,
    row: int,
    field: str,
    v: Any,
    *,
    allow_null: bool = False,
) -> bool:
    if v is None:
        if allow_null:
            return True
        wrong.append(_issue(section, row, field, "invalid_timestamp"))
        return False
    if not isinstance(v, str) or not TS_RE.match(v):
        wrong.append(_issue(section, row, field, "invalid_timestamp"))
        return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        wrong.append(_issue(section, row, field, "invalid_timestamp"))
        return False
    return True


def _empty_counts() -> dict[str, Any]:
    return {
        "children": 0,
        "guardians": 0,
        "places": 0,
        "persons": 0,
        "devices": 0,
        "vehicles": 0,
        "periods": 0,
        "closed_days": 0,
        "child_guardians": 0,
        "enrolments": 0,
        "short_names": 0,
        "runs": 0,
        "usual_rides": 0,
        "runs_by_weekday_way": {wd: {"in": 0, "home": 0} for wd in WEEKDAYS},
        "rides_by_weekday_way": {wd: {"in": 0, "home": 0} for wd in WEEKDAYS},
        "children_without_ride_home": 0,
        "rides_without_receiver": 0,
        "rides_alone": 0,
        "rides_please_look": 0,
        "equal_names": 0,
        "similar_names": 0,
        "shared_phones": 0,
        "shared_phones_different_families": 0,
    }


def check_data(academy: Any, *, start_date: str | None = None) -> dict[str, Any]:
    """Validate academy data and return {ok, wrong, doubtful, counts}.

    Never includes any name, phone, place, tell, word, plate, unknown field name, or value.
    """
    wrong: list[dict[str, Any]] = []
    doubtful: list[dict[str, Any]] = []
    counts = _empty_counts()

    if not isinstance(academy, dict):
        wrong.append(_issue(None, None, "root", "must_be_object"))
        return {"ok": False, "wrong": wrong, "doubtful": doubtful, "counts": counts}

    # Top-level key check (never print unknown key names)
    for k in academy:
        if k not in TOP_KEYS:
            wrong.append(_issue("<unknown_section>", None, "<unknown_field>", "unknown_field"))
    for k in sorted(TOP_KEYS):
        if k not in academy:
            wrong.append(_issue(k, None, k, "missing_field"))

    # Contract version
    if "contract" in academy:
        cv = academy["contract"]
        if not _is_int(cv) or cv != CONTRACT_VERSION:
            wrong.append(_issue("contract", None, "contract", "invalid_contract_version"))

    # Check each section is a list and scan control chars across all strings/keys
    sections: dict[str, list[Any]] = {}
    for sec in sorted(TOP_KEYS - {"contract"}):
        if sec not in academy:
            sections[sec] = []
            continue
        val = academy[sec]
        if not isinstance(val, list):
            wrong.append(_issue(sec, None, sec, "must_be_array"))
            sections[sec] = []
            continue
        if sec in REQUIRED_NON_EMPTY_SECTIONS and len(val) == 0:
            wrong.append(_issue(sec, None, sec, "must_not_be_empty"))
        sections[sec] = val
        for idx, item in enumerate(val):
            _scan_control_chars(wrong, item, sec, idx, "")

    # 1. persons
    person_ids: set[str] = set()
    for i, row in enumerate(sections["persons"]):
        if not isinstance(row, dict):
            wrong.append(_issue("persons", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "persons", i, row, {"person", "label", "role"})
        if "person" in row and _check_id(wrong, "persons", i, "person", row["person"]):
            pid = row["person"]
            if pid in person_ids:
                wrong.append(_issue("persons", i, "person", "duplicate_id"))
            person_ids.add(pid)
        if "label" in row:
            _check_text(wrong, "persons", i, "label", row["label"], forbid_digits=True)
        if "role" in row and (not isinstance(row["role"], str) or row["role"] not in ROLES):
            wrong.append(_issue("persons", i, "role", "invalid_enum"))
    counts["persons"] = len(sections["persons"])

    # 2. devices
    device_ids: set[str] = set()
    for i, row in enumerate(sections["devices"]):
        if not isinstance(row, dict):
            wrong.append(_issue("devices", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "devices", i, row, {"device", "kind", "state", "last_seen"})
        if "device" in row and _check_id(wrong, "devices", i, "device", row["device"]):
            did = row["device"]
            if did in device_ids:
                wrong.append(_issue("devices", i, "device", "duplicate_id"))
            device_ids.add(did)
        if "kind" in row and (not isinstance(row["kind"], str) or row["kind"] not in DEVICE_KINDS):
            wrong.append(_issue("devices", i, "kind", "invalid_enum"))
        if "state" in row and (not isinstance(row["state"], str) or row["state"] not in DEVICE_STATES):
            wrong.append(_issue("devices", i, "state", "invalid_enum"))
        if "last_seen" in row:
            _check_ts(wrong, "devices", i, "last_seen", row["last_seen"], allow_null=True)
    counts["devices"] = len(sections["devices"])

    # 3. periods
    period_ids: set[str] = set()
    period_spans_by_id: dict[str, list[tuple[date, date | None]]] = defaultdict(list)
    all_period_span_pairs: list[tuple[date, date | None]] = []
    all_period_spans: list[tuple[date, date | None, int, int]] = []
    period_copied_from: list[tuple[int, str]] = []
    for i, row in enumerate(sections["periods"]):
        if not isinstance(row, dict):
            wrong.append(_issue("periods", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "periods", i, row, {"period", "title", "spans", "active", "copied_from"})
        pid: str | None = None
        if "period" in row and _check_id(wrong, "periods", i, "period", row["period"]):
            pid = row["period"]
            if pid in period_ids:
                wrong.append(_issue("periods", i, "period", "duplicate_id"))
            period_ids.add(pid)
        if "title" in row:
            _check_text(wrong, "periods", i, "title", row["title"], max_len=60)
        if "active" in row and not _is_bool(row["active"]):
            wrong.append(_issue("periods", i, "active", "invalid_boolean"))
        if "copied_from" in row and row["copied_from"] is not None:
            if _check_id(wrong, "periods", i, "copied_from", row["copied_from"]):
                period_copied_from.append((i, row["copied_from"]))
        if "spans" in row:
            spans = row["spans"]
            if not isinstance(spans, list) or len(spans) == 0:
                wrong.append(_issue("periods", i, "spans", "must_be_non_empty_array"))
            else:
                for si, sp in enumerate(spans):
                    if not isinstance(sp, dict):
                        wrong.append(_issue("periods", i, f"spans[{si}]", "must_be_object"))
                        continue
                    _check_keys(wrong, "periods", i, sp, {"from", "to"}, prefix=f"spans[{si}].")
                    d_from = _parse_date(sp.get("from")) if "from" in sp else None
                    if "from" in sp and d_from is None:
                        wrong.append(_issue("periods", i, f"spans[{si}].from", "invalid_date"))
                    d_to: date | None = None
                    if "to" in sp and sp["to"] is not None:
                        d_to = _parse_date(sp["to"])
                        if d_to is None:
                            wrong.append(_issue("periods", i, f"spans[{si}].to", "invalid_date"))
                    if d_from is not None:
                        if d_to is not None and d_from > d_to:
                            wrong.append(_issue("periods", i, f"spans[{si}].to", "date_range_inverted"))
                        else:
                            for prev_from, prev_to, _, _ in all_period_spans:
                                if _ranges_overlap(d_from, d_to, prev_from, prev_to):
                                    wrong.append(_issue("periods", i, f"spans[{si}].from", "period_span_overlap"))
                                    break
                            all_period_spans.append((d_from, d_to, i, si))
                            all_period_span_pairs.append((d_from, d_to))
                            if pid is not None:
                                period_spans_by_id[pid].append((d_from, d_to))
    for i, ref in period_copied_from:
        if ref not in period_ids:
            wrong.append(_issue("periods", i, "copied_from", "unknown_period"))
    counts["periods"] = len(sections["periods"])

    # 4. closed_days
    closed_dates: set[str] = set()
    for i, row in enumerate(sections["closed_days"]):
        if not isinstance(row, dict):
            wrong.append(_issue("closed_days", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "closed_days", i, row, {"date", "kind", "state"})
        if "date" in row:
            d = _parse_date(row["date"])
            if d is None:
                wrong.append(_issue("closed_days", i, "date", "invalid_date"))
            else:
                if row["date"] in closed_dates:
                    wrong.append(_issue("closed_days", i, "date", "duplicate_date"))
                closed_dates.add(row["date"])
        if "kind" in row and (not isinstance(row["kind"], str) or row["kind"] not in CLOSED_KINDS):
            wrong.append(_issue("closed_days", i, "kind", "invalid_enum"))
        if "state" in row and (not isinstance(row["state"], str) or row["state"] not in CLOSED_STATES):
            wrong.append(_issue("closed_days", i, "state", "invalid_enum"))
    counts["closed_days"] = len(sections["closed_days"])

    # 5. vehicles
    vehicle_ids: set[str] = set()
    vehicle_row_by_id: dict[str, int] = {}
    for i, row in enumerate(sections["vehicles"]):
        if not isinstance(row, dict):
            wrong.append(_issue("vehicles", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "vehicles", i, row, {"van", "number", "seats"})
        if "van" in row and _check_id(wrong, "vehicles", i, "van", row["van"]):
            vid = row["van"]
            if vid in vehicle_ids:
                wrong.append(_issue("vehicles", i, "van", "duplicate_id"))
            vehicle_ids.add(vid)
            vehicle_row_by_id.setdefault(vid, i)
        if "number" in row:
            _check_text(wrong, "vehicles", i, "number", row["number"], max_len=20)
        if "seats" in row and row["seats"] is not None:
            if not _is_int(row["seats"]) or row["seats"] < 1 or row["seats"] > 60:
                wrong.append(_issue("vehicles", i, "seats", "invalid_seats"))
    counts["vehicles"] = len(sections["vehicles"])

    # 6. places
    place_ids: set[str] = set()
    for i, row in enumerate(sections["places"]):
        if not isinstance(row, dict):
            wrong.append(_issue("places", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "places", i, row, {"place", "label"})
        if "place" in row and _check_id(wrong, "places", i, "place", row["place"]):
            plid = row["place"]
            if plid in place_ids:
                wrong.append(_issue("places", i, "place", "duplicate_id"))
            place_ids.add(plid)
        if "label" in row:
            _check_text(wrong, "places", i, "label", row["label"])
    counts["places"] = len(sections["places"])

    # 7. guardians
    guardian_ids: set[str] = set()
    phone_rows: dict[str, list[tuple[int, str | None]]] = defaultdict(list)
    for i, row in enumerate(sections["guardians"]):
        if not isinstance(row, dict):
            wrong.append(_issue("guardians", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "guardians", i, row, {"person", "label", "phone"})
        gid: str | None = None
        if "person" in row and _check_id(wrong, "guardians", i, "person", row["person"]):
            gid = row["person"]
            if gid in guardian_ids:
                wrong.append(_issue("guardians", i, "person", "duplicate_id"))
            guardian_ids.add(gid)
        if "label" in row:
            _check_text(wrong, "guardians", i, "label", row["label"], allow_null=True, forbid_digits=True)
        if "phone" in row and row["phone"] is not None:
            ph = row["phone"]
            if not isinstance(ph, str) or not PHONE_RE.match(ph):
                wrong.append(_issue("guardians", i, "phone", "invalid_phone"))
            else:
                phone_rows[ph].append((i, gid))
    counts["guardians"] = len(sections["guardians"])

    # 8. children
    child_ids: set[str] = set()
    child_labels: list[tuple[int, str, str, bool]] = []  # (row, child_id, norm_label, has_tell)
    for i, row in enumerate(sections["children"]):
        if not isinstance(row, dict):
            wrong.append(_issue("children", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "children", i, row, {"child", "label", "tell", "birth_year", "preschool", "provisional"})
        cid: str | None = None
        if "child" in row and _check_id(wrong, "children", i, "child", row["child"]):
            cid = row["child"]
            if cid in child_ids:
                wrong.append(_issue("children", i, "child", "duplicate_id"))
            child_ids.add(cid)
        lbl_ok = False
        if "label" in row:
            lbl_ok = _check_text(wrong, "children", i, "label", row["label"], forbid_digits=True)
        tell_ok = False
        if "tell" in row:
            tell_ok = _check_text(wrong, "children", i, "tell", row["tell"], allow_null=True, forbid_digits=False)
        if "birth_year" in row and row["birth_year"] is not None:
            by = row["birth_year"]
            if not _is_int(by) or by < 1990 or by > 2100:
                wrong.append(_issue("children", i, "birth_year", "invalid_birth_year"))
        if "preschool" in row and not _is_bool(row["preschool"]):
            wrong.append(_issue("children", i, "preschool", "invalid_boolean"))
        if "provisional" in row and not _is_bool(row["provisional"]):
            wrong.append(_issue("children", i, "provisional", "invalid_boolean"))
        if cid is not None and lbl_ok:
            has_tell = bool(tell_ok and isinstance(row.get("tell"), str) and row["tell"].strip())
            child_labels.append((i, cid, _norm_str(row["label"]).strip(), has_tell))
    counts["children"] = len(sections["children"])

    # 9. child_guardians
    cg_links: dict[tuple[str, str], dict[str, Any]] = {}
    children_with_guardian: set[str] = set()
    guardian_children: dict[str, set[str]] = defaultdict(set)
    for i, row in enumerate(sections["child_guardians"]):
        if not isinstance(row, dict):
            wrong.append(_issue("child_guardians", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "child_guardians", i, row, {"child", "person", "relation", "is_contact", "may_call"})
        cid = row.get("child") if _check_id(wrong, "child_guardians", i, "child", row.get("child")) else None
        gid = row.get("person") if _check_id(wrong, "child_guardians", i, "person", row.get("person")) else None
        if cid is not None and cid not in child_ids:
            wrong.append(_issue("child_guardians", i, "child", "unknown_child"))
        if gid is not None and gid not in guardian_ids:
            wrong.append(_issue("child_guardians", i, "person", "unknown_guardian"))
        if "relation" in row and (not isinstance(row["relation"], str) or row["relation"] not in RELATIONS):
            wrong.append(_issue("child_guardians", i, "relation", "invalid_enum"))
        if "is_contact" in row and not _is_bool(row["is_contact"]):
            wrong.append(_issue("child_guardians", i, "is_contact", "invalid_boolean"))
        if "may_call" in row and not _is_bool(row["may_call"]):
            wrong.append(_issue("child_guardians", i, "may_call", "invalid_boolean"))
        if cid is not None and gid is not None:
            key = (cid, gid)
            if key in cg_links:
                wrong.append(_issue("child_guardians", i, "person", "duplicate_link"))
            cg_links[key] = row
            children_with_guardian.add(cid)
            guardian_children[gid].add(cid)
    counts["child_guardians"] = len(sections["child_guardians"])

    # 10. enrolments
    enrolment_ids: set[str] = set()
    open_enrolments: set[tuple[str, str]] = set()
    child_enrolment_intervals: dict[str, list[tuple[date, date | None]]] = defaultdict(list)
    for i, row in enumerate(sections["enrolments"]):
        if not isinstance(row, dict):
            wrong.append(_issue("enrolments", i, "row", "must_be_object"))
            continue
        _check_keys(
            wrong,
            "enrolments",
            i,
            row,
            {"enrolment", "child", "subject", "joined", "left", "leave_reason", "terms"},
        )
        if "enrolment" in row and _check_id(wrong, "enrolments", i, "enrolment", row["enrolment"]):
            eid = row["enrolment"]
            if eid in enrolment_ids:
                wrong.append(_issue("enrolments", i, "enrolment", "duplicate_id"))
            enrolment_ids.add(eid)
        cid = row.get("child") if _check_id(wrong, "enrolments", i, "child", row.get("child")) else None
        if cid is not None and cid not in child_ids:
            wrong.append(_issue("enrolments", i, "child", "unknown_child"))
        subj = row.get("subject")
        if "subject" in row and (not isinstance(subj, str) or subj not in SUBJECTS):
            wrong.append(_issue("enrolments", i, "subject", "invalid_enum"))
        d_joined = _parse_date(row.get("joined")) if "joined" in row else None
        if "joined" in row and d_joined is None:
            wrong.append(_issue("enrolments", i, "joined", "invalid_date"))
        d_left: date | None = None
        if "left" in row and row["left"] is not None:
            d_left = _parse_date(row["left"])
            if d_left is None:
                wrong.append(_issue("enrolments", i, "left", "invalid_date"))
        if d_joined is not None and d_left is not None and d_left < d_joined:
            wrong.append(_issue("enrolments", i, "left", "date_range_inverted"))
        if "leave_reason" in row and row["leave_reason"] is not None:
            if not isinstance(row["leave_reason"], str) or row["leave_reason"] not in LEAVE_REASONS:
                wrong.append(_issue("enrolments", i, "leave_reason", "invalid_enum"))
        if cid is not None and isinstance(subj, str) and subj in SUBJECTS and row.get("left") is None:
            oe_key = (cid, subj)
            if oe_key in open_enrolments:
                wrong.append(_issue("enrolments", i, "subject", "duplicate_open_enrolment"))
            open_enrolments.add(oe_key)
        if "terms" in row:
            terms = row["terms"]
            if not isinstance(terms, list) or len(terms) == 0:
                wrong.append(_issue("enrolments", i, "terms", "must_be_non_empty_array"))
            else:
                term_ranges: list[tuple[date, date | None]] = []
                for ti, tm in enumerate(terms):
                    if not isinstance(tm, dict):
                        wrong.append(_issue("enrolments", i, f"terms[{ti}]", "must_be_object"))
                        continue
                    _check_keys(
                        wrong,
                        "enrolments",
                        i,
                        tm,
                        {"from", "to", "times_per_week", "weekdays"},
                        prefix=f"terms[{ti}].",
                    )
                    tf = _parse_date(tm.get("from")) if "from" in tm else None
                    if "from" in tm and tf is None:
                        wrong.append(_issue("enrolments", i, f"terms[{ti}].from", "invalid_date"))
                    tt: date | None = None
                    if "to" in tm and tm["to"] is not None:
                        tt = _parse_date(tm["to"])
                        if tt is None:
                            wrong.append(_issue("enrolments", i, f"terms[{ti}].to", "invalid_date"))
                    if tf is not None:
                        if tt is not None and tf > tt:
                            wrong.append(_issue("enrolments", i, f"terms[{ti}].to", "date_range_inverted"))
                        else:
                            for pf, pt in term_ranges:
                                if _ranges_overlap(tf, tt, pf, pt):
                                    wrong.append(_issue("enrolments", i, f"terms[{ti}].from", "enrolment_term_overlap"))
                                    break
                            term_ranges.append((tf, tt))
                            if cid is not None and d_joined is not None and (d_left is None or d_left >= d_joined):
                                iv = _intersect_interval(d_joined, d_left, tf, tt)
                                if iv is not None:
                                    child_enrolment_intervals[cid].append(iv)
                    tpw = tm.get("times_per_week")
                    if "times_per_week" in tm and (not _is_int(tpw) or tpw < 1 or tpw > 7):
                        wrong.append(_issue("enrolments", i, f"terms[{ti}].times_per_week", "invalid_times_per_week"))
                    if "weekdays" in tm and tm["weekdays"] is not None:
                        wds = tm["weekdays"]
                        if (
                            not isinstance(wds, list)
                            or len(wds) == 0
                            or any(not isinstance(w, str) or w not in WEEKDAY_SET for w in wds)
                            or len(set(wds)) != len(wds)
                        ):
                            wrong.append(_issue("enrolments", i, f"terms[{ti}].weekdays", "invalid_weekdays"))
    counts["enrolments"] = len(sections["enrolments"])

    # 11. short_names
    sn_ids: set[str] = set()
    for i, row in enumerate(sections["short_names"]):
        if not isinstance(row, dict):
            wrong.append(_issue("short_names", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "short_names", i, row, {"short_name", "word", "child"})
        if "short_name" in row and _check_id(wrong, "short_names", i, "short_name", row["short_name"]):
            snid = row["short_name"]
            if snid in sn_ids:
                wrong.append(_issue("short_names", i, "short_name", "duplicate_id"))
            sn_ids.add(snid)
        if "word" in row:
            _check_text(wrong, "short_names", i, "word", row["word"])
        cid = row.get("child") if _check_id(wrong, "short_names", i, "child", row.get("child")) else None
        if cid is not None and cid not in child_ids:
            wrong.append(_issue("short_names", i, "child", "unknown_child"))
    counts["short_names"] = len(sections["short_names"])

    # 12. runs
    vans_used: set[str] = set()
    run_ranges: dict[tuple[str, str, str], list[tuple[date, date | None, str]]] = defaultdict(list)
    for i, row in enumerate(sections["runs"]):
        if not isinstance(row, dict):
            wrong.append(_issue("runs", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "runs", i, row, {"period", "weekday", "run", "van", "way", "leaves", "ends", "from", "to"})
        per = row.get("period") if _check_id(wrong, "runs", i, "period", row.get("period")) else None
        if per is not None and per not in period_ids:
            wrong.append(_issue("runs", i, "period", "unknown_period"))
        wd = row.get("weekday")
        if "weekday" in row and (not isinstance(wd, str) or wd not in WEEKDAY_SET):
            wrong.append(_issue("runs", i, "weekday", "invalid_enum"))
            wd = None
        rid = row.get("run") if _check_id(wrong, "runs", i, "run", row.get("run")) else None
        vid = row.get("van") if _check_id(wrong, "runs", i, "van", row.get("van")) else None
        if vid is not None:
            if vid not in vehicle_ids:
                wrong.append(_issue("runs", i, "van", "unknown_vehicle"))
            else:
                vans_used.add(vid)
        way = row.get("way")
        if "way" in row and (not isinstance(way, str) or way not in WAYS):
            wrong.append(_issue("runs", i, "way", "invalid_enum"))
            way = None
        leaves_ok = _check_clock(wrong, "runs", i, "leaves", row.get("leaves")) if "leaves" in row else False
        ends_ok = _check_clock(wrong, "runs", i, "ends", row.get("ends"), allow_null=True) if "ends" in row else False
        if leaves_ok and ends_ok and row.get("ends") is not None and row["ends"] < row["leaves"]:
            wrong.append(_issue("runs", i, "ends", "end_before_leaves"))
        d_from = _parse_date(row.get("from")) if "from" in row else None
        if "from" in row and d_from is None:
            wrong.append(_issue("runs", i, "from", "invalid_date"))
        d_to: date | None = None
        if "to" in row and row["to"] is not None:
            d_to = _parse_date(row["to"])
            if d_to is None:
                wrong.append(_issue("runs", i, "to", "invalid_date"))
        if d_from is not None and d_to is not None and d_from > d_to:
            wrong.append(_issue("runs", i, "to", "date_range_inverted"))
        elif per is not None and wd is not None and rid is not None and d_from is not None:
            rkey = (per, wd, rid)
            for pf, pt, _ in run_ranges[rkey]:
                if _ranges_overlap(d_from, d_to, pf, pt):
                    wrong.append(_issue("runs", i, "run", "duplicate_run_overlap"))
                    break
            if way is not None:
                run_ranges[rkey].append((d_from, d_to, way))
        if wd is not None and way is not None:
            counts["runs_by_weekday_way"][wd][way] += 1
    counts["runs"] = len(sections["runs"])

    # Every vehicle must have at least one run
    for vid in sorted(vehicle_ids - vans_used):
        wrong.append(_issue("vehicles", vehicle_row_by_id[vid], "van", "van_without_run"))

    # 13. weekday_states
    ws_seen: set[str] = set()
    for i, row in enumerate(sections["weekday_states"]):
        if not isinstance(row, dict):
            wrong.append(_issue("weekday_states", i, "row", "must_be_object"))
            continue
        _check_keys(wrong, "weekday_states", i, row, {"weekday", "in", "home"})
        wd = row.get("weekday")
        if "weekday" in row and (not isinstance(wd, str) or wd not in WEEKDAY_SET):
            wrong.append(_issue("weekday_states", i, "weekday", "invalid_enum"))
        elif wd in ws_seen:
            wrong.append(_issue("weekday_states", i, "weekday", "duplicate_weekday"))
        elif isinstance(wd, str):
            ws_seen.add(wd)
        for wf in ("in", "home"):
            if wf in row:
                st = row[wf]
                if not isinstance(st, str) or st not in PLAN_STATES:
                    wrong.append(_issue("weekday_states", i, wf, "invalid_enum"))
                elif st == "usual":
                    doubtful.append(_issue("weekday_states", i, wf, "weekday_forced_to_draft"))

    # 14. usual_rides
    ride_ranges: dict[tuple[str, str, str, str], list[tuple[date, date | None]]] = defaultdict(list)
    children_with_ride_home: set[str] = set()
    for i, row in enumerate(sections["usual_rides"]):
        if not isinstance(row, dict):
            wrong.append(_issue("usual_rides", i, "row", "must_be_object"))
            continue
        _check_keys(
            wrong,
            "usual_rides",
            i,
            row,
            {"period", "child", "weekday", "way", "mode", "run", "stop", "receive", "from", "to", "source"},
            {"please_look", "at"},
        )
        per = row.get("period") if _check_id(wrong, "usual_rides", i, "period", row.get("period")) else None
        if per is not None and per not in period_ids:
            wrong.append(_issue("usual_rides", i, "period", "unknown_period"))
        cid = row.get("child") if _check_id(wrong, "usual_rides", i, "child", row.get("child")) else None
        if cid is not None and cid not in child_ids:
            wrong.append(_issue("usual_rides", i, "child", "unknown_child"))
        wd = row.get("weekday")
        if "weekday" in row and (not isinstance(wd, str) or wd not in WEEKDAY_SET):
            wrong.append(_issue("usual_rides", i, "weekday", "invalid_enum"))
            wd = None
        way = row.get("way")
        if "way" in row and (not isinstance(way, str) or way not in WAYS):
            wrong.append(_issue("usual_rides", i, "way", "invalid_enum"))
            way = None
        mode = row.get("mode")
        if "mode" in row and (not isinstance(mode, str) or mode not in RIDE_MODES):
            wrong.append(_issue("usual_rides", i, "mode", "invalid_enum"))
            mode = None
        if "source" in row and (not isinstance(row["source"], str) or row["source"] not in SOURCES):
            wrong.append(_issue("usual_rides", i, "source", "invalid_enum"))
        if "please_look" in row:
            if not _is_bool(row["please_look"]):
                wrong.append(_issue("usual_rides", i, "please_look", "invalid_boolean"))
            elif row["please_look"]:
                counts["rides_please_look"] += 1
        if "at" in row:
            _check_clock(wrong, "usual_rides", i, "at", row["at"], allow_null=True)
        d_from = _parse_date(row.get("from")) if "from" in row else None
        if "from" in row and d_from is None:
            wrong.append(_issue("usual_rides", i, "from", "invalid_date"))
        d_to: date | None = None
        if "to" in row and row["to"] is not None:
            d_to = _parse_date(row["to"])
            if d_to is None:
                wrong.append(_issue("usual_rides", i, "to", "invalid_date"))
        if d_from is not None and d_to is not None and d_from > d_to:
            wrong.append(_issue("usual_rides", i, "to", "date_range_inverted"))
        elif per is not None and cid is not None and wd is not None and way is not None and d_from is not None:
            rkey = (per, cid, wd, way)
            for pf, pt in ride_ranges[rkey]:
                if _ranges_overlap(d_from, d_to, pf, pt):
                    wrong.append(_issue("usual_rides", i, "child", "duplicate_child_way_day"))
                    break
            ride_ranges[rkey].append((d_from, d_to))

        # Full cover by period and by child enrolment
        if d_from is not None and (d_to is None or d_from <= d_to):
            if per is not None and per in period_spans_by_id:
                p_spans = period_spans_by_id[per]
                if not (
                    _within_outer_bounds(d_from, d_to, p_spans)
                    and _intervals_cover(d_from, d_to, all_period_span_pairs)
                ):
                    wrong.append(_issue("usual_rides", i, "from", "ride_outside_period"))
            if cid is not None and cid in child_ids:
                if not _intervals_cover(d_from, d_to, child_enrolment_intervals.get(cid, [])):
                    wrong.append(_issue("usual_rides", i, "from", "ride_outside_enrolment"))

        # run check
        run_id = row.get("run")
        if mode == "run":
            if run_id is None or not _check_id(wrong, "usual_rides", i, "run", run_id):
                if run_id is None:
                    wrong.append(_issue("usual_rides", i, "run", "missing_run_for_weekday"))
            elif per is not None and wd is not None:
                candidates = run_ranges.get((per, wd, run_id))
                if not candidates:
                    wrong.append(_issue("usual_rides", i, "run", "missing_run_for_weekday"))
                elif way is not None and all(rw != way for _, _, rw in candidates):
                    wrong.append(_issue("usual_rides", i, "run", "run_way_mismatch"))
                elif d_from is not None and (d_to is None or d_from <= d_to):
                    same_way_spans = [(rf, rt) for rf, rt, rw in candidates if rw == way]
                    if all(not _ranges_overlap(d_from, d_to, rf, rt) for rf, rt in same_way_spans):
                        wrong.append(_issue("usual_rides", i, "run", "run_not_in_date_range"))
                    elif not _intervals_cover(d_from, d_to, same_way_spans):
                        wrong.append(_issue("usual_rides", i, "run", "run_not_covering_ride"))
        elif mode in ("self", "fetched") and run_id is not None:
            wrong.append(_issue("usual_rides", i, "run", "unexpected_run_for_mode"))

        # stop check
        stop = row.get("stop")
        if stop is not None:
            if _check_id(wrong, "usual_rides", i, "stop", stop) and stop not in place_ids:
                wrong.append(_issue("usual_rides", i, "stop", "unknown_place"))

        # receive check
        rec = row.get("receive")
        if not isinstance(rec, dict):
            wrong.append(_issue("usual_rides", i, "receive", "must_be_object"))
        else:
            rkind = rec.get("kind")
            if rkind == "call":
                _check_keys(wrong, "usual_rides", i, rec, {"kind", "who", "source"}, prefix="receive.")
                who = rec.get("who")
                if not isinstance(who, dict):
                    wrong.append(_issue("usual_rides", i, "receive.who", "must_be_object"))
                else:
                    _check_keys(wrong, "usual_rides", i, who, {"id", "label", "relation"}, prefix="receive.who.")
                    wid = who.get("id") if _check_id(wrong, "usual_rides", i, "receive.who.id", who.get("id")) else None
                    if "label" in who:
                        _check_text(
                            wrong, "usual_rides", i, "receive.who.label", who["label"], allow_null=True, forbid_digits=True
                        )
                    wrel = who.get("relation")
                    if "relation" in who and (not isinstance(wrel, str) or wrel not in RELATIONS):
                        wrong.append(_issue("usual_rides", i, "receive.who.relation", "invalid_enum"))
                    if wid is not None:
                        if wid not in guardian_ids:
                            wrong.append(_issue("usual_rides", i, "receive.who.id", "unknown_guardian"))
                        elif cid is not None and cid in child_ids:
                            link = cg_links.get((cid, wid))
                            if link is None:
                                wrong.append(_issue("usual_rides", i, "receive", "receiver_not_child_person"))
                            else:
                                if link.get("may_call") is False:
                                    doubtful.append(_issue("usual_rides", i, "receive", "receiver_may_not_call"))
                                if isinstance(wrel, str) and link.get("relation") != wrel:
                                    doubtful.append(_issue("usual_rides", i, "receive.who.relation", "relation_mismatch"))
            elif rkind in ("alone", "not_known"):
                _check_keys(wrong, "usual_rides", i, rec, {"kind", "source"}, prefix="receive.")
                if rkind == "alone":
                    counts["rides_alone"] += 1
                elif way == "home" and mode == "run":
                    counts["rides_without_receiver"] += 1
                    doubtful.append(_issue("usual_rides", i, "receive", "ride_without_receiver"))
            else:
                wrong.append(_issue("usual_rides", i, "receive.kind", "invalid_enum"))
            if "source" in rec and (not isinstance(rec["source"], str) or rec["source"] not in SOURCES):
                wrong.append(_issue("usual_rides", i, "receive.source", "invalid_enum"))

        if wd is not None and way is not None:
            counts["rides_by_weekday_way"][wd][way] += 1
        if cid is not None and way == "home":
            children_with_ride_home.add(cid)
    counts["usual_rides"] = len(sections["usual_rides"])

    # Doubtful: children without a ride home
    for i, cid, _, _ in child_labels:
        if cid not in children_with_ride_home:
            counts["children_without_ride_home"] += 1
            doubtful.append(_issue("children", i, "child", "child_without_ride_home"))
        if cid not in children_with_guardian:
            doubtful.append(_issue("children", i, "child", "child_without_guardian"))

    # Doubtful: equal child names (with and without tell)
    by_label: dict[str, list[tuple[int, bool]]] = defaultdict(list)
    for row_i, _, norm_lbl, has_tell in child_labels:
        by_label[norm_lbl].append((row_i, has_tell))
    for _, entries in sorted(by_label.items(), key=lambda kv: kv[1][0][0]):
        if len(entries) >= 2:
            counts["equal_names"] += 1
            rows_with = [ri for ri, ht in entries if ht]
            rows_without = [ri for ri, ht in entries if not ht]
            if rows_with:
                doubtful.append(_issue("children", rows_with[0], "label", "same_name_with_tell", rows=rows_with))
            if rows_without:
                doubtful.append(_issue("children", rows_without[0], "label", "same_name_without_tell", rows=rows_without))

    # Doubtful: similar child names (differ by one letter or a space)
    uniq_labels: list[tuple[str, list[int]]] = [
        (lbl, [ri for ri, _ in ents]) for lbl, ents in sorted(by_label.items(), key=lambda kv: kv[1][0][0])
    ]
    for a_i in range(len(uniq_labels)):
        lbl_a, rows_a = uniq_labels[a_i]
        compact_a = "".join(lbl_a.split())
        for b_i in range(a_i + 1, len(uniq_labels)):
            lbl_b, rows_b = uniq_labels[b_i]
            compact_b = "".join(lbl_b.split())
            if compact_a == compact_b:
                counts["similar_names"] += 1
                doubtful.append(_issue("children", rows_a[0], "label", "similar_name_space", rows=[rows_a[0], rows_b[0]]))
            elif _levenshtein_is_one(lbl_a, lbl_b):
                counts["similar_names"] += 1
                doubtful.append(
                    _issue("children", rows_a[0], "label", "similar_name_one_char", rows=[rows_a[0], rows_b[0]])
                )

    # Doubtful: phones shared by multiple guardians / families
    for _, ents in sorted(phone_rows.items(), key=lambda kv: kv[1][0][0]):
        if len(ents) >= 2:
            counts["shared_phones"] += 1
            g_rows = [ri for ri, _ in ents]
            fam_sets = [guardian_children.get(gid, set()) for _, gid in ents if gid is not None]
            diff_families = False
            for x in range(len(fam_sets)):
                for y in range(x + 1, len(fam_sets)):
                    if fam_sets[x] and fam_sets[y] and fam_sets[x].isdisjoint(fam_sets[y]):
                        diff_families = True
                        break
                if diff_families:
                    break
            if diff_families:
                counts["shared_phones_different_families"] += 1
            doubtful.append(
                _issue("guardians", g_rows[0], "phone", "shared_phone", rows=g_rows, different_families=diff_families)
            )

    if len(wrong) == 0:
        if not _first_two_weeks_weekdays(academy, start_date):
            doubtful.append(_issue("periods", None, "spans", "no_days_compared"))
        else:
            wrong.extend(_verify_two_weeks_file_day_lists(academy, sections["usual_rides"], start_date=start_date))

    return {"ok": len(wrong) == 0, "wrong": wrong, "doubtful": doubtful, "counts": counts}


def _choose_check_start_date(academy: dict[str, Any], start_date: str | None) -> date | None:
    if start_date is not None:
        return _parse_date(start_date)
    starts: list[date] = []
    active_starts: list[date] = []
    for p in academy.get("periods") or []:
        is_act = bool(p.get("active"))
        for sp in p.get("spans") or []:
            d = _parse_date(sp.get("from"))
            if d is not None:
                starts.append(d)
                if is_act:
                    active_starts.append(d)
    pool = active_starts or starts
    if not pool:
        return None
    earliest = min(pool)
    today_kst = datetime.now(timezone(timedelta(hours=9))).date()
    return max(today_kst, earliest)


def _compare_day_lists_for_date(
    d_str: str,
    wd: str,
    period_id: str,
    day_obj: dict[str, Any],
    usual_rides: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compare GET /api/day output against file rides for date d_str."""
    issues: list[dict[str, Any]] = []
    closed = day_obj.get("closed")
    if isinstance(closed, dict) and closed.get("state") == "closed":
        return issues

    # Expected rides active on d_str in period_id
    expected_by_child_way: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    expected_child_rows: dict[str, int] = {}
    expected_run_child_rows: dict[tuple[str, str], int] = {}
    for row_idx, r in enumerate(usual_rides):
        if r.get("period") != period_id or r.get("weekday") != wd:
            continue
        df = _parse_date(r.get("from"))
        dt = _parse_date(r.get("to")) if r.get("to") is not None else None
        cur = _parse_date(d_str)
        if df is None or cur is None:
            continue
        if cur < df or (dt is not None and cur > dt):
            continue
        cid = r["child"]
        way = r["way"]
        expected_child_rows.setdefault(cid, row_idx)
        expected_by_child_way[(cid, way)] = (row_idx, r)
        if r.get("mode") == "run" and r.get("run") is not None:
            expected_run_child_rows[(r["run"], cid)] = row_idx

    # 1. Check day["children"] (no missing, no doubled, matching mode/run)
    child_entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c_obj in day_obj.get("children") or []:
        child_entries[c_obj["child"]].append(c_obj)

    for cid, entries in sorted(child_entries.items()):
        if len(entries) > 1:
            issues.append(
                _issue(
                    "usual_rides",
                    expected_child_rows.get(cid),
                    "child",
                    "child_doubled_in_day_list",
                    date=d_str,
                )
            )
        elif cid not in expected_child_rows:
            ent = entries[0]
            if (ent.get("in") or {}).get("mode", "none") != "none" or (ent.get("home") or {}).get("mode", "none") != "none":
                issues.append(
                    _issue("usual_rides", None, "child", "unexpected_child_in_day_list", date=d_str)
                )

    for cid, row_idx in sorted(expected_child_rows.items(), key=lambda kv: kv[1]):
        if cid not in child_entries:
            issues.append(
                _issue("usual_rides", row_idx, "child", "child_missing_from_day_list", date=d_str)
            )

    for (cid, way), (row_idx, r) in sorted(expected_by_child_way.items(), key=lambda kv: kv[1][0]):
        if cid not in child_entries:
            continue
        got_way = child_entries[cid][0].get(way) or {}
        if got_way.get("mode") != r.get("mode") or got_way.get("run") != r.get("run"):
            issues.append(
                _issue("usual_rides", row_idx, "child", "ride_mismatch_in_day_list", date=d_str)
            )

    # 2. Check day["runs"] entries (exact match of run riders: no missing, no doubled, no extra)
    got_run_child_counts: Counter[tuple[str, str]] = Counter()
    for robj in day_obj.get("runs") or []:
        if robj.get("cancelled"):
            continue
        rid = robj.get("run")
        for ent in robj.get("entries") or []:
            got_run_child_counts[(rid, ent["child"])] += 1

    for (rid, cid), row_idx in sorted(expected_run_child_rows.items(), key=lambda kv: kv[1]):
        cnt = got_run_child_counts.get((rid, cid), 0)
        if cnt == 0:
            issues.append(
                _issue("usual_rides", row_idx, "run", "child_missing_from_run_list", date=d_str)
            )
        elif cnt > 1:
            issues.append(
                _issue("usual_rides", row_idx, "run", "child_doubled_in_run_list", date=d_str)
            )

    for (rid, cid), cnt in sorted(got_run_child_counts.items()):
        if (rid, cid) not in expected_run_child_rows:
            issues.append(
                _issue("usual_rides", expected_child_rows.get(cid), "run", "unexpected_child_in_run_list", date=d_str)
            )

    return issues


def _first_two_weeks_weekdays(academy: dict[str, Any], start_date: str | None) -> list[tuple[str, str, str]]:
    """Return [(date_str, weekday, period_id), ...] for non-closed weekdays in first two weeks."""
    from studio.rules import period_for_date

    start_d = _choose_check_start_date(academy, start_date)
    if start_d is None:
        return []
    periods = academy.get("periods") or []
    closed = {cd["date"] for cd in (academy.get("closed_days") or []) if cd.get("state") == "closed"}
    out: list[tuple[str, str, str]] = []
    for offset in range(14):
        cur = start_d + timedelta(days=offset)
        if cur.weekday() >= 5:
            continue
        d_str = cur.isoformat()
        if d_str in closed:
            continue
        p = period_for_date(periods, d_str)
        if p is None:
            continue
        out.append((d_str, WEEKDAYS[cur.weekday()], p["period"]))
    return out


def _verify_two_weeks_file_day_lists(
    academy: dict[str, Any],
    usual_rides: list[dict[str, Any]],
    *,
    start_date: str | None = None,
) -> list[dict[str, Any]]:
    """Run studio.rules.compute_day (same function as GET /api/day) over first two weeks."""
    from studio.rules import compute_day

    days = _first_two_weeks_weekdays(academy, start_date)
    if not days:
        return []

    ws_map: dict[tuple[str, str], dict[str, str]] = {}
    for per in academy.get("periods") or []:
        pid = per["period"]
        for wd in WEEKDAYS:
            ws_map[(pid, wd)] = {"in": "draft", "home": "draft"}

    runs_norm = [
        {
            "period": r["period"],
            "weekday": r["weekday"],
            "run": r["run"],
            "van": r["van"],
            "way": r["way"],
            "leaves": r["leaves"],
            "ends": r.get("ends"),
            "from": r["from"],
            "to": r.get("to"),
        }
        for r in (academy.get("runs") or [])
    ]
    rides_norm = []
    for r in usual_rides:
        rec = r["receive"]
        rkind = rec["kind"]
        r_out_rec: dict[str, Any] = {"kind": rkind, "source": rec.get("source", "table")}
        if rkind == "call":
            who = rec["who"]
            r_out_rec["who"] = {"id": who["id"] if isinstance(who, dict) else who}
        rides_norm.append(
            {
                "period": r["period"],
                "child": r["child"],
                "weekday": r["weekday"],
                "way": r["way"],
                "mode": r["mode"],
                "run": r.get("run"),
                "stop": r.get("stop"),
                "receive": r_out_rec,
                "source": r.get("source", "table"),
                "at": r.get("at"),
                "please_look": bool(r.get("please_look", False)),
                "from": r["from"],
                "to": r.get("to"),
            }
        )
    enr_norm = [
        {
            "enrolment": en["enrolment"],
            "child": en["child"],
            "subject": en["subject"],
            "joined": en["joined"],
            "left": en.get("left"),
            "leave_reason": en.get("leave_reason"),
            "terms": list(en.get("terms") or []),
        }
        for en in (academy.get("enrolments") or [])
    ]

    issues: list[dict[str, Any]] = []
    for d_str, wd, pid in days:
        now_dt = datetime.fromisoformat(f"{d_str}T08:00:00+09:00").astimezone(timezone.utc)
        day_obj = compute_day(
            date_str=d_str,
            now_dt=now_dt,
            gen=1,
            version=0,
            academy=academy,
            day_changes=[],
            run_day_overrides=[],
            arrivals=[],
            issues=[],
            choices=[],
            weekday_states=ws_map,
            usual_rides=rides_norm,
            usual_runs=runs_norm,
            enrolments=enr_norm,
            deleted_children=set(),
            fresh_rides={},
            reference_today=d_str,
            arrivals_used=False,
        )
        issues.extend(_compare_day_lists_for_date(d_str, wd, pid, day_obj, usual_rides))
    return issues


def _verify_two_weeks_db_day_lists(
    conn: db.PGConn,
    academy: dict[str, Any],
    *,
    start_date: str | None = None,
) -> list[dict[str, Any]]:
    """Inside load's DB transaction, compare GET /api/day output (from DB) against file rides."""
    from studio.store import compute_day_from_snapshot

    days = _first_two_weeks_weekdays(academy, start_date)
    if not days:
        return [_issue("periods", None, "spans", "no_days_compared")]
    usual_rides = academy.get("usual_rides") or []
    issues: list[dict[str, Any]] = []
    for d_str, wd, pid in days:
        snap = conn.one("SELECT app._read_day_rows_ex($1::date, true, false)", [d_str])[0]
        now_dt = datetime.fromisoformat(f"{d_str}T08:00:00+09:00").astimezone(timezone.utc)
        day_obj = compute_day_from_snapshot(snap, now_dt)
        issues.extend(_compare_day_lists_for_date(d_str, wd, pid, day_obj, usual_rides))
    if issues:
        raise FirstLoadError("day_list_mismatch", issues)
    return []


def _expected_table_rows(academy: dict[str, Any], *, force_draft: bool = True) -> dict[str, list[tuple[Any, ...]]]:
    """Build sorted canonical row tuples matching _TABLE_SELECTS for every target table."""
    persons = academy.get("persons") or []
    head_person = next((p["person"] for p in persons if p.get("role") == "head"), None)
    if head_person is None and persons:
        head_person = persons[0]["person"]

    person_rows = sorted({(p["person"],) for p in persons})
    profile_rows = sorted({(p["person"], p["label"]) for p in persons if p.get("label")})
    role_rows = sorted({(p["person"], p["role"]) for p in persons if p.get("role") in ("head", "keeper")})
    device_rows = sorted(
        {
            (
                d["device"],
                d.get("person") or head_person,
                d["kind"],
                d["state"],
                _parse_ts_utc_str(d.get("last_seen")),
            )
            for d in (academy.get("devices") or [])
        }
    )
    vehicle_rows = sorted({(v["van"], v["number"], v.get("seats")) for v in (academy.get("vehicles") or [])})
    place_rows = sorted({(pl["place"], pl["label"]) for pl in (academy.get("places") or [])})
    guardian_rows = sorted({(g["person"], g.get("label"), g.get("phone")) for g in (academy.get("guardians") or [])})
    child_rows = sorted(
        {
            (
                c["child"],
                c["label"],
                c.get("tell"),
                c.get("birth_year"),
                bool(c.get("preschool", False)),
                bool(c.get("provisional", False)),
            )
            for c in (academy.get("children") or [])
        }
    )
    sn_rows = sorted({(sn["short_name"], sn["word"], sn["child"]) for sn in (academy.get("short_names") or [])})
    cg_rows = sorted(
        {
            (
                cg["child"],
                cg["person"],
                cg["relation"],
                bool(cg.get("is_contact", False)),
                bool(cg.get("may_call", True)),
            )
            for cg in (academy.get("child_guardians") or [])
        }
    )
    period_rows = sorted(
        {
            (per["period"], per["title"], bool(per.get("active", False)), per.get("copied_from"))
            for per in (academy.get("periods") or [])
        }
    )
    span_rows = sorted(
        (per["period"], sp["from"], sp.get("to"))
        for per in (academy.get("periods") or [])
        for sp in (per.get("spans") or [])
    )
    closed_rows = sorted(
        {(cd["date"], cd["kind"], cd["state"]) for cd in (academy.get("closed_days") or [])}
    )

    active_ws = {ws["weekday"]: ws for ws in (academy.get("weekday_states") or [])}
    ws_rows_set: set[tuple[str, str, str, str]] = set()
    for per in academy.get("periods") or []:
        pid = per["period"]
        if per.get("active"):
            for wd, ws in active_ws.items():
                for way in ("in", "home"):
                    state = "draft" if force_draft else ws[way]
                    ws_rows_set.add((pid, wd, way, state))
        else:
            for wd in DEFAULT_WEEKDAYS_DRAFT:
                for way in ("in", "home"):
                    ws_rows_set.add((pid, wd, way, "draft"))
    ws_rows = sorted(ws_rows_set)

    run_rows = sorted(
        (
            r["period"],
            r["weekday"],
            r["run"],
            r["van"],
            r["way"],
            r["leaves"],
            r.get("ends"),
            r.get("from", "2027-01-04"),
            r.get("to"),
        )
        for r in (academy.get("runs") or [])
    )
    enr_rows = sorted(
        {
            (
                en["enrolment"],
                en["child"],
                en["subject"],
                en["joined"],
                en.get("left"),
                en.get("leave_reason"),
            )
            for en in (academy.get("enrolments") or [])
        }
    )
    term_rows = sorted(
        (
            en["enrolment"],
            tm["from"],
            tm.get("to"),
            tm["times_per_week"],
            None if tm.get("weekdays") is None else json.dumps(tm["weekdays"], ensure_ascii=False),
        )
        for en in (academy.get("enrolments") or [])
        for tm in (en.get("terms") or [])
    )
    ride_rows = []
    for ur in academy.get("usual_rides") or []:
        rec = ur["receive"]
        rkind = rec["kind"]
        rperson = None
        if rkind == "call":
            who = rec["who"]
            rperson = who["id"] if isinstance(who, dict) else who
        ride_rows.append(
            (
                ur["period"],
                ur["child"],
                ur["weekday"],
                ur["way"],
                ur["mode"],
                ur.get("run"),
                ur.get("stop"),
                rkind,
                rperson,
                rec.get("source", "table"),
                ur.get("source", "table"),
                ur.get("at"),
                bool(ur.get("please_look", False)),
                ur["from"],
                ur.get("to"),
            )
        )
    ride_rows.sort()

    # Sort with PostgreSQL-compatible NULLS LAST on nullable trailing date columns
    def _null_last_sort(rows: list[tuple[Any, ...]], key_idxs: tuple[int, ...]) -> list[tuple[Any, ...]]:
        return sorted(rows, key=lambda r: tuple((r[i] is None, "" if r[i] is None else r[i]) for i in key_idxs))

    return {
        "person": person_rows,
        "person_profile": profile_rows,
        "role_grant": role_rows,
        "device": device_rows,
        "vehicle": vehicle_rows,
        "place": place_rows,
        "guardian": guardian_rows,
        "child": child_rows,
        "short_name": sn_rows,
        "child_guardian": cg_rows,
        "period": period_rows,
        "period_span": _null_last_sort(span_rows, (0, 1, 2)),
        "closed_day": closed_rows,
        "weekday_state": ws_rows,
        "usual_run": _null_last_sort(run_rows, (0, 1, 2, 7, 8)),
        "enrolment": enr_rows,
        "enrolment_term": _null_last_sort(term_rows, (0, 1, 2)),
        "usual_ride": _null_last_sort(ride_rows, (0, 1, 2, 3, 13, 14)),
    }


def _norm_row_for_cmp(row: tuple[Any, ...]) -> tuple[Any, ...]:
    out = []
    for v in row:
        if isinstance(v, str) and v.startswith("["):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    out.append(json.dumps(parsed, ensure_ascii=False))
                    continue
            except json.JSONDecodeError:
                pass
        out.append(v)
    return tuple(out)


def _hash_row(row: tuple[Any, ...]) -> str:
    payload = json.dumps(list(row), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _diff_keyed(
    file_rows: list[tuple[Any, ...]],
    db_rows: list[tuple[Any, ...]],
    key_len: int,
) -> dict[str, int]:
    f_map: dict[tuple[Any, ...], Counter[tuple[Any, ...]]] = defaultdict(Counter)
    d_map: dict[tuple[Any, ...], Counter[tuple[Any, ...]]] = defaultdict(Counter)
    for r in file_rows:
        nr = _norm_row_for_cmp(r)
        f_map[nr[:key_len]][nr] += 1
    for r in db_rows:
        nr = _norm_row_for_cmp(r)
        d_map[nr[:key_len]][nr] += 1
    new = changed = gone = 0
    for k in set(f_map) | set(d_map):
        fc = f_map.get(k)
        dc = d_map.get(k)
        if not dc:
            new += sum(fc.values()) if fc else 0
        elif not fc:
            gone += sum(dc.values())
        elif fc != dc:
            # Count matching unchanged rows, remaining are changed/new/gone
            common = sum((fc & dc).values())
            f_rem = sum(fc.values()) - common
            d_rem = sum(dc.values()) - common
            paired = min(f_rem, d_rem)
            changed += paired
            new += f_rem - paired
            gone += d_rem - paired
    return {"new": new, "changed": changed, "gone": gone}


_DIFF_KEY_LENS: dict[str, int] = {
    "person": 1,
    "person_profile": 1,
    "role_grant": 2,
    "device": 1,
    "vehicle": 1,
    "place": 1,
    "guardian": 1,
    "child": 1,
    "short_name": 1,
    "child_guardian": 2,
    "period": 1,
    "period_span": 2,
    "closed_day": 1,
    "weekday_state": 3,
    "usual_run": 3,
    "enrolment": 1,
    "enrolment_term": 2,
    "usual_ride": 4,
}

_SECTION_DIFF_NAMES: dict[str, str] = {
    "person": "persons",
    "person_profile": "person_profiles",
    "role_grant": "role_grants",
    "device": "devices",
    "vehicle": "vehicles",
    "place": "places",
    "guardian": "guardians",
    "child": "children",
    "short_name": "short_names",
    "child_guardian": "child_guardians",
    "period": "periods",
    "period_span": "period_spans",
    "closed_day": "closed_days",
    "weekday_state": "weekday_states",
    "usual_run": "runs",
    "enrolment": "enrolments",
    "enrolment_term": "enrolment_terms",
    "usual_ride": "usual_rides",
}


def _maybe_set_owner_role(conn: db.PGConn) -> None:
    """Elevate locally inside a transaction to studio_app_owner when connected as studio_app_host."""
    row = conn.one(
        "SELECT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
        "CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'studio_app_owner') "
        "THEN pg_has_role(current_user, 'studio_app_owner', 'MEMBER') ELSE false END"
    )
    if row and not row[0] and row[1]:
        conn.execute("SET LOCAL ROLE studio_app_owner")


def show_diff(
    dsn: str,
    academy: dict[str, Any],
    *,
    force_draft: bool = True,
    conn: db.PGConn | None = None,
) -> dict[str, dict[str, int]]:
    """Compare file with DB and return {section: {new, changed, gone}} counts only."""
    chk = check_data(academy)
    if not chk["ok"]:
        raise FirstLoadError("check_failed", chk["wrong"])
    expected = _expected_table_rows(academy, force_draft=force_draft)

    def _run(c: db.PGConn) -> dict[str, dict[str, int]]:
        with c.tx():
            _maybe_set_owner_role(c)
            result: dict[str, dict[str, int]] = {}
            for tbl in TARGET_TABLES:
                db_rows = c.query(_TABLE_SELECTS[tbl])
                out_name = _SECTION_DIFF_NAMES[tbl]
                result[out_name] = _diff_keyed(expected[tbl], db_rows, _DIFF_KEY_LENS[tbl])
            return result

    if conn is not None:
        return _run(conn)
    with db.connect(dsn) as c:
        return _run(c)


def _truncate_all(conn: db.PGConn) -> None:
    conn.execute("TRUNCATE TABLE " + ", ".join(f"app.{t}" for t in ALL_TRUNCATE_TABLES) + " RESTART IDENTITY CASCADE")


def _ensure_manifest_table(conn: db.PGConn) -> None:
    has_schema = conn.one("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'studio_meta')")[0]
    if not has_schema:
        conn.execute("CREATE SCHEMA IF NOT EXISTS studio_meta")
        conn.execute("REVOKE ALL ON SCHEMA studio_meta FROM PUBLIC")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS studio_meta.first_load_manifest (
          table_name text PRIMARY KEY,
          row_hashes jsonb NOT NULL,
          row_count int NOT NULL,
          file_sha256 text,
          loaded_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    conn.execute("REVOKE ALL ON TABLE studio_meta.first_load_manifest FROM PUBLIC")


def _is_trial_database(conn: db.PGConn) -> bool:
    reg = conn.one("SELECT to_regclass('studio_meta.trial_mark')")[0]
    if reg is None:
        return False
    return bool(conn.one("SELECT count(*) FROM studio_meta.trial_mark")[0] > 0)


def _check_empty_for_first_load(conn: db.PGConn) -> None:
    if _is_trial_database(conn):
        raise FirstLoadError(
            "trial_database_marked",
            [_issue("studio_meta", None, "trial_mark", "trial_database_marked")],
        )
    for tbl in ACTIVITY_TABLES:
        cnt = conn.one(f"SELECT count(*) FROM app.{tbl}")[0]
        if cnt != 0:
            raise FirstLoadError("database_not_empty", [_issue(tbl, None, tbl, "table_not_empty", rows=cnt)])
    for tbl in TARGET_TABLES:
        cnt = conn.one(_TABLE_RAW_COUNT_SQL[tbl])[0]
        if cnt != 0:
            raise FirstLoadError("database_not_empty", [_issue(tbl, None, tbl, "table_not_empty", rows=cnt)])


def _check_safe_for_again(conn: db.PGConn) -> None:
    # 1. Refuse if any press or operational activity exists.
    for tbl in ACTIVITY_TABLES:
        cnt = conn.one(f"SELECT count(*) FROM app.{tbl}")[0]
        if cnt != 0:
            raise FirstLoadError(
                "press_or_activity_exists",
                [_issue(tbl, None, tbl, "press_or_activity_exists", rows=cnt)],
            )
    for tbl in ("usual_run", "usual_ride", "enrolment", "enrolment_term"):
        cnt = conn.one(f"SELECT count(*) FROM app.{tbl} WHERE press_id IS NOT NULL")[0]
        if cnt != 0:
            raise FirstLoadError(
                "press_or_activity_exists",
                [_issue(tbl, None, tbl, "press_or_activity_exists", rows=cnt)],
            )

    # 2. Verify studio_meta.first_load_manifest exists and matches EVERY row in EVERY non-empty target table.
    exists = conn.one("SELECT to_regclass('studio_meta.first_load_manifest')")[0]
    manifest: dict[str, Counter[str]] = {}
    if exists is not None:
        for tname, hashes in conn.query("SELECT table_name, row_hashes FROM studio_meta.first_load_manifest"):
            manifest[tname] = Counter(hashes)

    for tbl in TARGET_TABLES:
        rows = conn.query(_OWNERSHIP_SELECTS[tbl])
        if not rows:
            continue
        if tbl not in manifest:
            raise FirstLoadError(
                "table_not_owned",
                [_issue(tbl, None, tbl, "table_not_owned", rows=len(rows))],
            )
        cur_hashes = Counter(_hash_row(r) for r in rows)
        if cur_hashes != manifest[tbl]:
            raise FirstLoadError(
                "foreign_row_in_table",
                [_issue(tbl, None, tbl, "foreign_row_in_table", rows=len(rows))],
            )


def _insert_table_rows(
    conn: db.PGConn,
    expected: dict[str, list[tuple[Any, ...]]],
    step_hook: Callable[[str, int], None] | None = None,
) -> None:
    def _tick(name: str, n: int) -> None:
        if step_hook is not None:
            step_hook(name, n)

    conn.execute("INSERT INTO app.generation(id) VALUES (1) ON CONFLICT (id) DO NOTHING")

    _tick("person", 1)
    if expected["person"]:
        payload = [{"id": r[0]} for r in expected["person"]]
        conn.execute(
            "INSERT INTO app.person(id) SELECT id FROM jsonb_to_recordset($1::jsonb) AS x(id text)",
            [payload],
        )

    _tick("person_profile", 2)
    if expected["person_profile"]:
        payload = [{"person_id": r[0], "label": r[1]} for r in expected["person_profile"]]
        conn.execute(
            "INSERT INTO app.person_profile(person_id, label) "
            "SELECT person_id, label FROM jsonb_to_recordset($1::jsonb) AS x(person_id text, label text)",
            [payload],
        )

    _tick("role_grant", 3)
    if expected["role_grant"]:
        payload = [{"person_id": r[0], "role": r[1]} for r in expected["role_grant"]]
        conn.execute(
            "INSERT INTO app.role_grant(person_id, role) "
            "SELECT person_id, role FROM jsonb_to_recordset($1::jsonb) AS x(person_id text, role text)",
            [payload],
        )

    _tick("device", 4)
    if expected["device"]:
        payload = [
            {"id": r[0], "person_id": r[1], "kind": r[2], "state": r[3], "last_seen": r[4]}
            for r in expected["device"]
        ]
        conn.execute(
            "INSERT INTO app.device(id, person_id, kind, state, last_seen) "
            "SELECT id, person_id, kind, state, last_seen::timestamptz "
            "FROM jsonb_to_recordset($1::jsonb) AS x(id text, person_id text, kind text, state text, last_seen text)",
            [payload],
        )

    _tick("vehicle", 5)
    if expected["vehicle"]:
        payload = [{"id": r[0], "plate_number": r[1], "seats": r[2]} for r in expected["vehicle"]]
        conn.execute(
            "INSERT INTO app.vehicle(id, plate_number, seats) "
            "SELECT id, plate_number, seats FROM jsonb_to_recordset($1::jsonb) AS x(id text, plate_number text, seats int)",
            [payload],
        )

    _tick("place", 6)
    if expected["place"]:
        payload = [{"id": r[0], "label": r[1]} for r in expected["place"]]
        conn.execute(
            "INSERT INTO app.place(id, label) "
            "SELECT id, label FROM jsonb_to_recordset($1::jsonb) AS x(id text, label text)",
            [payload],
        )

    _tick("guardian", 7)
    if expected["guardian"]:
        payload = [{"id": r[0], "label": r[1], "phone": r[2]} for r in expected["guardian"]]
        conn.execute(
            "INSERT INTO app.guardian(id, label, phone) "
            "SELECT id, label, phone FROM jsonb_to_recordset($1::jsonb) AS x(id text, label text, phone text)",
            [payload],
        )

    _tick("child", 8)
    if expected["child"]:
        payload = [
            {
                "id": r[0],
                "label": r[1],
                "tell": r[2],
                "birth_year": r[3],
                "preschool": r[4],
                "provisional": r[5],
            }
            for r in expected["child"]
        ]
        conn.execute(
            "INSERT INTO app.child(id, label, tell, birth_year, preschool, provisional) "
            "SELECT id, label, tell, birth_year, preschool, provisional "
            "FROM jsonb_to_recordset($1::jsonb) "
            "AS x(id text, label text, tell text, birth_year int, preschool bool, provisional bool)",
            [payload],
        )

    _tick("short_name", 9)
    if expected["short_name"]:
        payload = [{"id": r[0], "word": r[1], "child_id": r[2]} for r in expected["short_name"]]
        conn.execute(
            "INSERT INTO app.short_name(id, word, child_id) "
            "SELECT id, word, child_id FROM jsonb_to_recordset($1::jsonb) AS x(id text, word text, child_id text)",
            [payload],
        )

    _tick("child_guardian", 10)
    if expected["child_guardian"]:
        payload = [
            {"child_id": r[0], "person_id": r[1], "relation": r[2], "is_contact": r[3], "may_call": r[4]}
            for r in expected["child_guardian"]
        ]
        conn.execute(
            "INSERT INTO app.child_guardian(child_id, person_id, relation, is_contact, may_call) "
            "SELECT child_id, person_id, relation, is_contact, may_call "
            "FROM jsonb_to_recordset($1::jsonb) "
            "AS x(child_id text, person_id text, relation text, is_contact bool, may_call bool)",
            [payload],
        )

    _tick("period", 11)
    if expected["period"]:
        payload = [{"id": r[0], "title": r[1], "active": r[2], "copied_from": r[3]} for r in expected["period"]]
        conn.execute(
            "INSERT INTO app.period(id, title, active, copied_from) "
            "SELECT id, title, active, copied_from "
            "FROM jsonb_to_recordset($1::jsonb) AS x(id text, title text, active bool, copied_from text)",
            [payload],
        )

    if expected["period_span"]:
        payload = [{"period_id": r[0], "from_day": r[1], "to_day": r[2]} for r in expected["period_span"]]
        conn.execute(
            "INSERT INTO app.period_span(period_id, from_day, to_day) "
            "SELECT period_id, from_day::date, to_day::date "
            "FROM jsonb_to_recordset($1::jsonb) AS x(period_id text, from_day text, to_day text)",
            [payload],
        )

    if expected["closed_day"]:
        payload = [{"day": r[0], "kind": r[1], "state": r[2]} for r in expected["closed_day"]]
        conn.execute(
            "INSERT INTO app.closed_day(day, kind, state) "
            "SELECT day::date, kind, state "
            "FROM jsonb_to_recordset($1::jsonb) AS x(day text, kind text, state text)",
            [payload],
        )

    if expected["weekday_state"]:
        payload = [{"period_id": r[0], "weekday": r[1], "way": r[2], "state": r[3]} for r in expected["weekday_state"]]
        conn.execute(
            "INSERT INTO app.weekday_state(period_id, weekday, way, state) "
            "SELECT period_id, weekday, way, state "
            "FROM jsonb_to_recordset($1::jsonb) AS x(period_id text, weekday text, way text, state text)",
            [payload],
        )

    _tick("usual_run", 12)
    if expected["usual_run"]:
        payload = [
            {
                "period_id": r[0],
                "weekday": r[1],
                "run_id": r[2],
                "vehicle_id": r[3],
                "way": r[4],
                "leaves": r[5],
                "ends": r[6],
                "from_day": r[7],
                "to_day": r[8],
            }
            for r in expected["usual_run"]
        ]
        conn.execute(
            "INSERT INTO app.usual_run(period_id, weekday, run_id, vehicle_id, way, leaves, ends, from_day, to_day) "
            "SELECT period_id, weekday, run_id, vehicle_id, way, leaves, ends, from_day::date, to_day::date "
            "FROM jsonb_to_recordset($1::jsonb) "
            "AS x(period_id text, weekday text, run_id text, vehicle_id text, way text, leaves text, ends text, from_day text, to_day text)",
            [payload],
        )

    _tick("enrolment", 13)
    if expected["enrolment"]:
        payload = [
            {
                "id": r[0],
                "child_id": r[1],
                "subject": r[2],
                "joined_day": r[3],
                "left_day": r[4],
                "leave_reason": r[5],
            }
            for r in expected["enrolment"]
        ]
        conn.execute(
            "INSERT INTO app.enrolment(id, child_id, subject, joined_day, left_day, leave_reason) "
            "SELECT id, child_id, subject, joined_day::date, left_day::date, leave_reason "
            "FROM jsonb_to_recordset($1::jsonb) "
            "AS x(id text, child_id text, subject text, joined_day text, left_day text, leave_reason text)",
            [payload],
        )

    if expected["enrolment_term"]:
        payload = [
            {
                "enrolment_id": r[0],
                "from_day": r[1],
                "to_day": r[2],
                "times_per_week": r[3],
                "weekdays_json": r[4],
            }
            for r in expected["enrolment_term"]
        ]
        conn.execute(
            "INSERT INTO app.enrolment_term(enrolment_id, from_day, to_day, times_per_week, weekdays_json) "
            "SELECT enrolment_id, from_day::date, to_day::date, times_per_week, weekdays_json::jsonb "
            "FROM jsonb_to_recordset($1::jsonb) "
            "AS x(enrolment_id text, from_day text, to_day text, times_per_week int, weekdays_json text)",
            [payload],
        )

    _tick("usual_ride", 14)
    if expected["usual_ride"]:
        payload = [
            {
                "period_id": r[0],
                "child_id": r[1],
                "weekday": r[2],
                "way": r[3],
                "mode": r[4],
                "run_id": r[5],
                "stop_id": r[6],
                "receive_kind": r[7],
                "receive_person_id": r[8],
                "receive_source": r[9],
                "source": r[10],
                "ride_at": r[11],
                "please_look": r[12],
                "from_day": r[13],
                "to_day": r[14],
            }
            for r in expected["usual_ride"]
        ]
        conn.execute(
            "INSERT INTO app.usual_ride("
            "  period_id, child_id, weekday, way, mode, run_id, stop_id, "
            "  receive_kind, receive_person_id, receive_source, source, ride_at, please_look, from_day, to_day"
            ") SELECT "
            "  period_id, child_id, weekday, way, mode, run_id, stop_id, "
            "  receive_kind, receive_person_id, receive_source, source, ride_at, please_look, from_day::date, to_day::date "
            "FROM jsonb_to_recordset($1::jsonb) AS x("
            "  period_id text, child_id text, weekday text, way text, mode text, run_id text, stop_id text, "
            "  receive_kind text, receive_person_id text, receive_source text, source text, ride_at text, "
            "  please_look bool, from_day text, to_day text"
            ")",
            [payload],
        )


def _verify_readback(
    conn: db.PGConn,
    expected: dict[str, list[tuple[Any, ...]]],
    *,
    force_mismatch: bool = False,
) -> None:
    if force_mismatch:
        raise FirstLoadError("readback_mismatch", [_issue("child", 0, "row", "readback_mismatch")])
    sort_key = lambda row: tuple((type(v).__name__, repr(v)) for v in row)
    for tbl in TARGET_TABLES:
        got = sorted((_norm_row_for_cmp(r) for r in conn.query(_TABLE_SELECTS[tbl])), key=sort_key)
        exp = sorted((_norm_row_for_cmp(r) for r in expected[tbl]), key=sort_key)
        if got != exp:
            # Find first differing row index without printing values
            diff_row: int | None = None
            for i in range(max(len(got), len(exp))):
                if i >= len(got) or i >= len(exp) or got[i] != exp[i]:
                    diff_row = i
                    break
            raise FirstLoadError(
                "readback_mismatch",
                [_issue(tbl, diff_row, "row", "readback_mismatch", expected_rows=len(exp), actual_rows=len(got))],
            )


def _record_manifest(conn: db.PGConn, file_sha: str | None) -> None:
    _ensure_manifest_table(conn)
    conn.execute("DELETE FROM studio_meta.first_load_manifest")
    payload = []
    for tbl in TARGET_TABLES:
        rows = conn.query(_OWNERSHIP_SELECTS[tbl])
        hashes = [_hash_row(r) for r in rows]
        payload.append(
            {
                "table_name": tbl,
                "row_hashes": hashes,
                "row_count": len(hashes),
                "file_sha256": file_sha,
            }
        )
    conn.execute(
        "INSERT INTO studio_meta.first_load_manifest(table_name, row_hashes, row_count, file_sha256) "
        "SELECT table_name, row_hashes, row_count, file_sha256 "
        "FROM jsonb_to_recordset($1::jsonb) AS x(table_name text, row_hashes jsonb, row_count int, file_sha256 text)",
        [payload],
    )


def _load_check_rules_module() -> Any:
    import importlib.util

    mod_path = Path(__file__).resolve().parents[1] / "deploy" / "pg" / "check_rules.py"
    if not mod_path.is_file():
        raise FirstLoadError(
            "log_settings_checker_missing",
            [_issue(None, None, "db", "missing deploy/pg/check_rules.py; run deploy/install first")],
        )
    spec = importlib.util.spec_from_file_location("studio_deploy_check_rules", str(mod_path))
    if spec is None or spec.loader is None:
        raise FirstLoadError(
            "log_settings_checker_missing",
            [_issue(None, None, "db", "cannot load deploy/pg/check_rules.py; run deploy/install first")],
        )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_db_log_settings(conn: db.PGConn) -> None:
    """Refuse before writing anything when live pg_settings differ from deploy/install."""
    cr = _load_check_rules_module()
    with conn.tx():
        _maybe_set_owner_role(conn)
        row = conn.one(cr.LOG_SETTINGS_SQL)
    raw = row[0] if row else {}
    ok, reason = cr.verify_pg_log_settings_json(raw)
    if not ok:
        raise FirstLoadError(
            "log_settings_not_quiet",
            [_issue(None, None, "db", f"database log settings differ ({reason}); run deploy/install first")],
        )


def load_data(
    admin_dsn: str,
    academy: dict[str, Any],
    *,
    again: bool = False,
    clear: bool = False,
    force_draft: bool = True,
    record_manifest: bool = True,
    skip_check: bool = False,
    file_sha256: str | None = None,
    conn: db.PGConn | None = None,
    _step_hook: Callable[[str, int], None] | None = None,
    _force_verify_mismatch: bool = False,
) -> dict[str, Any]:
    """Validate and atomically load academy data in a single superuser transaction."""
    if not skip_check:
        chk = check_data(academy)
        if not chk["ok"]:
            raise FirstLoadError("check_failed", chk["wrong"])
        counts = chk["counts"]
        doubtful = chk["doubtful"]
    else:
        counts = {}
        doubtful = []

    expected = _expected_table_rows(academy, force_draft=force_draft)

    def _run_in_tx(c: db.PGConn) -> dict[str, Any]:
        with c.tx():
            _maybe_set_owner_role(c)
            if clear:
                _truncate_all(c)
            elif again:
                _check_safe_for_again(c)
                for tbl in _DELETE_ORDER:
                    c.execute(f"DELETE FROM app.{tbl}")
            else:
                _check_empty_for_first_load(c)

            _insert_table_rows(c, expected, step_hook=_step_hook)
            _verify_readback(c, expected, force_mismatch=_force_verify_mismatch)
            if not clear:
                for item in _verify_two_weeks_db_day_lists(c, academy):
                    if item not in doubtful:
                        doubtful.append(item)

            if record_manifest:
                _record_manifest(c, file_sha256)

        from datetime import datetime, timezone

        copy_after = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "ok": True,
            "mode": "clear" if clear else ("again" if again else "load"),
            "force_draft": force_draft,
            "rows": {tbl: len(expected[tbl]) for tbl in TARGET_TABLES},
            "counts": counts,
            "doubtful": doubtful,
            "copy_after": copy_after,
        }

    if conn is not None:
        return _run_in_tx(conn)
    with db.connect(admin_dsn) as c:
        return _run_in_tx(c)


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")


def _parse_cli(argv: list[str]) -> tuple[str, str, bool, str | None]:
    if not argv:
        raise FirstLoadError("usage", [_issue(None, None, "cli", "missing_command")])
    word = argv[0]
    if word not in ("check", "show", "load", "again"):
        raise FirstLoadError("usage", [_issue(None, None, "cli", "unknown_command")])
    rest = argv[1:]
    do_flag = False
    dsn = os.environ.get("DATABASE_URL", "").strip() or DEFAULT_HOST_DSN
    files: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--do":
            do_flag = True
        elif tok == "--dsn":
            if i + 1 >= len(rest):
                raise FirstLoadError("usage", [_issue(None, None, "cli", "missing_dsn_value")])
            dsn = rest[i + 1]
            i += 1
        elif tok.startswith("--dsn="):
            dsn = tok[6:]
        elif tok.startswith("-"):
            raise FirstLoadError("usage", [_issue(None, None, "cli", "unknown_flag")])
        else:
            files.append(tok)
        i += 1
    if len(files) != 1:
        raise FirstLoadError("usage", [_issue(None, None, "cli", "expected_one_file")])
    return word, files[0], do_flag, dsn


def main(argv: list[str] | None = None) -> int:
    try:
        word, filepath, do_flag, dsn = _parse_cli(sys.argv[1:] if argv is None else argv)
        if word in ("load", "again") and not do_flag:
            raise FirstLoadError("missing_do_flag", [_issue(None, None, "cli", "missing_do_flag")])
        data, file_sha = read_secure_json_file(filepath)

        if word == "check":
            report = check_data(data)
            _emit(report)
            return 0 if report["ok"] else 1

        if not dsn:
            raise FirstLoadError("missing_dsn", [_issue(None, None, "dsn", "missing_dsn")])

        if word == "show":
            diff = show_diff(dsn, data, force_draft=True)
            _emit(diff)
            return 0

        if word in ("load", "again"):
            with db.connect(dsn) as conn:
                check_db_log_settings(conn)
            res = load_data(dsn, data, again=(word == "again"), force_draft=True, record_manifest=True, file_sha256=file_sha)
            _emit(res)
            return 0

        raise FirstLoadError("usage", [_issue(None, None, "cli", "unknown_command")])
    except FirstLoadError as exc:
        _emit({"ok": False, "code": exc.code, "wrong": exc.issues})
        return 1
    except db.PGError as exc:
        # Emit only SQLSTATE code, never DB error message text that might echo a value.
        _emit({"ok": False, "code": "db_error", "sqlstate": exc.code})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
