"""H35 deciding-case tests for deploy/app-install, deploy/app-remove, studio-probe,
studio.web credential/root checks, and studio app list-state / address-on.

Never touches /var/lib/studio, /etc/systemd/system, real users, real docker,
or real tailscale. Uses stand-in binaries and a tempdir --root, matching
tests/test_deploy.py. One rollback test runs against real PostgreSQL 17.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from studio import db
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_INSTALL = REPO_ROOT / "deploy" / "app-install"
APP_REMOVE = REPO_ROOT / "deploy" / "app-remove"
APP_SERVE = REPO_ROOT / "deploy" / "studio-app-serve"
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
KST = timezone(timedelta(hours=9))


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int, bytes | str]]:
    snap: dict[str, tuple[str, int, bytes | str]] = {}
    if not root.exists():
        return snap
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        dp = Path(dirpath)
        rel_d = str(dp.relative_to(root))
        st = os.lstat(dp)
        snap[rel_d] = ("dir", stat.S_IMODE(st.st_mode), "")
        for name in dirnames:
            p = dp / name
            if p.is_symlink():
                snap[str(p.relative_to(root))] = ("link", 0, os.readlink(p))
        for name in filenames:
            p = dp / name
            rel = str(p.relative_to(root))
            st = os.lstat(p)
            if p.is_symlink():
                snap[rel] = ("link", 0, os.readlink(p))
            else:
                snap[rel] = ("file", stat.S_IMODE(st.st_mode), p.read_bytes())
    return snap


def _load_mod(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class AppInstallStandinTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_h35_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

        self.root = self.tmp / "root"
        self.root.mkdir(mode=0o755)
        self.stub_bin = self.tmp / "stub_bin"
        self.stub_bin.mkdir(mode=0o755)
        self.log_dir = self.tmp / "logs"
        self.log_dir.mkdir(mode=0o755)
        self.calls_log = self.log_dir / "calls.jsonl"
        self.state_file = self.log_dir / "stub_state.json"
        self.state_file.write_text(
            json.dumps(
                {
                    "user_exists": False,
                    "user_gecos": "studio-app service",
                    "user_shell": "/usr/sbin/nologin",
                    "user_home": "/nonexistent",
                    "frozen": False,
                    "copy_ok": True,
                    "copy_age_seconds": 60,
                    "trial_migrate_ok": True,
                    "health_ok": True,
                    "pg_rules_ok": True,
                    "studio_nopass_open": False,
                    "copies_start_fail": None,
                    "copies_result": "success",
                    "copies_exit": "0",
                    "fail_step": None,
                    "fail_count": 0,
                    "restarts": 0,
                }
            ),
            encoding="utf-8",
        )
        self.web_src = self.tmp / "web_src"
        self.web_src.mkdir()
        (self.web_src / "index.html").write_text("<html><body>app v1</body></html>\n", encoding="utf-8")
        (self.web_src / "app.js").write_text("// invented\n", encoding="utf-8")

        self.copy_place = self.tmp / "copy_place"
        self.copy_place.mkdir(mode=0o700)
        self.pub_key = self.tmp / "pub.asc"
        self.pub_key.write_text("-----BEGIN PGP PUBLIC KEY BLOCK-----\ntest\n-----END PGP PUBLIC KEY BLOCK-----\n", encoding="utf-8")
        self.copy_settings = self.tmp / "copies.json"
        self.copy_settings.write_text(
            json.dumps(
                {
                    "data_dir": str(self.root / "var/lib/studio"),
                    "container": "studio-pg",
                    "copy_place": str(self.copy_place),
                    "recipients": [str(self.pub_key)],
                    "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
                    "work_dir": str(self.tmp / "work"),
                }
            ),
            encoding="utf-8",
        )
        (self.tmp / "work").mkdir(mode=0o700)
        self._install_stubs()

    def _install_stubs(self) -> None:
        common = f"""import json, os, sys
CALLS = {str(self.calls_log)!r}
STATE = {str(self.state_file)!r}
def load_st():
    with open(STATE, encoding='utf-8') as f: return json.load(f)
def save_st(s):
    with open(STATE, 'w', encoding='utf-8') as f: json.dump(s, f)
def log(tool, argv, stdin_len=0, stdin_has_pw=False):
    with open(CALLS, 'a', encoding='utf-8') as f:
        f.write(json.dumps({{'tool': tool, 'argv': argv, 'stdin_len': stdin_len}}) + '\\n')
"""
        _write_exec(
            self.stub_bin / "systemctl",
            "#!/usr/bin/env python3\n" + common + """
st = load_st()
argv = sys.argv[1:]
log('systemctl', argv)
if st.get('fail_step') == 'systemctl:' + (argv[0] if argv else ''):
    st['fail_step'] = None
    save_st(st)
    sys.stderr.write('simulated systemctl failure\\n')
    sys.exit(1)
if argv and argv[0] == 'restart' and 'studio-app.service' in argv:
    st['restarts'] = st.get('restarts', 0) + 1
    save_st(st)
if argv and argv[0] == 'start' and 'studio-copies.service' in argv:
    if st.get('copies_start_fail'):
        sys.stderr.write(st['copies_start_fail'] + '\\n')
        sys.exit(1)
    sys.exit(0)
if argv and argv[0] == 'show' and 'studio-copies.service' in argv:
    print(f"Result={st.get('copies_result', 'success')}")
    print(f"ExecMainStatus={st.get('copies_exit', '0')}")
    sys.exit(0)
if argv and argv[0] == 'is-active':
    print('active' if st.get('active', True) else 'inactive')
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "useradd",
            "#!/usr/bin/env python3\n" + common + """
st = load_st()
argv = sys.argv[1:]
log('useradd', argv)
if st.get('fail_step') == 'useradd':
    st['fail_step'] = None
    save_st(st)
    sys.exit(1)
st['user_exists'] = True
if '-c' in argv: st['user_gecos'] = argv[argv.index('-c') + 1]
if '-s' in argv: st['user_shell'] = argv[argv.index('-s') + 1]
if '-d' in argv: st['user_home'] = argv[argv.index('-d') + 1]
save_st(st)
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "userdel",
            "#!/usr/bin/env python3\n" + common + """
