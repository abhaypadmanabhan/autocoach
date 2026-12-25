"""A smoke must wait for the pushed build, using only a local health endpoint here."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

from test_stage_smoke import Stack


ROOT = Path(__file__).resolve().parents[2]
COMMIT = "a" * 40


class CommitWaitTests(unittest.TestCase):
    def wait_for_commit(self, stack):
        environment = dict(os.environ, SMOKE_BACKEND_URL=stack.url, GITHUB_SHA=COMMIT,
                           SMOKE_COMMIT_WAIT_SECONDS="0.15", SMOKE_COMMIT_POLL_SECONDS="0.01")
        return subprocess.run([sys.executable, str(ROOT / "scripts/wait_for_staging_commit.py")],
                              env=environment, capture_output=True, text=True, timeout=5)

    def test_matching_commit_passes(self):
        with Stack(health_commits=[COMMIT]) as stack:
            result = self.wait_for_commit(stack)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("stage-commit: PASS", result.stdout)

    def test_older_then_matching_commit_waits(self):
        with Stack(health_commits=["b" * 40, COMMIT]) as stack:
            result = self.wait_for_commit(stack)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(stack.requests), 2)

    def test_never_matching_commit_fails_with_clear_line(self):
        with Stack(health_commits=["b" * 40]) as stack:
            result = self.wait_for_commit(stack)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("stage-commit: FAIL: timed out", result.stdout)
            self.assertIn("GITHUB_SHA", result.stdout)

    def test_missing_commit_field_fails_with_clear_line(self):
        with Stack() as stack:
            result = self.wait_for_commit(stack)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("stage-commit: FAIL: timed out", result.stdout)

    def test_cut_off_reply_and_bad_status_are_retried(self):
        with Stack(health_commits=[COMMIT], health_faults=["truncated", "bad-status"]) as stack:
            result = self.wait_for_commit(stack)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("stage-commit: PASS", result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(len(stack.requests), 3)
            self.assertEqual(stack.health_faults, [])


if __name__ == "__main__":
    unittest.main()
