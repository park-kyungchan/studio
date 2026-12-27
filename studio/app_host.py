"""Host-only administrative acts for the academy app (python3 -m studio app).

Every act goes through the exact same three database functions (api.read,
api.begin, api.commit) with a host session ({"host": true}) that the service's
PostgreSQL login (studio_app) is refused by the database itself.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from studio import db
from studio.undo_list import (
    MustNotUndoError,
    append_must_not_undo,
    init_must_not_undo,
    list_state as undo_list_state,
    read_must_not_undo,
    verify_must_not_undo,
)

HOST_SESSION: dict[str, Any] = {"host": True}
MIGRATION_002 = Path(__file__).resolve().parent.parent / "db" / "migrations" / "002_van.sql"


def _env_dsn() -> str:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        raise SystemExit("DATABASE_URL is required")
    return dsn


def _env_mnu() -> Path | None:
    val = os.environ.get("STUDIO_MUST_NOT_UNDO", "").strip()
    return Path(val) if val else None


def _env_copy_place() -> str | None:
    val = os.environ.get("STUDIO_COPY_PLACE", "").strip()
    if val:
        return val
    settings_val = os.environ.get("STUDIO_COPY_SETTINGS", "").strip()
    if settings_val:
        from studio.copies import load_settings

        return load_settings(settings_val)["copy_place"]
    return None


def host_list_begin(path: Path | str) -> tuple[int, dict[str, Any]]:
    """Create a brand new must-not-undo file with a checksummed begin line."""
    init_must_not_undo(path)
    return 200, {"ok": True, "path": str(path)}


def host_list_state(
    must_not_undo_path: Path | str | None,
    *,
    copy_place: str | Path | None = None,
    settings_path: str | Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Report sync state between host must-not-undo list and copy place."""
    if must_not_undo_path is None or not str(must_not_undo_path).strip():
        return 400, {"ok": False, "code": "must_not_undo_path_required"}
    cp: str | Path | None = copy_place
    if cp is None and settings_path is not None:
        from studio.copies import load_settings

        cp = load_settings(settings_path)["copy_place"]
    if cp is None:
        cp = _env_copy_place()
    st = undo_list_state(must_not_undo_path, cp)
    return (200 if st.get("host_ok") else 400), st


