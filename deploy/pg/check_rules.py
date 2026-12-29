#!/usr/bin/env python3
"""Shared PostgreSQL login rules checker for deploy/install and deploy/app-install.

Compares live PostgreSQL login rules and log settings against the fixed expected rules
defined in this module, and verifies deploy/pg/pg_hba.conf and deploy/pg/pg_ident.conf match them.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HBA_SQL = (
    "SELECT COALESCE(json_agg(json_build_object("
    "'type', type, 'database', database, 'user_name', user_name, "
    "'address', address, 'netmask', netmask, 'auth_method', auth_method, "
    "'options', options, 'error', error"
    ") ORDER BY rule_number), '[]'::json) FROM pg_hba_file_rules;"
)

IDENT_SQL = (
    "SELECT COALESCE(json_agg(json_build_object("
    "'map_name', map_name, 'sys_name', sys_name, "
    "'pg_username', pg_username, 'error', error"
    ") ORDER BY map_number), '[]'::json) FROM pg_ident_file_mappings;"
)

# Single shared list of quiet PostgreSQL logging settings for deploy/install,
# deploy/app-install, and studio.first_load.
QUIET_LOG_SETTINGS: dict[str, str] = {
    "log_error_verbosity": "terse",
    "log_statement": "none",
    "log_min_error_statement": "panic",
    "log_min_messages": "fatal",
    "log_parameter_max_length": "0",
    "log_parameter_max_length_on_error": "0",
    "log_min_duration_statement": "-1",
}

_LOG_NAMES_SQL = ", ".join(f"'{k}'" for k in QUIET_LOG_SETTINGS)
LOG_SETTINGS_SQL = (
    "SELECT COALESCE(json_object_agg(name, setting), '{}'::json) "
    f"FROM pg_settings WHERE name IN ({_LOG_NAMES_SQL});"
)


def log_settings_alter_sql() -> str:
    """Return ALTER SYSTEM statements for every setting in QUIET_LOG_SETTINGS."""
    lines: list[str] = []
    for name, value in QUIET_LOG_SETTINGS.items():
        if value.lstrip("-").isdigit():
            lines.append(f"ALTER SYSTEM SET {name} = {value};")
        else:
            lines.append(f"ALTER SYSTEM SET {name} = '{value}';")
    return "\n".join(lines) + "\n"


def verify_pg_log_settings_json(settings_json: str | dict[str, Any]) -> tuple[bool, str]:
    """Compare live pg_settings JSON against QUIET_LOG_SETTINGS."""
    if isinstance(settings_json, dict):
        got = settings_json
    else:
        try:
            got = json.loads(settings_json)
        except Exception:
            return False, "invalid JSON from pg_settings"
    if not isinstance(got, dict):
        return False, "unexpected shape from pg_settings"
    diffs: list[str] = []
    for name, want in QUIET_LOG_SETTINGS.items():
        actual = got.get(name)
        if str(actual) != want:
            diffs.append(f"{name}={actual!r} want {want!r}")
    if diffs:
        return False, "; ".join(diffs)
    return True, ""

DEFAULT_PG_SRC = Path(__file__).resolve().parent

EXPECTED_HBA_RULES: list[tuple[Any, ...]] = [
    ("local", ["all"], ["studio"], None, None, "peer", ("map=studio_admin",)),
    ("local", ["studio"], ["studio_app_host"], None, None, "peer", ("map=studio_host",)),
    ("local", ["studio"], ["studio_app"], None, None, "peer", ("map=studio_app",)),
    ("local", ["studio"], ["all"], None, None, "reject", ()),
]

EXPECTED_IDENT_MAPPINGS: list[tuple[str, str, str]] = [
    ("studio_admin", "postgres", "studio"),
    ("studio_host", "root", "studio_app_host"),
    ("studio_app", "studio-app", "studio_app"),
    ("studio_app", "root", "studio_app"),
]


def _strip_comment(line: str) -> str:
    return line.split("#", 1)[0].strip()


def load_expected_rules(pg_src: Path | str | None = None) -> tuple[list[tuple[Any, ...]], list[tuple[str, str, str]]]:
    """Parse expected pg_hba.conf and pg_ident.conf entries from pg_src."""
    base = Path(pg_src) if pg_src is not None else DEFAULT_PG_SRC
    hba_path = base / "pg_hba.conf"
    ident_path = base / "pg_ident.conf"

    want_hba: list[tuple[Any, ...]] = []
    for raw in hba_path.read_text(encoding="utf-8").splitlines():
        line = _strip_comment(raw)
        if not line:
            continue
        parts = line.split()
        if parts[0] != "local" or len(parts) < 4:
            raise ValueError(f"unsupported pg_hba.conf rule: {line}")
        want_hba.append(
            (
                parts[0],
                parts[1].split(","),
                parts[2].split(","),
                None,
                None,
                parts[3],
                tuple(parts[4:]),
            )
        )

    want_ident: list[tuple[str, str, str]] = []
    for raw in ident_path.read_text(encoding="utf-8").splitlines():
        line = _strip_comment(raw)
        if not line:
            continue
        parts = line.split()
        if len(parts) != 3:
            raise ValueError(f"unsupported pg_ident.conf mapping: {line}")
        want_ident.append((parts[0], parts[1], parts[2]))

    return want_hba, want_ident


def verify_pg_rules_json(
    hba_json: str,
    ident_json: str,
    pg_src: Path | str | None = None,
) -> tuple[bool, str]:
    """Compare live pg_hba_file_rules / pg_ident_file_mappings JSON (and pg_src if given) with pinned literals."""
    try:
        hba = json.loads(hba_json)
        ident = json.loads(ident_json)
    except Exception:
        return False, "invalid JSON from database rule views"
    if not isinstance(hba, list) or not isinstance(ident, list):
        return False, "unexpected shape from database rule views"
    if any(not isinstance(r, dict) or r.get("error") is not None for r in hba):
        return False, "pg_hba_file_rules contains an error entry"
    if any(not isinstance(r, dict) or r.get("error") is not None for r in ident):
        return False, "pg_ident_file_mappings contains an error entry"
    if len(hba) != len(EXPECTED_HBA_RULES):
        return False, f"pg_hba_file_rules count mismatch: got {len(hba)}, want {len(EXPECTED_HBA_RULES)}"
    for r, w in zip(hba, EXPECTED_HBA_RULES):
        opts = tuple(r.get("options") or ())
        got = (
            r.get("type"),
            r.get("database"),
            r.get("user_name"),
            r.get("address"),
            r.get("netmask"),
            r.get("auth_method"),
            opts,
        )
        if got != w:
            return False, f"pg_hba_file_rules mismatch: got {got!r}, want {w!r}"
    if len(ident) != len(EXPECTED_IDENT_MAPPINGS):
        return False, f"pg_ident_file_mappings count mismatch: got {len(ident)}, want {len(EXPECTED_IDENT_MAPPINGS)}"
    for im, wi in zip(ident, EXPECTED_IDENT_MAPPINGS):
        got_i = (im.get("map_name"), im.get("sys_name"), im.get("pg_username"))
        if got_i != wi:
            return False, f"pg_ident_file_mappings mismatch: got {got_i!r}, want {wi!r}"
    if pg_src is not None:
        try:
            src_hba, src_ident = load_expected_rules(pg_src)
        except (OSError, ValueError) as exc:
            return False, str(exc)
        if src_hba != EXPECTED_HBA_RULES:
            return False, "pg_hba.conf source does not match pinned rules"
        if src_ident != EXPECTED_IDENT_MAPPINGS:
            return False, "pg_ident.conf source does not match pinned mappings"
    return True, ""


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 1 and args[0] == "--log-alter-sql":
        sys.stdout.write(log_settings_alter_sql())
        return 0
    if len(args) == 1 and args[0] == "--log-query-sql":
        sys.stdout.write(LOG_SETTINGS_SQL + "\n")
        return 0
    if len(args) == 2 and args[0] == "--log-settings":
        ok, reason = verify_pg_log_settings_json(args[1])
        if not ok:
            print(reason, file=sys.stderr)
            return 1
        return 0
    if len(args) not in (2, 3):
        print(
            "usage: check_rules.py <hba_json> <ident_json> [pg_src] | --log-alter-sql | --log-query-sql | --log-settings <json>",
            file=sys.stderr,
        )
        return 2
    pg_src = Path(args[2]) if len(args) == 3 else DEFAULT_PG_SRC
    ok, reason = verify_pg_rules_json(args[0], args[1], pg_src)
    if not ok:
        print(reason, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
