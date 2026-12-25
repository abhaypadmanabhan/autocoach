"""The environment report may expose host names and a collection, never credentials."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class EnvironmentTests(unittest.TestCase):
    def check_environment(self, backend=None, frontend=None, *, no_site_packages=False):
        with tempfile.TemporaryDirectory() as directory:
            backend_file = Path(directory) / "backend-settings"
            frontend_file = Path(directory) / "frontend-settings"
            backend_file.write_text(backend or "")
            frontend_file.write_text(frontend or "")
            command = [str(ROOT / "scripts/verify"), "env"]
            if no_site_packages:
                command = [sys.executable, "-S", str(ROOT / "scripts/verify_env.py")]
            return subprocess.run([*command, "--file", str(backend_file),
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

    def test_empty_files_print_unset(self):
        result = self.check_environment()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("unset"), 5)

    def test_missing_default_files_print_unset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "backend").mkdir()
            for name in ("verify_env.py", "verify_hosts.py"):
                shutil.copy2(ROOT / "scripts" / name, root / "scripts" / name)
            shutil.copy2(ROOT / "backend/production_hosts.txt", root / "backend/production_hosts.txt")
            result = subprocess.run([sys.executable, str(root / "scripts/verify_env.py")],
                                    text=True, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count("unset"), 5)

    def test_explicit_missing_file_is_one_line_error(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([str(ROOT / "scripts/verify"), "env", "--file", str(Path(directory) / "missing")],
                                    text=True, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(len((result.stdout + result.stderr).splitlines()), 1)
            self.assertNotIn("unset", result.stdout + result.stderr)

    def test_lowercase_settings_match_backend_loader(self):
        result = self.check_environment("supabase_url=https://mzvpuuadfyspnkospztm.supabase.co\n"
                                        "DATABASE_URL=postgresql://db.stage.example/postgres\n"
                                        "qdrant_url=https://vector.example\nqdrant_collection=stage_vectors\n",
                                        "next_public_backend_url=https://backend.stage.example\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("SUPABASE_URL: mzvpuuadfyspnkospztm.supabase.co production", result.stdout)
        self.assertIn("DATABASE_URL: db.stage.example not production", result.stdout)
        self.assertIn("NEXT_PUBLIC_BACKEND_URL: backend.stage.example not production", result.stdout)

    def test_lowercase_pooler_cannot_hide_capital_database_production(self):
        result = self.check_environment(
            "DATABASE_URL=postgresql://postgres.mzvpuuadfyspnkospztm:fixture-password@pool.example/postgres\n"
            "supabase_pooler_url=postgresql://postgres.stagingref:fixture-password@pool.example/postgres\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("DATABASE_URL: pool.example (production project) production", result.stdout)
        self.assertNotIn("SUPABASE_POOLER_URL:", result.stdout)
        for sensitive in ("mzvpuuadfyspnkospztm", "stagingref", "fixture-password", "postgres."):
            self.assertNotIn(sensitive, result.stdout + result.stderr)

    def test_database_names_require_exact_capitals(self):
        result = self.check_environment(
            "Database_URL=postgresql://db.stage.example/postgres\n"
            "database_url=postgresql://db.stage.example/postgres\n"
            "Supabase_Pooler_URL=postgresql://pool.stage.example/postgres\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DATABASE_URL: unset not production", result.stdout)

    def test_at_followed_by_path_query_or_port_is_unreadable(self):
        for password in ("S3cret@Fragment/x", "S3cret@Fragment?x", "S3cret@Fragment:5/x"):
            for project in ("mzvpuuadfyspnkospztm", "stagingref"):
                with self.subTest(password=password, project=project):
                    result = self.check_environment(
                        f"SUPABASE_POOLER_URL=postgresql://postgres.{project}:{password}@pool.example:5432/postgres\n")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("SUPABASE_POOLER_URL: unreadable production", result.stdout)
                    for sensitive in (project, "postgres.", "S3cret", "Fragment", "fragment", "pool.example"):
                        self.assertNotIn(sensitive, result.stdout + result.stderr)

    def assert_database_password(self, character):
        host = "aws-0-us-west-1.pooler.supabase.com"
        password = f"PasswordStart{character}PasswordEnd"
        for project in ("mzvpuuadfyspnkospztm", "stagingrefabc"):
            settings = f"SUPABASE_POOLER_URL=postgresql://postgres.{project}:{password}@{host}:5432/postgres\n"
            result = self.check_environment(settings)
            expected = ("unreadable production" if character == "@" else
                        f"{host} (production project) production" if project == "mzvpuuadfyspnkospztm" else
                        f"{host} not production")
            self.assertIn(f"SUPABASE_POOLER_URL: {expected}", result.stdout)
            self.assertEqual(result.returncode, int(character == "@" or project == "mzvpuuadfyspnkospztm"))
            for sensitive in (project, "postgres.", "PasswordStart", "PasswordEnd"):
                self.assertNotIn(sensitive, result.stdout + result.stderr)
            without_packages = self.check_environment(settings, no_site_packages=True)
            self.assertEqual((without_packages.returncode, without_packages.stdout, without_packages.stderr),
                             (result.returncode, result.stdout, result.stderr))

    def test_database_password_hash(self):
        self.assert_database_password("#")

    def test_database_password_slash(self):
        self.assert_database_password("/")

    def test_database_password_question_mark(self):
        self.assert_database_password("?")

    def test_database_password_open_bracket(self):
        self.assert_database_password("[")

    def test_database_password_close_bracket(self):
        self.assert_database_password("]")

    def test_database_password_at_sign(self):
        self.assert_database_password("@")

    def test_set_but_unreadable_values_are_unsafe(self):
        for value in ("not a URL", "postgresql://user:pw@[invalid", "postgresql://db.example:badport/postgres"):
            with self.subTest(value=value):
                result = self.check_environment(f"DATABASE_URL={value}\n")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("DATABASE_URL: unreadable production", result.stdout)
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_invalid_host_or_collection_cannot_inject_output(self):
        result = self.check_environment("SUPABASE_URL=https://bad%0aHOSTSECRET.example\n"
                                        "QDRANT_URL=https://vector.example\nQDRANT_COLLECTION=docs/path?COLLECTIONSECRET\n")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("HOSTSECRET", result.stdout + result.stderr)
        self.assertNotIn("COLLECTIONSECRET", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
