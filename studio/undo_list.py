"""Unified checksummed must-not-undo list (H35).

One module and one format for both the host file and the copy beside the archives.
Every line is canonical sorted JSON with a SHA-256 `sum` of all other keys.
Contains only action kinds, ASCII identifiers, levels/reasons, and UTC timestamps —
never child names, person names, or phone numbers.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MUST_NOT_UNDO_FILENAME = "must-not-undo.jsonl"
_MNU_KINDS = frozenset({"begin", "delete", "device_off", "device_ok", "stop", "go_on"})
_KIND_ALIASES = {
    "child_delete": "delete",
}
_NUMBER_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PHONE_RE = re.compile(r"^01[016789]-?\d{3,4}-?\d{4}$")
_STOP_LEVELS = frozenset({"all", "outgoing"})


class MustNotUndoError(ValueError):
    """Raised when a must-not-undo list is missing, unreadable, invalid, or corrupt."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(val: str | datetime) -> datetime:
    if isinstance(val, datetime):
        dt = val
    elif isinstance(val, str) and val.strip():
        s = val.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    else:
        raise ValueError("invalid timestamp")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mnu_line_sum(entry: dict[str, Any]) -> str:
    payload = {k: v for k, v in entry.items() if k != "sum"}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _serialize_entry(entry: dict[str, Any]) -> str:
    rec = dict(entry)
    rec.pop("sum", None)
    rec["sum"] = _mnu_line_sum(rec)
    return json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"


