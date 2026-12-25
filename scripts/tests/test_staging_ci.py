"""Check workflow wiring and execute the two guards without contacting staging."""
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import pathlib
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]


class StagingCITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # BaseLoader preserves GitHub's `on` key instead of YAML 1.1's boolean.
        cls.workflow = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)

    def test_jobs_version_frontend_tests_and_two_smoke_runs(self):
        workflow = self.workflow
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(set(workflow["jobs"]), {"backend", "frontend", "migrations", "stage-smoke"})
        self.assertIn("workflow_dispatch", workflow["on"])
        backend = workflow["jobs"]["backend"]["steps"]
        version = next(step["with"]["python-version"] for step in backend if step.get("uses") == "actions/setup-python@v5")
        self.assertEqual("python-" + version, (ROOT / "backend/runtime.txt").read_text().strip())
        self.assertIn("python ../scripts/check_python_runtime.py", [step.get("run") for step in backend])
        self.assertIn("npm test", [step.get("run") for step in workflow["jobs"]["frontend"]["steps"]])
        self.assertIn("scripts/verify db-empty", [step.get("run") for step in workflow["jobs"]["migrations"]["steps"]])
        smoke = workflow["jobs"]["stage-smoke"]
        self.assertEqual(smoke["if"], "github.event_name == 'workflow_dispatch' || (github.event_name == 'push' && github.ref == 'refs/heads/dev')")
        self.assertEqual(smoke["env"], {
            "SMOKE_BACKEND_URL": "${{ vars.STAGING_BACKEND_URL }}",
            "SMOKE_SUPABASE_URL": "${{ vars.STAGING_SUPABASE_URL }}",
            "SMOKE_SUPABASE_PUBLISHABLE_KEY": "${{ vars.STAGING_SUPABASE_PUBLISHABLE_KEY }}"})
        runs = [step for step in smoke["steps"] if step.get("run") == "exec scripts/verify stage-smoke"]
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(step["if"] == "steps.staging.outputs.configured == 'true'" for step in runs))
        existing_actions = {"actions/checkout@v4", "actions/setup-python@v5", "actions/setup-node@v4"}
        self.assertTrue(all(step["uses"] in existing_actions for job in workflow["jobs"].values()
                            for step in job["steps"] if "uses" in step))

    def test_missing_variables_warn_and_skip_without_claiming_pass(self):
        script = next(step["run"] for step in self.workflow["jobs"]["stage-smoke"]["steps"] if step.get("id") == "staging")
        for configured in (False, True):
            with self.subTest(configured=configured), tempfile.TemporaryDirectory() as directory:
                output_file = Path(directory) / "outputs"
                environment = {key: value for key, value in os.environ.items() if not key.startswith("SMOKE_")}
                environment["GITHUB_OUTPUT"] = str(output_file)
                if configured:
                    environment.update(SMOKE_BACKEND_URL="https://stage.example", SMOKE_SUPABASE_URL="https://auth.stage.example",
                                       SMOKE_SUPABASE_PUBLISHABLE_KEY="fixture-key-never-echoed")
                result = subprocess.run(["bash", "-euc", script], env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(output_file.read_text(), f"configured={str(configured).lower()}\n")
                self.assertNotIn("PASS", result.stdout)
                self.assertNotIn("fixture-key-never-echoed", result.stdout + result.stderr)
                if not configured:
                    self.assertIn("::warning::Staging smoke not run", result.stdout)

    def test_python_jobs_use_a_runner_with_a_3119_build(self):
        for name in ("backend", "migrations", "stage-smoke"):
            with self.subTest(job=name):
                self.assertEqual(self.workflow["jobs"][name]["runs-on"], "ubuntu-24.04")

    def test_smoke_steps_exec_for_cancellation_cleanup(self):
        steps = [step for step in self.workflow["jobs"]["stage-smoke"]["steps"]
                 if step.get("name", "").startswith("Stage smoke ")]
        self.assertEqual(len(steps), 2)
        for step in steps:
            self.assertEqual(step["run"], "exec scripts/verify stage-smoke")

    def test_commit_wait_precedes_smokes_and_skip_is_manual_only(self):
        dispatch = self.workflow["on"]["workflow_dispatch"]
        self.assertIsInstance(dispatch, dict)
        inputs = dispatch["inputs"]
        self.assertEqual(inputs["skip_commit_wait"]["type"], "boolean")
        self.assertEqual(inputs["skip_commit_wait"]["default"], "false")
        steps = self.workflow["jobs"]["stage-smoke"]["steps"]
        index = next(index for index, step in enumerate(steps)
                     if step.get("run") == "python scripts/wait_for_staging_commit.py")
        self.assertEqual(steps[index]["if"], "steps.staging.outputs.configured == 'true' && !(github.event_name == 'workflow_dispatch' && inputs.skip_commit_wait)")
        self.assertTrue(all(index < position for position, step in enumerate(steps)
                            if step.get("run") == "exec scripts/verify stage-smoke"))

    def test_runtime_guard_passes_matching_version_and_fails_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime.txt"
            for expected, code in ((platform.python_version(), 0), ("0.0.0", 1)):
                runtime.write_text("python-" + expected)
                result = subprocess.run([sys.executable, str(ROOT / "scripts/check_python_runtime.py"),
                                         "--runtime-file", str(runtime)], text=True, capture_output=True)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn("python-runtime: " + ("PASS" if code == 0 else "FAIL"), result.stdout)



class RequiredCheckNames(unittest.TestCase):
    def test_job_names_the_dev_branch_rule_requires_still_exist(self):
        # GitHub's rule on dev waits for these exact names; renaming a job blocks every merge.
        text = (pathlib.Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text()
        names = {line.split("name:", 1)[1].split("#")[0].strip() for line in text.splitlines()
                 if line.startswith("    name:")}
        for required in ("backend · pytest", "frontend · tsc + eslint"):
            self.assertIn(required, names)

if __name__ == "__main__":
    unittest.main()
