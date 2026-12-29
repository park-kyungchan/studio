"""H33 deciding-case tests for studio/copies.py.

Uses real PostgreSQL 17 from tests/pg.py, throwaway GPG keys in a temp
GNUPGHOME, and a local directory copy place. Never touches /var/lib/studio,
the real container, a real remote, or any host GPG key.
"""

from __future__ import annotations

import gzip
import hashlib
import collections
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from studio import db
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
STUDIO_LOCK = 8374619201
KST = timezone(timedelta(hours=9))


def _make_gpg_home(base: Path, name: str = "gpg") -> Path:
    home = base / name
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def _gpg_env(home: Path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GNUPGHOME": str(home), "LC_ALL": "C"}


def _gen_throwaway_key(
    home: Path,
    email: str = "copy-test@example.invalid",
    expire: str = "30d",
) -> tuple[Path, str]:
    spec = (
        "%no-protection\n"
        "Key-Type: eddsa\n"
        "Key-Curve: ed25519\n"
        "Key-Usage: sign\n"
        "Subkey-Type: ecdh\n"
        "Subkey-Curve: cv25519\n"
        "Subkey-Usage: encrypt\n"
        f"Name-Real: {email.split('@', 1)[0]}\n"
        f"Name-Email: {email}\n"
        f"Expire-Date: {expire}\n"
        "%commit\n"
    )
    res = subprocess.run(
        ["gpg", "--batch", "--gen-key"],
        input=spec.encode(),
        env=_gpg_env(home),
        capture_output=True,
        timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(f"gpg gen-key failed: {res.stderr.decode(errors='replace')}")
    pub_res = subprocess.run(
        ["gpg", "--batch", "--armor", "--export", email],
        env=_gpg_env(home),
        capture_output=True,
        timeout=15,
    )
    if pub_res.returncode != 0 or not pub_res.stdout:
        raise RuntimeError(f"gpg export failed: {pub_res.stderr.decode(errors='replace')}")
    pub_path = home / f"{email.split('@', 1)[0]}.pub"
    pub_path.write_bytes(pub_res.stdout)
    os.chmod(pub_path, 0o600)

    fpr_res = subprocess.run(
        ["gpg", "--batch", "--with-colons", "--list-keys", email],
        env=_gpg_env(home),
        capture_output=True,
        timeout=15,
    )
    fpr = ""
    for line in fpr_res.stdout.decode(errors="replace").splitlines():
        if line.startswith("fpr:"):
            fpr = line.split(":")[9]
            break
    return pub_path, fpr


def _extract_session_key(home: Path, archive: Path) -> str:
    res = subprocess.run(
        ["gpg", "--batch", "--show-session-key", "--output", os.devnull, "--decrypt", str(archive)],
        env=_gpg_env(home),
        capture_output=True,
        timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(f"show-session-key failed: {res.stderr.decode(errors='replace')}")
    for line in res.stderr.decode(errors="replace").splitlines():
        if "session key:" in line:
            return line.split("session key:", 1)[1].strip().strip("'\"")
    raise RuntimeError("session key not found in gpg output")


def _export_secret_key(home: Path, email: str, dst: Path) -> Path:
    res = subprocess.run(
        ["gpg", "--batch", "--armor", "--export-secret-keys", email],
        env=_gpg_env(home),
        capture_output=True,
        timeout=15,
    )
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError("export-secret-keys failed")
    dst.write_bytes(res.stdout)
    os.chmod(dst, 0o600)
    return dst


def _cluster_env(cluster: Cluster) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C",
        "LD_LIBRARY_PATH": str(cluster.home / "so"),
    }


def _cluster_bin(cluster: Cluster, name: str) -> str:
    return str(cluster.home / "usr/lib/postgresql/17/bin" / name)


class LocalPGContainer:
    """Drop-in replacement for DockerContainer backed by a tests/pg.py Cluster."""

    def __init__(self, clusters: dict[str, Cluster], *, dump_delay: float = 0.0) -> None:
        self.clusters = clusters
        self.dump_delay = dump_delay
        self.calls: list[list[str]] = []

    def _cluster(self, container: str) -> Cluster:
        if container not in self.clusters:
            raise RuntimeError(f"unknown test container: {container}")
        return self.clusters[container]

    def _cmd(self, container: str, binary: str, args: list[str]) -> tuple[list[str], dict[str, str]]:
        cl = self._cluster(container)
        sock_dir = f"{cl.dir}/run"
        mapped: list[str] = []
        skip_next = False
        for i, tok in enumerate(args):
            if skip_next:
                skip_next = False
                continue
            if tok == "-h" and i + 1 < len(args):
                mapped.extend(["-h", sock_dir])
                skip_next = True
            else:
                mapped.append(tok)
        argv = [_cluster_bin(cl, binary), *mapped]
        self.calls.append(argv)
        return argv, _cluster_env(cl)

    def spawn_pg_dump(
        self,
        container: str,
        user: str,
        dbname: str,
        socket_dir: str,
        snapshot: str | None = None,
    ) -> subprocess.Popen[bytes]:
        if self.dump_delay:
            time.sleep(self.dump_delay)
        args = ["-Fc", "-h", socket_dir, "-U", user, "-d", dbname]
        if snapshot:
            args.append(f"--snapshot={snapshot}")
        argv, env = self._cmd(container, "pg_dump", args)
        return subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def spawn_pg_restore(
        self,
        container: str,
        user: str,
        dbname: str,
        socket_dir: str,
    ) -> subprocess.Popen[bytes]:
        args = ["-Fc", "--exit-on-error", "-h", socket_dir, "-U", user, "-d", dbname]
        argv, env = self._cmd(container, "pg_restore", args)
        return subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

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
        args = ["-X", "-q", "-h", socket_dir, "-U", user, "-d", dbname]
        if tuples_only:
            args.extend(["-t", "-A"])
        if on_error_stop:
            args.extend(["-v", "ON_ERROR_STOP=1"])
        argv, env = self._cmd(container, "psql", args)
        return subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_encrypted_tar_with_member(
    pub_key: Path,
    gpg_home: Path,
    dst: Path,
    add_fn,
) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        add_fn(tf)
        manifest = json.dumps({"version": 1, "entries": [], "counts": {}}).encode()
        mi = tarfile.TarInfo("manifest.json")
        mi.size = len(manifest)
        tf.addfile(mi, io.BytesIO(manifest))
    gz = gzip.compress(buf.getvalue())
    env = _gpg_env(gpg_home)
    subprocess.run(
        ["gpg", "--batch", "--import", str(pub_key)],
        env=env,
        capture_output=True,
        check=True,
    )
    enc = subprocess.run(
        [
            "gpg",
            "--batch",
            "--trust-model",
            "always",
            "--compress-algo",
            "none",
            "--encrypt",
            "-r",
            "copy-test@example.invalid",
        ],
        input=gz,
        env=env,
        capture_output=True,
        check=True,
    )
    dst.write_bytes(enc.stdout)
    (dst.parent / f"{dst.name}.sha256").write_text(f"{_sha256_file(dst)}  {dst.name}\n", encoding="utf-8")
    return dst


def _seed_files(data_dir: Path) -> None:
    files_dir = data_dir / "files" / "ab"
    inbox_dir = data_dir / "inbox" / "batch1"
    files_dir.mkdir(parents=True, exist_ok=True)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "sample1.txt").write_text("누리 010-0000-0001 햇살초 정문\n", encoding="utf-8")
    (inbox_dir / "list.csv").write_text("name,phone\n다솔,010-0000-0002\n", encoding="utf-8")


class TestCopies(unittest.TestCase):
    """All deciding cases for studio.copies."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="studio-copies-test-"))
        self.gpg_root = Path(tempfile.mkdtemp(prefix="sg-", dir="/tmp"))
        os.chmod(self.gpg_root, 0o700)
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(mode=0o700)
        _seed_files(self.data_dir)
        self.copy_place = self.tmp / "copies"
        self.copy_place.mkdir(mode=0o700)
        self.work_dir = self.tmp / "work"
        self.work_dir.mkdir(mode=0o700)
        self.gpg_home = _make_gpg_home(self.gpg_root, "o")
        self.pub_key, self.fpr = _gen_throwaway_key(self.gpg_home)
        self.host_mnu = self.tmp / "host-must-not-undo.jsonl"
        from studio.undo_list import init_must_not_undo
        init_must_not_undo(self.host_mnu)
        self.settings_path = self.tmp / "settings.json"
        self.settings = {
            "data_dir": str(self.data_dir),
            "container": "src-pg",
            "copy_place": str(self.copy_place),
            "recipients": [str(self.pub_key)],
            "work_dir": str(self.work_dir),
            "must_not_undo_path": str(self.host_mnu),
            "db_user": "postgres",
            "db_name": "postgres",
        }
        self.settings_path.write_text(json.dumps(self.settings), encoding="utf-8")
        self.src_cluster = Cluster()
        self.dst_cluster: Cluster | None = None
        self.src_dsn = self.src_cluster.start()
        apply_migration(self.src_dsn)
        self.service_dsn = load_academy(self.src_dsn)
        self.clusters = {"src-pg": self.src_cluster}
        self.runner = LocalPGContainer(self.clusters)

    def tearDown(self) -> None:
        if self.dst_cluster is not None:
            self.dst_cluster.stop()
        self.src_cluster.stop()
        shutil.rmtree(self.gpg_root, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_dst(self) -> str:
        self.dst_cluster = Cluster()
        dsn = self.dst_cluster.start()
        self.clusters["dst-pg"] = self.dst_cluster
        return dsn

    def _copies_mod(self):
        from studio import copies

        return copies

    def _list_archives(self) -> list[Path]:
        copies = self._copies_mod()
        return sorted(
            p
            for p in self.copy_place.iterdir()
            if p.is_file() and copies.ARCHIVE_RE.match(p.name)
        )

    def test_01_make_and_restore_invented_academy_byte_for_byte(self) -> None:
        copies = self._copies_mod()
        # Read one day from source before backup
        svc_src = StoreService(self.service_dsn, device_cookies=test_device_cookies(self.src_dsn))
        try:
            st_src, day_src = svc_src.request("phone", "GET", "/api/day/2027-01-11", role="head")
        finally:
            svc_src.close()
        self.assertEqual(st_src, 200)

        res = copies.make_copy(copies.load_settings(self.settings_path), runner=self.runner)
        self.assertTrue(res["ok"])
        self.assertEqual(res["verified"], True)
        archives = self._list_archives()
        self.assertEqual(len(archives), 2)
        db_arch = Path(self.copy_place) / res["archive"]
        files_arch = Path(self.copy_place) / res["files_archive"]
        # Name says only time, number, and kind (no academy/host/child info)
        self.assertRegex(db_arch.name, r"^\d{8}T\d{6}Z-\d{6}-db\.tar\.(zst|gz)\.gpg$")
        self.assertRegex(files_arch.name, r"^\d{8}T\d{6}Z-\d{6}-files\.tar\.(zst|gz)\.gpg$")

        dst_dsn = self._start_dst()
        into = self.tmp / "restored"
        restore_res = copies.restore_copy(
            copies.load_settings(self.settings_path),
            str(db_arch),
            files_archive=str(files_arch),
            into=into,
            container="dst-pg",
            gnupghome=self.gpg_home,
            runner=self.runner,
        )
        self.assertTrue(restore_res["ok"])
        self.assertTrue(restore_res["counts_match"])
        self.assertEqual(restore_res["archive_counts"], restore_res["restored_counts"])
        self.assertEqual(restore_res["restored_counts"]["children"], 46)
        self.assertEqual(restore_res["restored_counts"]["files"], 1)
        self.assertEqual(restore_res["restored_counts"]["inbox_files"], 1)

        # Files restored with identical content
        self.assertEqual(
            (into / "files" / "ab" / "sample1.txt").read_bytes(),
            (self.data_dir / "files" / "ab" / "sample1.txt").read_bytes(),
        )
        self.assertEqual(
            (into / "inbox" / "batch1" / "list.csv").read_bytes(),
            (self.data_dir / "inbox" / "batch1" / "list.csv").read_bytes(),
        )

        # Re-approve phone after host_restore_begins (restore always resets devices to waiting),
        # then verify the service's own reading of one day is equal byte for byte.
        from studio.app_host import host_device_approve
        from tests.load_academy import service_dsn_from_admin

        ast, _ = host_device_approve(dst_dsn, "phone")
        self.assertEqual(ast, 200)
        svc_dst = StoreService(service_dsn_from_admin(dst_dsn), device_cookies=test_device_cookies(dst_dsn))
        try:
            st_dst, day_dst = svc_dst.request("phone", "GET", "/api/day/2027-01-11", role="head")
        finally:
            svc_dst.close()
        self.assertEqual(st_dst, 200)
        # host_restore_begins intentionally bumps generation (gen: 1 -> 2) to invalidate pre-restore presses;
        # every other field of the restored day must match byte for byte.
        self.assertEqual(day_dst["gen"], day_src["gen"] + 1)
        day_dst_cmp = dict(day_dst, gen=day_src["gen"])
        self.assertEqual(
            json.dumps(day_src, ensure_ascii=False, sort_keys=True),
            json.dumps(day_dst_cmp, ensure_ascii=False, sort_keys=True),
        )

    def test_02_no_invented_name_in_archive_workdir_log_or_proc(self) -> None:
        copies = self._copies_mod()
        academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        secrets_to_check = [
            c["label"] for c in academy["children"][:10]
        ] + [
            g["phone"] for g in academy["guardians"][:5]
        ] + ["햇살초 정문", "다솔·가온 어머니"]
        secret_bytes = [s.encode("utf-8") for s in secrets_to_check]

        seen_workdir_blobs: list[bytes] = []
        seen_cmdlines: list[str] = []
        stop_evt = threading.Event()

        def watcher() -> None:
            while not stop_evt.is_set():
                for p in self.work_dir.rglob("*"):
                    if p.is_file():
                        try:
                            seen_workdir_blobs.append(p.read_bytes())
                        except OSError:
                            pass
                try:
                    for pid in os.listdir("/proc"):
                        if pid.isdigit():
                            try:
                                cl = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
                                if "studio" in cl or "gpg" in cl or "pg_dump" in cl:
                                    seen_cmdlines.append(cl)
                            except OSError:
                                pass
                except OSError:
                    pass
                time.sleep(0.01)

        t = threading.Thread(target=watcher, daemon=True)
        t.start()
        try:
            log_buf = io.StringIO()
            with mock.patch("sys.stderr", log_buf), mock.patch("sys.stdout", log_buf):
                res = copies.make_copy(copies.load_settings(self.settings_path), runner=self.runner)
            log_text = log_buf.getvalue()
        finally:
            stop_evt.set()
            t.join(timeout=2)

        self.assertTrue(res["ok"])
        arch = self._list_archives()[0]
        arch_bytes = arch.read_bytes()
        for sb, st in zip(secret_bytes, secrets_to_check):
            self.assertNotIn(sb, arch_bytes, f"name leaked into archive: {st}")
            self.assertNotIn(st, log_text, f"name leaked into log: {st}")
            self.assertNotIn(st, json.dumps(res, ensure_ascii=False), f"name leaked into result: {st}")
            for blob in seen_workdir_blobs:
                self.assertNotIn(sb, blob, f"name leaked into work_dir during make: {st}")
            for cl in seen_cmdlines:
                self.assertNotIn(st, cl, f"name leaked into proc cmdline: {st}")
            for argv in self.runner.calls:
                self.assertNotIn(st, " ".join(argv), f"name leaked into runner argv: {st}")
        # Work dir clean after make
        self.assertEqual(list(self.work_dir.iterdir()), [])

    def test_03_killed_mid_dump_encrypt_put_leaves_nothing_valid_and_next_works(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)

        # Mid-dump failure (simulated SIGTERM / exception during dump)
        class FailDumpRunner(LocalPGContainer):
            def spawn_pg_dump(self, *args, **kwargs):
                proc = super().spawn_pg_dump(*args, **kwargs)
                proc.kill()
                proc.wait(timeout=5)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()
                raise copies.CopyError("dump interrupted")

        with self.assertRaises(copies.CopyError):
            copies.make_copy(settings, runner=FailDumpRunner(self.clusters))
        self.assertEqual(self._list_archives(), [])
        self.assertEqual(list(self.work_dir.iterdir()), [])

        # Mid-encrypt failure (hook raising KeyboardInterrupt / SystemExit)
        with mock.patch.object(copies, "_spawn_gpg_encrypt", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                copies.make_copy(settings, runner=self.runner)
        self.assertEqual(self._list_archives(), [])
        self.assertEqual(list(self.work_dir.iterdir()), [])

        # Mid-put failure (leaves temp file, no proved archive)
        real_store = copies.LocalCopyStore(self.copy_place)

        def fail_put(src: Path, name: str, expected_sha: str, size: int) -> None:
            tmp_dst = self.copy_place / f".{name}.tmp.99999"
            tmp_dst.write_bytes(b"partial-ciphertext")
            raise OSError("killed during put")

        with mock.patch.object(real_store, "put_and_verify", side_effect=fail_put):
            with self.assertRaises(copies.CopyError):
                copies.make_copy(settings, runner=self.runner, store=real_store)
        self.assertEqual(self._list_archives(), [])
        self.assertEqual(list(self.work_dir.iterdir()), [])

        # Next run succeeds and cleans up temp artifact
        res = copies.make_copy(settings, runner=self.runner)
        self.assertTrue(res["ok"])
        self.assertEqual(len(self._list_archives()), 2)
        chk = copies.check_copies(settings)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["count"], 2)

    def test_04_copy_place_away_full_slow(self) -> None:
        copies = self._copies_mod()
        # First make one valid copy that must stay untouched
        res1 = copies.make_copy(copies.load_settings(self.settings_path), runner=self.runner)
        self.assertTrue(res1["ok"])
        orig_arch = self._list_archives()[0]
        orig_sha = _sha256_file(orig_arch)

        # Away (missing directory)
        away_settings = dict(self.settings, copy_place=str(self.tmp / "nonexistent-mount"))
        away_path = self.tmp / "settings-away.json"
        away_path.write_text(json.dumps(away_settings), encoding="utf-8")
        err_buf = io.StringIO()
        with mock.patch("sys.stderr", err_buf):
            rc = copies.main(["make", "--settings", str(away_path)])
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(err_buf.getvalue().strip().splitlines()), 1)

        # Full (ENOSPC)
        real_store = copies.LocalCopyStore(self.copy_place)
        with mock.patch.object(
            real_store,
            "put_and_verify",
            side_effect=OSError(28, "No space left on device"),
        ):
            with self.assertRaises(copies.CopyError):
                copies.make_copy(copies.load_settings(self.settings_path), runner=self.runner, store=real_store)

        # Slow (TimeoutError)
        with mock.patch.object(
            real_store,
            "put_and_verify",
            side_effect=TimeoutError("copy place timed out"),
        ):
            with self.assertRaises(copies.CopyError):
                copies.make_copy(copies.load_settings(self.settings_path), runner=self.runner, store=real_store)

        # Original copy untouched
        self.assertEqual(_sha256_file(orig_arch), orig_sha)
        self.assertEqual(len(self._list_archives()), 2)

    def test_05_altered_byte_and_truncated_refused_and_not_counted(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        res = copies.make_copy(settings, runner=self.runner)
        self.assertTrue(res["ok"])
        arch = self._list_archives()[0]
        orig_bytes = arch.read_bytes()

        # Flip one byte near the end (payload)
        bad = bytearray(orig_bytes)
        bad[-10] ^= 0x01
        arch.write_bytes(bytes(bad))

        chk = copies.check_copies(settings)
        self.assertFalse(chk["ok"])
        self.assertFalse(chk["newest_whole"])

        self._start_dst()
        into = self.tmp / "restored-bad1"
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=into,
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        self.assertFalse(into.exists() and any(into.iterdir()))

        # Truncate at end
        arch.write_bytes(orig_bytes[:-17])
        chk2 = copies.check_copies(settings)
        self.assertFalse(chk2["ok"])
        self.assertFalse(chk2["newest_whole"])

        into2 = self.tmp / "restored-bad2"
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=into2,
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        self.assertFalse(into2.exists() and any(into2.iterdir()))

    def test_06_forty_days_unchanged_and_tidy_keeps_seven(self) -> None:
        copies = self._copies_mod()
        long_home = _make_gpg_home(self.gpg_root, "l")
        long_pub, _ = _gen_throwaway_key(long_home, email="long@example.invalid", expire="365d")
        settings = copies.validate_settings(dict(self.settings, recipients=[str(long_pub)]))
        start = datetime(2027, 1, 1, 15, 0, tzinfo=KST)
        made_days = 0
        for day in range(40):
            now = start + timedelta(days=day)
            res = copies.run_due(settings, now=now, runner=self.runner)
            if res["made"]:
                made_days += 1
        self.assertEqual(made_days, 40)
        # run_due also ran tidy once a day, so >35d DB copies were already pruned during days 36..39.
        # 1 files copy was made on day 0 (files never changed after day 0).
        db_arcs = [p for p in self._list_archives() if "-db." in p.name]
        file_arcs = [p for p in self._list_archives() if "-files." in p.name]
        self.assertGreaterEqual(len(db_arcs), 35)
        self.assertLessEqual(len(db_arcs), 37)
        self.assertEqual(len(file_arcs), 1)

        # Tidy at day 40 -> keeps newest 7+ proved DB copies and the 1 files copy
        tidy_res = copies.tidy_copies(settings, now=start + timedelta(days=40))
        remaining_dbs = [p for p in self._list_archives() if "-db." in p.name]
        self.assertGreaterEqual(len(remaining_dbs), 7)
        self.assertGreaterEqual(tidy_res["removed"], 0)

        # Jump 200 days ahead -> STILL keeps newest 7 proved DB copies + 1 files copy
        tidy_res2 = copies.tidy_copies(settings, now=start + timedelta(days=200))
        self.assertEqual(len([p for p in self._list_archives() if "-db." in p.name]), 7)
        self.assertEqual(len([p for p in self._list_archives() if "-files." in p.name]), 1)
        self.assertGreaterEqual(tidy_res2["removed"], 0)

    def test_07_tidy_leaves_strange_file_and_directory(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        strange_file = self.copy_place / "notes-from-owner.txt"
        strange_file.write_text("keep me", encoding="utf-8")
        strange_dir = self.copy_place / "extra-folder"
        strange_dir.mkdir()
        (strange_dir / "keep.bin").write_bytes(b"123")
        old_ts = (datetime.now(timezone.utc) - timedelta(days=120)).timestamp()
        os.utime(strange_file, (old_ts, old_ts))
        os.utime(strange_dir, (old_ts, old_ts))

        copies.make_copy(settings, now=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), runner=self.runner)
        copies.tidy_copies(settings, now=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc))

        self.assertTrue(strange_file.exists())
        self.assertEqual(strange_file.read_text(encoding="utf-8"), "keep me")
        self.assertTrue((strange_dir / "keep.bin").exists())

    def test_08_tidy_keeps_readable_older_when_newer_are_damaged(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        base = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
        for i in range(10):
            copies.make_copy(settings, now=base + timedelta(days=i), runner=self.runner, kind="db")
        archives = self._list_archives()
        self.assertEqual(len(archives), 10)
        # Damage the newest 3 copies
        for bad in archives[-3:]:
            data = bytearray(bad.read_bytes())
            data[-5] ^= 0xFF
            bad.write_bytes(bytes(data))

        copies.tidy_copies(settings, now=base + timedelta(days=90))
        remaining = {p.name for p in self._list_archives()}
        # All 7 undamaged older copies MUST remain!
        for good in archives[:7]:
            self.assertIn(good.name, remaining)

    def test_09_restore_refuses_running_app_or_nonempty_target(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        copies.make_copy(settings, runner=self.runner)
        arch = self._list_archives()[0]

        # Same data_dir
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=self.data_dir,
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        # Subdirectory of data_dir
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=self.data_dir / "sub",
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        # Same container as running app
        into_empty = self.tmp / "empty-ok"
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=into_empty,
                container="src-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        self.assertFalse(into_empty.exists() and any(into_empty.iterdir()))

        # Non-empty directory
        nonempty = self.tmp / "nonempty"
        nonempty.mkdir()
        (nonempty / "existing.txt").write_text("do not touch", encoding="utf-8")
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=nonempty,
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        self.assertEqual((nonempty / "existing.txt").read_text(encoding="utf-8"), "do not touch")

        # Non-empty target container (has tables)
        dst_dsn = self._start_dst()
        with db.connect(dst_dsn) as conn:
            conn.execute("CREATE TABLE public.already_here (id int)")
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch),
                into=into_empty,
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
        self.assertFalse(into_empty.exists() and any(into_empty.iterdir()))

    def test_10_concurrent_make_and_intake_lock(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)

        # Hold the intake lock (shared) while running make with short lock_wait
        with db.connect(self.src_dsn) as lock_conn:
            lock_conn.execute("BEGIN")
            lock_conn.execute(f"SELECT pg_advisory_xact_lock_shared({STUDIO_LOCK})")
            with self.assertRaises(copies.CopyError):
                copies.make_copy(settings, runner=self.runner, lock_wait=0.5)
            lock_conn.execute("COMMIT")
        self.assertEqual(self._list_archives(), [])

        # Two make at once: both run safely, neither writes half
        results: list[dict[str, Any] | Exception] = []
        r1 = LocalPGContainer(self.clusters, dump_delay=0.3)
        r2 = LocalPGContainer(self.clusters, dump_delay=0.1)

        def worker(r: LocalPGContainer) -> None:
            try:
                results.append(copies.make_copy(settings, runner=r, lock_wait=5.0))
            except Exception as exc:
                results.append(exc)

        t1 = threading.Thread(target=worker, args=(r1,))
        t2 = threading.Thread(target=worker, args=(r2,))
        t1.start()
        time.sleep(0.05)
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)

        ok_count = sum(1 for x in results if isinstance(x, dict) and x.get("ok"))
        self.assertGreaterEqual(ok_count, 1)
        for arch in self._list_archives():
            chk = copies.check_copies(settings)
            self.assertTrue(chk["ok"])
            self.assertTrue((self.copy_place / f"{arch.name}.sha256").exists())

    def test_11_wrong_private_key_and_wrong_session_key_refused(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        now = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
        copies.make_copy(settings, now=now, runner=self.runner, kind="db")
        copies.make_copy(settings, now=now + timedelta(seconds=5), runner=self.runner, kind="db")
        arch1, arch2 = self._list_archives()

        wrong_home = _make_gpg_home(self.gpg_root, "w")
        _gen_throwaway_key(wrong_home, email="wrong@example.invalid")
        self._start_dst()

        into1 = self.tmp / "restored-wrong-pk"
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch1),
                into=into1,
                container="dst-pg",
                gnupghome=wrong_home,
                runner=self.runner,
            )
        self.assertFalse(into1.exists() and any(into1.iterdir()))

        sk2 = _extract_session_key(self.gpg_home, arch2)
        sk2_file = self.tmp / "sk2.txt"
        sk2_file.write_text(sk2 + "\n", encoding="utf-8")
        os.chmod(sk2_file, 0o600)

        into2 = self.tmp / "restored-wrong-sk"
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                settings,
                str(arch1),
                into=into2,
                container="dst-pg",
                session_key_file=sk2_file,
                runner=self.runner,
            )
        self.assertFalse(into2.exists() and any(into2.iterdir()))

    def test_12_session_key_opens_without_any_private_key(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        copies.make_copy(settings, runner=self.runner)
        arch = self._list_archives()[0]

        sk = _extract_session_key(self.gpg_home, arch)
        sk_file = self.tmp / "sk.txt"
        sk_file.write_text(sk + "\n", encoding="utf-8")
        os.chmod(sk_file, 0o600)

        empty_gpg = _make_gpg_home(self.gpg_root, "e")
        self._start_dst()
        into = self.tmp / "restored-sk"
        res = copies.restore_copy(
            settings,
            str(arch),
            into=into,
            container="dst-pg",
            session_key_file=sk_file,
            gnupghome=empty_gpg,
            runner=self.runner,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["counts_match"])
        # Ensure session key is not echoed in output
        self.assertNotIn(sk, json.dumps(res))

    def test_13_archive_traversal_and_link_refused(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        self._start_dst()

        def add_dotdot(tf: tarfile.TarFile) -> None:
            ti = tarfile.TarInfo("../escape.txt")
            data = b"boom"
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

        def add_abs(tf: tarfile.TarFile) -> None:
            ti = tarfile.TarInfo("/tmp/should-not-exist-studio.txt")
            data = b"boom"
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

        def add_symlink(tf: tarfile.TarFile) -> None:
            ti = tarfile.TarInfo("files/badlink")
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)

        for idx, (label, fn) in enumerate(
            [("dotdot", add_dotdot), ("abs", add_abs), ("symlink", add_symlink)]
        ):
            bad_arch = _write_encrypted_tar_with_member(
                self.pub_key,
                self.gpg_home,
                self.copy_place / f"20270101T00000{idx}Z-00000{idx}.tar.gz.gpg",
                fn,
            )
            into = self.tmp / f"restored-{label}"
            with self.assertRaises(copies.CopyError):
                copies.restore_copy(
                    settings,
                    str(bad_arch),
                    into=into,
                    container="dst-pg",
                    gnupghome=self.gpg_home,
                    runner=self.runner,
                )
            self.assertFalse(into.exists() and any(into.iterdir()))

    def test_14_expired_missing_or_private_recipient_refused(self) -> None:
        copies = self._copies_mod()
        # Missing recipient
        s_miss = dict(self.settings, recipients=[str(self.tmp / "no-such.pub")])
        with self.assertRaises(copies.CopyError):
            copies.make_copy(copies.validate_settings(s_miss), runner=self.runner)
        self.assertEqual(self._list_archives(), [])

        # Expired recipient
        exp_home = _make_gpg_home(self.gpg_root, "x")
        exp_pub, _ = _gen_throwaway_key(exp_home, email="exp@example.invalid", expire="seconds=1")
        time.sleep(2.1)
        s_exp = dict(self.settings, recipients=[str(exp_pub)])
        with self.assertRaises(copies.CopyError):
            copies.make_copy(copies.validate_settings(s_exp), runner=self.runner)
        self.assertEqual(self._list_archives(), [])

        # Private key in recipients refused
        sec_path = _export_secret_key(self.gpg_home, "copy-test@example.invalid", self.tmp / "sec.asc")
        s_sec = dict(self.settings, recipients=[str(sec_path)])
        with self.assertRaises(copies.CopyError):
            copies.make_copy(copies.validate_settings(s_sec), runner=self.runner)
        self.assertEqual(self._list_archives(), [])

    def test_15_must_not_undo_list_and_restore_function(self) -> None:
        copies = self._copies_mod()
        self.src_cluster.set_deletion_open(True)  # deletion is shut outside of tests; the copy carries the switch
        settings = copies.load_settings(self.settings_path)
        copies.make_copy(settings, runner=self.runner, kind="db")
        arch = self._list_archives()[0]

        # Rejects a child name instead of an ID/number, and rejects phone numbers
        with self.assertRaises(ValueError):
            copies.remember("child_delete", "누리", "2027-01-12T00:00:00Z", copy_place=self.copy_place)
        with self.assertRaises(ValueError):
            copies.remember("child_delete", "010-0000-1234", "2027-01-12T00:00:00Z", copy_place=self.copy_place)

        copies.remember("child_delete", "c01", "2027-01-12T00:00:00Z", copy_place=self.copy_place)
        undo_file = self.copy_place / "must-not-undo.jsonl"
        self.assertTrue(undo_file.exists())
        lines = [json.loads(ln) for ln in undo_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        # Unified checksummed format: begin + delete, every line carries SHA-256 sum
        self.assertEqual(lines[0]["kind"], "begin")
        self.assertIn("sum", lines[0])
        self.assertEqual(lines[1]["kind"], "delete")
        self.assertEqual(lines[1]["child"], "c01")
        self.assertIn("sum", lines[1])
        text = undo_file.read_text(encoding="utf-8")
        self.assertNotIn("누리", text)

        # Without api.commit on an empty custom DB -> refused clearly
        self.clusters["dst-pg-fn"] = Cluster()
        try:
            fn_dsn = self.clusters["dst-pg-fn"].start()
            with db.connect(fn_dsn) as conn:
                conn.exec_script("CREATE SCHEMA app; CREATE TABLE app.child (id text PRIMARY KEY, deleted_at timestamptz);")
            with self.assertRaises(copies.CopyError) as ctx:
                copies.apply_must_not_undo(
                    self.runner,
                    "dst-pg-fn",
                    "postgres",
                    "postgres",
                    "/var/run/postgresql",
                    ["c01"],
                    [],
                    None,
                )
            self.assertIn("api.commit", str(ctx.exception))
        finally:
            self.clusters["dst-pg-fn"].stop()
            del self.clusters["dst-pg-fn"]

        # End-to-end: archive -> restore calling api.commit (host_restore_begins) -> old press refused
        dst_dsn = self._start_dst()
        into = self.tmp / "restored-e2e"
        restore_res = copies.restore_copy(
            settings,
            str(arch),
            into=into,
            container="dst-pg",
            gnupghome=self.gpg_home,
            runner=self.runner,
        )
        self.assertTrue(restore_res["ok"])
        self.assertGreaterEqual(restore_res["must_not_undo_applied"], 1)

        # Deleted child has no label/rows left, and an old press on that child / waiting device is refused
        from tests.load_academy import service_dsn_from_admin

        with db.connect(dst_dsn) as conn:
            del_row = conn.one("SELECT label, deleted_at FROM app.child WHERE id = 'c01'")
            self.assertIsNotNone(del_row[1])
            self.assertEqual(del_row[0], "")
            dev_state = conn.one("SELECT state FROM app.device WHERE id = 'phone'")[0]
            self.assertEqual(dev_state, "waiting")

        svc_dst = StoreService(service_dsn_from_admin(dst_dsn), device_cookies=test_device_cookies(dst_dsn))
        try:
            old_press = {
                "press": "old-after-restore-c01",
                "action": "child_absent",
                "input": {"child": "c01", "date": "2027-01-11"},
                "saw": {"gen": 1, "day": 0},
                "was": "none",
                "proposal": None,
                "line": True,
                "pressed_at": "2027-01-11T12:05:00+09:00",
                "clock_off": 0,
            }
            st, ans = svc_dst.request("phone", "POST", "/api/press", old_press, role="head")
            self.assertEqual(st, 200, ans)
            self.assertEqual(ans.get("result"), "refused", f"old press was not refused: {st} {ans}")
        finally:
            svc_dst.close()

    def test_20_undo_list_sync_away_and_union_restore(self) -> None:
        copies = self._copies_mod()
        self.src_cluster.set_deletion_open(True)  # deletion is shut outside of tests; the copy carries the switch
        from studio.app_host import host_list_begin, host_list_state
        from studio.undo_list import append_must_not_undo, read_must_not_undo_union, sync_to_copy_place

        host_mnu = self.tmp / "host_mnu.jsonl"
        host_list_begin(host_mnu)

        # Make a copy before deleting a child
        settings_dict = json.loads(self.settings_path.read_text(encoding="utf-8"))
        settings_dict["must_not_undo_path"] = str(host_mnu)
        self.settings_path.write_text(json.dumps(settings_dict), encoding="utf-8")
        settings = copies.load_settings(self.settings_path)
        sync_to_copy_place(host_mnu, settings["copy_place"])
        copies.make_copy(settings, runner=self.runner, kind="db")
        arch = self._list_archives()[0]

        # Remember child name before deletion so we can assert it's nowhere after restore
        with db.connect(self.src_dsn) as conn:
            child_label = conn.one("SELECT label FROM app.child WHERE id = 'c01'")[0]
        self.assertTrue(child_label)

        # Copy place goes away while deleting a child and cutting off a device
        moved_away = self.tmp / "copy_place_away"
        self.copy_place.rename(moved_away)
        try:
            append_must_not_undo(host_mnu, {"kind": "delete", "child": "c01", "at": "2027-01-12T00:00:00Z"})
            append_must_not_undo(host_mnu, {"kind": "device_off", "device": "phone", "at": "2027-01-12T00:01:00Z"})
            sync_res = sync_to_copy_place(host_mnu, settings["copy_place"], best_effort=True)
            self.assertFalse(sync_res["synced"])

            st_code, state_out = host_list_state(host_mnu, copy_place=settings["copy_place"])
            self.assertEqual(st_code, 200)
            self.assertFalse(state_out["synced"])
            self.assertEqual(state_out["pending_count"], 2)
            self.assertIn("not yet beside the copies", state_out["state"])

            # Restore from before while copy place list lacks the new entries -> warning + uses host
            moved_away.rename(self.copy_place)
            dst_dsn = self._start_dst()
            into = self.tmp / "restored-away"
            restore_res = copies.restore_copy(
                settings,
                str(arch),
                into=into,
                container="dst-pg",
                gnupghome=self.gpg_home,
                runner=self.runner,
            )
            self.assertTrue(restore_res["ok"])
            self.assertTrue(restore_res["copy_place_incomplete"])
            self.assertIn("not whole", " ".join(restore_res["must_not_undo_warnings"]).lower())

            with db.connect(dst_dsn) as conn:
                del_at = conn.one("SELECT deleted_at FROM app.child WHERE id = 'c01'")[0]
                self.assertIsNotNone(del_at)
                dev_st = conn.one("SELECT state FROM app.device WHERE id = 'phone'")[0]
                self.assertEqual(dev_st, "cut_off")
                # Child name is nowhere in restored DB
                labels = [r[0] for r in conn.query("SELECT label FROM app.child") if r[0]]
                self.assertNotIn(child_label, labels)

            # due retries and syncs the pending lines beside the copies
            due_res = copies.run_due(settings, now=datetime(2027, 1, 12, 0, 5, tzinfo=timezone.utc), runner=self.runner)
            self.assertTrue(due_res["undo_sync"]["synced"])
            st_after, out_after = host_list_state(host_mnu, copy_place=settings["copy_place"])
            self.assertEqual(st_after, 200)
            self.assertTrue(out_after["synced"])
            self.assertEqual(out_after["pending_count"], 0)

            # Deciding case: host lost + copy valid -> restored
            host_bak = self.tmp / "host_mnu.bak"
            host_mnu.rename(host_bak)
            dels, cuts, _, warns = read_must_not_undo_union(host_mnu, settings["copy_place"])
            self.assertIn("c01", dels)
            self.assertIn("phone", cuts)
            self.assertTrue(any("host" in w.lower() for w in warns))
            host_bak.rename(host_mnu)

            # Deciding case: copy lost + host valid -> restored
            copy_mnu = self.copy_place / "must-not-undo.jsonl"
            copy_bak = self.tmp / "copy_mnu.bak"
            copy_mnu.rename(copy_bak)
            dels2, cuts2, _, warns2 = read_must_not_undo_union(host_mnu, settings["copy_place"])
            self.assertIn("c01", dels2)
            self.assertIn("phone", cuts2)
            self.assertTrue(any("not whole" in w.lower() or "missing" in w.lower() for w in warns2))
            copy_bak.rename(copy_mnu)

            # Deciding case: both exist, one has a broken line -> refused and named
            copy_mnu.write_text(copy_mnu.read_text(encoding="utf-8") + '{"kind":"delete","child":"c02"}\n', encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_b:
                read_must_not_undo_union(host_mnu, settings["copy_place"])
            self.assertIn("must-not-undo.jsonl", str(ctx_b.exception))
        finally:
            if moved_away.exists() and not self.copy_place.exists():
                moved_away.rename(self.copy_place)

    def test_16_timezone_due_boundaries_kst(self) -> None:
        copies = self._copies_mod()
        # 2027-01-11 is a Monday; 2027-01-16 is a Saturday
        cases = [
            # (now_kst, elapsed_sec, changed, expected_due)
            (datetime(2027, 1, 11, 11, 59, tzinfo=KST), 600, True, False),
            (datetime(2027, 1, 11, 11, 59, tzinfo=KST), 3600, True, True),
            (datetime(2027, 1, 11, 12, 0, tzinfo=KST), 600, True, True),
            (datetime(2027, 1, 11, 12, 0, tzinfo=KST), 599, True, False),
            (datetime(2027, 1, 11, 20, 0, tzinfo=KST), 600, True, True),
            (datetime(2027, 1, 11, 20, 1, tzinfo=KST), 600, True, False),
            (datetime(2027, 1, 11, 20, 1, tzinfo=KST), 3600, True, True),
            (datetime(2027, 1, 16, 14, 0, tzinfo=KST), 600, True, False),
            (datetime(2027, 1, 16, 14, 0, tzinfo=KST), 3600, True, True),
            (datetime(2027, 1, 11, 0, 0, tzinfo=KST), 600, True, False),
            (datetime(2027, 1, 11, 0, 0, tzinfo=KST), 3600, True, True),
            # Unchanged: not due until 24h
            (datetime(2027, 1, 11, 12, 0, tzinfo=KST), 3600, False, False),
            (datetime(2027, 1, 11, 12, 0, tzinfo=KST), 86400, False, True),
        ]
        for now_kst, elapsed, changed, expected in cases:
            last = now_kst - timedelta(seconds=elapsed)
            due, reason = copies.is_due(now_kst.astimezone(timezone.utc), last.astimezone(timezone.utc), changed)
            self.assertEqual(due, expected, f"failed for {now_kst} elapsed={elapsed} changed={changed}: {reason}")

    def test_17_missing_or_secret_settings_refused(self) -> None:
        copies = self._copies_mod()
        for key in ("data_dir", "container", "copy_place", "recipients", "work_dir", "must_not_undo_path"):
            bad = dict(self.settings)
            del bad[key]
            with self.assertRaises(copies.CopyError):
                copies.validate_settings(bad)
        for bad_key in ("password", "passphrase", "private_key", "secret"):
            bad = dict(self.settings, **{bad_key: "nope"})
            with self.assertRaises(copies.CopyError):
                copies.validate_settings(bad)
        # Remote copy_place requires rclone_config
        remote_bad = dict(self.settings, copy_place="gdrive:studio-copies")
        with self.assertRaises(copies.CopyError):
            copies.validate_settings(remote_bad)
        remote_ok = dict(self.settings, copy_place="gdrive:studio-copies", rclone_config="/etc/studio-app/rclone.conf")
        self.assertEqual(copies.validate_settings(remote_ok)["rclone_config"], "/etc/studio-app/rclone.conf")

    def test_18_rclone_local_if_installed(self) -> None:
        if shutil.which("rclone") is None:
            self.skipTest("rclone not installed in this environment")
        copies = self._copies_mod()
        remote_dir = self.tmp / "rclone-remote"
        remote_dir.mkdir()
        rc_conf = self.tmp / "rclone.conf"
        rc_conf.write_text("", encoding="utf-8")
        os.chmod(rc_conf, 0o600)
        rc_settings = dict(self.settings, copy_place=f":local:{remote_dir}", rclone_config=str(rc_conf))
        res = copies.make_copy(copies.validate_settings(rc_settings), runner=self.runner)
        self.assertTrue(res["ok"])
        chk = copies.check_copies(copies.validate_settings(rc_settings))
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["count"], 2)

    def test_19_multiple_recipients_both_can_open(self) -> None:
        copies = self._copies_mod()
        second_home = _make_gpg_home(self.gpg_root, "b")
        second_pub, _ = _gen_throwaway_key(second_home, email="second@example.invalid")
        settings = copies.validate_settings(
            dict(self.settings, recipients=[str(self.pub_key), str(second_pub)])
        )
        res = copies.make_copy(settings, runner=self.runner, kind="db")
        self.assertTrue(res["ok"])
        arch = self._list_archives()[0]

        self._start_dst()
        r1 = copies.restore_copy(
            settings, str(arch), into=self.tmp / "r-first", container="dst-pg",
            gnupghome=self.gpg_home, runner=self.runner,
        )
        self.assertTrue(r1["ok"])
        self.dst_cluster.stop()
        self._start_dst()
        r2 = copies.restore_copy(
            settings, str(arch), into=self.tmp / "r-second", container="dst-pg",
            gnupghome=second_home, runner=self.runner,
        )
        self.assertTrue(r2["ok"])

    def test_21_h37_thirty_six_days_unreadable_allows_delete_removes_nothing(self) -> None:
        copies = self._copies_mod()
        long_home = _make_gpg_home(self.gpg_root, "u")
        long_pub, _ = _gen_throwaway_key(long_home, email="long36@example.invalid", expire="365d")
        settings = copies.validate_settings(dict(self.settings, recipients=[str(long_pub)]))
        base = datetime(2027, 1, 1, 15, 0, tzinfo=KST)
        for i in range(10):
            copies.make_copy(settings, now=base + timedelta(days=i), runner=self.runner, kind="db")
        before = {p.name for p in self._list_archives()}
        self.assertEqual(len(before), 10)

        real_store = copies.LocalCopyStore(self.copy_place)
        deleted: list[str] = []
        orig_del = real_store.delete_archive

        def track_del(name: str) -> None:
            deleted.append(name)
            orig_del(name)

        with mock.patch.object(real_store, "compute_sha256", side_effect=copies.CopyError("permission denied")), \
             mock.patch.object(real_store, "delete_archive", side_effect=track_del):
            res = copies.tidy_copies(settings, now=base + timedelta(days=46), store=real_store)
        self.assertFalse(res["ok"])
        self.assertEqual(res["removed"], 0)
        self.assertEqual(deleted, [])
        self.assertEqual({p.name for p in self._list_archives()}, before)

    def test_22_h37_press_during_dump_then_silence_copied_next_turn(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        t0 = datetime(2027, 1, 11, 12, 0, tzinfo=KST)
        # Initial DB copy
        copies.run_due(settings, now=t0, runner=self.runner)
        self.assertEqual(len([p for p in self._list_archives() if "-db." in p.name]), 1)

        # Second turn: inject a real press DURING pg_dump (after snapshot exported!)
        injected = {"done": False}
        src_dsn = self.service_dsn
        admin_dsn = self.src_dsn

        class PressDuringDumpRunner(LocalPGContainer):
            def spawn_pg_dump(self, *args, **kwargs):
                if not injected["done"]:
                    injected["done"] = True
                    svc = StoreService(src_dsn, device_cookies=test_device_cookies(admin_dsn))
                    try:
                        st, ans = svc.request(
                            "phone",
                            "POST",
                            "/api/press",
                            {
                                "press": "h37-during-dump",
                                "action": "child_absent",
                                "input": {"child": "c01", "date": "2027-01-11"},
                                "saw": {"gen": 1, "day": 0},
                                "was": "none",
                                "proposal": None,
                                "line": True,
                                "pressed_at": "2027-01-11T12:11:00+09:00",
                                "clock_off": 0,
                            },
                            role="head",
                        )
                        assert st == 200 and ans.get("result") == "done", (st, ans)
                    finally:
                        svc.close()
                return super().spawn_pg_dump(*args, **kwargs)

        # Make a change before t1 so t1 actually triggers a dump
        svc0 = StoreService(src_dsn, device_cookies=test_device_cookies(self.src_dsn))
        try:
            svc0.request(
                "phone", "POST", "/api/press",
                {
                    "press": "h37-before-dump",
                    "action": "child_absent",
                    "input": {"child": "c02", "date": "2027-01-11"},
                    "saw": {"gen": 1, "day": 0},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": "2027-01-11T12:09:00+09:00",
                    "clock_off": 0,
                },
                role="head",
            )
        finally:
            svc0.close()

        t1 = t0 + timedelta(minutes=10)
        res1 = copies.run_due(settings, now=t1, runner=PressDuringDumpRunner(self.clusters))
        self.assertTrue(res1["made"])
        self.assertTrue(injected["done"])

        # Silence afterwards -> next turn (10 min later) MUST detect fingerprint change and make a copy!
        t2 = t1 + timedelta(minutes=10)
        res2 = copies.run_due(settings, now=t2, runner=self.runner)
        self.assertTrue(res2["made"], f"press during dump was missed on next turn: {res2}")

    def test_23_h37_make_refuses_backslash_by_number_without_name_and_restore_logs_no_name(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        bad_file = self.data_dir / "inbox" / "secret-child-name\\bad.csv"
        bad_file.write_text("x", encoding="utf-8")
        with self.assertRaises(copies.CopyError) as ctx:
            copies.make_copy(settings, runner=self.runner, kind="files")
        msg = str(ctx.exception)
        self.assertNotIn("secret-child-name", msg)
        self.assertNotIn("bad.csv", msg)
        self.assertEqual(self._list_archives(), [])
        bad_file.unlink()

        # Restore with traversal member must also NOT print filename
        self._start_dst()
        def add_secret_traversal(tf: tarfile.TarFile) -> None:
            ti = tarfile.TarInfo("../secret-kid-traversal.txt")
            data = b"boom"
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        bad_arch = _write_encrypted_tar_with_member(
            self.pub_key, self.gpg_home,
            self.copy_place / "20270101T000009Z-000009.tar.gz.gpg",
            add_secret_traversal,
        )
        with self.assertRaises(copies.CopyError) as rctx:
            copies.restore_copy(
                settings, str(bad_arch), into=self.tmp / "r-noname",
                container="dst-pg", gnupghome=self.gpg_home, runner=self.runner,
            )
        self.assertNotIn("secret-kid-traversal", str(rctx.exception))

    def test_24_h37_list_unreadable_one_turn_after_new_begin_preserves_old_lines(self) -> None:
        copies = self._copies_mod()
        from studio.undo_list import append_must_not_undo, init_must_not_undo, read_entries, sync_to_copy_place

        # Turn 0: old host list with a deletion synced to copy place
        old_host = self.tmp / "old_host.jsonl"
        init_must_not_undo(old_host, at="2027-01-10T00:00:00Z")
        append_must_not_undo(old_host, {"kind": "delete", "child": "c01", "at": "2027-01-10T01:00:00Z"})
        sync_to_copy_place(old_host, self.copy_place)

        # New list-begin on host (simulating lost host list)
        new_host = self.tmp / "new_host.jsonl"
        init_must_not_undo(new_host, at="2027-01-11T00:00:00Z")

        # Turn 1: list beside copies is unreadable (NOT absent!)
        real_store = copies.LocalCopyStore(self.copy_place)
        with mock.patch.object(real_store, "read_text", side_effect=copies.CopyError("network timeout")):
            res1 = sync_to_copy_place(new_host, real_store, best_effort=True)
        self.assertFalse(res1["synced"])
        # Old deletion MUST still be untouched on copy place!
        copy_entries_mid = read_entries(self.copy_place / "must-not-undo.jsonl")
        self.assertIn("c01", [e.get("child") for e in copy_entries_mid if e.get("kind") == "delete"])

        # Turn 2: copy place readable again -> merges, old deletion STILL there!
        res2 = sync_to_copy_place(new_host, real_store, best_effort=True)
        self.assertTrue(res2["synced"])
        copy_entries_after = read_entries(self.copy_place / "must-not-undo.jsonl")
        self.assertIn("c01", [e.get("child") for e in copy_entries_after if e.get("kind") == "delete"])

    def test_25_h37_restore_stops_when_list_unreadable_or_missing_both(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        copies.make_copy(settings, runner=self.runner, kind="db")
        arch = self._list_archives()[0]
        self._start_dst()

        # Copy place list unreadable while host list is valid -> MUST STOP!
        real_store = copies.LocalCopyStore(self.copy_place)
        with mock.patch.object(real_store, "read_text", side_effect=copies.CopyError("cannot read")):
            with self.assertRaises(copies.CopyError):
                copies.restore_copy(
                    settings, str(arch), into=self.tmp / "r-unread",
                    container="dst-pg", gnupghome=self.gpg_home, runner=self.runner, store=real_store,
                )

        # Both lists absent -> MUST STOP!
        missing_host = self.tmp / "no-host.jsonl"
        copy_mnu = self.copy_place / "must-not-undo.jsonl"
        if copy_mnu.exists():
            copy_mnu.unlink()
        s_both_miss = dict(settings, must_not_undo_path=str(missing_host))
        with self.assertRaises(copies.CopyError):
            copies.restore_copy(
                s_both_miss, str(arch), into=self.tmp / "r-missboth",
                container="dst-pg", gnupghome=self.gpg_home, runner=self.runner,
            )

    def test_26_h37_restore_unpacks_only_into_given_dir_and_cleans_workdir(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        copies.make_copy(settings, runner=self.runner, kind="db")
        arch = self._list_archives()[0]
        self._start_dst()
        into = self.tmp / "r-kill"

        # Simulate killed mid-restore: raise BaseException right after unpacking starts
        orig_walk = copies._walk_data_subdir
        seen_stage: list[Path] = []
        def boom(*args, **kwargs):
            # Capture where plaintext stage dir lives
            for p in into.iterdir():
                if p.name.startswith(".restore-"):
                    seen_stage.append(p)
            for p in self.work_dir.iterdir():
                self.fail(f"plaintext or temp leaked into work_dir during restore: {p}")
            raise BaseException("simulated SIGKILL")

        with mock.patch.object(copies, "_walk_data_subdir", side_effect=boom):
            with self.assertRaises(BaseException):
                copies.restore_copy(
                    settings, str(arch), into=into, container="dst-pg",
                    gnupghome=self.gpg_home, runner=self.runner,
                )
        self.assertTrue(len(seen_stage) >= 1, "restore did not stage inside --into")
        self.assertEqual(list(self.work_dir.iterdir()), [])

        # Leftover .restore-* in work_dir from older crashed run is cleaned on next start
        stale = self.work_dir / ".restore-stale123"
        stale.mkdir(mode=0o700)
        (stale / "leftover.bin").write_bytes(b"plain")
        copies._cleanup_work_tmp(self.work_dir)
        self.assertFalse(stale.exists())

    def test_27_h37_split_db_and_files_archives_thin_cache_space_timeout(self) -> None:
        copies = self._copies_mod()
        long_home = _make_gpg_home(self.gpg_root, "s")
        long_pub, _ = _gen_throwaway_key(long_home, email="split@example.invalid", expire="365d")
        settings = copies.validate_settings(dict(self.settings, recipients=[str(long_pub)]))

        # Time limit by size, at least 20 min for files
        self.assertGreaterEqual(copies._effective_timeout(settings, kind="files", size_bytes=1024), 1200)
        self.assertGreater(copies._effective_timeout(settings, kind="db", size_bytes=2 * 1024 * 1024 * 1024), 1200)

        # Free space < 2 GB refused
        FakeUsage = collections.namedtuple("usage", "total used free")
        with mock.patch("shutil.disk_usage", return_value=FakeUsage(10**10, 9 * 10**9, 500 * 1024 * 1024)):
            with self.assertRaises(copies.CopyError):
                copies.make_copy(settings, runner=self.runner, kind="db")

        # run_due creates db and files archives; second unchanged turn makes neither;
        # after 10 min with DB change only -> db archive only, NO second files archive within 24h!
        t0 = datetime(2027, 1, 11, 12, 0, tzinfo=KST)
        r0 = copies.run_due(settings, now=t0, runner=self.runner)
        self.assertTrue(r0["made"])
        db_arcs = [p for p in self._list_archives() if "-db." in p.name]
        file_arcs = [p for p in self._list_archives() if "-files." in p.name]
        self.assertEqual(len(db_arcs), 1)
        self.assertEqual(len(file_arcs), 1)

        # Add a file and advance 1 hour -> files NOT copied again before 24h!
        (self.data_dir / "inbox" / "later.csv").write_text("x", encoding="utf-8")
        r1 = copies.run_due(settings, now=t0 + timedelta(hours=1), runner=self.runner)
        self.assertEqual(len([p for p in self._list_archives() if "-files." in p.name]), 1)

        # Advance 24h -> files changed -> copied now!
        r2 = copies.run_due(settings, now=t0 + timedelta(days=1, minutes=1), runner=self.runner)
        self.assertEqual(len([p for p in self._list_archives() if "-files." in p.name]), 2)

        # After 2 days, tidy keeps 1 DB copy per day!
        for h in (2, 4, 6):
            copies.make_copy(settings, now=t0 + timedelta(hours=h), runner=self.runner, kind="db")
        for d in range(1, 10):
            copies.make_copy(settings, now=t0 + timedelta(days=d), runner=self.runner, kind="db")
        copies.tidy_copies(settings, now=t0 + timedelta(days=10))
        day0_dbs = [p for p in self._list_archives() if "-db." in p.name and p.name.startswith("20270111T")]
        self.assertEqual(len(day0_dbs), 1, f"expected 1 thinned db archive for day 0, got {day0_dbs}")

        # Proved cache: tidy called again within a week does NOT call compute_sha256
        real_store = copies.LocalCopyStore(self.copy_place)
        with mock.patch.object(real_store, "compute_sha256", side_effect=AssertionError("should use 7-day proof cache")):
            res_cached = copies.tidy_copies(settings, now=t0 + timedelta(days=10, hours=1), store=real_store)
        self.assertTrue(res_cached["ok"])

        # Restore taking one db archive and one files archive succeeds
        self._start_dst()
        newest_db = sorted(p for p in self._list_archives() if "-db." in p.name)[-1]
        newest_files = sorted(p for p in self._list_archives() if "-files." in p.name)[-1]
        rr = copies.restore_copy(
            settings,
            str(newest_db),
            files_archive=str(newest_files),
            into=self.tmp / "r-split",
            container="dst-pg",
            gnupghome=long_home,
            runner=self.runner,
        )
        self.assertTrue(rr["ok"])

    def test_28_h37_rclone_config_and_absent_vs_unreadable(self) -> None:
        copies = self._copies_mod()
        stub_dir = self.tmp / "rclone_stub"
        stub_dir.mkdir()
        rc_log = self.tmp / "rclone_calls.jsonl"
        rc_cfg = self.tmp / "rclone.conf"
        rc_cfg.write_text("[remote]\ntype = local\n", encoding="utf-8")
        _write_exec = lambda p, b: (p.write_text(b, encoding="utf-8"), os.chmod(p, 0o755))
        _write_exec(
            stub_dir / "rclone",
            f"""#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open({str(rc_log)!r}, 'a', encoding='utf-8') as f:
    f.write(json.dumps(argv) + '\\n')
mode = os.environ.get('STUB_RC_MODE', 'ok')
if mode == 'absent':
    sys.stderr.write('object not found\\n')
    sys.exit(4)
if mode == 'unreadable':
    sys.stderr.write('permission denied\\n')
    sys.exit(1)
sys.stdout.write('hello')
sys.exit(0)
""",
        )
        store = copies.RcloneCopyStore("remote:bucket", 60, config_path=str(rc_cfg))
        with mock.patch.dict(os.environ, {"PATH": f"{stub_dir}:{os.environ['PATH']}", "STUB_RC_MODE": "ok"}):
            self.assertEqual(store.read_text("must-not-undo.jsonl"), "hello")
        with mock.patch.dict(os.environ, {"PATH": f"{stub_dir}:{os.environ['PATH']}", "STUB_RC_MODE": "absent"}):
            self.assertIsNone(store.read_text("must-not-undo.jsonl"))
        with mock.patch.dict(os.environ, {"PATH": f"{stub_dir}:{os.environ['PATH']}", "STUB_RC_MODE": "unreadable"}):
            with self.assertRaises(copies.CopyError):
                store.read_text("must-not-undo.jsonl")
        calls = [json.loads(ln) for ln in rc_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertTrue(len(calls) >= 3)
        for c in calls:
            self.assertIn("--config", c)
            self.assertEqual(c[c.index("--config") + 1], str(rc_cfg))

    def test_29_h37_undo_sync_state_refuses_symlink(self) -> None:
        from studio.undo_list import MustNotUndoError, _write_sync_state, sync_state_path

        hp = self.tmp / "mnu.jsonl"
        hp.write_text("", encoding="utf-8")
        victim = self.tmp / "victim.txt"
        victim.write_text("KEEP", encoding="utf-8")
        sp = sync_state_path(hp)
        os.symlink(victim, sp)
        with self.assertRaises(MustNotUndoError):
            _write_sync_state(hp, {"synced_sums": []})
        self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP")

    def test_30_h41_disk_size_upload_timeout_and_tidy_on_failure(self) -> None:
        copies = self._copies_mod()
        long_home = _make_gpg_home(self.gpg_root, "h41")
        long_pub, _ = _gen_throwaway_key(long_home, email="h41@example.invalid", expire="365d")
        settings = copies.validate_settings(dict(self.settings, recipients=[str(long_pub)]))

        # 1. Disk check refuses as "no room" unless 2 * input_size + 2 GB are free
        FakeUsage = collections.namedtuple("usage", "total used free")
        big_file = self.data_dir / "files" / "big.bin"
        big_file.parent.mkdir(parents=True, exist_ok=True)
        big_file.write_bytes(b"x" * (5 * 1024 * 1024))
        total_files = sum(p.stat().st_size for p in (self.data_dir / "files").rglob("*") if p.is_file())
        total_files += sum(p.stat().st_size for p in (self.data_dir / "inbox").rglob("*") if p.is_file())
        needed = 2 * total_files + copies.MIN_FREE_BYTES
        with mock.patch("shutil.disk_usage", return_value=FakeUsage(10**11, 10**11 - needed + 1024, needed - 1024)):
            with self.assertRaises(copies.CopyError) as ctx:
                copies.make_copy(settings, runner=self.runner, kind="files")
        self.assertIn("no room", str(ctx.exception).lower())

        # DB size also checked: free slightly above 2 GB but below 2 * db_size + 2 GB -> refused "no room"
        with db.connect(self.src_dsn) as conn:
            db_sz = int(conn.one("SELECT pg_database_size(current_database())::bigint")[0])
        db_needed = 2 * db_sz + copies.MIN_FREE_BYTES
        with mock.patch("shutil.disk_usage", return_value=FakeUsage(10**11, 10**11 - db_needed + 1024, db_needed - 1024)):
            with self.assertRaises(copies.CopyError) as ctx_db:
                copies.make_copy(settings, runner=self.runner, kind="db")
        self.assertIn("no room", str(ctx_db.exception).lower())

        # 2. RcloneCopyStore.put_and_verify passes grown timeout to EVERY rclone call
        store = copies.RcloneCopyStore("remote:bucket", timeout_seconds=120)
        seen_tmos: list[tuple[str, int | None, str | None]] = []
        fake_src = self.tmp / "fake.gpg"
        fake_src.write_bytes(b"cipher-bytes")
        big_size = 500 * 1024 * 1024  # 500 MB -> must be >= 500 s

        def _fake_run(args, *, stdin_bytes=None, stdout_path=None, timeout_seconds=None):
            seen_tmos.append((args[0], timeout_seconds, None))
            return subprocess.CompletedProcess(args, 0, b"", b"")

        def _fake_sha(name, *, timeout_seconds=None):
            seen_tmos.append(("compute_sha256", timeout_seconds, None))
            return "a" * 64

        with mock.patch.object(store, "_run", side_effect=_fake_run), mock.patch.object(
            store, "compute_sha256", side_effect=_fake_sha
        ):
            store.put_and_verify(fake_src, "20270111T000000Z-000001-files.tar.zst.gpg", "a" * 64, big_size)

        self.assertEqual([op for op, _, _ in seen_tmos], ["copyto", "compute_sha256", "rcat"])
        for op, tmo, _ in seen_tmos:
            self.assertIsNotNone(tmo, op)
            self.assertGreaterEqual(tmo, 500, f"{op} timeout too small: {tmo}")

        # Verify mismatch path also passes grown timeout to deletefile
        seen_tmos.clear()
        with mock.patch.object(store, "_run", side_effect=_fake_run), mock.patch.object(
            store, "compute_sha256", side_effect=lambda name, timeout_seconds=None: (seen_tmos.append(("compute_sha256", timeout_seconds, None)) or "b" * 64)
        ):
            with self.assertRaises(copies.CopyError):
                store.put_and_verify(fake_src, "20270111T000000Z-000001-files.tar.zst.gpg", "a" * 64, big_size)
        self.assertEqual([op for op, _, _ in seen_tmos], ["copyto", "compute_sha256", "deletefile"])
        for op, tmo, _ in seen_tmos:
            self.assertGreaterEqual(tmo, 500, f"{op} timeout too small: {tmo}")

        # 3. RcloneCopyStore.compute_sha256 sets RCLONE_TIMEOUT env and proc.wait timeout
        seen_env: dict[str, Any] = {}

        class _FakeProc:
            def __init__(self, argv, env, stdin, stdout, stderr):
                seen_env["RCLONE_TIMEOUT"] = env.get("RCLONE_TIMEOUT")
                self.stdout = io.BytesIO(b"abc")

            def wait(self, timeout=None):
                seen_env["wait_timeout"] = timeout
                return 0

            def kill(self):
                pass

        with mock.patch("shutil.which", return_value="/usr/bin/rclone"), mock.patch(
            "subprocess.Popen", side_effect=_FakeProc
        ):
            sha = store.compute_sha256("test.gpg", timeout_seconds=777)
        self.assertEqual(sha, hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(seen_env["RCLONE_TIMEOUT"], "777s")
        self.assertEqual(seen_env["wait_timeout"], 777)

        # 4. run_due runs tidy_copies even when sending fails, and still re-raises the sending error
        t0 = datetime(2027, 1, 11, 12, 0, tzinfo=KST)
        tidy_called = []
        real_tidy = copies.tidy_copies

        def _spy_tidy(*args, **kwargs):
            tidy_called.append(True)
            return real_tidy(*args, **kwargs)

        with mock.patch.object(copies, "_make_single_archive", side_effect=copies.CopyError("copy place timed out")), mock.patch.object(
            copies, "tidy_copies", side_effect=_spy_tidy
        ):
            with self.assertRaises(copies.CopyError) as ctx_due:
                copies.run_due(settings, now=t0, runner=self.runner)
        self.assertIn("timed out", str(ctx_due.exception))
        self.assertTrue(tidy_called, "tidy_copies must run even when sending failed")

    def test_31_h44_generation_in_check_and_readme_restore_rehearsal(self) -> None:
        copies = self._copies_mod()
        long_home = _make_gpg_home(self.gpg_root, "h44")
        long_pub, _ = _gen_throwaway_key(long_home, email="h44@example.invalid", expire="365d")
        settings = copies.validate_settings(dict(self.settings, recipients=[str(long_pub)]))

        # 1. Trial database copy -> copies check reports generation='trial' and child count
        with db.connect(self.src_dsn) as conn:
            conn.execute("CREATE SCHEMA IF NOT EXISTS studio_meta")
            conn.execute("CREATE TABLE IF NOT EXISTS studio_meta.trial_mark(id boolean PRIMARY KEY CHECK (id))")
            conn.execute("INSERT INTO studio_meta.trial_mark(id) VALUES (true) ON CONFLICT (id) DO NOTHING")
            expected_children = int(conn.one("SELECT count(*) FROM app.child")[0])
        t_trial = datetime(2027, 1, 11, 10, 0, tzinfo=KST)
        r_trial = copies.make_copy(settings, kind="db", now=t_trial, runner=self.runner)
        self.assertEqual(r_trial["generation"], "trial")
        chk_trial = copies.check_copies(settings, now=t_trial, store=copies.LocalCopyStore(self.copy_place))
        self.assertTrue(chk_trial["ok"])
        self.assertEqual(chk_trial["newest_whole_generation"], "trial")
        self.assertEqual(chk_trial["newest_whole_children"], expected_children)
        self.assertEqual(chk_trial["newest_whole_archive"], r_trial["archive"])

        # 2. Drop trial mark -> real database copy reports generation='real'
        with db.connect(self.src_dsn) as conn:
            conn.execute("DROP TABLE studio_meta.trial_mark")
            exp_guardians = int(conn.one("SELECT count(*) FROM app.guardian")[0])
            exp_rides = int(conn.one("SELECT count(*) FROM app.usual_ride")[0])
            exp_presses = int(conn.one("SELECT count(*) FROM app.press")[0])
        t_real = datetime(2027, 1, 11, 11, 0, tzinfo=KST)
        r_real = copies.make_copy(settings, kind="db", now=t_real, runner=self.runner)
        self.assertEqual(r_real["generation"], "real")
        chk_real = copies.check_copies(settings, now=t_real, store=copies.LocalCopyStore(self.copy_place))
        self.assertTrue(chk_real["ok"])
        self.assertEqual(chk_real["newest_whole_generation"], "real")
        self.assertEqual(chk_real["newest_whole_children"], expected_children)
        self.assertEqual(chk_real["newest_whole_at"], "2027-01-11T02:00:00Z")

        # 3. Extract the EXACT session-key and restore bash blocks from deploy/README.md
        readme_text = (REPO_ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
        self.assertLess(len(readme_text.splitlines()), 90, "deploy/README.md must stay under 90 lines")
        section = readme_text.split("8. **Restore rehearsal**", 1)[1].split("\n9. ", 1)[0]
        blocks = [part.split("\n   ```", 1)[0] for part in section.split("   ```bash\n")[1:]]
        self.assertEqual(len(blocks), 2, "expected session-key and restore bash blocks in README step 8")
        skey_block, restore_block = blocks
        skey_block = "\n".join(ln[3:] if ln.startswith("   ") else ln for ln in skey_block.splitlines())
        restore_block = "\n".join(ln[3:] if ln.startswith("   ") else ln for ln in restore_block.splitlines())

        priv_key_bytes = subprocess.run(
            ["gpg", "--batch", "--no-tty", "--armor", "--export-secret-keys", "h44@example.invalid"],
            env=_gpg_env(long_home),
            capture_output=True,
            check=True,
        ).stdout
        self.assertIn(b"BEGIN PGP PRIVATE KEY BLOCK", priv_key_bytes)

        # 4. Stand-in rclone for remote Drive folder (emits token-refresh warning to stderr, exits 0)
        rc_shim_dir = self.tmp / "rclone_shim"
        rc_shim_dir.mkdir()
        rc_cfg = self.tmp / "rclone-host.conf"
        rc_cfg.write_text("[gdrive-lifecycle]\ntoken = SECRET_TOKEN_H45\n", encoding="utf-8")
        os.chmod(rc_cfg, 0o600)
        rc_shim = rc_shim_dir / "rclone"
        rc_shim.write_text(
            f"""#!/usr/bin/env python3
import os, shutil, sys
argv = sys.argv[1:]
if '--config' not in argv or argv[argv.index('--config') + 1] != {str(rc_cfg)!r}:
    sys.stderr.write('missing expected --config\\n')
    sys.exit(2)
if 'copyto' in argv:
    idx = argv.index('copyto')
    src_ref, dst_path = argv[idx + 1], argv[idx + 2]
    prefix = 'gdrive-lifecycle:vps-studio-backup-enc/'
    if not src_ref.startswith(prefix):
        sys.stderr.write('unexpected remote\\n')
        sys.exit(3)
    shutil.copyfile(os.path.join({str(self.copy_place)!r}, src_ref[len(prefix):]), dst_path)
    sys.stderr.write('Failed to save config after 10 tries: read-only file system SECRET_TOKEN_H45\\n')
    sys.exit(0)
sys.exit(2)
""",
            encoding="utf-8",
        )
        os.chmod(rc_shim, 0o755)

        # 5. Start a fresh empty PostgreSQL 17 destination cluster and shim `docker exec` to it
        dst_dsn = self._start_dst()
        dst_sock = dst_dsn.split("host=", 1)[1].split("&", 1)[0]
        dst_bin = self.dst_cluster.home / "usr/lib/postgresql/17/bin"
        dst_ld = self.dst_cluster.home / "so"
        shim_dir = self.tmp / "docker_shim"
        shim_dir.mkdir()
        shim = shim_dir / "docker"
        shim.write_text(
            f"""#!/usr/bin/env python3
import os, subprocess, sys
argv = sys.argv[1:]
# Expected: docker exec -i <ct> <prog> ...
if len(argv) >= 4 and argv[0] == 'exec' and argv[1] == '-i':
    prog = argv[3]
    rest = argv[4:]
    env = {{'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'LD_LIBRARY_PATH': {str(dst_ld)!r}}}
    prefix = ['unshare', '--user'] if os.getuid() == 0 else []
    res = subprocess.run([*prefix, str({str(dst_bin)!r}) + '/' + prog, *rest], env=env)
    sys.exit(res.returncode)
sys.stderr.write(f'unexpected docker call: {{argv}}\\n')
sys.exit(2)
""",
            encoding="utf-8",
        )
        os.chmod(shim, 0o755)

        # 6. Run README session-key + restore commands against the Drive remote stand-in AND local path
        session_key_file = Path(f"/dev/shm/studio-skey-test-{os.getpid()}")
        self.addCleanup(lambda: session_key_file.unlink(missing_ok=True))
        before_shm = set(p.name for p in Path("/dev/shm").glob("studio-gpg.*"))
        expected_line = f"{expected_children} {exp_guardians} {exp_rides} {exp_presses} / {expected_children} {exp_guardians} {exp_rides} {exp_presses}"

        for label, copy_place_val in (
            ("drive", "gdrive-lifecycle:vps-studio-backup-enc"),
            ("local", str(self.copy_place)),
        ):
            rehearsal_tmp = self.tmp / f"rehearsal_tmp_{label}"
            rehearsal_tmp.mkdir(mode=0o700)
            rehearsal_env = {
                **os.environ,
                "PATH": f"{shim_dir}:{rc_shim_dir}:{os.environ['PATH']}",
                "TMPDIR": str(rehearsal_tmp),
                "COPY_PLACE": copy_place_val,
                "RCLONE_CONF": str(rc_cfg),
                "ARCHIVE": r_real["archive"],
                "SESSION_KEY": str(session_key_file),
                "RESTORE_CT": "dst-pg",
                "PG_SOCK": dst_sock,
                "PG_USER": "postgres",
                "PG_DB": "postgres",
            }
            # Pre-create with loose mode to prove README resets mode to 0600
            session_key_file.write_text("stale", encoding="utf-8")
            os.chmod(session_key_file, 0o644)
            sk_run = subprocess.run(
                ["bash", "-c", skey_block],
                input=priv_key_bytes,
                env=rehearsal_env,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(sk_run.returncode, 0, sk_run.stderr.decode("utf-8", "replace"))
            self.assertEqual(sk_run.stdout, b"")
            self.assertEqual(sk_run.stderr, b"")
            self.assertEqual(os.stat(session_key_file).st_mode & 0o777, 0o600)
            self.assertTrue(session_key_file.read_bytes().strip())
            self.assertEqual(set(p.name for p in Path("/dev/shm").glob("studio-gpg.*")), before_shm)

            # Wrong key on stdin must also remove /dev/shm GNUPGHOME and print nothing
            bad_sk = subprocess.run(
                ["bash", "-c", skey_block],
                input=b"not a key\n",
                env=rehearsal_env,
                capture_output=True,
                timeout=30,
            )
            self.assertNotEqual(bad_sk.returncode, 0)
            self.assertEqual(bad_sk.stdout, b"")
            self.assertEqual(bad_sk.stderr, b"")
            self.assertEqual(set(p.name for p in Path("/dev/shm").glob("studio-gpg.*")), before_shm)

            # Re-create valid session key for restore
            sk_run2 = subprocess.run(
                ["bash", "-c", skey_block],
                input=priv_key_bytes,
                env=rehearsal_env,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(sk_run2.returncode, 0)

            # Recreate empty destination cluster for second iteration
            if label == "local":
                self.dst_cluster.stop()
                dst_dsn = self._start_dst()
                dst_sock = dst_dsn.split("host=", 1)[1].split("&", 1)[0]
                rehearsal_env["PG_SOCK"] = dst_sock
                # Update docker shim LD/bin paths for fresh cluster
                dst_bin = self.dst_cluster.home / "usr/lib/postgresql/17/bin"
                dst_ld = self.dst_cluster.home / "so"
                shim.write_text(
                    f"""#!/usr/bin/env python3
import os, subprocess, sys
argv = sys.argv[1:]
if len(argv) >= 4 and argv[0] == 'exec' and argv[1] == '-i':
    prog = argv[3]
    rest = argv[4:]
    env = {{'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'LD_LIBRARY_PATH': {str(dst_ld)!r}}}
    prefix = ['unshare', '--user'] if os.getuid() == 0 else []
    res = subprocess.run([*prefix, str({str(dst_bin)!r}) + '/' + prog, *rest], env=env)
    sys.exit(res.returncode)
sys.exit(2)
""",
                    encoding="utf-8",
                )
                os.chmod(shim, 0o755)

            run = subprocess.run(
                ["bash", "-c", restore_block],
                env=rehearsal_env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(run.returncode, 0, f"{label}: {run.stdout} {run.stderr}")
            self.assertNotIn("SECRET_TOKEN_H45", run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), expected_line)
            self.assertRegex(run.stdout.strip(), r"^[0-9 /]+$")
            self.assertEqual(list(rehearsal_tmp.iterdir()), [], "unpacked temp files were not removed")

    def test_32_h45_credential_rclone_shared_folder_and_token_warning(self) -> None:
        import stat as _stat
        copies = self._copies_mod()

        # 1. copy_place validation: refuse remote: alone and ..
        for bad_place in (
            "gdrive-lifecycle:",
            "gdrive-lifecycle:/",
            "gdrive-lifecycle:a/../b",
            "gdrive-lifecycle:..",
            "gdrive-lifecycle:.",
            ":local:",
            ":local:/",
            ":local:/tmp/../etc",
            str(self.tmp / "a" / ".." / "b"),
        ):
            bad = dict(self.settings, copy_place=bad_place, rclone_config="/etc/studio-copies/rclone.conf")
            with self.assertRaises(copies.CopyError, msg=bad_place):
                copies.validate_settings(bad)
        for good_place in ("gdrive-lifecycle:vps-studio-backup-enc", ":local:/tmp/studio-ok"):
            good = dict(self.settings, copy_place=good_place, rclone_config="/etc/studio-copies/rclone.conf")
            self.assertEqual(copies.validate_settings(good)["copy_place"], good_place)
        with self.assertRaises(copies.CopyError):
            copies.RcloneCopyStore("gdrive-lifecycle:")
        with self.assertRaises(copies.CopyError):
            copies.RcloneCopyStore("gdrive-lifecycle:a/../b")

        # 2. credential:NAME resolution (unit CREDENTIALS_DIRECTORY vs root hand run)
        src_cfg = self.tmp / "host-rclone.conf"
        secret_tok = "UNIQUE_RCLONE_SECRET_999"
        src_cfg.write_text(f"[gdrive-lifecycle]\ntoken = {secret_tok}\n", encoding="utf-8")
        os.chmod(src_cfg, 0o600)
        cred_settings = copies.validate_settings(
            dict(
                self.settings,
                copy_place="gdrive-lifecycle:vps-studio-backup-enc",
                rclone_config="credential:rclone.conf",
                rclone_config_source=str(src_cfg),
            )
        )

        # Missing or bad credential name / missing source
        for bad_rc, bad_src in (
            ("credential:", str(src_cfg)),
            ("credential:../x", str(src_cfg)),
            ("credential:a/b", str(src_cfg)),
            ("credential:rclone.conf", None),
            ("credential:rclone.conf", "relative/rclone.conf"),
            ("credential:rclone.conf", "/root/../etc/rclone.conf"),
        ):
            d = dict(self.settings, copy_place="gdrive-lifecycle:vps-studio-backup-enc", rclone_config=bad_rc)
            if bad_src is not None:
                d["rclone_config_source"] = bad_src
            with self.assertRaises(copies.CopyError, msg=f"{bad_rc} {bad_src}"):
                copies.validate_settings(d)

        # Inside unit: resolves via CREDENTIALS_DIRECTORY even if source file is hidden/absent
        cred_dir = self.tmp / "creds"
        cred_dir.mkdir(mode=0o700)
        cred_file = cred_dir / "rclone.conf"
        cred_file.write_text("[gdrive-lifecycle]\ntype = drive\n", encoding="utf-8")
        os.chmod(cred_file, 0o400)
        hidden_src = dict(cred_settings, rclone_config_source="/root/.config/rclone/rclone.conf")
        with mock.patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(cred_dir)}):
            self.assertEqual(copies.resolve_rclone_config(hidden_src), str(cred_file))

        # Outside unit as root: resolves to source when root-owned regular file mode <= 0600
        env_no_cred = {k: v for k, v in os.environ.items() if k != "CREDENTIALS_DIRECTORY"}
        with mock.patch.dict(os.environ, env_no_cred, clear=True):
            self.assertEqual(copies.resolve_rclone_config(cred_settings), str(src_cfg))
            os.chmod(src_cfg, 0o400)
            self.assertEqual(copies.resolve_rclone_config(cred_settings), str(src_cfg))

            # Too loose (0644) -> refused by path without content
            os.chmod(src_cfg, 0o644)
            with self.assertRaises(copies.CopyError) as ctx_mode:
                copies.resolve_rclone_config(cred_settings)
            self.assertIn(str(src_cfg), str(ctx_mode.exception))
            self.assertNotIn(secret_tok, str(ctx_mode.exception))
            os.chmod(src_cfg, 0o600)

            # Symlink -> refused by path without content
            link_cfg = self.tmp / "link-rclone.conf"
            os.symlink(src_cfg, link_cfg)
            with self.assertRaises(copies.CopyError) as ctx_link:
                copies.resolve_rclone_config(dict(cred_settings, rclone_config_source=str(link_cfg)))
            self.assertIn(str(link_cfg), str(ctx_link.exception))
            self.assertNotIn(secret_tok, str(ctx_link.exception))

            # Not owned by root -> refused by path without content
            fake_st = os.stat_result((_stat.S_IFREG | 0o600, 1, 1, 1, 1000, 1000, 10, 0, 0, 0))
            with mock.patch("os.lstat", return_value=fake_st):
                with self.assertRaises(copies.CopyError) as ctx_uid:
                    copies.resolve_rclone_config(cred_settings)
            self.assertIn(str(src_cfg), str(ctx_uid.exception))
            self.assertNotIn(secret_tok, str(ctx_uid.exception))

            # Non-root outside unit -> refused
            with mock.patch("os.geteuid", return_value=1000):
                with self.assertRaises(copies.CopyError):
                    copies.resolve_rclone_config(cred_settings)

        # 3. Token-refresh stderr warning is NOT a failure; exit code alone decides; nothing leaks
        stub_dir = self.tmp / "rc_h45_stub"
        stub_dir.mkdir()
        rc_log = self.tmp / "rc_h45_calls.jsonl"
        rc_bin = stub_dir / "rclone"
        rc_bin.write_text(
            f"""#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open({str(rc_log)!r}, 'a', encoding='utf-8') as f:
    f.write(json.dumps(argv) + '\\n')
mode = os.environ.get('STUB_RC_H45', 'ok_warn')
sys.stderr.write('Failed to save config after 10 tries: read-only file system {secret_tok}\\n')
if mode == 'fail':
    sys.exit(1)
if 'lsf' in argv:
    sys.stdout.write(
        '20270111T000000Z-000001-db.tar.zst.gpg\\n'
        '20270111T000000Z-000001-db.tar.zst.gpg.sha256\\n'
        'host-other-backup.tar.zst.gpg\\n'
        '.host-other.tmp.abc123\\n'
        '.20270111T000000Z-000002-db.tar.zst.gpg.tmp.deadbeef\\n'
        'sub/nested.gpg\\n'
        'state.json\\n'
    )
elif 'cat' in argv:
    sys.stdout.write('ok-data')
sys.exit(0)
""",
            encoding="utf-8",
        )
        os.chmod(rc_bin, 0o755)

        store = copies.RcloneCopyStore("gdrive-lifecycle:vps-studio-backup-enc", 60, config_path=str(cred_file))
        with mock.patch.dict(os.environ, {"PATH": f"{stub_dir}:{os.environ['PATH']}", "STUB_RC_H45": "ok_warn"}):
            names = store.list_files()
            # Only our own top-level filenames returned
            self.assertEqual(
                names,
                [
                    ".20270111T000000Z-000002-db.tar.zst.gpg.tmp.deadbeef",
                    "20270111T000000Z-000001-db.tar.zst.gpg",
                    "20270111T000000Z-000001-db.tar.zst.gpg.sha256",
                    "state.json",
                ],
            )
            store.clean_temp()
            self.assertEqual(store.read_text("state.json"), "ok-data")
            self.assertEqual(
                store.compute_sha256("20270111T000000Z-000001-db.tar.zst.gpg"),
                hashlib.sha256(b"ok-data").hexdigest(),
            )
        calls = [json.loads(ln) for ln in rc_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        lsf_calls = [c for c in calls if "lsf" in c]
        self.assertTrue(lsf_calls and "--max-depth" in lsf_calls[0])
        del_calls = [c for c in calls if "deletefile" in c]
        # Only our own temp file was deleted, NEVER .host-other.tmp.abc123
        self.assertEqual(len(del_calls), 1)
        self.assertTrue(del_calls[0][-1].endswith("/.20270111T000000Z-000002-db.tar.zst.gpg.tmp.deadbeef"))
        for c in calls:
            self.assertNotIn(secret_tok, " ".join(c))

        # Foreign delete refused and _join rejects traversal
        with self.assertRaises(copies.CopyError):
            store.delete_archive("host-other-backup.tar.zst.gpg")
        with self.assertRaises(copies.CopyError):
            store.delete_archive("20270111T000000Z-000001-db.tar.zst.gpg\n")
        with self.assertRaises(copies.CopyError):
            store._join("../escape")

        # When rclone exits 1, failure raises CopyError WITHOUT any stderr/secret content
        with mock.patch.dict(os.environ, {"PATH": f"{stub_dir}:{os.environ['PATH']}", "STUB_RC_H45": "fail"}):
            with self.assertRaises(copies.CopyError) as ctx_fail:
                store.list_files()
        self.assertNotIn(secret_tok, str(ctx_fail.exception))

        # 4. LocalCopyStore also isolates foreign files and temp files
        foreign = self.copy_place / "host-other.tar.zst.gpg"
        foreign_tmp = self.copy_place / ".host-other.tmp.abc123"
        own_tmp = self.copy_place / ".20270111T000000Z-000099-db.tar.zst.gpg.tmp.abc123"
        for p in (foreign, foreign_tmp, own_tmp):
            p.write_bytes(b"x")
        lstore = copies.LocalCopyStore(self.copy_place)
        self.assertEqual(lstore.list_files(), [own_tmp.name])
        lstore.clean_temp()
        self.assertFalse(own_tmp.exists())
        self.assertTrue(foreign.exists())
        self.assertTrue(foreign_tmp.exists())

    def test_33_h49_run_due_db_first_odd_names_and_errors(self) -> None:
        import errno

        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        inbox = self.data_dir / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "good.csv").write_text("ok", encoding="utf-8")
        t0 = datetime(2027, 1, 11, 5, 0, tzinfo=timezone.utc)

        # 1. Symlink: DB and files archives are made, returns ok with files_skipped counted once and no name
        sym = inbox / "secret-child-sym"
        sym.symlink_to("/etc/passwd")
        res_sym = copies.run_due(settings, now=t0, runner=self.runner)
        self.assertTrue(res_sym["ok"])
        self.assertEqual(res_sym.get("files_skipped"), {"symlink": 1})
        self.assertNotIn("secret-child-sym", json.dumps(res_sym))
        self.assertTrue(any("-db." in a.name for a in self._list_archives()))
        self.assertTrue(any("-files." in a.name for a in self._list_archives()))
        # Second run 10 min later (files_due=False): still ok with symlink counted once
        res_sym2 = copies.run_due(settings, now=t0 + timedelta(minutes=10), runner=self.runner)
        self.assertTrue(res_sym2["ok"])
        self.assertEqual(res_sym2.get("files_skipped"), {"symlink": 1})
        sym.unlink()

        # 2. Backslash: DB and files archives made, returns ok with unsafe_name counted once and no name
        bad_bs = inbox / "secret-child\\bs.csv"
        bad_bs.write_text("x", encoding="utf-8")
        t1 = t0 + timedelta(days=2)
        res_bs = copies.run_due(settings, now=t1, runner=self.runner)
        self.assertTrue(res_bs["ok"])
        self.assertEqual(res_bs.get("files_skipped"), {"unsafe_name": 1})
        self.assertNotIn("secret-child", json.dumps(res_bs))
        self.assertNotIn("bs.csv", json.dumps(res_bs))
        self.assertGreaterEqual(sum(1 for a in self._list_archives() if "-db." in a.name), 2)
        # Real failure (tidy raises) must NOT be hidden by skipped files
        sym2 = inbox / "secret-sym-with-tidy-err"
        sym2.symlink_to("/etc/passwd")
        with mock.patch.object(copies, "tidy_copies", side_effect=copies.CopyError("tidy_boom")):
            with self.assertRaisesRegex(copies.CopyError, "tidy_boom"):
                copies.run_due(settings, now=t1 + timedelta(days=2), runner=self.runner)
        sym2.unlink()
        bad_bs.unlink()

        # 3. Non-UTF-8 (CP949) name beside literal %XX spelling: both carried 1-to-1 and restored exact
        cp949_raw = b"minsu_\xc7\xd1.csv"
        lit_pct_raw = b"minsu_%C7%D1.csv"
        cp949_path = os.path.join(os.fsencode(inbox), cp949_raw)
        lit_pct_path = os.path.join(os.fsencode(inbox), lit_pct_raw)
        with open(cp949_path, "wb") as f:
            f.write(b"cp949-data")
        with open(lit_pct_path, "wb") as f:
            f.write(b"literal-pct-data")
        t2 = t1 + timedelta(days=4)
        res_cp = copies.run_due(settings, now=t2, runner=self.runner)
        self.assertTrue(res_cp["ok"])
        self.assertIn("archive", res_cp)
        self.assertIn("files_archive", res_cp)
        self._start_dst()
        restore_into = self.tmp / "restore-cp949-pair"
        restore_into.mkdir(exist_ok=True)
        copies.restore_copy(
            settings,
            str(self.copy_place / res_cp["archive"]),
            files_archive=str(self.copy_place / res_cp["files_archive"]),
            into=restore_into,
            container="dst-pg",
            gnupghome=self.gpg_home,
            runner=self.runner,
        )
        restored_inbox = os.fsencode(restore_into / "inbox")
        restored_names = set(os.listdir(restored_inbox))
        self.assertIn(cp949_raw, restored_names)
        self.assertIn(lit_pct_raw, restored_names)
        self.assertEqual(Path(os.fsdecode(os.path.join(restored_inbox, cp949_raw))).read_bytes(), b"cp949-data")
        self.assertEqual(Path(os.fsdecode(os.path.join(restored_inbox, lit_pct_raw))).read_bytes(), b"literal-pct-data")
        os.unlink(cp949_path)
        os.unlink(lit_pct_path)

        # 4. Vanishing file: DB archive made first, error reports errno without filename
        vanish = inbox / "secret-vanish.csv"
        vanish.write_text("bye", encoding="utf-8")
        real_open = Path.open

        def flaky_open(self_p: Path, *args: Any, **kwargs: Any) -> Any:
            if self_p.name == "secret-vanish.csv":
                raise FileNotFoundError(errno.ENOENT, "No such file", str(self_p))
            return real_open(self_p, *args, **kwargs)

        t3 = t2 + timedelta(days=2)
        with mock.patch.object(Path, "open", flaky_open):
            with self.assertRaises(copies.CopyError) as ctx_v:
                copies.run_due(settings, now=t3, runner=self.runner)
        self.assertNotIn("secret-vanish", str(ctx_v.exception))
        self.assertIn(str(errno.ENOENT), str(ctx_v.exception))

        # 5. Raw OSError in setup/lock/restore never escapes with path
        with mock.patch.object(copies.tempfile, "mkdtemp", side_effect=OSError(errno.ENOSPC, "no space", "/var/lib/fake/child_kim")):
            with self.assertRaises(copies.CopyError) as ctx_os:
                copies.make_copy(settings, kind="db", runner=self.runner)
        self.assertIn(str(errno.ENOSPC), str(ctx_os.exception))
        self.assertNotIn("child_kim", str(ctx_os.exception))
        with mock.patch.object(Path, "mkdir", side_effect=OSError(errno.EACCES, "denied", "/var/lib/fake/child_park")):
            with self.assertRaises(copies.CopyError) as ctx_lk:
                with copies._work_dir_lock(self.work_dir):
                    pass
        self.assertIn(str(errno.EACCES), str(ctx_lk.exception))
        self.assertNotIn("child_park", str(ctx_lk.exception))

    def test_34_h49_newest_only_no_db_lock_and_corrupt_state(self) -> None:
        import fcntl

        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        t0 = datetime(2027, 1, 11, 5, 0, tzinfo=timezone.utc)

        # Files-only copy -> check_copies MUST report ok=False
        copies.make_copy(settings, kind="files", now=t0, runner=self.runner)
        chk_files = copies.check_copies(settings, now=t0)
        self.assertFalse(chk_files["ok"])
        self.assertFalse(chk_files["newest_whole"])
        self.assertIsNone(chk_files["newest"])

        # Three DB copies -> check_copies(newest_only=True) checks only 1 archive
        for i in range(3):
            copies.make_copy(settings, kind="db", now=t0 + timedelta(minutes=10 * (i + 1)), runner=self.runner)
        store = copies.LocalCopyStore(self.copy_place)
        with (
            mock.patch.object(store, "compute_sha256", wraps=store.compute_sha256) as m_sha,
            mock.patch.object(store, "read_sha256_sidecar", wraps=store.read_sha256_sidecar) as m_sc,
        ):
            chk_one = copies.check_copies(settings, now=t0 + timedelta(minutes=40), store=store, newest_only=True)
        self.assertTrue(chk_one["ok"])
        self.assertEqual(m_sha.call_count, 1)
        self.assertEqual(m_sc.call_count, 1)

        # Lock on work_dir: second run ends quietly with a code; restore_copy refuses without deleting temp dirs
        self.work_dir.mkdir(parents=True, exist_ok=True)
        active_tmp = self.work_dir / ".tmp.active_backup_12345"
        active_tmp.mkdir(exist_ok=True)
        lock_fd = os.open(self.work_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(copies.CopyError) as ctx_busy:
                copies.make_copy(settings, kind="db", runner=self.runner)
            self.assertIn("busy", str(ctx_busy.exception).lower())
            rc = copies.main(["due", "--settings", str(self.settings_path)])
            self.assertNotEqual(rc, 0)
            newest_db = sorted(a.name for a in self._list_archives() if "-db." in a.name)[-1]
            with self.assertRaises(copies.CopyBusyError):
                copies.restore_copy(
                    settings,
                    str(self.copy_place / newest_db),
                    into=self.tmp / "restore-busy",
                    container="dst-pg",
                    gnupghome=self.gpg_home,
                    runner=self.runner,
                )
            self.assertTrue(active_tmp.exists())
        finally:
            os.close(lock_fd)

        # check_copies NEVER moves corrupt or unreadable state.json; says state_unreadable
        state_p = self.copy_place / copies.STATE_FILENAME
        state_p.write_text("{not-json", encoding="utf-8")
        with self.assertRaisesRegex(copies.CopyError, "state_unreadable"):
            copies.check_copies(settings, now=t0 + timedelta(minutes=40), store=store, newest_only=True)
        self.assertTrue(state_p.exists())
        self.assertEqual([p.name for p in self.copy_place.iterdir() if p.name.startswith("state.json.bad-")], [])

        # Read failure (CopyError, not corrupt content) is NOT moved aside even with repair=True
        with mock.patch.object(store, "read_text", side_effect=copies.CopyError("permission denied")):
            with self.assertRaisesRegex(copies.CopyError, "state_unreadable"):
                copies._read_state(store, repair=True)
        self.assertTrue(state_p.exists())
        self.assertEqual([p.name for p in self.copy_place.iterdir() if p.name.startswith("state.json.bad-")], [])

        # Corrupt state.json is set aside only when repair=True; last_seq recovered from archives
        stderr_buf = io.StringIO()
        with mock.patch("sys.stderr", stderr_buf):
            st = copies._read_state(store, repair=True)
        self.assertEqual(st.get("last_seq"), 4)
        self.assertIn("last_db_at", st)
        aside = [p.name for p in self.copy_place.iterdir() if p.name.startswith("state.json.bad-")]
        self.assertEqual(len(aside), 1)
        self.assertIn("state", stderr_buf.getvalue().lower())

        # Invalid UTF-8 bytes in state.json also set aside only when repair=True
        state_p.write_bytes(b"\xff\xfe\x00bad")
        with self.assertRaisesRegex(copies.CopyError, "state_unreadable"):
            copies.check_copies(settings, now=t0 + timedelta(minutes=40), store=store, newest_only=True)
        self.assertTrue(state_p.exists())
        stderr_buf2 = io.StringIO()
        with mock.patch("sys.stderr", stderr_buf2):
            st2 = copies._read_state(store, repair=True)
        self.assertEqual(st2.get("last_seq"), 4)
        aside2 = [p.name for p in self.copy_place.iterdir() if p.name.startswith("state.json.bad-")]
        self.assertEqual(len(aside2), 2)
        self.assertIn("state", stderr_buf2.getvalue().lower())

    def test_h56_run_due_makes_db_archive_when_mnu_damaged(self) -> None:
        from studio.undo_list import MustNotUndoError

        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        store = copies.LocalCopyStore(self.copy_place)
        mnu_p = Path(settings["must_not_undo_path"])
        mnu_p.write_text("{damaged-json\n", encoding="utf-8")
        t0 = datetime(2027, 1, 11, 5, 0, tzinfo=timezone.utc)
        with self.assertRaises(MustNotUndoError):
            copies.run_due(settings, now=t0, runner=self.runner, store=store)
        db_archives = [n for n in store.list_files() if "-db." in n and n.endswith(".gpg")]
        self.assertTrue(db_archives, "DB archive was not created when must-not-undo list was damaged")

    def test_h57_walk_onerror_counts_skipped_and_tidy_keeps_newest_whole(self) -> None:
        import errno

        copies = self._copies_mod()
        # 1. os.walk onerror records unreadable folders in skip_bad (or raises CopyError without skip_bad)
        def _fake_walk(root: Any, followlinks: bool = False, onerror: Any = None):
            assert onerror is not None
            onerror(PermissionError(errno.EACCES, "denied"))
            return iter(())

        with tempfile.TemporaryDirectory() as td:
            skip_bad: dict[str, int] = {}
            with mock.patch("studio.copies.os.walk", side_effect=_fake_walk):
                entries = copies._walk_data_subdir(Path(td), skip_bad=skip_bad)
            self.assertEqual(entries, [])
            self.assertEqual(skip_bad.get("errno_13"), 1)
            with mock.patch("studio.copies.os.walk", side_effect=_fake_walk):
                with self.assertRaises(copies.CopyError):
                    copies._walk_data_subdir(Path(td))

        # 2. tidy_copies keeps the newest WHOLE archive per KST day, removing a newer damaged one
        settings = copies.load_settings(self.settings_path)
        store = copies.LocalCopyStore(self.copy_place)
        now = datetime(2027, 2, 15, 5, 0, tzinfo=timezone.utc)
        # Write 7 recent whole DB archives (protected)
        for i in range(7):
            ts = (now - timedelta(hours=i + 1)).strftime("%Y%m%dT%H%M%SZ")
            name = f"{ts}-{100 + i:06d}-db.tar.zst.gpg"
            data = b"whole-db-data"
            (self.copy_place / name).write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            (self.copy_place / f"{name}.sha256").write_text(f"{sha}  {name}\n", encoding="utf-8")
        # On an older KST day (10 days ago): older whole + newer damaged
        day_base = now - timedelta(days=10)
        old_whole_name = f"{day_base.strftime('%Y%m%dT%H%M%SZ')}-000001-db.tar.zst.gpg"
        old_data = b"old-whole-db"
        (self.copy_place / old_whole_name).write_bytes(old_data)
        (self.copy_place / f"{old_whole_name}.sha256").write_text(
            f"{hashlib.sha256(old_data).hexdigest()}  {old_whole_name}\n", encoding="utf-8"
        )
        new_bad_name = f"{(day_base + timedelta(hours=1)).strftime('%Y%m%dT%H%M%SZ')}-000002-db.tar.zst.gpg"
        (self.copy_place / new_bad_name).write_bytes(b"corrupt")
        (self.copy_place / f"{new_bad_name}.sha256").write_text(
            f"{hashlib.sha256(b'expected-different').hexdigest()}  {new_bad_name}\n", encoding="utf-8"
        )
        res = copies.tidy_copies(settings, now=now, store=store)
        self.assertTrue(res["ok"], res)
        remaining = set(store.list_files())
        self.assertIn(old_whole_name, remaining)
        self.assertNotIn(new_bad_name, remaining)

    def test_h62d_vanishing_file_counts_written_and_restores(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        files_dir = self.data_dir / "files" / "aa"
        files_dir.mkdir(parents=True, exist_ok=True)
        keep_f = files_dir / "keep.bin"
        vanish_f = files_dir / "vanish.bin"
        keep_f.write_bytes(b"kept-bytes-123")
        vanish_f.write_bytes(b"vanish-bytes-456789")

        orig_stream = copies._stream_file_to_tar
        removed = {"done": False}

        def _vanish_then_stream(tf: Any, arc_name: str, path: Path, expected_size: int, **kw: Any) -> Any:
            if not removed["done"] and path == vanish_f:
                removed["done"] = True
                vanish_f.unlink()
                return None
            return orig_stream(tf, arc_name, path, expected_size, **kw)

        t0 = datetime(2027, 1, 11, 2, 0, tzinfo=timezone.utc)
        with mock.patch.object(copies, "_stream_file_to_tar", side_effect=_vanish_then_stream):
            res = copies.run_due(settings, now=t0, runner=self.runner)
        self.assertTrue(res["ok"], res)
        expected_files = 2  # seeded sample1.txt + keep.bin (vanish.bin unlinked)
        expected_bytes = (self.data_dir / "files" / "ab" / "sample1.txt").stat().st_size + len(b"kept-bytes-123")
        self.assertEqual(res["files"]["counts"]["files"], expected_files)
        self.assertEqual(res["files"]["counts"]["file_bytes"], expected_bytes)

        # Restore must succeed using the produced DB + files archives
        self._start_dst()
        into_dir = self.tmp / "restore-vanish"
        db_arc = str(self.copy_place / res["archive"])
        files_arc = str(self.copy_place / res["files_archive"])
        rest = copies.restore_copy(
            settings,
            db_arc,
            files_archive=files_arc,
            into=into_dir,
            container="dst-pg",
            gnupghome=self.gpg_home,
            runner=self.runner,
        )
        self.assertTrue(rest["ok"])
        self.assertTrue(rest["counts_match"])

    def test_h62d_run_due_reports_missing_host_must_not_undo(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        mnu_p = Path(settings["must_not_undo_path"])
        mnu_p.unlink(missing_ok=True)

        t0 = datetime(2027, 1, 12, 2, 0, tzinfo=timezone.utc)
        res = copies.run_due(settings, now=t0, runner=self.runner)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("must_not_undo_missing"))
        self.assertIn("must_not_undo_missing", str(res.get("error", "")))
        # DB archive should still have been created
        self.assertIn("archive", res)

        # CLI must also exit non-zero and print JSON with ok: false
        stdout_buf = io.StringIO()
        with (
            mock.patch.object(copies, "DockerContainer", return_value=self.runner),
            mock.patch("sys.stdout", stdout_buf),
        ):
            rc = copies.main(["due", "--settings", str(self.settings_path), "--now", "2027-01-12T03:00:00Z"])
        self.assertNotEqual(rc, 0)
        cli_out = json.loads(stdout_buf.getvalue().strip())
        self.assertFalse(cli_out["ok"])
        self.assertTrue(cli_out.get("must_not_undo_missing"))

    def test_r5_run_due_fails_when_undo_sync_fails(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        t0 = datetime(2027, 1, 13, 2, 0, tzinfo=timezone.utc)
        bad_sync = {"ok": False, "synced": False, "state": "remote_corrupt", "error": "remote_corrupt"}
        with mock.patch("studio.undo_list.sync_to_copy_place", return_value=bad_sync):
            res = copies.run_due(settings, now=t0, runner=self.runner)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res.get("undo_sync"), bad_sync)
        self.assertIn("remote_corrupt", str(res.get("error", "")))

    def test_r5_tidy_prunes_deleted_archive_state(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        store = copies.make_store(settings)
        # Seed 8 proved DB archives older than retention window plus 1 expired archive.
        items = []
        base = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        for i in range(9):
            name = f"studio-db-202701{i+1:02d}T000000Z-0001.tar.zst.gpg"
            at = base + timedelta(days=i * 10)
            items.append({"name": name, "kind": "db", "at": at, "size": 10, "whole": True, "seq": 1})
        stale = items[0]["name"]
        kept = items[-1]["name"]
        items.reverse()  # _inspect_archives returns newest-first
        proved_map_seed = {x["name"]: copies._format_utc(x["at"]) for x in items}
        copies._write_state(
            store,
            {
                "proved_at": proved_map_seed,
                "archive_meta": {x["name"]: {"generation": "real", "children": 1} for x in items},
            },
        )
        with (
            mock.patch.object(copies, "_inspect_archives", return_value=(items, [], proved_map_seed)),
            mock.patch.object(store, "delete_archive"),
        ):
            res = copies.tidy_copies(settings, now=base + timedelta(days=200), store=store)
        self.assertGreater(res["removed"], 0, res)
        st_after = copies._read_state(store, repair=False)
        self.assertNotIn(stale, st_after.get("proved_at", {}))
        self.assertNotIn(stale, st_after.get("archive_meta", {}))
        self.assertIn(kept, st_after.get("proved_at", {}))
        self.assertIn(kept, st_after.get("archive_meta", {}))

    def test_34_opus5a_files_archive_on_new_raw_file_within_24h(self) -> None:
        from studio import db

        with db.connect(self.src_dsn) as conn:
            conn.exec_script((REPO_ROOT / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8"))

        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        t0 = datetime(2027, 1, 14, 1, 0, tzinfo=timezone.utc)
        r0 = copies.run_due(settings, now=t0, runner=self.runner)
        self.assertTrue(r0["ok"], r0)
        self.assertEqual(len([p for p in self._list_archives() if "-files." in p.name]), 1)

        # Add a new blob referenced by raw.file well within 24h.
        blob_bytes = b"new-intake-blob-opus5a"
        blob_sha = hashlib.sha256(blob_bytes).hexdigest()
        blob_path = self.data_dir / "files" / blob_sha[:2] / blob_sha
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        blob_path.write_bytes(blob_bytes)
        with db.connect(self.src_dsn) as conn:
            imp_row = conn.one(
                "INSERT INTO raw.import (source, actor, purpose, state, committed_at) "
                "VALUES ('test', 'test', 'opus5a', 'committed', now()) RETURNING id::text;"
            )
            assert imp_row is not None
            conn.query(
                "INSERT INTO raw.file (import_id, rel_path, sha256, size_bytes, kind, read_status, place_status) "
                "VALUES ($1::uuid, 'intake.bin', $2, $3::bigint, 'other', 'unread', 'present');",
                [imp_row[0], blob_sha, len(blob_bytes)],
            )

        r1 = copies.run_due(settings, now=t0 + timedelta(hours=1), runner=self.runner)
        self.assertTrue(r1["ok"], r1)
        self.assertIn("archive", r1)
        self.assertIn("files_archive", r1)
        self.assertEqual(len([p for p in self._list_archives() if "-files." in p.name]), 2)

        self._start_dst()
        restore_into = self.tmp / "restore-opus5a"
        restore_into.mkdir(exist_ok=True)
        rr = copies.restore_copy(
            settings,
            str(self.copy_place / r1["archive"]),
            files_archive=str(self.copy_place / r1["files_archive"]),
            into=restore_into,
            container="dst-pg",
            gnupghome=self.gpg_home,
            runner=self.runner,
        )
        self.assertTrue(rr["ok"], rr)
        self.assertEqual((restore_into / "files" / blob_sha[:2] / blob_sha).read_bytes(), blob_bytes)

    def test_34_opus5b_symlink_root_and_unreadable_dir(self) -> None:
        import errno

        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        t0 = datetime(2027, 1, 14, 2, 0, tzinfo=timezone.utc)

        # 1. Symlinked files or inbox root (including dangling) raises hard CopyError even with skip_bad.
        real_inbox = self.data_dir / "inbox"
        moved_inbox = self.tmp / "moved-inbox"
        real_inbox.rename(moved_inbox)
        real_inbox.symlink_to(moved_inbox)
        try:
            with self.assertRaisesRegex(copies.CopyError, "must not be a symlink"):
                copies._walk_data_subdir(real_inbox, validate_prefix="inbox", skip_bad={})
            with self.assertRaisesRegex(copies.CopyError, "must not be a symlink"):
                copies.run_due(settings, now=t0, runner=self.runner)
            # DB copy MUST still have been created before the files check failed.
            self.assertGreaterEqual(sum(1 for p in self._list_archives() if "-db." in p.name), 1)
            real_inbox.unlink()
            real_inbox.symlink_to(self.tmp / "does-not-exist-dangling")
            with self.assertRaisesRegex(copies.CopyError, "must not be a symlink"):
                copies._walk_data_subdir(real_inbox, validate_prefix="inbox", skip_bad={})
        finally:
            real_inbox.unlink(missing_ok=True)
            moved_inbox.rename(real_inbox)

        # 2. Unreadable dir (EACCES / EIO) while walking returns ok: False without leaking dir name,
        #    keeps DB copy, does not advance files_fingerprint, and exits non-zero from CLI.
        secret_dir = real_inbox / "secret-child-dir-opus5b"
        secret_dir.mkdir(exist_ok=True)
        real_walk = os.walk

        def fake_walk(top, *args, **kwargs):
            onerror = kwargs.get("onerror")
            if onerror is not None and str(top) == str(real_inbox.resolve()):
                onerror(PermissionError(errno.EACCES, "Permission denied", str(secret_dir)))
            return real_walk(top, *args, **kwargs)

        db_before = sum(1 for p in self._list_archives() if "-db." in p.name)
        files_before = sum(1 for p in self._list_archives() if "-files." in p.name)
        with mock.patch.object(os, "walk", side_effect=fake_walk):
            res = copies.run_due(settings, now=t0 + timedelta(hours=1), runner=self.runner)
        self.assertFalse(res["ok"], res)
        self.assertIn("error", res)
        self.assertIn(str(errno.EACCES), str(res["error"]))
        self.assertNotIn("secret-child-dir-opus5b", json.dumps(res))
        self.assertGreater(sum(1 for p in self._list_archives() if "-db." in p.name), db_before)
        self.assertEqual(sum(1 for p in self._list_archives() if "-files." in p.name), files_before)
        st = copies._read_state(copies.make_store(settings), repair=False)
        self.assertNotIn("files_fingerprint", st)

        stdout_buf = io.StringIO()
        with (
            mock.patch.object(copies, "DockerContainer", return_value=self.runner),
            mock.patch.object(os, "walk", side_effect=fake_walk),
            mock.patch("sys.stdout", stdout_buf),
        ):
            rc = copies.main(["due", "--settings", str(self.settings_path), "--now", "2027-01-14T04:00:00Z"])
        self.assertEqual(rc, 1)
        cli_out = json.loads(stdout_buf.getvalue().strip())
        self.assertFalse(cli_out["ok"])
        self.assertNotIn("secret-child-dir-opus5b", json.dumps(cli_out))

    def test_34_opus5c_rclone_delete_archive_checks_rc_and_tidy_order(self) -> None:
        copies = self._copies_mod()
        rc_conf = self.tmp / "rclone-opus5c.conf"
        rc_conf.write_text("[rem]\n", encoding="utf-8")
        rstore = copies.RcloneCopyStore("rem:studio-enc", str(rc_conf))
        arc_name = "20270101T000000Z-000001-db.tar.zst.gpg"

        # 1. Failing rc on archive deletefile raises CopyError.
        with mock.patch.object(rstore, "_run", return_value=subprocess.CompletedProcess([], 1, b"", b"")):
            with self.assertRaisesRegex(copies.CopyError, "failed to delete archive from copy place"):
                rstore.delete_archive(arc_name)

        # 2. Succeeding rc on archive, failing rc on sidecar raises CopyError.
        with mock.patch.object(
            rstore,
            "_run",
            side_effect=[
                subprocess.CompletedProcess([], 0, b"", b""),
                subprocess.CompletedProcess([], 1, b"", b""),
            ],
        ):
            with self.assertRaisesRegex(copies.CopyError, "failed to delete archive from copy place"):
                rstore.delete_archive(arc_name)

        # 3. rc 3 / 4 (not found) are accepted on both calls.
        with mock.patch.object(
            rstore,
            "_run",
            side_effect=[
                subprocess.CompletedProcess([], 3, b"", b""),
                subprocess.CompletedProcess([], 4, b"", b""),
            ],
        ):
            rstore.delete_archive(arc_name)

        # 4. _tidy_copies_unlocked leaves archive unremoved in state when delete_archive raises.
        settings = copies.load_settings(self.settings_path)
        lstore = copies.make_store(settings)
        base = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        items = [
            {
                "name": f"202701{i + 1:02d}T000000Z-{i + 1:06d}-db.tar.zst.gpg",
                "kind": "db",
                "at": base + timedelta(days=i * 10),
                "size": 10,
                "whole": True,
                "seq": i + 1,
            }
            for i in range(9)
        ]
        stale = items[0]["name"]
        items.reverse()
        proved_map = {x["name"]: copies._format_utc(x["at"]) for x in items}
        copies._write_state(lstore, {"proved_at": proved_map, "archive_meta": {x["name"]: {"at": copies._format_utc(x["at"])} for x in items}})
        with (
            mock.patch.object(copies, "_inspect_archives", return_value=(items, [], proved_map)),
            mock.patch.object(lstore, "delete_archive", side_effect=copies.CopyError("failed to delete archive from copy place")),
        ):
            with self.assertRaisesRegex(copies.CopyError, "failed to delete archive from copy place"):
                copies.tidy_copies(settings, now=base + timedelta(days=200), store=lstore)
        st_after = copies._read_state(lstore, repair=False)
        self.assertIn(stale, st_after.get("proved_at", {}))
        self.assertIn(stale, st_after.get("archive_meta", {}))

    def test_34_opus5d_tidy_exit_code_and_due_last_tidy_at(self) -> None:
        copies = self._copies_mod()
        settings = copies.load_settings(self.settings_path)
        store = copies.make_store(settings)

        # 1. CLI tidy exits 1 when ok=False and 0 when ok=True.
        bad_tidy = {
            "ok": False,
            "removed": 0,
            "kept": 1,
            "protected_readable": 1,
            "reason": "read_error",
            "read_errors": 1,
            "message": "cannot read archive(s) now; nothing removed",
        }
        buf_bad = io.StringIO()
        with (
            mock.patch.object(copies, "tidy_copies", return_value=bad_tidy),
            mock.patch("sys.stdout", buf_bad),
        ):
            rc_bad = copies.main(["tidy", "--settings", str(self.settings_path)])
        self.assertEqual(rc_bad, 1)
        self.assertFalse(json.loads(buf_bad.getvalue().strip())["ok"])

        buf_ok = io.StringIO()
        good_tidy = {"ok": True, "removed": 0, "kept": 1, "protected_readable": 1}
        with (
            mock.patch.object(copies, "tidy_copies", return_value=good_tidy),
            mock.patch("sys.stdout", buf_ok),
        ):
            rc_ok = copies.main(["tidy", "--settings", str(self.settings_path)])
        self.assertEqual(rc_ok, 0)
        self.assertTrue(json.loads(buf_ok.getvalue().strip())["ok"])

        # 2. run_due does NOT advance last_tidy_at when tidy returns ok=False, and surfaces ok=False + error.
        t0 = datetime(2027, 1, 14, 10, 0, tzinfo=timezone.utc)
        with mock.patch.object(copies, "tidy_copies", return_value=bad_tidy):
            res_fail = copies.run_due(settings, now=t0, runner=self.runner, store=store)
        self.assertFalse(res_fail["ok"], res_fail)
        self.assertIn("cannot read archive(s)", str(res_fail.get("error", "")))
        st_fail = copies._read_state(store, repair=False)
        self.assertNotIn("last_tidy_at", st_fail)

        # 10 min later, tidy MUST retry; when it succeeds, last_tidy_at IS set.
        t1 = t0 + timedelta(minutes=10)
        with mock.patch.object(copies, "tidy_copies", return_value=good_tidy) as m_tidy:
            res_ok = copies.run_due(settings, now=t1, runner=self.runner, store=store)
        m_tidy.assert_called_once()
        self.assertTrue(res_ok["ok"], res_ok)
        st_ok = copies._read_state(store, repair=False)
        self.assertEqual(st_ok.get("last_tidy_at"), copies._format_utc(t1))


class TestH58Copies(unittest.TestCase):
    def _make_store_and_settings(self, tmp: Path) -> tuple[dict[str, Any], Any]:
        from studio import copies

        work_dir = tmp / "work"
        copy_dir = tmp / "copies"
        data_dir = tmp / "data"
        work_dir.mkdir()
        copy_dir.mkdir()
        data_dir.mkdir()
        settings = {
            "data_dir": str(data_dir),
            "container": "test-pg",
            "copy_place": str(copy_dir),
            "recipients": [str(tmp / "dummy.pub")],
            "work_dir": str(work_dir),
            "must_not_undo_path": str(copy_dir / "must-not-undo.jsonl"),
        }
        return settings, copies.LocalCopyStore(copy_dir)

    def test_9_missing_data_subdir_is_empty_without_skip(self) -> None:
        from studio import copies

        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "files"
            skip: dict[str, int] = {}
            self.assertEqual(copies._walk_data_subdir(missing, validate_prefix="files", skip_bad=skip), [])
            self.assertEqual(skip, {})
            self.assertEqual(copies._walk_data_subdir(missing, validate_prefix="files", skip_bad=None), [])

    def test_9_tidy_keeps_newest_partial_when_day_has_no_whole(self) -> None:
        from studio import copies

        with tempfile.TemporaryDirectory() as td:
            settings, store = self._make_store_and_settings(Path(td))
            now = datetime(2027, 2, 20, 3, 0, tzinfo=timezone.utc)
            items = []
            # 7 whole copies on recent days (protect threshold met)
            for i in range(7):
                dt = now - timedelta(hours=i + 1)
                name = f"{dt.strftime('%Y%m%dT%H%M%SZ')}-00000{i}-db.tar.zst.gpg"
                items.append({"name": name, "at": dt, "seq": i, "kind": "db", "whole": True})
            # Day 5 days ago: only two partial copies
            d_partial = now - timedelta(days=5)
            p_old = d_partial.replace(hour=1, minute=0)
            p_new = d_partial.replace(hour=5, minute=0)
            p_old_name = f"{p_old.strftime('%Y%m%dT%H%M%SZ')}-000010-db.tar.zst.gpg"
            p_new_name = f"{p_new.strftime('%Y%m%dT%H%M%SZ')}-000011-db.tar.zst.gpg"
            items.append({"name": p_new_name, "at": p_new, "seq": 11, "kind": "db", "whole": False})
            items.append({"name": p_old_name, "at": p_old, "seq": 10, "kind": "db", "whole": False})
            # Day 6 days ago: newer partial + older whole -> keep whole only
            d_both = now - timedelta(days=6)
            b_whole = d_both.replace(hour=1, minute=0)
            b_part = d_both.replace(hour=5, minute=0)
            b_whole_name = f"{b_whole.strftime('%Y%m%dT%H%M%SZ')}-000012-db.tar.zst.gpg"
            b_part_name = f"{b_part.strftime('%Y%m%dT%H%M%SZ')}-000013-db.tar.zst.gpg"
            items.append({"name": b_part_name, "at": b_part, "seq": 13, "kind": "db", "whole": False})
            items.append({"name": b_whole_name, "at": b_whole, "seq": 12, "kind": "db", "whole": True})
            items.sort(key=lambda x: (x["at"], x["seq"]), reverse=True)

            deleted: list[str] = []
            orig_del = store.delete_archive
            store.delete_archive = lambda n: deleted.append(n)  # type: ignore[method-assign]

            with mock.patch.object(copies, "_inspect_archives", return_value=(items, [], {})), \
                 mock.patch.object(copies, "_read_state", return_value={}):
                res = copies._tidy_copies_unlocked(settings, now=now, store=store)
            store.delete_archive = orig_del  # type: ignore[method-assign]

            self.assertTrue(res["ok"])
            self.assertIn(p_old_name, deleted)
            self.assertNotIn(p_new_name, deleted, "newest partial copy on partial-only day must be kept")
            self.assertIn(b_part_name, deleted, "partial copy on day with whole copy must be dropped")
            self.assertNotIn(b_whole_name, deleted, "whole copy on day with both must be kept")

    def test_audit_apply_mnu_safe_dollar_quote_and_sidecar_validation(self) -> None:
        from studio import copies

        seen_sql: list[str] = []

        def _fake_psql(_r: Any, _c: str, _u: str, _d: str, _s: str, sql: str, **_kw: Any) -> str:
            seen_sql.append(sql)
            return "t\n" if "to_regprocedure" in sql else ""

        evil_reason = "breakout $studio_undo$); DROP TABLE app.child; --"
        with mock.patch.object(copies, "_psql_exec", side_effect=_fake_psql):
            n = copies.apply_must_not_undo(
                None, "ct", "studio", "studio", "/sock",
                ["c01"], ["d01"],
                {"active": True, "level": "all", "reason": evil_reason},
            )
        self.assertEqual(n, 3)
        commit_sql = seen_sql[-1]
        m = re.search(r"\$(studio_undo_[0-9a-f]+)\$(.*)\$(studio_undo_[0-9a-f]+)\$::jsonb", commit_sql, re.S)
        self.assertIsNotNone(m, commit_sql)
        assert m is not None
        self.assertEqual(m.group(1), m.group(3))
        self.assertNotIn(f"${m.group(1)}$", m.group(2))
        self.assertEqual(json.loads(m.group(2))["stop"]["reason"], evil_reason)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            settings, _ = self._make_store_and_settings(td_p)
            arc = td_p / "20270101T000000Z-000001-db.tar.zst.gpg"
            arc.write_bytes(b"cipher")
            sidecar = td_p / f"{arc.name}.sha256"
            for bad_sc in ("", "   \n", "not-a-sha256  foo\n"):
                sidecar.write_text(bad_sc, encoding="utf-8")
                with self.assertRaises(copies.CopyError) as ctx:
                    copies._extract_archive_to(
                        str(arc),
                        stage_dir=td_p / "stage",
                        extract_root=td_p / "ext",
                        settings=settings,
                        store=None,
                        session_key_file=None,
                        gnupghome=None,
                        label="db",
                    )
                self.assertIn("verification sidecar invalid", str(ctx.exception))

    def test_audit_undo_union_stop_timestamps_and_remember_rclone_store(self) -> None:
        from studio import copies, undo_list

        begin = {"kind": "begin", "at": "2027-01-01T00:00:00Z"}
        begin["sum"] = undo_list._mnu_line_sum(begin)
        go_on_old = {"kind": "go_on", "level": "all", "at": "2027-01-01T01:00:00Z"}
        go_on_old["sum"] = undo_list._mnu_line_sum(go_on_old)
        stop_new = {"kind": "stop", "level": "all", "reason": "inc", "at": "2027-01-01T02:00:00Z"}
        stop_new["sum"] = undo_list._mnu_line_sum(stop_new)
        go_on_tie = {"kind": "go_on", "level": "all", "at": "2027-01-01T02:00:00Z"}
        go_on_tie["sum"] = undo_list._mnu_line_sum(go_on_tie)
        go_on_later = {"kind": "go_on", "level": "all", "at": "2027-01-01T03:00:00Z"}
        go_on_later["sum"] = undo_list._mnu_line_sum(go_on_later)
        go_on_out = {"kind": "go_on", "level": "outgoing", "at": "2027-01-01T03:00:00Z"}
        go_on_out["sum"] = undo_list._mnu_line_sum(go_on_out)

        # Older go_on only on copy must NOT lift newer stop on host.
        _, _, st = undo_list._fold_union([begin, stop_new], [begin, go_on_old])
        self.assertIsNotNone(st)
        assert st is not None
        self.assertTrue(st["active"])
        # Same timestamp tie: stop wins (fail-closed).
        _, _, st_tie = undo_list._fold_union([begin, stop_new], [begin, go_on_tie])
        self.assertIsNotNone(st_tie)
        # Strictly later go_on(outgoing) must NOT lift stop(all).
        _, _, st_out = undo_list._fold_union([begin, stop_new], [begin, go_on_out])
        self.assertIsNotNone(st_out)
        # Strictly later go_on(all) lifts earlier stop(all).
        _, _, st_lifted = undo_list._fold_union([begin, stop_new], [begin, go_on_later])
        self.assertIsNone(st_lifted)

        # remember(..., settings_path=...) must use make_store(settings) so rclone_config is kept,
        # and must still record host_path when make_store fails.
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            settings, store = self._make_store_and_settings(td_p)
            host_mnu = td_p / "host-mnu.jsonl"
            rc_conf = td_p / "rclone.conf"
            rc_conf.write_text("[rem]\n", encoding="utf-8")
            settings_file = td_p / "copies.json"
            settings_file.write_text(
                json.dumps({
                    **settings,
                    "copy_place": "rem:studio-enc",
                    "rclone_config": str(rc_conf),
                    "must_not_undo_path": str(host_mnu),
                }),
                encoding="utf-8",
            )
            fake_store = copies.LocalCopyStore(td_p / "copies")
            with mock.patch.object(copies, "make_store", return_value=fake_store) as ms:
                undo_list.remember("delete", "c09", "2027-01-02T00:00:00Z", settings_path=settings_file)
            ms.assert_called_once()
            self.assertEqual(ms.call_args.args[0]["rclone_config"], str(rc_conf))
            dels, _, _ = undo_list.read_must_not_undo(host_mnu)
            self.assertEqual(dels, ["c09"])

            with mock.patch.object(copies, "make_store", side_effect=copies.CopyError("no cred")):
                undo_list.remember("delete", "c10", "2027-01-02T01:00:00Z", settings_path=settings_file)
            dels2, _, _ = undo_list.read_must_not_undo(host_mnu)
            self.assertEqual(dels2, ["c09", "c10"])
            sync_st = undo_list._read_sync_state(host_mnu)
            self.assertIn("no cred", str(sync_st.get("last_error", "")))


if __name__ == "__main__":
    unittest.main()