def _fsync_dir(path: Path) -> None:
    try:
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def _validate_identifier(val: Any, field: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise MustNotUndoError(f"must_not_undo_bad_{field}")
    s = val.strip()
    if s != val or not _NUMBER_RE.match(s):
        raise ValueError(f"{field} must be an ASCII identifier without spaces or names")
    if _PHONE_RE.match(s):
        raise ValueError(f"{field} must not be a phone number")
    return s


def _normalize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise MustNotUndoError("must_not_undo_bad_entry")
    raw_kind = entry.get("kind")
    if not isinstance(raw_kind, str):
        raise MustNotUndoError("must_not_undo_unknown_kind")
    kind = _KIND_ALIASES.get(raw_kind, raw_kind)
    if kind not in _MNU_KINDS:
        raise MustNotUndoError(f"must_not_undo_unknown_kind:{raw_kind}")

    out: dict[str, Any] = {"kind": kind}
    if "at" in entry and entry["at"] is not None:
        out["at"] = _format_utc(_parse_ts(entry["at"]))
    if kind == "begin":
        if "at" not in out:
            out["at"] = _now_iso()
    elif kind == "delete":
        cid = entry.get("child", entry.get("number"))
        out["child"] = _validate_identifier(cid, "child")
    elif kind in ("device_off", "device_ok"):
        dev = entry.get("device", entry.get("number"))
        out["device"] = _validate_identifier(dev, "device")
    elif kind == "stop":
        lvl = str(entry.get("level") or "all")
        if lvl not in _STOP_LEVELS:
            raise MustNotUndoError(f"must_not_undo_bad_level:{lvl}")
        out["level"] = lvl
        out["reason"] = str(entry.get("reason") or "incident")
    elif kind == "go_on":
        lvl = str(entry.get("level") or "all")
        if lvl not in _STOP_LEVELS:
            raise MustNotUndoError(f"must_not_undo_bad_level:{lvl}")
        out["level"] = lvl
        if "reason" in entry and entry["reason"] is not None:
            out["reason"] = str(entry["reason"])
    return out


def parse_and_verify_bytes(raw_bytes: bytes, label: str = "must-not-undo.jsonl") -> list[dict[str, Any]]:
    """Strictly verify checksummed JSONL bytes and return ordered entry dicts (each carrying `sum`)."""
    if not raw_bytes:
        raise MustNotUndoError(f"must_not_undo_empty: {label}")
    if not raw_bytes.endswith(b"\n"):
        raise MustNotUndoError(f"must_not_undo_incomplete_line: {label}")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MustNotUndoError(f"must_not_undo_bad_encoding: {label}") from exc

    lines = text.splitlines()
    if not lines:
        raise MustNotUndoError(f"must_not_undo_empty: {label}")

    entries: list[dict[str, Any]] = []
    saw_begin = False
    for idx, raw in enumerate(lines, 1):
        if not raw.strip():
            raise MustNotUndoError(f"must_not_undo_blank_line: {label}:{idx}")
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MustNotUndoError(f"must_not_undo_corrupt_json: {label}:{idx}") from exc
        if not isinstance(obj, dict):
            raise MustNotUndoError(f"must_not_undo_bad_entry: {label}:{idx}")
        got_sum = obj.get("sum")
        if not isinstance(got_sum, str) or got_sum != _mnu_line_sum(obj):
            raise MustNotUndoError(f"must_not_undo_bad_checksum: {label}:{idx}")
        kind = obj.get("kind")
        if kind not in _MNU_KINDS:
            raise MustNotUndoError(f"must_not_undo_unknown_kind: {label}:{idx}")
        if kind == "begin":
            saw_begin = True
        elif kind == "delete":
            cid = obj.get("child")
            if not isinstance(cid, str) or not cid:
                raise MustNotUndoError(f"must_not_undo_bad_delete: {label}:{idx}")
        elif kind in ("device_off", "device_ok"):
            dev = obj.get("device")
            if not isinstance(dev, str) or not dev:
                raise MustNotUndoError(f"must_not_undo_bad_device: {label}:{idx}")
        entries.append(obj)

    if not saw_begin:
        raise MustNotUndoError(f"must_not_undo_missing_begin: {label}")
    return entries


def read_entries(path: Path | str | None) -> list[dict[str, Any]]:
    """Read and strictly verify checksummed entries from a local file path."""
    if path is None or not str(path).strip():
        raise MustNotUndoError("must_not_undo_path_required")
    p = Path(path)
    if not p.is_file():
        raise MustNotUndoError(f"must_not_undo_missing: {p}")
    try:
        raw_bytes = p.read_bytes()
    except OSError as exc:
        raise MustNotUndoError(f"must_not_undo_unreadable: {p}") from exc
    return parse_and_verify_bytes(raw_bytes, str(p))


def fold_entries(entries: list[dict[str, Any]]) -> tuple[list[str], list[str], dict[str, Any] | None]:
    """Fold ordered verified entries into (deletions, cut_offs, stop_state)."""
    deletions: list[str] = []
    cut_off_set: set[str] = set()
    stops_by_level: dict[str, dict[str, Any]] = {}
    for obj in entries:
        kind = obj.get("kind")
        if kind == "delete":
            cid = obj["child"]
            if cid not in deletions:
                deletions.append(cid)
        elif kind == "device_off":
            cut_off_set.add(obj["device"])
        elif kind == "device_ok":
            cut_off_set.discard(obj["device"])
        elif kind == "stop":
            lvl = str(obj.get("level") or "all")
            stops_by_level[lvl] = {
                "active": True,
                "level": lvl,
                "reason": str(obj.get("reason") or "incident"),
            }
        elif kind == "go_on":
            lvl = str(obj.get("level") or "all")
            if lvl == "all":
                stops_by_level.clear()
            else:
                stops_by_level.pop(lvl, None)

    stop_state: dict[str, Any] | None = None
    if "all" in stops_by_level:
        stop_state = stops_by_level["all"]
    elif "outgoing" in stops_by_level:
        stop_state = stops_by_level["outgoing"]
    return deletions, sorted(cut_off_set), stop_state


def _merge_entries(primary: list[dict[str, Any]], secondary: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Union of two verified entry lists, deduplicated by checksum `sum`."""
    seen: set[str] = set()
    merged: list[dict[str, Any]] = []
    for src in (primary, secondary):
        for entry in src:
            s = entry["sum"]
            if s not in seen:
                seen.add(s)
                merged.append(entry)
    return merged


def _fold_union(
    host_entries: list[dict[str, Any]],
    copy_entries: list[dict[str, Any]],
) -> tuple[list[str], list[str], dict[str, Any] | None]:
    """Fold union of host and copy lists safely (fail-closed on ties)."""
    merged = _merge_entries(host_entries, copy_entries)
    deletions: list[str] = []
    for obj in merged:
        if obj.get("kind") == "delete":
            cid = obj["child"]
            if cid not in deletions:
                deletions.append(cid)

    # For device states: sort by parsed timestamp when both have timestamps; device_off wins ties.
    dev_events: dict[str, list[tuple[str, int, str]]] = {}
    for idx, obj in enumerate(merged):
        kind = obj.get("kind")
        if kind in ("device_off", "device_ok"):
            dev = obj["device"]
            at_val = obj.get("at") or ""
            prio = 1 if kind == "device_off" else 0
            dev_events.setdefault(dev, []).append((at_val, prio, kind))
    cut_offs: list[str] = []
    for dev, evs in sorted(dev_events.items()):
        if all(e[0] for e in evs):
            evs_sorted = sorted(evs, key=lambda e: (e[0], e[1]))
            if evs_sorted[-1][2] == "device_off":
                cut_offs.append(dev)
        else:
            # Fallback to sequential replay order
            state = "approved"
            for _, _, k in evs:
                state = "cut_off" if k == "device_off" else "approved"
            if state == "cut_off":
                cut_offs.append(dev)

    # Stop state: sort by timestamp when all stop/go_on entries carry timestamps; stop wins ties.
    # Replay through fold_entries so go_on(outgoing) never lifts stop(all).
    stop_events: list[tuple[str, int, dict[str, Any]]] = []
    for obj in merged:
        kind = obj.get("kind")
        if kind in ("stop", "go_on"):
            at_val = obj.get("at") or ""
            prio = 1 if kind == "stop" else 0
            stop_events.append((at_val, prio, obj))
    if stop_events and all(e[0] for e in stop_events):
        stop_events.sort(key=lambda e: (e[0], e[1]))
        _, _, stop_state = fold_entries([e[2] for e in stop_events])
    else:
        _, _, stop_state = fold_entries(merged)
    return deletions, cut_offs, stop_state


def init_must_not_undo(path: Path | str, *, at: str | None = None) -> None:
    """Create a brand new must-not-undo file with a checksummed begin line (fails if exists)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    entry: dict[str, Any] = {
        "kind": "begin",
        "at": at or _now_iso(),
    }
    line = _serialize_entry(entry).encode("utf-8")
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(p)


def verify_must_not_undo(path: Path | str | None) -> tuple[list[str], list[str], dict[str, Any] | None]:
    """Strictly verify the local must-not-undo JSONL file and return (deletions, cut_offs, stop_state)."""
    return fold_entries(read_entries(path))


def read_must_not_undo(path: Path | str | None) -> tuple[list[str], list[str], dict[str, Any] | None]:
    """Read and strictly verify the local must-not-undo JSONL file."""
    return verify_must_not_undo(path)


def append_must_not_undo(path: Path | str, entry: dict[str, Any]) -> dict[str, Any]:
    """Append one checksummed JSON line (IDs and timestamp only, never names) and fsync."""
    p = Path(path)
    read_entries(p)
    rec = _normalize_entry(entry)
    rec["sum"] = _mnu_line_sum(rec)
    line = (json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(p), os.O_WRONLY | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
        os.fsync(fd)
    finally:
        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    _fsync_dir(p)
    return rec


def append_must_not_undo_idempotent(path: Path | str, entry: dict[str, Any]) -> dict[str, Any]:
    """Idempotently fsync-append one checksummed JSON line (skipping if exact sum already exists)."""
    p = Path(path)
    existing = read_entries(p)
    rec = _normalize_entry(entry)
    rec["sum"] = _mnu_line_sum(rec)
    if any(e.get("sum") == rec["sum"] for e in existing):
        return rec
    line = (json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(p), os.O_WRONLY | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # Re-read under lock to avoid duplicate appends across concurrent syncs.
        existing_locked = read_entries(p)
        if not any(e.get("sum") == rec["sum"] for e in existing_locked):
            os.write(fd, line)
            os.fsync(fd)
    finally:
        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    _fsync_dir(p)
    return rec


def expand_log_row_entries(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand one app.must_not_undo_log row into normalized JSONL entry dict(s)."""
    kind = row.get("kind")
    payload = row.get("payload") or {}
    at_val = payload.get("at") or row.get("recorded_at")
    if kind == "delete":
        children = payload.get("children")
        if isinstance(children, list) and children:
            cids = sorted({str(c) for c in children if c})
        elif payload.get("child"):
            cids = [str(payload["child"])]
        else:
            cids = []
        return [{"kind": "delete", "child": cid, "at": at_val} for cid in cids]
    if kind in ("device_off", "device_ok"):
        return [{"kind": kind, "device": str(payload["device"]), "at": at_val}]
    if kind == "stop":
        return [{
            "kind": "stop",
            "level": str(payload.get("level") or "all"),
            "reason": str(payload.get("reason") or "incident"),
            "at": at_val,
        }]
    if kind == "go_on":
        entry: dict[str, Any] = {
            "kind": "go_on",
            "level": str(payload.get("level") or "all"),
            "at": at_val,
        }
        if payload.get("reason") is not None:
            entry["reason"] = str(payload["reason"])
        return [entry]
    raise MustNotUndoError(f"must_not_undo_unknown_kind:{kind}")


def sync_log_rows_to_file(
    host_path: Path | str,
    rows: list[dict[str, Any]],
    *,
    copy_place: Any = None,
) -> list[int]:
    """Synchronously fsync-append pending app.must_not_undo_log rows to host_path (and copy_place if set)."""
    if not rows:
        return []
    synced_seqs: list[int] = []
    for row in rows:
        for entry in expand_log_row_entries(row):
            append_must_not_undo_idempotent(host_path, entry)
        synced_seqs.append(int(row["seq"]))
    if copy_place is not None:
        sync_to_copy_place(host_path, copy_place, best_effort=False)
    return synced_seqs


def sync_state_path(host_path: Path | str) -> Path:
    p = Path(host_path)
    return p.parent / f".{p.name}.sync.json"


def _read_sync_state(host_path: Path | str) -> dict[str, Any]:
    sp = sync_state_path(host_path)
    if not sp.is_file():
        return {}
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_sync_state(host_path: Path | str, data: dict[str, Any]) -> None:
    sp = sync_state_path(host_path)
    if sp.is_symlink():
        raise MustNotUndoError(f"refusing to write sync state through symlink: {sp}")
    sp.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = sp.parent / f".{sp.name}.tmp.{secrets.token_hex(16)}"
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(tmp), flags, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        with suppress(OSError):
            tmp.unlink()
        raise
    else:
        os.close(fd)
    os.replace(tmp, sp)
    _fsync_dir(sp)


def _as_store(copy_place_or_store: Any, timeout_seconds: int = 120, config_path: str | None = None) -> tuple[Any, str]:
    """Return (CopyStore, label) for either a CopyStore instance or a local path/remote string."""
    if hasattr(copy_place_or_store, "read_text") and hasattr(copy_place_or_store, "write_text_atomic"):
        label = getattr(copy_place_or_store, "root", None) or getattr(copy_place_or_store, "remote", "copy_place")
        return copy_place_or_store, str(label)
    from studio.copies import LocalCopyStore, RcloneCopyStore, _is_remote_place

    place = str(copy_place_or_store)
    store = (
        RcloneCopyStore(place, timeout_seconds, config_path=config_path)
        if _is_remote_place(place)
        else LocalCopyStore(place, timeout_seconds)
    )
    return store, place


def _format_entries_text(entries: list[dict[str, Any]]) -> str:
    return "".join(
        json.dumps(e, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
        for e in entries
    )


def sync_to_copy_place(
    host_path: Path | str,
    copy_place_or_store: Any,
    *,
    best_effort: bool = False,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Push missing checksummed entries from host_path to copy_place/store.

    If best_effort=True and the copy place is unavailable, leaves host_path untouched,
    records the pending state as 'not yet beside the copies', and returns synced=False.
    Never silently overwrites a corrupt remote file.
    """
    hp = Path(host_path)
    host_entries = read_entries(hp)
    host_sums = [e["sum"] for e in host_entries]
    store, label = _as_store(copy_place_or_store, timeout_seconds)
    now_s = _now_iso()
    prev_state = _read_sync_state(hp)
    prev_synced = set(prev_state.get("synced_sums") or [])

    # Guard sync_to_copy_place: note store.read_text MUST return None ONLY when absent
    # and raise on any read error so nothing is ever written after a read error.
    try:
        raw_remote = store.read_text(MUST_NOT_UNDO_FILENAME)
        if raw_remote is None:
            remote_entries: list[dict[str, Any]] = []
        else:
            remote_entries = parse_and_verify_bytes(
                raw_remote.encode("utf-8"),
                f"{label}/{MUST_NOT_UNDO_FILENAME}",
            )
        remote_sums = {e["sum"] for e in remote_entries}
        missing = [e for e in host_entries if e["sum"] not in remote_sums]
        if missing or raw_remote is None:
            merged = _merge_entries(remote_entries, host_entries)
            store.write_text_atomic(MUST_NOT_UNDO_FILENAME, _format_entries_text(merged))
            final_sums = [e["sum"] for e in merged]
        else:
            final_sums = sorted(remote_sums)

        _write_sync_state(
            hp,
            {
                "copy_place": label,
                "synced_sums": sorted(set(final_sums)),
                "synced_at": now_s,
                "last_attempt_at": now_s,
                "last_error": None,
            },
        )
        return {
            "ok": True,
            "synced": True,
            "pending_count": 0,
            "pending_kinds": [],
            "pushed_count": len(missing),
            "copy_place": label,
            "state": "beside_copies",
            "synced_at": now_s,
            "error": None,
        }
    except MustNotUndoError as exc:
        err_msg = " ".join(str(exc).splitlines()).strip()
        pending = [e for e in host_entries if e["sum"] not in prev_synced]
        _write_sync_state(
            hp,
            {
                "copy_place": label,
                "synced_sums": sorted(prev_synced),
                "synced_at": prev_state.get("synced_at"),
                "last_attempt_at": now_s,
                "last_error": err_msg,
            },
        )
        if best_effort:
            return {
                "ok": False,
                "synced": False,
                "pending_count": len(pending),
                "pending_kinds": [e.get("kind") for e in pending],
                "pushed_count": 0,
                "copy_place": label,
                "state": "not yet beside the copies",
                "synced_at": prev_state.get("synced_at"),
                "error": err_msg,
            }
        raise
    except Exception as exc:
        err_msg = " ".join(str(exc).splitlines()).strip() or "copy place unavailable"
        pending = [e for e in host_entries if e["sum"] not in prev_synced]
        _write_sync_state(
            hp,
            {
                "copy_place": label,
                "synced_sums": sorted(prev_synced),
                "synced_at": prev_state.get("synced_at"),
                "last_attempt_at": now_s,
                "last_error": err_msg,
            },
        )
        if best_effort:
            return {
                "ok": False,
                "synced": False,
                "pending_count": len(pending),
                "pending_kinds": [e.get("kind") for e in pending],
                "pushed_count": 0,
                "copy_place": label,
                "state": "not yet beside the copies",
                "synced_at": prev_state.get("synced_at"),
                "error": err_msg,
            }
        raise


def list_state(
    host_path: Path | str,
    copy_place_or_store: Any = None,
    *,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Report sync state between host list and copy place without mutating either."""
    hp = Path(host_path)
    try:
        host_entries = read_entries(hp)
    except MustNotUndoError as exc:
        return {
            "ok": False,
            "host_ok": False,
            "host_path": str(hp),
            "host_count": 0,
            "copy_place": str(copy_place_or_store) if copy_place_or_store else None,
            "copy_place_ok": False,
            "copy_count": None,
            "synced": False,
            "pending_count": 0,
            "pending_kinds": [],
            "state": f"host_invalid: {exc}",
            "last_synced_at": None,
            "last_error": str(exc),
        }

    sync_st = _read_sync_state(hp)
    synced_sums = set(sync_st.get("synced_sums") or [])
    copy_ok: bool | None = None
    copy_count: int | None = None
    copy_label: str | None = sync_st.get("copy_place")
    last_error: str | None = sync_st.get("last_error")

    if copy_place_or_store is not None:
        store, copy_label = _as_store(copy_place_or_store, timeout_seconds)
        try:
            raw_remote = store.read_text(MUST_NOT_UNDO_FILENAME)
            if raw_remote is None:
                copy_ok = False
                copy_count = 0
                remote_sums: set[str] = set()
            else:
                remote_entries = parse_and_verify_bytes(
                    raw_remote.encode("utf-8"),
                    f"{copy_label}/{MUST_NOT_UNDO_FILENAME}",
                )
                copy_ok = True
                copy_count = len(remote_entries)
                remote_sums = {e["sum"] for e in remote_entries}
            pending = [e for e in host_entries if e["sum"] not in remote_sums]
        except Exception as exc:
            copy_ok = False
            copy_count = None
            last_error = " ".join(str(exc).splitlines()).strip() or "copy place unavailable"
            pending = [e for e in host_entries if e["sum"] not in synced_sums]
    else:
        pending = [e for e in host_entries if e["sum"] not in synced_sums]

    synced = len(pending) == 0 and (copy_ok is not False)
    return {
        "ok": True,
        "host_ok": True,
        "host_path": str(hp),
        "host_count": len(host_entries),
        "copy_place": copy_label,
        "copy_place_ok": copy_ok,
        "copy_count": copy_count,
        "synced": synced,
        "pending_count": len(pending),
        "pending_kinds": [e.get("kind") for e in pending],
        "state": "beside_copies" if synced else "not yet beside the copies",
        "last_synced_at": sync_st.get("synced_at"),
        "last_error": last_error,
    }


def read_must_not_undo_union(
    host_path: Path | str | None,
    copy_place_or_store: Any = None,
    *,
    timeout_seconds: int = 120,
) -> tuple[list[str], list[str], dict[str, Any] | None, list[str]]:
    """Take the union of host list and copy-place list.

    Refuses (raises MustNotUndoError naming the path) when:
    - either file exists and is broken/corrupt/unreadable
    - both files are missing
    - only one place is supplied and that file is missing

    When one file is missing and the other is valid, succeeds with a clear warning.
    When both are valid but the copy place lacks entries present on the host,
    succeeds with the union and warns that the list is not whole beside the copies.
    """
    host_entries: list[dict[str, Any]] | None = None
    copy_entries: list[dict[str, Any]] | None = None
    host_label = str(host_path) if host_path is not None else "<unset>"
    copy_label = "<unset>"
    warnings: list[str] = []

    if host_path is not None and str(host_path).strip():
        hp = Path(host_path)
        host_label = str(hp)
        try:
            st_exists = hp.exists()
        except OSError as exc:
            raise MustNotUndoError(f"must_not_undo_unreadable: {host_label}") from exc
        if st_exists:
            host_entries = read_entries(hp)
        else:
            host_entries = None

    if copy_place_or_store is not None:
        store, base_label = _as_store(copy_place_or_store, timeout_seconds)
        copy_label = f"{base_label}/{MUST_NOT_UNDO_FILENAME}"
        try:
            raw_remote = store.read_text(MUST_NOT_UNDO_FILENAME)
        except Exception as exc:
            # Copy place unreadable (distinct from absent) -> always refuse restore!
            raise MustNotUndoError(f"must_not_undo_unreadable: {copy_label}: {exc}") from exc
        if raw_remote is not None:
            copy_entries = parse_and_verify_bytes(raw_remote.encode("utf-8"), copy_label)

    if host_entries is None and copy_entries is None:
        if host_path is not None and copy_place_or_store is not None:
            raise MustNotUndoError(f"must_not_undo_missing_both: {host_label}, {copy_label}")
        if host_path is not None:
            raise MustNotUndoError(f"must_not_undo_missing: {host_label}")
        raise MustNotUndoError(f"must_not_undo_missing: {copy_label}")

    if host_entries is None and copy_entries is not None:
        warnings.append(f"host list missing ({host_label}); restored from copy place")
        dels, cuts, stop = fold_entries(copy_entries)
        return dels, cuts, stop, warnings

    if copy_entries is None and host_entries is not None:
        warnings.append(f"list is not whole beside the copies ({copy_label} missing); took host list")
        dels, cuts, stop = fold_entries(host_entries)
        return dels, cuts, stop, warnings

    assert host_entries is not None and copy_entries is not None
    copy_sums = {e["sum"] for e in copy_entries}
    missing_on_copy = [e for e in host_entries if e["sum"] not in copy_sums]
    if missing_on_copy:
        warnings.append(
            f"list is not whole beside the copies ({len(missing_on_copy)} entry/entries missing); took union with host list"
        )
    dels, cuts, stop = _fold_union(host_entries, copy_entries)
    return dels, cuts, stop, warnings


def remember(
    kind: str,
    number: str,
    at: str | datetime,
    *,
    host_path: Path | str | None = None,
    copy_place: str | Path | None = None,
    settings_path: str | Path | None = None,
) -> dict[str, Any]:
    """Record one checksummed must-not-undo entry (IDs and timestamp only, never names).

    If host_path is given, writes to host disk first, then pushes to copy_place (best effort).
    If only copy_place (or settings_path) is given, writes the checksummed line directly there.
    """
    norm = _normalize_entry({"kind": kind, "number": number, "at": at})
    settings_obj: dict[str, Any] | None = None
    if settings_path is not None and copy_place is None:
        from studio.copies import load_settings

        settings_obj = load_settings(settings_path)
        copy_place = settings_obj["copy_place"]
        if host_path is None and settings_obj.get("must_not_undo_path"):
            host_path = settings_obj["must_not_undo_path"]

    if host_path is not None:
        hp = Path(host_path)
        if not hp.exists():
            init_must_not_undo(hp, at=norm.get("at"))
        rec = append_must_not_undo(hp, norm)
        if settings_obj is not None:
            from studio.copies import make_store

            try:
                target_store = make_store(settings_obj)
            except Exception as exc:
                err_msg = " ".join(str(exc).splitlines()).strip() or "copy place unavailable"
                prev_state = _read_sync_state(hp)
                _write_sync_state(
                    hp,
                    {
                        "copy_place": str(copy_place),
                        "synced_sums": sorted(set(prev_state.get("synced_sums") or [])),
                        "synced_at": prev_state.get("synced_at"),
                        "last_attempt_at": _now_iso(),
                        "last_error": err_msg,
                    },
                )
            else:
                sync_to_copy_place(hp, target_store, best_effort=True)
        elif copy_place is not None:
            sync_to_copy_place(hp, copy_place, best_effort=True)
        return rec

    if settings_obj is not None:
        from studio.copies import make_store

        store, label = _as_store(make_store(settings_obj))
    else:
        if copy_place is None:
            raise ValueError("host_path, copy_place, or settings_path is required")
        store, label = _as_store(copy_place)
    raw = store.read_text(MUST_NOT_UNDO_FILENAME)
    if raw is None:
        entries: list[dict[str, Any]] = []
        begin_rec = _normalize_entry({"kind": "begin", "at": norm.get("at")})
        begin_rec["sum"] = _mnu_line_sum(begin_rec)
        entries.append(begin_rec)
    else:
        entries = parse_and_verify_bytes(raw.encode("utf-8"), f"{label}/{MUST_NOT_UNDO_FILENAME}")
    rec = dict(norm)
    rec["sum"] = _mnu_line_sum(rec)
    if rec["sum"] not in {e["sum"] for e in entries}:
        entries.append(rec)
        store.write_text_atomic(MUST_NOT_UNDO_FILENAME, _format_entries_text(entries))
    return rec
