"""PostgreSQL-backed service for all H32 actions and reads.

Talks to PostgreSQL strictly through studio.db and the three functions in
schema api (api.read, api.begin, api.commit). Time always comes from the
database alone; this service never passes a clock into the session.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from studio import db
from studio.contract.check import _validate_compiled, get_schema_cache, load_schema
from studio.contract.play import _schema_refs_for
from studio.rules import (
    CONTRACT_VERSION,
    SHUT_ACTIONS,
    WEEKDAYS,
    has_control_char,
    parse_ts,
    request_has_control_char,
)
from studio.store import (
    H32_ACTIONS,
    compute_day_from_snapshot,
    compute_keep_from_snapshot,
    compute_usual_from_snapshot,
    hydrate_day_record,
    judge_and_build_rows,
)

_CONN_LOST_CODES = frozenset(
    {"08000", "08001", "08003", "08004", "08006", "57P01", "57P02", "57P03"}
)

_SQLSTATE_TO_HTTP: dict[str, tuple[int, str]] = {
    "P0401": (401, "unauthenticated"),
    "P0402": (403, "device_not_approved"),
    "P0403": (403, "device_cut_off"),
    "P0404": (403, "role_denied"),
    "P0405": (403, "role_denied"),
    "P0409": (409, "press_conflict"),
    "P0429": (429, "too_many_waiting_devices"),
    "23P01": (409, "period_overlap"),
    "23505": (409, "changed_since"),
}


class OutcomeUnknown(Exception):
    """Raised when the database connection is lost during a request.

    Per design 5.6 point 4, a lost line during commit means 'not known', never
    'failed'; callers ask again by press number.
    """

    def __init__(self, press: str, reason: str) -> None:
        super().__init__(f"outcome unknown for press {press}: {reason}")
        self.press = press
        self.reason = reason


from studio.undo_list import (
    MustNotUndoError,
    append_must_not_undo,
    init_must_not_undo,
    read_must_not_undo,
    sync_log_rows_to_file,
    verify_must_not_undo,
)


def _is_production_runtime() -> bool:
    if os.environ.get("STUDIO_ENV", "").strip().lower() == "production":
        return True
    if os.environ.get("CREDENTIALS_DIRECTORY", "").strip():
        return True
    if len(sys.argv) >= 2 and sys.argv[1] == "serve-app":
        return True
    return False


_MUST_NOT_UNDO_ACTIONS: frozenset[str] = frozenset(
    {"child_delete", "device_off", "device_ok", "stop", "go_on"}
)


class StoreService:
    """Service over studio.db executing each press in one DB transaction."""

    def __init__(
        self,
        dsn: str,
        *,
        late_minutes: int = 20,
        ready_minutes: int = 10,
        schema: dict[str, Any] | None = None,
        conn_factory: Callable[[str], Any] | None = None,
        must_not_undo_path: Path | str | None = None,
        copy_place: str | Path | None = None,
        long_poll_timeout: float = 25.0,
        practice: bool = True,
        deletion_open: bool = False,
        open_all_actions: bool = False,
        device_cookies: dict[str, str] | None = None,
        startup_sync: bool = True,
    ) -> None:
        if open_all_actions and _is_production_runtime():
            raise PermissionError("open_all_actions_forbidden_in_production")
        self._dsn = dsn
        self._late_minutes = late_minutes
        self._ready_minutes = ready_minutes
        self._schema = schema if schema is not None else load_schema()
        self._schema_cache = get_schema_cache(self._schema)
        self._conn_factory = conn_factory or db.connect
        self._must_not_undo_path = Path(must_not_undo_path) if must_not_undo_path is not None else None
        self._copy_place = copy_place
        self._long_poll_timeout = long_poll_timeout
        self._practice = practice
        self._deletion_open = bool(deletion_open)
        self._open_all_actions = bool(open_all_actions)
        self._device_cookies = dict(device_cookies) if device_cookies is not None else None
        self._conn: Any = None
        self._lock = threading.Lock()
        self._changes_cond = threading.Condition()
        self._change_seq = 0
        self._closed = False
        # Replay any post-COMMIT / pre-fsync unsynced must-not-undo rows on startup (R23).
        if (
            startup_sync
            and conn_factory is None
            and self._must_not_undo_path is not None
            and self._must_not_undo_path.is_file()
        ):
            self.sync_pending_must_not_undo(press_id="startup")

    def _get_conn(self) -> Any:
        if self._conn is None:
            self._conn = self._conn_factory(self._dsn)
        return self._conn

    def _drop_conn(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except BaseException:
                pass
            self._conn = None

    def verify_db_login(self) -> None:
        """Refuse to start when DB login is not studio_app, is superuser, or can read any app table."""
        with self._lock:
            conn = self._get_conn()
            try:
                row = conn.one(
                    "SELECT current_user, "
                    "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
                    "has_schema_privilege(current_user, 'app', 'USAGE')"
                )
                if not row:
                    raise PermissionError("db_login_check_failed")
                user_name, is_super, has_app_usage = row
                if user_name != "studio_app":
                    raise PermissionError(f"db_login_must_be_studio_app: got {user_name}")
                if is_super:
                    raise PermissionError("db_login_must_not_be_superuser")
                if has_app_usage:
                    can_read = conn.one(
                        "SELECT EXISTS ("
                        "  SELECT 1 FROM pg_tables t "
                        "   WHERE t.schemaname = 'app' "
                        "     AND has_table_privilege(current_user, format('%I.%I', t.schemaname, t.tablename), 'SELECT')"
                        ")"
                    )[0]
                    if can_read:
                        raise PermissionError("db_login_must_not_read_app_tables")
            except BaseException:
                self._drop_conn()
                raise

    def _safe_read_json(self, sql: str, params: list[Any], label: str) -> Any:
        try:
            conn = self._get_conn()
            return conn.one(sql, params)[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown(label, exc.message) from exc
            raise
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown(label, str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise

    def _notify_changes(self) -> None:
        with self._changes_cond:
            self._change_seq += 1
            self._changes_cond.notify_all()

    def close(self) -> None:
        with self._changes_cond:
            self._closed = True
            self._changes_cond.notify_all()
        with self._lock:
            self._drop_conn()

    def _session(
        self,
        device: str,
        role: str | None,
        extra: dict[str, Any] | None = None,
        *,
        cookie_hash: str | None = None,
    ) -> dict[str, Any]:
        # Never sends 'now' — database clock is authoritative.
        sess: dict[str, Any] = {"device": device}
        if role is not None:
            sess["role"] = role
        eff_cookie = cookie_hash
        if eff_cookie is None and self._device_cookies is not None:
            eff_cookie = self._device_cookies.get(device)
        if eff_cookie is not None:
            sess["cookie_hash"] = eff_cookie
        if extra:
            sess.update(extra)
        return sess

    def _val(self, value: Any, ref: str) -> list[dict[str, str]]:
        target = self._schema_cache.compile_ref(ref)
        if target is None:
            return [{"path": "$", "code": "unknown_ref"}]
        errors: list[dict[str, str]] = []
        _validate_compiled(value, target, self._schema_cache, [], errors)
        return errors

    def _validate_outgoing(self, status: int, ref: str | None, payload: Any) -> tuple[int, Any]:
        if ref is None:
            return status, payload
        target_ref = "#/$defs/error_answer" if status >= 400 else ref
        errs = self._val(payload, target_ref)
        if errs:
            return 500, {"error": "answer_schema", "path": errs[0]["path"], "code": errs[0]["code"]}
        return status, payload

    def _err(self, status: int, code: str) -> tuple[int, dict[str, Any]]:
        return status, {"contract": CONTRACT_VERSION, "code": code}

    def _map_pg_error_for_get(self, exc: db.PGError) -> tuple[int, dict[str, Any]]:
        mapped = _SQLSTATE_TO_HTTP.get(exc.code)
        if mapped is not None:
            return self._err(mapped[0], mapped[1])
        raise exc

    def _map_pg_error_for_press(self, pid: str, exc: db.PGError) -> tuple[int, dict[str, Any]]:
        if exc.code == "P0401":
            return self._err(401, "unauthenticated")
        if exc.code == "P0404" and "not_open" in (exc.message or ""):
            return 200, {"press": pid, "result": "refused", "code": "not_open"}
        if exc.code == "P0409" and "stale_day_version" in (exc.message or ""):
            return 200, {"press": pid, "result": "refused", "code": "changed_since"}
        if exc.code in _SQLSTATE_TO_HTTP:
            return 200, {"press": pid, "result": "refused", "code": _SQLSTATE_TO_HTTP[exc.code][1]}
        raise exc

    # ---- Auth & device registration helpers for studio/web.py ----

    def auth_login(self, login: str, cookie_token: str | None) -> dict[str, Any]:
        """Verify Tailscale-User-Login and optional device cookie through api.read."""
        sess: dict[str, Any] = {"login": login}
        if cookie_token:
            sess["cookie_hash"] = hashlib.sha256(cookie_token.encode("utf-8")).hexdigest()
        with self._lock:
            try:
                conn = self._get_conn()
                return conn.one("SELECT api.read($1::jsonb, 'auth_login', NULL)", [sess])[0]
            except (db.PGError, OSError) as exc:
                self._drop_conn()
                if isinstance(exc, OSError) or exc.code in _CONN_LOST_CODES:
                    raise OutcomeUnknown("auth_login", str(exc)) from exc
                raise
            except BaseException:
                self._drop_conn()
                raise

    def open_session(self, login: str, cookie_token: str | None) -> dict[str, Any]:
        """Reopen an ended session for an approved device with its own login via api.commit."""
        if not cookie_token:
            return {"ok": False, "reason": "no_cookie"}
        sess = {
            "reopen": True,
            "login": login,
            "cookie_hash": hashlib.sha256(cookie_token.encode("utf-8")).hexdigest(),
        }
        press = {"press": "session_open", "action": "session_open"}
        with self._lock:
            conn = None
            in_tx = False
            try:
                conn = self._get_conn()
                conn.execute("BEGIN")
                in_tx = True
                res = conn.one("SELECT api.commit($1::jsonb, $2::jsonb, '{}'::jsonb)", [sess, press])[0]
                conn.execute("COMMIT")
                in_tx = False
                return res
            except db.PGError as exc:
                if in_tx and conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        self._drop_conn()
                if exc.code in _CONN_LOST_CODES:
                    self._drop_conn()
                    raise OutcomeUnknown("session_open", exc.message) from exc
                raise
            except OSError as exc:
                self._drop_conn()
                raise OutcomeUnknown("session_open", str(exc)) from exc
            except BaseException:
                if in_tx and conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        self._drop_conn()
                else:
                    self._drop_conn()
                raise

    def register_device(self, login: str, kind: str) -> tuple[int, dict[str, Any], str | None]:
        """Register a waiting device (32 random bytes cookie; DB keeps SHA-256 only)."""
        if kind not in ("phone", "pc"):
            return 400, {"contract": CONTRACT_VERSION, "code": "invalid_input"}, None
        token = secrets.token_urlsafe(32)
        cookie_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        dev_id = f"dev_{secrets.token_hex(8)}"
        sess = {"register": True, "login": login}
        press = {"press": f"reg_{dev_id}", "action": "device_register"}
        rows = {"device": dev_id, "kind": kind, "cookie_hash": cookie_hash}
        with self._lock:
            conn = None
            in_tx = False
            try:
                conn = self._get_conn()
                conn.execute("BEGIN")
                in_tx = True
                res = conn.one("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press, rows])[0]
                conn.execute("COMMIT")
                in_tx = False
                return 200, {
                    "device": res["device"],
                    "device_num": res["device_num"],
                    "state": res["state"],
                }, token
            except db.PGError as exc:
                if in_tx and conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        self._drop_conn()
                if exc.code in _CONN_LOST_CODES:
                    self._drop_conn()
                    raise OutcomeUnknown("device_register", exc.message) from exc
                if exc.code == "P0429":
                    return 429, {"contract": CONTRACT_VERSION, "code": "too_many_waiting_devices"}, None
                if exc.code == "P0404":
                    return 403, {"contract": CONTRACT_VERSION, "code": "role_denied"}, None
                raise
            except OSError as exc:
                self._drop_conn()
                raise OutcomeUnknown("device_register", str(exc)) from exc
            except BaseException:
                if in_tx and conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        self._drop_conn()
                else:
                    self._drop_conn()
                raise

    # ---- Public API ----

    def request(
        self,
        device: str | None,
        method: str,
        path: str,
        body: Any = None,
        role: str | None = None,
        *,
        contract: str | None = str(CONTRACT_VERSION),
        cookie_hash: str | None = None,
    ) -> tuple[int, Any]:
        if contract is not None and contract != str(CONTRACT_VERSION):
            return self._validate_outgoing(400, None, {"contract": CONTRACT_VERSION, "code": "version_mismatch"})
        if not device:
            return self._validate_outgoing(
                401, "#/$defs/error_answer", {"contract": CONTRACT_VERSION, "code": "unauthenticated"}
            )

        parsed = urllib.parse.urlsplit(path)
        base_path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        _, ans_ref = _schema_refs_for(method, base_path)

        # /api/changes waits on _changes_cond WITHOUT holding _lock so presses are never blocked.
        if method == "GET" and base_path == "/api/changes":
            status, payload = self._handle_changes(device, query, role, cookie_hash=cookie_hash)
            return self._validate_outgoing(status, "#/$defs/changes_answer", payload)

        with self._lock:
            if method == "GET" and base_path == "/api/session":
                status, payload = self._handle_session(device, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "GET" and base_path == "/api/devices":
                status, payload = self._handle_devices(device, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "GET" and base_path.startswith("/api/day/"):
                date_str = urllib.parse.unquote(base_path[len("/api/day/"):])
                if self._val(date_str, "#/$defs/day_date"):
                    return self._validate_outgoing(400, ans_ref, self._err(400, "invalid_input")[1])
                status, payload = self._handle_day(device, date_str, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "GET" and base_path.startswith("/api/usual/"):
                parts = base_path[len("/api/usual/"):].split("/")
                if len(parts) != 2:
                    return self._validate_outgoing(404, ans_ref, self._err(404, "not_found")[1])
                period_id = urllib.parse.unquote(parts[0])
                wd = urllib.parse.unquote(parts[1])
                if wd not in WEEKDAYS:
                    return self._validate_outgoing(400, ans_ref, self._err(400, "invalid_input")[1])
                status, payload = self._handle_usual(device, period_id, wd, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "GET" and base_path == "/api/periods":
                status, payload = self._handle_periods(device, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "GET" and base_path == "/api/enrolments":
                status, payload = self._handle_enrolments(device, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "GET" and base_path == "/api/keep":
                status, payload = self._handle_keep(device, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "POST" and base_path == "/api/held":
                if request_has_control_char(base_path, body) or self._val(body, "#/$defs/held_request"):
                    return self._validate_outgoing(400, ans_ref, self._err(400, "invalid_input")[1])
                status, payload = self._handle_held(device, body, role, cookie_hash=cookie_hash)
                return self._validate_outgoing(status, ans_ref, payload)

            if method == "POST" and base_path == "/api/press":
                if request_has_control_char(base_path, body) or self._val(body, "#/$defs/press"):
                    return self._validate_outgoing(400, ans_ref, self._err(400, "invalid_input")[1])
                status, payload = self._handle_press(device, body, role, cookie_hash=cookie_hash)
                if status == 200 and payload.get("result") in ("done", "choose", "gone"):
                    self._notify_changes()
                return self._validate_outgoing(status, ans_ref, payload)

            return self._validate_outgoing(404, ans_ref, self._err(404, "not_found")[1])

    def read_day_at(
        self,
        device: str,
        date_str: str,
        as_of: str,
        role: str | None = None,
        *,
        cookie_hash: str | None = None,
    ) -> dict[str, Any]:
        """Compute a day's lists at any historical moment straight from bitemporal DB rows."""
        as_of_dt = parse_ts(as_of)
        with self._lock:
            conn = self._get_conn()
            sess = self._session(device, role, extra={"history": True}, cookie_hash=cookie_hash)
            snap = conn.one(
                "SELECT api.read($1::jsonb, 'day', $2::date)",
                [sess, date_str],
            )[0]
            return compute_day_from_snapshot(
                snap,
                as_of_dt,
                late_minutes=self._late_minutes,
                ready_minutes=self._ready_minutes,
                as_of=as_of_dt,
            )

    def freeze_day(
        self,
        device: str,
        date_str: str,
        role: str | None = None,
        *,
        cookie_hash: str | None = None,
    ) -> dict[str, Any]:
        """Freeze a day that is over into app.day_record (idempotent if unchanged)."""
        press = {"press": f"freeze_{date_str}", "action": "day_freeze", "input": {"date": date_str}}
        sess = self._session(device, role, cookie_hash=cookie_hash)
        with self._lock:
            conn = None
            in_tx = False
            try:
                conn = self._get_conn()
                conn.execute("BEGIN")
                in_tx = True
                begin_res = conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, press])[0]
                p_rows = judge_and_build_rows(
                    press, begin_res, late_minutes=self._late_minutes, ready_minutes=self._ready_minutes
                )
                commit_res = conn.one("SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)", [sess, press, p_rows])[0]
                conn.execute("COMMIT")
                in_tx = False
                return commit_res["answer"]
            except db.PGError as exc:
                if in_tx and conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        self._drop_conn()
                if exc.code in _CONN_LOST_CODES:
                    self._drop_conn()
                raise
            except BaseException:
                if in_tx and conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        self._drop_conn()
                else:
                    self._drop_conn()
                raise

    def read_day_record(
        self,
        device: str,
        date_str: str,
        *,
        version: int | None = None,
        role: str | None = None,
        cookie_hash: str | None = None,
    ) -> dict[str, Any]:
        """Read a frozen day_record (hydrated with labels from P tables)."""
        extra = {"version": version} if version is not None else None
        sess = self._session(device, role, extra=extra, cookie_hash=cookie_hash)
        with self._lock:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'day_record', $2::date)", [sess, date_str])[0]
            records = snap.get("records") or []
            if not records:
                raise LookupError(f"no day_record for {date_str} version={version}")
            return hydrate_day_record(records[-1], snap)

    def _handle_session(
        self, device: str, role: str | None, *, cookie_hash: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'session', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("session", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("session", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        stop_val = snap.get("stop")
        if stop_val is not None:
            stop_val = {
                "active": bool(stop_val["active"]),
                "level": stop_val["level"],
                "reason": stop_val["reason"],
                "since": stop_val["since"],
                "by": stop_val["by"],
            }
        return 200, {
            "contract": CONTRACT_VERSION,
            "person": snap["person"],
            "device": snap["device"],
            "role": snap["role"],
            "now": snap["now"],
            "generation": int(snap["generation"]),
            "practice": self._practice,
            "late_minutes": self._late_minutes,
            "ready_minutes": self._ready_minutes,
            "stop": stop_val,
        }

    def _handle_devices(
        self, device: str, role: str | None, *, cookie_hash: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'devices', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("devices", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("devices", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        return 200, {"contract": CONTRACT_VERSION, "devices": snap.get("devices") or []}

    def _handle_changes(
        self,
        device: str,
        query: dict[str, list[str]],
        role: str | None,
        *,
        cookie_hash: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        date_vals = query.get("date")
        gen_vals = query.get("gen")
        after_vals = query.get("after")
        if not date_vals or not gen_vals or not after_vals:
            return self._err(400, "invalid_input")
        date_str = date_vals[0]
        if self._val(date_str, "#/$defs/day_date"):
            return self._err(400, "invalid_input")
        try:
            req_gen = int(gen_vals[0])
            req_after = int(after_vals[0])
        except ValueError:
            return self._err(400, "invalid_input")
        if req_gen < 0 or req_after < 0:
            return self._err(400, "invalid_input")

        sess = self._session(device, role, cookie_hash=cookie_hash)

        def _poll_once() -> tuple[int, dict[str, Any]] | tuple[None, dict[str, Any]]:
            with self._lock:
                try:
                    conn = self._get_conn()
                    info = conn.one("SELECT api.read($1::jsonb, 'changes', $2::date)", [sess, date_str])[0]
                    cur_gen = int(info["gen"])
                    cur_ver = int(info["version"])
                    if cur_gen != req_gen or cur_ver > req_after:
                        snap = conn.one("SELECT api.read($1::jsonb, 'day', $2::date)", [sess, date_str])[0]
                        eff_now = parse_ts(snap["now"])
                        day_obj = compute_day_from_snapshot(
                            snap, eff_now, late_minutes=self._late_minutes, ready_minutes=self._ready_minutes
                        )
                        return 200, {
                            "contract": CONTRACT_VERSION,
                            "gen": cur_gen,
                            "date": date_str,
                            "after": req_after,
                            "version": cur_ver,
                            "changed": True,
                            "day": day_obj,
                        }
                    return None, {"gen": cur_gen, "version": cur_ver}
                except db.PGError as exc:
                    if exc.code in _CONN_LOST_CODES:
                        self._drop_conn()
                        raise OutcomeUnknown("changes", exc.message) from exc
                    return self._map_pg_error_for_get(exc)
                except OSError as exc:
                    self._drop_conn()
                    raise OutcomeUnknown("changes", str(exc)) from exc
                except BaseException:
                    self._drop_conn()
                    raise

        deadline = time.monotonic() + self._long_poll_timeout
        with self._changes_cond:
            seen_seq = self._change_seq
        status, payload = _poll_once()
        if status is not None:
            return status, payload

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with self._changes_cond:
                if self._closed:
                    break
                if self._change_seq == seen_seq:
                    self._changes_cond.wait(timeout=remaining)
                if self._closed:
                    break
                if self._change_seq == seen_seq:
                    continue
                seen_seq = self._change_seq
            status, payload = _poll_once()
            if status is not None:
                return status, payload

        return 200, {
            "contract": CONTRACT_VERSION,
            "gen": int(payload["gen"]),
            "date": date_str,
            "after": req_after,
            "version": int(payload["version"]),
            "changed": False,
            "day": None,
        }

    def _handle_day(
        self, device: str, date_str: str, role: str | None, *, cookie_hash: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'day', $2::date)", [sess, date_str])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("day", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("day", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        eff_now = parse_ts(snap["now"])
        return 200, compute_day_from_snapshot(
            snap, eff_now, late_minutes=self._late_minutes, ready_minutes=self._ready_minutes
        )

    def _handle_usual(
        self,
        device: str,
        period_id: str,
        weekday: str,
        role: str | None,
        *,
        cookie_hash: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, extra={"period": period_id, "weekday": weekday}, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'usual', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("usual", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("usual", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        if not snap.get("period_exists"):
            return self._err(404, "not_found")
        return 200, compute_usual_from_snapshot(snap)

    def _handle_periods(
        self, device: str, role: str | None, *, cookie_hash: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'periods', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("periods", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("periods", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        return 200, {"contract": CONTRACT_VERSION, "periods": snap.get("periods") or []}

    def _handle_enrolments(
        self, device: str, role: str | None, *, cookie_hash: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'enrolments', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("enrolments", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("enrolments", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        enrolments = []
        for e in snap.get("enrolments") or []:
            enrolments.append(
                {
                    "enrolment": e["enrolment"],
                    "child": e["child"],
                    "subject": e["subject"],
                    "joined": e["joined"],
                    "left": e["left"],
                    "leave_reason": e["leave_reason"],
                    "terms": [
                        {
                            "from": t["from"],
                            "to": t["to"],
                            "times_per_week": t["times_per_week"],
                            "weekdays": t["weekdays"],
                        }
                        for t in (e.get("terms") or [])
                    ],
                }
            )
        return 200, {"contract": CONTRACT_VERSION, "enrolments": enrolments}

    def _handle_keep(
        self, device: str, role: str | None, *, cookie_hash: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            snap = conn.one("SELECT api.read($1::jsonb, 'keep', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("keep", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("keep", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        return 200, compute_keep_from_snapshot(
            snap, late_minutes=self._late_minutes, ready_minutes=self._ready_minutes
        )

    def _handle_held(
        self,
        device: str,
        body: dict[str, Any],
        role: str | None,
        *,
        cookie_hash: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        sess = self._session(device, role, extra={"presses": list(body["presses"])}, cookie_hash=cookie_hash)
        try:
            conn = self._get_conn()
            res = conn.one("SELECT api.read($1::jsonb, 'held', NULL)", [sess])[0]
        except db.PGError as exc:
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown("held", exc.message) from exc
            return self._map_pg_error_for_get(exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown("held", str(exc)) from exc
        except BaseException:
            self._drop_conn()
            raise
        return 200, {"contract": CONTRACT_VERSION, "held": res["held"]}

    def sync_pending_must_not_undo(self, *, press_id: str = "sync") -> int:
        """Synchronously fsync-append all unsynced app.must_not_undo_log rows post-commit (R23).

        Must run ONLY after COMMIT has succeeded and BEFORE returning HTTP 200.
        Raises OutcomeUnknown (HTTP 503) if filesystem/copy-place sync fails so callers retry.
        """
        conn = self._get_conn()
        try:
            pending_res = conn.one(
                "SELECT api.read($1::jsonb, 'must_not_undo_pending', NULL)",
                [{"sync": True}],
            )[0]
        except (db.PGError, OSError) as exc:
            self._drop_conn()
            raise OutcomeUnknown(press_id, f"must_not_undo_read_failed: {exc}") from exc

        entries = pending_res.get("entries") or []
        if not entries:
            return 0
        if self._must_not_undo_path is None:
            if any(e.get("kind") == "delete" for e in entries):
                raise OutcomeUnknown(press_id, "must_not_undo_path_required")
            return 0

        try:
            synced_seqs = sync_log_rows_to_file(
                self._must_not_undo_path,
                entries,
                copy_place=self._copy_place,
            )
        except (OSError, MustNotUndoError, Exception) as exc:
            raise OutcomeUnknown(press_id, f"must_not_undo_sync_failed: {exc}") from exc

        if synced_seqs:
            in_tx = False
            try:
                conn.execute("BEGIN")
                in_tx = True
                conn.one(
                    "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                    [
                        {"sync": True},
                        {"press": f"mnu_sync_{press_id}", "action": "must_not_undo_mark_synced"},
                        {"seqs": synced_seqs},
                    ],
                )
                conn.execute("COMMIT")
                in_tx = False
            except (db.PGError, OSError) as exc:
                if in_tx:
                    try:
                        conn.execute("ROLLBACK")
                    except BaseException:
                        pass
                self._drop_conn()
                raise OutcomeUnknown(press_id, f"must_not_undo_mark_failed: {exc}") from exc
        return len(synced_seqs)

    def _handle_press(
        self,
        device: str,
        body: dict[str, Any],
        role: str | None,
        *,
        cookie_hash: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        pid = body["press"]
        action = body["action"]
        if not self._open_all_actions and action in SHUT_ACTIONS:
            return 200, {"press": pid, "result": "refused", "code": "not_open"}
        if action == "child_delete" and not self._deletion_open:
            return 200, {"press": pid, "result": "refused", "code": "not_open"}
        if action not in H32_ACTIONS:
            return 200, {"press": pid, "result": "refused", "code": "role_denied"}

        sess = self._session(device, role, cookie_hash=cookie_hash)
        conn = None
        in_tx = False
        committing = False
        try:
            conn = self._get_conn()
            conn.execute("BEGIN")
            in_tx = True
            begin_res = conn.one("SELECT api.begin($1::jsonb, $2::jsonb)", [sess, body])[0]

            status = begin_res["status"]
            if status == "already":
                conn.execute("COMMIT")
                in_tx = False
                return 200, {"press": pid, "result": "already", "first": begin_res["first"]}
            if status == "conflict":
                conn.execute("ROLLBACK")
                in_tx = False
                return 200, {"press": pid, "result": "refused", "code": "press_conflict"}
            if status == "later":
                conn.execute("COMMIT")
                in_tx = False
                return 200, {"press": pid, "result": "later", "reason": begin_res["reason"]}
            if status == "refused":
                conn.execute("ROLLBACK")
                in_tx = False
                return 200, {"press": pid, "result": "refused", "code": begin_res.get("code", "not_open")}

            p_rows = judge_and_build_rows(
                body,
                begin_res,
                late_minutes=self._late_minutes,
                ready_minutes=self._ready_minutes,
            )

            # Read-only verification only before COMMIT (ZERO pre-commit filesystem writes, R23).
            if action == "child_delete" and (p_rows.get("child_delete") or []):
                if self._must_not_undo_path is None:
                    raise MustNotUndoError("must_not_undo_path_required")
                verify_must_not_undo(self._must_not_undo_path)

            committing = True
            commit_res = conn.one(
                "SELECT api.commit($1::jsonb, $2::jsonb, $3::jsonb)",
                [sess, body, p_rows],
            )[0]
            conn.execute("COMMIT")
            in_tx = False
            committing = False

            # Dual-anchor post-commit synchronous fsync BEFORE returning HTTP 200 (R23).
            if (
                action in _MUST_NOT_UNDO_ACTIONS
                and commit_res["status"] == "committed"
                and commit_res.get("answer", {}).get("result") == "done"
            ):
                self.sync_pending_must_not_undo(press_id=pid)

            if commit_res["status"] == "already":
                return 200, {"press": pid, "result": "already", "first": commit_res["first"]}
            if commit_res["status"] == "later":
                return 200, {"press": pid, "result": "later", "reason": commit_res["reason"]}
            return 200, commit_res["answer"]

        except db.PGError as exc:
            if committing and exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown(pid, exc.message) from exc
            if in_tx and conn is not None:
                try:
                    conn.execute("ROLLBACK")
                except BaseException:
                    self._drop_conn()
            if exc.code in _CONN_LOST_CODES:
                self._drop_conn()
                raise OutcomeUnknown(pid, exc.message) from exc
            return self._map_pg_error_for_press(pid, exc)
        except OSError as exc:
            self._drop_conn()
            raise OutcomeUnknown(pid, str(exc)) from exc
        except BaseException:
            if in_tx and conn is not None:
                try:
                    conn.execute("ROLLBACK")
                except BaseException:
                    self._drop_conn()
            else:
                self._drop_conn()
            raise
