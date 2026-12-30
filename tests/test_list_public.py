"""Tests for deploy/list-public and .github/workflows/list-publish.yml."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "list-public"
WEB_LIST = ROOT / "web" / "list"
WORKFLOW = ROOT / ".github" / "workflows" / "list-publish.yml"

EXPECTED_TEN = (
    "sw.js",
    "kept.js",
    "index.html",
    "page.js",
    "list.css",
    "list.js",
    "door.js",
    "list.webmanifest",
    "icon-192.png",
    "icon-512.png",
)


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _write_kept(folder, files_map, version="testversion1"):
    text = (
        "// Written by web/make/list-kept.mjs. Do not edit: run it again.\n"
        "self.KEPT = "
        + json.dumps(
            {"version": version, "files": files_map},
            indent=1,
            separators=(",", ": "),
            ensure_ascii=False,
        )
        + ";\n"
    )
    (folder / "kept.js").write_text(text, encoding="utf-8")


def _read_kept(folder):
    text = (folder / "kept.js").read_text(encoding="utf-8")
    return json.loads(text[text.index("{") : text.rindex("}") + 1])


def _run(src, dst):
    return subprocess.run(
        [str(SCRIPT), str(src), str(dst)],
        capture_output=True,
        text=True,
        timeout=30,
    )


class ListPublicTests(unittest.TestCase):
    def _copy_web_list(self, tmp):
        src = Path(tmp) / "src"
        shutil.copytree(WEB_LIST, src)
        return src

    def test_repo_web_list_publishes_exact_ten(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "public"
            done = _run(WEB_LIST, dst)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(set(os.listdir(dst)), set(EXPECTED_TEN))
            for name in EXPECTED_TEN:
                self.assertEqual((dst / name).read_bytes(), (WEB_LIST / name).read_bytes(), name)
            lines = done.stdout.strip().splitlines()
            expected_version = _read_kept(WEB_LIST)["version"]
            self.assertEqual(lines[-1], f"version {expected_version}")
            printed = {}
            for line in lines[:-1]:
                digest, name = line.split("  ", 1)
                printed[name] = digest
            self.assertEqual(set(printed), set(EXPECTED_TEN))
            for name in EXPECTED_TEN:
                self.assertEqual(printed[name], _sha256((WEB_LIST / name).read_bytes()), name)

    def test_refuses_extra_allowed_looking_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            meta = _read_kept(src)
            meta["files"]["README.md"] = _sha256((src / "README.md").read_bytes())
            _write_kept(src, meta["files"], meta["version"])
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("README.md", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_parent_traversal_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            outside = Path(tmp) / "outside.txt"
            outside.write_bytes(b"secret")
            meta = _read_kept(src)
            meta["files"]["../outside.txt"] = _sha256(b"secret")
            _write_kept(src, meta["files"], meta["version"])
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("../outside.txt", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_one_byte_changed_in_page_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            page = bytearray((src / "page.js").read_bytes())
            page[-1] ^= 1
            (src / "page.js").write_bytes(bytes(page))
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("page.js", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            (src / "door.js").unlink()
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("door.js", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_symlink_list_css(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            real = Path(tmp) / "real.css"
            real.write_bytes((src / "list.css").read_bytes())
            (src / "list.css").unlink()
            os.symlink(real, src / "list.css")
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("list.css", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_weakened_csp(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            html = (src / "index.html").read_text(encoding="utf-8")
            self.assertIn("default-src 'none'; ", html)
            (src / "index.html").write_text(html.replace("default-src 'none'; ", "", 1), encoding="utf-8")
            meta = _read_kept(src)
            meta["files"]["index.html"] = _sha256((src / "index.html").read_bytes())
            _write_kept(src, meta["files"], meta["version"])
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("index.html", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_existing_destination_and_keeps_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "public"
            dst.mkdir()
            marker = dst / "keep.txt"
            marker.write_text("unchanged", encoding="utf-8")
            done = _run(WEB_LIST, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertTrue(dst.is_dir())
            self.assertEqual(os.listdir(dst), ["keep.txt"])
            self.assertEqual(marker.read_text(encoding="utf-8"), "unchanged")

    def test_refuses_name_missing_from_kept_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            meta = _read_kept(src)
            meta["files"].pop("door.js")
            _write_kept(src, meta["files"], meta["version"])
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("door.js", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_code_after_object_in_kept_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            kept = src / "kept.js"
            kept.write_text(kept.read_text(encoding="utf-8") + "self.EXTRA = 1;\n", encoding="utf-8")
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("kept.js", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_policy_in_comment_beside_weaker_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            html = (src / "index.html").read_text(encoding="utf-8")
            m = re.search(r'<meta http-equiv="Content-Security-Policy"[^>]*>', html)
            self.assertIsNotNone(m)
            replaced = (
                f"<!-- {m.group(0)} -->\n"
                '<meta http-equiv="Content-Security-Policy" content="default-src *">'
            )
            (src / "index.html").write_text(html.replace(m.group(0), replaced, 1), encoding="utf-8")
            meta = _read_kept(src)
            meta["files"]["index.html"] = _sha256((src / "index.html").read_bytes())
            _write_kept(src, meta["files"], meta["version"])
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("index.html", done.stderr)
            self.assertFalse(dst.exists())

    def test_refuses_non_utf8_index_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._copy_web_list(tmp)
            dst = Path(tmp) / "public"
            html_bytes = (src / "index.html").read_bytes() + b"\xff"
            (src / "index.html").write_bytes(html_bytes)
            meta = _read_kept(src)
            meta["files"]["index.html"] = _sha256(html_bytes)
            _write_kept(src, meta["files"], meta["version"])
            done = _run(src, dst)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)
            self.assertIn("index.html", done.stderr)
            self.assertFalse(dst.exists())


class ListPublishWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.lines = self.text.splitlines()

    def test_a_wrong_commit_is_refused_with_a_plain_word(self):
        step = WORKFLOW.read_text(encoding="utf-8").split("        run: |\n", 1)[1].split("\n      - uses:", 1)[0]
        script = "\n".join(line[10:] for line in step.splitlines())
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            env = {"PATH": os.environ["PATH"], "HOME": tmp, "RUNNER_TEMP": tmp, "GIT_CONFIG_NOSYSTEM": "1"}

            def git(*args):
                who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
                return subprocess.run(["git", *who, *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()

            repo.mkdir()
            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "before the page")
            old = git("rev-parse", "HEAD")
            shutil.copytree(WEB_LIST, repo / "web" / "list")
            (repo / "deploy").mkdir()
            shutil.copy2(SCRIPT, repo / "deploy" / "list-public")
            git("add", "-A")
            git("commit", "-q", "-m", "the page")
            good = git("rev-parse", "HEAD")
            git("commit", "-q", "--allow-empty", "-m", "later")
            git("checkout", "-q", "-b", "side")
            git("commit", "-q", "--allow-empty", "-m", "not merged")
            side = git("rev-parse", "HEAD")
            git("checkout", "-q", "main")
            for commit, word in (
                (side, "this commit is not on main"),
                (old, "this commit is older than the page"),
                (good[:12], "commit must be 40 lowercase hex characters"),
                (good, None),
            ):
                done = subprocess.run(["bash", "-e", "-c", script], cwd=repo, env={**env, "COMMIT": commit}, capture_output=True, text=True, timeout=30)
                if word:
                    self.assertEqual((done.returncode, done.stderr.strip()), (1, word))
                    self.assertFalse((Path(tmp) / "public").exists())
                else:
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(set(os.listdir(Path(tmp) / "public")), set(EXPECTED_TEN))

    def test_only_workflow_dispatch_trigger(self):
        on_idx = self.lines.index("on:")
        triggers = []
        for line in self.lines[on_idx + 1 :]:
            if line and not line.startswith(" "):
                break
            m = re.match(r"^  ([A-Za-z_][A-Za-z0-9_-]*):", line)
            if m:
                triggers.append(m.group(1))
        self.assertEqual(triggers, ["workflow_dispatch"])

    def test_uses_pinned_to_40_hex(self):
        uses = []
        for line in self.lines:
            m = re.search(r"\buses:\s*(\S+)", line)
            if m:
                uses.append(m.group(1))
        self.assertGreaterEqual(len(uses), 3)
        for ref in uses:
            self.assertRegex(ref, r"^[^@\s]+@[0-9a-f]{40}$", ref)

    def test_no_secrets_and_only_expected_write_permissions(self):
        self.assertNotIn("secrets.", self.text)
        write_lines = [line.strip() for line in self.lines if ": write" in line]
        self.assertEqual(sorted(write_lines), ["id-token: write", "pages: write"])

    def test_both_jobs_guarded_by_main_ref(self):
        jobs_idx = self.lines.index("jobs:")
        job_lines = self.lines[jobs_idx + 1 :]
        guard_count = sum(1 for line in job_lines if "refs/heads/main" in line)
        self.assertEqual(guard_count, 2)

    def test_no_expression_inside_run_blocks(self):
        in_run = False
        run_indent = 0
        for line in self.lines:
            stripped = line.lstrip(" ")
            indent = len(line) - len(stripped)
            if in_run:
                if stripped and indent <= run_indent:
                    in_run = False
                else:
                    self.assertNotIn("${{", line, f"expression in run block: {line}")
                    continue
            if re.match(r"^(?:-\s+)?run:\s*", stripped):
                self.assertNotIn("${{", stripped, f"expression on run line: {line}")
                if stripped.endswith("|") or stripped.endswith(">"):
                    in_run = True
                    run_indent = indent


if __name__ == "__main__":
    unittest.main()
