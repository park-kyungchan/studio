import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parent.parent
_DEPLOY_STUDIO = _REPO / "deploy" / "studio"
_DEPLOY_INSTALL = _REPO / "deploy" / "install"
_Usage = namedtuple("usage", ["total", "used", "free"])


def _load_deploy_studio():
    loader = importlib.machinery.SourceFileLoader("deploy_studio_mod", str(_DEPLOY_STUDIO))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _kill_if_alive(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_dep_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.chmod(self.tmp, 0o755)

        self.root = self.tmp / "var_lib_studio"
        self.inbox = self.root / "inbox"
        self.files = self.root / "files"
        self.export = self.root / "export"
        self.pg = self.root / "pg"
        self.run_dir = self.root / "run"
        self.opt = self.tmp / "opt_studio"
        self.bin_path = self.tmp / "usr_local_bin_studio"
        self.unit_path = self.tmp / "etc_systemd_studio_pg.service"
        self.stub_bin = self.tmp / "stub_bin"
        self.log_dir = self.tmp / "logs"

        for d in (self.inbox, self.files, self.export, self.pg, self.run_dir, self.opt, self.stub_bin, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)
        for d in (self.root, self.opt, self.stub_bin):
            os.chmod(d, 0o755)
        os.chmod(self.log_dir, 0o777)
        os.chmod(self.files, 0o777)
        self.bin_path.write_text("#!/usr/bin/env python3\n# placeholder\n", encoding="utf-8")
        os.chmod(self.bin_path, 0o755)

        self.prog_log = self.log_dir / "program.jsonl"
        self.list_log = self.log_dir / "list.log"
        self.venv_python = sys.executable
        self.program = _write_exec(
            self.opt / "fake_program.py",
            f"""#!/usr/bin/env python3
import json, os, signal, sys, time
log_p = {str(self.prog_log)!r}
if sys.argv[1:] == ["list", "--json"]:  # the question before the phone view; logged apart
    with open({str(self.list_log)!r}, "a", encoding="utf-8") as f:
        f.write(json.dumps({{"argv": sys.argv[1:], "uid": os.getuid(), "gid": os.getgid(), "groups": os.getgroups()}}) + "\\n")
    if os.environ.get("STUB_LIST_RC"):
        sys.stderr.write("데이터베이스 연결이 끊겼습니다\\n")
        sys.exit(int(os.environ["STUB_LIST_RC"]))
    print(json.dumps([{{"id": "imp-1"}}, {{"id": "0b8f0c2e-1111-4222-8333-944445555666"}}]))
    sys.exit(0)
entry = {{
    "argv": sys.argv[1:],
    "pid": os.getpid(),
    "uid": os.getuid(),
    "gid": os.getgid(),
    "groups": os.getgroups(),
    "DATABASE_URL": os.environ.get("DATABASE_URL"),
    "STUDIO_FILES": os.environ.get("STUDIO_FILES"),
}}
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps(entry, ensure_ascii=False) + "\\n")
if sys.argv[1:2] == ["serve"] and "--port" in sys.argv:  # only the phone view stays up
    mode = os.environ.get("STUB_SERVE_MODE", "sleep")
    if mode == "die":
        for _ in range(200):
            if os.path.exists({str(self.log_dir / "ts.pid")!r}):
                break
            time.sleep(0.05)
        sys.exit(9)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        time.sleep(0.05)
rc = int(os.environ.get("STUB_PROG_RC", "0"))
out = os.environ.get("STUB_PROG_OUT", "")
if out:
    sys.stdout.write(out)
    sys.stdout.flush()
sys.exit(rc)
""",
        )

        self.paths = {
            "root": str(self.root),
            "inbox": str(self.inbox),
            "files": str(self.files),
            "export": str(self.export),
            "pg": str(self.pg),
            "run": str(self.run_dir),
            "opt": str(self.opt),
            "bin": str(self.bin_path),
            "venv_python": self.venv_python,
            "program": str(self.program),
            "phone_lock": str(self.run_dir / "phone.lock"),
            "unit": str(self.unit_path),
        }

        self.ts_log = self.log_dir / "tailscale.jsonl"
        self.ts_state = self.log_dir / "ts_state.json"
        self.ts_state.write_text(json.dumps({
            "pre_status_rc": 0,
            "pre_status": {"TCP": {"443": {"HTTPS": True}}, "Web": {"demo.tail.ts.net:443": {"Handlers": {}}}},
            "post_status_rc": 0,
            "post_status": {"TCP": {"443": {"HTTPS": True}}, "Web": {"demo.tail.ts.net:443": {"Handlers": {}}}},
            "serve_mode": "sleep",
        }), encoding="utf-8")
        self.ts_pid_file = self.log_dir / "ts.pid"
        _write_exec(
            self.stub_bin / "tailscale",
            f"""#!/usr/bin/env python3
import json, os, signal, sys, time
log_p = {str(self.ts_log)!r}
state_p = {str(self.ts_state)!r}
pid_p = {str(self.ts_pid_file)!r}
args = sys.argv[1:]
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": args, "pid": os.getpid(), "uid": os.getuid(), "gid": os.getgid()}}, ensure_ascii=False) + "\\n")
st = json.load(open(state_p, encoding="utf-8"))
if args == ["serve", "status", "--json"]:
    served_before = os.path.exists(pid_p)
    rc = st["post_status_rc"] if served_before else st["pre_status_rc"]
    val = st["post_status"] if served_before else st["pre_status"]
    if isinstance(val, str):
        sys.stdout.write(val)
    else:
        sys.stdout.write(json.dumps(val))
    sys.exit(rc)
if args == ["status", "--json"]:
    sys.stdout.write(json.dumps({{"Self": {{"DNSName": "demo.tail.ts.net."}}}}))
    sys.exit(0)
if args and args[0] == "serve":
    with open(pid_p, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    if st.get("serve_mode") == "die":
        for _ in range(200):
            if os.path.exists({str(self.prog_log)!r}):
                break
            time.sleep(0.05)
        sys.exit(7)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        time.sleep(0.05)
sys.exit(1)
""",
        )

        self.docker_log = self.log_dir / "docker.jsonl"
        self.docker_state = self.log_dir / "docker_state.json"
        self.docker_state.write_text(json.dumps({
            "exists": True,
            "rm_rc": 0,
            "persist_after_rm": False,
        }), encoding="utf-8")
        _write_exec(
            self.stub_bin / "docker",
            f"""#!/usr/bin/env python3
import json, sys
log_p = {str(self.docker_log)!r}
state_p = {str(self.docker_state)!r}
args = sys.argv[1:]
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\\n")
st = json.load(open(state_p, encoding="utf-8"))
if args[:1] == ["inspect"]:
    err = st.get("inspect_err", "")
    if st.get("exists"):
        sys.exit(0)
    if st.get("inspect_timeout"):
        import time
        time.sleep(20)
    if err:
        sys.stderr.write(err)
    else:
        sys.stderr.write("Error: No such object: studio-pg\\n")
    sys.exit(st.get("inspect_rc", 1))
if args[:1] == ["rm"]:
    if st.get("rm_timeout"):
        import time
        time.sleep(20)
    if not st.get("persist_after_rm") and st.get("rm_rc", 0) == 0:
        st["exists"] = False
        json.dump(st, open(state_p, "w", encoding="utf-8"))
    if st.get("rm_err"):
        sys.stderr.write(st["rm_err"])
    sys.exit(st.get("rm_rc", 0))
sys.exit(0)
""",
        )

        self.sr_log = self.log_dir / "systemd_run.jsonl"
        _write_exec(
            self.stub_bin / "systemd-run",
            f"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open({str(self.sr_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\\n")
# strip --scope -q -p MemoryMax=1G
i = 0
while i < len(args):
    if args[i] in ("--scope", "-q"):
        i += 1
    elif args[i] == "-p":
        i += 2
    else:
        break
os.execvp(args[i], args[i:])
""",
        )

        self.nice_log = self.log_dir / "nice.jsonl"
        real_nice = shutil.which("nice")
        _write_exec(
            self.stub_bin / "nice",
            f"""#!{sys.executable}
import json, os, sys
with open({str(self.nice_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
os.execv({real_nice!r}, [{real_nice!r}, *sys.argv[1:]])
""",
        )

        self.systemctl_log = self.log_dir / "systemctl.jsonl"
        self.systemctl_state = self.log_dir / "systemctl_state.json"
        self.systemctl_state.write_text(json.dumps({"active": True, "stick_active": False}), encoding="utf-8")
        _write_exec(
            self.stub_bin / "systemctl",
            f"""#!{sys.executable}
import json, sys, time
log_p = {str(self.systemctl_log)!r}
state_p = {str(self.systemctl_state)!r}
args = sys.argv[1:]
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": args, "t": time.monotonic_ns()}}, ensure_ascii=False) + "\\n")
st = json.load(open(state_p, encoding="utf-8"))
if args[:2] == ["disable", "--now"]:
    if not st.get("stick_active"):
        st["active"] = False
        json.dump(st, open(state_p, "w", encoding="utf-8"))
    sys.exit(0)
if args[:1] == ["is-active"]:
    sys.exit(0 if st.get("active") else 3)
sys.exit(0)
""",
        )

        self.mod = _load_deploy_studio()
        self.mod.PATHS = dict(self.paths)
        self.orig_path = os.environ.get("PATH", "")

    def _read_jsonl(self, p: Path) -> list:
        if not p.exists():
            return []
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def _call(self, argv: list[str], is_tty: bool = True, env_extra: dict | None = None, path_prefix: str | None = None):
        buf_out, buf_err = io.StringIO(), io.StringIO()
        buf_out.isatty = lambda: is_tty
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{self.orig_path}" if path_prefix is None else path_prefix
        if env_extra:
            env.update(env_extra)
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch("sys.stdout", buf_out), \
             mock.patch("sys.stderr", buf_err):
            rc = self.mod.main(argv)
        return rc, buf_out.getvalue(), buf_err.getvalue()

    def _runner(self, name: str, argv: list[str], paths: dict | None = None) -> Path:
        """A script that runs the wrapper's main(argv) in a process of its own."""
        runner = self.tmp / name
        runner.write_text(f"""
import importlib.machinery, importlib.util
loader = importlib.machinery.SourceFileLoader("ds", {str(_DEPLOY_STUDIO)!r})
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
mod.PATHS = {(paths or self.paths)!r}
raise SystemExit(mod.main({argv!r}))
""", encoding="utf-8")
        return runner

    def _assert_one_korean_line(self, text: str):
        lines = [ln for ln in text.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, repr(text))
        self.assertRegex(lines[0], r"[가-힣]", repr(text))

    # --- 1: guard removed ---
    def test_1_guard_removed_and_commands_allowed_non_tty(self):
        for gone in ("_is_restricted_context", "AGENT_NAMES", "RESTRICTED_CMDS", "_read_proc_info", "_allow_file_present", "_stop_running_phone"):
            self.assertFalse(hasattr(self.mod, gone), gone)
        self.assertNotIn("allow_file", self.mod.PATHS)
        self.assertNotIn("proc", self.mod.PATHS)
        self.assertNotIn("phone_pid", self.mod.PATHS)
        self.assertNotIn("rows-may-go-to", _DEPLOY_STUDIO.read_text(encoding="utf-8"))
        for cmd in ("find", "rows", "look", "header", "export", "serve"):
            self.prog_log.unlink(missing_ok=True)
            rc, _, err = self._call([cmd, "arg1"], is_tty=False)
            self.assertEqual(rc, 0, (cmd, err))
            self.assertEqual(len(self._read_jsonl(self.prog_log)), 1, cmd)
        # intake passes through its output
        in_dir = self.tmp / "in_ok"
        in_dir.mkdir()
        (in_dir / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        self.prog_log.unlink(missing_ok=True)
        with mock.patch.object(self.mod.shutil, "disk_usage", return_value=_Usage(100 * 1024**3, 0, 30 * 1024**3)):
            rc, _, _ = self._call(["intake", str(in_dir)], is_tty=False, env_extra={"STUB_PROG_OUT": "preview-ok\n"})
        self.assertEqual(rc, 0)
        self.assertEqual(len(self._read_jsonl(self.prog_log)), 1)

    def test_1_intake_output_passes_through_without_a_terminal(self):
        in_dir = self.tmp / "in_pipe"
        in_dir.mkdir()
        runner = self._runner("run_intake.py", ["intake", str(in_dir)])
        env = {**os.environ, "PATH": f"{self.stub_bin}:{self.orig_path}", "STUB_PROG_OUT": "preview-ok\n"}
        # The disk check is not the point here, and the test machine may be nearly full.
        runner.write_text(runner.read_text(encoding="utf-8").replace("raise SystemExit", "mod.MIN_FREE_AFTER = -10**18\nraise SystemExit"), encoding="utf-8")
        res = subprocess.run([sys.executable, str(runner)], capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "preview-ok\n", ""))

    # --- 2b: disk check for intake ---
    def test_2b_intake_disk_check(self):
        in_dir = self.tmp / "disk_in"
        in_dir.mkdir()
        f = in_dir / "blob.bin"
        f.write_bytes(b"x" * 1024)
        gib = 1024 ** 3
        # Simulate folder size = 3 GiB, free = 20 GiB -> 20 - 7.5 = 12.5 < 15 -> refuse
        with mock.patch.object(self.mod, "_dir_size", return_value=3 * gib), \
             mock.patch.object(self.mod.shutil, "disk_usage", return_value=_Usage(100 * gib, 80 * gib, 20 * gib)):
            rc, out, err = self._call(["intake", str(in_dir)], is_tty=False)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self._assert_one_korean_line(err)
        self.assertIn("20.00", err)
        self.assertIn("3.00", err)
        self.assertIn("12.50", err)
        self.assertIn("15", err)
        self.assertEqual(self._read_jsonl(self.prog_log), [])

        # Free = 25 GiB, folder = 3 GiB -> 25 - 7.5 = 17.5 >= 15 -> allow
        with mock.patch.object(self.mod, "_dir_size", return_value=3 * gib), \
             mock.patch.object(self.mod.shutil, "disk_usage", return_value=_Usage(100 * gib, 75 * gib, 25 * gib)):
            rc, _, _ = self._call(["intake", str(in_dir)], is_tty=False)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self._read_jsonl(self.prog_log)), 1)

    # --- 2c: phone ---
    def test_2c_phone_refuses_port_in_use_and_unreadable_status(self):
        self.assertEqual(self.mod.PHONE_PORT, 8455)
        self.assertNotIn(self.mod.PHONE_PORT, (443, 8443, 10000))
        bad_statuses = [
            ("tcp", 0, {"TCP": {"8455": {"HTTPS": True}}}),
            ("web", 0, {"Web": {"demo.tail.ts.net:8455": {"Handlers": {}}}}),
            ("allowfunnel", 0, {"AllowFunnel": {"demo.tail.ts.net:8455": True}}),
            ("fg_tcp", 0, {"Foreground": {"sess1": {"TCP": {"8455": {"HTTPS": True}}}}}),
            ("fg_web", 0, {"Foreground": {"sess1": {"Web": {"demo.tail.ts.net:8455": {"Handlers": {}}}}}}),
            ("fg_allowfunnel", 0, {"Foreground": {"sess1": {"AllowFunnel": {"demo.tail.ts.net:8455": True}}}}),
            ("nonzero", 1, {}),
            ("bad_json", 0, "{not json"),
        ]
        for label, src, payload in bad_statuses:
            self.ts_log.unlink(missing_ok=True)
            self.prog_log.unlink(missing_ok=True)
            self.ts_state.write_text(json.dumps({
                "pre_status_rc": src, "pre_status": payload,
                "post_status_rc": 0, "post_status": {}, "serve_mode": "sleep",
            }), encoding="utf-8")
            rc, out, err = self._call(["phone", "imp-1"], is_tty=True)
            self.assertEqual(rc, 1, label)
            self.assertEqual(out, "", label)
            self._assert_one_korean_line(err)
            self.assertEqual(self._read_jsonl(self.prog_log), [], label)
            ts_calls = [c["argv"] for c in self._read_jsonl(self.ts_log)]
            self.assertFalse(any("funnel" in " ".join(c) or "reset" in c or "--bg" in c for c in ts_calls), (label, ts_calls))

    def test_2c_phone_refuses_unknown_import_before_anything_is_opened(self):
        for argv_id, env in (("no-such", {}), ("0b8f0c2e-0000-4222-8333-944445555666", {}), ("imp-1", {"STUB_LIST_RC": "1"})):
            self.ts_log.unlink(missing_ok=True)
            rc, out, err = self._call(["phone", argv_id], env_extra={"STUB_SERVE_MODE": "die", **env})
            self.assertEqual((rc, out), (1, ""), argv_id)
            self._assert_one_korean_line(err)
            self.assertIn("데이터베이스" if env else "가져오기 기록을 찾을 수 없습니다", err)
            self.assertEqual(self._read_jsonl(self.prog_log), [], argv_id)
            self.assertFalse([c for c in self._read_jsonl(self.ts_log) if any(a.startswith("--https") for a in c["argv"])], argv_id)

    def test_2c_phone_accepts_an_import_id_written_another_way(self):
        rc, out, _ = self._call(["phone", "{0B8F0C2E-1111-4222-8333-944445555666}"], env_extra={"STUB_SERVE_MODE": "die"})
        self.assertIn("8455", out)
        list_entries = self._read_jsonl(self.list_log)
        self.assertEqual(len(list_entries), 1)
        self.assertEqual(list_entries[0]["argv"], ["list", "--json"])

    def test_2c_phone_child_dies_ends_both_and_checks_status(self):
        # Case 1: studio serve dies -> tailscale serve is stopped
        self.ts_pid_file.unlink(missing_ok=True)
        self.ts_log.unlink(missing_ok=True)
        self.prog_log.unlink(missing_ok=True)
        rc, out, err = self._call(["phone", "imp-1"], is_tty=True, env_extra={"STUB_SERVE_MODE": "die"})
        self.assertNotEqual(rc, 0)
        self._assert_one_korean_line(out)
        self.assertIn("8455", out)
        ts_calls = [c["argv"] for c in self._read_jsonl(self.ts_log)]
        self.assertEqual(ts_calls[0], ["serve", "status", "--json"])
        serve_call = next(c for c in ts_calls if c[:1] == ["serve"] and len(c) > 1 and c[1].startswith("--https=8455"))
        self.assertNotIn("--bg", serve_call)
        self.assertNotIn("funnel", serve_call)
        self.assertEqual(ts_calls[-1], ["serve", "status", "--json"])
        if self.ts_pid_file.exists():
            ts_pid = int(self.ts_pid_file.read_text().strip())
            with self.assertRaises(ProcessLookupError):
                os.kill(ts_pid, 0)

        # Case 2: tailscale serve dies -> studio serve is stopped
        self.ts_pid_file.unlink(missing_ok=True)
        self.prog_log.unlink(missing_ok=True)
        self.ts_state.write_text(json.dumps({
            "pre_status_rc": 0, "pre_status": {"TCP": {}},
            "post_status_rc": 0, "post_status": {"TCP": {}},
            "serve_mode": "die",
        }), encoding="utf-8")
        rc, out, _ = self._call(["phone", "imp-1"], is_tty=True)
        self.assertNotEqual(rc, 0)
        logged_p = self._read_jsonl(self.prog_log)
        self.assertEqual(len(logged_p), 1)
        with self.assertRaises(ProcessLookupError):
            os.kill(logged_p[0]["pid"], 0)

    def test_2c_phone_signal_ends_both_and_warns_if_port_still_named(self):
        self.ts_state.write_text(json.dumps({
            "pre_status_rc": 0, "pre_status": {"TCP": {}},
            "post_status_rc": 0, "post_status": {"TCP": {"8455": {"HTTPS": True}}},
            "serve_mode": "sleep",
        }), encoding="utf-8")
        # Run in a real subprocess so SIGTERM hits cleanly
        runner = self.tmp / "run_phone.py"
        runner.write_text(f"""
import importlib.machinery, importlib.util
loader = importlib.machinery.SourceFileLoader("ds", {str(_DEPLOY_STUDIO)!r})
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
mod.PATHS = {self.paths!r}
raise SystemExit(mod.main(["phone", "imp-1"]))
""", encoding="utf-8")
        env = {**os.environ, "PATH": f"{self.stub_bin}:{self.orig_path}"}
        proc = subprocess.Popen([sys.executable, str(runner)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and (not self.ts_pid_file.exists() or not self._read_jsonl(self.prog_log)):
                time.sleep(0.05)
            self.assertTrue(self.ts_pid_file.exists(), "tailscale stub did not start")
            time.sleep(0.1)
            proc.send_signal(signal.SIGTERM)
            out, err = proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.assertEqual(proc.returncode, 1)
        self._assert_one_korean_line(out)
        self.assertIn("8455", err)
        self._assert_one_korean_line(err)
        ts_pid = int(self.ts_pid_file.read_text().strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(ts_pid, 0)
        srv_pid = self._read_jsonl(self.prog_log)[0]["pid"]
        with self.assertRaises(ProcessLookupError):
            os.kill(srv_pid, 0)

    def test_3_phone_lock_refuses_second_instance(self):
        import fcntl
        lock_p = Path(self.paths["phone_lock"])
        fd = os.open(lock_p, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, out, err = self._call(["phone", "imp-1"], is_tty=True)
            self.assertEqual(rc, 1)
            self.assertEqual(out, "")
            self._assert_one_korean_line(err)
            self.assertEqual(self._read_jsonl(self.prog_log), [])
            self.assertEqual(self._read_jsonl(self.ts_log), [])
        finally:
            os.close(fd)

    def test_3_phone_sigkill_wrapper_kills_both_children(self):
        import fcntl
        self.ts_pid_file.unlink(missing_ok=True)
        self.prog_log.unlink(missing_ok=True)
        runner = self.tmp / "run_phone_kill9.py"
        runner.write_text(f"""
import importlib.machinery, importlib.util
loader = importlib.machinery.SourceFileLoader("ds", {str(_DEPLOY_STUDIO)!r})
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
mod.PATHS = {self.paths!r}
raise SystemExit(mod.main(["phone", "imp-1"]))
""", encoding="utf-8")
        env = {**os.environ, "PATH": f"{self.stub_bin}:{self.orig_path}"}
        proc = subprocess.Popen([sys.executable, str(runner)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and (not self.ts_pid_file.exists() or not self._read_jsonl(self.prog_log)):
                time.sleep(0.05)
            self.assertTrue(self.ts_pid_file.exists(), "tailscale stub did not start")
            self.assertTrue(self._read_jsonl(self.prog_log), "serve stub did not start")
            time.sleep(0.1)
            # The wrapper holds the lock and neither child has its descriptor.
            lock_p = os.path.realpath(self.paths["phone_lock"])
            fd = os.open(lock_p, os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            for child in (int(self.ts_pid_file.read_text()), self._read_jsonl(self.prog_log)[0]["pid"]):
                held = []
                for name in os.listdir(f"/proc/{child}/fd"):
                    try:
                        held.append(os.readlink(f"/proc/{child}/fd/{name}"))
                    except OSError:
                        pass
                self.assertNotIn(lock_p, held)
            for child in (int(self.ts_pid_file.read_text()), self._read_jsonl(self.prog_log)[0]["pid"]):
                self.addCleanup(_kill_if_alive, child)
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
            ts_pid = int(self.ts_pid_file.read_text().strip())
            srv_pid = self._read_jsonl(self.prog_log)[0]["pid"]
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                alive = False
                for pid in (ts_pid, srv_pid):
                    try:
                        os.kill(pid, 0)
                        alive = True
                    except ProcessLookupError:
                        pass
                if not alive:
                    break
                time.sleep(0.05)
            with self.assertRaises(ProcessLookupError):
                os.kill(ts_pid, 0)
            with self.assertRaises(ProcessLookupError):
                os.kill(srv_pid, 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_3_child_ends_at_once_when_its_parent_is_already_gone(self):
        ok = subprocess.run(["true"], preexec_fn=self.mod._die_with_parent(os.getpid()), timeout=10)
        self.assertEqual(ok.returncode, 0)
        orphan = subprocess.run(["true"], preexec_fn=self.mod._die_with_parent(os.getpid() + 1), timeout=10)
        self.assertEqual(orphan.returncode, 1)

    # --- 2d: remove-all ---
    def test_2d_remove_all_list_only_without_yes(self):
        (self.files / "data.bin").write_bytes(b"A" * 4096)
        (self.opt / "code.py").write_bytes(b"B" * 2048)
        rc, out, err = self._call(["remove-all"], is_tty=True)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertIn(str(self.root), out)
        self.assertIn(str(self.opt), out)
        self.assertIn(str(self.bin_path), out)
        self.assertTrue(self.root.exists())
        self.assertTrue(self.opt.exists())
        self.assertTrue(self.bin_path.exists())
        docker_calls = self._read_jsonl(self.docker_log)
        self.assertFalse(any(c[:1] == ["rm"] for c in docker_calls))

    def test_2d_remove_all_refuses_symlink_or_mountpoint(self):
        # Symlink check
        real_dir = self.tmp / "real_target"
        real_dir.mkdir()
        link_bin = self.tmp / "link_bin"
        os.symlink(self.bin_path, link_bin)
        saved = self.mod.PATHS["bin"]
        self.mod.PATHS["bin"] = str(link_bin)
        try:
            rc, out, err = self._call(["remove-all", "--yes"], is_tty=True)
            self.assertEqual(rc, 1)
            self._assert_one_korean_line(err)
            self.assertTrue(self.root.exists())
            self.assertTrue(self.opt.exists())
            self.assertTrue(self.bin_path.exists())
        finally:
            self.mod.PATHS["bin"] = saved

        # Mountpoint check
        orig_ismount = os.path.ismount
        with mock.patch("os.path.ismount", side_effect=lambda p: str(p) == str(self.opt) or orig_ismount(p)):
            rc, out, err = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc, 1)
        self._assert_one_korean_line(err)
        self.assertTrue(self.root.exists())
        self.assertTrue(self.opt.exists())
        self.assertTrue(self.bin_path.exists())

    def test_2d_remove_all_yes_refuses_while_phone_locked(self):
        import fcntl
        lock_p = Path(self.paths["phone_lock"])
        fd = os.open(lock_p, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, out, err = self._call(["remove-all", "--yes"], is_tty=True)
            self.assertEqual(rc, 1)
            self.assertEqual(out, "")
            self._assert_one_korean_line(err)
            self.assertIn("종료", err)
            self.assertTrue(self.root.exists())
            self.assertTrue(self.opt.exists())
            self.assertTrue(self.bin_path.exists())
            self.assertFalse(any(c[:1] == ["rm"] for c in self._read_jsonl(self.docker_log)))
        finally:
            os.close(fd)

    def test_2d_remove_all_yes_removes_all_checks_port_and_notes_image(self):
        order = []
        orig_rmtree = shutil.rmtree
        orig_unlink = os.unlink

        def track_rmtree(p, *a, **kw):
            order.append(str(p))
            return orig_rmtree(p, *a, **kw)

        def track_unlink(p, *a, **kw):
            if kw.get("dir_fd") is None:
                order.append(str(p))
            return orig_unlink(p, *a, **kw)

        with mock.patch.object(self.mod.shutil, "rmtree", side_effect=track_rmtree), \
             mock.patch("os.unlink", side_effect=track_unlink):
            rc, out, err = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc, 0, (out, err))
        self.assertFalse(self.root.exists())
        self.assertFalse(self.opt.exists())
        self.assertFalse(self.bin_path.exists())
        self.assertEqual(order, [str(self.root), str(self.opt), str(self.bin_path)])
        docker_calls = self._read_jsonl(self.docker_log)
        self.assertIn(["rm", "-f", "-v", "studio-pg"], docker_calls)
        self.assertIn("postgres:17", out)
        ts_calls = [c["argv"] for c in self._read_jsonl(self.ts_log)]
        self.assertIn(["serve", "status", "--json"], ts_calls)

        # Leftover port 8455 in Foreground -> exit 1 and mention 8455
        self.ts_state.write_text(json.dumps({
            "pre_status_rc": 0, "pre_status": {"Foreground": {"s1": {"TCP": {"8455": {"HTTPS": True}}}}},
            "post_status_rc": 0, "post_status": {}, "serve_mode": "sleep",
        }), encoding="utf-8")
        self.docker_state.write_text(json.dumps({"exists": False, "rm_rc": 0, "inspect_err": "Error: No such container: studio-pg\n"}), encoding="utf-8")
        rc_p, out_p, err_p = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc_p, 1)
        self.assertIn("8455", out_p + err_p)
        self.assertIn("postgres:17", out_p)

        # Docker inspect failure (not "No such object"/"No such container") -> exit 1, "확인하지 못했습니다", no files removed
        self.root.mkdir(parents=True, exist_ok=True)
        self.opt.mkdir(parents=True, exist_ok=True)
        self.bin_path.write_text("#!/bin/sh\n", encoding="utf-8")
        self.ts_state.write_text(json.dumps({
            "pre_status_rc": 0, "pre_status": {}, "post_status_rc": 0, "post_status": {}, "serve_mode": "sleep",
        }), encoding="utf-8")
        self.docker_state.write_text(json.dumps({"exists": False, "inspect_rc": 1, "inspect_err": "Cannot connect to the Docker daemon\n"}), encoding="utf-8")
        rc_d, _, err_d = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc_d, 1)
        self.assertIn("확인하지 못했습니다", err_d)
        self.assertTrue(self.root.exists())
        self.assertTrue(self.opt.exists())
        self.assertTrue(self.bin_path.exists())

        # Docker rm failure -> exit 1, "확인하지 못했습니다", no files removed
        self.docker_state.write_text(json.dumps({"exists": True, "rm_rc": 1, "persist_after_rm": True, "rm_err": "permission denied\n"}), encoding="utf-8")
        rc2, out2, err2 = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc2, 1)
        self.assertIn("확인하지 못했습니다", err2)
        self.assertTrue(self.root.exists())
        self.assertTrue(self.opt.exists())
        self.assertTrue(self.bin_path.exists())

        # Docker inspect timeout -> exit 1, "확인하지 못했습니다"
        with mock.patch.object(self.mod.subprocess, "run", side_effect=subprocess.TimeoutExpired(["docker"], 10)):
            rc_t, _, err_t = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc_t, 1)
        self.assertIn("확인하지 못했습니다", err_t)
        self.assertTrue(self.root.exists())

    def _assert_nothing_removed(self):
        self.assertTrue(self.root.exists())
        self.assertTrue(self.opt.exists())
        self.assertTrue(self.bin_path.exists())

    def test_4_remove_all_says_when_docker_cannot_tell(self):
        # The list without --yes: a daemon that does not answer is not "no container".
        self.docker_state.write_text(json.dumps({"exists": False, "inspect_err": "Cannot connect to the Docker daemon\n"}), encoding="utf-8")
        rc, out, err = self._call(["remove-all"])
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("확인하지 못했습니다", err)
        with mock.patch.object(self.mod.subprocess, "run", side_effect=subprocess.TimeoutExpired(["docker"], 10)):
            rc, _, err = self._call(["remove-all"])
        self.assertEqual(rc, 1)
        self.assertIn("확인하지 못했습니다", err)
        # Without a docker command nothing is known either.
        with mock.patch.object(self.mod.shutil, "which", return_value=None):
            rc, _, err = self._call(["remove-all", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("확인하지 못했습니다", err)
        self._assert_nothing_removed()
        # rm says it did it but the container is still there.
        self.docker_state.write_text(json.dumps({"exists": True, "rm_rc": 0, "persist_after_rm": True}), encoding="utf-8")
        rc, _, err = self._call(["remove-all", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("확인하지 못했습니다", err)
        self._assert_nothing_removed()

    def test_4_remove_all_takes_either_spelling_of_no_such_container(self):
        for said in ("error: no such object: studio-pg\n", "Error response from daemon: No such container: studio-pg\n"):
            for d in (self.root, self.opt):
                d.mkdir(exist_ok=True)
            self.docker_state.write_text(json.dumps({"exists": False, "rm_rc": 1, "rm_err": said, "inspect_err": said}), encoding="utf-8")
            rc, out, err = self._call(["remove-all", "--yes"])
            self.assertEqual(rc, 0, (said, out, err))
            self.assertFalse(self.root.exists())

    def test_4_remove_all_says_when_the_port_cannot_be_read(self):
        self.ts_state.write_text(json.dumps({"pre_status_rc": 1, "pre_status": {}, "post_status_rc": 1, "post_status": {}}), encoding="utf-8")
        rc, out, err = self._call(["remove-all", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("8455", err)
        self.assertIn("확인하지 못했습니다", err)
        self.assertNotIn("남아 있는 항목이 없습니다", out)

    def test_2d_remove_all_stops_disables_and_removes_systemd_unit(self):
        self.unit_path.write_text("[Unit]\nDescription=test\n", encoding="utf-8")

        # Dry-run lists unit path and makes no changes.
        rc, out, err = self._call(["remove-all"])
        self.assertEqual((rc, err), (0, ""))
        self.assertIn(str(self.unit_path), out)
        self.assertTrue(self.unit_path.exists())
        self.assertEqual(self._read_jsonl(self.systemctl_log), [])

        # Refuses to delete container or files if studio-pg.service stays active after disable --now.
        self.systemctl_state.write_text(json.dumps({"active": True, "stick_active": True}), encoding="utf-8")
        rc_s, out_s, err_s = self._call(["remove-all", "--yes"])
        self.assertEqual((rc_s, out_s), (1, ""))
        self._assert_one_korean_line(err_s)
        self.assertIn("studio-pg.service", err_s)
        self.assertTrue(self.unit_path.exists())
        self._assert_nothing_removed()
        self.assertFalse(any(c[:1] == ["rm"] for c in self._read_jsonl(self.docker_log)))

        # Normal remove-all --yes disables/stops service BEFORE docker rm, unlinks unit, and runs daemon-reload.
        self.systemctl_log.unlink(missing_ok=True)
        self.docker_log.unlink(missing_ok=True)
        self.systemctl_state.write_text(json.dumps({"active": True, "stick_active": False}), encoding="utf-8")
        events = []
        orig_run = subprocess.run
        def _track_run(cmd, *a, **kw):
            if cmd and os.path.basename(cmd[0]) in ("systemctl", "docker"):
                events.append((os.path.basename(cmd[0]), list(cmd[1:])))
            return orig_run(cmd, *a, **kw)
        with mock.patch.object(self.mod.subprocess, "run", side_effect=_track_run):
            rc_ok, out_ok, err_ok = self._call(["remove-all", "--yes"])
        self.assertEqual(rc_ok, 0, (out_ok, err_ok))
        self.assertFalse(self.unit_path.exists())
        self.assertFalse(self.root.exists())
        self.assertFalse(self.opt.exists())
        self.assertFalse(self.bin_path.exists())
        self.assertIn("남아 있는 항목이 없습니다", out_ok)
        idx_disable = events.index(("systemctl", ["disable", "--now", "studio-pg.service"]))
        idx_docker_rm = events.index(("docker", ["rm", "-f", "-v", "studio-pg"]))
        idx_reload = events.index(("systemctl", ["daemon-reload"]))
        self.assertLess(idx_disable, idx_docker_rm)
        self.assertLess(idx_docker_rm, idx_reload)

        # Reports leftover unit file if unlink fails.
        self.root.mkdir(parents=True, exist_ok=True)
        self.opt.mkdir(parents=True, exist_ok=True)
        self.bin_path.write_text("#!/bin/sh\n", encoding="utf-8")
        self.unit_path.write_text("[Unit]\nDescription=stuck\n", encoding="utf-8")
        self.docker_state.write_text(json.dumps({"exists": False, "rm_rc": 0, "inspect_err": "No such container\n"}), encoding="utf-8")
        orig_unlink = os.unlink
        def _fail_unit_unlink(p, *a, **kw):
            if str(p) == str(self.unit_path):
                raise PermissionError("locked unit")
            return orig_unlink(p, *a, **kw)
        with mock.patch("os.unlink", side_effect=_fail_unit_unlink):
            rc_l, out_l, _ = self._call(["remove-all", "--yes"])
        self.assertEqual(rc_l, 1)
        self.assertIn(str(self.unit_path), out_l)
        self.unit_path.unlink(missing_ok=True)

    # --- 5: serve host loopback only ---
    def test_5_serve_refuses_non_loopback_host(self):
        for bad in (
            ["serve", "imp-1", "--host", "0.0.0.0"],
            ["serve", "imp-1", "--host=0.0.0.0"],
            ["serve", "imp-1", "--host", "::"],
            ["serve", "imp-1", "--host", "192.168.1.5"],
            ["serve", "imp-1", "--host", "example.com"],
            ["serve", "imp-1", "--host"],
            ["serve", "imp-1", "--host="],
            ["serve", "imp-1", "--host", ""],
            ["serve", "imp-1", "--host", "127.0.0.1", "--host", "0.0.0.0"],
        ):
            self.prog_log.unlink(missing_ok=True)
            rc, out, err = self._call(bad, is_tty=True)
            self.assertEqual(rc, 1, bad)
            self.assertEqual(out, "", bad)
            self._assert_one_korean_line(err)
            self.assertEqual(self._read_jsonl(self.prog_log), [], bad)
        for good in (
            ["serve", "imp-1"],
            ["serve", "imp-1", "--host", "127.0.0.1"],
            ["serve", "imp-1", "--host=::1"],
            ["serve", "imp-1", "--host", "localhost"],
        ):
            self.prog_log.unlink(missing_ok=True)
            rc, _, err = self._call(good, is_tty=True)
            self.assertEqual(rc, 0, (good, err))
            self.assertEqual(len(self._read_jsonl(self.prog_log)), 1, good)

    # --- 7: Ctrl-C passes child exit code cleanly without traceback ---
    def test_7_ctrl_c_passes_child_exit_code_no_traceback(self):
        int_prog = _write_exec(
            self.opt / "int_prog.py",
            """#!/usr/bin/env python3
import signal, sys, time
try:
    print("ready", flush=True)
    time.sleep(10)
except KeyboardInterrupt:
    time.sleep(0.6)
    print("프로그램이 정리를 마쳤습니다", file=sys.stderr, flush=True)
    sys.exit(7)
""",
        )
        paths = dict(self.paths)
        paths["program"] = str(int_prog)
        runner = self.tmp / "run_int.py"
        runner.write_text(f"""
import importlib.machinery, importlib.util
loader = importlib.machinery.SourceFileLoader("ds", {str(_DEPLOY_STUDIO)!r})
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
mod.PATHS = {paths!r}
raise SystemExit(mod.main(["list"]))
""", encoding="utf-8")
        env = {**os.environ, "PATH": f"{self.stub_bin}:{self.orig_path}"}
        proc = subprocess.Popen([sys.executable, str(runner)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, start_new_session=True)
        try:
            line = proc.stdout.readline()
            self.assertEqual(line.strip(), "ready")
            os.killpg(proc.pid, signal.SIGINT)
            out, err = proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.assertEqual(proc.returncode, 7, (out, err))
        self.assertEqual(err.strip(), "프로그램이 정리를 마쳤습니다")

    def test_7_program_killed_by_a_signal_gives_128_plus_its_number(self):
        paths = dict(self.paths)
        paths["program"] = str(_write_exec(self.opt / "killed.py", "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"))
        runner = self._runner("run_killed.py", ["list"], paths)
        env = {**os.environ, "PATH": f"{self.stub_bin}:{self.orig_path}"}
        res = subprocess.run([sys.executable, str(runner)], capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(res.returncode, 128 + signal.SIGKILL)

    # --- 9: deploy/README.md notes ---
    def test_9_deploy_readme_notes(self):
        txt = (_REPO / "deploy" / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("rows-may-go-to", txt)
        self.assertNotIn("종료 코드 3", txt)
        self.assertIn("rm -rf /var/lib/studio/inbox/", txt)
        self.assertIn("rm -rf /var/lib/studio/export/", txt)
        self.assertNotIn("phone 종료,", txt)
        self.assertTrue("히스토리" in txt or "history" in txt.lower())
        self.assertIn("세션", txt)
        self.assertIn("postgres:17", txt)

    # --- passthrough, nice, no systemd-run ---
    def test_passthrough_args_exit_code_env_and_nice_without_systemd_run(self):
        args = ["confirm", "id-한글 공백", "--flag=값"]
        runner = self.tmp / "run_pass.py"
        runner.write_text(f"""
import importlib.machinery, importlib.util
loader = importlib.machinery.SourceFileLoader("ds", {str(_DEPLOY_STUDIO)!r})
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
mod.PATHS = {self.paths!r}
raise SystemExit(mod.main({args!r}))
""", encoding="utf-8")
        env_p = {
            **os.environ,
            "PATH": f"{self.stub_bin}:{self.orig_path}",
            "STUB_PROG_RC": "42",
            "STUB_PROG_OUT": "ok-out\n",
        }
        res_p = subprocess.run([sys.executable, str(runner)], capture_output=True, text=True, env=env_p)
        rc, out = res_p.returncode, res_p.stdout
        self.assertEqual(rc, 42)
        self.assertEqual(out, "ok-out\n")
        logged = self._read_jsonl(self.prog_log)
        self.assertEqual(logged[0]["argv"], args)
        self.assertEqual(logged[0]["DATABASE_URL"], f"postgres://studio_app@/studio?host={self.run_dir}")
        self.assertEqual(logged[0]["STUDIO_FILES"], str(self.files))
        self.assertEqual(self._read_jsonl(self.sr_log), [])
        nice_calls = self._read_jsonl(self.nice_log)
        self.assertEqual(len(nice_calls), 1)
        self.assertEqual(nice_calls[0][:2], ["-n", "10"])

    def test_deploy_studio_uses_studio_app_and_drops_phone_serve_proc(self):
        # R5: deploy/studio builds DATABASE_URL with studio_app (never studio),
        # drops _serve_phone serve_proc and read/serve commands to uid:975/gid:975,
        # keeps ts_proc and intake/export at root (connecting as studio_app).
        self.assertEqual(self.mod._db_url(), f"postgres://studio_app@/studio?host={self.run_dir}")
        self.assertNotIn("postgres://studio@", _DEPLOY_STUDIO.read_text(encoding="utf-8"))
        self.assertEqual(self.mod.APP_UID, 975)
        self.assertEqual(self.mod.APP_GID, 975)
        self.assertTrue({"serve", "list", "look", "find", "rows", "orphans"} <= set(self.mod.DROP_TO_APP_CMDS))
        self.assertFalse({"intake", "export", "remove-all"} & set(self.mod.DROP_TO_APP_CMDS))

        # Verify kwargs passed to subprocess when running as root (works on non-root CI too).
        seen_run = []
        def _fake_run(cmd, **kw):
            seen_run.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
        with mock.patch("os.geteuid", return_value=0), \
             mock.patch.object(self.mod.pwd, "getpwnam", side_effect=KeyError("studio-app")), \
             mock.patch.object(self.mod.subprocess, "run", side_effect=_fake_run):
            for cmd in ("serve", "list", "look", "find", "rows", "orphans"):
                seen_run.clear()
                rc, _, err = self._call([cmd, "arg1"])
                self.assertEqual(rc, 0, (cmd, err))
                self.assertEqual(seen_run[0][1].get("user"), 975, cmd)
                self.assertEqual(seen_run[0][1].get("group"), 975, cmd)
                self.assertEqual(seen_run[0][1].get("extra_groups"), [], cmd)
                self.assertEqual(seen_run[0][1]["env"]["DATABASE_URL"], f"postgres://studio_app@/studio?host={self.run_dir}")

            for cmd in ("intake", "export"):
                seen_run.clear()
                rc, _, err = self._call([cmd, "arg1"])
                self.assertEqual(rc, 0, (cmd, err))
                self.assertNotIn("user", seen_run[0][1], cmd)
                self.assertNotIn("group", seen_run[0][1], cmd)
                self.assertEqual(seen_run[0][1]["env"]["DATABASE_URL"], f"postgres://studio_app@/studio?host={self.run_dir}")

        # Verify _serve_phone passes drop_to_app=True for serve_proc and False for ts_proc.
        popen_calls = []
        class _DummyProc:
            def __init__(self, rc): self._rc = rc
            def poll(self): return self._rc
            def terminate(self): pass
            def wait(self, timeout=None): return self._rc
            def kill(self): pass
        def _fake_popen(cmd, **kw):
            popen_calls.append((cmd, kw))
            return _DummyProc(0 if len(popen_calls) == 1 else None)
        with mock.patch("os.geteuid", return_value=0), \
             mock.patch.object(self.mod.pwd, "getpwnam", side_effect=KeyError("studio-app")), \
             mock.patch.object(self.mod, "_read_tailscale_serve_status", return_value={"TCP": {}}), \
             mock.patch.object(self.mod, "_tailnet_host", return_value="demo.tail.ts.net"), \
             mock.patch.object(self.mod, "_import_refusal", return_value=None), \
             mock.patch.object(self.mod.subprocess, "Popen", side_effect=_fake_popen):
            rc, _, _ = self._call(["phone", "imp-1"])
        self.assertEqual(len(popen_calls), 2)
        serve_cmd, serve_kw = popen_calls[0]
        ts_cmd, ts_kw = popen_calls[1]
        self.assertIn("serve", serve_cmd)
        self.assertEqual((serve_kw.get("user"), serve_kw.get("group"), serve_kw.get("extra_groups")), (975, 975, []))
        self.assertEqual(serve_kw["env"]["DATABASE_URL"], f"postgres://studio_app@/studio?host={self.run_dir}")
        self.assertIn("tailscale", ts_cmd[0])
        self.assertNotIn("user", ts_kw)
        self.assertNotIn("group", ts_kw)

        # When executed as real root, verify kernel UID/GID drop end-to-end.
        if os.geteuid() == 0:
            self.prog_log.unlink(missing_ok=True)
            self.ts_log.unlink(missing_ok=True)
            self.list_log.unlink(missing_ok=True)
            rc, _, _ = self._call(["phone", "imp-1"], env_extra={"STUB_SERVE_MODE": "die"})
            self.assertNotEqual(rc, 0)
            p_entries = self._read_jsonl(self.prog_log)
            self.assertEqual((p_entries[0]["uid"], p_entries[0]["gid"], p_entries[0]["groups"]), (975, 975, []))
            self.assertEqual(p_entries[0]["DATABASE_URL"], f"postgres://studio_app@/studio?host={self.run_dir}")
            l_entries = self._read_jsonl(self.list_log)
            self.assertEqual((l_entries[0]["uid"], l_entries[0]["gid"], l_entries[0]["groups"]), (975, 975, []))
            ts_entries = self._read_jsonl(self.ts_log)
            self.assertTrue(all(e["uid"] == 0 for e in ts_entries), ts_entries)

            # Root-only 0700 directory for intake stays readable by intake (no uid drop), while DB URL is studio_app.
            priv_in = self.tmp / "root_only_in"
            priv_in.mkdir(mode=0o700)
            os.chmod(priv_in, 0o700)
            (priv_in / "a.csv").write_text("k,v\n1,2\n", encoding="utf-8")
            self.prog_log.unlink(missing_ok=True)
            with mock.patch.object(self.mod.shutil, "disk_usage", return_value=_Usage(100 * 1024**3, 0, 30 * 1024**3)):
                rc_in, _, err_in = self._call(["intake", str(priv_in)])
            self.assertEqual(rc_in, 0, err_in)
            in_entry = self._read_jsonl(self.prog_log)[0]
            self.assertEqual(in_entry["uid"], 0)
            self.assertEqual(in_entry["DATABASE_URL"], f"postgres://studio_app@/studio?host={self.run_dir}")

    # --- item 1 static checks on deploy/install ---
    def test_install_script_constants_and_non_root_refusal(self):
        txt = _DEPLOY_INSTALL.read_text(encoding="utf-8")
        self.assertIn("set -euo pipefail", txt)
        self.assertIn("postgres@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a", txt)
        self.assertIn("--network none", txt)
        self.assertIn("--require-hashes", txt)
        self.assertIn("git archive", txt)

    # --- item 3: renamed, unkept uncapped, orphans exclusive lock, cut csv ---
    def test_3_renamed_finding_and_meta_and_find_rows(self):
        from studio import cli as climod, look as lookmod, parse as parsemod
        d = self.tmp / "ren"
        d.mkdir()
        long_name = ("가" * 80) + ".csv"
        (d / long_name).write_text("이름,값\n나래,1\n", encoding="utf-8")
        items, notes, _ = parsemod.walk_safe_folder(d)
        self.assertEqual(len(items), 1)
        sr = items[0][0]
        ren_notes = [n for n in notes if n[3].get("stored_path") == sr]
        self.assertEqual(len(ren_notes), 1)
        self.assertEqual(ren_notes[0][0], "renamed")
        self.assertEqual(ren_notes[0][3]["original_path"], long_name)
        self.assertEqual(lookmod.kind_ko("renamed"), "이름 바뀜")
        sql = (_REPO / "db" / "migrations" / "001_intake.sql").read_text(encoding="utf-8")
        self.assertIn("WHEN 'renamed' THEN '이름 바뀜'", sql)
        self.assertIn("CREATE TABLE IF NOT EXISTS raw.not_kept", sql)
        self.assertIn("raw.add_not_kept", sql)

        # >200 renamed files: every single one gets original_path stored whole in raw.file.meta
        d2 = self.tmp / "ren_many"
        d2.mkdir()
        for i in range(210):
            nm = ("가" * 80) + f"_{i:03d}.csv"
            (d2 / nm).write_text("a,b\n1,2\n", encoding="utf-8")
        stored_meta = []
        class _MetaConn:
            def execute(self, sql, params=None):
                if "raw.add_file" in sql:
                    stored_meta.append(params[-1])
                elif "raw.finish_file" in sql:
                    stored_meta.append(params[-1])
            def one(self, sql, params=None):
                if "open_import" in sql:
                    return ("00000000-0000-0000-0000-000000000088",)
                if "raw.add_file" in sql:
                    return (len(stored_meta) + 1,)
                return (210, 200)
        @contextmanager
        def _mtx(_role): yield _MetaConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.files), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "_tx", side_effect=_mtx), \
             mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            rc = climod.main(["intake", str(d2)])
        self.assertEqual(rc, 0)
        with_orig = [m for m in stored_meta if isinstance(m, dict) and m.get("original_path")]
        self.assertGreaterEqual(len(with_orig), 210)
        for m in with_orig:
            self.assertGreater(len(m["original_path"]), 75)

        # find and rows show original_path when present
        class _OrigStub:
            def one(self, sql, params=None):
                if "not_kept_count" in sql: return (0,)
                if "FROM raw.import" in sql: return (1,)
                return None
            def query(self, sql, params=None):
                if "meta->>'original_path'" in sql and "rel_path=$2" in sql:
                    return [(1, sr, "text", "read", None, None, "hello\n", long_name)]
                if "SELECT rel_path,meta->>'original_path'" in sql:
                    return [(sr, long_name)]
                if "SELECT rel_path FROM raw.file" in sql:
                    return [(sr,)]
                if "extracted_text IS NOT NULL" in sql:
                    return [(sr, "text", "hello\n")]
                return []
        f_res = lookmod.find_text(_OrigStub(), "1", "hello")
        self.assertEqual(f_res["hits"][0]["original_path"], long_name)
        r_res = lookmod.load_rows(_OrigStub(), "1", sr)
        self.assertEqual(r_res["original_path"], long_name)

    def test_3_unkept_names_uncapped_and_exported(self):
        from studio import cli as climod
        d = self.tmp / "unkept_many"
        d.mkdir()
        target = self.tmp / "ext_target.txt"
        target.write_text("x", encoding="utf-8")
        (d / "ok.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        for i in range(210):
            os.symlink(target, d / f"skip_{i:03d}.csv")
        nk_recorded = []
        class _NKConn:
            def execute(self, sql, params=None):
                if "raw.add_not_kept" in sql:
                    nk_recorded.append(params[1])
            def one(self, sql, params=None):
                if "open_import" in sql: return ("00000000-0000-0000-0000-000000000077",)
                if "raw.add_file" in sql: return (1,)
                return (1, 200)
        @contextmanager
        def _ntx(_role): yield _NKConn()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.files), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "_tx", side_effect=_ntx), \
             mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            rc = climod.main(["intake", str(d)])
        self.assertEqual(rc, 0)
        self.assertEqual(len(nk_recorded), 210)
        self.assertIn("skip_209.csv", nk_recorded)

        # export returns all 210 from raw.not_kept
        class _ExpConn:
            def one(self, sql, params=None): return (1,)
            def query(self, sql, params=None):
                if "FROM raw.not_kept" in sql:
                    return [(n,) for n in nk_recorded]
                return []
        @contextmanager
        def _etx(_role): yield _ExpConn()
        exp_dest = self.tmp / "exp_all"
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.files), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "_tx", side_effect=_etx), \
             mock.patch("sys.stdout", out):
            rc = climod.main(["export", "00000000-0000-0000-0000-000000000077", str(exp_dest)])
        self.assertEqual(rc, 0)
        skips = json.loads(out.getvalue())["skipped_at_intake"]
        self.assertEqual(len(skips), 210)
        self.assertIn("skip_209.csv", skips)

    def test_3_orphans_exclusive_lock_refuses_while_loading(self):
        from studio import cli as climod
        sql_seen = []
        class _BusyConn:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            @contextmanager
            def tx(self): yield self
            def execute(self, sql, params=None): sql_seen.append(sql)
            def one(self, sql, params=None):
                sql_seen.append(sql)
                if "pg_try_advisory_xact_lock" in sql:
                    return (False,)
                return (None,)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"STUDIO_FILES": str(self.files), "DATABASE_URL": "postgres://127.0.0.1/y"}), \
             mock.patch.object(climod, "connect", return_value=_BusyConn()), \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = climod.main(["orphans", "--json"])
        self.assertEqual(rc, 1)
        self.assertEqual(out.getvalue(), "")
        self._assert_one_korean_line(err.getvalue())
        self.assertTrue(any("pg_try_advisory_xact_lock(" in s for s in sql_seen), sql_seen)

    def test_3_cut_csv_undecided_separator_names_both_reasons(self):
        from studio import look as lookmod, parse as parsemod
        p = self.tmp / "cut_semi.csv"
        p.write_text("이름;금액\n" + "".join(f"원생{i};185,000\n" for i in range(100)), encoding="utf-8")
        bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
        try:
            with mock.patch.dict(os.environ, {"STUDIO_MAX_TEXT_CHARS": "40"}):
                parsemod._child_parse(p, ".csv", "cut_semi", bf)
            bf.seek(0)
            ev = json.loads(bf.read().strip())
        finally:
            bf.close()
            os.unlink(bf.name)
        self.assertEqual(ev["kind"], "csv")
        self.assertIn("separator unknown", ev["read_status"])
        self.assertIn("text cut", ev["read_status"])
        reason = ev["meta"]["reason"]
        self.assertIn("구분 기호", reason)
        self.assertIn("일부만 보관", reason)
        sk = lookmod._status_ko(ev["read_status"], reason)
        self.assertIn("구분 기호", sk)
        self.assertIn("일부만 보관", sk)


_GOOD_HBA_RULES = [
    {"type": "local", "database": ["all"], "user_name": ["studio"], "address": None, "netmask": None, "auth_method": "peer", "options": ["map=studio_admin"], "error": None},
    {"type": "local", "database": ["studio"], "user_name": ["studio_app_host"], "address": None, "netmask": None, "auth_method": "peer", "options": ["map=studio_host"], "error": None},
    {"type": "local", "database": ["studio"], "user_name": ["studio_app"], "address": None, "netmask": None, "auth_method": "peer", "options": ["map=studio_app"], "error": None},
    {"type": "local", "database": ["studio"], "user_name": ["all"], "address": None, "netmask": None, "auth_method": "reject", "options": None, "error": None},
]
_GOOD_IDENT_MAPPINGS = [
    {"map_name": "studio_admin", "sys_name": "postgres", "pg_username": "studio", "error": None},
    {"map_name": "studio_host", "sys_name": "root", "pg_username": "studio_app_host", "error": None},
    {"map_name": "studio_app", "sys_name": "studio-app", "pg_username": "studio_app", "error": None},
    {"map_name": "studio_app", "sys_name": "root", "pg_username": "studio_app", "error": None},
]


def _parse_pg_hba(text: str):
    valid_methods = {"peer", "trust", "reject", "scram-sha-256", "md5", "password", "ident"}
    rules = []
    has_err = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        toks = line.split()
        if toks[0] == "local" and len(toks) >= 4:
            method = toks[3]
            err = None if method in valid_methods else f"invalid auth method: {method}"
            if err:
                has_err = True
            rules.append({
                "type": "local",
                "database": toks[1].split(","),
                "user_name": toks[2].split(","),
                "address": None,
                "netmask": None,
                "auth_method": method if err is None else None,
                "options": toks[4:] or None,
                "error": err,
            })
        elif toks[0] in ("host", "hostssl", "hostnossl") and len(toks) >= 5:
            rules.append({
                "type": toks[0],
                "database": toks[1].split(","),
                "user_name": toks[2].split(","),
                "address": toks[3],
                "netmask": None,
                "auth_method": toks[4],
                "options": toks[5:] or None,
                "error": None,
            })
        else:
            has_err = True
            rules.append({
                "type": toks[0],
                "database": None,
                "user_name": None,
                "address": None,
                "netmask": None,
                "auth_method": None,
                "options": None,
                "error": f"invalid line: {line}",
            })
    return rules, has_err


def _parse_pg_ident(text: str):
    maps = []
    has_err = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        toks = line.split()
        if len(toks) == 3:
            maps.append({
                "map_name": toks[0],
                "sys_name": toks[1],
                "pg_username": toks[2],
                "error": None,
            })
        else:
            has_err = True
            maps.append({
                "map_name": None,
                "sys_name": None,
                "pg_username": None,
                "error": f"invalid line: {line}",
            })
    return maps, has_err


def _eval_local_auth(hba_text: str, ident_text: str, user: str, db: str, sys_user: str):
    rules, _ = _parse_pg_hba(hba_text)
    maps, _ = _parse_pg_ident(ident_text)
    for r in rules:
        if r.get("error") is not None or r.get("type") != "local":
            continue
        dbs = r.get("database") or []
        users = r.get("user_name") or []
        if "all" not in dbs and db not in dbs:
            continue
        if "all" not in users and user not in users:
            continue
        method = r.get("auth_method")
        if method == "trust":
            return "trust", ""
        if method == "scram-sha-256":
            return "scram-sha-256", ""
        if method == "reject":
            return "reject", f'pg_hba.conf rejects connection for host "[local]", user "{user}"'
        if method == "peer":
            opts = r.get("options") or []
            map_name = None
            for opt in opts:
                if opt.startswith("map="):
                    map_name = opt.split("=", 1)[1]
            if map_name is not None:
                for m in maps:
                    if m.get("error") is not None:
                        continue
                    if m["map_name"] == map_name and m["pg_username"] == user and m["sys_name"] == sys_user:
                        return "peer_ok", ""
                return "peer_fail", f'Peer authentication failed for user "{user}"'
            if sys_user == user:
                return "peer_ok", ""
            return "peer_fail", f'Peer authentication failed for user "{user}"'
    return "no_entry", f'no pg_hba.conf entry for host "[local]", user "{user}"'


class _FakePGServer:
    """Minimal AF_UNIX PostgreSQL v3 auth/query stand-in for InstallScriptTests."""

    def __init__(self, sock_path: Path, state_path: Path, pg_dir: Path):
        self.sock_path = sock_path
        self.state_path = state_path
        self.pg_dir = pg_dir
        # Whoever runs the test stands for root of the host.
        self._root_uid = os.getuid()
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        self.sock_path.unlink(missing_ok=True)
        import socket as _socket
        self._socket = _socket
        self.srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        try:
            self.srv.bind(str(self.sock_path))
            os.chmod(self.sock_path, 0o600)
            self.srv.listen(16)
            self.srv.settimeout(0.2)
        except BaseException:
            self.srv.close()
            raise
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.srv.close()
        self.sock_path.unlink(missing_ok=True)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except OSError:
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    @staticmethod
    def _recv_exact(conn, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            ch = conn.recv(n - len(buf))
            if not ch:
                return b""
            buf.extend(ch)
        return bytes(buf)

    @staticmethod
    def _pkt(kind: bytes, body: bytes) -> bytes:
        import struct
        return kind + struct.pack("!I", len(body) + 4) + body

    @classmethod
    def _send_err(cls, conn, code: str, msg: str):
        body = f"SERROR\x00VERROR\x00C{code}\x00M{msg}\x00\x00".encode("utf-8")
        conn.sendall(cls._pkt(b"E", body))

    def _loaded_texts(self, st: dict):
        hba = st.get("loaded_hba_text")
        ident = st.get("loaded_ident_text")
        if hba is None:
            hba = "local all all trust\n"
        if ident is None:
            ident = ""
        return hba, ident

    def _handle(self, conn):
        import base64, struct
        try:
            conn.settimeout(2.0)
            hdr = self._recv_exact(conn, 8)
            if len(hdr) < 8:
                return
            length, _proto = struct.unpack("!II", hdr)
            kv = self._recv_exact(conn, length - 8)
            parts = [p.decode("utf-8", "replace") for p in kv.split(b"\x00") if p]
            params = dict(zip(parts[0::2], parts[1::2]))
            user = params.get("user", "")
            db = params.get("database", user)
            st = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path.exists() else {}
            open_roles = set(st.get("open_roles") or [])
            missing_roles = set(st.get("missing_roles") or [])
            creds = conn.getsockopt(self._socket.SOL_SOCKET, self._socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", creds)
            is_root = uid == self._root_uid
            sys_user = "root" if is_root else ("studio-app" if uid == 975 else "nobody")
            loaded_hba, loaded_ident = self._loaded_texts(st)
            outcome, detail = _eval_local_auth(loaded_hba, loaded_ident, user, db, sys_user)

            fail_allowed = set(st.get("fail_allowed_roles") or [])
            if user in open_roles or (user == "studio" and not is_root and "nobody" in open_roles):
                conn.sendall(self._pkt(b"R", struct.pack("!I", 0)))
                if user in missing_roles:
                    self._send_err(conn, "28000", f'role "{user}" does not exist')
                    return
            elif user in fail_allowed and is_root:
                self._send_err(conn, "28000", f'Peer authentication failed for user "{user}"')
                return
            elif outcome in ("trust", "peer_ok"):
                conn.sendall(self._pkt(b"R", struct.pack("!I", 0)))
                if user in missing_roles:
                    self._send_err(conn, "28000", f'role "{user}" does not exist')
                    return
            elif outcome == "scram-sha-256":
                conn.sendall(self._pkt(b"R", struct.pack("!I", 10) + b"SCRAM-SHA-256\x00\x00"))
                pt = self._recv_exact(conn, 1)
                if pt != b"p":
                    return
                (plen,) = struct.unpack("!I", self._recv_exact(conn, 4))
                init_msg = self._recv_exact(conn, plen - 4)
                cfirst = init_msg.split(b"\x00", 1)[1][4:].decode("utf-8", "replace")
                r_val = dict(p.split("=", 1) for p in cfirst.split(",") if "=" in p and p.startswith(("n", "r"))).get("r", "x")
                salt = base64.b64encode(b"0123456789abcdef").decode("ascii")
                sfirst = f"r={r_val}srv,s={salt},i=4096".encode("utf-8")
                conn.sendall(self._pkt(b"R", struct.pack("!I", 11) + sfirst))
                pt2 = self._recv_exact(conn, 1)
                if pt2 != b"p":
                    return
                (plen2,) = struct.unpack("!I", self._recv_exact(conn, 4))
                _ = self._recv_exact(conn, plen2 - 4)
                self._send_err(conn, "28P01", f'password authentication failed for user "{user}"')
                return
            else:
                self._send_err(conn, "28000", detail)
                return

            conn.sendall(self._pkt(b"Z", b"I"))
            while True:
                t = self._recv_exact(conn, 1)
                if not t or t == b"X":
                    return
                (mlen,) = struct.unpack("!I", self._recv_exact(conn, 4))
                payload = self._recv_exact(conn, mlen - 4)
                if t == b"Q":
                    sql = payload.rstrip(b"\x00").decode("utf-8", "replace")
                    if "SELECT 1" in sql:
                        col = b"?column?\x00" + struct.pack("!IHIhiH", 0, 0, 23, 4, -1, 0)
                        conn.sendall(self._pkt(b"T", struct.pack("!H", 1) + col))
                        conn.sendall(self._pkt(b"D", struct.pack("!Hi", 1, 1) + b"1"))
                        conn.sendall(self._pkt(b"C", b"SELECT 1\x00"))
                    else:
                        conn.sendall(self._pkt(b"C", b"SET\x00"))
                    conn.sendall(self._pkt(b"Z", b"I"))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


class InstallScriptTests(unittest.TestCase):
    IMAGE = "postgres@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_inst_", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

        self.root = self.tmp / "var_lib_studio"
        self.opt = self.tmp / "opt_studio"
        self.bin_path = self.tmp / "studio_bin"
        self.lock_file = self.tmp / "studio-install.lock"
        self.systemd_dir = self.tmp / "systemd"
        self.stub_bin = self.tmp / "stub_bin"
        self.log_dir = self.tmp / "logs"
        for d in (self.stub_bin, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.docker_log = self.log_dir / "docker.jsonl"
        self.docker_state = self.log_dir / "docker_state.json"
        self.pid_counter = self.log_dir / "pid_idx.txt"
        self.pip_log = self.log_dir / "pip.jsonl"
        self.nice_log = self.log_dir / "nice.jsonl"
        self.chown_log = self.log_dir / "chown.jsonl"
        self.systemctl_log = self.log_dir / "systemctl.jsonl"
        self.systemctl_state = self.log_dir / "systemctl_state.json"
        self.systemctl_state.write_text(json.dumps({"is_active_rc": 0}), encoding="utf-8")
        self.user_log = self.log_dir / "user.jsonl"

        self.real_git = shutil.which("git")
        self.real_python = sys.executable
        self.real_getent = shutil.which("getent")

        # Rewrite only ROOT, OPT, BIN, LOCK_FILE, SYSTEMD_DIR in a test copy of deploy/install.
        src = _DEPLOY_INSTALL.read_text(encoding="utf-8")
        for old, new in (
            ('ROOT="/var/lib/studio"', f'ROOT="{self.root}"'),
            ('OPT="/opt/studio"', f'OPT="{self.opt}"'),
            ('BIN="/usr/local/bin/studio"', f'BIN="{self.bin_path}"'),
            ('LOCK_FILE="/run/studio-install.lock"', f'LOCK_FILE="{self.lock_file}"'),
            ('SYSTEMD_DIR="/etc/systemd/system"', f'SYSTEMD_DIR="{self.systemd_dir}"'),
        ):
            self.assertEqual(src.count(old), 1, f"expected single occurrence of {old}")
            src = src.replace(old, new, 1)
        self.install_copy = self.tmp / "install"
        _write_exec(self.install_copy, src)

        # Stub: id
        _write_exec(self.stub_bin / "id", "#!/usr/bin/env bash\necho 0\n")

        # Stub: getent, groupadd, useradd, chown, systemctl (never mutate host /etc or fail on non-root CI)
        _write_exec(
            self.stub_bin / "getent",
            f"""#!{self.real_python}
import os, sys
args = sys.argv[1:]
if args in (["group", "975"], ["group", "studio-app"]):
    print("studio-app:x:975:")
    sys.exit(0)
if args in (["passwd", "975"], ["passwd", "studio-app"]):
    print("studio-app:x:975:975:studio-app service:/nonexistent:/usr/sbin/nologin")
    sys.exit(0)
os.execv({self.real_getent!r}, [{self.real_getent!r}, *args])
""",
        )
        for tool in ("groupadd", "useradd"):
            _write_exec(
                self.stub_bin / tool,
                f"""#!{self.real_python}
import json, sys
with open({str(self.user_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps([{tool!r}, *sys.argv[1:]]) + "\\n")
sys.exit(0)
""",
            )
        _write_exec(
            self.stub_bin / "chown",
            f"""#!{self.real_python}
import json, sys
with open({str(self.chown_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "systemctl",
            f"""#!{self.real_python}
import json, os, sys
log_p = {str(self.systemctl_log)!r}
state_p = {str(self.systemctl_state)!r}
args = sys.argv[1:]
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
st = json.load(open(state_p, encoding="utf-8")) if os.path.exists(state_p) else {{"is_active_rc": 0}}
fail_cmd = st.get("fail_cmd")
if fail_cmd and args[:1] == [fail_cmd]:
    sys.stderr.write(f"simulated systemctl {{fail_cmd}} failure\\n")
    sys.exit(1)
if args[:1] == ["is-active"]:
    sys.exit(int(st.get("is_active_rc", 0)))
if args[:1] in (["start"], ["restart"]):
    st["is_active_rc"] = 0
    json.dump(st, open(state_p, "w", encoding="utf-8"))
sys.exit(0)
""",
        )

        # Stub: pip
        _write_exec(
            self.stub_bin / "pip",
            f"""#!{self.real_python}
import json, sys
with open({str(self.pip_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(0)
""",
        )

        # Stub: python3 (handles -m venv, delegates everything else to real python3)
        _write_exec(
            self.stub_bin / "python3",
            f"""#!{self.real_python}
import os, shutil, sys
args = sys.argv[1:]
if len(args) >= 3 and args[0] == "-m" and args[1] == "venv":
    vbin = os.path.join(args[2], "bin")
    os.makedirs(vbin, exist_ok=True)
    py_p = os.path.join(vbin, "python")
    with open(py_p, "w", encoding="utf-8") as f:
        f.write("#!/usr/bin/env bash\\nexit 0\\n")
    os.chmod(py_p, 0o755)
    pip_p = os.path.join(vbin, "pip")
    shutil.copy2({str(self.stub_bin / "pip")!r}, pip_p)
    os.chmod(pip_p, 0o755)
    sys.exit(0)
os.execv({self.real_python!r}, [{self.real_python!r}, *args])
""",
        )

        # Stub: git (archive emits minimal tar, other subcommands delegate to real git)
        _write_exec(
            self.stub_bin / "git",
            f"""#!{self.real_python}
import io, os, sys, tarfile
args = sys.argv[1:]
if "archive" in args:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        data = b""
        ti = tarfile.TarInfo("requirements.txt")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    sys.stdout.buffer.write(buf.getvalue())
    sys.stdout.buffer.flush()
    sys.exit(0)
os.execv({self.real_git!r}, [{self.real_git!r}, *args])
""",
        )

        # Stub: nice (avoids step 6 executing real /opt/studio)
        _write_exec(
            self.stub_bin / "nice",
            f"""#!{self.real_python}
import json, sys
with open({str(self.nice_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(0)
""",
        )

        # Write a tiny zero-import rules helper so the docker stub stays fast.
        import inspect as _inspect
        self.rules_helper = self.log_dir / "pg_rules_helper.py"
        self.rules_helper.write_text(
            "\n\n".join(
                _inspect.getsource(fn)
                for fn in (_parse_pg_hba, _parse_pg_ident, _eval_local_auth)
            )
            + "\n",
            encoding="utf-8",
        )

        self.pg_server = _FakePGServer(self.root / "run" / ".s.PGSQL.5432", self.docker_state, self.root / "pg")
        self.addCleanup(self.pg_server.close)

        # Stub: docker
        _write_exec(
            self.stub_bin / "docker",
            f"""#!{self.real_python}
import json, os, signal, sys
sys.path.insert(0, {str(self.log_dir)!r})
from pg_rules_helper import _eval_local_auth, _parse_pg_hba, _parse_pg_ident
log_p = {str(self.docker_log)!r}
state_p = {str(self.docker_state)!r}
counter_p = {str(self.pid_counter)!r}
pg_dir = {str(self.root / "pg")!r}
args = sys.argv[1:]
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\\n")
st = json.load(open(state_p, encoding="utf-8"))
if args[:1] == ["inspect"]:
    if not st.get("exists", True):
        sys.exit(1)
    sys.stdout.write(json.dumps([st["inspect"]]))
    sys.exit(0)
if args[:1] == ["start"]:
    st["inspect"]["State"]["Running"] = True
    json.dump(st, open(state_p, "w", encoding="utf-8"))
    sys.exit(0)
if args[:1] == ["run"]:
    sys.exit(0)
if args[:1] == ["update"]:
    sys.exit(0)
if args[:1] == ["exec"]:
    i = 1
    user = None
    exec_env = {{}}
    while i < len(args) and args[i] in ("-i", "--interactive", "-u", "--user", "-e", "--env"):
        if args[i] in ("-i", "--interactive"):
            i += 1
            continue
        if args[i] in ("-u", "--user"):
            user = args[i + 1]
        else:
            k, _, v = args[i + 1].partition("=")
            exec_env[k] = v
        i += 2
    cmd = args[i + 1:]
    if cmd and cmd[0] == "sh":
        sys.exit(1 if st.get("container_user_fail") else 0)
    if cmd and cmd[0] == "pg_isready":
        sys.exit(0 if st.get("pg_ready", True) else 1)
    if any("postmaster.pid" in a for a in cmd):
        seq = st.get("pid_sequence", ["1"])
        idx = int(open(counter_p).read().strip()) if os.path.exists(counter_p) else 0
        val = seq[min(idx, len(seq) - 1)]
        with open(counter_p, "w", encoding="utf-8") as f:
            f.write(str(idx + 1))
        sys.stdout.write(f"{{val}}\\n")
        sys.exit(0)
    if cmd and cmd[0] == "pg_ctl" and "reload" in cmd:
        attempt = st.get("reload_attempts", 0) + 1
        st["reload_attempts"] = attempt
        fail_on = st.get("reload_fail_on") or []
        if st.get("reload_fail_always") or attempt in fail_on:
            json.dump(st, open(state_p, "w", encoding="utf-8"))
            sys.exit(1)
        if st.get("reload_fail"):
            st["reload_fail"] = False
            st["reload_fail_seen"] = True
            json.dump(st, open(state_p, "w", encoding="utf-8"))
            sys.exit(1)
        hba_p = os.path.join(pg_dir, "pg_hba.conf")
        ident_p = os.path.join(pg_dir, "pg_ident.conf")
        if os.path.exists(hba_p):
            disk_hba = open(hba_p, encoding="utf-8").read()
            _, hba_err = _parse_pg_hba(disk_hba)
            if not hba_err:
                st["loaded_hba_text"] = disk_hba
        if os.path.exists(ident_p):
            disk_ident = open(ident_p, encoding="utf-8").read()
            _, ident_err = _parse_pg_ident(disk_ident)
            if not ident_err:
                st["loaded_ident_text"] = disk_ident
        st["reload_count"] = st.get("reload_count", 0) + 1
        sig_name = st.get("signal_on_reload")
        should_sig = bool(sig_name) and not st.get("signal_sent")
        if should_sig:
            st["signal_sent"] = True
        json.dump(st, open(state_p, "w", encoding="utf-8"))
        if should_sig:
            sig = getattr(signal, "SIG" + sig_name)
            os.kill(os.getppid(), sig)
        sys.exit(0)
    if cmd and cmd[0] == "psql":
        if user == "nobody":
            if "nobody_psql_rc" in st or "nobody_psql_stderr" in st:
                msg = st.get("nobody_psql_stderr", "")
                if msg:
                    sys.stderr.write(msg)
                sys.exit(int(st.get("nobody_psql_rc", 2)))
            pg_role = "studio"
            if "-U" in cmd:
                pg_role = cmd[cmd.index("-U") + 1]
            loaded_hba = st.get("loaded_hba_text", "local all all trust\\n")
            loaded_ident = st.get("loaded_ident_text", "")
            outcome, detail = _eval_local_auth(loaded_hba, loaded_ident, pg_role, "studio", "nobody")
            if outcome == "trust":
                sys.exit(0)
            if exec_env.get("LC_ALL") != "C":
                sys.stderr.write("psql: 오류: 인증 실패 (locale not C)\\n")
                sys.exit(2)
            sys.stderr.write(f'psql: error: connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" failed: FATAL:  {{detail}}\\n')
            sys.exit(2)
        sql = cmd[-1] if cmd else ""
        if "pg_conf_load_time" in sql:
            rc = int(st.get("load_time_rc", 0))
            if rc == 0:
                sys.stdout.write(f"2026-12-26 10:00:{{st.get('reload_count', 0):02d}}+00\\n")
            sys.exit(rc)
        if "pg_hba_file_rules" in sql:
            rc = int(st.get("hba_query_rc", 0))
            if rc == 0:
                if "hba_rules" in st:
                    rules = st["hba_rules"]
                else:
                    hba_p = os.path.join(pg_dir, "pg_hba.conf")
                    rules, _ = _parse_pg_hba(open(hba_p, encoding="utf-8").read()) if os.path.exists(hba_p) else ([], False)
                sys.stdout.write(json.dumps(rules) + "\\n")
            sys.exit(rc)
        if "pg_ident_file_mappings" in sql:
            rc = int(st.get("ident_query_rc", 0))
            if rc == 0:
                if "ident_mappings" in st:
                    maps = st["ident_mappings"]
                else:
                    ident_p = os.path.join(pg_dir, "pg_ident.conf")
                    maps, _ = _parse_pg_ident(open(ident_p, encoding="utf-8").read()) if os.path.exists(ident_p) else ([], False)
                sys.stdout.write(json.dumps(maps) + "\\n")
            sys.exit(rc)
        sys.exit(0)
    sys.exit(1)
sys.exit(0)
""",
        )

    def _inspect_payload(self, *, image=None, mounts=None, running=True, network_mode="none", networks=None):
        if image is None:
            image = self.IMAGE
        if mounts is None:
            mounts = [
                {"Type": "bind", "Source": str(self.root / "pg"), "Destination": "/var/lib/postgresql/data"},
                {"Type": "bind", "Source": str(self.root / "run"), "Destination": "/var/run/postgresql"},
            ]
        return {
            "Config": {"Image": image},
            "HostConfig": {"NetworkMode": network_mode},
            "NetworkSettings": {"Networks": networks if networks is not None else {"none": {}}},
            "Mounts": mounts,
            "State": {"Running": running},
        }

    def _set_docker_state(self, *, inspect, exists=True, pg_ready=True, pid_sequence=None):
        self.docker_state.write_text(json.dumps({
            "exists": exists,
            "inspect": inspect,
            "pg_ready": pg_ready,
            "pid_sequence": pid_sequence if pid_sequence is not None else ["1"],
        }), encoding="utf-8")

    def _read_jsonl(self, p: Path) -> list:
        if not p.exists():
            return []
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def _run_install(self):
        env = {**os.environ, "PATH": f"{self.stub_bin}:{os.environ.get('PATH', '')}"}
        def _restore_sigs():
            for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(s, signal.SIG_DFL)
        return subprocess.run(
            ["bash", str(self.install_copy)],
            cwd=str(_REPO),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            preexec_fn=_restore_sigs,
        )

    def test_install_existing_running_container(self):
        self._set_docker_state(inspect=self._inspect_payload(running=True))
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self._read_jsonl(self.docker_log)
        self.assertFalse(any(c[:1] == ["start"] for c in calls), calls)
        self.assertFalse(any(c[:1] == ["run"] for c in calls), calls)
        self.assertTrue(any(c[:1] == ["exec"] and any("postmaster.pid" in a for a in c) for c in calls), calls)

    def test_install_existing_stopped_container_starts_it(self):
        self._set_docker_state(inspect=self._inspect_payload(running=False))
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self._read_jsonl(self.docker_log)
        self.assertIn(["start", "studio-pg"], calls)
        self.assertFalse(any(c[:1] == ["run"] for c in calls), calls)

    def test_install_refuses_other_image(self):
        self._set_docker_state(inspect=self._inspect_payload(image="postgres:16", running=True))
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("이미지", res.stderr)
        calls = self._read_jsonl(self.docker_log)
        self.assertFalse(any(c[:1] in (["run"], ["start"]) for c in calls), calls)
        self.assertFalse(self.opt.exists())
        self.assertFalse(self.bin_path.exists())

    def test_install_refuses_other_mount(self):
        wrong_mounts = [
            {"Type": "bind", "Source": "/other/pg", "Destination": "/var/lib/postgresql/data"},
            {"Type": "bind", "Source": str(self.root / "run"), "Destination": "/var/run/postgresql"},
        ]
        self._set_docker_state(inspect=self._inspect_payload(mounts=wrong_mounts, running=True))
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("마운트", res.stderr)
        calls = self._read_jsonl(self.docker_log)
        self.assertFalse(any(c[:1] in (["run"], ["start"]) for c in calls), calls)
        self.assertFalse(self.opt.exists())
        self.assertFalse(self.bin_path.exists())

    def test_install_refuses_other_network(self):
        for nm, nets in (("bridge", {"bridge": {}}), ("none", {"none": {}, "bridge": {}})):
            self._set_docker_state(inspect=self._inspect_payload(network_mode=nm, networks=nets, running=True))
            res = self._run_install()
            self.assertNotEqual(res.returncode, 0, (nm, nets))
            self.assertIn("네트워크", res.stderr)
            calls = self._read_jsonl(self.docker_log)
            self.assertFalse(any(c[:1] in (["run"], ["start"]) for c in calls), calls)
            self.assertFalse(self.opt.exists())
            self.assertFalse(self.bin_path.exists())

    def test_install_waits_until_postmaster_pid_is_1(self):
        self._set_docker_state(inspect=self._inspect_payload(running=True), pg_ready=True, pid_sequence=["-51", "1"])
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self._read_jsonl(self.docker_log)
        pid_checks = [c for c in calls if c[:1] == ["exec"] and any("postmaster.pid" in a for a in c)]
        ready_checks = [c for c in calls if c[:1] == ["exec"] and "pg_isready" in c]
        self.assertEqual(len(pid_checks), 2, calls)
        self.assertEqual(len(ready_checks), 2, calls)

    # --- H11 / H19: database login rules ---
    MSG_REVERTED = "데이터베이스 로그인 규칙을 바꾸지 못해 이전 규칙으로 되돌렸습니다"
    MSG_REVERT_FAILED = "이전 데이터베이스 로그인 규칙으로 되돌리지 못했습니다"
    MSG_UNCHANGED = "데이터베이스 로그인 규칙을 확인하지 못했으며 아무것도 바꾸지 않았습니다"
    MSG_OPEN = "막혀야 할 데이터베이스 로그인이 열려 있습니다"
    MSG_ALREADY_RUNNING = "다른 설치 작업이 이미 진행 중입니다"
    MSG_NOBODY_UNPROVEN = "nobody 계정의 로그인 거부를 규칙으로 확인하지 못했습니다"
    MSG_ROOT_LOGIN_FAILED = "관리자(root) 계정으로 데이터베이스에 들어가지 못했습니다"

    def _seed_old_pg_files(self, hba: str = "local all all trust\nhost all all all trust\n", ident: str = "# old ident\n", mode: int = 0o640):
        pg_dir = self.root / "pg"
        pg_dir.mkdir(parents=True, exist_ok=True)
        hba_p = pg_dir / "pg_hba.conf"
        ident_p = pg_dir / "pg_ident.conf"
        hba_p.write_text(hba, encoding="utf-8")
        ident_p.write_text(ident, encoding="utf-8")
        os.chmod(hba_p, mode)
        os.chmod(ident_p, mode)
        return hba_p, ident_p

    def test_source_rules_have_only_allowed_lines(self):
        hba_txt = (_REPO / "deploy" / "pg" / "pg_hba.conf").read_text(encoding="utf-8")
        ident_txt = (_REPO / "deploy" / "pg" / "pg_ident.conf").read_text(encoding="utf-8")
        self.assertEqual(hba_txt.splitlines(), [
            "local all studio peer map=studio_admin",
            "local studio studio_app_host peer map=studio_host",
            "local studio studio_app peer map=studio_app",
            "local studio all reject",
        ])
        self.assertEqual(ident_txt.splitlines(), [
            "studio_admin postgres studio",
            "studio_host root studio_app_host",
            "studio_app studio-app studio_app",
            "studio_app root studio_app",
        ])
        for pat in (r"\btrust\b", r"(?m)^\s*host\w*\b", r"\breplication\b", r"\bscram-sha-256\b", r"\bstudio_root\b"):
            self.assertNotRegex(hba_txt, pat)
        self.assertNotIn("studio_root", ident_txt)

    def test_studio_pg_hba_ident_blocks_host_root_superuser_and_allows_studio_app_and_host(self):
        # R2 + R2-01: verify check_rules.py and auth evaluation enforce exact peer maps.
        hba_txt = (_REPO / "deploy" / "pg" / "pg_hba.conf").read_text(encoding="utf-8")
        ident_txt = (_REPO / "deploy" / "pg" / "pg_ident.conf").read_text(encoding="utf-8")

        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio", "studio", "root")[0], "peer_fail")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio", "studio", "studio-app")[0], "peer_fail")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio", "studio", "nobody")[0], "peer_fail")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio", "studio", "postgres")[0], "peer_ok")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio_app_host", "studio", "root")[0], "peer_ok")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio_app_host", "studio", "studio-app")[0], "peer_fail")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio_app", "studio", "studio-app")[0], "peer_ok")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio_app", "studio", "root")[0], "peer_ok")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio_app", "studio", "nobody")[0], "peer_fail")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "postgres", "studio", "root")[0], "reject")
        self.assertEqual(_eval_local_auth(hba_txt, ident_txt, "studio_app_owner", "studio", "root")[0], "reject")

        check_py = _REPO / "deploy" / "pg" / "check_rules.py"
        ok_res = subprocess.run(
            [sys.executable, str(check_py), json.dumps(_GOOD_HBA_RULES), json.dumps(_GOOD_IDENT_MAPPINGS), str(_REPO / "deploy" / "pg")],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)

        bad_ident = [{"map_name": "studio_root", "sys_name": "root", "pg_username": "studio", "error": None}]
        bad_res = subprocess.run(
            [sys.executable, str(check_py), json.dumps(_GOOD_HBA_RULES), json.dumps(bad_ident)],
            capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(bad_res.returncode, 0)

    def test_studio_pg_service_unit_hardening_and_shared_install_rules(self):
        # R1 + A-03 + M-04: studio-pg.service hardening, flags, and single shared reconcile helper.
        unit_p = _REPO / "deploy" / "studio-pg.service"
        unit_txt = unit_p.read_text(encoding="utf-8")
        for req in (
            "--network none",
            "--cpus 1",
            "--memory 512m",
            "--memory-swap 512m",
            "--shm-size 128m",
            "-c listen_addresses=",
            "NoNewPrivileges=yes",
            "ProtectSystem=full",
            "RestrictSUIDSGID=yes",
            "ExecStartPost=/opt/studio/deploy/pg/reconcile.sh --post-start",
            self.IMAGE,
        ):
            self.assertIn(req, unit_txt, req)
        self.assertNotIn("unless-stopped", unit_txt)

        inst_txt = _DEPLOY_INSTALL.read_text(encoding="utf-8")
        self.assertIn('source "$RECONCILE_SH"', inst_txt)
        self.assertNotIn('chmod 0700 "$ROOT"', inst_txt)
        docker_run_branch = inst_txt.split("# 2.", 1)[1].split("\nelse\n", 1)[1].split("\nfi\n", 1)[0]
        self.assertNotIn("unless-stopped", docker_run_branch)
        self.assertIn("--restart no", docker_run_branch)

        self._seed_old_pg_files()
        self._set_docker_state(inspect=self._inspect_payload(running=True))
        # Initial install with studio-pg.service inactive (rc=3) must daemon-reload, enable, and start it.
        self.systemctl_state.write_text(json.dumps({"is_active_rc": 3}), encoding="utf-8")
        self.systemctl_log.unlink(missing_ok=True)
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(os.stat(self.root).st_mode & 0o777, 0o750)
        for sub in ("inbox", "files", "export"):
            self.assertEqual(os.stat(self.root / sub).st_mode & 0o777, 0o770, sub)
        chown_calls = self._read_jsonl(self.chown_log)
        self.assertIn(["0:975", str(self.root)], chown_calls)
        for sub in ("inbox", "files", "export"):
            self.assertIn(["0:975", str(self.root / sub)], chown_calls)
        installed_unit = self.systemd_dir / "studio-pg.service"
        self.assertTrue(installed_unit.is_file())
        self.assertEqual(installed_unit.read_bytes(), unit_p.read_bytes())
        self.assertEqual(os.stat(installed_unit).st_mode & 0o777, 0o644)
        sc_calls = self._read_jsonl(self.systemctl_log)
        self.assertEqual(sc_calls, [
            ["daemon-reload"],
            ["enable", "studio-pg.service"],
            ["is-active", "--quiet", "studio-pg.service"],
            ["start", "studio-pg.service"],
        ])

        # Idempotent rerun while active and unit unchanged only checks is-active.
        self.systemctl_log.unlink(missing_ok=True)
        res_idemp = self._run_install()
        self.assertEqual(res_idemp.returncode, 0, res_idemp.stderr)
        self.assertEqual(self._read_jsonl(self.systemctl_log), [["is-active", "--quiet", "studio-pg.service"]])

        # Unit update while active triggers daemon-reload, enable, and restart.
        installed_unit.write_text("[Unit]\nDescription=stale\n", encoding="utf-8")
        self.systemctl_log.unlink(missing_ok=True)
        res_upd = self._run_install()
        self.assertEqual(res_upd.returncode, 0, res_upd.stderr)
        self.assertEqual(self._read_jsonl(self.systemctl_log), [
            ["daemon-reload"],
            ["enable", "studio-pg.service"],
            ["is-active", "--quiet", "studio-pg.service"],
            ["restart", "studio-pg.service"],
        ])

        # systemctl start failure is NOT swallowed (fail-closed, no || true).
        self.systemctl_state.write_text(json.dumps({"is_active_rc": 3, "fail_cmd": "start"}), encoding="utf-8")
        res_fail = self._run_install()
        self.assertNotEqual(res_fail.returncode, 0)
        self.assertIn("simulated systemctl start failure", res_fail.stderr)
        self.systemctl_state.write_text(json.dumps({"is_active_rc": 0}), encoding="utf-8")

        # Direct ExecStartPost invocation of shared reconcile.sh --post-start succeeds and preserves 0750/0770.
        env = {
            **os.environ,
            "PATH": f"{self.stub_bin}:{os.environ.get('PATH', '')}",
            "CONTAINER": "studio-pg",
            "ROOT": str(self.root),
            "PG_SRC": str(_REPO / "deploy" / "pg"),
            "CHECK_RULES_PY": str(_REPO / "deploy" / "pg" / "check_rules.py"),
        }
        post_res = subprocess.run(
            ["bash", str(_REPO / "deploy" / "pg" / "reconcile.sh"), "--post-start"],
            cwd=str(_REPO), env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(post_res.returncode, 0, post_res.stderr)
        self.assertEqual(os.stat(self.root).st_mode & 0o777, 0o750)
        for sub in ("inbox", "files", "export"):
            self.assertEqual(os.stat(self.root / sub).st_mode & 0o777, 0o770, sub)

    def test_new_container_never_uses_trust_or_listen_addresses(self):
        self._set_docker_state(inspect=self._inspect_payload(running=True), exists=False)
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self._read_jsonl(self.docker_log)
        run_call = next(c for c in calls if c[:1] == ["run"])
        joined = " ".join(run_call)
        self.assertNotIn("trust", joined)
        self.assertNotIn("unless-stopped", joined)
        self.assertIn("POSTGRES_HOST_AUTH_METHOD=reject", run_call)
        self.assertIn("POSTGRES_INITDB_ARGS=--auth-host=reject", run_call)
        self.assertIn("POSTGRES_PASSWORD", run_call)
        self.assertFalse(any(a.startswith("POSTGRES_PASSWORD=") for a in run_call), run_call)
        self.assertEqual(run_call[-3:], ["postgres", "-c", "listen_addresses="])
        self.assertIn("--network", run_call)
        self.assertIn("none", run_call)
        self.assertIn("--memory", run_call)
        self.assertIn("--memory-swap", run_call)
        self.assertIn("512m", run_call)
        self.assertEqual(res.stdout, "")

    def test_writes_exact_rules_mode_600_no_leftovers_and_checks_logins(self):
        hba_p, ident_p = self._seed_old_pg_files()
        self._set_docker_state(inspect=self._inspect_payload(running=True))
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(hba_p.read_bytes(), (_REPO / "deploy" / "pg" / "pg_hba.conf").read_bytes())
        self.assertEqual(ident_p.read_bytes(), (_REPO / "deploy" / "pg" / "pg_ident.conf").read_bytes())
        self.assertEqual(os.stat(hba_p).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(ident_p).st_mode & 0o777, 0o600)
        leftovers = [p.name for p in (self.root / "pg").iterdir() if p.name.startswith((".pg_hba.conf.", ".pg_ident.conf."))]
        self.assertEqual(leftovers, [])
        calls = self._read_jsonl(self.docker_log)
        reloads = [c for c in calls if c[:1] == ["exec"] and "pg_ctl" in c and "reload" in c]
        self.assertEqual(len(reloads), 1, calls)
        nobody_calls = [c for c in calls if c[:1] == ["exec"] and "nobody" in c and "psql" in c]
        self.assertEqual(len(nobody_calls), 2, calls)

    def test_second_run_changes_nothing(self):
        hba_p, ident_p = self._seed_old_pg_files()
        self._set_docker_state(inspect=self._inspect_payload(running=True))
        r1 = self._run_install()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        hba_st1 = os.stat(hba_p)
        ident_st1 = os.stat(ident_p)
        hba_stat1 = (hba_st1.st_ino, hba_st1.st_uid, hba_st1.st_gid, hba_st1.st_mode & 0o777, hba_st1.st_mtime_ns)
        ident_stat1 = (ident_st1.st_ino, ident_st1.st_uid, ident_st1.st_gid, ident_st1.st_mode & 0o777, ident_st1.st_mtime_ns)
        self.docker_log.unlink(missing_ok=True)
        r2 = self._run_install()
        self.assertEqual(r2.returncode, 0, r2.stderr)
        hba_st2 = os.stat(hba_p)
        ident_st2 = os.stat(ident_p)
        self.assertEqual((hba_st2.st_ino, hba_st2.st_uid, hba_st2.st_gid, hba_st2.st_mode & 0o777, hba_st2.st_mtime_ns), hba_stat1)
        self.assertEqual((ident_st2.st_ino, ident_st2.st_uid, ident_st2.st_gid, ident_st2.st_mode & 0o777, ident_st2.st_mtime_ns), ident_stat1)
        self.assertEqual(os.stat(self.root).st_mode & 0o777, 0o750)
        for sub in ("inbox", "files", "export"):
            self.assertEqual(os.stat(self.root / sub).st_mode & 0o777, 0o770, sub)
        calls2 = self._read_jsonl(self.docker_log)
        self.assertFalse(any(c[:1] in (["run"], ["rm"], ["start"]) for c in calls2), calls2)
        reloads2 = [c for c in calls2 if c[:1] == ["exec"] and "pg_ctl" in c and "reload" in c]
        self.assertEqual(len(reloads2), 1, calls2)
        load_queries = [c for c in calls2 if c[:1] == ["exec"] and any("pg_conf_load_time" in a for a in c)]
        self.assertGreaterEqual(len(load_queries), 2, calls2)
        self.assertTrue(any(c[:1] == ["exec"] and any("pg_hba_file_rules" in a for a in c) for c in calls2), calls2)
        nobody_calls = [c for c in calls2 if c[:1] == ["exec"] and "nobody" in c and "psql" in c]
        self.assertEqual(len(nobody_calls), 2, calls2)
        self.assertIn("LC_ALL=C", nobody_calls[0], nobody_calls[0])

    def test_stopped_after_swap_then_run_again(self):
        good_hba = (_REPO / "deploy" / "pg" / "pg_hba.conf").read_text(encoding="utf-8")
        good_ident = (_REPO / "deploy" / "pg" / "pg_ident.conf").read_text(encoding="utf-8")
        self._seed_old_pg_files(good_hba, good_ident, mode=0o600)
        st = {
            "exists": True,
            "inspect": self._inspect_payload(running=True),
            "pg_ready": True,
            "pid_sequence": ["1"],
            "loaded_hba_text": "local all all trust\nhost all all all trust\n",
            "loaded_ident_text": "# old ident\n",
            "reload_count": 0,
        }
        self.docker_state.write_text(json.dumps(st), encoding="utf-8")
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        after = json.loads(self.docker_state.read_text(encoding="utf-8"))
        self.assertEqual(after.get("reload_count"), 1, after)
        self.assertEqual(after.get("loaded_hba_text"), good_hba)
        self.assertEqual(after.get("loaded_ident_text"), good_ident)
        calls = self._read_jsonl(self.docker_log)
        nobody_calls = [c for c in calls if c[:1] == ["exec"] and "nobody" in c and "psql" in c]
        self.assertEqual(len(nobody_calls), 2, calls)
        self.assertIn("LC_ALL=C", nobody_calls[0], nobody_calls[0])

    def test_signals_int_term_hup_roll_back_after_swap(self):
        orig_hba = "local all all trust\nhost all all all trust\n"
        orig_ident = "# old ident\n"
        for sig_name, want_rc in (("INT", 130), ("TERM", 143), ("HUP", 129)):
            with self.subTest(signal=sig_name):
                self.docker_log.unlink(missing_ok=True)
                hba_p, ident_p = self._seed_old_pg_files(orig_hba, orig_ident, mode=0o640)
                st = {
                    "exists": True,
                    "inspect": self._inspect_payload(running=True),
                    "pg_ready": True,
                    "pid_sequence": ["1"],
                    "loaded_hba_text": orig_hba,
                    "loaded_ident_text": orig_ident,
                    "signal_on_reload": sig_name,
                }
                self.docker_state.write_text(json.dumps(st), encoding="utf-8")
                res = self._run_install()
                self.assertEqual(res.returncode, want_rc, (sig_name, res.stderr))
                self.assertEqual(res.stderr.strip(), self.MSG_REVERTED, (sig_name, res.stderr))
                self.assertEqual(hba_p.read_text(encoding="utf-8"), orig_hba, sig_name)
                self.assertEqual(ident_p.read_text(encoding="utf-8"), orig_ident, sig_name)
                self.assertEqual(os.stat(hba_p).st_mode & 0o777, 0o640, sig_name)
                self.assertEqual(os.stat(ident_p).st_mode & 0o777, 0o640, sig_name)
                after = json.loads(self.docker_state.read_text(encoding="utf-8"))
                self.assertTrue(after.get("signal_sent"), sig_name)
                self.assertEqual(after.get("loaded_hba_text"), orig_hba, sig_name)
                self.assertEqual(after.get("loaded_ident_text"), orig_ident, sig_name)
                leftovers = [p.name for p in (self.root / "pg").iterdir() if p.name.startswith((".pg_hba.conf.", ".pg_ident.conf."))]
                self.assertEqual(leftovers, [], sig_name)

    def test_nobody_too_many_clients_fails_and_rolls_back(self):
        orig_hba = "local all all trust\nhost all all all trust\n"
        orig_ident = "# old ident\n"
        hba_p, ident_p = self._seed_old_pg_files(orig_hba, orig_ident, mode=0o640)
        st = {
            "exists": True,
            "inspect": self._inspect_payload(running=True),
            "pg_ready": True,
            "pid_sequence": ["1"],
            "loaded_hba_text": orig_hba,
            "loaded_ident_text": orig_ident,
            "nobody_psql_rc": 2,
            "nobody_psql_stderr": 'psql: error: connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" failed: FATAL:  sorry, too many clients already\n',
        }
        self.docker_state.write_text(json.dumps(st), encoding="utf-8")
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(self.MSG_NOBODY_UNPROVEN, res.stderr)
        self.assertIn("too many clients already", res.stderr)
        self.assertIn(self.MSG_REVERTED, res.stderr)
        self.assertEqual(hba_p.read_text(encoding="utf-8"), orig_hba)
        self.assertEqual(ident_p.read_text(encoding="utf-8"), orig_ident)

    def test_rollback_whose_reload_fails_keeps_backups_and_prints_commands(self):
        orig_hba = "local all all trust\nhost all all all trust\n"
        orig_ident = "# old ident\n"
        hba_p, ident_p = self._seed_old_pg_files(orig_hba, orig_ident, mode=0o640)
        st = {
            "exists": True,
            "inspect": self._inspect_payload(running=True),
            "pg_ready": True,
            "pid_sequence": ["1"],
            "loaded_hba_text": orig_hba,
            "loaded_ident_text": orig_ident,
            "hba_rules": [{"type": "local", "database": ["all"], "user_name": ["studio"], "address": None, "netmask": None, "auth_method": None, "options": None, "error": "invalid auth method"}],
            "reload_fail_on": [2],
        }
        self.docker_state.write_text(json.dumps(st), encoding="utf-8")
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(self.MSG_REVERT_FAILED, res.stderr)
        self.assertNotIn(self.MSG_REVERTED, res.stderr)
        baks_hba = sorted(p for p in (self.root / "pg").iterdir() if p.name.startswith(".pg_hba.conf.bak."))
        baks_ident = sorted(p for p in (self.root / "pg").iterdir() if p.name.startswith(".pg_ident.conf.bak."))
        self.assertEqual(len(baks_hba), 1, list((self.root / "pg").iterdir()))
        self.assertEqual(len(baks_ident), 1, list((self.root / "pg").iterdir()))
        self.assertIn(str(baks_hba[0]), res.stderr)
        self.assertIn(str(baks_ident[0]), res.stderr)
        self.assertIn("cp -pf", res.stderr)
        self.assertIn("pg_ctl -D /var/lib/postgresql/data reload", res.stderr)
        self.assertEqual(hba_p.read_text(encoding="utf-8"), orig_hba)
        self.assertEqual(ident_p.read_text(encoding="utf-8"), orig_ident)

    def test_rule_query_fails_when_nothing_swapped(self):
        good_hba = (_REPO / "deploy" / "pg" / "pg_hba.conf").read_text(encoding="utf-8")
        good_ident = (_REPO / "deploy" / "pg" / "pg_ident.conf").read_text(encoding="utf-8")
        hba_p, ident_p = self._seed_old_pg_files(good_hba, good_ident, mode=0o600)
        hba_st1 = (os.stat(hba_p).st_ino, os.stat(hba_p).st_mtime_ns)
        ident_st1 = (os.stat(ident_p).st_ino, os.stat(ident_p).st_mtime_ns)
        st = {
            "exists": True,
            "inspect": self._inspect_payload(running=True),
            "pg_ready": True,
            "pid_sequence": ["1"],
            "loaded_hba_text": good_hba,
            "loaded_ident_text": good_ident,
            "hba_query_rc": 1,
        }
        self.docker_state.write_text(json.dumps(st), encoding="utf-8")
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(self.MSG_UNCHANGED, res.stderr)
        self.assertNotIn(self.MSG_REVERTED, res.stderr)
        self.assertEqual((os.stat(hba_p).st_ino, os.stat(hba_p).st_mtime_ns), hba_st1)
        self.assertEqual((os.stat(ident_p).st_ino, os.stat(ident_p).st_mtime_ns), ident_st1)
        after = json.loads(self.docker_state.read_text(encoding="utf-8"))
        self.assertEqual(after.get("reload_count"), 1, after)

    def test_two_installers_at_once_second_exits_immediately(self):
        import fcntl
        self._set_docker_state(inspect=self._inspect_payload(running=True))
        with open(self.lock_file, "w", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(res.stderr.strip(), self.MSG_ALREADY_RUNNING)
        self.assertEqual(self._read_jsonl(self.docker_log), [])
        # After lock release, installer proceeds normally.
        res2 = self._run_install()
        self.assertEqual(res2.returncode, 0, res2.stderr)

    def test_bash_syntax_check_on_install_and_live_script(self):
        for rel in ("deploy/install", "deploy/pg/reconcile.sh", "tests/live_db_login.sh"):
            with self.subTest(script=rel):
                res = subprocess.run(["bash", "-n", str(_REPO / rel)], capture_output=True, text=True, timeout=10)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stderr, "")

    def test_rollback_restores_old_files_and_reloads(self):
        orig_hba = "local all all trust\nhost all all all trust\n"
        orig_ident = "# old ident\n"
        cases = [
            ("reload_fail", {"reload_fail": True}),
            ("hba_error", {"hba_rules": [{"type": "local", "database": ["all"], "user_name": ["studio"], "address": None, "netmask": None, "auth_method": None, "options": None, "error": "invalid auth method"}]}),
            ("hba_extra_rule", {"hba_rules": [*_GOOD_HBA_RULES, {"type": "local", "database": ["all"], "user_name": ["all"], "address": None, "netmask": None, "auth_method": "trust", "options": None, "error": None}]}),
            ("ident_error", {"ident_mappings": [{"map_name": "studio_root", "sys_name": "root", "pg_username": "studio", "error": "syntax error"}]}),
        ]
        for label, extra in cases:
            with self.subTest(label=label):
                self.docker_log.unlink(missing_ok=True)
                hba_p, ident_p = self._seed_old_pg_files(orig_hba, orig_ident, mode=0o640)
                st = {
                    "exists": True,
                    "inspect": self._inspect_payload(running=True),
                    "pg_ready": True,
                    "pid_sequence": ["1"],
                    **extra,
                }
                self.docker_state.write_text(json.dumps(st), encoding="utf-8")
                res = self._run_install()
                self.assertNotEqual(res.returncode, 0, label)
                self.assertEqual(res.stderr.strip(), self.MSG_REVERTED, (label, res.stderr))
                self.assertEqual(hba_p.read_text(encoding="utf-8"), orig_hba, label)
                self.assertEqual(ident_p.read_text(encoding="utf-8"), orig_ident, label)
                self.assertEqual(os.stat(hba_p).st_mode & 0o777, 0o640, label)
                self.assertEqual(os.stat(ident_p).st_mode & 0o777, 0o640, label)
                leftovers = [p.name for p in (self.root / "pg").iterdir() if p.name.startswith((".pg_hba.conf.", ".pg_ident.conf."))]
                self.assertEqual(leftovers, [], label)
                calls = self._read_jsonl(self.docker_log)
                reloads = [c for c in calls if c[:1] == ["exec"] and "pg_ctl" in c and "reload" in c]
                self.assertEqual(len(reloads), 2, (label, calls))

    def test_refuses_when_disallowed_login_is_open(self):
        cases = [
            ("studio_superuser", {"open_roles": ["studio"]}),
            ("postgres", {"open_roles": ["postgres"]}),
            ("nobody_container", {"nobody_psql_rc": 0}),
        ]
        for label, extra in cases:
            with self.subTest(label=label):
                self._seed_old_pg_files()
                st = {
                    "exists": True,
                    "inspect": self._inspect_payload(running=True),
                    "pg_ready": True,
                    "pid_sequence": ["1"],
                    **extra,
                }
                self.docker_state.write_text(json.dumps(st), encoding="utf-8")
                res = self._run_install()
                self.assertNotEqual(res.returncode, 0, label)
                self.assertIn(self.MSG_OPEN, res.stderr, (label, res.stderr))
                self.assertIn(self.MSG_REVERTED, res.stderr, (label, res.stderr))

    def test_refuses_when_postgres_role_missing_under_trust(self):
        self._seed_old_pg_files()
        st = {
            "exists": True,
            "inspect": self._inspect_payload(running=True),
            "pg_ready": True,
            "pid_sequence": ["1"],
            "open_roles": ["postgres"],
            "missing_roles": ["postgres"],
        }
        self.docker_state.write_text(json.dumps(st), encoding="utf-8")
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(self.MSG_OPEN, res.stderr)
        self.assertIn(self.MSG_REVERTED, res.stderr)

    def test_refuses_when_root_studio_superuser_login_is_open(self):
        self._seed_old_pg_files()
        st = {
            "exists": True,
            "inspect": self._inspect_payload(running=True),
            "pg_ready": True,
            "pid_sequence": ["1"],
            "open_roles": ["studio"],
        }
        self.docker_state.write_text(json.dumps(st), encoding="utf-8")
        res = self._run_install()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(self.MSG_OPEN, res.stderr)
        self.assertIn(self.MSG_REVERTED, res.stderr)

    def test_fails_when_allowed_host_login_fails(self):
        orig_hba = "local all all trust\nhost all all all trust\n"
        orig_ident = "# old ident\n"
        for role in ("studio_app", "studio_app_host"):
            with self.subTest(role=role):
                self.docker_log.unlink(missing_ok=True)
                hba_p, ident_p = self._seed_old_pg_files(orig_hba, orig_ident, mode=0o640)
                st = {
                    "exists": True,
                    "inspect": self._inspect_payload(running=True),
                    "pg_ready": True,
                    "pid_sequence": ["1"],
                    "loaded_hba_text": orig_hba,
                    "loaded_ident_text": orig_ident,
                    "fail_allowed_roles": [role],
                }
                self.docker_state.write_text(json.dumps(st), encoding="utf-8")
                res = self._run_install()
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(res.stdout, "")
                self.assertIn(self.MSG_ROOT_LOGIN_FAILED, res.stderr)
                self.assertIn(self.MSG_REVERTED, res.stderr)
                self.assertEqual(hba_p.read_text(encoding="utf-8"), orig_hba)
                self.assertEqual(ident_p.read_text(encoding="utf-8"), orig_ident)
                self.assertEqual(os.stat(hba_p).st_mode & 0o777, 0o640)
                self.assertEqual(os.stat(ident_p).st_mode & 0o777, 0o640)
                after = json.loads(self.docker_state.read_text(encoding="utf-8"))
                self.assertEqual(after.get("loaded_hba_text"), orig_hba)
                self.assertEqual(after.get("loaded_ident_text"), orig_ident)
                leftovers = [p.name for p in (self.root / "pg").iterdir() if p.name.startswith((".pg_hba.conf.", ".pg_ident.conf."))]
                self.assertEqual(leftovers, [])
                calls = self._read_jsonl(self.docker_log)
                reloads = [c for c in calls if c[:1] == ["exec"] and "pg_ctl" in c and "reload" in c]
                self.assertEqual(len(reloads), 2, calls)

    def test_install_only_uses_the_defined_korean_messages_and_no_password_text(self):
        txt = _DEPLOY_INSTALL.read_text(encoding="utf-8")
        rec_txt = (_REPO / "deploy" / "pg" / "reconcile.sh").read_text(encoding="utf-8")
        combined = txt + "\n" + rec_txt
        for msg in (
            self.MSG_REVERTED,
            self.MSG_REVERT_FAILED,
            self.MSG_UNCHANGED,
            self.MSG_OPEN,
            self.MSG_ALREADY_RUNNING,
            self.MSG_NOBODY_UNPROVEN,
            self.MSG_ROOT_LOGIN_FAILED,
        ):
            self.assertIn(msg, combined)
        step3b = txt.split("# 3b.", 1)[1].split("# 4.", 1)[0]
        self.assertNotIn("PASSWORD", step3b)


if __name__ == "__main__":
    unittest.main()
