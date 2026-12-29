"""Encrypted streaming backups and verified restores for studio (H33).

Uses only the Python standard library and external programs gpg, tar, zstd,
rclone, and docker (with gzip fallback when zstd is not installed).
No unencrypted archive byte ever touches disk during make.
No private key, password, session key, or personal data appears in settings,
logs, outputs, or command lines.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import functools
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Protocol

# Matches studio/cli.py _LOCK so make excludes intake, destroy, orphans, and another make.
ADVISORY_LOCK = 8374619201
ARCHIVE_RE = re.compile(r"^(\d{8}T\d{6}Z)-(\d{6})(?:-(db|files))?\.(tar\.(?:zst|gz)\.gpg)$")
MUST_NOT_UNDO_FILENAME = "must-not-undo.jsonl"
STATE_FILENAME = "state.json"
KST = timezone(timedelta(hours=9))
CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming chunks keep peak RSS low.
KEEP_MIN_READABLE = 7
THIN_AFTER_DAYS = 2
MAX_AGE_DAYS = 35
PROOF_CACHE_SECONDS = 7 * 86400
DAILY_SECONDS = 86400
BUSY_SECONDS = 600
IDLE_SECONDS = 3600
MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB minimum free disk before any run.
FILES_MIN_TIMEOUT_SECONDS = 1200  # At least 20 minutes for files archives.
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"

_REQUIRED_SETTINGS = ("data_dir", "container", "copy_place", "recipients", "work_dir", "must_not_undo_path")
_FORBIDDEN_KEY_PARTS = (
    "password",
    "passwd",
    "passphrase",
    "private_key",
    "secret_key",
    "secret",
    "token",
    "credential",
)
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_NUMBER_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PHONE_RE = re.compile(r"^01[016789]-?\d{3,4}-?\d{4}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SNAPSHOT_RE = re.compile(r"^[0-9A-Fa-f-]+$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_ARCHIVE_TOP = frozenset({"db.dump", "db.dump.parts", "roles.sql", "roles.sql.parts", "files", "inbox", "manifest.json"})
_MUST_NOT_UNDO_FN = "api.commit(jsonb,jsonb,jsonb)"
_REMOTE_RE = re.compile(r"^[A-Za-z0-9._-]+:.*|^:local:.*")
_CREDENTIAL_PREFIX = "credential:"
_CRED_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_OWN_TMP_RE = re.compile(
    r"^\.(?:"
    r"\d{8}T\d{6}Z-\d{6}(?:-(?:db|files))?\.tar\.(?:zst|gz)\.gpg(?:\.sha256)?"
    r"|state\.json"
    r"|must-not-undo\.jsonl"
    r")\.tmp\.[A-Za-z0-9]+$"
)


class CopyError(RuntimeError):
    """Expected operational or validation failure with a single safe message line."""


class CopyBusyError(CopyError):
    """Raised when another copy process already holds the work_dir lock."""


class _BadEncodingError(CopyError):
    """File exists and was read, but its bytes are not valid UTF-8."""


_LOCK_LOCAL = threading.local()


@contextmanager
def _work_dir_lock(work_dir: Path):
    try:
        work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = str(work_dir.resolve())
    except OSError as exc:
        raise CopyError(f"lock_error errno={exc.errno}") from None
    held: dict[str, int] = getattr(_LOCK_LOCAL, "held", None) or {}
    _LOCK_LOCAL.held = held
    if held.get(key, 0) > 0:
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(work_dir, flags)
    except OSError as exc:
        raise CopyError(f"lock_error errno={exc.errno}") from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise CopyBusyError("copies_busy") from None
            raise CopyError(f"lock_error errno={exc.errno}") from None
        held[key] = 1
        try:
            yield
        finally:
            held[key] = 0
    finally:
        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(fd)


def _encode_member_rel(rel: str) -> str:
    raw = os.fsencode(rel)
    return "".join(
        "%25" if b == 0x25 else (chr(b) if (0x20 <= b < 0x7F and b != 0x5C) else f"%{b:02X}")
        for b in raw
    )


def _decode_member_path(norm: str, *, index: int = 0) -> str:
    parts = norm.split("/")
    if parts[0] not in ("files", "inbox"):
        return norm
    out_parts = [parts[0]]
    for part in parts[1:]:
        raw = bytearray()
        i, n = 0, len(part)
        while i < n:
            ch = part[i]
            if ch == "%":
                hx = part[i + 1 : i + 3]
                if len(hx) != 2 or not all(c in "0123456789ABCDEF" for c in hx):
                    raise CopyError(f"invalid escaped archive member name (entry {index})")
                raw.append(int(hx, 16))
                i += 3
            else:
                b = ord(ch)
                if b >= 0x80:
                    raise CopyError(f"invalid escaped archive member name (entry {index})")
                raw.append(b)
                i += 1
        raw_b = bytes(raw)
        if not raw_b or b"\x00" in raw_b or b"/" in raw_b or b"\\" in raw_b or raw_b in (b".", b".."):
            raise CopyError(f"unsafe decoded archive member name (entry {index})")
        out_parts.append(os.fsdecode(raw_b))
    return "/".join(out_parts)


def _one_line(msg: str) -> str:
    s = msg.replace("\r", " ").replace("\n", " ").strip()
    return s or "copy error"


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise CopyError("timestamp must include timezone")
    return now.astimezone(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(val: str | datetime) -> datetime:
    if isinstance(val, datetime):
        if val.tzinfo is None:
            raise ValueError("timestamp must include timezone")
        return val.astimezone(timezone.utc)
    if not isinstance(val, str) or not val.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string")
    raw = val.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return dt.astimezone(timezone.utc)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for buf in iter(lambda: fp.read(65536), b""):
            h.update(buf)
    return h.hexdigest()


def _parse_archive_info(name: str) -> tuple[datetime, int, str] | None:
    m = ARCHIVE_RE.match(name)
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    kind = m.group(3) or "both"
    return dt, int(m.group(2)), kind


def _parse_archive_time_seq(name: str) -> tuple[datetime, int] | None:
    info = _parse_archive_info(name)
    if info is None:
        return None
    return info[0], info[1]


def _effective_timeout(settings: dict[str, Any], *, kind: str = "db", size_bytes: int = 0) -> int:
    base = max(120, int(settings.get("timeout_seconds", 120)))
    per_mb = (size_bytes + 1024 * 1024 - 1) // (1024 * 1024) if size_bytes > 0 else 0
    size_timeout = int(size_bytes // (512 * 1024)) + 120 if size_bytes > 0 else 0
    floor = FILES_MIN_TIMEOUT_SECONDS if kind == "files" else 0
    return max(base, per_mb, size_timeout, floor)


def _check_free_space(path: Path, min_free_bytes: int = MIN_FREE_BYTES) -> None:
    target = path
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        free = shutil.disk_usage(target).free
    except OSError as exc:
        raise CopyError(f"cannot check free disk space: os_error errno={exc.errno}") from None
    if free < min_free_bytes:
        raise CopyError(
            f"no room: {free // (1024 * 1024)} MiB free, "
            f"{min_free_bytes // (1024 * 1024)} MiB required"
        )


def _is_archive_name(name: str) -> bool:
    return bool(name and "\n" not in name and "\r" not in name and ARCHIVE_RE.fullmatch(name))


def _is_our_temp_name(name: str) -> bool:
    return bool(
        name
        and "\n" not in name
        and "\r" not in name
        and "/" not in name
        and "\\" not in name
        and _OWN_TMP_RE.fullmatch(name)
    )


def _is_our_filename(name: str) -> bool:
    if not name or name in (".", "..") or any(ch in name for ch in ("/", "\\", "\x00", "\r", "\n")):
        return False
    if _is_archive_name(name):
        return True
    if name.endswith(".sha256") and _is_archive_name(name[:-7]):
        return True
    if name in (STATE_FILENAME, MUST_NOT_UNDO_FILENAME):
        return True
    return _is_our_temp_name(name)


def _validate_copy_place(copy_place: str) -> None:
    if not copy_place or any(ch in copy_place for ch in ("\x00", "\r", "\n")):
        raise CopyError("setting copy_place is invalid")
    if copy_place.startswith(":local:"):
        folder = copy_place[len(":local:") :]
        if "\\" in folder:
            raise CopyError("setting copy_place must not contain backslashes")
        parts = [p for p in folder.split("/") if p != ""]
        if not parts:
            raise CopyError("setting copy_place must include a folder path")
        if any(p in (".", "..") for p in parts):
            raise CopyError("setting copy_place must not contain '.' or '..'")
        return
    if _REMOTE_RE.match(copy_place):
        _, folder = copy_place.split(":", 1)
        if "\\" in folder:
            raise CopyError("setting copy_place must not contain backslashes")
        parts = [p for p in folder.split("/") if p != ""]
        if not parts:
            raise CopyError("setting copy_place must include a folder (remote: alone is refused)")
        if any(p in (".", "..") for p in parts):
            raise CopyError("setting copy_place must not contain '.' or '..'")
        return
    if "\\" in copy_place:
        raise CopyError("setting copy_place must not contain backslashes")
    parts = [p for p in copy_place.split("/") if p != ""]
    if any(p == ".." for p in parts):
        raise CopyError("setting copy_place must not contain '..'")


def _parse_credential_ref(rclone_config: str) -> str | None:
    if not rclone_config.startswith(_CREDENTIAL_PREFIX):
        return None
    name = rclone_config[len(_CREDENTIAL_PREFIX) :]
    if not name or name in (".", "..") or not _CRED_NAME_RE.fullmatch(name):
        raise CopyError(f"invalid rclone_config credential name: {name or '<empty>'}")
    return name


def _validate_rclone_config_source_syntax(src: str) -> str:
    if not isinstance(src, str) or not src.strip():
        raise CopyError("setting rclone_config_source must be a non-empty absolute path")
    s = src.strip()
    if any(ch in s for ch in ("\x00", "\r", "\n", ":")):
        raise CopyError("setting rclone_config_source contains invalid characters")
    if not s.startswith("/"):
        raise CopyError(f"rclone_config_source must be an absolute path: {s}")
    if any(p == ".." for p in s.split("/")):
        raise CopyError(f"rclone_config_source must not contain '..': {s}")
    return s


def _validate_rclone_config_source_file(src: str) -> str:
    s = _validate_rclone_config_source_syntax(src)
    try:
        st = os.lstat(s)
    except FileNotFoundError:
        raise CopyError(f"rclone_config_source not found: {s}") from None
    except OSError:
        raise CopyError(f"cannot inspect rclone_config_source: {s}") from None
    if not stat.S_ISREG(st.st_mode):
        raise CopyError(f"rclone_config_source must be a regular file: {s}")
    if st.st_uid != 0:
        raise CopyError(f"rclone_config_source must be owned by root: {s}")
    if (stat.S_IMODE(st.st_mode) & ~0o600) != 0:
        raise CopyError(f"rclone_config_source mode must be 0600 or stricter: {s}")
    return s


def resolve_rclone_config(settings: dict[str, Any]) -> str | None:
    """Resolve rclone_config, handling credential:NAME via CREDENTIALS_DIRECTORY or root source."""
    cfg = settings.get("rclone_config")
    if not cfg:
        return None
    cred_name = _parse_credential_ref(cfg)
    if cred_name is None:
        return cfg
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY", "").strip()
    if cred_dir:
        cred_path = Path(cred_dir) / cred_name
        try:
            st = os.lstat(cred_path)
        except OSError:
            raise CopyError(f"rclone credential file not found: {cred_path}") from None
        if not stat.S_ISREG(st.st_mode):
            raise CopyError(f"rclone credential must be a regular file: {cred_path}")
        return str(cred_path)
    if os.geteuid() != 0:
        raise CopyError("rclone_config credential requires CREDENTIALS_DIRECTORY or root")
    src = settings.get("rclone_config_source")
    if not isinstance(src, str) or not src.strip():
        raise CopyError("setting rclone_config_source is required when rclone_config uses credential:")
    return _validate_rclone_config_source_file(src)


def _is_remote_place(place: str) -> bool:
    return bool(_REMOTE_RE.match(place))


def _is_busy_window_kst(now_utc: datetime) -> bool:
    local = now_utc.astimezone(KST)
    if local.weekday() >= 5:
        return False
    hm = (local.hour, local.minute)
    return (12, 0) <= hm <= (20, 0)


def is_due(now_utc: datetime, last_at_utc: datetime | None, changed: bool) -> tuple[bool, str]:
    """Return (should_copy, reason_code) according to the KST schedule."""
    now_u = _now_utc(now_utc)
    if last_at_utc is None:
        return True, "no_copy"
    last_u = _now_utc(last_at_utc)
    elapsed = (now_u - last_u).total_seconds()
    if elapsed >= DAILY_SECONDS:
        return True, "daily"
    if not changed:
        return False, "unchanged"
    interval = BUSY_SECONDS if _is_busy_window_kst(now_u) else IDLE_SECONDS
    if elapsed >= interval:
        return True, ("changed_10m" if interval == BUSY_SECONDS else "changed_hourly")
    return False, "recent"


def _check_no_secret_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if any(part in kl for part in _FORBIDDEN_KEY_PARTS):
                raise CopyError(f"forbidden secret key in settings: {k}")
            _check_no_secret_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _check_no_secret_keys(item)


def validate_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate settings dict without guessing any missing required field."""
    if not isinstance(raw, dict):
        raise CopyError("settings must be a JSON object")
    _check_no_secret_keys(raw)
    missing = [k for k in _REQUIRED_SETTINGS if k not in raw or raw[k] is None or raw[k] == "" or raw[k] == []]
    if missing:
        raise CopyError(f"missing required setting(s): {', '.join(missing)}")
    for key in ("data_dir", "container", "copy_place", "work_dir", "must_not_undo_path"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise CopyError(f"setting {key} must be a non-empty string")
    recipients = raw["recipients"]
    if not isinstance(recipients, list) or not recipients:
        raise CopyError("setting recipients must be a non-empty list of public key files")
    for item in recipients:
        if not isinstance(item, str) or not item.strip():
            raise CopyError("each recipient must be a non-empty file path string")
    container = raw["container"].strip()
    if not _SAFE_IDENT_RE.match(container):
        raise CopyError("setting container contains invalid characters")
    copy_place = raw["copy_place"].strip()
    _validate_copy_place(copy_place)
    rclone_config_raw = raw.get("rclone_config")
    rclone_config_source_raw = raw.get("rclone_config_source")
    rclone_config: str | None = None
    rclone_config_source: str | None = None
    if _is_remote_place(copy_place):
        if not isinstance(rclone_config_raw, str) or not rclone_config_raw.strip():
            raise CopyError("setting rclone_config is required for a remote copy_place")
        rclone_config = rclone_config_raw.strip()
    elif rclone_config_raw is not None and str(rclone_config_raw).strip():
        if not isinstance(rclone_config_raw, str):
            raise CopyError("setting rclone_config must be a string path")
        rclone_config = rclone_config_raw.strip()
    if rclone_config is not None:
        cred_name = _parse_credential_ref(rclone_config)
        if cred_name is not None:
            if not isinstance(rclone_config_source_raw, str) or not rclone_config_source_raw.strip():
                raise CopyError("setting rclone_config_source is required when rclone_config uses credential:")
            rclone_config_source = _validate_rclone_config_source_syntax(rclone_config_source_raw)
        elif rclone_config_source_raw is not None and str(rclone_config_source_raw).strip():
            raise CopyError("setting rclone_config_source is only used with rclone_config credential:NAME")
    elif rclone_config_source_raw is not None and str(rclone_config_source_raw).strip():
        raise CopyError("setting rclone_config_source is only used with rclone_config credential:NAME")
    db_user = str(raw.get("db_user", "studio")).strip()
    db_name = str(raw.get("db_name", "studio")).strip()
    db_socket = str(raw.get("db_socket", "/var/run/postgresql")).strip()
    timeout_s = int(raw.get("timeout_seconds", 120))
    if not db_user or not db_name or not db_socket or timeout_s <= 0:
        raise CopyError("invalid database or timeout setting")
    out: dict[str, Any] = {
        "data_dir": str(Path(raw["data_dir"]).resolve()),
        "container": container,
        "copy_place": copy_place,
        "recipients": [r.strip() for r in recipients],
        "work_dir": str(Path(raw["work_dir"]).resolve()),
        "must_not_undo_path": raw["must_not_undo_path"].strip(),
        "db_user": db_user,
        "db_name": db_name,
        "db_socket": db_socket,
        "timeout_seconds": timeout_s,
    }
    if rclone_config is not None:
        out["rclone_config"] = rclone_config
    if rclone_config_source is not None:
        out["rclone_config_source"] = rclone_config_source
    return out


def load_settings(path: str | Path) -> dict[str, Any]:
    """Load and validate JSON settings from disk."""
    p = Path(path)
    if not p.is_file():
        raise CopyError(f"settings file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CopyError(f"cannot read settings: {_one_line(str(exc))}") from None
    return validate_settings(raw)


class ContainerRunner(Protocol):
    def spawn_pg_dump(
        self, container: str, user: str, dbname: str, socket_dir: str, snapshot: str | None = None
    ) -> subprocess.Popen[bytes]: ...

    def spawn_pg_restore(
        self, container: str, user: str, dbname: str, socket_dir: str
    ) -> subprocess.Popen[bytes]: ...

    def spawn_psql(
        self,
        container: str,
        user: str,
        dbname: str,
        socket_dir: str,
        *,
        tuples_only: bool = True,
        on_error_stop: bool = True,
    ) -> subprocess.Popen[bytes]: ...


class DockerContainer:
    """Thin adapter around `docker exec` so tests can substitute local pg17 binaries."""

    def __init__(self, docker_bin: str = "docker") -> None:
        self.docker_bin = docker_bin

    def _exec(self, container: str, argv: list[str]) -> subprocess.Popen[bytes]:
        if shutil.which(self.docker_bin) is None:
            raise CopyError("docker program not found")
        return subprocess.Popen(
            [self.docker_bin, "exec", "-i", "-u", "postgres", container, *argv],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def spawn_pg_dump(
        self, container: str, user: str, dbname: str, socket_dir: str, snapshot: str | None = None
    ) -> subprocess.Popen[bytes]:
        argv = ["pg_dump", "-Fc", "-h", socket_dir, "-U", user, "-d", dbname]
        if snapshot:
            if not _SNAPSHOT_RE.match(snapshot):
                raise CopyError("invalid snapshot identifier")
            argv.append(f"--snapshot={snapshot}")
        return self._exec(container, argv)

    def spawn_pg_restore(
        self, container: str, user: str, dbname: str, socket_dir: str
    ) -> subprocess.Popen[bytes]:
        return self._exec(container, ["pg_restore", "-Fc", "--exit-on-error", "-h", socket_dir, "-U", user, "-d", dbname])

    def spawn_psql(
        self,
        container: str,
        user: str,
        dbname: str,
        socket_dir: str,
        *,
        tuples_only: bool = True,
        on_error_stop: bool = True,
    ) -> subprocess.Popen[bytes]:
        argv = ["psql", "-X", "-q", "-h", socket_dir, "-U", user, "-d", dbname]
        if tuples_only:
            argv.extend(["-t", "-A"])
        if on_error_stop:
            argv.extend(["-v", "ON_ERROR_STOP=1"])
        return self._exec(container, argv)


class CopyStore(Protocol):
    def list_files(self) -> list[str]: ...
    def put_and_verify(self, src: Path, name: str, expected_sha: str, size: int) -> None: ...
    def read_sha256_sidecar(self, name: str) -> str | None: ...
    def compute_sha256(self, name: str) -> str: ...
    def delete_archive(self, name: str) -> None: ...
    def clean_temp(self) -> None: ...
    def read_text(self, name: str) -> str | None: ...
    def write_text_atomic(self, name: str, text: str) -> None: ...
    def append_line(self, name: str, line: str) -> None: ...
    def copy_to_local(self, name: str, dst: Path) -> None: ...


class LocalCopyStore:
    """Copy place backed by a mounted local directory (never auto-created if missing)."""

    def __init__(self, root: str | Path, timeout_seconds: int = 120) -> None:
        self.root = Path(root)
        self.timeout_seconds = timeout_seconds

    def _require_root(self) -> None:
        if not self.root.exists() or not self.root.is_dir():
            raise CopyError(f"copy place unavailable: {self.root}")

    def list_files(self) -> list[str]:
        self._require_root()
        try:
            return sorted(p.name for p in self.root.iterdir() if p.is_file() and _is_our_filename(p.name))
        except OSError as exc:
            raise CopyError(f"cannot list copy place: {_one_line(exc.strerror or str(exc))}") from None

    def clean_temp(self) -> None:
        if not self.root.is_dir():
            return
        with suppress(OSError):
            for p in self.root.iterdir():
                if p.is_file() and _is_our_temp_name(p.name):
                    with suppress(OSError):
                        p.unlink()

    def put_and_verify(self, src: Path, name: str, expected_sha: str, size: int) -> None:
        self._require_root()
        tok = secrets.token_hex(16)
        tmp = self.root / f".{name}.tmp.{tok}"
        dst = self.root / name
        sidecar_tmp = self.root / f".{name}.sha256.tmp.{tok}"
        sidecar = self.root / f"{name}.sha256"
        if dst.is_symlink() or sidecar.is_symlink():
            raise CopyError("refusing to write through symlink in copy place")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(tmp, flags, 0o600)
            try:
                with os.fdopen(fd, "wb") as wf, src.open("rb") as rf:
                    shutil.copyfileobj(rf, wf, length=CHUNK_SIZE)
                    wf.flush()
                    os.fsync(wf.fileno())
            except BaseException:
                with suppress(OSError):
                    tmp.unlink()
                raise
            os.replace(tmp, dst)
            actual_sha = _sha256_file(dst)
            if actual_sha != expected_sha or dst.stat().st_size != size:
                with suppress(OSError):
                    dst.unlink()
                raise CopyError("copy verification failed after write (SHA-256 mismatch)")
            sfd = os.open(sidecar_tmp, flags, 0o600)
            with os.fdopen(sfd, "w", encoding="utf-8") as sw:
                sw.write(f"{actual_sha}  {name}\n")
                sw.flush()
                os.fsync(sw.fileno())
            os.replace(sidecar_tmp, sidecar)
        except CopyError:
            raise
        except TimeoutError as exc:
            with suppress(OSError):
                tmp.unlink()
            with suppress(OSError):
                sidecar_tmp.unlink()
            raise CopyError(f"copy place timed out: {_one_line(str(exc))}") from None
        except OSError as exc:
            with suppress(OSError):
                tmp.unlink()
            with suppress(OSError):
                sidecar_tmp.unlink()
            if exc.errno == errno.ENOSPC:
                raise CopyError("copy place is full") from None
            raise CopyError(f"copy place write failed: {_one_line(exc.strerror or str(exc))}") from None

    def read_sha256_sidecar(self, name: str) -> str | None:
        self._require_root()
        p = self.root / f"{name}.sha256"
        try:
            text = p.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise CopyError(f"cannot read sidecar: {_one_line(str(exc))}") from None
        if not text:
            return None
        parts = text.split()
        if len(parts) >= 1 and len(parts[0]) == 64 and all(c in "0123456789abcdef" for c in parts[0].lower()):
            return parts[0].lower()
        return None

    def compute_sha256(self, name: str) -> str:
        self._require_root()
        p = self.root / name
        try:
            return _sha256_file(p)
        except OSError as exc:
            raise CopyError(f"cannot read archive: {_one_line(exc.strerror or str(exc))}") from None

    def delete_archive(self, name: str) -> None:
        self._require_root()
        if not _is_archive_name(name):
            raise CopyError("refusing to delete unexpected filename")
        p = self.root / name
        if p.exists():
            p.unlink()
        sc = self.root / f"{name}.sha256"
        if sc.exists():
            with suppress(OSError):
                sc.unlink()

    def read_text(self, name: str) -> str | None:
        """Return text if present, None ONLY if absent, or raise CopyError if unreadable."""
        self._require_root()
        p = self.root / name
        try:
            return p.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError:
            raise _BadEncodingError("cannot read from copy place: bad_encoding") from None
        except OSError as exc:
            raise CopyError(f"cannot read from copy place: os_error errno={exc.errno}") from None

    def write_text_atomic(self, name: str, text: str) -> None:
        self._require_root()
        dst = self.root / name
        if dst.is_symlink():
            raise CopyError("refusing to write through symlink in copy place")
        tmp = self.root / f".{name}.tmp.{secrets.token_hex(16)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(tmp, flags, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as wf:
                wf.write(text)
                wf.flush()
                os.fsync(wf.fileno())
            os.replace(tmp, dst)
        except BaseException:
            with suppress(OSError):
                tmp.unlink()
            raise

    def append_line(self, name: str, line: str) -> None:
        self._require_root()
        p = self.root / name
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = (line.rstrip("\r\n") + "\n").encode("utf-8")
            os.write(fd, data)
            os.fsync(fd)
        finally:
            with suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def copy_to_local(self, name: str, dst: Path) -> None:
        self._require_root()
        src = self.root / name
        if not src.is_file():
            raise CopyError(f"archive not found: {name}")
        shutil.copyfile(src, dst)


class RcloneCopyStore:
    """Copy place backed by an rclone remote (including :local:<path>)."""

    def __init__(self, remote: str, timeout_seconds: int = 120, *, config_path: str | None = None) -> None:
        cleaned = remote.rstrip("/")
        _validate_copy_place(cleaned)
        self.remote = cleaned
        self.timeout_seconds = timeout_seconds
        self.config_path = config_path

    def _base_argv(self) -> list[str]:
        argv = ["rclone"]
        if self.config_path:
            argv.extend(["--config", self.config_path])
        return argv

    def _run(
        self,
        args: list[str],
        *,
        stdin_bytes: bytes | None = None,
        stdout_path: Path | None = None,
        timeout_seconds: int | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if shutil.which("rclone") is None:
            raise CopyError("rclone program not found")
        tmo = int(timeout_seconds or self.timeout_seconds)
        env = dict(os.environ)
        env.setdefault("RCLONE_CONTIMEOUT", "15s")
        env["RCLONE_TIMEOUT"] = f"{tmo}s"
        cmd = [*self._base_argv(), *args]
        try:
            # Never inspect or expose rclone stderr (may mention token-refresh writes
            # or config details); rclone's own exit code decides success or failure.
            if stdout_path is not None:
                with stdout_path.open("wb") as wf:
                    return subprocess.run(
                        cmd,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=wf,
                        stderr=subprocess.DEVNULL,
                        timeout=tmo,
                    )
            return subprocess.run(
                cmd,
                env=env,
                input=stdin_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=tmo,
            )
        except subprocess.TimeoutExpired:
            raise CopyError("copy place timed out") from None
        except OSError as exc:
            raise CopyError(f"rclone failed: {_one_line(str(exc))}") from None

    def _join(self, name: str) -> str:
        if not name or name in (".", "..") or any(ch in name for ch in ("/", "\\", "\x00", "\r", "\n")):
            raise CopyError("refusing unexpected filename in copy place")
        return f"{self.remote}/{name}"

    def list_files(self) -> list[str]:
        res = self._run(["lsf", "--files-only", "--max-depth", "1", self.remote])
        if res.returncode != 0:
            raise CopyError("copy place unavailable")
        return sorted(
            name
            for line in res.stdout.decode("utf-8", "replace").splitlines()
            if (name := line.strip()) and _is_our_filename(name)
        )

    def clean_temp(self) -> None:
        with suppress(CopyError):
            for name in self.list_files():
                if _is_our_temp_name(name):
                    self._run(["deletefile", "--drive-use-trash=false", self._join(name)])

    def put_and_verify(
        self,
        src: Path,
        name: str,
        expected_sha: str,
        size: int,
        *,
        timeout_seconds: int | None = None,
    ) -> None:
        per_mb = (size + 1024 * 1024 - 1) // (1024 * 1024) if size > 0 else 0
        eff_tmo = max(120, int(timeout_seconds or self.timeout_seconds), per_mb)
        remote_dst = self._join(name)
        res = self._run(["copyto", str(src), remote_dst], timeout_seconds=eff_tmo)
        if res.returncode != 0:
            raise CopyError("copy place write failed")
        actual_sha = self.compute_sha256(name, timeout_seconds=eff_tmo)
        if actual_sha != expected_sha:
            self._run(["deletefile", "--drive-use-trash=false", remote_dst], timeout_seconds=eff_tmo)
            raise CopyError("copy verification failed after upload (SHA-256 mismatch)")
        sidecar = f"{actual_sha}  {name}\n".encode("utf-8")
        sc_res = self._run(["rcat", self._join(f"{name}.sha256")], stdin_bytes=sidecar, timeout_seconds=eff_tmo)
        if sc_res.returncode != 0:
            raise CopyError("failed to write verification sidecar")

    def read_sha256_sidecar(self, name: str) -> str | None:
        res = self._run(["cat", self._join(f"{name}.sha256")])
        if res.returncode in (3, 4):
            return None
        if res.returncode != 0:
            raise CopyError("cannot read sidecar from copy place")
        parts = res.stdout.decode("utf-8", "replace").strip().split()
        if parts and len(parts[0]) == 64 and all(c in "0123456789abcdef" for c in parts[0].lower()):
            return parts[0].lower()
        return None

    def compute_sha256(self, name: str, *, timeout_seconds: int | None = None) -> str:
        if shutil.which("rclone") is None:
            raise CopyError("rclone program not found")
        tmo = int(timeout_seconds or self.timeout_seconds)
        env = dict(os.environ)
        env.setdefault("RCLONE_CONTIMEOUT", "15s")
        env["RCLONE_TIMEOUT"] = f"{tmo}s"
        proc = subprocess.Popen(
            [*self._base_argv(), "cat", self._join(name)],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        h = hashlib.sha256()
        assert proc.stdout is not None
        try:
            for chunk in iter(lambda: proc.stdout.read(CHUNK_SIZE), b""):
                h.update(chunk)
            rc = proc.wait(timeout=tmo)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise CopyError("copy place timed out") from None
        finally:
            _close_proc_pipes(proc)
        if rc != 0:
            raise CopyError("cannot read archive from copy place")
        return h.hexdigest()

    def delete_archive(self, name: str) -> None:
        if not _is_archive_name(name):
            raise CopyError("refusing to delete unexpected filename")
        for target in (name, f"{name}.sha256"):
            res = self._run(["deletefile", "--drive-use-trash=false", self._join(target)])
            if res.returncode not in (0, 3, 4):
                raise CopyError("failed to delete archive from copy place")

    def read_text(self, name: str) -> str | None:
        """Return text if present, None ONLY on rclone exit 3/4 (not found), else raise CopyError."""
        res = self._run(["cat", self._join(name)])
        if res.returncode in (3, 4):
            return None
        if res.returncode != 0:
            raise CopyError("cannot read from copy place")
        return res.stdout.decode("utf-8", "replace")

    def write_text_atomic(self, name: str, text: str) -> None:
        res = self._run(["rcat", self._join(name)], stdin_bytes=text.encode("utf-8"))
        if res.returncode != 0:
            raise CopyError("failed to write state to copy place")

    def append_line(self, name: str, line: str) -> None:
        existing = self.read_text(name) or ""
        new_text = existing + line.rstrip("\r\n") + "\n"
        self.write_text_atomic(name, new_text)

    def copy_to_local(self, name: str, dst: Path) -> None:
        res = self._run(["copyto", self._join(name), str(dst)])
        if res.returncode != 0:
            raise CopyError("cannot fetch archive from copy place")


def make_store(settings: dict[str, Any]) -> CopyStore:
    place = settings["copy_place"]
    tmo = settings["timeout_seconds"]
    if _is_remote_place(place):
        return RcloneCopyStore(place, tmo, config_path=resolve_rclone_config(settings))
    return LocalCopyStore(place, tmo)


def _validate_undo_entry(kind: str, number: str, at: str | datetime) -> dict[str, str]:
    if not isinstance(kind, str) or not _KIND_RE.match(kind):
        raise ValueError("kind must be an ASCII action identifier")
    if not isinstance(number, str) or not _NUMBER_RE.match(number):
        raise ValueError("number must be an ASCII identifier without spaces or names")
    if _PHONE_RE.match(number):
        raise ValueError("number must not be a phone number")
    dt = _parse_ts(at)
    return {"kind": kind, "number": number, "at": _format_utc(dt)}


def remember(
    kind: str,
    number: str,
    at: str | datetime,
    *,
    host_path: str | Path | None = None,
    copy_place: str | Path | None = None,
    settings_path: str | Path | None = None,
) -> dict[str, Any]:
    """Append one checksummed entry via the unified studio.undo_list module.

    Never stores any name or phone number.
    """
    from studio.undo_list import remember as _remember

    return _remember(
        kind,
        number,
        at,
        host_path=host_path,
        copy_place=copy_place,
        settings_path=settings_path,
    )


def load_must_not_undo(copy_place: str | Path, timeout_seconds: int = 120) -> list[dict[str, Any]]:
    """Read and strictly verify checksummed entries from must-not-undo.jsonl."""
    from studio.undo_list import parse_and_verify_bytes

    place = str(copy_place)
    store: CopyStore = RcloneCopyStore(place, timeout_seconds) if _is_remote_place(place) else LocalCopyStore(place, timeout_seconds)
    raw = store.read_text(MUST_NOT_UNDO_FILENAME)
    if raw is None:
        return []
    return parse_and_verify_bytes(raw.encode("utf-8"), f"{place}/{MUST_NOT_UNDO_FILENAME}")


def _psql_exec(
    runner: ContainerRunner,
    container: str,
    user: str,
    dbname: str,
    socket_dir: str,
    sql: str,
    *,
    tuples_only: bool = True,
    on_error_stop: bool = True,
    timeout: int = 120,
) -> str:
    proc = runner.spawn_psql(container, user, dbname, socket_dir, tuples_only=tuples_only, on_error_stop=on_error_stop)
    try:
        out, err = proc.communicate(input=sql.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        _close_proc_pipes(proc)
        raise CopyError("database command timed out") from None
    finally:
        _close_proc_pipes(proc)
    if proc.returncode != 0:
        raise CopyError(f"database command failed (exit {proc.returncode})")
    return out.decode("utf-8", "replace")


class _SnapshotLockSession:
    """Persistent psql session holding pg_advisory_lock and an exported MVCC snapshot."""

    def __init__(
        self,
        runner: ContainerRunner,
        container: str,
        user: str,
        dbname: str,
        socket_dir: str,
        lock_wait: float = 30.0,
    ) -> None:
        self.proc = runner.spawn_psql(container, user, dbname, socket_dir, tuples_only=True, on_error_stop=True)
        self.lock_wait = lock_wait
        self.locked = False
        self.snapshot: str | None = None

    def _send(self, sql: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((sql + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _read_until(self, marker: str) -> list[str]:
        assert self.proc.stdout is not None
        lines: list[str] = []
        while True:
            raw = self.proc.stdout.readline()
            if not raw:
                raise CopyError("database lock session closed unexpectedly")
            line = raw.decode("utf-8", "replace").strip()
            if line == marker:
                return lines
            if line:
                lines.append(line)

    def acquire_and_snapshot(self) -> str:
        deadline = time.monotonic() + max(0.0, self.lock_wait)
        tag = f"__LOCK_{uuid.uuid4().hex[:8]}__"
        while True:
            self._send(f"SELECT pg_try_advisory_lock({ADVISORY_LOCK});\nSELECT '{tag}';")
            ans = self._read_until(tag)
            if ans and ans[-1] == "t":
                self.locked = True
                break
            if time.monotonic() >= deadline:
                raise CopyError("database lock is held by another intake, deletion, or copy")
            time.sleep(0.1)
        stag = f"__SNAP_{uuid.uuid4().hex[:8]}__"
        self._send(
            "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            "SELECT pg_export_snapshot();\n"
            f"SELECT '{stag}';"
        )
        snap_lines = self._read_until(stag)
        if not snap_lines or not _SNAPSHOT_RE.match(snap_lines[-1]):
            raise CopyError("could not export database snapshot")
        self.snapshot = snap_lines[-1]
        return self.snapshot

    def query_json(self, sql: str) -> Any:
        tag = f"__END_{uuid.uuid4().hex[:8]}__"
        self._send(f"{sql}\nSELECT '{tag}';")
        lines = self._read_until(tag)
        if not lines:
            return None
        return json.loads("".join(lines))

    def close(self) -> None:
        with suppress(Exception):
            if self.proc.stdin and not self.proc.stdin.closed:
                if self.snapshot:
                    self._send("COMMIT;")
                if self.locked:
                    self._send(f"SELECT pg_advisory_unlock({ADVISORY_LOCK});")
                self._send("\\q")
                self.proc.stdin.close()
        with suppress(Exception):
            self.proc.wait(timeout=5)
        if self.proc.poll() is None:
            with suppress(Exception):
                self.proc.kill()
        _close_proc_pipes(self.proc)
        self.locked = False


def _export_roles_sql(session: _SnapshotLockSession) -> str:
    """Export non-system roles and memberships WITHOUT passwords or secrets."""
    sql = """
SELECT COALESCE(json_agg(json_build_object(
  'rolname', r.rolname,
  'rolsuper', r.rolsuper,
  'rolinherit', r.rolinherit,
  'rolcreaterole', r.rolcreaterole,
  'rolcreatedb', r.rolcreatedb,
  'rolcanlogin', r.rolcanlogin,
  'rolbypassrls', r.rolbypassrls,
  'rolconnlimit', r.rolconnlimit
) ORDER BY r.rolname), '[]'::json)
FROM pg_roles r
WHERE r.rolname NOT LIKE 'pg\\_%' ESCAPE '\\';
"""
    roles = session.query_json(sql) or []
    msql = """
SELECT COALESCE(json_agg(json_build_object(
  'role', r.rolname,
  'member', m.rolname,
  'admin_option', am.admin_option
) ORDER BY r.rolname, m.rolname), '[]'::json)
FROM pg_auth_members am
JOIN pg_roles r ON r.oid = am.roleid
JOIN pg_roles m ON m.oid = am.member
WHERE r.rolname NOT LIKE 'pg\\_%' ESCAPE '\\'
  AND m.rolname NOT LIKE 'pg\\_%' ESCAPE '\\';
"""
    members = session.query_json(msql) or []

    def qi(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def ql(name: str) -> str:
        return "'" + name.replace("'", "''") + "'"

    lines: list[str] = ["-- Roles exported without passwords or secrets"]
    for r in roles:
        opts = [
            "SUPERUSER" if r["rolsuper"] else "NOSUPERUSER",
            "INHERIT" if r["rolinherit"] else "NOINHERIT",
            "CREATEROLE" if r["rolcreaterole"] else "NOCREATEROLE",
            "CREATEDB" if r["rolcreatedb"] else "NOCREATEDB",
            "LOGIN" if r["rolcanlogin"] else "NOLOGIN",
            "BYPASSRLS" if r["rolbypassrls"] else "NOBYPASSRLS",
            f"CONNECTION LIMIT {int(r['rolconnlimit'])}",
        ]
        rn = r["rolname"]
        lines.append(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {ql(rn)}) "
            f"THEN CREATE ROLE {qi(rn)} {' '.join(opts)}; END IF; END $$;"
        )
    for m in members:
        opt = " WITH ADMIN OPTION" if m["admin_option"] else ""
        lines.append(f"GRANT {qi(m['role'])} TO {qi(m['member'])}{opt};")
    return "\n".join(lines) + "\n"


def _query_db_counts(session: _SnapshotLockSession) -> dict[str, Any]:
    tables_sql = """
SELECT COALESCE(json_agg(json_build_object('schema', schemaname, 'table', tablename) ORDER BY schemaname, tablename), '[]'::json)
FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema');
"""
    tables_meta = session.query_json(tables_sql) or []

    def qi(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    table_counts: dict[str, int] = {}
    for item in tables_meta:
        sc, tb = item["schema"], item["table"]
        key = f"{sc}.{tb}"
        cnt = session.query_json(f"SELECT to_json(count(*)) FROM {qi(sc)}.{qi(tb)};")
        table_counts[key] = int(cnt or 0)
    return {
        "tables": table_counts,
        "children": table_counts.get("app.child", 0),
        "presses": table_counts.get("app.press", 0),
    }


def _query_db_counts_via_psql(
    runner: ContainerRunner, container: str, user: str, dbname: str, socket_dir: str
) -> dict[str, Any]:
    tables_raw = _psql_exec(
        runner,
        container,
        user,
        dbname,
        socket_dir,
        "SELECT schemaname || '.' || tablename FROM pg_tables "
        "WHERE schemaname NOT IN ('pg_catalog', 'information_schema') "
        "ORDER BY schemaname, tablename;",
    )
    tables = [line.strip() for line in tables_raw.splitlines() if line.strip()]

    def qi(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    table_counts: dict[str, int] = {}
    for full in tables:
        sc, tb = full.split(".", 1)
        out = _psql_exec(runner, container, user, dbname, socket_dir, f"SELECT count(*) FROM {qi(sc)}.{qi(tb)};")
        table_counts[full] = int(out.strip() or "0")
    return {
        "tables": table_counts,
        "children": table_counts.get("app.child", 0),
        "presses": table_counts.get("app.press", 0),
    }


def _validate_member_name(name: str, *, index: int = 0) -> str:
    """Validate an archive member path without ever printing the name in errors."""
    if not name or "\x00" in name or "\\" in name:
        raise CopyError(f"unsafe archive member name (entry {index})")
    if name.startswith("/"):
        raise CopyError(f"absolute path refused in archive (entry {index})")
    p = PurePosixPath(name)
    if ".." in p.parts:
        raise CopyError(f"path traversal refused in archive (entry {index})")
    norm = p.as_posix()
    if norm == ".":
        return norm
    top = p.parts[0]
    if top not in _ALLOWED_ARCHIVE_TOP:
        raise CopyError(f"unexpected top-level archive member (entry {index})")
    return norm


def _walk_data_subdir(
    root: Path,
    *,
    validate_prefix: str | None = None,
    skip_bad: dict[str, int] | None = None,
) -> list[tuple[str, Path, int]]:
    """Return sorted (relative_posix, abs_path, size) for regular files under root.

    Refuses symlinks and unsafe member names by number, never printing filenames.
    When skip_bad is provided, skips and counts uncarryable entries instead of raising.
    """
    if root.is_symlink():
        raise CopyError("data directory entry must not be a symlink (entry 0)")
    if not root.exists():
        return []
    out: list[tuple[str, Path, int]] = []
    root_res = root.resolve()
    idx = 0
    def _on_walk_err(exc: OSError) -> None:
        if skip_bad is not None:
            key = f"errno_{exc.errno}"
            skip_bad[key] = skip_bad.get(key, 0) + 1
            return
        raise CopyError(f"files_error os_error errno={exc.errno}") from None

    for dirpath, dirnames, filenames in os.walk(root_res, followlinks=False, onerror=_on_walk_err):
        dirnames.sort()
        filenames.sort()
        dp = Path(dirpath)
        keep_dirs: list[str] = []
        for dname in dirnames:
            idx += 1
            dpath = dp / dname
            if dpath.is_symlink():
                if skip_bad is not None:
                    skip_bad["symlink"] = skip_bad.get("symlink", 0) + 1
                    continue
                raise CopyError(f"symlink not permitted inside data directory (entry {idx})")
            if validate_prefix:
                rel_d = dpath.relative_to(root_res).as_posix()
                try:
                    _validate_member_name(f"{validate_prefix}/{rel_d}", index=idx)
                except CopyError:
                    if skip_bad is not None:
                        skip_bad["unsafe_name"] = skip_bad.get("unsafe_name", 0) + 1
                        continue
                    raise
            keep_dirs.append(dname)
        dirnames[:] = keep_dirs
        for fname in filenames:
            idx += 1
            fpath = dp / fname
            if fpath.is_symlink():
                if skip_bad is not None:
                    skip_bad["symlink"] = skip_bad.get("symlink", 0) + 1
                    continue
                raise CopyError(f"symlink not permitted inside data directory (entry {idx})")
            try:
                st = fpath.stat()
            except OSError as exc:
                if skip_bad is not None:
                    key = f"errno_{exc.errno}"
                    skip_bad[key] = skip_bad.get(key, 0) + 1
                    continue
                raise CopyError(f"files_error os_error errno={exc.errno}") from None
            if not fpath.is_file():
                continue
            rel = fpath.relative_to(root_res).as_posix()
            if validate_prefix:
                try:
                    _validate_member_name(f"{validate_prefix}/{rel}", index=idx)
                except CopyError:
                    if skip_bad is not None:
                        skip_bad["unsafe_name"] = skip_bad.get("unsafe_name", 0) + 1
                        continue
                    raise
            out.append((rel, fpath, int(st.st_size)))
    return out


def _compute_db_fingerprint(settings: dict[str, Any], runner: ContainerRunner) -> str:
    """Compute a deterministic DB change fingerprint without reading row texts."""
    h = hashlib.sha256()
    db_sql = """
SELECT COALESCE((
  SELECT json_agg(json_build_object(
    's', schemaname, 't', relname, 'i', n_tup_ins, 'u', n_tup_upd, 'd', n_tup_del, 'l', n_live_tup
  ) ORDER BY schemaname, relname) FROM pg_stat_user_tables
), '[]'::json)::text;
"""
    raw = _psql_exec(
        runner,
        settings["container"],
        settings["db_user"],
        settings["db_name"],
        settings["db_socket"],
        db_sql,
    )
    h.update(raw.strip().encode("utf-8"))
    for tbl, q in (
        ("app.generation", "SELECT COALESCE(max(id), 0)::text FROM app.generation;"),
        (
            "app.day_version",
            "SELECT COALESCE(json_agg(json_build_array(day::text, version) ORDER BY day), '[]'::json)::text FROM app.day_version;",
        ),
        ("raw.import", "SELECT COALESCE(count(*), 0)::text FROM raw.import;"),
    ):
        exists = _psql_exec(
            runner,
            settings["container"],
            settings["db_user"],
            settings["db_name"],
            settings["db_socket"],
            f"SELECT to_regclass('{tbl}') IS NOT NULL;",
        ).strip()
        if exists == "t":
            val = _psql_exec(
                runner,
                settings["container"],
                settings["db_user"],
                settings["db_name"],
                settings["db_socket"],
                q,
            ).strip()
            h.update(f"|{tbl}|{val}".encode("utf-8"))
    with suppress(CopyError):
        lsn = _psql_exec(
            runner,
            settings["container"],
            settings["db_user"],
            settings["db_name"],
            settings["db_socket"],
            "SELECT pg_current_wal_lsn()::text;",
        ).strip()
        h.update(b"|lsn|" + lsn.encode("utf-8"))
    return h.hexdigest()


def _compute_files_fingerprint(settings: dict[str, Any], *, skip_bad: dict[str, int] | None = None) -> str:
    """Compute a deterministic files/ + inbox/ change fingerprint without reading contents."""
    h = hashlib.sha256()
    data_dir = Path(settings["data_dir"])
    for sub in ("files", "inbox"):
        sub_root = data_dir / sub
        if not sub_root.is_symlink() and not sub_root.exists():
            continue
        for rel, fpath, size in _walk_data_subdir(sub_root, validate_prefix=sub, skip_bad=skip_bad):
            try:
                st = fpath.stat()
            except OSError as exc:
                if skip_bad is not None:
                    key = f"errno_{exc.errno}"
                    skip_bad[key] = skip_bad.get(key, 0) + 1
                    continue
                raise CopyError(f"files_error os_error errno={exc.errno}") from None
            h.update(f"|{sub}/{rel}:{size}:{st.st_mtime_ns}".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def _compute_fingerprint(settings: dict[str, Any], runner: ContainerRunner) -> str:
    """Combined DB + files fingerprint helper."""
    h = hashlib.sha256()
    h.update(_compute_db_fingerprint(settings, runner).encode("ascii"))
    h.update(b"|")
    h.update(_compute_files_fingerprint(settings).encode("ascii"))
    return h.hexdigest()


def _prepare_recipient_keyring(recipients: list[str], gnupghome: Path, now_utc: datetime) -> list[str]:
    """Validate every recipient file is an unexpired public key and import into temp GNUPGHOME."""
    if shutil.which("gpg") is None:
        raise CopyError("gpg program not found")
    os.chmod(gnupghome, 0o700)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GNUPGHOME": str(gnupghome), "LC_ALL": "C"}
    now_ts = int(now_utc.timestamp())
    fprs: list[str] = []

    for rpath_str in recipients:
        rp = Path(rpath_str)
        if not rp.is_file():
            raise CopyError(f"recipient key file missing: {rp.name}")
        show = subprocess.run(
            ["gpg", "--batch", "--no-tty", "--show-keys", "--with-colons", str(rp)],
            env=env,
            capture_output=True,
            timeout=30,
        )
        if show.returncode != 0:
            raise CopyError(f"invalid recipient key file: {rp.name}")
        lines = show.stdout.decode("utf-8", "replace").splitlines()
        if any(ln.startswith(("sec:", "ssb:")) for ln in lines):
            raise CopyError(f"recipient file contains a private key: {rp.name}")
        # Track primary and subkeys for expiration and encryption capability
        cur_type = ""
        cur_valid = ""
        cur_exp = ""
        cur_caps = ""
        has_usable_enc = False
        prim_fpr = ""
        for ln in lines:
            parts = ln.split(":")
            rec = parts[0]
            if rec in ("pub", "sub"):
                cur_type = rec
                cur_valid = parts[1] if len(parts) > 1 else ""
                cur_exp = parts[6] if len(parts) > 6 else ""
                cur_caps = parts[11] if len(parts) > 11 else ""
                if rec == "pub":
                    if cur_valid in ("e",):
                        raise CopyError(f"recipient key has expired: {rp.name}")
                    if cur_valid in ("r", "i", "d"):
                        raise CopyError(f"recipient key is not usable ({cur_valid}): {rp.name}")
                    if cur_exp.isdigit() and int(cur_exp) <= now_ts:
                        raise CopyError(f"recipient key has expired: {rp.name}")
                if cur_valid not in ("e", "r", "i", "d") and (not cur_exp.isdigit() or int(cur_exp) > now_ts):
                    if "e" in cur_caps or "E" in cur_caps:
                        has_usable_enc = True
            elif rec == "fpr" and len(parts) > 9:
                if cur_type == "pub" and not prim_fpr:
                    prim_fpr = parts[9]
        if not prim_fpr or not has_usable_enc:
            raise CopyError(f"recipient key has expired or cannot encrypt: {rp.name}")
        imp = subprocess.run(
            ["gpg", "--batch", "--no-tty", "--import", str(rp)],
            env=env,
            capture_output=True,
            timeout=30,
        )
        if imp.returncode != 0:
            raise CopyError(f"failed to import recipient key: {rp.name}")
        if prim_fpr not in fprs:
            fprs.append(prim_fpr)

    if not fprs:
        raise CopyError("no usable recipient public keys")
    return fprs


def _make_ephemeral_gnupghome(work_dir: Path) -> Path:
    """Create a 0700 temp GNUPGHOME short enough for Unix agent sockets."""
    if len(str(work_dir)) <= 50:
        home = Path(tempfile.mkdtemp(prefix=".gpg-", dir=str(work_dir)))
    else:
        home = Path(tempfile.mkdtemp(prefix="sg-", dir="/tmp"))
    os.chmod(home, 0o700)
    return home


def _close_proc_pipes(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    for attr in ("stdin", "stdout", "stderr"):
        pipe = getattr(proc, attr, None)
        if pipe is not None:
            with suppress(Exception):
                pipe.close()


def _spawn_gpg_encrypt(gnupghome: Path, fingerprints: list[str]) -> subprocess.Popen[bytes]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GNUPGHOME": str(gnupghome), "LC_ALL": "C"}
    argv = [
        "gpg",
        "--batch",
        "--no-tty",
        "--no-auto-key-locate",
        "--no-auto-key-retrieve",
        "--trust-model",
        "always",
        "--compress-algo",
        "none",
        "--encrypt",
    ]
    for fpr in fingerprints:
        argv.extend(["-r", fpr])
    return subprocess.Popen(
        argv,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _stream_chunked_tar(
    tf: tarfile.TarFile,
    prefix: str,
    src_stream: BinaryIO,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read src_stream in fixed chunks into tar members under `<prefix>.parts/`."""
    entries: list[dict[str, Any]] = []
    whole_hash = hashlib.sha256()
    total = 0
    idx = 0
    while True:
        chunk = src_stream.read(CHUNK_SIZE)
        if not chunk:
            break
        whole_hash.update(chunk)
        ch_sha = hashlib.sha256(chunk).hexdigest()
        name = f"{prefix}.parts/{idx:08d}"
        ti = tarfile.TarInfo(name)
        ti.size = len(chunk)
        ti.mode = 0o600
        tf.addfile(ti, io.BytesIO(chunk))
        entries.append({"name": name, "size": len(chunk), "sha256": ch_sha})
        total += len(chunk)
        idx += 1
    meta = {"parts": idx, "size": total, "sha256": whole_hash.hexdigest()}
    return entries, meta


def _stream_file_to_tar(
    tf: tarfile.TarFile,
    arc_name: str,
    path: Path,
    expected_size: int,
    *,
    skip_bad: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    h = hashlib.sha256()
    written = 0
    safe_name = _encode_member_rel(arc_name)

    class _HashingReader:
        def read(self, n: int = -1) -> bytes:
            nonlocal written
            data = fp.read(n)
            if data:
                h.update(data)
                written += len(data)
            return data

    try:
        fp = path.open("rb")
    except OSError as exc:
        if skip_bad is not None:
            key = f"errno_{exc.errno}"
            skip_bad[key] = skip_bad.get(key, 0) + 1
            return None
        raise CopyError(f"files_error os_error errno={exc.errno}") from None
    ti = tarfile.TarInfo(safe_name)
    ti.size = expected_size
    ti.mode = 0o600
    with fp:
        tf.addfile(ti, _HashingReader())
    if written != expected_size:
        raise CopyError("file changed size while copying")
    return {"name": safe_name, "size": expected_size, "sha256": h.hexdigest()}


def _set_aside_state(store: CopyStore, raw: str | None = None) -> str | None:
    backup = f"{STATE_FILENAME}.bad-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    try:
        if isinstance(store, LocalCopyStore):
            os.replace(store.root / STATE_FILENAME, store.root / backup)
            return backup
        if isinstance(store, RcloneCopyStore):
            res = store._run(["moveto", store._join(STATE_FILENAME), store._join(backup)])
            return backup if res.returncode == 0 else None
        if raw is not None:
            store.write_text_atomic(backup, raw)
            return backup
    except (CopyError, OSError):
        return None
    return None


def _state_from_archives(store: CopyStore) -> dict[str, Any]:
    last_seq = 0
    last_db_at: datetime | None = None
    last_files_at: datetime | None = None
    with suppress(CopyError):
        for name in store.list_files():
            info = _parse_archive_info(name)
            if info is None:
                continue
            dt, seq, kind = info
            last_seq = max(last_seq, seq)
            if kind in ("db", "both") and (last_db_at is None or dt > last_db_at):
                last_db_at = dt
            if kind == "files" and (last_files_at is None or dt > last_files_at):
                last_files_at = dt
    recovered: dict[str, Any] = {}
    if last_seq:
        recovered["last_seq"] = last_seq
    if last_db_at is not None:
        iso = _format_utc(last_db_at)
        recovered["last_at"] = iso
        recovered["last_db_at"] = iso
    if last_files_at is not None:
        recovered["last_files_at"] = _format_utc(last_files_at)
    return recovered


def _read_state(store: CopyStore, *, repair: bool = False) -> dict[str, Any]:
    def _repair(raw: str | None = None) -> dict[str, Any]:
        if repair:
            backup = _set_aside_state(store, raw=raw)
            if backup is not None:
                print(f"state_unreadable: moved aside to {backup}", file=sys.stderr)
                recovered = _state_from_archives(store)
                with suppress(CopyError):
                    _write_state(store, recovered)
                return recovered
        raise CopyError("state_unreadable") from None

    try:
        raw = store.read_text(STATE_FILENAME)
    except _BadEncodingError:
        return _repair()
    except CopyError:
        raise CopyError("state_unreadable") from None
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return _repair(raw)
    if not isinstance(obj, dict):
        return _repair(raw)
    return obj


def _write_state(store: CopyStore, state: dict[str, Any]) -> None:
    store.write_text_atomic(
        STATE_FILENAME,
        json.dumps(state, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n",
    )


def _update_state(
    store: CopyStore,
    updates: dict[str, Any],
    *,
    proved: tuple[str, str, str] | None = None,
    archive_meta: tuple[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    st = _read_state(store, repair=True)
    st.update(updates)
    if proved is not None:
        name, at_iso, sha = proved
        pm = dict(st.get("proved_at") or {})
        pm[name] = {"at": at_iso, "sha256": sha}
        st["proved_at"] = pm
    if archive_meta is not None:
        name, meta = archive_meta
        am = dict(st.get("archive_meta") or {})
        am[name] = meta
        st["archive_meta"] = am
    _write_state(store, st)
    return st


def _next_seq(store: CopyStore) -> int:
    state = _read_state(store, repair=True)
    seq = int(state.get("last_seq", 0))
    with suppress(CopyError):
        for name in store.list_files():
            parsed = _parse_archive_time_seq(name)
            if parsed is not None:
                seq = max(seq, parsed[1])
    return seq + 1


def _cleanup_work_tmp(work_dir: Path) -> None:
    if not work_dir.is_dir():
        return
    with suppress(OSError):
        for p in work_dir.iterdir():
            if p.name.startswith(".tmp.") or p.name.startswith(".gpg-") or p.name.startswith(".restore-"):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    with suppress(OSError):
                        p.unlink()


def _query_expected_file_shas(session: _SnapshotLockSession) -> list[str]:
    exists = session.query_json("SELECT to_json(to_regclass('raw.file') IS NOT NULL);")
    if not exists:
        return []
    rows = session.query_json(
        "SELECT COALESCE(json_agg(DISTINCT sha256 ORDER BY sha256), '[]'::json) FROM raw.file;"
    )
    if not isinstance(rows, list):
        return []
    return [str(x) for x in rows if isinstance(x, str) and x]


def _query_expected_file_shas_via_psql(
    runner: ContainerRunner, container: str, user: str, dbname: str, socket_dir: str
) -> list[str]:
    exists = _psql_exec(
        runner, container, user, dbname, socket_dir, "SELECT to_regclass('raw.file') IS NOT NULL;"
    ).strip()
    if exists != "t":
        return []
    raw = _psql_exec(
        runner, container, user, dbname, socket_dir, "SELECT DISTINCT sha256 FROM raw.file ORDER BY sha256;"
    )
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


def _query_db_generation(session: _SnapshotLockSession) -> str:
    has_mark = session.query_json("SELECT to_json(to_regclass('studio_meta.trial_mark') IS NOT NULL);")
    if has_mark:
        cnt = session.query_json("SELECT to_json(count(*)) FROM studio_meta.trial_mark;")
        if int(cnt or 0) > 0:
            return "trial"
    return "real"


def _make_single_archive(
    settings: dict[str, Any],
    *,
    kind: str,
    now_u: datetime,
    r: ContainerRunner,
    s: CopyStore,
    lock_wait: float = 30.0,
    skip_bad: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Create, encrypt, upload, and verify one archive ('db' or 'files')."""
    if kind not in ("db", "files"):
        raise CopyError(f"unknown archive kind: {kind}")

    work_dir = Path(settings["work_dir"])
    try:
        work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_free_space(work_dir)
        _cleanup_work_tmp(work_dir)
        s.clean_temp()

        # Check copy place is reachable before doing heavy work
        s.list_files()

        # Validate recipient public keys before acquiring lock or dumping
        gpg_tmp = _make_ephemeral_gnupghome(work_dir)
    except CopyError:
        raise
    except OSError as exc:
        raise CopyError(f"copy failed: os_error errno={exc.errno}") from None
    tmp_cipher = work_dir / f".tmp.{os.getpid()}.{secrets.token_hex(8)}.gpg"
    lock_sess: _SnapshotLockSession | None = None
    dump_proc: subprocess.Popen[bytes] | None = None
    comp_proc: subprocess.Popen[bytes] | None = None
    gpg_proc: subprocess.Popen[bytes] | None = None
    writer_err: list[BaseException] = []
    cipher_hash = hashlib.sha256()
    cipher_size = 0

    try:
        fingerprints = _prepare_recipient_keyring(settings["recipients"], gpg_tmp, now_u)

        files_list: list[tuple[str, Path, int]] = []
        inbox_list: list[tuple[str, Path, int]] = []
        counts: dict[str, Any] = {}
        roles_sql = ""
        snapshot = ""
        expected_files: list[str] = []
        db_generation: str | None = None
        fp_before = ""
        total_input_bytes = 0

        if kind == "db":
            # Take DB fingerprint BEFORE acquiring lock and exporting snapshot so any
            # press arriving during the dump forces a fresh copy on the next turn.
            fp_before = _compute_db_fingerprint(settings, r)
            lock_sess = _SnapshotLockSession(
                r,
                settings["container"],
                settings["db_user"],
                settings["db_name"],
                settings["db_socket"],
                lock_wait=lock_wait,
            )
            snapshot = lock_sess.acquire_and_snapshot()
            roles_sql = _export_roles_sql(lock_sess)
            counts = _query_db_counts(lock_sess)
            db_generation = _query_db_generation(lock_sess)
            expected_files = _query_expected_file_shas(lock_sess)
            db_bytes_raw = lock_sess.query_json("SELECT pg_database_size(current_database())::bigint;")
            total_input_bytes = max(0, int(db_bytes_raw or 0))
        else:
            # Take files fingerprint and validate every member name BEFORE archiving.
            # Refuses bad names (e.g. backslash, traversal, symlink) by number only.
            data_dir = Path(settings["data_dir"])
            files_list = _walk_data_subdir(data_dir / "files", validate_prefix="files", skip_bad=skip_bad)
            inbox_list = _walk_data_subdir(data_dir / "inbox", validate_prefix="inbox", skip_bad=skip_bad)
            fp_before = _compute_files_fingerprint(settings, skip_bad={} if skip_bad is not None else None)
            counts = {
                "files": len(files_list),
                "file_bytes": sum(sz for _, _, sz in files_list),
                "inbox_files": len(inbox_list),
                "inbox_bytes": sum(sz for _, _, sz in inbox_list),
            }
            total_input_bytes = counts["file_bytes"] + counts["inbox_bytes"]

        # Refuse BEFORE writing archive unless 2 * input_size + 2 GB are free.
        _check_free_space(work_dir, min_free_bytes=2 * total_input_bytes + MIN_FREE_BYTES)

        tmo = _effective_timeout(settings, kind=kind, size_bytes=total_input_bytes)
        seq = _next_seq(s)
        use_zstd = shutil.which("zstd") is not None
        ext = "zst" if use_zstd else "gz"
        archive_name = f"{now_u:%Y%m%dT%H%M%SZ}-{seq:06d}-{kind}.tar.{ext}.gpg"

        gpg_proc = _spawn_gpg_encrypt(gpg_tmp, fingerprints)
        assert gpg_proc.stdout is not None and gpg_proc.stdin is not None

        def _write_cipher() -> None:
            nonlocal cipher_size
            try:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(tmp_cipher, flags, 0o600)
                with os.fdopen(fd, "wb") as wf:
                    assert gpg_proc is not None and gpg_proc.stdout is not None
                    for buf in iter(lambda: gpg_proc.stdout.read(CHUNK_SIZE), b""):
                        cipher_hash.update(buf)
                        wf.write(buf)
                        cipher_size += len(buf)
                    wf.flush()
                    os.fsync(wf.fileno())
            except BaseException as exc:
                writer_err.append(exc)

        writer_t = threading.Thread(target=_write_cipher, daemon=True)
        writer_t.start()

        gz_obj: gzip.GzipFile | None = None
        if use_zstd:
            comp_proc = subprocess.Popen(
                ["zstd", "-q", "-1", "-T1", "-c"],
                stdin=subprocess.PIPE,
                stdout=gpg_proc.stdin,
                stderr=subprocess.PIPE,
            )
            assert comp_proc.stdin is not None
            tar_sink: BinaryIO = comp_proc.stdin
        else:
            gz_obj = gzip.GzipFile(fileobj=gpg_proc.stdin, mode="wb", compresslevel=3)
            tar_sink = gz_obj  # type: ignore[assignment]

        entries: list[dict[str, Any]] = []
        parts_meta: dict[str, Any] = {}

        with tarfile.open(fileobj=tar_sink, mode="w|") as tf:
            if kind == "db":
                dump_proc = r.spawn_pg_dump(
                    settings["container"],
                    settings["db_user"],
                    settings["db_name"],
                    settings["db_socket"],
                    snapshot=snapshot,
                )
                assert dump_proc.stdout is not None
                d_entries, d_meta = _stream_chunked_tar(tf, "db.dump", dump_proc.stdout)
                entries.extend(d_entries)
                parts_meta["db.dump"] = d_meta

                r_entries, r_meta = _stream_chunked_tar(tf, "roles.sql", io.BytesIO(roles_sql.encode("utf-8")))
                entries.extend(r_entries)
                parts_meta["roles.sql"] = r_meta
            else:
                written_files = 0
                written_file_bytes = 0
                written_inbox = 0
                written_inbox_bytes = 0
                for rel, fpath, fsize in files_list:
                    ent = _stream_file_to_tar(tf, f"files/{rel}", fpath, fsize)
                    if ent is not None:
                        entries.append(ent)
                        written_files += 1
                        written_file_bytes += ent["size"]
                for rel, fpath, fsize in inbox_list:
                    ent = _stream_file_to_tar(tf, f"inbox/{rel}", fpath, fsize)
                    if ent is not None:
                        entries.append(ent)
                        written_inbox += 1
                        written_inbox_bytes += ent["size"]
                counts = {
                    "files": written_files,
                    "file_bytes": written_file_bytes,
                    "inbox_files": written_inbox,
                    "inbox_bytes": written_inbox_bytes,
                }

            manifest: dict[str, Any] = {
                "version": 2,
                "kind": kind,
                "created_at": _format_utc(now_u),
                "seq": seq,
                "compression": "zstd" if use_zstd else "gzip",
                "parts": parts_meta,
                "entries": entries,
                "counts": counts,
            }
            if kind == "db":
                manifest["expected_files"] = expected_files
                manifest["generation"] = db_generation or "real"
            m_bytes = json.dumps(manifest, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")
            mi = tarfile.TarInfo("manifest.json")
            mi.size = len(m_bytes)
            mi.mode = 0o600
            tf.addfile(mi, io.BytesIO(m_bytes))

        if gz_obj is not None:
            gz_obj.close()
        if comp_proc is not None and comp_proc.stdin is not None:
            comp_proc.stdin.close()
        if comp_proc is not None:
            c_rc = comp_proc.wait(timeout=tmo)
            if c_rc != 0:
                raise CopyError("compression failed")
        gpg_proc.stdin.close()
        g_rc = gpg_proc.wait(timeout=tmo)
        writer_t.join(timeout=tmo)
        if dump_proc is not None:
            d_rc = dump_proc.wait(timeout=tmo)
        else:
            d_rc = 0

        if writer_err:
            raise CopyError(f"failed to write encrypted archive: {_one_line(str(writer_err[0]))}")
        if d_rc != 0:
            raise CopyError(f"pg_dump failed (exit {d_rc})")
        if g_rc != 0:
            raise CopyError("encryption failed")

        # Release DB lock before remote upload
        if lock_sess is not None:
            lock_sess.close()
            lock_sess = None

        cipher_sha = cipher_hash.hexdigest()
        upload_tmo = max(tmo, _effective_timeout(settings, kind=kind, size_bytes=cipher_size))
        prev_store_tmo = getattr(s, "timeout_seconds", None)
        if prev_store_tmo is not None:
            s.timeout_seconds = max(int(prev_store_tmo), upload_tmo)
        try:
            s.put_and_verify(tmp_cipher, archive_name, cipher_sha, cipher_size)
        finally:
            if prev_store_tmo is not None:
                s.timeout_seconds = prev_store_tmo

        now_iso = _format_utc(now_u)
        updates: dict[str, Any] = {"last_seq": seq}
        if kind == "db":
            updates.update(
                {
                    "last_at": now_iso,
                    "last_db_at": now_iso,
                    "fingerprint": fp_before,
                    "db_fingerprint": fp_before,
                }
            )
        else:
            files_archive_shas = sorted({
                parts[2]
                for ent in entries
                if len(parts := ent["name"].split("/")) == 3
                and parts[0] == "files"
                and _HEX64_RE.fullmatch(parts[2])
                and parts[1] == parts[2][:2]
                and ent.get("sha256") == parts[2]
            })
            updates.update(
                {
                    "last_files_at": now_iso,
                    "files_fingerprint": fp_before,
                    "files_archive_shas": files_archive_shas,
                }
            )
        meta_entry: tuple[str, dict[str, Any]] | None = None
        if kind == "db":
            meta_entry = (
                archive_name,
                {
                    "generation": db_generation or "real",
                    "children": int(counts.get("children", 0)),
                    "at": now_iso,
                },
            )
        _update_state(s, updates, proved=(archive_name, now_iso, cipher_sha), archive_meta=meta_entry)
        res_out: dict[str, Any] = {
            "ok": True,
            "kind": kind,
            "archive": archive_name,
            "sha256": cipher_sha,
            "size": cipher_size,
            "verified": True,
            "counts": counts,
        }
        if kind == "db":
            res_out["generation"] = db_generation or "real"
        return res_out
    except CopyError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except OSError as exc:
        raise CopyError(f"copy failed: os_error errno={exc.errno}") from None
    except UnicodeError:
        raise CopyError("copy failed: bad_encoding") from None
    except Exception as exc:
        raise CopyError(f"copy failed: {_one_line(str(exc))}") from None
    finally:
        for p in (dump_proc, comp_proc, gpg_proc):
            if p is not None and p.poll() is None:
                with suppress(Exception):
                    p.kill()
            _close_proc_pipes(p)
        if lock_sess is not None:
            lock_sess.close()
        with suppress(OSError):
            if tmp_cipher.exists():
                tmp_cipher.unlink()
        shutil.rmtree(gpg_tmp, ignore_errors=True)


def make_copy(
    settings: dict[str, Any],
    *,
    kind: str = "both",
    now: datetime | None = None,
    runner: ContainerRunner | None = None,
    store: CopyStore | None = None,
    lock_wait: float = 30.0,
) -> dict[str, Any]:
    """Create, encrypt, upload, and verify archive(s) with zero plaintext on disk.

    kind='db' makes a database archive, kind='files' makes a files/inbox archive,
    and kind='both' makes both in sequence.
    """
    now_u = _now_utc(now)
    r = runner or DockerContainer()
    s = store or make_store(settings)
    try:
        with _work_dir_lock(Path(settings["work_dir"])):
            if kind in ("db", "files"):
                return _make_single_archive(settings, kind=kind, now_u=now_u, r=r, s=s, lock_wait=lock_wait)
            if kind != "both":
                raise CopyError(f"unknown archive kind: {kind}")

            db_res = _make_single_archive(settings, kind="db", now_u=now_u, r=r, s=s, lock_wait=lock_wait)
            files_res = _make_single_archive(settings, kind="files", now_u=now_u, r=r, s=s, lock_wait=lock_wait)
    except CopyError:
        raise
    except OSError as exc:
        raise CopyError(f"copy failed: os_error errno={exc.errno}") from None
    combined_counts = dict(db_res["counts"])
    combined_counts.update(files_res["counts"])
    return {
        "ok": True,
        "kind": "both",
        "archive": db_res["archive"],
        "files_archive": files_res["archive"],
        "sha256": db_res["sha256"],
        "size": db_res["size"],
        "verified": True,
        "counts": combined_counts,
        "db": db_res,
        "files": files_res,
    }


def run_due(
    settings: dict[str, Any],
    *,
    now: datetime | None = None,
    runner: ContainerRunner | None = None,
    store: CopyStore | None = None,
) -> dict[str, Any]:
    try:
        return _run_due_inner(settings, now=now, runner=runner, store=store)
    except CopyError:
        raise
    except OSError as exc:
        raise CopyError(f"copy failed: os_error errno={exc.errno}") from None


def _run_due_inner(
    settings: dict[str, Any],
    *,
    now: datetime | None = None,
    runner: ContainerRunner | None = None,
    store: CopyStore | None = None,
) -> dict[str, Any]:
    """Run scheduled copies:
    - syncs host must-not-undo list beside the copies on every turn
    - database archive every 10 min (busy window) / 1 h (outside) when changed, or daily
    - files/inbox archive only when changed, at most once a day
    - tidy at most once a day
    """
    now_u = _now_utc(now)
    r = runner or DockerContainer()
    s = store or make_store(settings)
    with _work_dir_lock(Path(settings["work_dir"])):
        undo_sync: dict[str, Any] | None = None
        undo_err: Exception | None = None
        undo_missing = False
        host_mnu = settings.get("must_not_undo_path")
        if host_mnu:
            if Path(host_mnu).exists():
                from studio.undo_list import MustNotUndoError, sync_to_copy_place

                try:
                    undo_sync = sync_to_copy_place(host_mnu, s, best_effort=True, timeout_seconds=settings["timeout_seconds"])
                except MustNotUndoError as exc:
                    undo_err = exc
            else:
                undo_missing = True
                undo_sync = {
                    "ok": False,
                    "synced": False,
                    "pending_count": 0,
                    "pending_kinds": [],
                    "pushed_count": 0,
                    "state": "must_not_undo_missing",
                    "error": f"must_not_undo_missing: {host_mnu}",
                }

        state = _read_state(s, repair=True)

        def _parse_opt(key: str) -> datetime | None:
            val = state.get(key)
            if not val:
                return None
            with suppress(ValueError):
                return _parse_ts(val)
            return None

        last_db_at = _parse_opt("last_db_at") or _parse_opt("last_at")
        last_files_at = _parse_opt("last_files_at")
        last_tidy_at = _parse_opt("last_tidy_at")

        # Database archive ALWAYS runs first.
        cur_db_fp = _compute_db_fingerprint(settings, r)
        prev_db_fp = state.get("db_fingerprint") if "db_fingerprint" in state else state.get("fingerprint")
        db_changed = (prev_db_fp != cur_db_fp)
        db_due, db_reason = is_due(now_u, last_db_at, db_changed)

        made_db: dict[str, Any] | None = None
        made_files: dict[str, Any] | None = None
        make_err: CopyError | None = None
        if db_due:
            try:
                made_db = _make_single_archive(settings, kind="db", now_u=now_u, r=r, s=s)
            except CopyError as exc:
                make_err = exc

        # Files archive runs second; errors/odd names never block the DB copy.
        files_due = False
        files_err: CopyError | None = None
        fp_skip: dict[str, int] = {}
        arc_skip: dict[str, int] = {}
        try:
            cur_files_fp = _compute_files_fingerprint(settings, skip_bad=fp_skip)
            fp_os_errors = {k: v for k, v in fp_skip.items() if k.startswith("errno_")}
            if not fp_os_errors:
                files_changed = (state.get("files_fingerprint") != cur_files_fp)
                files_elapsed = (now_u - last_files_at).total_seconds() if last_files_at is not None else None
                missing_db_file = False
                if files_changed and files_elapsed is not None and files_elapsed < DAILY_SECONDS:
                    db_expected = _query_expected_file_shas_via_psql(
                        r, settings["container"], settings["db_user"], settings["db_name"], settings["db_socket"]
                    )
                    if db_expected:
                        recorded = state.get("files_archive_shas")
                        if not isinstance(recorded, list):
                            missing_db_file = True
                        else:
                            archived_set = set(recorded)
                            missing_db_file = any(sha not in archived_set for sha in db_expected)
                files_due = files_changed and (
                    files_elapsed is None or files_elapsed >= DAILY_SECONDS or missing_db_file
                )
                if files_due:
                    made_files = _make_single_archive(settings, kind="files", now_u=now_u, r=r, s=s, skip_bad=arc_skip)
        except CopyError as exc:
            files_err = exc
        except OSError as exc:
            files_err = CopyError(f"files_error: os_error errno={exc.errno}")
        except UnicodeError:
            files_err = CopyError("files_error: bad_encoding")

        skipped = arc_skip or fp_skip
        if make_err is None and files_err is not None:
            make_err = files_err

        tidy_res: dict[str, Any] | None = None
        tidy_elapsed = (now_u - last_tidy_at).total_seconds() if last_tidy_at is not None else None
        if tidy_elapsed is None or tidy_elapsed >= DAILY_SECONDS:
            try:
                tidy_res = tidy_copies(settings, now=now_u, store=s)
                if tidy_res.get("ok"):
                    _update_state(s, {"last_tidy_at": _format_utc(now_u)})
            except CopyError:
                if make_err is None:
                    raise

        if make_err is not None:
            raise make_err
        if undo_err is not None:
            raise undo_err

    undo_sync_failed = undo_sync is not None and not undo_sync.get("ok")
    tidy_failed = tidy_res is not None and not tidy_res.get("ok", True)
    files_os_errors = {k: v for k, v in skipped.items() if k.startswith("errno_")}
    files_walk_failed = bool(files_os_errors)
    made = bool(made_db or made_files)
    out: dict[str, Any] = {
        "ok": not undo_missing and not undo_sync_failed and not tidy_failed and not files_walk_failed,
        "made": made,
        "reason": db_reason if db_due else ("files_changed_daily" if files_due else db_reason),
    }
    if undo_missing:
        out["must_not_undo_missing"] = True
        out["error"] = f"must_not_undo_missing: {host_mnu}"
    elif undo_sync_failed:
        out["error"] = str(undo_sync.get("error") or undo_sync.get("state") or "undo_sync_failed")
    elif files_walk_failed:
        out["error"] = "files_error: os_error " + ",".join(sorted(files_os_errors))
    elif tidy_failed:
        out["error"] = str(tidy_res.get("message") or tidy_res.get("reason") or "tidy_failed")
    if skipped:
        out["files_skipped"] = dict(sorted(skipped.items()))
    if made_db is not None:
        out["archive"] = made_db["archive"]
        out["sha256"] = made_db["sha256"]
        out["size"] = made_db["size"]
        out["db"] = made_db
    if made_files is not None:
        out["files_archive"] = made_files["archive"]
        out["files"] = made_files
    if tidy_res is not None:
        out["tidy"] = tidy_res
    if undo_sync is not None:
        out["undo_sync"] = undo_sync
    return out


def _inspect_archives(
    store: CopyStore,
    *,
    now_utc: datetime | None = None,
    use_cache: bool = False,
    state: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, dict[str, str]]]:
    """Return (items_newest_first, read_errors, updated_proved_map).

    Separates read errors ('cannot read now') from genuine SHA-256 mismatch ('broken').
    When use_cache=True, archives proved within PROOF_CACHE_SECONDS (7 days) are not
    re-downloaded.
    """
    items: list[dict[str, Any]] = []
    read_errors: list[str] = []
    proved_map: dict[str, dict[str, str]] = {}
    if state and isinstance(state.get("proved_at"), dict):
        for k, v in state["proved_at"].items():
            if isinstance(v, dict) and isinstance(v.get("at"), str) and isinstance(v.get("sha256"), str):
                proved_map[k] = {"at": v["at"], "sha256": v["sha256"]}

    for name in store.list_files():
        info = _parse_archive_info(name)
        if info is None:
            continue
        dt, seq, kind = info
        try:
            expected = store.read_sha256_sidecar(name)
        except CopyError:
            read_errors.append(name)
            items.append({"name": name, "at": dt, "seq": seq, "kind": kind, "whole": False, "read_error": True})
            continue
        if not expected:
            items.append({"name": name, "at": dt, "seq": seq, "kind": kind, "whole": False, "read_error": False})
            continue

        # Reuse 7-day proof cache to avoid re-downloading large archives on every tidy.
        if use_cache and now_utc is not None and name in proved_map:
            cached = proved_map[name]
            with suppress(ValueError):
                proved_dt = _parse_ts(cached["at"])
                age_s = (now_utc - proved_dt).total_seconds()
                if 0 <= age_s < PROOF_CACHE_SECONDS and cached["sha256"] == expected:
                    items.append({"name": name, "at": dt, "seq": seq, "kind": kind, "whole": True, "read_error": False})
                    continue

        try:
            actual = store.compute_sha256(name)
        except CopyError:
            read_errors.append(name)
            items.append({"name": name, "at": dt, "seq": seq, "kind": kind, "whole": False, "read_error": True})
            continue
        whole = (actual == expected)
        if whole and now_utc is not None:
            proved_map[name] = {"at": _format_utc(now_utc), "sha256": actual}
        items.append({"name": name, "at": dt, "seq": seq, "kind": kind, "whole": whole, "read_error": False})

    items.sort(key=lambda x: (x["at"], x["seq"]), reverse=True)
    return items, read_errors, proved_map


def check_copies(
    settings: dict[str, Any],
    *,
    now: datetime | None = None,
    store: CopyStore | None = None,
    newest_only: bool = False,
) -> dict[str, Any]:
    """Report count, age of newest, and whether the newest DB archive is whole."""
    now_u = _now_utc(now)
    s = store or make_store(settings)
    state = _read_state(s)
    archive_meta = state.get("archive_meta") if isinstance(state.get("archive_meta"), dict) else {}
    if newest_only:
        listed: list[dict[str, Any]] = []
        for name in s.list_files():
            info = _parse_archive_info(name)
            if info is not None:
                listed.append({"name": name, "at": info[0], "seq": info[1], "kind": info[2]})
        listed.sort(key=lambda x: (x["at"], x["seq"]), reverse=True)
        db_listed = [x for x in listed if x["kind"] in ("db", "both")]
        file_listed = [x for x in listed if x["kind"] == "files"]
        if not db_listed:
            return {
                "ok": False,
                "count": len(listed),
                "proved_count": 0,
                "newest": None,
                "newest_age_seconds": None,
                "newest_whole": False,
                "newest_whole_archive": None,
                "newest_whole_at": None,
                "newest_whole_generation": None,
                "newest_whole_children": None,
                "damaged": [],
                "read_errors": [],
            }
        top = db_listed[0]
        read_errors: list[str] = []
        whole = False
        try:
            expected = s.read_sha256_sidecar(top["name"])
            if expected:
                actual = s.compute_sha256(top["name"])
                whole = (actual == expected)
        except CopyError:
            read_errors.append(top["name"])
        age = max(0.0, (now_u - top["at"]).total_seconds())
        nw_meta = archive_meta.get(top["name"]) if whole and isinstance(archive_meta.get(top["name"]), dict) else {}
        out_one: dict[str, Any] = {
            "ok": whole and not read_errors,
            "count": len(listed),
            "proved_count": 1 if whole else 0,
            "newest": top["name"],
            "newest_age_seconds": round(age, 1),
            "newest_whole": whole,
            "newest_whole_archive": top["name"] if whole else None,
            "newest_whole_at": _format_utc(top["at"]) if whole else None,
            "newest_whole_generation": nw_meta.get("generation") if nw_meta else None,
            "newest_whole_children": nw_meta.get("children") if nw_meta else None,
            "damaged": [] if (whole or read_errors) else [top["name"]],
            "read_errors": read_errors,
        }
        if file_listed:
            out_one["newest_files"] = file_listed[0]["name"]
        return out_one
    items, read_errors, _ = _inspect_archives(s, now_utc=now_u, use_cache=False)
    db_items = [x for x in items if x["kind"] in ("db", "both")]
    file_items = [x for x in items if x["kind"] == "files"]
    if not db_items:
        return {
            "ok": False,
            "count": len(items),
            "proved_count": sum(1 for x in items if x["whole"]),
            "newest": None,
            "newest_age_seconds": None,
            "newest_whole": False,
            "newest_whole_archive": None,
            "newest_whole_at": None,
            "newest_whole_generation": None,
            "newest_whole_children": None,
            "damaged": [x["name"] for x in items if not x["whole"] and not x["read_error"]],
            "read_errors": read_errors,
        }
    newest = db_items[0]
    age = max(0.0, (now_u - newest["at"]).total_seconds())
    damaged = [x["name"] for x in items if not x["whole"] and not x["read_error"]]
    proved = sum(1 for x in items if x["whole"])
    newest_whole_item = next((x for x in db_items if x["whole"]), None)
    nw_meta = (
        archive_meta.get(newest_whole_item["name"])
        if newest_whole_item is not None and isinstance(archive_meta.get(newest_whole_item["name"]), dict)
        else {}
    )
    out: dict[str, Any] = {
        "ok": newest["whole"] and not read_errors,
        "count": len(items),
        "proved_count": proved,
        "newest": newest["name"],
        "newest_age_seconds": round(age, 1),
        "newest_whole": newest["whole"],
        "newest_whole_archive": newest_whole_item["name"] if newest_whole_item is not None else None,
        "newest_whole_at": _format_utc(newest_whole_item["at"]) if newest_whole_item is not None else None,
        "newest_whole_generation": nw_meta.get("generation") if nw_meta else None,
        "newest_whole_children": nw_meta.get("children") if nw_meta else None,
        "damaged": damaged,
        "read_errors": read_errors,
    }
    if file_items:
        out["newest_files"] = file_items[0]["name"]
        out["newest_files_whole"] = file_items[0]["whole"]
    return out


def tidy_copies(
    settings: dict[str, Any],
    *,
    now: datetime | None = None,
    store: CopyStore | None = None,
) -> dict[str, Any]:
    with _work_dir_lock(Path(settings["work_dir"])):
        return _tidy_copies_unlocked(settings, now=now, store=store)


def _tidy_copies_unlocked(
    settings: dict[str, Any],
    *,
    now: datetime | None = None,
    store: CopyStore | None = None,
) -> dict[str, Any]:
    """Thin and prune self-named archives safely:
    - on ANY read error, removes NOTHING and says so
    - when fewer than 7 proved archives exist for a kind, removes NONE of that kind
    - after 2 days, keeps one database copy per KST day
    - after 35 days, deletes unkept archives (always preserving the newest 7 proved)
    - archives proved once are not re-downloaded within a week
    """
    now_u = _now_utc(now)
    thin_cutoff = now_u - timedelta(days=THIN_AFTER_DAYS)
    age_cutoff = now_u - timedelta(days=MAX_AGE_DAYS)
    s = store or make_store(settings)
    state = _read_state(s)
    items, read_errors, proved_map = _inspect_archives(s, now_utc=now_u, use_cache=True, state=state)

    if proved_map != (state.get("proved_at") or {}):
        with suppress(CopyError):
            _update_state(s, {"proved_at": proved_map})

    if read_errors:
        return {
            "ok": False,
            "removed": 0,
            "kept": len(items),
            "protected_readable": sum(1 for x in items if x["whole"]),
            "reason": "read_error",
            "read_errors": len(read_errors),
            "message": "cannot read archive(s) now; nothing removed",
        }

    db_items = [x for x in items if x["kind"] in ("db", "both")]
    file_items = [x for x in items if x["kind"] == "files"]

    keep_names: set[str] = set()
    removed: list[str] = []
    skipped_few_proved = False

    # DB (and legacy combined) archives
    proved_dbs = [x for x in db_items if x["whole"]]
    if len(proved_dbs) < KEEP_MIN_READABLE:
        keep_names.update(x["name"] for x in db_items)
        if db_items:
            skipped_few_proved = True
    else:
        for x in proved_dbs[:KEEP_MIN_READABLE]:
            keep_names.add(x["name"])
        seen_days: set[Any] = set()
        fallback_partial: dict[Any, str] = {}
        for x in db_items:
            if x["name"] in keep_names:
                if x["at"] < thin_cutoff:
                    seen_days.add(x["at"].astimezone(KST).date())
                continue
            if x["at"] < age_cutoff:
                continue
            if x["at"] < thin_cutoff:
                day_key = x["at"].astimezone(KST).date()
                if x["whole"] and day_key not in seen_days:
                    seen_days.add(day_key)
                    keep_names.add(x["name"])
                elif not x["whole"] and day_key not in seen_days and day_key not in fallback_partial:
                    fallback_partial[day_key] = x["name"]
            else:
                keep_names.add(x["name"])
        for day_key, name in fallback_partial.items():
            if day_key not in seen_days:
                keep_names.add(name)

    # Files archives
    proved_files = [x for x in file_items if x["whole"]]
    if len(proved_files) < KEEP_MIN_READABLE:
        keep_names.update(x["name"] for x in file_items)
        if file_items:
            skipped_few_proved = True
    else:
        for x in proved_files[:KEEP_MIN_READABLE]:
            keep_names.add(x["name"])
        for x in file_items:
            if x["name"] not in keep_names and x["at"] >= age_cutoff:
                keep_names.add(x["name"])

    for x in items:
        if x["name"] not in keep_names:
            s.delete_archive(x["name"])
            removed.append(x["name"])

    if removed:
        removed_set = set(removed)
        st_cur = _read_state(s, repair=False)
        st_patch: dict[str, Any] = {}
        for map_key in ("proved_at", "archive_meta"):
            m = st_cur.get(map_key)
            if isinstance(m, dict):
                pruned = {k: v for k, v in m.items() if k not in removed_set}
                if len(pruned) != len(m):
                    st_patch[map_key] = pruned
        if st_patch:
            _update_state(s, st_patch)

    out: dict[str, Any] = {
        "ok": True,
        "removed": len(removed),
        "kept": len(keep_names),
        "protected_readable": min(len(proved_dbs), KEEP_MIN_READABLE) + min(len(proved_files), KEEP_MIN_READABLE),
    }
    if skipped_few_proved and not removed:
        out["reason"] = "fewer_than_seven_proved"
        out["message"] = "fewer than 7 proved archives; nothing removed"
    return out


def _validate_tar_member(ti: tarfile.TarInfo, *, index: int = 0) -> str:
    norm = _validate_member_name(ti.name, index=index)
    if ti.issym() or ti.islnk() or ti.isfifo() or ti.ischr() or ti.isblk():
        raise CopyError(f"link or special file refused in archive (entry {index})")
    if not (ti.isfile() or ti.isdir()):
        raise CopyError(f"unsupported archive member type (entry {index})")
    return norm


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def apply_must_not_undo(
    runner: ContainerRunner,
    container: str,
    user: str,
    dbname: str,
    socket_dir: str,
    deletions: list[str],
    cut_offs: list[str],
    stop_state: dict[str, Any] | None = None,
) -> int:
    """Apply must-not-undo state through the single DB function api.commit (host_restore_begins)."""
    has_fn = _psql_exec(
        runner,
        container,
        user,
        dbname,
        socket_dir,
        f"SELECT to_regprocedure('{_MUST_NOT_UNDO_FN}') IS NOT NULL;",
    ).strip()
    if has_fn != "t":
        raise CopyError(f"database lacks {_MUST_NOT_UNDO_FN}")
    rows: dict[str, Any] = {
        "deletions": list(deletions),
        "cut_offs": list(cut_offs),
    }
    if stop_state is not None:
        rows["stop"] = dict(stop_state)
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    tag = f"studio_undo_{secrets.token_hex(8)}"
    while f"${tag}$" in payload:
        tag = f"studio_undo_{secrets.token_hex(8)}"
    _psql_exec(
        runner,
        container,
        user,
        dbname,
        socket_dir,
        "SELECT api.commit("
        "'{\"host\":true}'::jsonb, "
        "'{\"press\":\"host_restore_begins\",\"action\":\"host_restore_begins\"}'::jsonb, "
        f"${tag}${payload}${tag}$::jsonb);",
    )
    return len(deletions) + len(cut_offs) + (1 if stop_state is not None else 0)


def _open_gpg_decrypt(
    archive_path: Path,
    *,
    session_key_file: Path | None,
    gnupghome: Path | None,
) -> tuple[subprocess.Popen[bytes], int | None, Path | None]:
    if shutil.which("gpg") is None:
        raise CopyError("gpg program not found")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
    temp_home: Path | None = None
    sk_rfd: int | None = None
    argv = ["gpg", "--batch", "--no-tty", "--decrypt"]
    pass_fds: tuple[int, ...] = ()

    if session_key_file is not None:
        sk_path = Path(session_key_file)
        if not sk_path.is_file():
            raise CopyError("session key file not found")
        sk = sk_path.read_text(encoding="utf-8").strip()
        if not sk or "\n" in sk or "\r" in sk:
            raise CopyError("invalid session key file")
        # Isolated empty GNUPGHOME: proves no private key is needed anywhere.
        temp_home = Path(tempfile.mkdtemp(prefix="sg-sk-", dir="/tmp"))
        os.chmod(temp_home, 0o700)
        env["GNUPGHOME"] = str(temp_home)
        sk_rfd, sk_wfd = os.pipe()
        try:
            os.write(sk_wfd, (sk + "\n").encode("ascii"))
        except UnicodeEncodeError:
            os.close(sk_wfd)
            os.close(sk_rfd)
            shutil.rmtree(temp_home, ignore_errors=True)
            raise CopyError("invalid session key encoding") from None
        os.close(sk_wfd)
        argv = [
            "gpg",
            "--batch",
            "--no-tty",
            "--no-default-keyring",
            "--override-session-key-fd",
            str(sk_rfd),
            "--decrypt",
        ]
        pass_fds = (sk_rfd,)
    elif gnupghome is not None:
        env["GNUPGHOME"] = str(gnupghome)
    elif os.environ.get("GNUPGHOME"):
        env["GNUPGHOME"] = os.environ["GNUPGHOME"]

    argv.append(str(archive_path))
    proc = subprocess.Popen(
        argv,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=pass_fds,
    )
    if sk_rfd is not None:
        with suppress(OSError):
            os.close(sk_rfd)
    return proc, None, temp_home


class _PrefixedReader:
    def __init__(self, prefix: bytes, stream: BinaryIO) -> None:
        self._buf = prefix
        self._stream = stream

    def read(self, n: int = -1) -> bytes:
        if self._buf:
            if n is None or n < 0:
                out = self._buf + self._stream.read()
                self._buf = b""
                return out
            out = self._buf[:n]
            self._buf = self._buf[n:]
            if len(out) < n:
                out += self._stream.read(n - len(out))
            return out
        return self._stream.read(n)


def _extract_archive_to(
    archive_ref: str,
    *,
    stage_dir: Path,
    extract_root: Path,
    settings: dict[str, Any],
    store: CopyStore | None,
    session_key_file: str | Path | None,
    gnupghome: str | Path | None,
    label: str = "archive",
) -> tuple[dict[str, Any], Path, bool]:
    """Decrypt, decompress, strictly validate, and unpack one archive into extract_root.

    Returns (manifest, arch_path, arch_was_local_file).
    """
    gpg_proc: subprocess.Popen[bytes] | None = None
    decomp_proc: subprocess.Popen[bytes] | None = None
    temp_gpg_home: Path | None = None
    fetched_archive: Path | None = None
    tmo = _effective_timeout(settings, kind=("files" if label == "files" else "db"))

    try:
        arch_candidate = Path(archive_ref)
        is_local = arch_candidate.is_file()
        if is_local:
            arch_path = arch_candidate
            sidecar_path = arch_path.parent / f"{arch_path.name}.sha256"
            if sidecar_path.is_file():
                parts = sidecar_path.read_text(encoding="utf-8").strip().split()
                if not parts or len(parts[0]) != 64 or not all(c in "0123456789abcdef" for c in parts[0].lower()):
                    raise CopyError(f"{label} verification sidecar invalid")
                expected = parts[0].lower()
                if _sha256_file(arch_path) != expected:
                    raise CopyError(f"{label} integrity check failed (SHA-256 mismatch)")
        else:
            s = store or make_store(settings)
            expected = s.read_sha256_sidecar(archive_ref)
            if not expected:
                raise CopyError(f"{label} verification sidecar missing")
            fetched_archive = stage_dir / f"{label}.{secrets.token_hex(8)}.gpg"
            s.copy_to_local(archive_ref, fetched_archive)
            if _sha256_file(fetched_archive) != expected:
                raise CopyError(f"{label} integrity check failed (SHA-256 mismatch)")
            arch_path = fetched_archive

        gpg_proc, _, temp_gpg_home = _open_gpg_decrypt(
            arch_path,
            session_key_file=Path(session_key_file) if session_key_file else None,
            gnupghome=Path(gnupghome) if gnupghome else None,
        )
        assert gpg_proc.stdout is not None
        magic = gpg_proc.stdout.read(4)
        if not magic:
            gpg_proc.wait(timeout=10)
            raise CopyError("decryption failed (wrong key or damaged archive)")
        prefixed = _PrefixedReader(magic, gpg_proc.stdout)

        if magic.startswith(ZSTD_MAGIC):
            if shutil.which("zstd") is None:
                raise CopyError("zstd is required to open this archive")
            decomp_proc = subprocess.Popen(
                ["zstd", "-q", "-d", "-c"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            def _feed_zstd() -> None:
                assert decomp_proc is not None and decomp_proc.stdin is not None
                with suppress(OSError):
                    for buf in iter(lambda: prefixed.read(CHUNK_SIZE), b""):
                        decomp_proc.stdin.write(buf)
                    decomp_proc.stdin.close()

            feeder = threading.Thread(target=_feed_zstd, daemon=True)
            feeder.start()
            assert decomp_proc.stdout is not None
            tar_src: BinaryIO = decomp_proc.stdout
            gz_in: gzip.GzipFile | None = None
        elif magic.startswith(GZIP_MAGIC):
            gz_in = gzip.GzipFile(fileobj=prefixed, mode="rb")  # type: ignore[arg-type]
            tar_src = gz_in  # type: ignore[assignment]
            feeder = None
        else:
            raise CopyError("decryption failed or unknown archive format")

        extract_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        actual_entries: dict[str, tuple[int, str]] = {}
        manifest: dict[str, Any] | None = None
        member_idx = 0

        with tarfile.open(fileobj=tar_src, mode="r|") as tf:
            for ti in tf:
                member_idx += 1
                norm = _validate_tar_member(ti, index=member_idx)
                if norm == ".":
                    continue
                rel_fs = _decode_member_path(norm, index=member_idx)
                target = (extract_root / rel_fs).resolve()
                if not _is_within(target, extract_root):
                    raise CopyError(f"path escapes staging directory (entry {member_idx})")
                if ti.isdir():
                    target.mkdir(mode=0o700, parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                src_fp = tf.extractfile(ti)
                if src_fp is None:
                    raise CopyError(f"cannot read archive member (entry {member_idx})")
                h = hashlib.sha256()
                sz = 0
                if norm == "manifest.json":
                    buf = src_fp.read()
                    if len(buf) != ti.size:
                        raise CopyError("manifest truncated")
                    manifest = json.loads(buf.decode("utf-8"))
                    continue
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(target, flags, 0o600)
                with os.fdopen(fd, "wb") as wf:
                    for chunk in iter(lambda: src_fp.read(CHUNK_SIZE), b""):
                        h.update(chunk)
                        wf.write(chunk)
                        sz += len(chunk)
                actual_entries[norm] = (sz, h.hexdigest())

        if gz_in is not None:
            gz_in.close()
        if feeder is not None:
            feeder.join(timeout=tmo)
        if decomp_proc is not None and decomp_proc.wait(timeout=tmo) != 0:
            raise CopyError("decompression failed (damaged archive)")
        g_rc = gpg_proc.wait(timeout=tmo)
        if g_rc != 0:
            raise CopyError("decryption integrity check failed (wrong key or altered archive)")

        if not isinstance(manifest, dict) or "entries" not in manifest or "counts" not in manifest:
            raise CopyError("archive manifest missing or invalid")

        expected_entries = {e["name"]: (int(e["size"]), str(e["sha256"])) for e in manifest["entries"]}
        if set(actual_entries.keys()) != set(expected_entries.keys()):
            raise CopyError("archive member list does not match manifest")
        for idx, (name, (esz, esha)) in enumerate(expected_entries.items(), 1):
            asz, asha = actual_entries[name]
            if asz != esz or asha != esha:
                raise CopyError(f"SHA-256 mismatch for archive member (entry {idx})")

        return manifest, arch_path, is_local
    finally:
        for p in (gpg_proc, decomp_proc):
            if p is not None and p.poll() is None:
                with suppress(Exception):
                    p.kill()
            _close_proc_pipes(p)
        if temp_gpg_home is not None:
            shutil.rmtree(temp_gpg_home, ignore_errors=True)
        if fetched_archive is not None:
            with suppress(OSError):
                if fetched_archive.exists():
                    fetched_archive.unlink()


def restore_copy(
    settings: dict[str, Any],
    archive_ref: str,
    *,
    files_archive: str | None = None,
    into: str | Path,
    container: str,
    session_key_file: str | Path | None = None,
    gnupghome: str | Path | None = None,
    runner: ContainerRunner | None = None,
    store: CopyStore | None = None,
) -> dict[str, Any]:
    try:
        with _work_dir_lock(Path(settings["work_dir"])):
            return _restore_copy_inner(
                settings,
                archive_ref,
                files_archive=files_archive,
                into=into,
                container=container,
                session_key_file=session_key_file,
                gnupghome=gnupghome,
                runner=runner,
                store=store,
            )
    except CopyError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except OSError as exc:
        raise CopyError(f"restore failed: os_error errno={exc.errno}") from None


def _restore_copy_inner(
    settings: dict[str, Any],
    archive_ref: str,
    *,
    files_archive: str | None = None,
    into: str | Path,
    container: str,
    session_key_file: str | Path | None = None,
    gnupghome: str | Path | None = None,
    runner: ContainerRunner | None = None,
    store: CopyStore | None = None,
) -> dict[str, Any]:
    """Restore verified archive(s) strictly inside the empty target directory.

    Accepts either a single legacy combined archive or a DB archive paired with
    files_archive. Verifies every file named by the database is present, and
    refuses if the must-not-undo list is unreadable at any place or absent at both.
    """
    r = runner or DockerContainer()
    into_path = Path(into).resolve()
    data_dir = Path(settings["data_dir"]).resolve()
    work_dir = Path(settings["work_dir"])

    if not _SAFE_IDENT_RE.match(container):
        raise CopyError("invalid target container name")
    if container == settings["container"]:
        raise CopyError("refusing to restore into the running app container")
    if _is_within(into_path, data_dir) or _is_within(data_dir, into_path):
        raise CopyError("refusing to restore into the running app data directory")
    if Path(into).is_symlink():
        raise CopyError("target directory must not be a symlink")
    if into_path.exists():
        if not into_path.is_dir():
            raise CopyError("target path exists and is not a directory")
        if any(into_path.iterdir()):
            raise CopyError("target directory is not empty")

    # Clean up leftovers from any previous crashed run in work_dir, and check free space.
    work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _cleanup_work_tmp(work_dir)
    _check_free_space(into_path)

    # Verify target container database is empty before touching anything
    tbl_out = _psql_exec(
        r,
        container,
        settings["db_user"],
        settings["db_name"],
        settings["db_socket"],
        "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema');",
    ).strip()
    if int(tbl_out or "0") != 0:
        raise CopyError("target container database is not empty")

    # Unpack strictly inside the given target directory, NEVER in work_dir or /tmp.
    into_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=".restore-", dir=str(into_path)))

    try:
        extract_root = stage_dir / "extracted"
        manifest, arch_path, arch_is_local = _extract_archive_to(
            archive_ref,
            stage_dir=stage_dir,
            extract_root=extract_root,
            settings=settings,
            store=store,
            session_key_file=session_key_file,
            gnupghome=gnupghome,
            label="db",
        )

        files_manifest: dict[str, Any] | None = None
        if files_archive is not None:
            files_extract_root = stage_dir / "files_extracted"
            files_manifest, _, _ = _extract_archive_to(
                files_archive,
                stage_dir=stage_dir,
                extract_root=files_extract_root,
                settings=settings,
                store=store,
                session_key_file=session_key_file,
                gnupghome=gnupghome,
                label="files",
            )
            files_stage = files_extract_root / "files"
            inbox_stage = files_extract_root / "inbox"
        else:
            files_stage = extract_root / "files"
            inbox_stage = extract_root / "inbox"

        # Reassemble db.dump and roles.sql from chunks and verify whole-file SHA-256
        parts_meta = manifest.get("parts") or {}

        def _reassemble(prefix: str, out_path: Path) -> None:
            meta = parts_meta.get(prefix)
            if not meta:
                single = extract_root / prefix
                if not single.is_file():
                    raise CopyError(f"missing required archive component: {prefix}")
                shutil.copyfile(single, out_path)
                return
            h = hashlib.sha256()
            total = 0
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(out_path, flags, 0o600)
            with os.fdopen(fd, "wb") as wf:
                for idx in range(int(meta["parts"])):
                    p = extract_root / f"{prefix}.parts/{idx:08d}"
                    with p.open("rb") as rf:
                        for chunk in iter(lambda: rf.read(CHUNK_SIZE), b""):
                            h.update(chunk)
                            wf.write(chunk)
                            total += len(chunk)
            if total != int(meta["size"]) or h.hexdigest() != str(meta["sha256"]):
                raise CopyError(f"SHA-256 mismatch for reassembled {prefix}")

        dump_file = stage_dir / "db.dump"
        roles_file = stage_dir / "roles.sql"
        _reassemble("db.dump", dump_file)
        _reassemble("roles.sql", roles_file)

        # Apply roles first (without secrets)
        roles_text = roles_file.read_text(encoding="utf-8")
        if roles_text.strip():
            _psql_exec(
                r,
                container,
                settings["db_user"],
                settings["db_name"],
                settings["db_socket"],
                roles_text,
                tuples_only=False,
                on_error_stop=True,
                timeout=settings["timeout_seconds"],
            )

        # Restore database dump via streaming stdin
        rest_proc = r.spawn_pg_restore(
            container,
            settings["db_user"],
            settings["db_name"],
            settings["db_socket"],
        )
        try:
            assert rest_proc.stdin is not None
            with dump_file.open("rb") as df:
                for chunk in iter(lambda: df.read(CHUNK_SIZE), b""):
                    rest_proc.stdin.write(chunk)
            rest_proc.stdin.close()
            r_rc = rest_proc.wait(timeout=settings["timeout_seconds"])
        finally:
            if rest_proc.poll() is None:
                with suppress(Exception):
                    rest_proc.kill()
            _close_proc_pipes(rest_proc)
        if r_rc != 0:
            raise CopyError(f"pg_restore failed (exit {r_rc})")

        # Compute counts from restored DB and staged files/inbox
        restored_db_counts = _query_db_counts_via_psql(
            r, container, settings["db_user"], settings["db_name"], settings["db_socket"]
        )
        files_list = _walk_data_subdir(files_stage)
        inbox_list = _walk_data_subdir(inbox_stage)
        restored_file_counts = {
            "files": len(files_list),
            "file_bytes": sum(sz for _, _, sz in files_list),
            "inbox_files": len(inbox_list),
            "inbox_bytes": sum(sz for _, _, sz in inbox_list),
        }

        if files_manifest is not None:
            archive_db_counts = {k: v for k, v in manifest["counts"].items() if k not in ("files", "file_bytes", "inbox_files", "inbox_bytes")}
            if restored_db_counts != archive_db_counts:
                raise CopyError("restored database counts do not match archive counts")
            if restored_file_counts != files_manifest["counts"]:
                raise CopyError("restored file counts do not match files archive counts")
            archive_counts = dict(archive_db_counts)
            archive_counts.update(files_manifest["counts"])
            restored_counts = dict(restored_db_counts)
            restored_counts.update(restored_file_counts)
        else:
            archive_counts = manifest["counts"]
            if manifest.get("kind") == "db":
                # DB-only restore (no files archive supplied): compare DB counts only, then verify raw.file below.
                if restored_db_counts != archive_counts:
                    raise CopyError("restored database counts do not match archive counts")
                restored_counts = dict(restored_db_counts)
            else:
                restored_counts = dict(restored_db_counts)
                restored_counts.update(restored_file_counts)
                if restored_counts != archive_counts:
                    raise CopyError("restored counts do not match archive counts")

        # Verify every file that the restored database names is present in files/.
        needed_shas = _query_expected_file_shas_via_psql(
            r, container, settings["db_user"], settings["db_name"], settings["db_socket"]
        )
        if needed_shas:
            missing_n = 0
            for sha in needed_shas:
                blob = files_stage / sha[:2] / sha
                if not blob.is_file():
                    missing_n += 1
            if missing_n:
                raise CopyError(f"restored files missing {missing_n} file(s) named by database")

        # ALWAYS read must-not-undo union from host list AND copy place.
        # Stops if either place is unreadable or if both places are absent.
        from studio.undo_list import MustNotUndoError, read_must_not_undo_union

        host_mnu = settings["must_not_undo_path"]
        undo_place = str(arch_path.parent) if arch_is_local else settings["copy_place"]
        copy_store_for_undo = (
            store
            if store is not None
            else (
                RcloneCopyStore(undo_place, settings["timeout_seconds"], config_path=resolve_rclone_config(settings))
                if _is_remote_place(undo_place)
                else LocalCopyStore(undo_place, settings["timeout_seconds"])
            )
        )
        try:
            deletions, cut_offs, stop_state, warnings = read_must_not_undo_union(
                host_mnu,
                copy_store_for_undo,
                timeout_seconds=settings["timeout_seconds"],
            )
        except MustNotUndoError as exc:
            raise CopyError(str(exc)) from None
        copy_place_incomplete = any("not whole" in w.lower() for w in warnings)
        applied = apply_must_not_undo(
            r,
            container,
            settings["db_user"],
            settings["db_name"],
            settings["db_socket"],
            deletions,
            cut_offs,
            stop_state,
        )

        # Move files/ and inbox/ into --into only after every check succeeded
        for sub, src_sub in (("files", files_stage), ("inbox", inbox_stage)):
            dst_sub = into_path / sub
            if src_sub.exists():
                shutil.move(str(src_sub), str(dst_sub))
            else:
                dst_sub.mkdir(mode=0o700, exist_ok=True)

        return {
            "ok": True,
            "counts_match": True,
            "archive_counts": archive_counts,
            "restored_counts": restored_counts,
            "must_not_undo_applied": applied,
            "must_not_undo_warnings": warnings,
            "copy_place_incomplete": copy_place_incomplete,
        }
    except CopyError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except OSError as exc:
        raise CopyError(f"restore failed: os_error errno={exc.errno}") from None
    except Exception as exc:
        raise CopyError(f"restore failed: {_one_line(str(exc))}") from None
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _install_signal_handlers() -> list[tuple[int, Any]]:
    prev: list[tuple[int, Any]] = []
    for sig, code in ((signal.SIGTERM, 143), (getattr(signal, "SIGHUP", None), 129)):
        if sig is not None:
            prev.append((sig, signal.getsignal(sig)))
            signal.signal(sig, lambda _s, _f, c=code: (_ for _ in ()).throw(SystemExit(c)))
    return prev


def main(argv: list[str] | None = None) -> int:
    strict = functools.partial(argparse.ArgumentParser, allow_abbrev=False)
    p = strict(prog="studio.copies")
    p.add_argument("--settings", dest="settings_top", default=None)
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=strict)

    for word in ("make", "due", "tidy", "check"):
        sp = sub.add_parser(word)
        sp.add_argument("--settings", default=None)
        if word == "make":
            sp.add_argument("--kind", choices=("db", "files", "both"), default="both")
        if word in ("due", "tidy", "check"):
            sp.add_argument("--now", default=None)
        if word == "check":
            sp.add_argument("--newest-only", action="store_true")

    rp = sub.add_parser("restore")
    rp.add_argument("archive")
    rp.add_argument("--files", dest="files_archive", default=None)
    rp.add_argument("--settings", default=None)
    rp.add_argument("--into", required=True)
    rp.add_argument("--container", required=True)
    rp.add_argument("--session-key-file", default=None)
    rp.add_argument("--gnupghome", default=None)

    args = p.parse_args(argv)
    settings_path = args.settings or args.settings_top
    if not settings_path:
        print("missing required option: --settings", file=sys.stderr)
        return 1

    prev_sigs = _install_signal_handlers()
    mask = os.umask(0o077)
    try:
        settings = load_settings(settings_path)
        now_dt = _parse_ts(args.now) if getattr(args, "now", None) else None
        if args.cmd == "make":
            out = make_copy(settings, kind=args.kind)
            print(json.dumps(out, ensure_ascii=True))
            return 0
        if args.cmd == "due":
            out = run_due(settings, now=now_dt)
            print(json.dumps(out, ensure_ascii=True))
            return 0 if out["ok"] else 1
        if args.cmd == "tidy":
            out = tidy_copies(settings, now=now_dt)
            print(json.dumps(out, ensure_ascii=True))
            return 0 if out["ok"] else 1
        if args.cmd == "check":
            out = check_copies(settings, now=now_dt, newest_only=args.newest_only)
            print(json.dumps(out, ensure_ascii=True))
            return 0 if out["ok"] else 1
        out = restore_copy(
            settings,
            args.archive,
            files_archive=args.files_archive,
            into=args.into,
            container=args.container,
            session_key_file=args.session_key_file,
            gnupghome=args.gnupghome,
        )
        print(json.dumps(out, ensure_ascii=True))
        return 0
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except CopyBusyError as exc:
        print(_one_line(str(exc)), file=sys.stderr)
        return 75
    except CopyError as exc:
        print(_one_line(str(exc)), file=sys.stderr)
        return 1
    except ValueError as exc:
        print(_one_line(str(exc)), file=sys.stderr)
        return 1
    finally:
        os.umask(mask)
        for sig, handler in prev_sigs:
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
