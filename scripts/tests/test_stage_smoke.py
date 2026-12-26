"""Run the shipping smoke command against local HTTP interfaces, never hosted services."""
import json
import os
from pathlib import Path
import signal
import socket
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
                 broken_results=False, redirect=False, signup_failure=False,
                 free_text_second=False, document_survives_delete=False, signin_after_delete=False,
                 health_commits=None, health_faults=None, address_refused=False, signin_failure=False):
        self.address_refused = address_refused
        self.signin_failure = signin_failure
        self.never_ready = never_ready
        self.quiz_status = quiz_status
        self.confirmation = confirmation
        self.broken_results = broken_results
        self.redirect = redirect
        self.signup_failure = signup_failure
        self.free_text_second = free_text_second
        self.document_survives_delete = document_survives_delete
        self.signin_after_delete = signin_after_delete
        self.pending_result_reads = 0
        self.document_read = threading.Event()
        self.health_commits = list(health_commits or [None])
        self.health_faults = list(health_faults or [])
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

            def do_PUT(self):
                self.handle_request()

            def do_DELETE(self):
                self.handle_request()

            def handle_request(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw) if raw and self.headers.get_content_type() == "application/json" else raw
                url = urlsplit(self.path)
                stack.requests.append((self.command, url.path, body, dict(self.headers), url.query))
                if url.path == "/health" and stack.health_faults:
                    fault = stack.health_faults.pop(0)
                    if fault == "truncated":
                        self.send_response(200)
                        self.send_header("Content-Length", "100")
                        self.end_headers()
                        self.wfile.write(b'{"commit":')
                    elif fault == "bad-status":
                        self.wfile.write(b"not an HTTP status\r\n\r\n")
                    else:
                        raise AssertionError("unknown health fault")
                    self.close_connection = True
                    return
                status, data = stack.respond(self.command, url.path, body, parse_qs(url.query))
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/must-not-follow")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if status != 204:
                    try:
                        self.wfile.write(json.dumps(data).encode())
                    except BrokenPipeError:
                        pass  # A signal may interrupt the client's in-flight read.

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
        return {"question_id": QUESTIONS[index], "question_type": "text_free" if index == 1 and self.free_text_second else "text_mcq",
                "question_number": index + 1}

    def respond(self, method, path, body, query):
        # Even a hostile error body must not reach the command's output.
        if path in ("/auth/v1/signup", "/auth/v1/admin/users") and method == "POST":
            self.password = body["password"]
        error = {"message": f"{PUBLISHABLE} {SECRET} {TOKEN} {self.password}"}
        if path == "/health":
            commit = self.health_commits[0]
            if len(self.health_commits) > 1:
                self.health_commits.pop(0)
            return 200, {"commit": commit} if commit is not None else {"status": "ok"}
        if path == "/auth/v1/signup":
            if self.signup_failure or self.address_refused:
                return 400, error  # address_refused: Auth rejects the test address, as production does.
            if self.confirmation:
                return 200, {"user": {"id": USER}, "session": None}
            return 200, {"user": {"id": USER}, "access_token": TOKEN}
        if path == f"/auth/v1/admin/users/{USER}" and method == "DELETE":
            self.user_deleted = True
            return 200, {}
        if path == "/auth/v1/admin/users" and method == "POST":
            assert body["email_confirm"] is True
            if self.signup_failure:
                return 400, error
            if any(request[1] == "/auth/v1/signup" for request in self.requests):
                return 422, error  # Sign-up already reserved this email address.
            self.admin_created = True
            self.user_deleted = False
            return 200, {"id": USER}
        if path == "/auth/v1/token":
            assert query == {"grant_type": ["password"]}
            if self.signin_failure and not self.user_deleted:
                return 401, error
            if self.user_deleted and not self.signin_after_delete:
                return 400, error
            return 200, {"user": {"id": USER}, "access_token": TOKEN}
        if path == "/documents/upload-url" and method == "POST":
            assert body["consent"] is True
            self.storage_path = f"{USER}/{DOCUMENT}/stage-smoke.pdf"
            return 200, {"upload_id": DOCUMENT, "file_path": self.storage_path,
                "signed_url": self.url + "/storage/v1/object/upload/sign/documents/" + self.storage_path + "?token=signed-token",
                "method": "PUT", "headers": {"content-type": "application/pdf", "x-upsert": "false"}}
        if path.startswith("/storage/v1/object/upload/sign/documents/") and method == "PUT":
            assert query == {"token": ["signed-token"]}
            self.uploaded = body
            return 200, {"Key": self.storage_path}
        if path == "/me" and method == "DELETE":
            assert body == {"confirm": "DELETE"}
            self.user_deleted = True
            return 200, {"status": "deleted"}
        if path == "/documents/" and self.user_deleted:
            return 401, error
        if path == "/documents/register":
            assert body == {"upload_id": DOCUMENT, "filename": "stage-smoke.pdf", "file_path": self.storage_path,
                            "file_type": "pdf", "file_size": len(self.uploaded)}
            return 200, {"id": DOCUMENT, "status": "processing"}
        if path == f"/documents/{DOCUMENT}":
            if method == "DELETE":
                self.deleted = True
                return 204, None
            self.document_read.set()
            if self.deleted and not self.document_survives_delete:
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
            if self.free_text_second and len(self.answers) == 2:
                self.pending_result_reads = 1
                return 200, {"eval_status": "pending", "result": {"total_answered": 1}, "session_complete": False}
            return 200, {"result": {"total_answered": len(self.answers)}, "session_complete": len(self.answers) == 2}
        if path == f"/quiz/sessions/{SESSION}/next":
            if self.preparing:
                self.preparing = False
                return 200, {"status": "preparing"}
            return 200, {"status": "ready", "question": self.question(1)}
        if path == f"/quiz/sessions/{SESSION}":
            if self.pending_result_reads:
                self.pending_result_reads -= 1
                return 200, {"status": "active", "answered_questions": 1, "questions": []}
            return 200, {"status": "completed", "total_questions": 2, "answered_questions": 2,
                         "questions": [] if self.broken_results else [
                             {"question_id": key, "user_answer": value} for key, value in self.answers.items()]}
        return 500, error


