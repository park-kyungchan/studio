"""The page of the lists of a day (web/list) is tested by node; this lets the hosted check run those tests with all the others."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ListPageTests(unittest.TestCase):
    def test_node_tests_pass(self):
        done = subprocess.run(
            ["node", "--test", "--test-reporter=tap", "web/test/list.test.mjs"],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^# pass [1-9]")


if __name__ == "__main__":
    unittest.main()
