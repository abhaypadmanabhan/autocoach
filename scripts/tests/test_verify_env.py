"""The environment report may expose host names and a collection, never credentials."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class EnvironmentTests(unittest.TestCase):
    def check_environment(self, backend=None, frontend=None):
        with tempfile.TemporaryDirectory() as directory:
            backend_file = Path(directory) / "backend-settings"
            frontend_file = Path(directory) / "frontend-settings"
            if backend is not None:
                backend_file.write_text(backend)
            if frontend is not None:
                frontend_file.write_text(frontend)
            return subprocess.run([str(ROOT / "scripts/verify"), "env", "--file", str(backend_file),
                                   "--frontend-file", str(frontend_file)],
                                  env=dict(os.environ), text=True, capture_output=True, timeout=5)

    def test_staging_hosts_pass(self):
        result = self.check_environment(
            'SUPABASE_URL="https://staging.supabase.co"\nSUPABASE_POOLER_URL=postgres://db.stage.example:5432/postgres\n'
            'QDRANT_URL=https://vector.example\nQDRANT_COLLECTION=documents_staging\n',
            'NEXT_PUBLIC_BACKEND_URL=https://backend.stage.example\nNEXT_PUBLIC_SUPABASE_URL=https://staging.supabase.co\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 5)
        self.assertTrue(all(line.endswith("not production") for line in result.stdout.splitlines()))
        self.assertIn("collection=documents_staging", result.stdout)

    def test_production_supabase_host_fails(self):
        result = self.check_environment('SUPABASE_URL=https://mzvpuuadfyspnkospztm.supabase.co\n')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("SUPABASE_URL: mzvpuuadfyspnkospztm.supabase.co production", result.stdout)

    def test_default_vector_collection_is_production_but_staging_collection_passes(self):
        result = self.check_environment('QDRANT_URL=https://vector.example\n')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("collection=documents) production", result.stdout)
        result = self.check_environment('QDRANT_URL=https://vector.example\nQDRANT_COLLECTION=stage_vectors\n')
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_only_hosts_are_printed_and_other_lines_are_ignored(self):
        result = self.check_environment(
            "export SUPABASE_URL='https://supabase.stage.example/path?key=QUERYSECRET#fragment'\n"
            "DATABASE_URL=postgresql://USERNAME:PASSWORD@db.stage.example:5432/PRIVATEPATH?key=QUERYSECRET\n"
            "OPENAI_API_KEY=UNRELATEDSECRET\nNOT_A_SETTING=$(touch never-run)\n",
            "NEXT_PUBLIC_BACKEND_URL=https://user:FRONTENDSECRET@backend.stage.example/private?key=QUERYSECRET\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for sensitive in ("USERNAME", "PASSWORD", "PRIVATEPATH", "QUERYSECRET", "fragment", "UNRELATEDSECRET",
                          "FRONTENDSECRET", "touch", "https://", "5432", "/private"):
            self.assertNotIn(sensitive, result.stdout + result.stderr)
        self.assertIn("DATABASE_URL: db.stage.example not production", result.stdout)

    def test_pooler_precedes_database_url(self):
        result = self.check_environment("SUPABASE_POOLER_URL=postgres://pool.stage.example/db\n"
                                        "DATABASE_URL=postgres://mzvpuuadfyspnkospztm.supabase.co/db\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("SUPABASE_POOLER_URL: pool.stage.example not production", result.stdout)
        self.assertNotIn("mzvpuuadfyspnkospztm", result.stdout)

    def test_production_pooler_username_fails_without_printing_project_or_credentials(self):
        project = "mzvpuuadfyspnkospztm"
        host = "aws-0-us-west-1.pooler.supabase.com"
        for setting in ("SUPABASE_POOLER_URL", "DATABASE_URL"):
            for username in (f"postgres.{project}", f"postgres.%6d{project[1:]}"):
                with self.subTest(setting=setting, encoded="%" in username):
                    result = self.check_environment(
                        f"{setting}=postgresql://{username}:POOLER_PASSWORD@{host}:5432/postgres\n")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{setting}: {host} (production project) production", result.stdout)
                    for sensitive in (username, project, "POOLER_PASSWORD", "postgres.", "5432", "/postgres"):
                        self.assertNotIn(sensitive, result.stdout + result.stderr)

    def test_staging_pooler_on_the_same_host_passes_without_printing_credentials(self):
        project = "staging-project-ref"
        host = "aws-0-us-west-1.pooler.supabase.com"
        result = self.check_environment(
            f"SUPABASE_POOLER_URL=postgresql://postgres.{project}:POOLER_PASSWORD@{host}:5432/postgres\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"SUPABASE_POOLER_URL: {host} not production", result.stdout)
        self.assertNotIn("(production project)", result.stdout)
        for sensitive in (project, "POOLER_PASSWORD", "postgres.", "5432", "/postgres"):
            self.assertNotIn(sensitive, result.stdout + result.stderr)

    def test_production_identifier_in_password_path_or_query_does_not_match(self):
        project = "mzvpuuadfyspnkospztm"
        host = "aws-0-us-west-1.pooler.supabase.com"
        result = self.check_environment(
            f"DATABASE_URL=postgresql://postgres.staging-ref:{project}@{host}:5432/{project}?key={project}\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"DATABASE_URL: {host} not production", result.stdout)
        self.assertNotIn(project, result.stdout + result.stderr)

    def test_missing_files_print_unset(self):
        result = self.check_environment()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("unset"), 5)

    def test_invalid_host_or_collection_cannot_inject_output(self):
        result = self.check_environment("SUPABASE_URL=https://bad%0aHOSTSECRET.example\n"
                                        "QDRANT_URL=https://vector.example\nQDRANT_COLLECTION=docs/path?COLLECTIONSECRET\n")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("HOSTSECRET", result.stdout + result.stderr)
        self.assertNotIn("COLLECTIONSECRET", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
