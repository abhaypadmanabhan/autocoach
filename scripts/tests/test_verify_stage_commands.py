"""The new dispatch paths preserve the existing verify interface."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class VerifyCommandsTests(unittest.TestCase):
    def test_list_and_usage_include_old_and_new_commands(self):
        result = subprocess.run([str(ROOT / "scripts/verify"), "--list"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = ["upload-storage", "ios-upload", "ios-upload-ui", "stage-smoke", "stage2-gates", "model-privacy", "env", "db-empty"]
        self.assertEqual(result.stdout.splitlines(), expected)
        usage = subprocess.run([str(ROOT / "scripts/verify"), "unknown"], capture_output=True, text=True)
        self.assertEqual(usage.returncode, 2)
        for name in expected:
            self.assertIn(name, usage.stderr)

    def test_db_empty_forwards_to_db_check_and_preserves_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory) / "scripts"
            scripts.mkdir()
            shutil.copy2(ROOT / "scripts/verify", scripts / "verify")
            check = scripts / "db-check"
            check.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\nexit 7\n')
            check.chmod(0o755)
            result = subprocess.run([str(scripts / "verify"), "db-empty"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(result.stdout, "empty\n")


if __name__ == "__main__":
    unittest.main()
