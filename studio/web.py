"""Unix-socket HTTP door for the academy app (standard library only).

Listens on one Unix socket only (TCP addresses are refused).
Serves static files exclusively from an in-memory map built at startup
(no request path ever touches the filesystem; symlinks are ignored).
Uses a selectors front-end for headers so idle/slow connections never
starve real presses, and keeps held /api/changes apart from regular work.
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import mimetypes
import os
import re
import selectors
import socket
import stat
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from studio.rules import CONTRACT_VERSION
from studio.service import (
    OutcomeUnknown,
    StoreService,
    has_control_char,
    request_has_control_char,
    verify_must_not_undo,
)

MAX_BODY_BYTES = 256 * 1024  # 256 KB
MAX_HEADER_BYTES = 8 * 1024
MAX_HEADER_LINES = 64
MAX_REGULAR_CONNS = 32
MAX_CHANGES_CONNS = 32
MAX_ERROR_SENDERS = 16
MAX_PENDING_SOCKS = 128
HEADER_TIMEOUT_S = 3.0
BODY_TIMEOUT_S = 5.0
COOKIE_NAME = "studio_dev"
COOKIE_MAX_AGE = 400 * 86400  # 400 days (34560000 s)

DENIED_BODY = b'{"code":"denied"}'
INVALID_INPUT_BODY = b'{"code":"invalid_input"}'
NOT_FOUND_BODY = b'{"code":"not_found"}'
NOT_KNOWN_BODY = json.dumps({"contract": CONTRACT_VERSION, "code": "not_known"}).encode("utf-8")
VERSION_MISMATCH_BODY = json.dumps({"contract": CONTRACT_VERSION, "code": "version_mismatch"}).encode("utf-8")


def refuse_root() -> None:
    """Refuse to run serve-app as root (uid 0)."""
    if os.geteuid() == 0:
        raise PermissionError("serve-app refuses to run as root")


def load_db_dsn_from_credential(
    *,
    credential_name: str = "studio_app_password",
    db_socket_dir: str = "/run/studio-app-pg",
    db_user: str = "studio_app",
    db_name: str = "studio",
) -> str:
    """Build studio_app DSN in memory from systemd LoadCredential (never argv/env/log)."""
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY", "").strip()
    if not cred_dir:
        raise PermissionError("CREDENTIALS_DIRECTORY is required for serve-app")
    cred_path = Path(cred_dir) / credential_name
    if not cred_path.is_file():
        raise PermissionError(f"credential missing: {credential_name}")
    pw = cred_path.read_text(encoding="utf-8").strip()
    if not pw:
        raise PermissionError(f"credential empty: {credential_name}")
    pw_q = urllib.parse.quote(pw, safe="")
    host_q = urllib.parse.quote(db_socket_dir, safe="/")
    return f"postgres://{db_user}:{pw_q}@/{db_name}?host={host_q}"


def _invoked_via_serve_app_cli() -> bool:
    """Detect direct CLI invocation of `studio serve-app` without altering callers."""
    if len(sys.argv) >= 2 and sys.argv[1] == "serve-app":
        return True
    frame = inspect.currentframe()
    try:
        cur = frame
        for _ in range(6):
            if cur is None:
                break
            if cur.f_globals.get("__name__") == "studio.cli" and cur.f_code.co_name == "main":
                return True
            cur = cur.f_back
    finally:
        del frame
    return False


def _cookie_header(token: str) -> tuple[str, str]:
    return (
        "Set-Cookie",
        f"{COOKIE_NAME}={token}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={COOKIE_MAX_AGE}",
    )


def refuse_tcp_address(addr: str) -> None:
    """Refuse any TCP host:port or URL address; only a Unix socket path is allowed."""
    s = (addr or "").strip()
    if not s:
        raise ValueError("unix socket path is required")
    if s.startswith(("http://", "https://", "tcp://")):
        raise ValueError(f"TCP address refused: {s}")
    if re.match(r"^\[[^\]]+\](:\d+)?$", s):
        raise ValueError(f"TCP address refused: {s}")
    if re.match(r"^[A-Za-z0-9._-]+:\d+$", s):
        raise ValueError(f"TCP address refused: {s}")
    if not s.startswith("/"):
        raise ValueError(f"socket path must be an absolute Unix path: {s}")


class _InlineHashParser(HTMLParser):
    """Collect SHA-256 hashes of inline <script> and <style> blocks for CSP."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_tag: str | None = None
        self._buf: list[str] = []
        self._has_src = False
        self.script_hashes: list[str] = []
        self.style_hashes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._in_tag = t
            self._buf = []
            self._has_src = any(k.lower() == "src" for k, _ in attrs)

    def handle_data(self, data: str) -> None:
        if self._in_tag is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._in_tag == t:
            content = "".join(self._buf)
            if content and not (t == "script" and self._has_src):
                digest = base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode("ascii")
                tok = f"'sha256-{digest}'"
                target = self.script_hashes if t == "script" else self.style_hashes
                if tok not in target:
                    target.append(tok)
            self._in_tag = None
            self._buf = []
            self._has_src = False


