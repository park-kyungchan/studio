"""Tests for the hosted CI workflow, part definitions, and helper scripts (H47)."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    yaml = None

from ci import check_parts
from tests import pg as pg_mod

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "rust.yml"


def _load_workflow_yaml() -> dict:
    text = WORKFLOW_PATH.read_text(encoding="utf-8")
    if yaml is None:
        raise AssertionError("PyYAML is required to validate workflow YAML")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise AssertionError("workflow YAML root must be a mapping")
    return data


def _extract_rust_check_script(text: str) -> str:
    """Return the inline Python script in the final `rust` job."""
    if yaml is not None:
        data = yaml.safe_load(text)
        run_block = data["jobs"]["rust"]["steps"][0]["run"]
    else:
        m = re.search(r"  rust:.*?run: \|\n(.*)\Z", text, re.S)
        assert m, "could not find rust job run block"
        run_block = textwrap.dedent(m.group(1))
    m_py = re.search(r"<<'PY'\n(.*?)\nPY", run_block, re.S)
    assert m_py, "could not find embedded Python script in rust job"
    return m_py.group(1)


class HostedWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = WORKFLOW_PATH.read_text(encoding="utf-8")

    def test_yaml_final_job_names_every_part(self) -> None:
        data = _load_workflow_yaml()
        jobs = data["jobs"]
        self.assertIn("rust", jobs)
        rust = jobs["rust"]
        self.assertEqual(rust.get("name"), "rust")
        self.assertEqual(rust.get("if"), "always()")
        parts = sorted(j for j in jobs if j != "rust")
        needs = rust.get("needs")
        self.assertIsInstance(needs, list)
        self.assertEqual(sorted(needs), parts)
        self.assertEqual(len(needs), len(set(needs)), "duplicate entry in rust.needs")

    def test_stdlib_final_job_names_every_part(self) -> None:
        job_ids = check_parts.parse_workflow_job_ids(self.text)
        self.assertIn("rust", job_ids)
        parts = sorted(j for j in job_ids if j != "rust")
        self.assertGreaterEqual(len(parts), 5)
        m = re.search(r"^  rust:\n(.*?)(?=^  \S|\Z)", self.text, re.M | re.S)
        self.assertIsNotNone(m)
        rust_block = m.group(1)
        self.assertIn("name: rust", rust_block)
        self.assertIn("if: always()", rust_block)
        needs_m = re.search(r"    needs:\n((?:      - [A-Za-z0-9_-]+\n)+)", rust_block)
        self.assertIsNotNone(needs_m)
        needs = re.findall(r"      - ([A-Za-z0-9_-]+)", needs_m.group(1))
        self.assertEqual(sorted(needs), parts)

    def test_rust_job_script_rejects_any_non_success(self) -> None:
        script = _extract_rust_check_script(self.text)
        parts = [j for j in check_parts.parse_workflow_job_ids(self.text) if j != "rust"]

        ok_needs = {p: {"result": "success"} for p in parts}
        ok = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "NEEDS_JSON": json.dumps(ok_needs)},
            capture_output=True,
            text=True,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)

        for bad_state in ("failure", "skipped", "cancelled", None):
            needs = {p: {"result": "success"} for p in parts}
            needs[parts[0]] = {"result": bad_state}
            bad = subprocess.run(
                [sys.executable, "-c", script],
                env={**os.environ, "NEEDS_JSON": json.dumps(needs)},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad.returncode, 0, f"expected failure for {bad_state!r}")

        missing = {p: {"result": "success"} for p in parts[1:]}
        bad_missing = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "NEEDS_JSON": json.dumps(missing)},
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad_missing.returncode, 0)

    def test_partitions_cover_every_test_module_once(self) -> None:
        errors = check_parts.check_partitions(self.text, REPO_ROOT / "tests")
        self.assertEqual(errors, [])

    def test_partition_checker_catches_missing_and_duplicate_and_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            (tdir / "test_a.py").write_text("", encoding="utf-8")
            (tdir / "test_b.py").write_text("", encoding="utf-8")

            wf_missing = 'jobs:\n  p1:\n    env:\n      MODULES: "tests.test_a"\n'
            self.assertTrue(any("unassigned test module: tests.test_b" in e for e in check_parts.check_partitions(wf_missing, tdir)))

            wf_dup = (
                'jobs:\n'
                '  p1:\n    env:\n      MODULES: "tests.test_a tests.test_b"\n'
                '  p2:\n    env:\n      MODULES: "tests.test_b"\n'
            )
            self.assertTrue(any("duplicate test module: tests.test_b" in e for e in check_parts.check_partitions(wf_dup, tdir)))

            wf_unknown = 'jobs:\n  p1:\n    env:\n      MODULES: "tests.test_a tests.test_b tests.test_ghost"\n'
            self.assertTrue(any("unknown test module in workflow: tests.test_ghost" in e for e in check_parts.check_partitions(wf_unknown, tdir)))

    def test_h62d_check_parts_subfolders_and_empty_modules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            (tdir / "test_a.py").write_text("", encoding="utf-8")
            sub = tdir / "sub"
            sub.mkdir()
            (sub / "test_nested.py").write_text("", encoding="utf-8")

            wf_miss = 'jobs:\n  p1:\n    env:\n      MODULES: "tests.test_a"\n'
            errs_miss = check_parts.check_partitions(wf_miss, tdir)
            self.assertTrue(any("unassigned test module: tests.sub.test_nested" in e for e in errs_miss), errs_miss)

            wf_ok = 'jobs:\n  p1:\n    env:\n      MODULES: "tests.test_a tests.sub.test_nested"\n'
            self.assertEqual(check_parts.check_partitions(wf_ok, tdir), [])

            for empty_line in ('MODULES: ""', "MODULES: ''", 'MODULES: "   "', "MODULES:"):
                wf_empty = (
                    'jobs:\n'
                    '  p1:\n    env:\n      MODULES: "tests.test_a tests.sub.test_nested"\n'
                    f'  p2:\n    env:\n      {empty_line}\n'
                )
                errs_e = check_parts.check_partitions(wf_empty, tdir)
                self.assertTrue(any("empty MODULES" in e and "p2" in e for e in errs_e), f"{empty_line}: {errs_e}")

        # --job on an empty job must also exit non-zero
        with tempfile.TemporaryDirectory() as td:
            wf_file = pathlib.Path(td) / "wf.yml"
            wf_file.write_text('jobs:\n  p_empty:\n    env:\n      MODULES: ""\n', encoding="utf-8")
            with mock.patch.object(check_parts, "WORKFLOW_PATH", wf_file):
                rc = check_parts.main(["--job", "p_empty"])
            self.assertNotEqual(rc, 0)

    def test_security_and_existing_checks_kept(self) -> None:
        self.assertRegex(self.text, r"(?m)^permissions:\n  contents: read\s*$")
        uses_lines = re.findall(r"uses:\s*([^\s#]+)", self.text)
        self.assertGreater(len(uses_lines), 0)
        for ref in uses_lines:
            self.assertRegex(ref, r"^[^@]+@[0-9a-f]{40}$", f"unpinned action: {ref}")

        checkouts = len(re.findall(r"uses:\s*actions/checkout@", self.text))
        persists = len(re.findall(r"persist-credentials:\s*false", self.text))
        self.assertEqual(checkouts, persists)

        pip_installs = re.findall(r"pip install[^\n]*", self.text)
        self.assertGreater(len(pip_installs), 0)
        for line in pip_installs:
            self.assertIn("--require-hashes", line)

        self.assertIn('"ls-files"', self.text)
        self.assertIn("bash", self.text)
        self.assertIn("ci/check_parts.py", self.text)
        self.assertIn("STUDIO_LOAD_PRINT_ONLY", self.text)
        self.assertIn('SAID_DONE_FAKE_SEQUENCES: "400"', self.text)
        self.assertIn('SAID_DONE_REAL_SEQUENCES: "25"', self.text)
        self.assertIn("GITHUB_SHA", self.text)

        parts_blocks = re.split(r"(?m)^  (?=[A-Za-z0-9_-]+:\s*$)", self.text.split("\njobs:\n", 1)[1])
        job_specs: dict[str, str] = {}
        for blk in parts_blocks:
            m_j = re.match(r"^([A-Za-z0-9_-]+):\s*\n", blk)
            if m_j:
                job_specs[m_j.group(1)] = blk
        pg_service_jobs = [name for name, blk in job_specs.items() if "\n    services:\n" in blk]
        self.assertEqual(pg_service_jobs, ["intake"])
        for name, blk in job_specs.items():
            if "      MODULES:" in blk:
                self.assertIn("name: Verify tests ran", blk, f"{name} missing Verify tests ran")
        self._assert_print_only_only_in_store_load(self.text)

    def _assert_print_only_only_in_store_load(self, text: str) -> None:
        head, jobs_text = text.split("\njobs:\n", 1)
        self.assertNotIn("STUDIO_LOAD_PRINT_ONLY", head)
        parts_blocks = re.split(r"(?m)^  (?=[A-Za-z0-9_-]+:\s*$)", jobs_text)
        for blk in parts_blocks:
            m_j = re.match(r"^([A-Za-z0-9_-]+):\s*\n", blk)
            if not m_j:
                continue
            name = m_j.group(1)
            if name == "store_load":
                self.assertRegex(blk, r'(?m)^\s*STUDIO_LOAD_PRINT_ONLY:\s*(?:"1"|\'1\'|1)\s*$')
            else:
                self.assertNotIn("STUDIO_LOAD_PRINT_ONLY", blk)
        if yaml is not None:
            data = yaml.safe_load(text)
            for name, spec in (data.get("jobs") or {}).items():
                env = spec.get("env") or {}
                found = "STUDIO_LOAD_PRINT_ONLY" in env or any(
                    isinstance(s, dict) and "STUDIO_LOAD_PRINT_ONLY" in (s.get("env") or {})
                    for s in (spec.get("steps") or [])
                )
                if name == "store_load":
                    self.assertTrue(found)
                    self.assertEqual(str(env.get("STUDIO_LOAD_PRINT_ONLY")), "1")
                else:
                    self.assertFalse(found, f"{name} sets STUDIO_LOAD_PRINT_ONLY")

    def test_h50_print_only_check_quoted_and_bare(self) -> None:
        self._assert_print_only_only_in_store_load(self.text)
        # Bare spelling in store_load is accepted
        bare_ok = self.text.replace('STUDIO_LOAD_PRINT_ONLY: "1"', "STUDIO_LOAD_PRINT_ONLY: 1", 1)
        self._assert_print_only_only_in_store_load(bare_ok)
        # Bare or quoted spelling in another job is rejected
        for snippet in ("STUDIO_LOAD_PRINT_ONLY: 1", 'STUDIO_LOAD_PRINT_ONLY: "1"'):
            injected = self.text.replace(
                "    env:\n      MODULES:",
                f"    env:\n      {snippet}\n      MODULES:",
                1,
            )
            self.assertNotEqual(injected, self.text)
            with self.assertRaises(AssertionError):
                self._assert_print_only_only_in_store_load(injected)

    def test_pg_message_names_ci_pg17_and_gitignore_has_archive(self) -> None:
        gi = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("tests/pg17.tar.xz", [line.strip() for line in gi])

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            with mock.patch.object(pg_mod, "PROGRAMS", REPO_ROOT / "tests" / "does-not-exist-pg17.tar.xz"):
                c = pg_mod.Cluster()
                with self.assertRaisesRegex(RuntimeError, r"ci/pg17"):
                    c.start()

    def test_ci_pg17_reads_pinned_image_from_deploy_install(self) -> None:
        pg17_script = (REPO_ROOT / "ci" / "pg17").read_text(encoding="utf-8")
        self.assertIn("deploy/install", pg17_script)
        self.assertNotRegex(pg17_script, r"postgres@sha256:[0-9a-f]{64}")
        proc = subprocess.run(["bash", "-n", str(REPO_ROOT / "ci" / "pg17")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_ci_web_fails_when_web_absent(self) -> None:
        if (REPO_ROOT / "web").exists():
            self.skipTest("web/ exists in this tree")
        proc = subprocess.run([str(REPO_ROOT / "ci" / "web")], capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("web/", proc.stderr)

    def test_makefile_uses_ci_check_parts(self) -> None:
        mk = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
        for part in ("checks", "intake", "store_a", "store_b", "store_install", "store_first_load", "store_said_done", "store_load"):
            self.assertIn(f"--job {part}", mk)
        self.assertNotIn("ci/web", mk)
        self.assertNotIn("STUDIO_LOAD_PRINT_ONLY", mk)

    def test_h49_gate_files_partitions_verify_skipped_pyyaml_and_play(self) -> None:
        # 1. ci/** is in ci/gate-files.json
        gates = json.loads((REPO_ROOT / "ci" / "gate-files.json").read_text(encoding="utf-8"))
        self.assertIn("ci/**", gates["paths"])

        # 2. ci/check_parts.py catches testfoo.py (test*.py, not only test_*.py)
        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            (tdir / "test_a.py").write_text("", encoding="utf-8")
            (tdir / "testfoo.py").write_text("", encoding="utf-8")
            wf = 'jobs:\n  p1:\n    env:\n      MODULES: "tests.test_a"\n'
            self.assertTrue(any("tests.testfoo" in e for e in check_parts.check_partitions(wf, tdir)))

        # 3. Verify tests ran counts without skipped ones
        m_v = re.search(r"name: Verify tests ran\n\s+run: \|\n(.*?)(?=\n  [a-z_]+:|\Z)", self.text, re.S)
        self.assertIsNotNone(m_v)
        v_py = re.search(r"<<'PY'\n(.*?)\nPY", textwrap.dedent(m_v.group(1)), re.S)
        self.assertIsNotNone(v_py)
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "unittest.log"
            log.write_text("Ran 2 tests in 0.01s\n\nOK (skipped=2)\n", encoding="utf-8")
            r_skip = subprocess.run(
                [sys.executable, "-c", v_py.group(1)],
                env={**os.environ, "RUNNER_TEMP": td},
                capture_output=True, text=True,
            )
            self.assertNotEqual(r_skip.returncode, 0, "all-skipped run must fail Verify tests ran")

        # 4. PyYAML missing must fail (not silently skip)
        import importlib
        import tests.test_hosted as th_mod
        try:
            with mock.patch.dict(sys.modules, {"yaml": None}):
                reloaded = importlib.reload(th_mod)
                with self.assertRaises(AssertionError):
                    reloaded._load_workflow_yaml()
        finally:
            importlib.reload(th_mod)

        # 5. studio.contract.play fails when no case is played
        from studio.contract import play as play_mod
        with tempfile.TemporaryDirectory() as td:
            rc = play_mod.main(["--url", "http://127.0.0.1:1", "--cases", td])
            self.assertNotEqual(rc, 0)

    def test_hosted_env_knobs_defaults(self) -> None:
        from tests import test_store_load, test_store_said_done

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAID_DONE_FAKE_SEQUENCES", None)
            os.environ.pop("SAID_DONE_REAL_SEQUENCES", None)
            os.environ.pop("STUDIO_LOAD_PRINT_ONLY", None)
            self.assertEqual(test_store_said_done._env_positive_int("SAID_DONE_FAKE_SEQUENCES", 3000), 3000)
            self.assertEqual(test_store_said_done._env_positive_int("SAID_DONE_REAL_SEQUENCES", 150), 150)
            self.assertFalse(test_store_load._bars_print_only())

        with mock.patch.dict(
            os.environ,
            {
                "SAID_DONE_FAKE_SEQUENCES": "400",
                "SAID_DONE_REAL_SEQUENCES": "25",
                "STUDIO_LOAD_PRINT_ONLY": "1",
            },
            clear=False,
        ):
            self.assertEqual(test_store_said_done._env_positive_int("SAID_DONE_FAKE_SEQUENCES", 3000), 400)
            self.assertEqual(test_store_said_done._env_positive_int("SAID_DONE_REAL_SEQUENCES", 150), 25)
            self.assertTrue(test_store_load._bars_print_only())

        with mock.patch.dict(os.environ, {"SAID_DONE_FAKE_SEQUENCES": "0"}, clear=False):
            with self.assertRaises(ValueError):
                test_store_said_done._env_positive_int("SAID_DONE_FAKE_SEQUENCES", 3000)


if __name__ == "__main__":
    unittest.main()
