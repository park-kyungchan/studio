#!/usr/bin/env python3
"""Verify workflow test-module partitions match tests/test_*.py (stdlib only).

Also used by tests/test_hosted.py. Exits non-zero if any test module is missing
from all jobs, listed in more than one job, or listed without existing on disk.
"""

from __future__ import annotations

import pathlib
import re
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "rust.yml"
TESTS_DIR = REPO_ROOT / "tests"


def parse_workflow_modules(text: str) -> dict[str, list[str]]:
    """Extract job_id -> MODULES list from .github/workflows/rust.yml."""
    parts: dict[str, list[str]] = {}
    in_jobs = False
    current_job: str | None = None
    for line in text.splitlines():
        if re.match(r"^jobs:\s*(?:#.*)?$", line):
            in_jobs = True
            current_job = None
            continue
        if in_jobs and line and not line[0].isspace():
            in_jobs = False
            current_job = None
            continue
        if not in_jobs:
            continue
        m_job = re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", line)
        if m_job:
            current_job = m_job.group(1)
            continue
        if current_job is None:
            continue
        m_mod = re.match(r"^\s+MODULES:(.*)$", line)
        if m_mod:
            raw_val = m_mod.group(1).strip()
            if raw_val.startswith('"'):
                end_q = raw_val.find('"', 1)
                val = raw_val[1:end_q] if end_q >= 0 else raw_val[1:]
            elif raw_val.startswith("'"):
                end_q = raw_val.find("'", 1)
                val = raw_val[1:end_q] if end_q >= 0 else raw_val[1:]
            else:
                val = raw_val.split("#", 1)[0].strip()
            mods = val.split()
            parts.setdefault(current_job, []).extend(mods)
    return parts


def parse_workflow_job_ids(text: str) -> list[str]:
    """Return all job IDs under top-level `jobs:` in order."""
    jobs: list[str] = []
    in_jobs = False
    for line in text.splitlines():
        if re.match(r"^jobs:\s*(?:#.*)?$", line):
            in_jobs = True
            continue
        if in_jobs and line and not line[0].isspace():
            break
        if not in_jobs:
            continue
        m_job = re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", line)
        if m_job:
            jobs.append(m_job.group(1))
    return jobs


def discover_test_modules(tests_dir: pathlib.Path = TESTS_DIR) -> set[str]:
    mods: set[str] = set()
    for p in sorted(tests_dir.rglob("test*.py")):
        if not p.is_file():
            continue
        rel = p.relative_to(tests_dir)
        if "__pycache__" in rel.parts:
            continue
        mods.add(".".join(("tests", *rel.parts[:-1], rel.stem)))
    return mods


def check_partitions(
    workflow_text: str | None = None,
    tests_dir: pathlib.Path = TESTS_DIR,
) -> list[str]:
    if workflow_text is None:
        workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
    parts = parse_workflow_modules(workflow_text)
    actual = discover_test_modules(tests_dir)
    errors: list[str] = []

    seen: dict[str, list[str]] = {}
    for job, mods in parts.items():
        for mod in mods:
            seen.setdefault(mod, []).append(job)

    for mod in sorted(actual - set(seen)):
        errors.append(f"unassigned test module: {mod}")
    for mod in sorted(set(seen) - actual):
        errors.append(f"unknown test module in workflow: {mod} (jobs: {', '.join(seen[mod])})")
    for mod, jobs in sorted(seen.items()):
        if len(jobs) > 1:
            errors.append(f"duplicate test module: {mod} (jobs: {', '.join(jobs)})")

    for job, mods in sorted(parts.items()):
        if not mods:
            errors.append(f"empty MODULES list for job: {job}")

    if not parts:
        errors.append("no MODULES found in workflow")
    return errors


def main(argv: list[str]) -> int:
    if "--jobs" in argv:
        parts = parse_workflow_modules(WORKFLOW_PATH.read_text(encoding="utf-8"))
        print(" ".join(parts.keys()))
        return 0
    if "--print-all" in argv:
        parts = parse_workflow_modules(WORKFLOW_PATH.read_text(encoding="utf-8"))
        for job, mods in parts.items():
            print(f"{job}: {' '.join(mods)}")
        return 0
    if "--job" in argv:
        idx = argv.index("--job")
        job = argv[idx + 1]
        parts = parse_workflow_modules(WORKFLOW_PATH.read_text(encoding="utf-8"))
        if job not in parts:
            print(f"job not found in workflow: {job}", file=sys.stderr)
            return 1
        if not parts[job]:
            print(f"empty MODULES list for job: {job}", file=sys.stderr)
            return 1
        print(" ".join(parts[job]))
        return 0
    errors = check_partitions()
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    parts = parse_workflow_modules(WORKFLOW_PATH.read_text(encoding="utf-8"))
    total = sum(len(m) for m in parts.values())
    print(f"Test partitions OK ({total} modules across {len(parts)} jobs).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
