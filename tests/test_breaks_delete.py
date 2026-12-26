import hashlib
import io
import os
import signal
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from studio import cli as climod
from studio import db as dbmod


def _write_blob(fdir: Path, data: bytes) -> tuple[str, Path]:
    sha = hashlib.sha256(data).hexdigest()
    p = fdir / sha[:2] / sha
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    p.write_bytes(data)
    os.chmod(p, 0o600)
    return sha, p


class DeleteAndInterruptedImportBreakTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="studio_breaks_del_")
        self.root = Path(self.tmp.name)
        self.fdir = self.root / "files"
        self.fdir.mkdir(mode=0o700)
        self.env = {"STUDIO_FILES": str(self.fdir), "DATABASE_URL": "postgres://127.0.0.1/y"}
        self.imp1 = "00000000-0000-0000-0000-000000000001"
        self.imp2 = "00000000-0000-0000-0000-000000000002"

    def tearDown(self):
        self.tmp.cleanup()

    # studio/cli.py:168-173 — breaks README.md:18,23 promise that destroy deletes unreferenced originals, vacuums raw tables, and reports what happened when unlink fails with OSError after DB commit
    def test_01_destroy_unlink_oserror_leaves_remaining_blobs_and_skips_vacuum(self):
        sha1, p1 = _write_blob(self.fdir, b"child,fee\n\xea\xb9\x80\xea\xb0\x80\xeb\x82\x98,185000\n")
        sha2, p2 = _write_blob(self.fdir, b"child,fee\n\xec\x9d\xb4\xeb\x8b\xa4\xeb\x9d\xbc,92500\n")
        ordered = sorted([sha1, sha2])
        first_p = self.fdir / ordered[0][:2] / ordered[0]
        second_p = self.fdir / ordered[1][:2] / ordered[1]
        vacuums: list[str] = []
        committed = False

        class _Conn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self):
                nonlocal committed
                yield self
                committed = True
            def execute(self, sql, params=None):
                if sql.startswith("VACUUM "):
                    vacuums.append(sql)
            def one(self, sql, params=None):
                if "raw.orphan_blobs" in sql: return (list(params[0]),)
                return ({"import_id": params[0], "unreferenced_sha256s": ordered},)

        real_unlink = Path.unlink
        def fail_first(path_self: Path, missing_ok: bool = False):
            if path_self == first_p:
                raise PermissionError(13, "Permission denied", str(path_self))
            return real_unlink(path_self, missing_ok=missing_ok)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(climod, "connect", return_value=_Conn()), \
             mock.patch.object(Path, "unlink", autospec=True, side_effect=fail_first), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = climod.main(["destroy", self.imp1])

        self.assertTrue(committed)
        self.assertEqual(rc, 1)
        # The second deletable blob must not be abandoned just because the first unlink failed.
        self.assertFalse(
            second_p.exists(),
            f"destroy aborted on first OSError after DB commit and left deletable blob behind: {second_p}",
        )
        self.assertEqual(len(vacuums), len(climod._RAW_TABLES), "destroy skipped VACUUM after DB commit")
        self.assertTrue(out.getvalue().strip(), "destroy emitted no report of removed vs remaining blobs")

    # studio/cli.py:168-176,257-258 — breaks README.md:23 promise that destroy truthfully reports deletion/vacuum state when SIGTERM/SIGINT interrupts unlink after DB commit
    def test_02_destroy_sigterm_mid_unlink_exits_silently_after_db_commit(self):
        sha1, _ = _write_blob(self.fdir, b"child,fee\n\xeb\xb0\x95\xeb\xa7\x88\xeb\xb0\x94,110000\n")
        sha2, _ = _write_blob(self.fdir, b"child,fee\n\xec\xb5\x9c\xec\x82\xac\xec\x95\x84,120000\n")
        ordered = sorted([sha1, sha2])
        first_p = self.fdir / ordered[0][:2] / ordered[0]
        second_p = self.fdir / ordered[1][:2] / ordered[1]
        vacuums: list[str] = []
        committed = False

        class _Conn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self):
                nonlocal committed
                yield self
                committed = True
            def execute(self, sql, params=None):
                if sql.startswith("VACUUM "):
                    vacuums.append(sql)
            def one(self, sql, params=None):
                if "raw.orphan_blobs" in sql: return (list(params[0]),)
                return ({"import_id": params[0], "unreferenced_sha256s": ordered},)

        real_unlink = Path.unlink
        def term_after_first(path_self: Path, missing_ok: bool = False):
            res = real_unlink(path_self, missing_ok=missing_ok)
            if path_self == first_p:
                os.kill(os.getpid(), signal.SIGTERM)
            return res

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(climod, "connect", return_value=_Conn()), \
             mock.patch.object(Path, "unlink", autospec=True, side_effect=term_after_first), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            with self.assertRaises(SystemExit) as se:
                climod.main(["destroy", self.imp1])

        self.assertTrue(committed)
        self.assertEqual(se.exception.code, 143)
        self.assertTrue(second_p.exists())
        self.assertTrue(
            bool(out.getvalue().strip() or err.getvalue().strip()),
            "destroy exited silently after committing DB deletion while leaving blobs on disk and skipping VACUUM",
        )

    # studio/cli.py:163-175 — breaks README.md:23 promise that destroy holds the advisory lock through unlink and never deletes an original referenced by another import
    def test_03_destroy_unlinks_shared_blob_after_db_drop_releases_advisory_lock(self):
        data = b"child,phone\n\xea\xb9\x80\xea\xb0\x80\xeb\x82\x98,010-0000-1111\n"
        sha, blob = _write_blob(self.fdir, data)
        in_dir = self.root / "new_import"
        in_dir.mkdir()
        (in_dir / "roster.csv").write_bytes(data)

        # Simulate PostgreSQL releasing destroy's session advisory lock when the backend drops.
        lock_state = {"destroy_holds": False, "db_dropped": False}
        referenced_shas: set[str] = {sha}

        class _DestroyConn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self):
                yield self
                referenced_shas.discard(sha)
            def execute(self, sql, params=None):
                if "pg_advisory_lock(" in sql:
                    lock_state["destroy_holds"] = True
                elif "pg_advisory_unlock(" in sql:
                    lock_state["destroy_holds"] = False
                elif lock_state["db_dropped"] and ("SET lock_timeout" in sql or "VACUUM " in sql):
                    raise dbmod.PGError("08006", "unexpected EOF")
            def one(self, sql, params=None):
                if "raw.destroy_import" in sql:
                    return ({"import_id": params[0], "unreferenced_sha256s": [sha]},)
                return (None,)

        imp2 = self.imp2
        class _IntakeConn:
            def __init__(self):
                self.pending_shas: set[str] = set()
            def execute(self, sql, params=None):
                if "pg_advisory_xact_lock_shared(" in sql:
                    assert not lock_state["destroy_holds"], "intake must block while destroy holds lock"
                if "raw.add_file(" in sql and params:
                    self.pending_shas.add(params[2])
            def one(self, sql, params=None):
                if "raw.open_import" in sql:
                    return (imp2,)
                if "raw.add_file(" in sql:
                    self.pending_shas.add(params[2])
                    return (1,)
                return (1, 0)

        @contextmanager
        def _fake_intake_tx(_role):
            c = _IntakeConn()
            yield c
            referenced_shas.update(c.pending_shas)

        real_exists = Path.exists
        injected = False
        def drop_and_intake_before_unlink(path_self: Path):
            nonlocal injected
            res = real_exists(path_self)
            if not injected and path_self == blob:
                injected = True
                # Backend drops -> Postgres automatically releases session advisory lock.
                lock_state["db_dropped"] = True
                lock_state["destroy_holds"] = False
                with mock.patch.object(climod, "_tx", side_effect=_fake_intake_tx), \
                     mock.patch("sys.stdout", io.StringIO()):
                    rc_in = climod.main(["intake", str(in_dir), "--json"])
                self.assertEqual(rc_in, 0)
            return res

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(climod, "connect", return_value=_DestroyConn()), \
             mock.patch.object(Path, "exists", autospec=True, side_effect=drop_and_intake_before_unlink), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            climod.main(["destroy", self.imp1])

        # The new committed import references sha; destroy must not have unlinked its blob.
        self.assertIn(sha, referenced_shas)
        self.assertTrue(
            blob.exists(),
            "destroy unlinked an original blob after losing its DB session lock even though a new import now references it",
        )

    # studio/cli.py:39,176 — breaks README.md:23 promise that PGError during post-destroy VACUUM marks tables in not_vacuumed with a stderr warning
    def test_04_vacuum_raw_set_lock_timeout_unhandled_drops_report_and_warning(self):
        sha, blob = _write_blob(self.fdir, b"child,fee\n\xec\xa0\x95\xec\x95\x84\xec\x9e\x90,200000\n")

        class _DropAtVacuumConn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self):
                yield self
            def execute(self, sql, params=None):
                if sql == "SET lock_timeout = '3s'":
                    raise dbmod.PGError("08006", "unexpected EOF")
            def one(self, sql, params=None):
                if "raw.orphan_blobs" in sql: return (list(params[0]),)
                return ({"import_id": params[0], "unreferenced_sha256s": [sha]},)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(climod, "connect", return_value=_DropAtVacuumConn()), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = climod.main(["destroy", self.imp1])

        self.assertFalse(blob.exists())
        self.assertTrue(
            out.getvalue().strip(),
            f"destroy exited {rc} with no JSON report after already deleting DB row and blob (stderr={err.getvalue()!r})",
        )
        self.assertIn("VACUUM", err.getvalue())

    # studio/cli.py:112,134-138 — breaks README.md:23 promise that only aborted or cut imports leave unreferenced originals on disk (a succeeded intake must not report a stored blob as not_kept)
    def test_05_intake_savepoint_fallback_failure_commits_orphan_blob_as_not_kept(self):
        in_dir = self.root / "disk_full_pg"
        in_dir.mkdir()
        src = in_dir / "roster.csv"
        src.write_text("이름,금액\n김가나,185000\n", encoding="utf-8")
        sha = hashlib.sha256(src.read_bytes()).hexdigest()
        blob = self.fdir / sha[:2] / sha
        recorded_files: list[str] = []
        not_kept_rows: list[str] = []

        imp1 = self.imp1
        class _DiskFullFileConn:
            def execute(self, sql, params=None):
                if "raw.add_file(" in sql:
                    raise dbmod.PGError("53100", "could not extend file: No space left on device")
                if "raw.add_not_kept(" in sql:
                    not_kept_rows.append(params[1])
            def one(self, sql, params=None):
                if "raw.open_import" in sql:
                    return (imp1,)
                if "raw.add_file(" in sql:
                    raise dbmod.PGError("53100", "could not extend file: No space left on device")
                if "pg_try_advisory_xact_lock" in sql: return (True,)
                if "raw.orphan_blobs" in sql: return (list(params[0]),)
                return (0, 0)

        @contextmanager
        def _tx(_role):
            yield _DiskFullFileConn()

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(climod, "_tx", side_effect=_tx), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = climod.main(["intake", str(in_dir), "--json"])

        self.assertEqual(rc, 0)
        self.assertEqual(not_kept_rows, ["roster.csv"])
        self.assertEqual(recorded_files, [])
        # A committed import exiting 0 must not leave an unreferenced blob on disk for a file it reported as not_kept.
        self.assertFalse(
            blob.exists(),
            f"intake exited 0 reporting roster.csv as not_kept, yet left its blob orphaned at {blob}",
        )

    # studio/cli.py:141-142 — breaks README.md:28 promise that intake truthfully reports outcome (must not exit 1 without import_id after COMMIT succeeded)
    def test_06_intake_post_commit_count_failure_reports_error_without_import_id(self):
        in_dir = self.root / "post_commit_drop"
        in_dir.mkdir()
        (in_dir / "roster.csv").write_text("이름,금액\n이다라,92500\n", encoding="utf-8")
        committed = False

        imp1 = self.imp1
        class _WriteConn:
            def execute(self, sql, params=None): pass
            def one(self, sql, params=None):
                if "raw.open_import" in sql:
                    return (imp1,)
                if "raw.add_file(" in sql or "raw.add_sheet(" in sql:
                    return (1,)
                return (None,)

        @contextmanager
        def _tx(role):
            nonlocal committed
            if role == "studio_intake_writer":
                yield _WriteConn()
                committed = True
            else:
                raise dbmod.PGError("08006", "unexpected EOF")

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(climod, "_tx", side_effect=_tx), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = climod.main(["intake", str(in_dir), "--json"])

        self.assertTrue(committed)
        self.assertEqual(
            rc,
            0,
            f"intake already committed {self.imp1} yet exited {rc} without printing import_id (stderr={err.getvalue()!r})",
        )
        self.assertIn(self.imp1, out.getvalue())


if __name__ == "__main__":
    unittest.main()
