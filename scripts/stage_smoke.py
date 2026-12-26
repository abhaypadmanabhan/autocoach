"""Exercise Auth, Storage, ingestion and a two-question quiz through public HTTP APIs."""
import argparse
from contextlib import contextmanager
import json
import math
import os
import re
import secrets
import signal
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4

from verify_hosts import ROOT, hostname, production_identifiers, production_match


class SmokeFailure(Exception):
    """Only fixed, credential-free messages may cross this boundary."""


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward a bearer token, or bypass the production host guard.
        return None


def identifier(value) -> str:
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise SmokeFailure("response has no valid resource id") from None


def positive_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
        if math.isfinite(value) and value > 0:
            return value
    except ValueError:
        pass
    raise SmokeFailure(f"{name} must be a positive finite number")


class Smoke:
    def __init__(self, args):
        self.args = args
        self.step = "configuration"
        self.backend = ""
        self.supabase = ""
        self.publishable = ""
        self.secret = ""
        self.token = ""
        self.user_id = None
        self.document_id = None
        self.storage_path = None
        self.session_id = None
        self.answers = {}
        self.email = ""
        self.password = ""
        self.opener = build_opener(NoRedirects())

    @contextmanager
    def timed(self, name):
        self.step = name
        start = time.monotonic()
        try:
            yield
        except BaseException:
            print(f"{name}: FAIL ({time.monotonic() - start:.2f}s)", flush=True)
            raise
        else:
            print(f"{name}: PASS ({time.monotonic() - start:.2f}s)", flush=True)

    def configure(self):
        for variable, attribute in (("SMOKE_BACKEND_URL", "backend"), ("SMOKE_SUPABASE_URL", "supabase"),
                                    ("SMOKE_SUPABASE_PUBLISHABLE_KEY", "publishable")):
            value = os.environ.get(variable, "").strip()
            if not value:
                raise SmokeFailure(f"{variable} is required")
            setattr(self, attribute, value)
        self.secret = os.environ.get("SMOKE_SUPABASE_SECRET_KEY", "").strip()
        if self.args.allow_production and not self.args.delete_user:
            raise SmokeFailure("--delete-user is required with --allow-production")
        if self.args.allow_production and not self.secret:
            raise SmokeFailure("SMOKE_SUPABASE_SECRET_KEY is required with --delete-user")
        identifiers = production_identifiers()
        for variable, url in (("SMOKE_BACKEND_URL", self.backend), ("SMOKE_SUPABASE_URL", self.supabase)):
            match = production_match(url, identifiers)
            if match == "unreadable":
                raise SmokeFailure("configured URL unreadable; production safety cannot be established")
            if match and not self.args.allow_production:
                raise SmokeFailure("production host refused; --allow-production and --delete-user are required")
            parsed = urlsplit(url)
            host = hostname(url)
            if (not host or parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
                raise SmokeFailure(f"{variable} must be an HTTP origin without credentials, path or query")
        self.backend = self.backend.rstrip("/")
        self.supabase = self.supabase.rstrip("/")
        domain = os.environ.get("SMOKE_EMAIL_DOMAIN", "example.com")
        if not re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}", domain):
            raise SmokeFailure("SMOKE_EMAIL_DOMAIN must be a domain name")
        self.wait_seconds = positive_seconds("SMOKE_WAIT_SECONDS", 180)
        self.poll_seconds = positive_seconds("SMOKE_POLL_SECONDS", 2)
        self.email = f"stage-smoke-{uuid4().hex}@{domain}"
        self.password = secrets.token_urlsafe(32) + "aA1!"

    def request(self, method, base, path, *, body=None, admin=False, raw=None,
                expected=(200,), timeout=180, extra_headers=None, signed_upload=False):
        headers = {"Accept": "application/json"}
        if base == self.supabase:
            headers["apikey"] = self.secret if admin else self.publishable
        if admin or (self.token and not path.startswith("/auth/v1/")):
            headers["Authorization"] = "Bearer " + (self.secret if admin else self.token)
        if raw is not None:
            data = raw
            headers.update({"Content-Type": "application/pdf", "Cache-Control": "max-age=3600", "x-upsert": "false"})
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        else:
            data = None
        if signed_upload:
            headers.pop("Authorization", None)
            headers.pop("apikey", None)
        headers.update(extra_headers or {})
        try:
            with self.opener.open(Request(base + path, data=data, headers=headers, method=method), timeout=timeout) as response:
                status = response.status
                content = response.read()
        except HTTPError as error:
            status = error.code
            error.close()
            # Error bodies may echo credentials. They are deliberately never read or printed.
            if status in expected:
                return status, {}
            raise SmokeFailure(f"HTTP {status}") from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise SmokeFailure("request failed (connection, timeout or invalid configuration)") from None
        if status not in expected:
            raise SmokeFailure(f"HTTP {status}")
        if not content:
            return status, {}
        try:
            return status, json.loads(content)
        except (ValueError, UnicodeError):
            raise SmokeFailure("response was not valid JSON") from None

    def auth(self, method, path, **kwargs):
        return self.request(method, self.supabase, "/auth/v1" + path, **kwargs)[1]

    def credentials(self):
        return {"email": self.email, "password": self.password}

    def signup(self):
        if self.secret:
            # With the admin key the account is made confirmed through the admin interface and
            # sign-up is not called: production Auth refuses a made-up test address (HTTP 400)
            # and rate-limits repeats (HTTP 429). Sign-up itself is exercised without the key.
            result = self.auth("POST", "/admin/users", admin=True,
                               body={**self.credentials(), "email_confirm": True}, expected=(200, 201))
            self.user_id = identifier((result.get("user") or result).get("id"))
            return
        result = self.auth("POST", "/signup", body=self.credentials(), expected=(200, 201))
        user = result.get("user") or result
        if user.get("id"):
            self.user_id = identifier(user["id"])
        session = result.get("session") or result
        if not session.get("access_token"):
            raise SmokeFailure("no sign-up session: disable email confirmation on staging or set SMOKE_SUPABASE_SECRET_KEY")

    def signin(self):
        result = self.auth("POST", "/token?grant_type=password", body=self.credentials())
        user_id = identifier(result.get("user", {}).get("id"))
        if self.user_id and self.user_id != user_id:
            raise SmokeFailure("sign-in returned a different user")
        self.user_id = user_id
        self.token = result.get("access_token")
        if not isinstance(self.token, str) or not self.token:
            raise SmokeFailure("sign-in returned no access token")

    def upload(self):
        self.pdf = (ROOT / "scripts/fixtures/stage-smoke.pdf").read_bytes()
        grant = self.request("POST", self.backend, "/documents/upload-url", body={
            "filename": "stage-smoke.pdf", "file_type": "pdf", "file_size": len(self.pdf), "consent": True})[1]
        self.upload_id = identifier(grant.get("upload_id"))
        self.storage_path = grant["file_path"]
        signed = urlsplit(grant["signed_url"])
        # The grant is a bearer capability: send only its returned headers,
        # never the user's auth token or the service-role key to another host.
        if signed.scheme not in {"https", "http"} or signed.netloc != urlsplit(self.supabase).netloc:
            raise SmokeFailure("signed upload URL is outside the configured storage host")
        self.request("PUT", f"{signed.scheme}://{signed.netloc}", signed.path + "?" + signed.query,
            raw=self.pdf, expected=(200, 201), extra_headers=grant["headers"], signed_upload=True)

    def register(self):
        result = self.request("POST", self.backend, "/documents/register", body={
            "upload_id": self.upload_id, "filename": "stage-smoke.pdf", "file_path": self.storage_path,
            "file_type": "pdf", "file_size": len(self.pdf)}, expected=(200, 201))[1]
        self.document_id = identifier(result.get("id"))

    def poll(self, fetch, ready):
        deadline = time.monotonic() + self.wait_seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SmokeFailure("timed out waiting for the expected state")
            result = fetch(remaining)
            if ready(result):
                return result
            time.sleep(min(self.poll_seconds, max(0, deadline - time.monotonic())))

    def wait_ready(self):
        def ready(result):
            if result.get("status") == "failed":
                raise SmokeFailure("document processing failed")
            return result.get("status") == "ready"

        self.poll(lambda remaining: self.request("GET", self.backend, f"/documents/{self.document_id}",
                                                timeout=remaining)[1], ready)

    def start_quiz(self):
        result = self.request("POST", self.backend, "/quiz/sessions/", body={
            "document_id": self.document_id, "num_questions": 2, "difficulty": "easy",
            "question_types": ["text_mcq", "text_tf"]})[1]
        self.session_id = identifier(result.get("session_id"))
        return result.get("first_question")

    def answer(self, question):
        if not isinstance(question, dict):
            raise SmokeFailure("response has no question")
        question_id = identifier(question.get("question_id"))
        if question_id in self.answers:
            raise SmokeFailure("next question repeated an answered question")
        answer = {"text_mcq": "A", "text_tf": "false", "text_free": "This is a smoke test answer."}.get(question.get("question_type"))
        if answer is None:
            raise SmokeFailure("unsupported question type")
        result = self.request("POST", self.backend,
                              f"/quiz/sessions/{self.session_id}/answer?question_id={question_id}",
                              body={"answer": answer, "input_method": "typed"})[1]
        self.answers[question_id] = answer
        if result.get("eval_status") != "pending" and result.get("result", {}).get("total_answered") != len(self.answers):
            raise SmokeFailure("answer was not recorded in the session count")

    def next_question(self):
        def ready(result):
            status = result.get("status")
            if status in {"failed", "ended"}:
                raise SmokeFailure("quiz failed or ended before two questions")
            if status not in {"ready", "preparing"}:
                raise SmokeFailure("unexpected next-question state")
            return status == "ready"

        return self.poll(lambda remaining: self.request("GET", self.backend,
                         f"/quiz/sessions/{self.session_id}/next?wait_ms=1000", timeout=remaining)[1], ready).get("question")

    def results(self):
        def complete(result):
            questions = result.get("questions") or []
            recorded = {q.get("question_id"): q.get("user_answer") for q in questions}
            if result.get("status") == "completed":
                if (result.get("answered_questions") != 2 or result.get("total_questions") != 2
                        or any(recorded.get(key) != answer for key, answer in self.answers.items())):
                    raise SmokeFailure("completed session does not contain both recorded answers")
                return True
            return False

        self.poll(lambda remaining: self.request("GET", self.backend,
                  f"/quiz/sessions/{self.session_id}", timeout=remaining)[1], complete)

    def cleanup_document(self):
        self.request("DELETE", self.backend, f"/documents/{self.document_id}", expected=(200, 204, 404))
        self.request("GET", self.backend, f"/documents/{self.document_id}", expected=(404,))
        self.document_id = None

    def cleanup_user(self):
        result = self.request("DELETE", self.backend, "/me", body={"confirm": "DELETE"})[1]
        if result.get("status") != "deleted":
            raise SmokeFailure("account removal is still pending")

    def fallback_cleanup_user(self):
        self.auth("DELETE", f"/admin/users/{self.user_id}", admin=True,
                  body={"should_soft_delete": False}, expected=(200, 204))

    def confirm_deleted_user(self):
        # Do not mistake a network error, throttling or server failure for invalid credentials.
        if self.token:
            self.request("GET", self.backend, "/documents/", expected=(401,))
        self.auth("POST", "/token?grant_type=password", body=self.credentials(), expected=(400, 401))

    def run(self):
        failure = None

        def failed(error):
            reason = str(error) if isinstance(error, SmokeFailure) else "interrupted" if isinstance(error, KeyboardInterrupt) else "unexpected response or local error"
            return self.step, reason

        try:
            for name, operation in (("configuration", self.configure), ("sign up", self.signup),
                                    ("sign in", self.signin), ("upload PDF", self.upload),
                                    ("register document", self.register), ("wait for ready", self.wait_ready)):
                with self.timed(name):
                    operation()
            with self.timed("start quiz"):
                question = self.start_quiz()
            with self.timed("answer question 1"):
                self.answer(question)
            with self.timed("fetch next question"):
                question = self.next_question()
            with self.timed("answer question 2"):
                self.answer(question)
            with self.timed("read results"):
                self.results()
        except (Exception, KeyboardInterrupt) as error:
            failure = failed(error)
        finally:
            cleanup = []
            if self.document_id and self.token:
                cleanup.append(("delete document and confirm gone", self.cleanup_document))
            if self.args.delete_user and self.user_id:
                if self.token:
                    cleanup.extend((("delete user", self.cleanup_user), ("confirm deleted user", self.confirm_deleted_user)))
                elif self.secret:
                    cleanup.extend((("delete user", self.fallback_cleanup_user), ("confirm deleted user", self.confirm_deleted_user)))
            for name, operation in cleanup:
                try:
                    with self.timed(name):
                        operation()
                except (Exception, KeyboardInterrupt) as error:
                    if name == "delete user" and self.secret:
                        try:
                            self.fallback_cleanup_user()
                        except Exception:
                            pass
                    cleanup_failure = failed(error)
                    if failure:
                        failure = (failure[0], failure[1] + f"; cleanup failed at {cleanup_failure[0]}: {cleanup_failure[1]}")
                    else:
                        failure = cleanup_failure
        if failure:
            print(f"stage-smoke: FAIL at {failure[0]}: {failure[1]}", flush=True)
            return 1
        print("stage-smoke: PASS", flush=True)
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delete-user", action="store_true", help="delete this run's account and verify sign-in is refused")
    parser.add_argument("--allow-production", action="store_true", help="allow production hosts (requires --delete-user)")
    args = parser.parse_args()

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        return Smoke(args).run()
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
