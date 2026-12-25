"""Run the shipping smoke command against local HTTP interfaces, never hosted services."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[2]
USER = "00000000-0000-4000-8000-000000000001"
DOCUMENT = "00000000-0000-4000-8000-000000000002"
SESSION = "00000000-0000-4000-8000-000000000003"
QUESTIONS = ["00000000-0000-4000-8000-000000000004", "00000000-0000-4000-8000-000000000005"]
PUBLISHABLE = "recognisable-publishable-key"
SECRET = "recognisable-admin-secret"
TOKEN = "recognisable-access-token"
PASSWORD = "recognisable-password"


class Stack:
    def __init__(self, *, never_ready=False, quiz_status=200, confirmation=False,
                 broken_results=False, redirect=False, signup_failure=False, confirmation_user_root=False):
        self.never_ready = never_ready
        self.quiz_status = quiz_status
        self.confirmation = confirmation
        self.broken_results = broken_results
        self.redirect = redirect
        self.signup_failure = signup_failure
        self.confirmation_user_root = confirmation_user_root
        self.requests = []
        self.answers = {}
        self.deleted = False
        self.user_deleted = False
        self.admin_created = False
        self.password = None
        self.storage_path = None
        self.uploaded = None
        self.preparing = True

    def __enter__(self):
        stack = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.handle_request()

            def do_POST(self):
                self.handle_request()

            def do_DELETE(self):
                self.handle_request()

            def handle_request(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw) if raw and self.headers.get_content_type() == "application/json" else raw
                url = urlsplit(self.path)
                stack.requests.append((self.command, url.path, body, dict(self.headers), url.query))
                status, data = stack.respond(self.command, url.path, body, parse_qs(url.query))
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/must-not-follow")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if status != 204:
                    self.wfile.write(json.dumps(data).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def question(self, index):
        return {"question_id": QUESTIONS[index], "question_type": "text_mcq", "question_number": index + 1}

    def respond(self, method, path, body, query):
        # Even a hostile error body must not reach the command's output.
        if path == "/auth/v1/signup":
            self.password = body["password"]
        error = {"message": f"{PUBLISHABLE} {SECRET} {TOKEN} {self.password}"}
        if path == "/auth/v1/signup":
            if self.signup_failure:
                return 400, error
            if self.confirmation:
                if self.confirmation_user_root:
                    return 200, {"id": USER}
                return 200, {"user": {"id": USER}, "session": None}
            return 200, {"user": {"id": USER}, "access_token": TOKEN}
        if path == f"/auth/v1/admin/users/{USER}" and method == "DELETE":
            self.user_deleted = True
            return 200, {}
        if path == "/auth/v1/admin/users" and method == "POST":
            assert body["email_confirm"] is True
            if self.confirmation and not self.user_deleted:
                return 422, error  # Sign-up already reserved this email address.
            self.admin_created = True
            self.user_deleted = False
            return 200, {"id": USER}
        if path == "/auth/v1/token":
            assert query == {"grant_type": ["password"]}
            if self.user_deleted:
                return 400, error
            return 200, {"user": {"id": USER}, "access_token": TOKEN}
        if path.startswith("/storage/v1/object/documents/") and method == "POST":
            self.storage_path = path.removeprefix("/storage/v1/object/documents/")
            self.uploaded = body
            return 200, {"Key": self.storage_path}
        if path == "/storage/v1/object/documents" and method == "DELETE":
            return 200, []
        if path == "/documents/register":
            assert body == {"filename": "stage-smoke.pdf", "file_path": self.storage_path,
                            "file_type": "pdf", "file_size": len(self.uploaded)}
            return 200, {"id": DOCUMENT, "status": "processing"}
        if path == f"/documents/{DOCUMENT}":
            if method == "DELETE":
                self.deleted = True
                return 204, None
            if self.deleted:
                return 404, error
            return 200, {"id": DOCUMENT, "status": "processing" if self.never_ready else "ready"}
        if path == "/quiz/sessions/":
            assert body["num_questions"] == 2
            assert body["document_id"] == DOCUMENT
            if self.redirect:
                return 302, error
            if self.quiz_status != 200:
                return self.quiz_status, error
            return 200, {"session_id": SESSION, "first_question": self.question(0)}
        if path == f"/quiz/sessions/{SESSION}/answer":
            self.answers[query["question_id"][0]] = body["answer"]
            return 200, {"result": {"total_answered": len(self.answers)}, "session_complete": len(self.answers) == 2}
        if path == f"/quiz/sessions/{SESSION}/next":
            if self.preparing:
                self.preparing = False
                return 200, {"status": "preparing"}
            return 200, {"status": "ready", "question": self.question(1)}
        if path == f"/quiz/sessions/{SESSION}":
            return 200, {"status": "completed", "total_questions": 2, "answered_questions": 2,
                         "questions": [] if self.broken_results else [
                             {"question_id": key, "user_answer": value} for key, value in self.answers.items()]}
        return 500, error


class SmokeTests(unittest.TestCase):
    def run_smoke(self, stack, *flags, secret=False, overrides=None, fixed_password=False):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("SMOKE_")}
        environment.update(SMOKE_BACKEND_URL=stack.url, SMOKE_SUPABASE_URL=stack.url,
                           SMOKE_SUPABASE_PUBLISHABLE_KEY=PUBLISHABLE,
                           SMOKE_WAIT_SECONDS="0.15", SMOKE_POLL_SECONDS="0.01")
        if secret:
            environment["SMOKE_SUPABASE_SECRET_KEY"] = SECRET
        environment.update(overrides or {})
        command = [str(ROOT / "scripts/verify"), "stage-smoke", *flags]
        if fixed_password:
            # Test a known password without adding an insecure password setting to the tool.
            script = str(ROOT / "scripts/stage_smoke.py")
            wrapper = ("import runpy, sys; from unittest.mock import patch; "
                       f"sys.path.insert(0, {str(ROOT / 'scripts')!r}); sys.argv = {[script, *flags]!r}; "
                       f"patch('secrets.token_urlsafe', return_value={PASSWORD!r}).start(); "
                       f"runpy.run_path({script!r}, run_name='__main__')")
            command = [sys.executable, "-c", wrapper]
        result = subprocess.run(command,
                                env=environment, text=True, capture_output=True, timeout=5)
        output = result.stdout + result.stderr
        for sensitive in (PUBLISHABLE, SECRET, TOKEN, stack.password):
            if sensitive:
                self.assertNotIn(sensitive, output)
        return result, output

    def test_full_pass_uses_web_storage_and_two_recorded_answers(self):
        with Stack() as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 0, output)
            self.assertTrue(output.rstrip().endswith("stage-smoke: PASS"), output)
            self.assertTrue(stack.deleted)
            self.assertEqual(len(stack.answers), 2)
            self.assertTrue(stack.uploaded.startswith(b"%PDF-"))
            self.assertLess(len(stack.uploaded), 50_000)
            self.assertTrue(stack.storage_path.startswith(USER + "/"))
            upload = next(request for request in stack.requests if isinstance(request[2], bytes) and request[2])
            self.assertEqual(upload[3]["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(upload[3]["Content-Type"], "application/pdf")
            self.assertIn("fetch next question: PASS (", output)

    def test_readiness_timeout_fails_and_deletes_document(self):
        with Stack(never_ready=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("stage-smoke: FAIL at wait for ready: timed out", output)
            self.assertTrue(stack.deleted)

    def test_quota_refusal_fails_and_deletes_document_without_leaking_error(self):
        with Stack(quiz_status=429) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("stage-smoke: FAIL at start quiz: HTTP 429", output)
            self.assertTrue(stack.deleted)

    def test_confirmation_without_admin_key_explains_both_fixes(self):
        with Stack(confirmation=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("disable email confirmation on staging", output)
            self.assertIn("SMOKE_SUPABASE_SECRET_KEY", output)
            self.assertEqual(len(stack.requests), 1)

    def test_confirmation_with_admin_key_creates_confirmed_user(self):
        with Stack(confirmation=True) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 0, output)
            self.assertTrue(stack.admin_created)
            self.assertTrue(stack.user_deleted)

    def test_raw_auth_confirmation_response_replaces_the_unconfirmed_account(self):
        # GoTrue returns the User at the root when no session exists (the SDK wraps it).
        with Stack(confirmation=True, confirmation_user_root=True) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 0, output)
            self.assertTrue(stack.admin_created)
            self.assertTrue(stack.user_deleted)

    def test_recognisable_password_is_never_printed_on_pass_or_failure(self):
        for status in (200, 429):
            with self.subTest(status=status), Stack(quiz_status=status) as stack:
                result, output = self.run_smoke(stack, secret=True, fixed_password=True)
                self.assertEqual(result.returncode, 0 if status == 200 else 1, output)
                self.assertEqual(stack.password, PASSWORD + "aA1!")
                self.assertNotIn(PASSWORD, output)

    def test_production_is_refused_before_any_request(self):
        with Stack() as stack:
            for variable, host in (("SMOKE_BACKEND_URL", "autocoach-production.up.railway.app"),
                                   ("SMOKE_SUPABASE_URL", "mzvpuuadfyspnkospztm.supabase.co")):
                result, output = self.run_smoke(stack, overrides={variable: "https://" + host})
                self.assertEqual(result.returncode, 1, output)
                self.assertIn("production host refused", output)
                self.assertEqual(stack.requests, [])

    def test_production_project_username_is_refused_before_any_request(self):
        project = "mzvpuuadfyspnkospztm"
        password = "POOLER_PASSWORD"
        with Stack() as stack:
            for variable in ("SMOKE_BACKEND_URL", "SMOKE_SUPABASE_URL"):
                for username in (f"postgres.{project}", f"postgres.%6d{project[1:]}"):
                    with self.subTest(variable=variable, encoded="%" in username):
                        url = stack.url.replace("http://", f"http://{username}:{password}@")
                        result, output = self.run_smoke(stack, overrides={variable: url})
                        self.assertEqual(result.returncode, 1, output)
                        self.assertIn("production host refused", output)
                        self.assertEqual(stack.requests, [])
                        for sensitive in (username, project, password):
                            self.assertNotIn(sensitive, output)

    def test_allow_production_always_requires_delete_user_and_admin_key(self):
        with Stack() as stack:
            for flags in (("--allow-production",), ("--allow-production", "--delete-user")):
                result, output = self.run_smoke(stack, *flags)
                self.assertEqual(result.returncode, 1, output)
                self.assertIn("required", output)
                self.assertEqual(stack.requests, [])

    def test_delete_user_confirms_signin_is_refused(self):
        with Stack() as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 0, output)
            self.assertTrue(stack.user_deleted)
            self.assertIn("confirm deleted user: PASS (", output)
            self.assertEqual(stack.requests[-1][1], "/auth/v1/token")

    def test_delete_user_also_runs_on_quiz_failure(self):
        with Stack(quiz_status=429) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 1, output)
            self.assertTrue(stack.deleted)
            self.assertTrue(stack.user_deleted)

    def test_incomplete_results_fail_and_cleanup_still_runs(self):
        with Stack(broken_results=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("stage-smoke: FAIL at read results:", output)
            self.assertTrue(stack.deleted)

    def test_redirect_is_refused_without_forwarding_credentials(self):
        with Stack(redirect=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("HTTP 302", output)
            self.assertFalse(any(request[1] == "/must-not-follow" for request in stack.requests))
            self.assertTrue(stack.deleted)

    def test_auth_failure_does_not_leak_password_or_keys(self):
        with Stack(signup_failure=True) as stack:
            result, output = self.run_smoke(stack, secret=True)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at sign up: HTTP 400", output)


if __name__ == "__main__":
    unittest.main()