def _build_csp(script_hashes: list[str], style_hashes: list[str]) -> str:
    s_src = " ".join(["'self'", *script_hashes])
    c_src = " ".join(["'self'", *style_hashes])
    return (
        f"default-src 'self'; script-src {s_src}; style-src {c_src}; "
        "connect-src 'self'; img-src 'self'; font-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )


def _scan_static_dir(static_dir: Path | str) -> tuple[dict[str, tuple[bytes, str]], str, str]:
    """Snapshot regular files under static_dir at startup (ignoring symlinks)."""
    root = Path(static_dir).resolve()
    files: dict[str, tuple[bytes, str]] = {}
    manifest_files: dict[str, dict[str, Any]] = {}
    script_hashes: list[str] = []
    style_hashes: list[str] = []
    if not root.is_dir():
        empty_fp = hashlib.sha256(b"{}").hexdigest()
        return files, _build_csp([], []), empty_fp

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        # Do not descend into symlinked directories.
        dirnames[:] = [d for d in sorted(dirnames) if not (dp / d).is_symlink()]
        for fname in sorted(filenames):
            fp = dp / fname
            if fp.is_symlink():
                continue
            try:
                resolved = fp.resolve(strict=True)
                resolved.relative_to(root)
            except (OSError, ValueError):
                continue
            if not resolved.is_file():
                continue
            rel_no_slash = resolved.relative_to(root).as_posix()
            rel = "/" + rel_no_slash
            ctype, _ = mimetypes.guess_type(resolved.name)
            if ctype is None:
                ctype = "application/octet-stream"
            elif ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype = f"{ctype}; charset=utf-8"
            data = resolved.read_bytes()
            files[rel] = (data, ctype)
            manifest_files[rel_no_slash] = {
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
            }
            if resolved.suffix.lower() in (".html", ".htm"):
                parser = _InlineHashParser()
                try:
                    parser.feed(data.decode("utf-8", errors="ignore"))
                except Exception:
                    pass
                for h in parser.script_hashes:
                    if h not in script_hashes:
                        script_hashes.append(h)
                for h in parser.style_hashes:
                    if h not in style_hashes:
                        style_hashes.append(h)

    if "/index.html" in files and "/" not in files:
        files["/"] = files["/index.html"]
    page_sha256 = hashlib.sha256(
        json.dumps(manifest_files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return files, _build_csp(script_hashes, style_hashes), page_sha256


def build_static_map(static_dir: Path | str) -> tuple[dict[str, tuple[bytes, str]], str]:
    """Snapshot regular files under static_dir at startup (ignoring symlinks)."""
    files, csp, _ = _scan_static_dir(static_dir)
    return files, csp


def _path_template(path: str) -> str:
    """Return a value-free path label for the access log."""
    base = path.split("?", 1)[0]
    if base.startswith("/api/day/"):
        return "/api/day/:date"
    if base.startswith("/api/usual/"):
        return "/api/usual/:period/:weekday"
    if base in (
        "/api/health",
        "/api/session",
        "/api/changes",
        "/api/periods",
        "/api/enrolments",
        "/api/keep",
        "/api/held",
        "/api/devices",
        "/api/devices/register",
        "/api/press",
    ):
        return base
    if base.startswith("/api/"):
        return "/api/:other"
    return "/static"


def _parse_cookie(cookie_val: str | None) -> str | None:
    if not cookie_val:
        return None
    for part in cookie_val.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == COOKIE_NAME:
                tok = v.strip()
                return tok or None
    return None


def _is_json_content_type(val: str | None) -> bool:
    if not val:
        return False
    main = val.split(";", 1)[0].strip().lower()
    return main == "application/json"


def _is_safe_static_path(raw_target: str) -> str | None:
    """Reject traversal, encoded slashes/dots, and null bytes before map lookup."""
    if "\x00" in raw_target or "\\" in raw_target:
        return None
    base = raw_target.split("?", 1)[0].split("#", 1)[0]
    lower = base.lower()
    if "%00" in lower or "%2e" in lower or "%2f" in lower or "%5c" in lower:
        return None
    if not base.startswith("/"):
        return None
    if "/.." in base or base.endswith("/.") or "/./" in base:
        return None
    return base


class _PendingConn:
    __slots__ = ("sock", "buf", "started", "header_done", "content_length", "header_len", "headers_raw", "method", "target")

    def __init__(self, sock: socket.socket, now: float) -> None:
        self.sock = sock
        self.buf = bytearray()
        self.started = now
        self.header_done = False
        self.content_length = 0
        self.header_len = 0
        self.headers_raw: list[tuple[str, str]] = []
        self.method = ""
        self.target = ""


class _SafeLogger:
    """Writes strictly structured, PII-free request log lines."""

    def __init__(self, log_path: Path | str | None) -> None:
        self._lock = threading.Lock()
        self._fp = None
        if log_path is not None:
            p = Path(log_path)
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            self._fp = os.fdopen(fd, "a", encoding="utf-8", buffering=1)

    def log(self, method: str, path: str, status: int, ms: float, dev_num: int | None) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe_method = re.sub(r"[^A-Z]", "", method.upper())[:12] or "OTHER"
        safe_path = _path_template(path)
        dev_s = str(dev_num) if dev_num is not None else "-"
        line = f"{ts} {safe_method} {safe_path} {status} {ms:.1f}ms dev={dev_s}\n"
        with self._lock:
            if self._fp is not None:
                self._fp.write(line)
                self._fp.flush()

    def log_error(self, exc: BaseException) -> None:
        """Log strictly exception type and code location, never message or value."""
        import traceback

        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        etype = re.sub(r"[^A-Za-z0-9_]", "", type(exc).__name__)[:64] or "Error"
        where = "-"
        tb = exc.__traceback__
        if tb is not None:
            frames = traceback.extract_tb(tb)
            if frames:
                last = frames[-1]
                fname = os.path.basename(last.filename)
                where = f"{fname}:{last.lineno}:{last.name}"
        line = f"{ts} ERROR type={etype} at={where}\n"
        with self._lock:
            if self._fp is not None:
                self._fp.write(line)
                self._fp.flush()

    def close(self) -> None:
        with self._lock:
            if self._fp is not None:
                try:
                    self._fp.close()
                except OSError:
                    pass
                self._fp = None


class AppServer:
    """Unix-socket HTTP server keeping held /api/changes apart from presses."""

    def __init__(
        self,
        *,
        socket_path: Path | str,
        static_dir: Path | str,
        origin: str,
        dsn: str,
        log_path: Path | str | None = None,
        must_not_undo_path: Path | str | None = None,
        long_poll_timeout: float = 25.0,
        practice: bool = True,
        open_all_actions: bool = False,
    ) -> None:
        if open_all_actions or os.environ.get("STUDIO_OPEN_ALL_ACTIONS", "").strip().lower() in ("1", "true", "yes"):
            raise PermissionError("open_all_actions_forbidden_in_production")
        refuse_tcp_address(str(socket_path))
        verify_must_not_undo(must_not_undo_path)
        self.socket_path = Path(socket_path)
        self.origin = origin.rstrip("/")
        self._static_map, self._csp, self._page_sha256 = _scan_static_dir(static_dir)
        self._logger = _SafeLogger(log_path)
        self._service = StoreService(
            dsn,
            must_not_undo_path=must_not_undo_path,
            long_poll_timeout=long_poll_timeout,
            practice=practice,
            startup_sync=False,
        )
        try:
            self._service.verify_db_login()
            if must_not_undo_path is not None:
                self._service.sync_pending_must_not_undo(press_id="startup")
        except BaseException:
            self._service.close()
            self._logger.close()
            raise
        self._regular_pool = ThreadPoolExecutor(max_workers=MAX_REGULAR_CONNS, thread_name_prefix="app-req")
        self._changes_pool = ThreadPoolExecutor(max_workers=MAX_CHANGES_CONNS, thread_name_prefix="app-chg")
        self._error_pool = ThreadPoolExecutor(max_workers=MAX_ERROR_SENDERS, thread_name_prefix="app-err")
        self._regular_sem = threading.Semaphore(MAX_REGULAR_CONNS)
        self._changes_sem = threading.Semaphore(MAX_CHANGES_CONNS)
        self._error_sem = threading.Semaphore(MAX_ERROR_SENDERS)

        self._stop_evt = threading.Event()
        self._sel = selectors.DefaultSelector()
        self._pending: dict[socket.socket, _PendingConn] = {}

        try:
            st = os.lstat(self.socket_path)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(st.st_mode):
                raise RuntimeError(f"socket path exists and is not a socket: {self.socket_path}")
            self.socket_path.unlink()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.socket_path))
        os.chmod(str(self.socket_path), 0o660)
        self._srv.listen(128)
        self._srv.setblocking(False)
        self._sel.register(self._srv, selectors.EVENT_READ, data=None)

    def _send_error_async(self, sock: socket.socket, status: int, body: bytes) -> None:
        """Detach sock from selector and send 400/413 without blocking the accept loop."""
        try:
            self._sel.unregister(sock)
        except (KeyError, ValueError, OSError):
            pass
        self._pending.pop(sock, None)
        if not self._error_sem.acquire(blocking=False):
            try:
                sock.close()
            except OSError:
                pass
            return

        def _send() -> None:
            try:
                sock.setblocking(True)
                self._send_response(sock, status, body)
            except OSError:
                pass
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
                self._error_sem.release()

        self._error_pool.submit(_send)

    def _send_response(
        self,
        sock: socket.socket,
        status: int,
        body: bytes,
        *,
        content_type: str = "application/json; charset=utf-8",
        extra_headers: list[tuple[str, str]] | None = None,
        no_store: bool = True,
    ) -> None:
        reason = {
            200: "OK",
            400: "Bad Request",
            403: "Forbidden",
            404: "Not Found",
            405: "Method Not Allowed",
            413: "Payload Too Large",
            429: "Too Many Requests",
            500: "Internal Server Error",
            503: "Service Unavailable",
        }.get(status, "Status")
        lines = [
            f"HTTP/1.1 {status} {reason}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            f"Content-Security-Policy: {self._csp}",
            "X-Content-Type-Options: nosniff",
            "Referrer-Policy: no-referrer",
            "Connection: close",
        ]
        if no_store:
            lines.append("Cache-Control: no-store")
        if extra_headers:
            for k, v in extra_headers:
                lines.append(f"{k}: {v}")
        head = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1")
        try:
            sock.settimeout(1.0 if status in (400, 413) else 5.0)
            sock.sendall(head + body)
            if status in (400, 413):
                try:
                    sock.shutdown(socket.SHUT_WR)
                    sock.settimeout(0.2)
                    while sock.recv(65536):
                        pass
                except OSError:
                    pass
        except OSError:
            pass

    def _close_sock(self, sock: socket.socket) -> None:
        try:
            self._sel.unregister(sock)
        except (KeyError, ValueError, OSError):
            pass
        self._pending.pop(sock, None)
        try:
            sock.close()
        except OSError:
            pass

    def _evict_oldest_pending(self) -> None:
        if not self._pending:
            return
        oldest = min(self._pending.values(), key=lambda pc: pc.started)
        self._close_sock(oldest.sock)

    def _send_denied_unknown(self, sock: socket.socket, method: str, base_path: str, accept: str | None) -> None:
        if method == "GET" and not base_path.startswith("/api/") and "text/html" in (accept or "").lower():
            entry = self._static_map.get("/denied.html")
            if entry is not None:
                self._send_response(
                    sock, 403, entry[0], content_type="text/html; charset=utf-8", no_store=True
                )
                return
        self._send_response(sock, 403, DENIED_BODY)

    def _handle_request(self, pc: _PendingConn, raw_body: bytes) -> None:
        sock = pc.sock
        t0 = time.perf_counter()
        status = 500
        dev_num: int | None = None
        path = pc.target
        method = pc.method
        try:
            hdr_map: dict[str, str] = {}
            for k, v in pc.headers_raw:
                hdr_map[k.lower()] = v
            base_path = path.split("?", 1)[0]
            is_api = base_path.startswith("/api/")

            # Installer health check: reveals ONLY the startup page-directory fingerprint.
            if method == "GET" and base_path == "/api/health":
                status = 200
                self._send_response(
                    sock,
                    200,
                    json.dumps({"page": self._page_sha256}, separators=(",", ":")).encode("utf-8"),
                    no_store=True,
                )
                return

            # Exact-case, single Tailscale-User-Login check on raw header lines.
            ts_matches = [(k, v) for k, v in pc.headers_raw if k.lower() == "tailscale-user-login"]
            if len(ts_matches) != 1 or ts_matches[0][0] != "Tailscale-User-Login":
                status = 403
                self._send_denied_unknown(sock, method, base_path, hdr_map.get("accept"))
                return
            login = ts_matches[0][1].strip()
            if not login:
                status = 403
                self._send_denied_unknown(sock, method, base_path, hdr_map.get("accept"))
                return

            contract_matches = [v for k, v in pc.headers_raw if k.lower() == "x-contract"]
            if not contract_matches:
                contract: str | None = None
            elif len(contract_matches) != 1:
                contract = ""
            else:
                contract = contract_matches[0].strip()

            # Refuse control characters (U+0000..U+001F, U+007F) in API URL target before DB sees them.
            # Static paths handle %00 / traversal as 404 via _is_safe_static_path.
            if is_api and (has_control_char(path) or has_control_char(urllib.parse.unquote(path))):
                status = 400
                self._send_response(sock, 400, INVALID_INPUT_BODY)
                return

            cookie_token = _parse_cookie(hdr_map.get("cookie"))
            auth = self._service.auth_login(login, cookie_token)
            if not auth.get("ok"):
                reason = auth.get("reason")
                # Unknown login / missing cookie / unknown device / login mismatch -> indistinguishable 403.
                if reason in ("no_login", "unknown_login", "login_mismatch"):
                    status = 403
                    self._send_denied_unknown(sock, method, base_path, hdr_map.get("accept"))
                    return

                # Approved device with ended session may reopen via POST /api/session without the brother.
                if reason == "ended" and method == "POST" and base_path == "/api/session":
                    if hdr_map.get("origin") != self.origin or not _is_json_content_type(hdr_map.get("content-type")):
                        status = 403
                        self._send_response(sock, 403, DENIED_BODY)
                        return
                    if contract is not None and contract != str(CONTRACT_VERSION):
                        status = 400
                        self._send_response(sock, 400, VERSION_MISMATCH_BODY)
                        return
                    reopened = self._service.open_session(login, cookie_token)
                    if not reopened.get("ok"):
                        st_r = reopened.get("reason")
                        if st_r in ("waiting", "ended", "cut_off"):
                            status = 403
                            self._send_response(
                                sock,
                                403,
                                json.dumps({"code": "denied", "state": st_r}).encode("utf-8"),
                            )
                        else:
                            status = 403
                            self._send_response(sock, 403, DENIED_BODY)
                        return
                    dev_id = reopened["device"]
                    dev_num = int(reopened["device_num"])
                    role = reopened["role"]
                    ch_hex = hashlib.sha256(cookie_token.encode("utf-8")).hexdigest() if cookie_token else None
                    res_st, res_payload = self._service.request(
                        dev_id, "GET", "/api/session", None, role=role, contract=contract, cookie_hash=ch_hex
                    )
                    status = res_st
                    extra_h = [_cookie_header(cookie_token)] if cookie_token else None
                    self._send_response(
                        sock,
                        res_st,
                        json.dumps(res_payload, ensure_ascii=False).encode("utf-8"),
                        extra_headers=extra_h,
                        no_store=True,
                    )
                    return

                # Known cookie with its own login learns its state: waiting, ended, cut_off.
                if reason in ("waiting", "ended", "cut_off") and is_api:
                    dev_num = auth.get("device_num")
                    status = 403
                    self._send_response(
                        sock,
                        403,
                        json.dumps({"code": "denied", "state": reason}).encode("utf-8"),
                    )
                    return

                # Known login without known cookie may ONLY register a device (kind only).
                if method == "POST" and base_path == "/api/devices/register" and reason in ("no_cookie", "unknown_device"):
                    if hdr_map.get("origin") != self.origin or not _is_json_content_type(hdr_map.get("content-type")):
                        status = 403
                        self._send_response(sock, 403, DENIED_BODY)
                        return
                    if contract is not None and contract != str(CONTRACT_VERSION):
                        status = 400
                        self._send_response(sock, 400, VERSION_MISMATCH_BODY)
                        return
                    try:
                        payload = json.loads(raw_body.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        status = 400
                        self._send_response(sock, 400, INVALID_INPUT_BODY)
                        return
                    if has_control_char(payload):
                        status = 400
                        self._send_response(sock, 400, INVALID_INPUT_BODY)
                        return
                    if not isinstance(payload, dict) or set(payload.keys()) != {"kind"} or payload["kind"] not in ("phone", "pc"):
                        status = 400
                        self._send_response(sock, 400, INVALID_INPUT_BODY)
                        return
                    reg_st, reg_body, new_tok = self._service.register_device(login, payload["kind"])
                    status = reg_st
                    dev_num = reg_body.get("device_num")
                    extra_h: list[tuple[str, str]] = []
                    if new_tok is not None:
                        extra_h.append(_cookie_header(new_tok))
                    self._send_response(
                        sock,
                        reg_st,
                        json.dumps(reg_body, ensure_ascii=False).encode("utf-8"),
                        extra_headers=extra_h,
                    )
                    return

                # Known login without cookie may still fetch the static page itself.
                if method == "GET" and not is_api:
                    safe = _is_safe_static_path(path)
                    entry = self._static_map.get(safe) if safe is not None else None
                    if entry is None:
                        status = 404
                        self._send_response(sock, 404, NOT_FOUND_BODY)
                        return
                    data, ctype = entry
                    status = 200
                    self._send_response(sock, 200, data, content_type=ctype, no_store=False)
                    return

                # Everything else -> 403.
                status = 403
                self._send_response(sock, 403, DENIED_BODY)
                return

            # Authenticated, approved device within session TTL.
            dev_id = auth["device"]
            dev_num = int(auth["device_num"])
            role = auth["role"]
            ch_hex = hashlib.sha256(cookie_token.encode("utf-8")).hexdigest() if cookie_token else None
            renew_cookie = [_cookie_header(cookie_token)] if cookie_token else None

            if not is_api:
                if method != "GET":
                    status = 405
                    self._send_response(sock, 405, b'{"code":"method_not_allowed"}')
                    return
                safe = _is_safe_static_path(path)
                entry = self._static_map.get(safe) if safe is not None else None
                if entry is None:
                    status = 404
                    self._send_response(sock, 404, NOT_FOUND_BODY)
                    return
                data, ctype = entry
                status = 200
                self._send_response(sock, 200, data, content_type=ctype, extra_headers=renew_cookie, no_store=False)
                return

            if contract is not None and contract != str(CONTRACT_VERSION):
                status = 400
                self._send_response(sock, 400, VERSION_MISMATCH_BODY)
                return

            # Enforce Origin + Content-Type: application/json on every write/POST.
            req_body: Any = None
            if method == "POST":
                if hdr_map.get("origin") != self.origin or not _is_json_content_type(hdr_map.get("content-type")):
                    status = 403
                    self._send_response(sock, 403, DENIED_BODY)
                    return
                try:
                    req_body = json.loads(raw_body.decode("utf-8")) if raw_body else None
                except (UnicodeDecodeError, json.JSONDecodeError):
                    status = 400
                    self._send_response(sock, 400, INVALID_INPUT_BODY)
                    return
                if request_has_control_char(base_path, req_body):
                    status = 400
                    self._send_response(sock, 400, INVALID_INPUT_BODY)
                    return
                if base_path == "/api/session":
                    reopened = self._service.open_session(login, cookie_token)
                    res_st, res_payload = self._service.request(
                        dev_id, "GET", "/api/session", None, role=role, contract=contract, cookie_hash=ch_hex
                    )
                    status = res_st
                    self._send_response(
                        sock,
                        res_st,
                        json.dumps(res_payload, ensure_ascii=False).encode("utf-8"),
                        extra_headers=renew_cookie,
                        no_store=True,
                    )
                    return
                if base_path == "/api/devices/register":
                    status = 403
                    self._send_response(sock, 403, DENIED_BODY)
                    return

            if method not in ("GET", "POST"):
                status = 405
                self._send_response(sock, 405, b'{"code":"method_not_allowed"}')
                return

            res_st, res_payload = self._service.request(
                dev_id, method, path, req_body, role=role, contract=contract, cookie_hash=ch_hex
            )
            status = res_st
            self._send_response(
                sock,
                res_st,
                json.dumps(res_payload, ensure_ascii=False).encode("utf-8"),
                extra_headers=renew_cookie,
                no_store=True,
            )
        except OutcomeUnknown:
            status = 503
            self._send_response(sock, 503, NOT_KNOWN_BODY, no_store=True)
        except Exception as exc:
            status = 500
            self._logger.log_error(exc)
            self._send_response(sock, 500, b'{"code":"internal"}', no_store=True)
        finally:
            ms = (time.perf_counter() - t0) * 1000.0
            self._logger.log(method, path, status, ms, dev_num)
            try:
                sock.close()
            except OSError:
                pass

    def _dispatch_ready(self, pc: _PendingConn, raw_body: bytes) -> None:
        base_path = pc.target.split("?", 1)[0]
        is_changes = pc.method == "GET" and base_path == "/api/changes"
        sem = self._changes_sem if is_changes else self._regular_sem
        pool = self._changes_pool if is_changes else self._regular_pool
        if not sem.acquire(blocking=False):
            self._send_response(pc.sock, 503, NOT_KNOWN_BODY)
            try:
                pc.sock.close()
            except OSError:
                pass
            return

        def _run() -> None:
            try:
                self._handle_request(pc, raw_body)
            finally:
                sem.release()

        pool.submit(_run)

    def _parse_headers(self, pc: _PendingConn) -> bool:
        idx = pc.buf.find(b"\r\n\r\n")
        if idx == -1:
            if len(pc.buf) > MAX_HEADER_BYTES:
                self._send_error_async(pc.sock, 400, b'{"code":"header_too_large"}')
                return False
            return False
        head_bytes = bytes(pc.buf[:idx])
        if len(head_bytes) > MAX_HEADER_BYTES:
            self._send_error_async(pc.sock, 400, b'{"code":"header_too_large"}')
            return False
        try:
            lines = head_bytes.decode("iso-8859-1").split("\r\n")
        except UnicodeDecodeError:
            self._close_sock(pc.sock)
            return False
        if not lines or len(lines) > MAX_HEADER_LINES:
            self._send_error_async(pc.sock, 400, b'{"code":"bad_request"}')
            return False
        req_parts = lines[0].split(" ")
        if len(req_parts) != 3 or not req_parts[2].startswith("HTTP/"):
            self._send_error_async(pc.sock, 400, b'{"code":"bad_request"}')
            return False
        pc.method = req_parts[0]
        pc.target = req_parts[1]
        cl_val: int | None = None
        for line in lines[1:]:
            if ":" not in line:
                self._send_error_async(pc.sock, 400, b'{"code":"bad_header"}')
                return False
            k, v = line.split(":", 1)
            pc.headers_raw.append((k.strip(), v.strip()))
            if k.strip().lower() == "content-length":
                try:
                    n = int(v.strip())
                except ValueError:
                    self._send_error_async(pc.sock, 400, b'{"code":"bad_length"}')
                    return False
                if n < 0 or n > MAX_BODY_BYTES:
                    self._send_error_async(pc.sock, 413, b'{"code":"body_too_large"}')
                    return False
                cl_val = n
        pc.content_length = cl_val or 0
        pc.header_len = idx + 4
        pc.header_done = True
        return True

    def serve_forever(self) -> None:
        while not self._stop_evt.is_set():
            try:
                events = self._sel.select(timeout=0.2)
            except (OSError, ValueError):
                break
            now = time.monotonic()
            for key, _ in events:
                if key.data is None:
                    while True:
                        try:
                            client, _ = self._srv.accept()
                        except BlockingIOError:
                            break
                        except OSError:
                            break
                        if len(self._pending) >= MAX_PENDING_SOCKS:
                            self._evict_oldest_pending()
                        client.setblocking(False)
                        pc = _PendingConn(client, now)
                        self._pending[client] = pc
                        try:
                            self._sel.register(client, selectors.EVENT_READ, data=pc)
                        except (OSError, ValueError):
                            self._pending.pop(client, None)
                            try:
                                client.close()
                            except OSError:
                                pass
                else:
                    pc = key.data
                    try:
                        chunk = pc.sock.recv(65536)
                    except BlockingIOError:
                        continue
                    except OSError:
                        self._close_sock(pc.sock)
                        continue
                    if not chunk:
                        self._close_sock(pc.sock)
                        continue
                    pc.buf.extend(chunk)
                    if not pc.header_done:
                        if not self._parse_headers(pc):
                            continue
                    if len(pc.buf) - pc.header_len > MAX_BODY_BYTES:
                        self._send_error_async(pc.sock, 413, b'{"code":"body_too_large"}')
                        continue
                    if len(pc.buf) - pc.header_len >= pc.content_length:
                        raw_body = bytes(pc.buf[pc.header_len : pc.header_len + pc.content_length])
                        sock = pc.sock
                        try:
                            self._sel.unregister(sock)
                        except (KeyError, ValueError, OSError):
                            pass
                        self._pending.pop(sock, None)
                        sock.setblocking(True)
                        self._dispatch_ready(pc, raw_body)

            # Expire slow/silent connections.
            expired = [
                pc.sock
                for pc in list(self._pending.values())
                if (now - pc.started) > (BODY_TIMEOUT_S if pc.header_done else HEADER_TIMEOUT_S)
            ]
            for sock in expired:
                self._close_sock(sock)

    def shutdown(self) -> None:
        self._stop_evt.set()
        self._service.close()

    def server_close(self) -> None:
        self._stop_evt.set()
        self._service.close()
        for sock in list(self._pending.keys()):
            self._close_sock(sock)
        try:
            self._sel.unregister(self._srv)
        except (KeyError, ValueError, OSError):
            pass
        try:
            self._srv.close()
        except OSError:
            pass
        try:
            self._sel.close()
        except OSError:
            pass
        self._regular_pool.shutdown(wait=False)
        self._changes_pool.shutdown(wait=False)
        self._error_pool.shutdown(wait=False)
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        self._logger.close()


def create_app_server(
    *,
    socket_path: Path | str,
    static_dir: Path | str,
    origin: str,
    dsn: str,
    log_path: Path | str | None = None,
    must_not_undo_path: Path | str | None = None,
    long_poll_timeout: float = 25.0,
    practice: bool = True,
    open_all_actions: bool = False,
) -> AppServer:
    if open_all_actions or os.environ.get("STUDIO_OPEN_ALL_ACTIONS", "").strip().lower() in ("1", "true", "yes"):
        raise PermissionError("open_all_actions_forbidden_in_production")
    if _invoked_via_serve_app_cli():
        refuse_root()
    return AppServer(
        socket_path=socket_path,
        static_dir=static_dir,
        origin=origin,
        dsn=dsn,
        log_path=log_path,
        must_not_undo_path=must_not_undo_path,
        long_poll_timeout=long_poll_timeout,
        practice=practice,
        open_all_actions=open_all_actions,
    )