def host_address_on(
    *,
    tailscale_socket: Path | str = "/run/studio-tailscale/tailscaled.sock",
    app_socket: Path | str = "/run/studio-app/app.sock",
) -> tuple[int, dict[str, Any]]:
    """Expose app_socket over HTTPS via the second tailscaled; refuse if socket missing, signed out, or funnel is on."""
    ts_sock = str(tailscale_socket)
    if not Path(ts_sock).exists():
        return 400, {
            "ok": False,
            "code": "tailscale_socket_missing",
            "detail": f"tailscale socket not found: {ts_sock}; enable and start studio-tailscale.service first",
        }
    node_status_cmd = ["tailscale", f"--socket={ts_sock}", "status", "--json"]
    node_res = subprocess.run(node_status_cmd, capture_output=True, text=True, timeout=30)
    if node_res.returncode != 0:
        detail = " ".join((node_res.stderr or node_res.stdout).splitlines()).strip()
        return 400, {
            "ok": False,
            "code": "tailscale_not_signed_in",
            "detail": (
                f"studio-tailscale is not ready ({detail}); "
                f"run tailscale --socket={ts_sock} up --hostname=<name> first"
            ),
        }
    try:
        node_json = json.loads(node_res.stdout or "{}")
    except json.JSONDecodeError:
        return 500, {"ok": False, "code": "tailscale_status_invalid_json", "detail": "invalid JSON from tailscale status --json"}
    backend_state = node_json.get("BackendState")
    if backend_state != "Running":
        return 400, {
            "ok": False,
            "code": "tailscale_not_signed_in",
            "detail": (
                f"studio-tailscale is not signed in (state={backend_state or 'unknown'}); "
                f"run tailscale --socket={ts_sock} up --hostname=<name> first"
            ),
        }
    target = f"unix:{app_socket}"
    serve_cmd = ["tailscale", f"--socket={ts_sock}", "serve", "--bg", target]
    res = subprocess.run(serve_cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        return 500, {
            "ok": False,
            "code": "tailscale_serve_failed",
            "detail": " ".join((res.stderr or res.stdout).splitlines()).strip(),
        }
    status_cmd = ["tailscale", f"--socket={ts_sock}", "serve", "status", "--json"]
    st_res = subprocess.run(status_cmd, capture_output=True, text=True, timeout=30)
    if st_res.returncode != 0:
        return 500, {
            "ok": False,
            "code": "tailscale_status_failed",
            "detail": " ".join((st_res.stderr or st_res.stdout).splitlines()).strip(),
        }
    try:
        status_json = json.loads(st_res.stdout or "{}")
    except json.JSONDecodeError:
        return 500, {"ok": False, "code": "tailscale_status_invalid_json"}
    allow_funnel = status_json.get("AllowFunnel") or {}
    funnel_on = isinstance(allow_funnel, dict) and any(bool(v) for v in allow_funnel.values())
    if funnel_on:
        subprocess.run(
            ["tailscale", f"--socket={ts_sock}", "serve", "reset"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return 403, {"ok": False, "code": "funnel_detected", "funnel": True}
    return 200, {"ok": True, "funnel": False, "target": target, "socket": ts_sock}


def host_freeze_schema(
    dsn: str,
    *,
    migration_path: Path | str | None = None,
    must_not_undo_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Record SHA-256 of 002_van.sql in app.applied_migration so later edits are refused."""
    verify_must_not_undo(must_not_undo_path)
    mp = Path(migration_path) if migration_path is not None else MIGRATION_002
    sha = hashlib.sha256(mp.read_bytes()).hexdigest()
    name = "002_van.sql"
    with db.connect(dsn) as conn, conn.tx():
        res = conn.one(
            "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
            [
                HOST_SESSION,
                {"press": "host_freeze_schema", "action": "host_freeze_schema"},
                {"name": name, "sha256": sha},
            ],
        )[0]
    return 200, {"ok": True, **res}


def host_login_add(
    dsn: str,
    login: str,
    person: str,
    role: str,
    *,
    label: str | None = None,
) -> tuple[int, dict[str, Any]]:
    with db.connect(dsn) as conn, conn.tx():
        res = conn.one(
            "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
            [
                HOST_SESSION,
                {"press": "host_login_add", "action": "host_login_add"},
                {"login": login, "person": person, "role": role, "label": label or person},
            ],
        )[0]
    return 200, res


def host_devices(dsn: str) -> tuple[int, dict[str, Any]]:
    with db.connect(dsn) as conn:
        res = conn.one(
            "SELECT api.read($1::jsonb, 'host_devices', NULL)",
            [HOST_SESSION],
        )[0]
    return 200, res


def host_device_approve(
    dsn: str,
    identifier: str,
    *,
    must_not_undo_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    payload: dict[str, Any] = (
        {"dev_num": int(identifier)} if identifier.isdigit() else {"device": identifier}
    )
    with db.connect(dsn) as conn, conn.tx():
        res = conn.one(
            "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
            [
                HOST_SESSION,
                {"press": "host_device_approve", "action": "host_device_approve"},
                payload,
            ],
        )[0]
    status = res.get("status")
    if status == "not_found":
        return 404, {"ok": False, "code": "not_found"}
    if status == "cut_off":
        return 403, {"ok": False, "code": "device_cut_off", "device": res.get("device")}
    if must_not_undo_path is not None and res.get("device"):
        append_must_not_undo(
            must_not_undo_path,
            {"kind": "device_ok", "device": res["device"]},
        )
    return 200, {"ok": True, "device": res["device"], "device_num": res["device_num"], "state": "approved"}


def host_word_delete(
    dsn: str,
    child_id: str,
    *,
    must_not_undo_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    # Note: the outside deletion line is written when child_delete actually executes
    # (before DB rows are removed) so a typed word alone doesn't delete before confirmation.
    _ = must_not_undo_path
    with db.connect(dsn) as conn, conn.tx():
        try:
            res = conn.one(
                "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                [
                    HOST_SESSION,
                    {"press": "host_word", "action": "host_word"},
                    {"action": "child_delete", "target": child_id},
                ],
            )[0]
        except db.PGError as exc:
            if exc.code == "P0404" and "not_open" in (exc.message or ""):
                return 403, {"ok": False, "code": "not_open"}
            raise
    return 200, {"ok": True, "action": res["action"], "target": res["target"]}


def host_stop(
    dsn: str,
    *,
    level: str = "all",
    reason: str = "incident",
    must_not_undo_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    if must_not_undo_path is not None:
        append_must_not_undo(must_not_undo_path, {"kind": "stop", "level": level, "reason": reason})
    with db.connect(dsn) as conn, conn.tx():
        res = conn.one(
            "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
            [
                HOST_SESSION,
                {"press": "host_stop", "action": "host_stop"},
                {"level": level, "reason": reason},
            ],
        )[0]
    return 200, {"ok": True, **res}


def host_go_on(
    dsn: str,
    *,
    level: str = "all",
    reason: str = "incident",
    must_not_undo_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    if must_not_undo_path is not None:
        append_must_not_undo(must_not_undo_path, {"kind": "go_on", "level": level, "reason": reason})
    with db.connect(dsn) as conn, conn.tx():
        res = conn.one(
            "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
            [
                HOST_SESSION,
                {"press": "host_go_on", "action": "host_go_on"},
                {"level": level, "reason": reason},
            ],
        )[0]
    return 200, {"ok": True, **res}


def host_restore_begins(
    dsn: str,
    *,
    must_not_undo_path: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    deletions, cut_offs, stop_state = read_must_not_undo(must_not_undo_path)
    payload: dict[str, Any] = {
        "deletions": deletions,
        "cut_offs": cut_offs,
    }
    if stop_state is not None:
        payload["stop"] = stop_state
    with db.connect(dsn) as conn, conn.tx():
        res = conn.one(
            "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
            [
                HOST_SESSION,
                {"press": "host_restore_begins", "action": "host_restore_begins"},
                payload,
            ],
        )[0]
    return 200, {
        "ok": True,
        "gen": int(res["gen"]),
        "generation": int(res["generation"]),
        "now": res["now"],
        "stop": res.get("stop"),
    }


def cmd_app(argv: list[str]) -> int:
    strict = functools.partial(argparse.ArgumentParser, allow_abbrev=False)
    p = strict(prog="studio app")
    p.add_argument("--must-not-undo", dest="mnu", default=None)
    sub = p.add_subparsers(dest="sub", required=True, parser_class=strict)

    x = sub.add_parser("list-begin")
    x.add_argument("path", nargs="?", default=None)

    x = sub.add_parser("list-state")
    x.add_argument("path", nargs="?", default=None)
    x.add_argument("--copy-place", default=None)
    x.add_argument("--settings", default=None)

    x = sub.add_parser("address-on")
    x.add_argument("--tailscale-socket", default="/run/studio-tailscale/tailscaled.sock")
    x.add_argument("--socket", default="/run/studio-app/app.sock")

    x = sub.add_parser("freeze-schema")
    x.add_argument("--migration", default=None)

    x = sub.add_parser("login-add")
    x.add_argument("login")
    x.add_argument("person")
    x.add_argument("role", choices=("head", "keeper"))
    x.add_argument("--label", default=None)

    sub.add_parser("devices")

    x = sub.add_parser("device-approve")
    x.add_argument("number")

    x = sub.add_parser("word-delete")
    x.add_argument("child")

    x = sub.add_parser("stop")
    x.add_argument("--level", default="all", choices=("all", "outgoing"))
    x.add_argument("--reason", default="incident")

    x = sub.add_parser("go-on")
    x.add_argument("--level", default="all", choices=("all", "outgoing"))
    x.add_argument("--reason", default="incident")

    sub.add_parser("restore-begins")

    a = p.parse_args(argv)
    mnu = Path(a.mnu) if a.mnu else _env_mnu()

    if a.sub == "list-begin":
        target = Path(a.path) if a.path else mnu
        if target is None:
            print(json.dumps({"ok": False, "code": "must_not_undo_path_required"}))
            return 1
        st, out = host_list_begin(target)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if st < 400 else 1

    if a.sub == "list-state":
        target = Path(a.path) if a.path else mnu
        st, out = host_list_state(target, copy_place=a.copy_place, settings_path=a.settings)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if st < 400 else 1

    if a.sub == "address-on":
        st, out = host_address_on(tailscale_socket=a.tailscale_socket, app_socket=a.socket)
        print(json.dumps(out, ensure_ascii=False))
        return 0 if st < 400 else 1

    if mnu is None:
        print(json.dumps({"ok": False, "code": "must_not_undo_path_required"}))
        return 1
    try:
        verify_must_not_undo(mnu)
    except MustNotUndoError as exc:
        print(json.dumps({"ok": False, "code": "must_not_undo_invalid", "reason": str(exc)}, ensure_ascii=False))
        return 1

    dsn = _env_dsn()
    if a.sub == "freeze-schema":
        st, out = host_freeze_schema(dsn, migration_path=a.migration, must_not_undo_path=mnu)
    elif a.sub == "login-add":
        st, out = host_login_add(dsn, a.login, a.person, a.role, label=a.label)
    elif a.sub == "devices":
        st, out = host_devices(dsn)
    elif a.sub == "device-approve":
        st, out = host_device_approve(dsn, a.number, must_not_undo_path=mnu)
    elif a.sub == "word-delete":
        st, out = host_word_delete(dsn, a.child, must_not_undo_path=mnu)
    elif a.sub == "stop":
        st, out = host_stop(dsn, level=a.level, reason=a.reason, must_not_undo_path=mnu)
    elif a.sub == "go-on":
        st, out = host_go_on(dsn, level=a.level, reason=a.reason, must_not_undo_path=mnu)
    elif a.sub == "restore-begins":
        st, out = host_restore_begins(dsn, must_not_undo_path=mnu)
    else:
        return 2

    print(json.dumps(out, ensure_ascii=False))
    return 0 if st < 400 else 1
