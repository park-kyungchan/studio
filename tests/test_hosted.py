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
        raise unittest.SkipTest("PyYAML not installed in this Python environment")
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

        if yaml is not None:
            jobs = yaml.safe_load(self.text)["jobs"]
            pg_service_jobs = [name for name, spec in jobs.items() if "services" in spec]
            self.assertEqual(pg_service_jobs, ["intake"])
            for name, spec in jobs.items():
                env = spec.get("env") or {}
                if "MODULES" in env:
                    step_names = [s.get("name", "") for s in spec.get("steps", [])]
                    self.assertIn("Verify tests ran", step_names, f"{name} missing Verify tests ran")
                if name == "store_load":
                    self.assertEqual(str(env.get("STUDIO_LOAD_PRINT_ONLY")), "1")
                else:
                    self.assertNotIn("STUDIO_LOAD_PRINT_ONLY", env)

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

    def test_ci_web_skips_when_web_absent(self) -> None:
        if (REPO_ROOT / "web").exists():
            self.skipTest("web/ exists in this tree")
        proc = subprocess.run([str(REPO_ROOT / "ci" / "web")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("web/", proc.stdout)

    def test_makefile_uses_ci_check_parts(self) -> None:
        mk = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
        for part in ("checks", "intake", "store_a", "store_b", "store_install", "store_first_load", "store_said_done", "store_load"):
            self.assertIn(f"--job {part}", mk)
        self.assertIn("ci/web", mk)
        self.assertNotIn("STUDIO_LOAD_PRINT_ONLY", mk)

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
