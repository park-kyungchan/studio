"""Load the invented academy fixture into the PostgreSQL app schema."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlparse, urlunparse

from studio import db

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_002 = REPO_ROOT / "db" / "migrations" / "002_van.sql"
DEFAULT_ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"


def apply_migration(admin_dsn: str, migration_path: Path | str | None = None) -> None:
    """Apply db/migrations/002_van.sql idempotently, refusing frozen edits or older versions."""
    mp = Path(migration_path) if migration_path is not None else MIGRATION_002
    raw = mp.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    sql = raw.decode("utf-8")
    with db.connect(admin_dsn) as conn:
        exists = conn.one("SELECT to_regclass('app.applied_migration')")[0]
        if exists is not None:
            newer = conn.one("SELECT name FROM app.applied_migration WHERE name > '002_van.sql' ORDER BY name DESC LIMIT 1")
            if newer is not None:
                raise RuntimeError(f"migration_order_refused: newer migration {newer[0]} already applied")
            cols = {
                r[0]
                for r in conn.query(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'app' AND table_name = 'applied_migration'"
                )
            }
            if "sha256" in cols:
                frozen = conn.one("SELECT sha256 FROM app.applied_migration WHERE name = '002_van.sql'")
                if frozen and frozen[0] and frozen[0] != sha:
                    raise RuntimeError("schema_frozen_mismatch: 002_van.sql differs from frozen sha256")
        conn.exec_script(sql)


def service_dsn_from_admin(admin_dsn: str, user: str = "studio_app", password: str = "") -> str:
    """Build a DSN for the restricted studio_app login on the same cluster."""
    u = urlparse(admin_dsn)
    if password:
        netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{u.hostname or ''}"
    else:
        netloc = f"{quote(user, safe='')}@{u.hostname or ''}"
    if u.port:
        netloc += f":{u.port}"
    return urlunparse((u.scheme, netloc, u.path, u.params, u.query, u.fragment))


def truncate_app_data(conn: db.PGConn) -> None:
    """Remove all data rows from app tables while keeping applied_migration."""
    conn.execute(
        """
        TRUNCATE TABLE
          app.must_not_undo_log,
          app.access_record,
          app.host_word,
          app.stop,
          app.child_alias,
          app.short_name,
          app.day_record,
          app.open_choice,
          app.arrival,
          app.enrolment_term,
          app.enrolment,
          app.driver_known,
          app.issue_text,
          app.issue_entry,
          app.list_issue,
          app.day_change,
          app.run_day,
          app.usual_ride,
          app.usual_run,
          app.press_private,
          app.press,
          app.day_version,
          app.closed_day,
          app.weekday_state,
          app.period_span,
          app.period,
          app.vehicle,
          app.place,
          app.child_guardian_log,
          app.child_guardian,
          app.guardian,
          app.child,
          app.role_grant,
          app.device,
          app.login,
          app.person_profile,
          app.person,
          app.generation
        RESTART IDENTITY CASCADE
        """
    )


def test_cookie_hash(device_id: str) -> str:
    """Deterministic 64-hex test cookie hash for fixture devices loaded by tests."""
    return hashlib.sha256(f"test-cookie:{device_id}".encode("utf-8")).hexdigest()


def test_device_cookies(admin_dsn: str) -> dict[str, str]:
    """Read {device_id: cookie_hash_hex} for all devices currently in app.device."""
    with db.connect(admin_dsn) as conn:
        return {
            dev_id: ch_hex
            for dev_id, ch_hex in conn.query(
                "SELECT id, encode(cookie_hash, 'hex') FROM app.device WHERE cookie_hash IS NOT NULL"
            )
        }


def seed_test_device_sessions(admin_dsn: str) -> dict[str, str]:
    """Ensure test fixture devices have cookie_hash and active device_session rows."""
    cookies: dict[str, str] = {}
    with db.connect(admin_dsn) as conn, conn.tx():
        rows = conn.query("SELECT id, state, encode(cookie_hash, 'hex') FROM app.device ORDER BY id")
        for dev_id, state, existing_hex in rows:
            ch = existing_hex or test_cookie_hash(dev_id)
            cookies[dev_id] = ch
            if not existing_hex:
                conn.execute(
                    "UPDATE app.device SET cookie_hash = decode($2, 'hex'), "
                    "session_expires_at = COALESCE(session_expires_at, '2099-12-31T23:59:59Z'::timestamptz) "
                    "WHERE id = $1",
                    [dev_id, ch],
                )
            if state == "approved":
                conn.execute(
                    "INSERT INTO app.device_session(device_id, opened_at, last_seen, expires_at, ended_at) "
                    "VALUES ($1, '2020-01-01T00:00:00Z'::timestamptz, '2020-01-01T00:00:00Z'::timestamptz, "
                    "'2099-12-31T23:59:59Z'::timestamptz, NULL) "
                    "ON CONFLICT (device_id) DO NOTHING",
                    [dev_id],
                )
    return cookies


def load_academy(
    admin_dsn: str,
    academy: dict[str, Any] | None = None,
    *,
    clear: bool = True,
) -> str:
    """Load academy JSON into app tables via studio.first_load and return the studio_app DSN."""
    from studio import first_load

    if academy is None:
        academy = json.loads(DEFAULT_ACADEMY_PATH.read_text(encoding="utf-8"))

    if clear:
        with db.connect(admin_dsn) as conn:
            with conn.tx():
                truncate_app_data(conn)

    first_load.load_data(
        admin_dsn,
        academy,
        force_draft=False,
        record_manifest=False,
        skip_check=True,
    )
    seed_test_device_sessions(admin_dsn)
    return service_dsn_from_admin(admin_dsn)


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        raise SystemExit("usage: python3 -m tests.load_academy <admin_dsn> [academy.json]")
    dsn = sys.argv[1]
    apply_migration(dsn)
    ac = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")) if len(sys.argv) > 2 else None
    print(load_academy(dsn, ac))
