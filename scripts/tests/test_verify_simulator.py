"""Exercise the real verify script with local executable boundaries only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class VerifySimulatorTests(unittest.TestCase):
    def run_verify(self, *, supplied=False, exit_code=0, motion_exit=0, target="ios-upload-ui"):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            commands = {
                "xcodegen": "#!/bin/sh\nexit 0\n",
                "xcodebuild": (
                    '#!/bin/sh\nprintf "%s\\n" "$*" >> "$FIXTURE_BUILDS"\n'
                    'case "$*" in *-only-testing:AutoCoachUploadUITests/UploadFlowUITests/testReducedMotionBarIsMuted*) exit "$FIXTURE_MOTION_EXIT" ;; esac\n'
                    'exit "$FIXTURE_EXIT"\n'
                ),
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
            builds = scratch / "builds"
            environment = dict(os.environ)
            environment.pop("IOS_UPLOAD_SIMULATOR", None)
            environment.pop("IOS_UPLOAD_PROOF_DIR", None)
            environment.update(
                PATH=f"{scratch}:{environment['PATH']}",
                FIXTURE_CALLS=str(calls), FIXTURE_BUILDS=str(builds),
                FIXTURE_EXIT=str(exit_code), FIXTURE_MOTION_EXIT=str(motion_exit),
            )
            if supplied:
                environment["IOS_UPLOAD_SIMULATOR"] = "supplied-device"
            result = subprocess.run(
                [str(root / "scripts/verify"), target],
                env=environment, capture_output=True, text=True, check=False,
            )
            expected = exit_code or motion_exit
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr + calls.read_text() + builds.read_text())
            return calls.read_text().splitlines(), builds.read_text().splitlines()

    def test_created_simulator_is_deleted_on_success(self):
        calls, _ = self.run_verify()
        self.assertTrue(any(call.startswith("simctl create ") for call in calls))
        self.assertEqual(calls[-2:], ["simctl shutdown owned-device", "simctl delete owned-device"])

    def test_created_simulator_is_deleted_on_test_failure(self):
        calls, _ = self.run_verify(exit_code=65)
        self.assertEqual(calls[-2:], ["simctl shutdown owned-device", "simctl delete owned-device"])

    def test_supplied_simulator_is_never_deleted_or_reconfigured(self):
        for exit_code in (0, 65):
            with self.subTest(exit_code=exit_code):
                calls, _ = self.run_verify(supplied=True, exit_code=exit_code)
                self.assertIn("simctl shutdown supplied-device", calls)
                self.assertFalse(any("delete supplied-device" in call for call in calls))
                self.assertFalse(any("spawn supplied-device" in call for call in calls))
                if exit_code == 0:
                    self.assertTrue(any(call.startswith("simctl create ") for call in calls))
                    self.assertEqual(calls[-1], "simctl delete owned-device")

    def test_ui_gate_requires_motion_pixels_after_preference_write_and_fresh_boot(self):
        calls, builds = self.run_verify()
        preference = "simctl spawn owned-device defaults write com.apple.Accessibility ReduceMotionEnabled -bool true"
        self.assertIn(preference, calls)
        index = calls.index(preference)
        self.assertEqual(calls[index + 1:index + 4], [
            "simctl shutdown owned-device", "simctl boot owned-device", "simctl bootstatus owned-device -b",
        ])
        self.assertEqual(len(builds), 2)
        self.assertIn("-skip-testing:AutoCoachUploadUITests/UploadFlowUITests/testReducedMotionBarIsMuted", builds[0])
        self.assertIn("-only-testing:AutoCoachUploadUITests/UploadFlowUITests/testReducedMotionBarIsMuted", builds[1])

    def test_motion_failure_fails_the_gate_and_still_deletes_device(self):
        calls, _ = self.run_verify(motion_exit=65)
        self.assertEqual(calls[-2:], ["simctl shutdown owned-device", "simctl delete owned-device"])

    def test_unit_target_does_not_change_motion_preference(self):
        calls, builds = self.run_verify(target="ios-upload")
        self.assertEqual(len(builds), 1)
        self.assertFalse(any("ReduceMotionEnabled" in call for call in calls))


if __name__ == "__main__":
    unittest.main()
