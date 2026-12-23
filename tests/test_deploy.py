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


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_dep_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

        self.root = self.tmp / "var_lib_studio"
        self.inbox = self.root / "inbox"
        self.files = self.root / "files"
        self.export = self.root / "export"
        self.pg = self.root / "pg"
        self.run_dir = self.root / "run"
        self.opt = self.tmp / "opt_studio"
        self.bin_path = self.tmp / "usr_local_bin_studio"
        self.allow_file = self.root / "rows-may-go-to"
        self.proc_dir = self.tmp / "proc"
        self.stub_bin = self.tmp / "stub_bin"
        self.log_dir = self.tmp / "logs"

        for d in (self.inbox, self.files, self.export, self.pg, self.run_dir, self.opt, self.proc_dir, self.stub_bin, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.bin_path.write_text("#!/usr/bin/env python3\n# placeholder\n", encoding="utf-8")
        os.chmod(self.bin_path, 0o755)

        self.prog_log = self.log_dir / "program.jsonl"
        self.venv_python = sys.executable
        self.program = _write_exec(
            self.opt / "fake_program.py",
            f"""#!/usr/bin/env python3
import json, os, signal, sys, time
log_p = {str(self.prog_log)!r}
entry = {{
    "argv": sys.argv[1:],
    "pid": os.getpid(),
    "DATABASE_URL": os.environ.get("DATABASE_URL"),
    "STUDIO_FILES": os.environ.get("STUDIO_FILES"),
}}
with open(log_p, "a", encoding="utf-8") as f:
    f.write(json.dumps(entry, ensure_ascii=False) + "\\n")
if sys.argv[1:2] == ["serve"]:
    mode = os.environ.get("STUB_SERVE_MODE", "sleep")
    if mode == "die":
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
            "allow_file": str(self.allow_file),
            "proc": str(self.proc_dir),
            "phone_lock": str(self.run_dir / "phone.lock"),
            "phone_pid": str(self.run_dir / "phone.pid"),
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
    f.write(json.dumps({{"argv": args, "pid": os.getpid()}}, ensure_ascii=False) + "\\n")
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
    sys.exit(0 if st.get("exists") else 1)
if args[:1] == ["rm"]:
    if not st.get("persist_after_rm"):
        st["exists"] = False
        json.dump(st, open(state_p, "w", encoding="utf-8"))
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

        self.mod = _load_deploy_studio()
        self.mod.PATHS = dict(self.paths)
        self.orig_path = os.environ.get("PATH", "")

    def _make_proc_chain(self, chain: list[tuple[int, str, str, str]]):
        """chain: list of (pid, comm, status_name, cmdline) from leaf (closest to self) to root."""
        for i, (pid, comm, sname, cmdline) in enumerate(chain):
            ppid = chain[i + 1][0] if i + 1 < len(chain) else 1
            d = self.proc_dir / str(pid)
            d.mkdir(parents=True, exist_ok=True)
            (d / "comm").write_text(comm + "\n", encoding="utf-8")
            (d / "status").write_text(f"Name:\t{sname}\nPPid:\t{ppid}\n", encoding="utf-8")
            (d / "cmdline").write_bytes(cmdline.encode("utf-8"))
        # add pid 1
        d1 = self.proc_dir / "1"
        d1.mkdir(parents=True, exist_ok=True)
        (d1 / "comm").write_text("systemd\n", encoding="utf-8")
        (d1 / "status").write_text("Name:\tsystemd\nPPid:\t0\n", encoding="utf-8")
        (d1 / "cmdline").write_bytes(b"/sbin/init\x00")
        return chain[0][0]

    def _read_jsonl(self, p: Path) -> list:
        if not p.exists():
            return []
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def _call(self, argv: list[str], is_tty: bool = True, ppid: int | None = None, env_extra: dict | None = None, path_prefix: str | None = None):
        buf_out, buf_err = io.StringIO(), io.StringIO()
        buf_out.isatty = lambda: is_tty
        env = dict(os.environ)
        env["PATH"] = f"{self.stub_bin}:{self.orig_path}" if path_prefix is None else path_prefix
        if env_extra:
            env.update(env_extra)
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch("sys.stdout", buf_out), \
             mock.patch("sys.stderr", buf_err), \
             mock.patch("os.getppid", return_value=(ppid if ppid is not None else 9001)):
            if ppid is None and not (self.proc_dir / "9001").exists():
                self._make_proc_chain([(9001, "bash", "bash", "bash\x00")])
            rc = self.mod.main(argv)
        return rc, buf_out.getvalue(), buf_err.getvalue()

    def _assert_one_korean_line(self, text: str):
        lines = [ln for ln in text.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, repr(text))
        self.assertRegex(lines[0], r"[가-힣]", repr(text))

    # --- 2a: agent / non-TTY refusal ---
    def test_2a_non_tty_refuses_all_restricted_commands_without_starting_program(self):
        restricted = ["find", "rows", "look", "header", "export", "serve", "phone"]
        for cmd in restricted:
            self.prog_log.unlink(missing_ok=True)
            rc, out, err = self._call([cmd, "arg1"], is_tty=False)
            self.assertEqual(rc, 3, cmd)
            self.assertEqual(out, "", cmd)
            self._assert_one_korean_line(err)
            self.assertEqual(self._read_jsonl(self.prog_log), [], cmd)
            self.assertEqual(self._read_jsonl(self.ts_log), [], cmd)

    def test_2a_agent_ancestors_refuse_even_on_tty(self):
        cases = [
            ("comm_claude", [(500, "bash", "bash", "bash\x00"), (400, "claude", "claude", "claude\x00")]),
            ("comm_agy", [(500, "bash", "bash", "bash\x00"), (400, "agy", "agy", "/usr/bin/agy\x00")]),
            ("comm_codex", [(500, "bash", "bash", "bash\x00"), (400, "codex", "codex", "codex\x00")]),
            ("status_claude", [(500, "sh", "sh", "sh\x00"), (400, "other", "claude", "/bin/x\x00")]),
            ("node_claude", [(500, "bash", "bash", "bash\x00"), (400, "node", "node", "node\x00/opt/claude-code/cli.js\x00")]),
            ("node_agy", [(500, "bash", "bash", "bash\x00"), (400, "node", "node", "node\x00/opt/agy/index.js\x00")]),
            ("node_codex", [(500, "bash", "bash", "bash\x00"), (400, "node", "node", "node\x00/opt/codex/bin.js\x00")]),
        ]
        for idx, (label, chain) in enumerate(cases):
            # Use unique PIDs per case
            base = 1000 + idx * 10
            remapped = [(base + i, c, s, cl) for i, (_, c, s, cl) in enumerate(chain)]
            leaf = self._make_proc_chain(remapped)
            for cmd in ("find", "look", "phone"):
                self.prog_log.unlink(missing_ok=True)
                rc, out, err = self._call([cmd, "imp1"], is_tty=True, ppid=leaf)
                self.assertEqual(rc, 3, (label, cmd))
                self.assertEqual(out, "", (label, cmd))
                self._assert_one_korean_line(err)
                self.assertEqual(self._read_jsonl(self.prog_log), [], (label, cmd))

        # Plain node without claude/agy/codex is allowed on TTY
        leaf_ok = self._make_proc_chain([(2000, "node", "node", "node\x00/opt/myapp/server.js\x00")])
        rc, _, _ = self._call(["find", "imp1", "needle"], is_tty=True, ppid=leaf_ok)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self._read_jsonl(self.prog_log)), 1)

    def test_2a_allow_file_and_env_vars_cannot_bypass(self):
        leaf = self._make_proc_chain([(3000, "claude", "claude", "claude\x00")])
        # Env vars must NOT switch off 2a
        evil_env = {
            "ROWS_MAY_GO_TO": "anthropic",
            "STUDIO_ALLOW_AGENT": "1",
            "STUDIO_NO_GUARD": "1",
            "STUDIO_ROWS_MAY_GO_TO": str(self.allow_file),
            "DATABASE_URL": "postgres://evil/db",
            "STUDIO_FILES": "/tmp/evil",
        }
        rc, _, err = self._call(["look", "imp1"], is_tty=False, ppid=leaf, env_extra=evil_env)
        self.assertEqual(rc, 3)
        self._assert_one_korean_line(err)
        self.assertEqual(self._read_jsonl(self.prog_log), [])

        # Empty / whitespace allow file must STILL refuse
        self.allow_file.write_text("   \n\t\n", encoding="utf-8")
        rc, _, _ = self._call(["look", "imp1"], is_tty=True, ppid=leaf)
        self.assertEqual(rc, 3)
        self.assertEqual(self._read_jsonl(self.prog_log), [])

        # Non-empty allow file allows and still forces DATABASE_URL & STUDIO_FILES
        self.allow_file.write_text("anthropic\n", encoding="utf-8")
        rc, _, _ = self._call(["look", "imp1"], is_tty=True, ppid=leaf, env_extra=evil_env)
        self.assertEqual(rc, 0)
        logged = self._read_jsonl(self.prog_log)
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0]["STUDIO_FILES"], str(self.files))
        self.assertIn(str(self.run_dir), logged[0]["DATABASE_URL"])

    def test_2a_allowed_commands_stay_allowed_under_refusal_context(self):
        leaf = self._make_proc_chain([(3100, "claude", "claude", "claude\x00")])
        for cmd in ("list", "orphans", "confirm", "abort", "destroy", "init"):
            self.prog_log.unlink(missing_ok=True)
            rc, _, _ = self._call([cmd, "arg1"] if cmd in ("confirm", "abort", "destroy") else [cmd], is_tty=False, ppid=leaf)
            self.assertEqual(rc, 0, cmd)
            self.assertEqual(len(self._read_jsonl(self.prog_log)), 1, cmd)
        # intake also stays allowed
        in_dir = self.tmp / "in_ok"
        in_dir.mkdir()
        (in_dir / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        self.prog_log.unlink(missing_ok=True)
        with mock.patch.object(self.mod.shutil, "disk_usage", return_value=_Usage(100 * 1024**3, 0, 30 * 1024**3)):
            rc, _, _ = self._call(["intake", str(in_dir)], is_tty=False, ppid=leaf)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self._read_jsonl(self.prog_log)), 1)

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
import importlib.machinery, importlib.util, io, sys
loader = importlib.machinery.SourceFileLoader("ds", {str(_DEPLOY_STUDIO)!r})
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
mod.PATHS = {self.paths!r}
mod._is_restricted_context = lambda: (False, "")
raise SystemExit(mod.main(["phone", "imp-1"]))
""", encoding="utf-8")
        env = {**os.environ, "PATH": f"{self.stub_bin}:{self.orig_path}"}
        proc = subprocess.Popen([sys.executable, str(runner)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not self.ts_pid_file.exists():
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

    def test_2d_remove_all_yes_stops_phone_removes_all_and_reports_leftovers(self):
        # Start a dummy "phone" process and record its PID
        dummy = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, lambda *_: exit(0)); time.sleep(30)"])
        (self.run_dir / "phone.pid").write_text(str(dummy.pid), encoding="utf-8")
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
        dummy.wait(timeout=3)
        self.assertEqual(rc, 0, (out, err))
        self.assertFalse(self.root.exists())
        self.assertFalse(self.opt.exists())
        self.assertFalse(self.bin_path.exists())
        self.assertEqual(order, [str(self.root), str(self.opt), str(self.bin_path)])
        docker_calls = self._read_jsonl(self.docker_log)
        self.assertIn(["rm", "-f", "-v", "studio-pg"], docker_calls)

        # Leftover container -> exit 1 and list it
        self.docker_state.write_text(json.dumps({"exists": True, "rm_rc": 1, "persist_after_rm": True}), encoding="utf-8")
        rc2, out2, err2 = self._call(["remove-all", "--yes"], is_tty=True)
        self.assertEqual(rc2, 1)
        self.assertIn("studio-pg", out2)

    # --- passthrough, nice, systemd-run ---
    def test_passthrough_args_exit_code_env_nice_and_systemd_run(self):
        # With systemd-run on PATH (run in subprocess so child inherits captured stdout)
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
        self.assertEqual(logged[0]["DATABASE_URL"], f"postgres://studio@/studio?host={self.run_dir}")
        self.assertEqual(logged[0]["STUDIO_FILES"], str(self.files))
        sr_calls = self._read_jsonl(self.sr_log)
        self.assertEqual(len(sr_calls), 1)
        self.assertIn("--scope", sr_calls[0])
        self.assertIn("MemoryMax=1G", sr_calls[0])
        self.assertIn("nice", sr_calls[0])
        self.assertIn("10", sr_calls[0])

        # Without systemd-run on PATH
        no_sr_bin = self.tmp / "no_sr"
        no_sr_bin.mkdir()
        real_nice = shutil.which("nice")
        self.assertIsNotNone(real_nice)
        os.symlink(real_nice, no_sr_bin / "nice")
        self.sr_log.unlink(missing_ok=True)
        self.prog_log.unlink(missing_ok=True)
        rc2, _, _ = self._call(["list"], is_tty=False, path_prefix=str(no_sr_bin))
        self.assertEqual(rc2, 0)
        self.assertEqual(len(self._read_jsonl(self.prog_log)), 1)
        self.assertEqual(self._read_jsonl(self.sr_log), [])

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


class InstallScriptTests(unittest.TestCase):
    IMAGE = "postgres@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_inst_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

        self.root = self.tmp / "var_lib_studio"
        self.opt = self.tmp / "opt_studio"
        self.bin_path = self.tmp / "studio_bin"
        self.stub_bin = self.tmp / "stub_bin"
        self.log_dir = self.tmp / "logs"
        for d in (self.stub_bin, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.docker_log = self.log_dir / "docker.jsonl"
        self.docker_state = self.log_dir / "docker_state.json"
        self.pid_counter = self.log_dir / "pid_idx.txt"
        self.pip_log = self.log_dir / "pip.jsonl"
        self.nice_log = self.log_dir / "nice.jsonl"

        self.real_git = shutil.which("git")
        self.real_python = sys.executable

        # Rewrite only ROOT, OPT, BIN in a test copy of deploy/install.
        src = _DEPLOY_INSTALL.read_text(encoding="utf-8")
        for old, new in (
            ('ROOT="/var/lib/studio"', f'ROOT="{self.root}"'),
            ('OPT="/opt/studio"', f'OPT="{self.opt}"'),
            ('BIN="/usr/local/bin/studio"', f'BIN="{self.bin_path}"'),
        ):
            self.assertEqual(src.count(old), 1, f"expected single occurrence of {old}")
            src = src.replace(old, new, 1)
        self.install_copy = self.tmp / "install"
        _write_exec(self.install_copy, src)

        # Stub: id
        _write_exec(self.stub_bin / "id", "#!/usr/bin/env bash\necho 0\n")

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

        # Stub: nice and systemd-run (avoids step 6 executing real /opt/studio)
        _write_exec(
            self.stub_bin / "nice",
            f"""#!{self.real_python}
import json, sys
with open({str(self.nice_log)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(0)
""",
        )
        _write_exec(
            self.stub_bin / "systemd-run",
            f"""#!{self.real_python}
import os, sys
args = sys.argv[1:]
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

        # Stub: docker
        _write_exec(
            self.stub_bin / "docker",
            f"""#!{self.real_python}
import json, os, sys
log_p = {str(self.docker_log)!r}
state_p = {str(self.docker_state)!r}
counter_p = {str(self.pid_counter)!r}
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
if args[:1] == ["exec"]:
    cmd = args[2:]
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
    sys.exit(1)
sys.exit(0)
""",
        )

    def _inspect_payload(self, *, image=None, mounts=None, running=True):
        if image is None:
            image = self.IMAGE
        if mounts is None:
            mounts = [
                {"Type": "bind", "Source": str(self.root / "pg"), "Destination": "/var/lib/postgresql/data"},
                {"Type": "bind", "Source": str(self.root / "run"), "Destination": "/var/run/postgresql"},
            ]
        return {
            "Config": {"Image": image},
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
        return subprocess.run(
            ["bash", str(self.install_copy)],
            cwd=str(_REPO),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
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

    def test_install_waits_until_postmaster_pid_is_1(self):
        self._set_docker_state(inspect=self._inspect_payload(running=True), pg_ready=True, pid_sequence=["-51", "1"])
        res = self._run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self._read_jsonl(self.docker_log)
        pid_checks = [c for c in calls if c[:1] == ["exec"] and any("postmaster.pid" in a for a in c)]
        ready_checks = [c for c in calls if c[:1] == ["exec"] and "pg_isready" in c]
        self.assertEqual(len(pid_checks), 2, calls)
        self.assertEqual(len(ready_checks), 2, calls)


if __name__ == "__main__":
    unittest.main()