st = load_st()
argv = sys.argv[1:]
log('userdel', argv)
st['user_exists'] = False
save_st(st)
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "getent",
            "#!/usr/bin/env python3\n" + common + """
st = load_st()
argv = sys.argv[1:]
log('getent', argv)
if argv[:2] == ['passwd', 'studio-app']:
    if not st.get('user_exists'):
        sys.exit(2)
    print(f"studio-app:x:998:998:{st['user_gecos']}:{st['user_home']}:{st['user_shell']}")
    sys.exit(0)
if argv[:2] == ['group', 'studio-app']:
    if not st.get('user_exists'):
        sys.exit(2)
    print("studio-app:x:998:")
    sys.exit(0)
sys.exit(2)
""",
        )
        _write_exec(
            self.stub_bin / "docker",
            "#!/usr/bin/env python3\n" + common + """
st = load_st()
argv = sys.argv[1:]
stdin_data = ''
if not sys.stdin.isatty():
    try: stdin_data = sys.stdin.read()
    except Exception: stdin_data = ''
# Never log stdin contents (may contain DB password SQL)!
log('docker', argv, stdin_len=len(stdin_data))
if st.get('fail_step') == 'docker':
    st['fail_step'] = None
    save_st(st)
    sys.exit(1)
joined = ' '.join(argv)
if '--user' in argv and 'nobody' in argv and 'psql' in argv:
    if st.get('studio_nopass_open'):
        print('1')
        sys.exit(0)
    sys.stderr.write('psql: error: connection to server on socket failed: FATAL:  Peer authentication failed for user "studio"\\n')
    sys.exit(2)
if 'pg_hba_file_rules' in stdin_data:
    if st.get('pg_rules_ok', True):
        print(json.dumps([
            {'type': 'local', 'database': ['all'], 'user_name': ['studio'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_admin'], 'error': None},
            {'type': 'local', 'database': ['studio'], 'user_name': ['studio_app_host'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_host'], 'error': None},
            {'type': 'local', 'database': ['studio'], 'user_name': ['studio_app'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_app'], 'error': None},
            {'type': 'local', 'database': ['studio'], 'user_name': ['all'], 'address': None, 'netmask': None, 'auth_method': 'reject', 'options': None, 'error': None},
        ]))
    else:
        print(json.dumps([
            {'type': 'local', 'database': ['all'], 'user_name': ['all'], 'address': None, 'netmask': None, 'auth_method': 'trust', 'options': None, 'error': None},
        ]))
    sys.exit(0)
if 'pg_ident_file_mappings' in stdin_data:
    if st.get('pg_rules_ok', True):
        print(json.dumps([
            {'map_name': 'studio_admin', 'sys_name': 'postgres', 'pg_username': 'studio', 'error': None},
            {'map_name': 'studio_host', 'sys_name': 'root', 'pg_username': 'studio_app_host', 'error': None},
            {'map_name': 'studio_app', 'sys_name': 'studio-app', 'pg_username': 'studio_app', 'error': None},
            {'map_name': 'studio_app', 'sys_name': 'root', 'pg_username': 'studio_app', 'error': None},
        ]))
    else:
        print('[]')
    sys.exit(0)
if 'pg_settings' in stdin_data:
    if st.get('pg_log_ok', True):
        print(json.dumps({
            'log_error_verbosity': 'terse',
            'log_statement': 'none',
            'log_min_error_statement': 'panic',
            'log_min_messages': 'fatal',
            'log_parameter_max_length': '0',
            'log_parameter_max_length_on_error': '0',
            'log_min_duration_statement': '-1',
        }))
    else:
        print(json.dumps({
            'log_error_verbosity': 'default',
            'log_statement': 'none',
            'log_min_error_statement': 'error',
            'log_min_messages': 'warning',
            'log_parameter_max_length': '0',
            'log_parameter_max_length_on_error': '0',
            'log_min_duration_statement': '-1',
        }))
    sys.exit(0)
if 'applied_migration' in joined or 'applied_migration' in stdin_data:
    print(('002_van.sql=' + 'a' * 64) if st.get('frozen') else '')
    sys.exit(0)
if 'ALTER ROLE studio_app' in stdin_data:
    if 'PASSWORD' not in stdin_data:
        sys.exit(2)
    if st.get('fail_step') == 'alter_role':
        st['fail_step'] = None
        save_st(st)
        sys.exit(1)
    # Record only length/marker, never the secret!
    st['role_password_set'] = True
    save_st(st)
    sys.exit(0)
if 'studio_app' in joined and 'pg_roles' in joined:
    print('t' if st.get('role_exists', True) else 'f')
    sys.exit(0)
if argv and argv[0] == 'inspect':
    print('[{"State":{"Running":true}}]')
    sys.exit(0)
if argv and argv[0] in ('run', 'rm', 'stop'):
    sys.exit(0)
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "chown",
            "#!/usr/bin/env python3\n" + common + """
log('chown', sys.argv[1:])
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "tailscale",
            "#!/usr/bin/env python3\n" + common + """
st = load_st()
argv = sys.argv[1:]
log('tailscale', argv)
if 'funnel' in argv:
    sys.stderr.write('funnel is forbidden\\n')
    sys.exit(99)
if 'status' in argv and '--json' in argv:
    if 'serve' in argv:
        if st.get('funnel_on'):
            print(json.dumps({'TCP': {'443': {'HTTPS': True}}, 'AllowFunnel': {'studio-app.ts.net:443': True}}))
        else:
            print(json.dumps({'TCP': {'443': {'HTTPS': True}}, 'AllowFunnel': {'studio-app.ts.net:443': False}}))
    else:
        print(json.dumps({
            'BackendState': st.get('ts_backend_state', 'Running'),
            'Self': {'DNSName': 'studio-app.ts.net.'},
        }))
    sys.exit(0)
sys.exit(0)
""",
        )

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        env["STUDIO_APP_ALLOW_NONROOT_TEST"] = "1"
        return env

    def _run_install(self, *extra: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        cmd = [
            sys.executable,
            str(APP_INSTALL),
            "--root",
            str(self.root),
            "--source",
            str(REPO_ROOT),
            "--web-dir",
            str(self.web_src),
            "--origin",
            "https://studio-app.ts.net",
            "--now",
            "2027-01-11T02:00:00Z",  # 11:00 KST Monday (allowed)
            *extra,
        ]
        return subprocess.run(cmd, env=env or self._env(), capture_output=True, text=True, timeout=30)

    def _read_calls(self) -> list[dict]:
        if not self.calls_log.exists():
            return []
        return [json.loads(line) for line in self.calls_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _set_state(self, **kw) -> None:
        st = json.loads(self.state_file.read_text(encoding="utf-8"))
        st.update(kw)
        self.state_file.write_text(json.dumps(st), encoding="utf-8")

    def _get_state(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    # ---- Deciding Case 1: no --do changes nothing ----
    def test_01_dry_run_changes_nothing(self) -> None:
        before_fs = _snapshot_tree(self.root)
        res = self._run_install("--copy-settings", str(self.copy_settings))
        self.assertEqual(res.returncode, 0, res.stderr)
        after_fs = _snapshot_tree(self.root)
        self.assertEqual(before_fs, after_fs)
        calls = self._read_calls()
        mutating = [c for c in calls if c["tool"] in ("useradd", "userdel", "systemctl", "chown")]
        self.assertEqual(mutating, [], f"dry run executed mutating commands: {mutating}")
        # Output lists every kept unit and key path, and NONE of the removed ones
        for needle in (
            "studio-app.service",
            "studio-tailscale.service",
            "studio-copies.timer",
            "studio-copies.service",
            "db-password",
            "manifest.json",
            "/var/lib/studio-app",
        ):
            self.assertIn(needle, res.stdout)
        for gone in ("studio-probe", "studio.slice", "trial"):
            self.assertNotIn(gone, res.stdout.lower())

    # ---- Deciding Case 2: interrupted at each step then re-run ----
    def test_02_interrupted_then_rerun_no_duplicate_no_new_secret(self) -> None:
        self._set_state(fail_step="useradd")
        r1 = self._run_install("--do", "--skip-health")
        self.assertNotEqual(r1.returncode, 0)

        # Re-run to completion
        r2 = self._run_install("--do", "--skip-health")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        secret_path = self.root / "etc/studio-app/db-password"
        self.assertTrue(secret_path.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(secret_path).st_mode), 0o600)
        secret1 = secret_path.read_text(encoding="utf-8").strip()
        self.assertEqual(len(bytes.fromhex(secret1)), 32)

        # Simulate interruption before systemctl daemon-reload and re-run
        self._set_state(fail_step="systemctl:daemon-reload")
        r3 = self._run_install("--do", "--skip-health", "--version", "v-retry")
        self.assertNotEqual(r3.returncode, 0)
        r4 = self._run_install("--do", "--skip-health", "--version", "v-retry")
        self.assertEqual(r4.returncode, 0, r4.stderr)

        secret2 = secret_path.read_text(encoding="utf-8").strip()
        self.assertEqual(secret1, secret2, "secret must never be regenerated on re-run")
        # Only one successful useradd happened across all retries (r1 failed useradd, r2 created, r3/r4 did not)
        r2_and_later_useradds = [c for c in self._read_calls() if c["tool"] == "useradd"]
        self.assertEqual(len(r2_and_later_useradds), 2)

    # ---- Deciding Case 3: second run without change restarts nothing ----
    def test_03_second_run_unchanged_restarts_nothing(self) -> None:
        r1 = self._run_install("--do", "--skip-health", "--version", "v1")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        restarts_after_first = self._get_state().get("restarts", 0)
        self.calls_log.unlink(missing_ok=True)

        r2 = self._run_install("--do", "--skip-health", "--version", "v1")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self._get_state().get("restarts", 0), restarts_after_first)
        calls = self._read_calls()
        self.assertEqual([c for c in calls if c["tool"] == "systemctl" and c["argv"][:1] == ["restart"]], [])

    # ---- Deciding Case 4: changed migration after freeze-schema is refused ----
    def test_04_frozen_schema_refuses_changed_migration_file(self) -> None:
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            parsed_socket = admin_dsn.split("host=")[1].split("&")[0]
            from urllib.parse import unquote
            sock_dir = unquote(parsed_socket)
            # Build a fake docker wrapper that forwards psql to the real local Cluster
            docker_stub = self.stub_bin / "docker"
            orig_docker = docker_stub.read_text(encoding="utf-8")
            pg_bin = cluster.home / "usr/lib/postgresql/17/bin"
            psql_bin = str(pg_bin / "psql")
            ld_lib = str(cluster.home / "so")
            _write_exec(
                docker_stub,
                f"""#!/usr/bin/env python3
import json, os, subprocess, sys
argv = sys.argv[1:]
if '--user' in argv and 'nobody' in argv and 'psql' in argv:
    if os.environ.get('STUDIO_TEST_TRUST_OPEN') == '1':
        print('1')
        sys.exit(0)
    sys.stderr.write('psql: error: FATAL:  Peer authentication failed for user "studio"\\n')
    sys.exit(2)
if len(argv) >= 4 and argv[0] == 'exec' and 'psql' in argv:
    stdin_data = ''
    if not sys.stdin.isatty():
        try: stdin_data = sys.stdin.read()
        except Exception: stdin_data = ''
    if 'pg_hba_file_rules' in stdin_data:
        print(json.dumps([
            {{'type': 'local', 'database': ['all'], 'user_name': ['studio'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_admin'], 'error': None}},
            {{'type': 'local', 'database': ['studio'], 'user_name': ['studio_app_host'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_host'], 'error': None}},
            {{'type': 'local', 'database': ['studio'], 'user_name': ['studio_app'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_app'], 'error': None}},
            {{'type': 'local', 'database': ['studio'], 'user_name': ['all'], 'address': None, 'netmask': None, 'auth_method': 'reject', 'options': None, 'error': None}},
        ]))
        sys.exit(0)
    if 'pg_ident_file_mappings' in stdin_data:
        print(json.dumps([
            {{'map_name': 'studio_admin', 'sys_name': 'postgres', 'pg_username': 'studio', 'error': None}},
            {{'map_name': 'studio_host', 'sys_name': 'root', 'pg_username': 'studio_app_host', 'error': None}},
            {{'map_name': 'studio_app', 'sys_name': 'studio-app', 'pg_username': 'studio_app', 'error': None}},
            {{'map_name': 'studio_app', 'sys_name': 'root', 'pg_username': 'studio_app', 'error': None}},
        ]))
        sys.exit(0)
    if 'pg_settings' in stdin_data:
        print(json.dumps({{
            'log_error_verbosity': 'terse',
            'log_statement': 'none',
            'log_min_error_statement': 'panic',
            'log_min_messages': 'fatal',
            'log_parameter_max_length': '0',
            'log_parameter_max_length_on_error': '0',
            'log_min_duration_statement': '-1',
        }}))
        sys.exit(0)
    idx = argv.index('psql')
    psql_args = argv[idx + 1:]
    # Rewrite container socket path to real test cluster socket dir
    out = []
    i = 0
    while i < len(psql_args):
        if psql_args[i] == '-h' and i + 1 < len(psql_args):
            out.extend(['-h', {sock_dir!r}])
            i += 2
        else:
            out.append(psql_args[i])
            i += 1
    env = {{"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": {ld_lib!r}}}
    prefix = ["unshare", "--user"] if os.getuid() == 0 else []
    res = subprocess.run([*prefix, {psql_bin!r}, *out], input=stdin_data, text=True, env=env)
    sys.exit(res.returncode)
sys.exit(0)
""",
            )
            try:
                # Copy repo migrations into a temp source tree
                tmp_src = self.tmp / "src_mig"
                shutil.copytree(REPO_ROOT / "studio", tmp_src / "studio")
                shutil.copytree(REPO_ROOT / "deploy", tmp_src / "deploy")
                shutil.copytree(REPO_ROOT / "db", tmp_src / "db")

                # First install applies 001 and 002 in order and reads them back
                r1 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do", "--skip-health",
                        "--root", str(self.root),
                        "--source", str(tmp_src),
                        "--web-dir", str(self.web_src),
                        "--origin", "https://studio-app.ts.net",
                        "--db-user", "postgres",
                        "--db-name", "postgres",
                        "--db-socket", sock_dir,
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r1.returncode, 0, r1.stderr)
                out1 = json.loads(r1.stdout.strip().splitlines()[-1])
                self.assertIn("002_van.sql", out1.get("applied_migrations", []))

                # Verify both 001 (raw.import) and 002 (app.applied_migration) were applied
                with db.connect(admin_dsn) as conn:
                    self.assertIsNotNone(conn.one("SELECT to_regclass('raw.import')")[0])
                    self.assertIsNotNone(conn.one("SELECT to_regprocedure('api.commit(jsonb,jsonb,jsonb)')")[0])
                    self.assertEqual(conn.one("SELECT count(*) FROM app.applied_migration WHERE name = '002_van.sql'")[0], 1)

                # Freeze schema, then tamper with 002_van.sql -> installer must refuse!
                from studio.app_host import host_freeze_schema
                mnu = self.root / "var/lib/studio-app/must-not-undo.jsonl"
                host_freeze_schema(admin_dsn, migration_path=tmp_src / "db/migrations/002_van.sql", must_not_undo_path=mnu)
                mig002 = tmp_src / "db/migrations/002_van.sql"
                mig002.write_text(mig002.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")
                chk = self.tmp / "ok_check.sh"
                _write_exec(chk, '#!/bin/sh\necho \'{"ok":true,"newest_whole":true,"newest_age_seconds":10}\'\n')
                r2 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do", "--skip-health",
                        "--root", str(self.root),
                        "--source", str(tmp_src),
                        "--web-dir", str(self.web_src),
                        "--origin", "https://studio-app.ts.net",
                        "--db-user", "postgres",
                        "--db-name", "postgres",
                        "--db-socket", sock_dir,
                        "--copy-settings", str(self.copy_settings),
                        "--check-copy-cmd", str(chk),
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(r2.returncode, 0)
                self.assertIn("002_van.sql", (r2.stdout + r2.stderr))
            finally:
                docker_stub.write_text(orig_docker, encoding="utf-8")
                os.chmod(docker_stub, 0o755)
        finally:
            cluster.stop()

    # ---- Deciding Case 5: KST window boundaries ----
    def test_05_kst_window_boundaries(self) -> None:
        cases = [
            (datetime(2027, 1, 11, 11, 59, tzinfo=KST), True),   # Mon 11:59 -> allowed
            (datetime(2027, 1, 11, 12, 0, tzinfo=KST), False),   # Mon 12:00 -> refused
            (datetime(2027, 1, 11, 20, 0, tzinfo=KST), False),   # Mon 20:00 -> refused
            (datetime(2027, 1, 11, 20, 1, tzinfo=KST), True),    # Mon 20:01 -> allowed
            (datetime(2027, 1, 16, 15, 0, tzinfo=KST), True),    # Sat 15:00 -> allowed
        ]
        for dt, allowed in cases:
            iso = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            r = self._run_install("--do", "--skip-health", "--now", iso, "--version", "v1")
            if allowed:
                self.assertEqual(r.returncode, 0, f"expected allowed at {dt}: {r.stderr}")
            else:
                self.assertNotEqual(r.returncode, 0, f"expected refused at {dt}")
                self.assertIn("12:00", r.stdout + r.stderr)

    # ---- Deciding Case 6: frozen schema requires whole copy < 24h old ----
    def test_06_frozen_schema_refuses_bad_or_stale_copy(self) -> None:
        self._set_state(frozen=True)
        for label, payload in (
            ("damaged", {"ok": False, "newest_whole": False, "newest_age_seconds": 60}),
            ("stale", {"ok": True, "newest_whole": True, "newest_age_seconds": 90000}),
        ):
            chk = self.tmp / f"chk_{label}.sh"
            _write_exec(chk, f"#!/bin/sh\necho '{json.dumps(payload)}'\n")
            r = self._run_install(
                "--do",
                "--skip-health",
                "--copy-settings",
                str(self.copy_settings),
                "--check-copy-cmd",
                str(chk),
            )
            self.assertNotEqual(r.returncode, 0, f"should refuse {label} copy")

    # ---- Deciding Case 7: foreign file / user / unit refused and named ----
    def test_07_foreign_user_unit_and_file_refused_and_named(self) -> None:
        # Foreign user
        self._set_state(user_exists=True, user_gecos="someone else", user_shell="/bin/bash", user_home="/home/other")
        r_user = self._run_install("--do", "--skip-health")
        self.assertNotEqual(r_user.returncode, 0)
        self.assertIn("studio-app", r_user.stdout + r_user.stderr)
        self._set_state(user_exists=False, user_gecos="studio-app service", user_shell="/usr/sbin/nologin", user_home="/nonexistent")

        # Foreign unit file
        unit_dir = self.root / "etc/systemd/system"
        unit_dir.mkdir(parents=True, exist_ok=True)
        foreign_unit = unit_dir / "studio-app.service"
        foreign_unit.write_text("[Unit]\nDescription=someone else\n", encoding="utf-8")
        r_unit = self._run_install("--do", "--skip-health")
        self.assertNotEqual(r_unit.returncode, 0)
        self.assertIn(str(foreign_unit), r_unit.stdout + r_unit.stderr)
        foreign_unit.unlink()

        # Foreign file in /usr/local/bin
        bin_dir = self.root / "usr/local/bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        foreign_bin = bin_dir / "studio-app-serve"
        foreign_bin.write_text("#!/bin/sh\necho foreign\n", encoding="utf-8")
        r_bin = self._run_install("--do", "--skip-health")
        self.assertNotEqual(r_bin.returncode, 0)
        self.assertIn(str(foreign_bin), r_bin.stdout + r_bin.stderr)

    # ---- Deciding Case 8: secret nowhere in units, logs, output, argv, repo ----
    def test_08_secret_nowhere_except_root_only_file(self) -> None:
        r = self._run_install("--do", "--skip-health", "--copy-settings", str(self.copy_settings))
        self.assertEqual(r.returncode, 0, r.stderr)
        secret = (self.root / "etc/studio-app/db-password").read_text(encoding="utf-8").strip()
        self.assertGreaterEqual(len(secret), 64)

        self.assertNotIn(secret, r.stdout)
        self.assertNotIn(secret, r.stderr)
        self.assertNotIn(secret, self.calls_log.read_text(encoding="utf-8"))
        for unit in (self.root / "etc/systemd/system").glob("*"):
            self.assertNotIn(secret, unit.read_text(encoding="utf-8"), unit.name)
        for cfg in (self.root / "etc/studio-app").glob("*"):
            if cfg.name != "db-password":
                self.assertNotIn(secret, cfg.read_text(encoding="utf-8"), cfg.name)
        # Never in repo
        grep_res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "grep", "-F", secret],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(grep_res.returncode, 0)

    # ---- Deciding Case 9: tailscale installed NOT started; copies timer conditional ----
    def test_09_tailscale_not_started_and_copies_timer_conditional(self) -> None:
        # Without copy settings: studio-copies.timer is installed, NOT started/enabled
        r1 = self._run_install("--do", "--skip-health", "--version", "v1")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        calls1 = [c["argv"] for c in self._read_calls() if c["tool"] == "systemctl"]
        self.assertFalse(any("studio-tailscale.service" in a and a[0] in ("start", "enable", "restart") for a in calls1))
        self.assertFalse(any("studio-copies.timer" in a and a[0] in ("start", "enable", "restart") for a in calls1))
        self.assertTrue((self.root / "etc/systemd/system/studio-tailscale.service").is_file())
        self.assertTrue((self.root / "etc/systemd/system/studio-copies.timer").is_file())

        # With copy settings naming copy_place and recipients: studio-copies.timer IS enabled/started
        self.calls_log.unlink(missing_ok=True)
        r2 = self._run_install("--do", "--skip-health", "--version", "v1", "--copy-settings", str(self.copy_settings))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        calls2 = [c["argv"] for c in self._read_calls() if c["tool"] == "systemctl"]
        self.assertTrue(any("studio-copies.timer" in a and ("enable" in a or "start" in a) for a in calls2))
        self.assertFalse(any("studio-tailscale.service" in a and a[0] in ("start", "enable", "restart") for a in calls2))

    # ---- Deciding Case 10: deploy/app-remove removes exactly what was added ----
    def test_10_app_remove_leaves_db_files_and_copies(self) -> None:
        prep = subprocess.run(
            [sys.executable, str(APP_INSTALL), "--root", str(self.root), "--prepare"],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(prep.returncode, 0, prep.stderr)
        copies_etc = self.root / "etc/studio-copies"
        self.assertTrue(copies_etc.is_dir())
        self.assertEqual(stat.S_IMODE(os.stat(copies_etc).st_mode), 0o700)
        (copies_etc / "copies.json").write_text("{}\n", encoding="utf-8")
        (copies_etc / "pub.asc").write_text("key\n", encoding="utf-8")

        r1 = self._run_install("--do", "--skip-health", "--copy-settings", str(self.copy_settings))
        self.assertEqual(r1.returncode, 0, r1.stderr)
        # Put simulated DB, files, and copy data
        for p in (
            self.root / "var/lib/studio/pg/PG_VERSION",
            self.root / "var/lib/studio/files/sample.bin",
            self.root / "var/lib/studio/inbox/in.csv",
            self.copy_place / "20270111T000000Z-000001.tar.zst.gpg",
        ):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("keep-me\n", encoding="utf-8")

        rem = subprocess.run(
            [sys.executable, str(APP_REMOVE), "--root", str(self.root), "--do"],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(rem.returncode, 0, rem.stderr)
        # Removed:
        self.assertFalse((self.root / "etc/systemd/system/studio-app.service").exists())
        self.assertFalse((self.root / "etc/systemd/system/studio-tailscale.service").exists())
        self.assertFalse((self.root / "etc/systemd/system/studio-copies.timer").exists())
        self.assertFalse((self.root / "etc/studio-app").exists())
        self.assertFalse((self.root / "opt/studio-app").exists())
        self.assertFalse((self.root / "usr/local/bin/studio-app-serve").exists())
        self.assertFalse(self._get_state()["user_exists"])
        # Left intact:
        self.assertTrue((self.root / "var/lib/studio/pg/PG_VERSION").is_file())
        self.assertTrue((self.root / "var/lib/studio/files/sample.bin").is_file())
        self.assertTrue((self.root / "var/lib/studio/inbox/in.csv").is_file())
        self.assertTrue((self.copy_place / "20270111T000000Z-000001.tar.zst.gpg").is_file())
        self.assertTrue((copies_etc / "copies.json").is_file())
        self.assertTrue((copies_etc / "pub.asc").is_file())
        self.assertIn("database", rem.stdout.lower())
        self.assertIn("/etc/studio-copies", rem.stdout)

    def test_10b_app_remove_refuses_delete_when_stop_fails(self) -> None:
        r1 = self._run_install("--do", "--skip-health", "--copy-settings", str(self.copy_settings))
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self._set_state(fail_step="systemctl:disable")
        rem = subprocess.run(
            [sys.executable, str(APP_REMOVE), "--root", str(self.root), "--do"],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(rem.returncode, 0)
        self.assertTrue((self.root / "etc/systemd/system/studio-app.service").is_file())
        self.assertTrue((self.root / "opt/studio-app").is_dir())
        self.assertTrue((self.root / "etc/studio-app").is_dir())

    # ---- Deciding Case 11: serve-app started by hand as root is refused ----
    def test_11_serve_app_refuses_root(self) -> None:
        if os.geteuid() != 0:
            self.skipTest("not running as root")
        sock = self.tmp / "app.sock"
        r1 = subprocess.run(
            [
                sys.executable,
                str(APP_SERVE),
                "--socket",
                str(sock),
                "--static",
                str(self.web_src),
                "--origin",
                "https://studio-app.ts.net",
                "--must-not-undo",
                str(self.tmp / "mnu.jsonl"),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("root", (r1.stdout + r1.stderr).lower())

        r2 = subprocess.run(
            [
                sys.executable,
                "-m",
                "studio",
                "serve-app",
                "--socket",
                str(sock),
                "--static",
                str(self.web_src),
                "--origin",
                "https://studio-app.ts.net",
                "--must-not-undo",
                str(self.tmp / "mnu.jsonl"),
            ],
            env={**os.environ, "DATABASE_URL": "postgres://studio_app:pw@/studio?host=/tmp"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("root", (r2.stdout + r2.stderr).lower())

    # ---- Deciding Case 12: systemd-analyze verify and security ----
    def test_12_systemd_analyze_verify_and_security(self) -> None:
        if shutil.which("systemd-analyze") is None:
            self.skipTest("systemd-analyze not installed")
        r = self._run_install("--do", "--skip-health", "--copy-settings", str(self.copy_settings))
        self.assertEqual(r.returncode, 0, r.stderr)
        unit_dir = self.root / "etc/systemd/system"
        unit_files = sorted(
            p for p in unit_dir.iterdir()
            if p.suffix in (".service", ".timer", ".slice")
        )
        self.assertEqual(
            [p.name for p in unit_files],
            ["studio-app.service", "studio-copies.service", "studio-copies.timer", "studio-tailscale.service"],
        )
        # Verify unit invariants: StateDirectory, socket dir bind, own CPUWeight/MemoryMax, copies hardening
        app_txt = (unit_dir / "studio-app.service").read_text(encoding="utf-8")
        self.assertIn("StateDirectory=studio-app", app_txt)
        self.assertIn("BindPaths=/var/lib/studio/run:/run/studio-app-pg", app_txt)
        self.assertNotIn(".s.PGSQL.5432", app_txt)
        self.assertIn("MemoryMax=300M", app_txt)
        self.assertIn("CPUWeight=", app_txt)
        self.assertNotIn("studio.slice", app_txt)
        copies_txt = (unit_dir / "studio-copies.service").read_text(encoding="utf-8")
        self.assertIn("ProtectSystem=strict", copies_txt)
        self.assertIn("MemoryMax=300M", copies_txt)
        self.assertIn("PrivateTmp=yes", copies_txt)
        self.assertIn("ReadWritePaths=", copies_txt)
        self.assertNotIn("studio.slice", copies_txt)
        self.assertFalse(any("studio.copies tidy" in ln for ln in copies_txt.splitlines()))
        for uf in unit_files:
            ver = subprocess.run(
                ["systemd-analyze", "verify", str(uf)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            # Filter warnings about missing ExecStart binary at host path (not installed on host)
            fatal = [
                ln for ln in (ver.stdout + "\n" + ver.stderr).splitlines()
                if ln.strip()
                and "not executable" not in ln.lower()
                and "does not exist" not in ln.lower()
                and "no such file or directory" not in ln.lower()
                and "not found" not in ln.lower()
                and not ln.startswith("/usr/lib/systemd/system/")  # a unit of the machine's own system, not ours
            ]
            self.assertEqual(fatal, [], f"systemd-analyze verify failed for {uf.name}: {fatal}")

        sec = subprocess.run(
            ["systemd-analyze", "security", "--offline=true", str(unit_dir / "studio-app.service")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if sec.returncode and "/run/systemd" in sec.stderr:
            self.skipTest("the units verify; 'security' needs a machine that runs systemd")
        self.assertEqual(sec.returncode, 0, sec.stderr)
        self.assertIn("Overall exposure level", sec.stdout)

    # ---- Deciding Case 13 (H37): origin required, --no-address-yet, health always checked, container restart ----
    def test_13_origin_required_and_no_address_yet(self) -> None:
        # Missing both --origin and --no-address-yet with --do -> refused
        r_miss = subprocess.run(
            [
                sys.executable, str(APP_INSTALL),
                "--do", "--skip-health",
                "--root", str(self.root),
                "--source", str(REPO_ROOT),
                "--web-dir", str(self.web_src),
                "--now", "2027-01-11T02:00:00Z",
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(r_miss.returncode, 0)
        self.assertIn("origin", (r_miss.stdout + r_miss.stderr).lower())

        # --no-address-yet succeeds, records flag, and says so
        r_no = subprocess.run(
            [
                sys.executable, str(APP_INSTALL),
                "--do", "--skip-health",
                "--no-address-yet",
                "--root", str(self.root),
                "--source", str(REPO_ROOT),
                "--web-dir", str(self.web_src),
                "--now", "2027-01-11T02:00:00Z",
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(r_no.returncode, 0, r_no.stderr)
        cfg = json.loads((self.root / "etc/studio-app/config.json").read_text(encoding="utf-8"))
        self.assertTrue(cfg.get("no_address_yet"))
        self.assertIn("body", (r_no.stdout + r_no.stderr).lower())

        # studio-app-serve with no_address_yet refuses every POST (body) with 403
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            apply_migration(admin_dsn)
            svc_dsn = load_academy(admin_dsn)
            sock = self.tmp / "no_addr.sock"
            mnu = self.tmp / "no_addr_mnu.jsonl"
            from studio.undo_list import init_must_not_undo
            init_must_not_undo(mnu)
            serve_mod = _load_mod("studio_app_serve_test", APP_SERVE)
            from studio.web import AppServer
            srv = AppServer(
                socket_path=sock,
                static_dir=self.web_src,
                origin=serve_mod.NO_ADDRESS_ORIGIN,
                dsn=svc_dsn,
                must_not_undo_path=mnu,
            )
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                body = json.dumps({"kind": "phone"}).encode("utf-8")
                req = (
                    b"POST /api/devices/register HTTP/1.1\r\n"
                    b"Host: localhost\r\n"
                    b"Origin: https://studio-app.ts.net\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Tailscale-User-Login: head@example.invalid\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(sock))
                s.sendall(req)
                resp = s.recv(4096)
                s.close()
                self.assertTrue(resp.startswith(b"HTTP/1.1 403"), resp)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            cluster.stop()

    def test_13b_health_checked_every_run_and_broken_run_finished(self) -> None:
        r1 = self._run_install("--do", "--skip-health", "--version", "v1")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        fail_h = self.tmp / "fail_h.sh"
        _write_exec(fail_h, "#!/bin/sh\nexit 1\n")
        # Nothing changed on rerun, but service is unhealthy -> MUST NOT print ok: true
        r2 = self._run_install("--do", "--version", "v1", "--health-timeout", "0.3", "--health-cmd", str(fail_h))
        self.assertNotEqual(r2.returncode, 0)
        self.assertNotIn('"ok": true', r2.stdout)

        # Simulate broken run that swapped link / left pending marker before restart
        ok_h = self.tmp / "ok_h.sh"
        _write_exec(ok_h, "#!/bin/sh\nexit 0\n")
        (self.root / "opt/studio-app/.install-pending").write_text("v1\n", encoding="utf-8")
        self.calls_log.unlink(missing_ok=True)
        r3 = self._run_install("--do", "--version", "v1", "--health-timeout", "1.0", "--health-cmd", str(ok_h))
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertFalse((self.root / "opt/studio-app/.install-pending").exists())
        calls = [c["argv"] for c in self._read_calls() if c["tool"] == "systemctl"]
        self.assertTrue(any(a[:2] == ["restart", "studio-app.service"] for a in calls))

    def test_13c_container_restart_next_press_works_without_app_restart(self) -> None:
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            apply_migration(admin_dsn)
            svc_dsn = load_academy(admin_dsn)
            from studio.service import StoreService
            svc = StoreService(svc_dsn, device_cookies=test_device_cookies(admin_dsn))
            try:
                p1 = {
                    "press": "h37-before-pg-restart",
                    "action": "child_absent",
                    "input": {"child": "c01", "date": "2027-01-11"},
                    "saw": {"gen": 1, "day": 0},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": "2027-01-11T12:05:00+09:00",
                    "clock_off": 0,
                }
                st1, res1 = svc.request("phone", "POST", "/api/press", p1, role="head")
                self.assertEqual(st1, 200, res1)
                # Remember socket inode before restart
                sock_file = Path(cluster.dir) / "run" / ".s.PGSQL.5432"
                inode_before = (os.stat(sock_file).st_ino, os.stat(sock_file).st_ctime_ns)      # a number of a file is used again; its birth is not
                # Restart PostgreSQL in place (new socket file in the same bound directory)
                cluster._run("pg_ctl", "-D", f"{cluster.dir}/data", "-m", "immediate", "-w",
                             "-l", f"{cluster.dir}/log", "-o",
                             f"-c listen_addresses='' -c unix_socket_directories={cluster.dir}/run", "restart")
                inode_after = (os.stat(sock_file).st_ino, os.stat(sock_file).st_ctime_ns)
                self.assertNotEqual(inode_before, inode_after)
                # First call hits the stale pooled connection; service drops it and raises OutcomeUnknown (503).
                # The next press reconnects automatically through the bound socket directory without restarting!
                from studio.service import OutcomeUnknown
                p2 = {
                    "press": "h37-after-pg-restart",
                    "action": "child_absent",
                    "input": {"child": "c02", "date": "2027-01-11"},
                    "saw": {"gen": 1, "day": 1},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": "2027-01-11T12:06:00+09:00",
                    "clock_off": 0,
                }
                with self.assertRaises(OutcomeUnknown):
                    svc.request("phone", "POST", "/api/press", p2, role="head")
                st2, res2 = svc.request("phone", "POST", "/api/press", p2, role="head")
                self.assertEqual(st2, 200, res2)
                self.assertEqual(res2.get("result"), "done", res2)
            finally:
                svc.close()
        finally:
            cluster.stop()

    # ---- Deciding Case 14: studio app address-on refuses missing socket, signed out, and funnel ----
    def test_14_address_on_verifies_funnel_off(self) -> None:
        from studio.app_host import host_address_on

        ts_sock = self.tmp / "tailscaled.sock"
        app_sock = self.tmp / "app.sock"
        with mock.patch.dict(os.environ, self._env()):
            # Missing socket refused in words
            st_miss, out_miss = host_address_on(tailscale_socket=ts_sock, app_socket=app_sock)
            self.assertGreaterEqual(st_miss, 400)
            self.assertEqual(out_miss["code"], "tailscale_socket_missing")
            self.assertIn("studio-tailscale.service", out_miss.get("detail", ""))

            # Socket exists but not signed in refused in words
            ts_sock.touch()
            self._set_state(ts_backend_state="NeedsLogin")
            st_out, out_out = host_address_on(tailscale_socket=ts_sock, app_socket=app_sock)
            self.assertGreaterEqual(st_out, 400)
            self.assertEqual(out_out["code"], "tailscale_not_signed_in")
            self.assertIn("up --hostname=", out_out.get("detail", ""))

            # Signed in with funnel off succeeds
            self._set_state(ts_backend_state="Running", funnel_on=False)
            st_ok, out_ok = host_address_on(tailscale_socket=ts_sock, app_socket=app_sock)
            self.assertEqual(st_ok, 200)
            self.assertTrue(out_ok["ok"])
            self.assertFalse(out_ok["funnel"])

            self._set_state(funnel_on=True)
            st_bad, out_bad = host_address_on(tailscale_socket=ts_sock, app_socket=app_sock)
            self.assertGreaterEqual(st_bad, 400)
            self.assertEqual(out_bad["code"], "funnel_detected")

    def test_14b_app_install_refuses_noisy_pg_log_settings(self) -> None:
        self._set_state(pg_log_ok=False)
        for flags in ((), ("--do",)):
            r = self._run_install(*flags)
            self.assertNotEqual(r.returncode, 0, f"expected refusal for {flags}")
            lines = [ln for ln in r.stderr.strip().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 1, r.stderr)
            self.assertIn("deploy/install", lines[0], lines[0])
            self.assertIn("log_error_verbosity", lines[0], lines[0])

    # ---- Deciding Case 15: new program doesn't answer -> rollback, both presses kept ----
    def test_15_rollback_keeps_presses_before_and_after(self) -> None:
        # Install v1 first with origin1
        r1 = self._run_install("--do", "--skip-health", "--version", "v1")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        v1_dir = os.readlink(self.root / "opt/studio-app/current")
        v1_cfg = (self.root / "etc/studio-app/config.json").read_text(encoding="utf-8")
        v1_unit = (self.root / "etc/systemd/system/studio-app.service").read_text(encoding="utf-8")
        v1_bin = (self.root / "usr/local/bin/studio-app-serve").read_text(encoding="utf-8")

        # Update to v2 with changed config (different origin) and failing health check -> rolls back everything
        cnt_file = self.tmp / "health_cnt"
        cnt_file.write_text("0", encoding="utf-8")
        fail_new_ok_old = self.tmp / "fail_new_ok_old.sh"
        _write_exec(
            fail_new_ok_old,
            f"""#!/bin/sh
n=$(cat {cnt_file})
n=$((n + 1))
echo "$n" > {cnt_file}
if [ "$n" -le 3 ]; then exit 1; fi
exit 0
""",
        )
        r2 = subprocess.run(
            [
                sys.executable, str(APP_INSTALL),
                "--do", "--root", str(self.root),
                "--source", str(REPO_ROOT),
                "--web-dir", str(self.web_src),
                "--origin", "https://v2.ts.net",
                "--version", "v2",
                "--health-timeout", "0.25",
                "--health-cmd", str(fail_new_ok_old),
                "--now", "2027-01-11T02:00:00Z",
            ],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("rolled back", (r2.stdout + r2.stderr).lower())
        cur_after = os.readlink(self.root / "opt/studio-app/current")
        self.assertEqual(cur_after, v1_dir)
        self.assertEqual((self.root / "etc/studio-app/config.json").read_text(encoding="utf-8"), v1_cfg)
        self.assertEqual((self.root / "etc/systemd/system/studio-app.service").read_text(encoding="utf-8"), v1_unit)
        self.assertEqual((self.root / "usr/local/bin/studio-app-serve").read_text(encoding="utf-8"), v1_bin)

        # If previous version ALSO fails health check -> says so and stops studio-app.service
        always_fail = self.tmp / "always_fail.sh"
        _write_exec(always_fail, "#!/bin/sh\nexit 1\n")
        self.calls_log.unlink(missing_ok=True)
        r3 = self._run_install("--do", "--version", "v3", "--health-timeout", "0.25", "--health-cmd", str(always_fail))
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("stopped", (r3.stdout + r3.stderr).lower())
        calls3 = [c["argv"] for c in self._read_calls() if c["tool"] == "systemctl"]
        self.assertTrue(any(a[:2] == ["stop", "studio-app.service"] for a in calls3))

        # Now prove against real PostgreSQL 17: press before update, press after rollback -> both there
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            apply_migration(admin_dsn)
            svc_dsn = load_academy(admin_dsn)
            from studio.service import StoreService

            # Simulate v1 press before update
            svc1 = StoreService(svc_dsn, device_cookies=test_device_cookies(admin_dsn))
            try:
                p1 = {
                    "press": "h35-before",
                    "action": "child_absent",
                    "input": {"child": "c01", "date": "2027-01-11"},
                    "saw": {"gen": 1, "day": 0},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": "2027-01-11T12:05:00+09:00",
                    "clock_off": 0,
                }
                st1, res1 = svc1.request("phone", "POST", "/api/press", p1, role="head")
                self.assertEqual(st1, 200, res1)
                self.assertEqual(res1.get("result"), "done", res1)
            finally:
                svc1.close()

            # Simulate additive migration (new function/table) leaving api.* v1 untouched
            with db.connect(admin_dsn) as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS app._h35_future (id int)")

            # Simulate rollback to old program (v1) making a second press
            svc2 = StoreService(svc_dsn, device_cookies=test_device_cookies(admin_dsn))
            try:
                p2 = {
                    "press": "h35-after",
                    "action": "child_absent",
                    "input": {"child": "c02", "date": "2027-01-11"},
                    "saw": {"gen": 1, "day": 1},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": "2027-01-11T12:10:00+09:00",
                    "clock_off": 0,
                }
                st2, res2 = svc2.request("phone", "POST", "/api/press", p2, role="head")
                self.assertEqual(st2, 200, res2)
                self.assertEqual(res2.get("result"), "done", res2)
            finally:
                svc2.close()

            with db.connect(admin_dsn) as conn:
                ids = {row[0] for row in conn.query("SELECT id FROM app.press WHERE id IN ('h35-before', 'h35-after')")}
            self.assertEqual(ids, {"h35-before", "h35-after"})
        finally:
            cluster.stop()

    # ---- H41 #1: login rules checked with and without --do, and studio nopass refused ----
    def test_16_h41_login_rules_checked_with_and_without_do(self) -> None:
        self._set_state(pg_rules_ok=False)
        for flags in ((), ("--do", "--skip-health")):
            r = self._run_install(*flags)
            self.assertNotEqual(r.returncode, 0)
            err = r.stderr.strip()
            self.assertEqual(len(err.splitlines()), 1, err)
            self.assertIn("deploy/install", err)
        self.assertFalse((self.root / "opt/studio-app").exists())
        self.assertFalse((self.root / "etc/studio-app").exists())

        # Rules match but studio login without password is open from the app -> refused
        self._set_state(pg_rules_ok=True, studio_nopass_open=True)
        for flags in ((), ("--do", "--skip-health")):
            r = self._run_install(*flags)
            self.assertNotEqual(r.returncode, 0)
            err = r.stderr.strip()
            self.assertEqual(len(err.splitlines()), 1, err)
            self.assertIn("deploy/install", err)
        self.assertFalse((self.root / "opt/studio-app").exists())

        # Real PostgreSQL 17 cluster initialized with trust -> refused with one line naming deploy/install
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            sock_dir = admin_dsn.split("host=", 1)[1].split("&", 1)[0]
            pg_bin = cluster.home / "usr/lib/postgresql/17/bin"
            psql_bin = str(pg_bin / "psql")
            ld_lib = str(cluster.home / "so")
            docker_stub = self.stub_bin / "docker"
            orig_docker = docker_stub.read_text(encoding="utf-8")
            _write_exec(
                docker_stub,
                f"""#!/usr/bin/env python3
import os, subprocess, sys
argv = sys.argv[1:]
if len(argv) >= 4 and argv[0] == 'exec' and 'psql' in argv:
    idx = argv.index('psql')
    psql_args = argv[idx + 1:]
    out = []
    i = 0
    while i < len(psql_args):
        if psql_args[i] == '-h' and i + 1 < len(psql_args):
            out.extend(['-h', {sock_dir!r}])
            i += 2
        else:
            out.append(psql_args[i])
            i += 1
    env = {{"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": {ld_lib!r}}}
    prefix = ["unshare", "--user"] if os.getuid() == 0 else []
    res = subprocess.run([*prefix, {psql_bin!r}, *out], env=env)
    sys.exit(res.returncode)
sys.exit(0)
""",
            )
            try:
                for flags in ((), ("--do", "--skip-health")):
                    r = subprocess.run(
                        [
                            sys.executable, str(APP_INSTALL),
                            *flags,
                            "--root", str(self.root),
                            "--source", str(REPO_ROOT),
                            "--web-dir", str(self.web_src),
                            "--origin", "https://studio-app.ts.net",
                            "--db-user", "postgres",
                            "--db-name", "postgres",
                            "--db-socket", sock_dir,
                            "--now", "2027-01-11T02:00:00Z",
                        ],
                        env=self._env(),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertNotEqual(r.returncode, 0)
                    err = r.stderr.strip()
                    self.assertEqual(len(err.splitlines()), 1, err)
                    self.assertIn("deploy/install", err)
            finally:
                docker_stub.write_text(orig_docker, encoding="utf-8")
                os.chmod(docker_stub, 0o755)
        finally:
            cluster.stop()

    # ---- H41 #2 + H44 #1: real AppServer verifies 403 denied.html bytes + /api/health page fingerprint ----
    def test_17_h41_page_fingerprint_rollback_and_byte_check(self) -> None:
        from studio.app_host import host_list_begin
        from studio.web import create_app_server

        web_v1 = self.tmp / "web_v1_real"
        web_v1.mkdir()
        (web_v1 / "index.html").write_text("<html><body>app v1</body></html>\n", encoding="utf-8")
        (web_v1 / "app.js").write_text("// invented v1\n", encoding="utf-8")
        (web_v1 / "denied.html").write_bytes(b"<!doctype html><html><body>denied v1</body></html>\n")

        web_v2 = self.tmp / "web_v2_real"
        web_v2.mkdir()
        (web_v2 / "index.html").write_text("<html><body>app v2</body></html>\n", encoding="utf-8")
        (web_v2 / "app.js").write_text("// invented v2\n", encoding="utf-8")
        (web_v2 / "denied.html").write_bytes(b"<!doctype html><html><body>denied v2</body></html>\n")

        web_v2_same_denied = self.tmp / "web_v2_same_denied"
        web_v2_same_denied.mkdir()
        (web_v2_same_denied / "index.html").write_text("<html><body>app v2b</body></html>\n", encoding="utf-8")
        (web_v2_same_denied / "app.js").write_text("// invented v2b\n", encoding="utf-8")
        (web_v2_same_denied / "denied.html").write_bytes(b"<!doctype html><html><body>denied v1</body></html>\n")

        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            apply_migration(admin_dsn)
            svc_dsn = service_dsn_from_admin(admin_dsn)
            mnu = self.tmp / "mnu_real.jsonl"
            host_list_begin(mnu)

            sock_path = self.root / "run/studio-app/app.sock"
            sock_path.parent.mkdir(parents=True, exist_ok=True)
            log_path = self.tmp / "web_real.log"

            def _start_real(static_dir: Path):
                srv = create_app_server(
                    socket_path=sock_path,
                    static_dir=static_dir,
                    origin="https://studio-app.ts.net",
                    dsn=svc_dsn,
                    log_path=log_path,
                    must_not_undo_path=mnu,
                    long_poll_timeout=1.0,
                )
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                return srv, t

            def _stop_real(srv, t) -> None:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=5)

            srv, t = _start_real(web_v1)
            try:
                # 1. Install v1 against real AppServer serving v1 -> succeeds (403 denied.html + /api/health match!)
                r1 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do",
                        "--root", str(self.root),
                        "--source", str(REPO_ROOT),
                        "--web-dir", str(web_v1),
                        "--origin", "https://studio-app.ts.net",
                        "--version", "svc1",
                        "--health-timeout", "2.0",
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(r1.returncode, 0, r1.stderr)
                out1 = json.loads(r1.stdout.strip().splitlines()[-1])
                self.assertEqual(out1["version"], "svc1")
                page1 = out1["page"]
                id1 = out1["install_id"]
                self.assertTrue(id1.startswith("svc1-"))
                self.assertEqual(os.readlink(self.root / "opt/studio-app/current"), f"versions/{id1}")

                # 2. Real AppServer still serves v1 -> installing v2 fails (denied.html mismatch) and rolls back to id1!
                r_bad = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do",
                        "--root", str(self.root),
                        "--source", str(REPO_ROOT),
                        "--web-dir", str(web_v2),
                        "--origin", "https://studio-app.ts.net",
                        "--version", "svc1",
                        "--health-timeout", "0.5",
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertNotEqual(r_bad.returncode, 0)
                self.assertIn("rolled back", (r_bad.stdout + r_bad.stderr).lower())
                self.assertIn("denied.html", (r_bad.stdout + r_bad.stderr).lower())
                self.assertEqual(os.readlink(self.root / "opt/studio-app/current"), f"versions/{id1}")

                # 3. Same denied.html bytes, different app.js -> caught by /api/health page fingerprint!
                r_fp_bad = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do",
                        "--root", str(self.root),
                        "--source", str(REPO_ROOT),
                        "--web-dir", str(web_v2_same_denied),
                        "--origin", "https://studio-app.ts.net",
                        "--version", "svc1",
                        "--health-timeout", "0.5",
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertNotEqual(r_fp_bad.returncode, 0)
                self.assertIn("rolled back", (r_fp_bad.stdout + r_fp_bad.stderr).lower())
                self.assertIn("fingerprint", (r_fp_bad.stdout + r_fp_bad.stderr).lower())
                self.assertEqual(os.readlink(self.root / "opt/studio-app/current"), f"versions/{id1}")
            finally:
                _stop_real(srv, t)

            # 4. Restart real AppServer with v2 -> succeeds with NEW version dir and previous pointing to id1
            srv2, t2 = _start_real(web_v2)
            try:
                r2 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do",
                        "--root", str(self.root),
                        "--source", str(REPO_ROOT),
                        "--web-dir", str(web_v2),
                        "--origin", "https://studio-app.ts.net",
                        "--version", "svc1",
                        "--health-timeout", "2.0",
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(r2.returncode, 0, r2.stderr)
                out2 = json.loads(r2.stdout.strip().splitlines()[-1])
                self.assertNotEqual(out2["page"], page1)
                self.assertNotEqual(out2["install_id"], id1)
                self.assertEqual(os.readlink(self.root / "opt/studio-app/current"), f"versions/{out2['install_id']}")
                self.assertEqual(os.readlink(self.root / "opt/studio-app/previous"), f"versions/{id1}")
            finally:
                _stop_real(srv2, t2)

            # 5. No-change re-run while real AppServer serves v1 (stale) -> fails!
            srv3, t3 = _start_real(web_v1)
            try:
                r3 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do",
                        "--root", str(self.root),
                        "--source", str(REPO_ROOT),
                        "--web-dir", str(web_v2),
                        "--origin", "https://studio-app.ts.net",
                        "--version", "svc1",
                        "--health-timeout", "0.5",
                        "--now", "2027-01-11T02:00:00Z",
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertNotEqual(r3.returncode, 0)
                self.assertIn("differ", (r3.stdout + r3.stderr).lower())
            finally:
                _stop_real(srv3, t3)
        finally:
            cluster.stop()

    # ---- H41 #3: installer creates missing work_dir (0700) and starts copies service once ----
    def test_18_h41_copies_workdir_created_and_start_result_checked(self) -> None:
        missing_wd = self.root / "var/lib/studio-copies-work"
        self.assertFalse(missing_wd.exists())
        cfg_path = self.tmp / "copies_missing_wd.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "data_dir": str(self.root / "var/lib/studio"),
                    "container": "studio-pg",
                    "copy_place": str(self.copy_place),
                    "recipients": [str(self.pub_key)],
                    "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
                    "work_dir": str(missing_wd),
                }
            ),
            encoding="utf-8",
        )
        r_ok = self._run_install("--do", "--skip-health", "--copy-settings", str(cfg_path))
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertTrue(missing_wd.is_dir())
        self.assertEqual(stat.S_IMODE(os.stat(missing_wd).st_mode), 0o700)
        out_ok = json.loads(r_ok.stdout.strip().splitlines()[-1])
        self.assertEqual(out_ok["copies_service_result"], "success")
        calls = [c["argv"] for c in self._read_calls() if c["tool"] == "systemctl"]
        self.assertTrue(any(a == ["start", "studio-copies.service"] for a in calls), calls)

        # Start failure reported with systemd reason and NOT ok
        self._set_state(copies_start_fail="Job for studio-copies.service failed because unit errored")
        r_fail = self._run_install("--do", "--skip-health", "--copy-settings", str(cfg_path))
        self.assertNotEqual(r_fail.returncode, 0)
        combined = r_fail.stdout + r_fail.stderr
        self.assertIn("unit errored", combined)
        self.assertNotIn('"ok": true', combined)

        # Non-success Result from systemctl show also fails and is NOT ok
        self._set_state(copies_start_fail=None, copies_result="exit-code", copies_exit="1")
        r_res = self._run_install("--do", "--skip-health", "--copy-settings", str(cfg_path))
        self.assertNotEqual(r_res.returncode, 0)
        combined2 = r_res.stdout + r_res.stderr
        self.assertIn("exit-code", combined2)
        self.assertNotIn('"ok": true', combined2)

    # ---- H41 #6: --trial, first_load refusal, and deploy/app-trial-end against real PG17 ----
    def test_19_h41_trial_mark_refusal_and_app_trial_end(self) -> None:
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            sock_dir = admin_dsn.split("host=", 1)[1].split("&", 1)[0]
            pg_bin = cluster.home / "usr/lib/postgresql/17/bin"
            psql_bin = str(pg_bin / "psql")
            ld_lib = str(cluster.home / "so")
            docker_stub = self.stub_bin / "docker"
            orig_docker = docker_stub.read_text(encoding="utf-8")
            _write_exec(
                docker_stub,
                f"""#!/usr/bin/env python3
import json, os, subprocess, sys
argv = sys.argv[1:]
if '--user' in argv and 'nobody' in argv and 'psql' in argv:
    sys.stderr.write('psql: error: FATAL:  Peer authentication failed for user "studio"\\n')
    sys.exit(2)
if len(argv) >= 4 and argv[0] == 'exec' and 'psql' in argv:
    stdin_data = ''
    if not sys.stdin.isatty():
        try: stdin_data = sys.stdin.read()
        except Exception: stdin_data = ''
    if 'pg_hba_file_rules' in stdin_data:
        print(json.dumps([
            {{'type': 'local', 'database': ['all'], 'user_name': ['studio'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_admin'], 'error': None}},
            {{'type': 'local', 'database': ['studio'], 'user_name': ['studio_app_host'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_host'], 'error': None}},
            {{'type': 'local', 'database': ['studio'], 'user_name': ['studio_app'], 'address': None, 'netmask': None, 'auth_method': 'peer', 'options': ['map=studio_app'], 'error': None}},
            {{'type': 'local', 'database': ['studio'], 'user_name': ['all'], 'address': None, 'netmask': None, 'auth_method': 'reject', 'options': None, 'error': None}},
        ]))
        sys.exit(0)
    if 'pg_ident_file_mappings' in stdin_data:
        print(json.dumps([
            {{'map_name': 'studio_admin', 'sys_name': 'postgres', 'pg_username': 'studio', 'error': None}},
            {{'map_name': 'studio_host', 'sys_name': 'root', 'pg_username': 'studio_app_host', 'error': None}},
            {{'map_name': 'studio_app', 'sys_name': 'studio-app', 'pg_username': 'studio_app', 'error': None}},
            {{'map_name': 'studio_app', 'sys_name': 'root', 'pg_username': 'studio_app', 'error': None}},
        ]))
        sys.exit(0)
    if 'pg_settings' in stdin_data:
        print(json.dumps({{
            'log_error_verbosity': 'terse',
            'log_statement': 'none',
            'log_min_error_statement': 'panic',
            'log_min_messages': 'fatal',
            'log_parameter_max_length': '0',
            'log_parameter_max_length_on_error': '0',
            'log_min_duration_statement': '-1',
        }}))
        sys.exit(0)
    idx = argv.index('psql')
    psql_args = argv[idx + 1:]
    out = []
    i = 0
    while i < len(psql_args):
        if psql_args[i] == '-h' and i + 1 < len(psql_args):
            out.extend(['-h', {sock_dir!r}])
            i += 2
        else:
            out.append(psql_args[i])
            i += 1
    env = {{"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": {ld_lib!r}}}
    prefix = ["unshare", "--user"] if os.getuid() == 0 else []
    res = subprocess.run([*prefix, {psql_bin!r}, *out], input=stdin_data, text=True, env=env)
    sys.exit(res.returncode)
sys.exit(0)
""",
            )
            trial_end = REPO_ROOT / "deploy" / "app-trial-end"
            common_db_args = [
                "--root", str(self.root),
                "--source", str(REPO_ROOT),
                "--db-user", "postgres",
                "--db-name", "postgres",
                "--db-socket", sock_dir,
            ]
            try:
                # 1. Fresh DB with --trial succeeds and marks studio_meta.trial_mark
                r1 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do", "--skip-health", "--trial",
                        "--web-dir", str(self.web_src),
                        "--origin", "https://studio-app.ts.net",
                        "--now", "2027-01-11T02:00:00Z",
                        *common_db_args,
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r1.returncode, 0, r1.stderr)
                out1 = json.loads(r1.stdout.strip().splitlines()[-1])
                self.assertTrue(out1["trial"])
                with db.connect(admin_dsn) as conn:
                    self.assertEqual(conn.one("SELECT count(*) FROM studio_meta.trial_mark")[0], 1)
                    # studio_meta schema owner converges to studio_app_owner while trial_mark remains non-studio_app_owner (SELECT-only).
                    sm_owner = conn.one(
                        "SELECT r.rolname FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner WHERE n.nspname = 'studio_meta'"
                    )[0]
                    tm_owner = conn.one(
                        "SELECT tableowner FROM pg_tables WHERE schemaname = 'studio_meta' AND tablename = 'trial_mark'"
                    )[0]
                    self.assertEqual(sm_owner, "studio_app_owner")
                    self.assertNotEqual(tm_owner, "studio_app_owner")

                # Copy academy.json outside git worktree with mode 0600 for first_load CLI
                fl_file = self.tmp / "academy_h41.json"
                fl_file.write_bytes(ACADEMY_PATH.read_bytes())
                os.chmod(fl_file, 0o600)

                # Apply deploy/install's quiet logging settings so first_load reaches the trial check.
                import importlib.util
                cr_path = REPO_ROOT / "deploy" / "pg" / "check_rules.py"
                spec = importlib.util.spec_from_file_location("studio_deploy_check_rules", str(cr_path))
                assert spec and spec.loader
                cr = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(cr)
                with db.connect(admin_dsn) as conn:
                    for stmt in cr.log_settings_alter_sql().splitlines():
                        if stmt.strip():
                            conn.execute(stmt)
                    conn.execute("SELECT pg_reload_conf()")

                # 2. first_load load --do refuses a marked database
                r_fl = subprocess.run(
                    [sys.executable, "-m", "studio.first_load", "load", "--do", str(fl_file), "--dsn", admin_dsn],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(r_fl.returncode, 0)
                self.assertIn("trial_database_marked", r_fl.stdout)

                # 3. Re-running --trial on marked DB with NO rows SUCCEEDS (both dry run and --do)!
                r_tr2_dry = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--trial",
                        "--web-dir", str(self.web_src),
                        "--origin", "https://studio-app.ts.net",
                        "--now", "2027-01-11T02:00:00Z",
                        *common_db_args,
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_tr2_dry.returncode, 0, r_tr2_dry.stderr)

                r_tr2 = subprocess.run(
                    [
                        sys.executable, str(APP_INSTALL),
                        "--do", "--skip-health", "--trial",
                        "--web-dir", str(self.web_src),
                        "--origin", "https://studio-app.ts.net",
                        "--now", "2027-01-11T02:00:00Z",
                        *common_db_args,
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_tr2.returncode, 0, r_tr2.stderr)

                # 4. Seed trial rows + trial files in /var/lib/studio-app + sentinel in /var/lib/studio
                with db.connect(admin_dsn) as conn:
                    conn.execute("INSERT INTO app.person(id) VALUES ('trial_p1')")
                    conn.execute("INSERT INTO app.child(id, label) VALUES ('trial_c1', '시험아이')")
                    conn.execute("INSERT INTO app.guardian(id, label, phone) VALUES ('trial_g1', '시험부모', '010-0000-9999')")
                state_dir = self.root / "var/lib/studio-app"
                (state_dir / "access.log").write_text("trial-log-entry\n", encoding="utf-8")
                secret_before = (self.root / "etc/studio-app/db-password").read_text(encoding="utf-8")
                studio_keep = self.root / "var/lib/studio/files/keep.txt"
                studio_keep.parent.mkdir(parents=True, exist_ok=True)
                studio_keep.write_text("untouched", encoding="utf-8")

                # 4b. Re-running --trial on marked DB WITH rows is refused (dry run AND --do)
                for tr_flags in (("--trial",), ("--do", "--skip-health", "--trial")):
                    r_tr_rows = subprocess.run(
                        [
                            sys.executable, str(APP_INSTALL),
                            *tr_flags,
                            "--web-dir", str(self.web_src),
                            "--origin", "https://studio-app.ts.net",
                            "--now", "2027-01-11T02:00:00Z",
                            *common_db_args,
                        ],
                        env=self._env(),
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertNotEqual(r_tr_rows.returncode, 0)
                    self.assertIn("--trial refused", r_tr_rows.stderr)

                # 5. app-trial-end dry-run shows tables and counts, NO content
                r_dry = subprocess.run(
                    [sys.executable, str(trial_end), *common_db_args],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_dry.returncode, 0, r_dry.stderr)
                self.assertIn("app.child: 1", r_dry.stdout)
                self.assertNotIn("시험아이", r_dry.stdout)
                self.assertNotIn("010-0000-9999", r_dry.stdout)
                self.assertNotIn("trial-log-entry", r_dry.stdout)
                self.assertTrue((state_dir / "access.log").exists())

                # 5b. Refuse --do without --children, wrong --children, wrong --container, busy KST window
                for bad_args, needle in (
                    (("--do", "--now", "2027-01-11T02:00:00Z"), "--children"),
                    (("--do", "--children", "2", "--now", "2027-01-11T02:00:00Z"), "mismatch"),
                    (("--do", "--children", "1", "--container", "other-pg", "--now", "2027-01-11T02:00:00Z"), "container"),
                    (("--do", "--children", "1", "--now", "2027-01-11T05:00:00Z"), "12:00"),
                ):
                    r_bad_te = subprocess.run(
                        [sys.executable, str(trial_end), *bad_args, *common_db_args],
                        env=self._env(),
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertNotEqual(r_bad_te.returncode, 0, f"expected refusal for {bad_args}")
                    self.assertEqual(len(r_bad_te.stderr.strip().splitlines()), 1, r_bad_te.stderr)
                    self.assertIn(needle, r_bad_te.stderr)

                # 5c. Refuse when app.press has a row unless --presses matches
                with db.connect(admin_dsn) as conn:
                    conn.execute(
                        "INSERT INTO app.device(id, person_id, kind, state) "
                        "VALUES ('dev_t1', 'trial_p1', 'phone', 'approved')"
                    )
                    conn.execute(
                        "INSERT INTO app.press(id, action, person_id, device_id, input_ids, "
                        "pressed_at, effective_at, received_at, result, answer) "
                        "VALUES ('tp1', 'child_absent', 'trial_p1', 'dev_t1', '{}'::jsonb, "
                        "now(), now(), now(), 'done', '{}'::jsonb)"
                    )
                for p_args in (("--children", "1"), ("--children", "1", "--presses", "2")):
                    r_pr = subprocess.run(
                        [sys.executable, str(trial_end), "--do", "--now", "2027-01-11T02:00:00Z", *p_args, *common_db_args],
                        env=self._env(),
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertNotEqual(r_pr.returncode, 0, f"expected refusal for {p_args}")
                    self.assertIn("press", r_pr.stderr.lower())

                # 6. Refuse when first_load_manifest exists
                with db.connect(admin_dsn) as conn:
                    conn.execute("CREATE TABLE studio_meta.first_load_manifest(table_name text PRIMARY KEY)")
                r_man = subprocess.run(
                    [sys.executable, str(trial_end), "--do", "--children", "1", "--presses", "1", "--now", "2027-01-11T02:00:00Z", *common_db_args],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(r_man.returncode, 0)
                self.assertEqual(len(r_man.stderr.strip().splitlines()), 1)
                with db.connect(admin_dsn) as conn:
                    conn.execute("DROP TABLE studio_meta.first_load_manifest")

                # 7. Refuse when freeze-schema was done
                with db.connect(admin_dsn) as conn:
                    conn.execute("UPDATE app.applied_migration SET sha256 = 'deadbeef', frozen_at = now() WHERE name = '002_van.sql'")
                r_frz = subprocess.run(
                    [sys.executable, str(trial_end), "--do", "--children", "1", "--presses", "1", "--now", "2027-01-11T02:00:00Z", *common_db_args],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(r_frz.returncode, 0)
                self.assertEqual(len(r_frz.stderr.strip().splitlines()), 1)
                with db.connect(admin_dsn) as conn:
                    conn.execute("UPDATE app.applied_migration SET sha256 = NULL, frozen_at = NULL WHERE name = '002_van.sql'")

                # 7b. Refuse BEFORE stopping studio-app.service or dropping api/app when a migration mentions test_clock
                bad_src = self.tmp / "bad_mig_src"
                (bad_src / "db" / "migrations").mkdir(parents=True, exist_ok=True)
                (bad_src / "db" / "migrations" / "002_van.sql").write_text(
                    "SELECT 1; -- test_clock forbidden\n",
                    encoding="utf-8",
                )
                self.calls_log.unlink(missing_ok=True)
                bad_db_args = [
                    "--root", str(self.root),
                    "--source", str(bad_src),
                    "--db-user", "postgres",
                    "--db-name", "postgres",
                    "--db-socket", sock_dir,
                ]
                r_tc = subprocess.run(
                    [sys.executable, str(trial_end), "--do", "--children", "1", "--presses", "1", "--now", "2027-01-11T02:00:00Z", *bad_db_args],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(r_tc.returncode, 0)
                self.assertEqual(len(r_tc.stderr.strip().splitlines()), 1, r_tc.stderr)
                self.assertIn("test_clock_forbidden_in_migration", r_tc.stderr)
                tc_calls = self._read_calls()
                self.assertEqual(
                    [c for c in tc_calls if c["tool"] == "systemctl" and c["argv"][:1] == ["stop"]],
                    [],
                    f"studio-app.service must not be stopped before test_clock preflight: {tc_calls}",
                )
                self.assertFalse((self.root / "etc/studio-app/.trial-end-pending").exists())
                with db.connect(admin_dsn) as conn:
                    self.assertIsNotNone(conn.one("SELECT to_regnamespace('api')")[0])
                    self.assertIsNotNone(conn.one("SELECT to_regnamespace('app')")[0])
                    self.assertEqual(conn.one("SELECT count(*) FROM app.child")[0], 1)
                    self.assertEqual(conn.one("SELECT count(*) FROM app.press")[0], 1)
                    self.assertEqual(conn.one("SELECT count(*) FROM studio_meta.trial_mark")[0], 1)

                # 8. Real app-trial-end --do clears DB, mark, trial files, rotates secret, keeps /var/lib/studio
                r_end = subprocess.run(
                    [
                        sys.executable, str(trial_end),
                        "--do", "--children", "1", "--presses", "1",
                        "--now", "2027-01-11T02:00:00Z",
                        *common_db_args,
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_end.returncode, 0, r_end.stderr)
                end_out = json.loads(r_end.stdout.strip().splitlines()[-1])
                self.assertTrue(end_out["ok"])
                self.assertFalse(end_out["mark"])
                self.assertTrue(end_out["secret_rotated"])
                self.assertEqual(end_out["rows"], 0)
                self.assertFalse((state_dir / "access.log").exists())
                self.assertTrue((state_dir / "must-not-undo.jsonl").exists())
                self.assertEqual(studio_keep.read_text(encoding="utf-8"), "untouched")
                secret_after = (self.root / "etc/studio-app/db-password").read_text(encoding="utf-8")
                self.assertNotEqual(secret_before, secret_after)
                with db.connect(admin_dsn) as conn:
                    self.assertIsNone(conn.one("SELECT to_regclass('studio_meta.trial_mark')")[0])
                    self.assertEqual(conn.one("SELECT count(*) FROM app.child")[0], 0)
                    self.assertEqual(conn.one("SELECT count(*) FROM app.guardian")[0], 0)
                    self.assertEqual(conn.one("SELECT count(*) FROM app.press")[0], 0)

                # 8b. Broken run after mark was removed (.trial-end-pending left behind) can be finished by re-running
                pending_file = self.root / "etc/studio-app/.trial-end-pending"
                pending_file.write_text("pending\n", encoding="utf-8")
                (state_dir / "leftover.log").write_text("stale\n", encoding="utf-8")
                r_resume = subprocess.run(
                    [
                        sys.executable, str(trial_end),
                        "--do", "--children", "0",
                        "--now", "2027-01-11T02:00:00Z",
                        *common_db_args,
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_resume.returncode, 0, r_resume.stderr)
                self.assertFalse(pending_file.exists())
                self.assertFalse((state_dir / "leftover.log").exists())

                # 9. Calling app-trial-end --do again without mark or pending marker is refused with one line
                r_again = subprocess.run(
                    [
                        sys.executable, str(trial_end),
                        "--do", "--children", "0",
                        "--now", "2027-01-11T02:00:00Z",
                        *common_db_args,
                    ],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertNotEqual(r_again.returncode, 0)
                self.assertEqual(len(r_again.stderr.strip().splitlines()), 1)

                # 10. Real first_load load --do now succeeds!
                r_fl2 = subprocess.run(
                    [sys.executable, "-m", "studio.first_load", "load", "--do", str(fl_file), "--dsn", admin_dsn],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(r_fl2.returncode, 0, r_fl2.stdout + r_fl2.stderr)
            finally:
                docker_stub.write_text(orig_docker, encoding="utf-8")
                os.chmod(docker_stub, 0o755)
        finally:
            cluster.stop()

    # ---- H44 #2: /etc/studio-copies via --prepare and dry run matches real run refusals ----
    def test_20_h44_prepare_copies_etc_and_dry_run_matches_real(self) -> None:
        # Unmanaged /etc/studio-app (e.g. user put copies.json there by hand) -> dry run AND real run refuse
        bad_etc = self.root / "etc/studio-app"
        bad_etc.mkdir(parents=True, exist_ok=True)
        bad_cfg = bad_etc / "copies.json"
        bad_cfg.write_text(
            json.dumps(
                {
                    "data_dir": str(self.root / "var/lib/studio"),
                    "container": "studio-pg",
                    "copy_place": str(self.copy_place),
                    "recipients": [str(self.pub_key)],
                    "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
                    "work_dir": str(self.tmp / "work"),
                }
            ),
            encoding="utf-8",
        )
        for flags in (("--copy-settings", str(bad_cfg)), ("--do", "--skip-health", "--copy-settings", str(bad_cfg))):
            r = self._run_install(*flags)
            self.assertNotEqual(r.returncode, 0, f"expected refusal for {flags}")
            self.assertIn("not managed", r.stderr.lower())

        shutil.rmtree(bad_etc)

        # Recipient key or rclone_config under /etc/studio-app or /root -> dry run AND real run refuse
        for bad_path in (
            "/etc/studio-app/pub.asc",
            str(self.root / "etc/studio-app/pub.asc"),
            "/root/pub.asc",
        ):
            cfg = self.tmp / "bad_rec.json"
            cfg.write_text(
                json.dumps(
                    {
                        "data_dir": str(self.root / "var/lib/studio"),
                        "container": "studio-pg",
                        "copy_place": str(self.copy_place),
                        "recipients": [bad_path],
                        "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
                        "work_dir": str(self.tmp / "work"),
                    }
                ),
                encoding="utf-8",
            )
            for flags in (("--copy-settings", str(cfg)), ("--do", "--skip-health", "--copy-settings", str(cfg))):
                r = self._run_install(*flags)
                self.assertNotEqual(r.returncode, 0, f"expected refusal for {bad_path} {flags}")
                self.assertIn("/etc/studio-copies", r.stderr)

        # Dry run also refuses busy KST window and foreign user
        r_kst = self._run_install("--now", "2027-01-11T05:00:00Z")
        self.assertNotEqual(r_kst.returncode, 0)
        self.assertIn("12:00", r_kst.stderr)

        self._set_state(user_exists=True, user_gecos="other", user_shell="/bin/bash", user_home="/home/x")
        r_usr = self._run_install()
        self.assertNotEqual(r_usr.returncode, 0)
        self.assertIn("studio-app", r_usr.stderr)
        self._set_state(user_exists=False, user_gecos="studio-app service", user_shell="/usr/sbin/nologin", user_home="/nonexistent")

        # --prepare creates /etc/studio-copies (0700) and works idempotently
        prep = subprocess.run(
            [sys.executable, str(APP_INSTALL), "--root", str(self.root), "--prepare"],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(prep.returncode, 0, prep.stderr)
        copies_etc = self.root / "etc/studio-copies"
        self.assertTrue(copies_etc.is_dir())
        self.assertEqual(stat.S_IMODE(os.stat(copies_etc).st_mode), 0o700)

    # ---- H44 #6: first copy timeout > copy-timeout does not crash with traceback ----
    def test_21_h44_first_copy_timeout_no_traceback(self) -> None:
        sc_stub = self.stub_bin / "systemctl"
        orig_sc = sc_stub.read_text(encoding="utf-8")
        _write_exec(
            sc_stub,
            """#!/usr/bin/env python3
import os, sys, time
argv = sys.argv[1:]
if argv and argv[0] == 'start' and 'studio-copies.service' in argv:
    time.sleep(2.0)
    sys.exit(0)
if argv and argv[0] == 'show' and 'studio-copies.service' in argv:
    print('ActiveState=' + os.environ.get('STUB_COPIES_ACTIVE', 'activating'))
    print('SubState=start')
    sys.exit(0)
sys.exit(0)
""",
        )
        try:
            env = self._env()
            env["STUB_COPIES_ACTIVE"] = "activating"
            r1 = self._run_install(
                "--do", "--skip-health",
                "--copy-settings", str(self.copy_settings),
                "--copy-timeout", "0.2",
                env=env,
            )
            self.assertNotEqual(r1.returncode, 0)
            self.assertNotIn("Traceback", r1.stderr)
            self.assertIn("still running", r1.stderr.lower())
            self.assertIn("not proved", r1.stderr.lower())
            self.assertNotIn('"ok": true', r1.stdout)

            env["STUB_COPIES_ACTIVE"] = "failed"
            r2 = self._run_install(
                "--do", "--skip-health",
                "--copy-settings", str(self.copy_settings),
                "--copy-timeout", "0.2",
                env=env,
            )
            self.assertNotEqual(r2.returncode, 0)
            self.assertNotIn("Traceback", r2.stderr)
            self.assertIn("not proved", r2.stderr.lower())
            self.assertNotIn('"ok": true', r2.stdout)
        finally:
            sc_stub.write_text(orig_sc, encoding="utf-8")
            os.chmod(sc_stub, 0o755)

    # ---- H45: credential:rclone.conf, /etc/agent-platform recipient, folder rules, unit limits ----
    def test_22_h45_credential_agent_platform_and_unit_checks(self) -> None:
        secret_tok = "NEVER_LEAK_RCLONE_SECRET_H45"
        rc_src = self.tmp / "rclone-host.conf"
        rc_src.write_text(f"[gdrive-lifecycle]\ntoken = {secret_tok}\n", encoding="utf-8")
        os.chmod(rc_src, 0o600)

        cfg = self.tmp / "h45-copies.json"
        cfg_obj = {
            "data_dir": str(self.root / "var/lib/studio"),
            "container": "studio-pg",
            "copy_place": "gdrive-lifecycle:vps-studio-backup-enc",
            "recipients": ["/etc/agent-platform/backup-recipient.asc"],
            "rclone_config": "credential:rclone.conf",
            "rclone_config_source": str(rc_src),
            "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
            "work_dir": str(self.tmp / "work"),
        }
        cfg.write_text(json.dumps(cfg_obj), encoding="utf-8")

        # 1. Dry run accepts /etc/agent-platform recipient and credential:rclone.conf
        dry = self._run_install("--copy-settings", str(cfg))
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn(f"LoadCredential=rclone.conf:{rc_src}", dry.stdout)
        self.assertNotIn(secret_tok, dry.stdout + dry.stderr)

        # 2. --do writes LoadCredential into studio-copies.service with network access intact
        real = self._run_install("--do", "--skip-health", "--copy-settings", str(cfg))
        self.assertEqual(real.returncode, 0, real.stderr)
        unit_path = self.root / "etc/systemd/system/studio-copies.service"
        unit_txt = unit_path.read_text(encoding="utf-8")
        self.assertIn(f"LoadCredential=rclone.conf:{rc_src}", unit_txt)
        self.assertIn("ProtectHome=yes", unit_txt)
        self.assertIn("ProtectSystem=strict", unit_txt)
        self.assertIn("MemoryMax=300M", unit_txt)
        self.assertIn("network-online.target", unit_txt)
        self.assertNotIn("PrivateNetwork", unit_txt)
        self.assertNotIn("RestrictAddressFamilies", unit_txt)
        self.assertNotIn("CapabilityBoundingSet", unit_txt)
        self.assertNotIn("gdrive-lifecycle:", unit_txt.split("ReadWritePaths=", 1)[1].splitlines()[0])
        self.assertNotIn(secret_tok, unit_txt + real.stdout + real.stderr + self.calls_log.read_text(encoding="utf-8"))
        # Original file was never copied into /etc/studio-app
        self.assertFalse((self.root / "etc/studio-app/rclone.conf").exists())
        copied_cfg = (self.root / "etc/studio-app/copies.json").read_text(encoding="utf-8")
        self.assertNotIn(secret_tok, copied_cfg)

        if shutil.which("systemd-analyze") is not None:
            ver = subprocess.run(["systemd-analyze", "verify", str(unit_path)], capture_output=True, text=True, timeout=15)
            fatal = [
                ln for ln in (ver.stdout + "\n" + ver.stderr).splitlines()
                if ln.strip()
                and "not executable" not in ln.lower()
                and "does not exist" not in ln.lower()
                and "no such file or directory" not in ln.lower()
                and "not found" not in ln.lower()
                and not ln.startswith("/usr/lib/systemd/system/")  # a unit of the machine's own system, not ours
            ]
            self.assertEqual(fatal, [], f"systemd-analyze verify failed: {fatal}")

        # 3. Traversal to /root or /etc/studio-app stays refused for recipients; plain rclone_config under /root refused
        for bad_rec in (
            "/etc/agent-platform/../../root/pub.asc",
            "/etc/agent-platform/../studio-app/pub.asc",
            "/root/pub.asc",
            "/etc/studio-app/pub.asc",
        ):
            bcfg = self.tmp / "bad-h45.json"
            bcfg.write_text(json.dumps(dict(cfg_obj, recipients=[bad_rec])), encoding="utf-8")
            for flags in (("--copy-settings", str(bcfg)), ("--do", "--skip-health", "--copy-settings", str(bcfg))):
                r = self._run_install(*flags)
                self.assertNotEqual(r.returncode, 0, bad_rec)

        plain_root_rc = self.tmp / "plain-rc.json"
        plain_root_rc.write_text(
            json.dumps({k: v for k, v in dict(cfg_obj, rclone_config="/root/.config/rclone/rclone.conf").items() if k != "rclone_config_source"}),
            encoding="utf-8",
        )
        self.assertNotEqual(self._run_install("--copy-settings", str(plain_root_rc)).returncode, 0)

        # 3b. rclone_config_source under /root/ IS accepted when root-owned regular file mode 0600 (tested via app-install helper)
        mod = _load_mod("app_install_h45_check", APP_INSTALL)
        fake_st = os.stat_result((stat.S_IFREG | 0o600, 1, 1, 1, 0, 0, 10, 0, 0, 0))
        with mock.patch("os.lstat", return_value=fake_st):
            mod._validate_copy_settings_paths(
                dict(cfg_obj, rclone_config_source="/root/.config/rclone/rclone.conf"),
                root=self.root,
            )
        # rclone_config_source under /etc/studio-app/ is refused
        with self.assertRaises(mod.InstallError):
            mod._validate_copy_settings_paths(
                dict(cfg_obj, rclone_config_source="/etc/studio-app/rclone.conf"),
                root=self.root,
            )

        # 4. Bad rclone_config_source mode / symlink / missing refused by path without content
        os.chmod(rc_src, 0o644)
        for flags in (("--copy-settings", str(cfg)), ("--do", "--skip-health", "--copy-settings", str(cfg))):
            r = self._run_install(*flags)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(str(rc_src), r.stderr)
            self.assertNotIn(secret_tok, r.stderr)
        os.chmod(rc_src, 0o600)

        sym_src = self.tmp / "sym-rclone.conf"
        os.symlink(rc_src, sym_src)
        sym_cfg = self.tmp / "sym-h45.json"
        sym_cfg.write_text(json.dumps(dict(cfg_obj, rclone_config_source=str(sym_src))), encoding="utf-8")
        r_sym = self._run_install("--copy-settings", str(sym_cfg))
        self.assertNotEqual(r_sym.returncode, 0)
        self.assertIn(str(sym_src), r_sym.stderr)
        self.assertNotIn(secret_tok, r_sym.stderr)

        # 5. copy_place without folder or with .. refused in both dry run and --do
        for bad_place in ("gdrive-lifecycle:", "gdrive-lifecycle:/", "gdrive-lifecycle:a/../b"):
            bp_cfg = self.tmp / "bp-h45.json"
            bp_cfg.write_text(json.dumps(dict(cfg_obj, copy_place=bad_place)), encoding="utf-8")
            for flags in (("--copy-settings", str(bp_cfg)), ("--do", "--skip-health", "--copy-settings", str(bp_cfg))):
                r = self._run_install(*flags)
                self.assertNotEqual(r.returncode, 0, bad_place)

    def test_23_h49_skip_health_copy_timeout_and_userdel_failure(self) -> None:
        # 1. --skip-health says health was not checked and is not "ok": true alone
        r = self._run_install("--do", "--skip-health")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(out.get("health_checked", True))
        self.assertFalse(out.get("ok", True))

        # 2. _check_newest_copy passes --newest-only and turns TimeoutExpired into refusal
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader("app_install_h49", str(APP_INSTALL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        seen_argv: list[list[str]] = []

        def fake_timeout(argv: list[str], **_kw: Any) -> Any:
            seen_argv.append(argv)
            raise subprocess.TimeoutExpired(argv, 120)

        with mock.patch.object(mod.subprocess, "run", side_effect=fake_timeout):
            with self.assertRaises(mod.InstallError) as ctx:
                mod._check_newest_copy(REPO_ROOT, str(self.copy_settings), None)
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertIn("--newest-only", seen_argv[0])

        # 3. app-remove fails and does not claim user removed when userdel fails
        fake_bin = self.tmp / "fake_userdel_bin"
        fake_bin.mkdir(exist_ok=True)
        _write_exec(fake_bin / "userdel", "#!/bin/sh\necho 'user is busy' >&2\nexit 8\n")
        env = self._env()
        env["PATH"] = f"{fake_bin}:{env['PATH']}"
        rem = subprocess.run(
            [sys.executable, str(APP_REMOVE), "--root", str(self.root), "--do"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(rem.returncode, 0)
        self.assertNotIn("user:studio-app", rem.stdout)

        # 4. H50: skipped files warning in studio-copies.service does not fail install and shows count
        missing_wd = self.tmp / "h50-wd"
        cfg_path = self.tmp / "h50-copies.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "data_dir": str(self.root / "var/lib/studio"),
                    "container": "studio-pg",
                    "copy_place": str(self.copy_place),
                    "recipients": [str(self.pub_key)],
                    "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
                    "work_dir": str(missing_wd),
                }
            ),
            encoding="utf-8",
        )
        inbox = self.root / "var/lib/studio/inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        sym = inbox / "secret-sym"
        sym.symlink_to("/etc/passwd")
        fake_jc = self.tmp / "fake_jc_bin"
        fake_jc.mkdir(exist_ok=True)
        _write_exec(
            fake_jc / "systemctl",
            (self.stub_bin / "systemctl").read_text(encoding="utf-8").replace(
                "    print(f\"ExecMainStatus={st.get('copies_exit', '0')}\")",
                "    print(f\"ExecMainStatus={st.get('copies_exit', '0')}\")\n    print('InvocationID=abcdef1234567890abcdef1234567890')",
            ),
        )
        _write_exec(
            fake_jc / "journalctl",
            "#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps({'ok': True, 'made': True, 'files_skipped': {'symlink': 1}}))\n",
        )
        env_h50 = self._env()
        env_h50["PATH"] = f"{fake_jc}:{env_h50['PATH']}"
        r_h50 = self._run_install("--do", "--skip-health", "--copy-settings", str(cfg_path), env=env_h50)
        self.assertEqual(r_h50.returncode, 0, r_h50.stderr)
        out_h50 = json.loads(r_h50.stdout.strip().splitlines()[-1])
        self.assertEqual(out_h50.get("copies_service_result"), "success")
        self.assertEqual(out_h50.get("files_skipped"), {"symlink": 1})

    def test_h62d_migration_query_failure_refuses_without_secret(self) -> None:
        secret_canary = "a" * 64
        pw_canary = "S3cr3tPassCanary!"
        fake_bin = self.tmp / "fake_mig_fail_bin"
        fake_bin.mkdir(exist_ok=True)
        docker_src = (self.stub_bin / "docker").read_text(encoding="utf-8")
        docker_src = docker_src.replace(
            "if 'applied_migration' in joined or 'applied_migration' in stdin_data:\n"
            "    print(('002_van.sql=' + 'a' * 64) if st.get('frozen') else '')\n"
            "    sys.exit(0)",
            "if 'applied_migration' in joined or 'applied_migration' in stdin_data:\n"
            f"    sys.stderr.write('FATAL: query failed password={pw_canary} token={secret_canary}\\n')\n"
            "    sys.exit(2)",
        )
        _write_exec(fake_bin / "docker", docker_src)
        env = self._env()
        env["PATH"] = f"{fake_bin}:{env['PATH']}"
        for flags in ((), ("--do", "--skip-health")):
            r = self._run_install(*flags, env=env)
            self.assertNotEqual(r.returncode, 0, f"expected refusal for {flags}")
            combined = r.stdout + r.stderr
            self.assertIn("app.applied_migration", combined)
            self.assertNotIn(secret_canary, combined)
            self.assertNotIn(pw_canary, combined)

    def test_h62d_skipped_checks_and_copies_timeout(self) -> None:
        import http.server
        import re
        import socketserver
        import threading

        # 1. --skip-health reports health_checked=false and skipped_checks includes health
        r_skip = self._run_install("--do", "--skip-health", "--now", "2027-01-11T02:00:00Z", "--version", "v-skip")
        self.assertEqual(r_skip.returncode, 0, r_skip.stderr)
        out_skip = json.loads(r_skip.stdout.strip().splitlines()[-1])
        self.assertFalse(out_skip["health_checked"])
        self.assertIn("academy_hours", out_skip.get("skipped_checks", []))
        self.assertIn("health", out_skip.get("skipped_checks", []))

        # Check studio-copies.service carries explicit TimeoutStartSec >= 1200
        copies_unit = (self.root / "etc/systemd/system/studio-copies.service").read_text(encoding="utf-8")
        m_tmo = re.search(r"^TimeoutStartSec=(\d+)\s*$", copies_unit, re.MULTILINE)
        self.assertIsNotNone(m_tmo, "studio-copies.service missing TimeoutStartSec")
        assert m_tmo is not None
        self.assertGreaterEqual(int(m_tmo.group(1)), 1200)

        # 2. --health-cmd replaces page check -> health_checked=false and page_check in skipped_checks
        ok_h = self.tmp / "ok_h62d.sh"
        _write_exec(ok_h, "#!/bin/sh\nexit 0\n")
        r_cmd = self._run_install("--do", "--health-cmd", str(ok_h), "--version", "v-cmd")
        self.assertEqual(r_cmd.returncode, 0, r_cmd.stderr)
        out_cmd = json.loads(r_cmd.stdout.strip().splitlines()[-1])
        self.assertFalse(out_cmd["health_checked"])
        self.assertIn("page_check", out_cmd.get("skipped_checks", []))

        # 3. Real unix socket serving 403 + /api/health page fingerprint
        sock_dir = self.root / "run/studio-app"
        sock_dir.mkdir(parents=True, exist_ok=True)
        sock_path = sock_dir / "app.sock"
        sock_path.unlink(missing_ok=True)
        page_fp_holder = {"fp": ""}

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/api/health":
                    body = json.dumps({"ok": True, "page": page_fp_holder["fp"]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    body = b"denied"
                    self.send_response(403)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        class _UDS(socketserver.UnixStreamServer):
            allow_reuse_address = True

        # Stage v-page once to learn its page_sha256, then serve it
        r_pre = self._run_install("--do", "--skip-health", "--version", "v-page")
        self.assertEqual(r_pre.returncode, 0, r_pre.stderr)
        out_pre = json.loads(r_pre.stdout.strip().splitlines()[-1])
        page_fp_holder["fp"] = out_pre["page_sha256"]
        install_id = out_pre["install_id"]

        srv = _UDS(str(sock_path), _H)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            r_ok = self._run_install("--do", "--version", "v-page", "--health-timeout", "2.0")
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            out_ok = json.loads(r_ok.stdout.strip().splitlines()[-1])
            self.assertTrue(out_ok["health_checked"])
            self.assertNotIn("page_check", out_ok.get("skipped_checks", []))
            self.assertNotIn("manifest_unreadable", out_ok.get("skipped_checks", []))

            # Corrupt manifest.json while keeping .commit matching install_id -> health_checked=false
            ver_dir = self.root / "opt/studio-app/versions" / install_id
            (ver_dir / "manifest.json").write_text("{corrupt", encoding="utf-8")
            r_bad_m = self._run_install("--do", "--version", "v-page", "--health-timeout", "2.0")
            self.assertEqual(r_bad_m.returncode, 0, r_bad_m.stderr)
            out_bad_m = json.loads(r_bad_m.stdout.strip().splitlines()[-1])
            self.assertFalse(out_bad_m["health_checked"])
            self.assertIn("manifest_unreadable", out_bad_m.get("skipped_checks", []))
            self.assertIn("page_check", out_bad_m.get("skipped_checks", []))
        finally:
            srv.shutdown()
            srv.server_close()
            sock_path.unlink(missing_ok=True)

        # 4. app-trial-end reports academy_hours in skipped_checks when --now is passed
        cluster = Cluster()
        try:
            admin_dsn = cluster.start()
            apply_migration(admin_dsn)
            sock_dir = admin_dsn.split("host=", 1)[1].split("&", 1)[0]
            pg_bin = cluster.home / "usr/lib/postgresql/17/bin"
            psql_bin = str(pg_bin / "psql")
            ld_lib = str(cluster.home / "so")
            te_bin = self.tmp / "te_bin_h62d"
            te_bin.mkdir(exist_ok=True)
            _write_exec(
                te_bin / "docker",
                f"""#!/usr/bin/env python3
import os, subprocess, sys
argv = sys.argv[1:]
if len(argv) >= 4 and argv[0] == 'exec' and 'psql' in argv:
    idx = argv.index('psql')
    psql_args = argv[idx + 1:]
    out = []
    i = 0
    while i < len(psql_args):
        if psql_args[i] == '-h' and i + 1 < len(psql_args):
            out.extend(['-h', {sock_dir!r}])
            i += 2
        else:
            out.append(psql_args[i])
            i += 1
    env = {{"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": {ld_lib!r}}}
    prefix = ["unshare", "--user"] if os.getuid() == 0 else []
    res = subprocess.run([*prefix, {psql_bin!r}, *out], env=env)
    sys.exit(res.returncode)
sys.exit(0)
""",
            )
            env_te = self._env()
            env_te["PATH"] = f"{te_bin}:{env_te['PATH']}"
            cfg_dir = self.root / "etc/studio-app"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            (cfg_dir / "config.json").write_text(json.dumps({"container": "studio-pg"}), encoding="utf-8")
            with db.connect(admin_dsn) as conn:
                conn.execute("CREATE SCHEMA IF NOT EXISTS studio_meta")
                conn.execute("CREATE TABLE studio_meta.trial_mark(id boolean PRIMARY KEY CHECK (id))")
                conn.execute("INSERT INTO studio_meta.trial_mark(id) VALUES (true)")
            r_te = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "deploy" / "app-trial-end"),
                    "--do", "--children", "0",
                    "--now", "2027-01-11T02:00:00Z",
                    "--root", str(self.root),
                    "--source", str(REPO_ROOT),
                    "--container", "studio-pg",
                    "--db-user", "postgres",
                    "--db-name", "postgres",
                    "--db-socket", sock_dir,
                ],
                env=env_te,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(r_te.returncode, 0, r_te.stderr)
            out_te = json.loads(r_te.stdout.strip().splitlines()[-1])
            self.assertIn("academy_hours", out_te.get("skipped_checks", []))
        finally:
            cluster.stop()

    def test_r5_stage_version_copies_migrations_and_check_copy_cmd_reported(self) -> None:
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader("app_install_mod_r5", str(REPO_ROOT / "deploy" / "app-install"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        ver_dir = self.root / "opt/studio-app/versions/v-r5"
        ver_dir.parent.mkdir(parents=True, exist_ok=True)
        staged = mod._stage_version(REPO_ROOT, None, ver_dir, "v-r5-id")
        self.assertTrue(staged)
        self.assertTrue((ver_dir / "db" / "migrations" / "002_van.sql").is_file())

        src_txt = (REPO_ROOT / "deploy" / "app-install").read_text(encoding="utf-8")
        self.assertIn('skipped_checks.append("check_copy_cmd")', src_txt)

        # :local: copy_place must be included in ReadWritePaths; remote remotes must not.
        rw_local = mod._copies_rw_paths({"copy_place": ":local:/var/backups/studio", "work_dir": "/var/lib/studio-copies-work"})
        self.assertIn("/var/backups/studio", rw_local)
        rw_remote = mod._copies_rw_paths({"copy_place": "gdrive-lifecycle:vps-studio-backup-enc", "work_dir": "/var/lib/studio-copies-work"})
        self.assertFalse(any("gdrive-lifecycle" in p for p in rw_remote))

    # ---- Opus #6: re-run without --copy-settings keeps installed copies config ----
    def test_23_opus6_rerun_without_copy_settings_preserves_copies_config(self) -> None:
        rc_src = self.tmp / "rclone-opus6.conf"
        rc_src.write_text("[gdrive-lifecycle]\ntoken = DUMMY_OPUS6\n", encoding="utf-8")
        os.chmod(rc_src, 0o600)
        work_dir = self.tmp / "work-opus6"
        work_dir.mkdir(mode=0o700)

        cfg = self.tmp / "opus6-copies.json"
        cfg.write_text(
            json.dumps(
                {
                    "data_dir": str(self.root / "var/lib/studio"),
                    "container": "studio-pg",
                    "copy_place": "gdrive-lifecycle:vps-studio-backup-enc",
                    "recipients": ["/etc/agent-platform/backup-recipient.asc"],
                    "rclone_config": "credential:rclone.conf",
                    "rclone_config_source": str(rc_src),
                    "must_not_undo_path": str(self.root / "var/lib/studio-app/must-not-undo.jsonl"),
                    "work_dir": str(work_dir),
                }
            ),
            encoding="utf-8",
        )

        # 1. First install with --copy-settings
        r1 = self._run_install("--do", "--skip-health", "--copy-settings", str(cfg))
        self.assertEqual(r1.returncode, 0, r1.stderr)
        copies_dest = self.root / "etc/studio-app/copies.json"
        orig_bytes = copies_dest.read_bytes()
        unit_path = self.root / "etc/systemd/system/studio-copies.service"
        unit1 = unit_path.read_text(encoding="utf-8")
        self.assertIn(f"LoadCredential=rclone.conf:{rc_src}", unit1)
        self.assertIn(str(work_dir), unit1.split("ReadWritePaths=", 1)[1].splitlines()[0])

        # 2. Re-run --do --skip-health WITHOUT --copy-settings: must preserve config + unit + timer
        r2 = self._run_install("--do", "--skip-health")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        out2 = json.loads(r2.stdout.strip().splitlines()[-1])
        self.assertTrue(out2["copies_timer_enabled"])
        unit2 = unit_path.read_text(encoding="utf-8")
        self.assertIn(f"LoadCredential=rclone.conf:{rc_src}", unit2)
        self.assertIn(str(work_dir), unit2.split("ReadWritePaths=", 1)[1].splitlines()[0])
        self.assertEqual(copies_dest.read_bytes(), orig_bytes)

        # 3. Fail-closed when studio-copies.timer is already enabled and settings are incomplete/missing
        wants_dir = self.root / "etc/systemd/system/timers.target.wants"
        wants_dir.mkdir(parents=True, exist_ok=True)
        (wants_dir / "studio-copies.timer").symlink_to("../studio-copies.timer")

        incomplete = self.tmp / "incomplete-copies.json"
        incomplete.write_text(json.dumps({"copy_place": ""}), encoding="utf-8")
        r_bad_arg = self._run_install("--do", "--skip-health", "--copy-settings", str(incomplete))
        self.assertNotEqual(r_bad_arg.returncode, 0)
        self.assertIn("already enabled", r_bad_arg.stderr)

        copies_dest.write_text(json.dumps({"copy_place": ""}), encoding="utf-8")
        r_bad_inst = self._run_install("--do", "--skip-health")
        self.assertNotEqual(r_bad_inst.returncode, 0)
        self.assertIn("already enabled", r_bad_inst.stderr)

        copies_dest.unlink()
        r_missing = self._run_install("--do", "--skip-health")
        self.assertNotEqual(r_missing.returncode, 0)
        self.assertIn("already enabled", r_missing.stderr)


if __name__ == "__main__":
    unittest.main()
