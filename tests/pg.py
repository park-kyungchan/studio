"""A throwaway PostgreSQL 17 for the tests that need a real one.

DATABASE_URL (the hosted job) wins. Else the programs in tests/pg17.tar.xz (built from the pinned image by ci/pg17; never pushed)
start a cluster in a temporary directory, reached by its socket only, without a network port. Without either the test FAILS;
a skipped database test would look like a passed one.
"""

import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = ROOT / "tests" / "pg17.tar.xz"


class Cluster:
    """start() gives a DSN of a superuser; stop() leaves nothing behind."""

    def __init__(self) -> None:
        self.dir: str | None = None
        self.dsn = os.environ.get("DATABASE_URL", "")

    def _run(self, *argv: str) -> None:
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": str(self.home / "so")}
        # PostgreSQL refuses root. The place of the tests has no second user, so root goes in without a number of its own and is seen as nobody.
        other = ["unshare", "--user"] if os.getuid() == 0 else []
        done = subprocess.run([*other, str(self.home / "usr/lib/postgresql/17/bin" / argv[0]), *argv[1:]], env=env,
                              cwd=self.dir, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=120)
        if done.returncode:
            raise RuntimeError(f"{argv[0]}: {done.stdout.decode(errors='replace')[-2000:]}")

    def start(self) -> str:
        if self.dsn:
            return self.dsn
        if not PROGRAMS.is_file():
            raise RuntimeError("no PostgreSQL: set DATABASE_URL or run ci/pg17 to make tests/pg17.tar.xz")
        self.dir = tempfile.mkdtemp(prefix="studio-pg-")
        self.home = Path(self.dir) / "pg17"
        with tarfile.open(PROGRAMS) as programs:
            programs.extractall(self.dir, filter="data")
        for name in ("data", "run"):
            (Path(self.dir) / name).mkdir(mode=0o700)
        self._run("initdb", "-D", f"{self.dir}/data", "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-sync")
        self._run("pg_ctl", "-D", f"{self.dir}/data", "-w", "-l", f"{self.dir}/log", "-o",
                  f"-c listen_addresses='' -c unix_socket_directories={self.dir}/run", "start")
        self.dsn = f"postgres://postgres@/postgres?host={self.dir}/run"
        return self.dsn

    def set_clock(self, ts: str | None) -> None:
        """Set or clear the superuser-only test clock (app.test_clock) for tests."""
        from studio import db

        if not self.dsn:
            raise RuntimeError("cluster not started")
        with db.connect(self.dsn) as conn:
            if ts is None:
                conn.execute(
                    "INSERT INTO app.test_clock(id, enabled, now_at) VALUES (true, false, NULL) "
                    "ON CONFLICT (id) DO UPDATE SET enabled = false, now_at = NULL"
                )
            else:
                conn.execute(
                    "INSERT INTO app.test_clock(id, enabled, now_at) VALUES (true, true, $1::timestamptz) "
                    "ON CONFLICT (id) DO UPDATE SET enabled = true, now_at = EXCLUDED.now_at",
                    [ts],
                )

    def set_deletion_open(self, enabled: bool) -> None:
        """Test-only switch controlling deletion_open in app.test_clock (default false)."""
        from studio import db

        if not self.dsn:
            raise RuntimeError("cluster not started")
        with db.connect(self.dsn) as conn:
            conn.execute(
                "INSERT INTO app.test_clock(id, deletion_open) VALUES (true, $1) "
                "ON CONFLICT (id) DO UPDATE SET deletion_open = EXCLUDED.deletion_open",
                [bool(enabled)],
            )

    def stop(self) -> None:
        if self.dir:
            try:
                self._run("pg_ctl", "-D", f"{self.dir}/data", "-m", "immediate", "-w", "stop")
            finally:
                shutil.rmtree(self.dir, ignore_errors=True)
                self.dir = None
