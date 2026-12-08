"""Exercise the real verify script with local executable boundaries only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class VerifySimulatorTests(unittest.TestCase):
    def run_verify(self, *, supplied=False, exit_code=0):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            commands = {
                "xcodegen": "#!/bin/sh\nexit 0\n",
                "xcodebuild": "#!/bin/sh\nexit \"$FIXTURE_EXIT\"\n",
                "xcrun": (
                    '#!/bin/sh\nprintf "%s\\n" "$*" >> "$FIXTURE_CALLS"\n'
                    '[ "$1 $2" != "simctl create" ] || echo owned-device\n'
                ),
            }
            for name, source in commands.items():
                path = scratch / name
                path.write_text(source)
                path.chmod(0o755)
            calls = scratch / "calls"
            environment = dict(os.environ)
            environment.pop("IOS_UPLOAD_SIMULATOR", None)
            environment.pop("IOS_UPLOAD_PROOF_DIR", None)
            environment.update(
                PATH=f"{scratch}:{environment['PATH']}",
                FIXTURE_CALLS=str(calls), FIXTURE_EXIT=str(exit_code),
            )
            if supplied:
                environment["IOS_UPLOAD_SIMULATOR"] = "supplied-device"
            result = subprocess.run(
                [str(root / "scripts/verify"), "ios-upload-ui"],
                env=environment, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
            return calls.read_text().splitlines()

    def test_created_simulator_is_deleted_on_success(self):
        calls = self.run_verify()
        self.assertTrue(any(call.startswith("simctl create ") for call in calls))
        self.assertEqual(calls[-2:], ["simctl shutdown owned-device", "simctl delete owned-device"])

    def test_created_simulator_is_deleted_on_test_failure(self):
        calls = self.run_verify(exit_code=65)
        self.assertEqual(calls[-2:], ["simctl shutdown owned-device", "simctl delete owned-device"])

    def test_supplied_simulator_is_never_deleted(self):
        for exit_code in (0, 65):
            with self.subTest(exit_code=exit_code):
                self.assertEqual(self.run_verify(supplied=True, exit_code=exit_code),
                                 ["simctl shutdown supplied-device"])


if __name__ == "__main__":
    unittest.main()