class SmokeTests(unittest.TestCase):
    def smoke_environment(self, stack, *, secret=False, overrides=None):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("SMOKE_")}
        environment.update(SMOKE_BACKEND_URL=stack.url, SMOKE_SUPABASE_URL=stack.url,
                           SMOKE_SUPABASE_PUBLISHABLE_KEY=PUBLISHABLE,
                           SMOKE_WAIT_SECONDS="0.15", SMOKE_POLL_SECONDS="0.01")
        if secret:
            environment["SMOKE_SUPABASE_SECRET_KEY"] = SECRET
        environment["NO_PROXY"] = environment["no_proxy"] = "127.0.0.1,localhost,::1"
        environment.update(overrides or {})
        return environment

    def run_smoke(self, stack, *flags, secret=False, overrides=None, fixed_password=False, broken_guard=False):
        environment = self.smoke_environment(stack, secret=secret, overrides=overrides)
        script = str(ROOT / "scripts/stage_smoke.py")
        # The audit hook is a second boundary if proxy settings are accidentally removed.
        wrapper = (
            "import runpy, sys; from unittest.mock import patch\n"
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r}); sys.argv = {[script, *flags]!r}\n"
            "def local_only(event, args):\n"
            "    if event == 'socket.getaddrinfo' and args[0] not in ('127.0.0.1', '::1', 'localhost'):\n"
            "        sys.stderr.write('test network boundary: blocked\\n')\n"
            "        raise OSError('test blocked external DNS')\n"
            f"    if event == 'socket.connect' and args[1] != ('127.0.0.1', {stack.server.server_port}):\n"
            "        sys.stderr.write('test network boundary: blocked\\n')\n"
            "        raise OSError('test blocked connection outside fixture')\n"
            "sys.addaudithook(local_only)\n")
        if fixed_password:
            # Test a known password without adding an insecure password setting to the tool.
            wrapper += f"patch('secrets.token_urlsafe', return_value={PASSWORD!r}).start()\n"
        if broken_guard:
            wrapper += "patch('verify_hosts.production_match', return_value=None).start()\n"
        wrapper += f"runpy.run_path({script!r}, run_name='__main__')\n"
        # A bound, non-listening socket is a guaranteed dead proxy for this child's lifetime.
        with socket.socket() as proxy:
            proxy.bind(("127.0.0.1", 0))
            proxy_url = f"http://127.0.0.1:{proxy.getsockname()[1]}"
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                environment[name] = environment[name.lower()] = proxy_url
            environment["NO_PROXY"] = environment["no_proxy"] = "127.0.0.1,localhost,::1"
            result = subprocess.run([sys.executable, "-c", wrapper],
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
            self.assertNotIn("Authorization", upload[3])
            self.assertNotIn("Apikey", upload[3])
            self.assertEqual(upload[0], "PUT")
            self.assertEqual(upload[3]["Content-Type"], "application/pdf")
            self.assertIn("fetch next question: PASS (", output)

    def test_readiness_timeout_fails_and_deletes_document(self):
        with Stack(never_ready=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("stage-smoke: FAIL at wait for ready: timed out", output)
            self.assertTrue(stack.deleted)

    def test_free_text_question_two_waits_for_background_grade(self):
        with Stack(free_text_second=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 0, output)
            self.assertTrue(output.rstrip().endswith("stage-smoke: PASS"), output)
            self.assertEqual(len(stack.answers), 2)
            self.assertEqual(stack.pending_result_reads, 0)
            self.assertGreaterEqual(sum(request[1] == f"/quiz/sessions/{SESSION}" for request in stack.requests), 2)

    def test_sigterm_cleans_document_and_account_in_a_real_child(self):
        with Stack(never_ready=True) as stack:
            environment = self.smoke_environment(stack, secret=True, overrides={"SMOKE_WAIT_SECONDS": "60"})
            process = subprocess.Popen([str(ROOT / "scripts/verify"), "stage-smoke", "--delete-user"],
                                       env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                self.assertTrue(stack.document_read.wait(timeout=5), "child never reached readiness read")
                process.send_signal(signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 1, stdout + stderr)
                self.assertTrue(stack.deleted, stdout + stderr)
                self.assertTrue(stack.user_deleted, stdout + stderr)
                self.assertIn("FAIL at wait for ready: interrupted", stdout)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)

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

    def test_broken_guard_still_cannot_reach_production(self):
        with Stack() as stack:
            result, output = self.run_smoke(stack, broken_guard=True,
                overrides={"SMOKE_SUPABASE_URL": "https://mzvpuuadfyspnkospztm.supabase.co"})
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at sign up: request failed", output)
            self.assertIn("test network boundary: blocked", output)
            self.assertEqual(stack.requests, [])

    def test_database_password_characters_are_refused_without_leaking(self):
        project = "mzvpuuadfyspnkospztm"
        with Stack() as stack:
            for character in "#/?[]@":
                with self.subTest(character=character):
                    url = f"postgresql://postgres.{project}:PasswordStart{character}PasswordEnd@db.example:5432/postgres"
                    result, output = self.run_smoke(stack, overrides={"SMOKE_BACKEND_URL": url})
                    self.assertEqual(result.returncode, 1, output)
                    self.assertIn("production" if character != "@" else "unreadable", output)
                    for sensitive in (project, "postgres.", "PasswordStart", "PasswordEnd"):
                        self.assertNotIn(sensitive, output)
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

    def test_account_delete_uses_own_token_without_an_admin_key(self):
        with Stack() as stack:
            result, output = self.run_smoke(stack, "--delete-user")
            self.assertEqual(result.returncode, 0, output)
            self.assertTrue(stack.user_deleted)
            self.assertTrue(any(request[:2] == ("DELETE", "/me") for request in stack.requests))
            self.assertFalse(any(request[:2] == ("DELETE", f"/auth/v1/admin/users/{USER}") for request in stack.requests))
            self.assertTrue(any(request[:2] == ("GET", "/documents/") for request in stack.requests))

    def test_signin_failure_still_uses_admin_fallback_cleanup(self):
        with Stack(signin_failure=True) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at sign in: HTTP 401", output)
            self.assertTrue(stack.user_deleted)
            self.assertTrue(any(request[:2] == ("DELETE", f"/auth/v1/admin/users/{USER}") for request in stack.requests))

    def test_delete_user_also_runs_on_quiz_failure(self):
        with Stack(quiz_status=429) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 1, output)
            self.assertTrue(stack.deleted)
            self.assertTrue(stack.user_deleted)

    def test_document_delete_is_followed_by_a_confirm_gone_read(self):
        with Stack(document_survives_delete=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at delete document and confirm gone: HTTP 200", output)
            deletion = next(index for index, request in enumerate(stack.requests)
                            if request[:2] == ("DELETE", f"/documents/{DOCUMENT}"))
            self.assertEqual(stack.requests[deletion + 1][:2], ("GET", f"/documents/{DOCUMENT}"))

    def test_successful_signin_after_delete_is_a_failure(self):
        with Stack(signin_after_delete=True) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at confirm deleted user: HTTP 200", output)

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

    def test_refused_test_address_with_admin_key_uses_a_confirmed_admin_account(self):
        # Production Auth answers 400 to a made-up example.com sign-up; the admin interface accepts it.
        with Stack(address_refused=True) as stack:
            result, output = self.run_smoke(stack, "--delete-user", secret=True)
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("stage-smoke: PASS", output)
            self.assertTrue(stack.admin_created)
            self.assertTrue(stack.user_deleted)
            self.assertFalse(any(request[1] == "/auth/v1/signup" for request in stack.requests))

    def test_refused_test_address_without_admin_key_fails_at_sign_up(self):
        with Stack(address_refused=True) as stack:
            result, output = self.run_smoke(stack)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at sign up: HTTP 400", output)
            self.assertFalse(stack.admin_created)

    def test_auth_failure_does_not_leak_password_or_keys(self):
        with Stack(signup_failure=True) as stack:
            result, output = self.run_smoke(stack, secret=True)
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("FAIL at sign up: HTTP 400", output)


if __name__ == "__main__":
    unittest.main()
