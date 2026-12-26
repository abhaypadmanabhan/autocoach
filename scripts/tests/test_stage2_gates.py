"""Exercise the shipping gates through loopback HTTP; deny all other sockets."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import unittest
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
PUBLISHABLE = "stage2-recognisable-publishable"
SECRET = "stage2-recognisable-secret"
PASSWORD = "stage2-recognisable-password"
VECTOR_KEY = "stage2-recognisable-vector-secret"


def now():
    return datetime.now(timezone.utc).isoformat()


class Stack:
    def __init__(self, broken=0, hold=0):
        self.broken, self.hold = broken, hold
        self.requests, self.accounts, self.tokens, self.objects = [], {}, {}, {}
        self.auth_events, self.points = [], []
        self.lock = threading.RLock()
        self.paused, self.release = threading.Event(), threading.Event()
        self.tables = {table: [] for table in ("users", "user_daily_usage", "documents", "chunks", "concepts", "user_concept_mastery", "questions",
            "quiz_sessions", "plan_limits", "model_months", "spend_reservations", "spend_draws", "usage_counters", "upload_grants", "upload_consents",
            "shared_rate_windows", "account_deletions", "new_private_table")}
        self.tables["plan_limits"] = [{"plan": p, "key": k, "value": v} for p, k, v in (
            ("free", "quiz", 5), ("free", "stored_bytes", 262144000), ("service", "model_budget_usd_month", 15))]
        self.original_limits = deepcopy(self.tables["plan_limits"])
        self.tables["model_months"] = [{"month": now()[:7] + "-01", "budget": 15, "reserved": 0, "spent": 0}]
        self.schema = {"paths": {"/": {}}, "definitions": {}}
        cols = {"users": ["id", "plan_type"], "questions": ["id", "session_id", "correct_answer", "is_correct", "question_type"],
                "chunks": ["chunk_index", "id", "document_id"], "concepts": ["importance_score", "id", "document_id"], "spend_draws": ["id", "reservation_id"],
                "plan_limits": ["plan", "key", "value"], "model_months": ["month", "budget", "spent", "reserved"],
                "shared_rate_windows": ["key", "started_at"]}
        for table in self.tables:
            properties = {key: {"type": "string", **({"format": "uuid"} if key in {"id", "user_id", "session_id", "document_id", "reservation_id"} else {})}
                          for key in cols.get(table, ["id", "user_id"])}
            for key in properties:
                if key in {"chunk_index", "value", "budget", "spent", "reserved", "importance_score"}:
                    properties[key] = {"type": "integer" if key == "chunk_index" else "number"}
                elif key == "month":
                    properties[key] = {"type": "string", "format": "date"}
            self.schema["paths"]["/" + table] = {method: {} for method in ("get", "post", "patch", "delete")}
            self.schema["definitions"][table] = {"properties": properties, "required": list(properties)}
        for rpc in ("stage2_identity", "stage2_spend_reserve", "future_function"):
            self.schema["paths"]["/rpc/" + rpc] = {"post": {"parameters": [{"in": "body", "schema": {"properties": {"p_user": {"type": "string", "format": "uuid"}}}}]}}
        stack = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                self.handle_request()
            do_POST = do_PATCH = do_PUT = do_DELETE = do_GET
            def handle_request(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw) if "application/json" in self.headers.get("Content-Type", "") and raw else raw
                parsed = urlsplit(self.path)
                try:
                    # Keep the network response outstanding while testing real SIGTERM.
                    if (stack.hold == 3 and parsed.path == "/quiz/sessions/" and self.command == "POST"
                            and stack.limit("service", "model_budget_usd_month") == Decimal(".01")) or (
                        stack.hold == 4 and parsed.path == "/documents/upload-url" and stack.limit("free", "stored_bytes") == 0):
                        stack.paused.set()
                        stack.release.wait(5)
                    with stack.lock:
                        stack.requests.append((self.command, parsed.path, deepcopy(body), dict(self.headers)))
                        status, result, headers = stack.handle(self.command, unquote(parsed.path), parse_qs(parsed.query), body, self.headers)
                    if stack.hold == "create" and self.command == "POST" and parsed.path == "/auth/v1/admin/users":
                        stack.paused.set()
                        stack.release.wait(5)
                    encoded = json.dumps(result).encode() if result is not None else b""
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception:
                    self.send_error(500)
                    raise
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def limit(self, plan, key):
        return Decimal(str(next(row["value"] for row in self.tables["plan_limits"] if row["plan"] == plan and row["key"] == key)))

    def question(self, session, index):
        return next(q for q in self.tables["questions"] if q["session_id"] == session["id"] and q["question_number"] == index)

    def public_question(self, q):
        row = deepcopy(q)
        row["question_id"] = row.pop("id")
        if row["is_correct"] is None and self.broken != 7:
            row["correct_answer"] = row["explanation"] = None
        return row

    def session(self, sid):
        session = next(row for row in self.tables["quiz_sessions"] if row["id"] == sid)
        questions = [self.public_question(q) for q in self.tables["questions"] if q["session_id"] == sid and q["status"] != "pending"]
        return {**session, "session_id": sid, "questions": questions,
                "answered_questions": sum(q["is_correct"] is not None for q in questions)}

    def cleanup_account(self, uid):
        self.accounts[uid]["deleted"] = True
        docs = {row["id"] for row in self.tables["documents"] if row["user_id"] == uid}
        sessions = {row["id"] for row in self.tables["quiz_sessions"] if row["user_id"] == uid}
        for table, rows in self.tables.items():
            if table == "account_deletions":
                continue
            self.tables[table] = [row for row in rows if row.get("user_id") != uid and not (table == "users" and row.get("id") == uid)
                                 and row.get("document_id") not in docs and row.get("session_id") not in sessions]
        self.objects = {key: value for key, value in self.objects.items() if not key[1].startswith(uid + "/")}
        if not any(row["user_id"] == uid for row in self.tables["account_deletions"]):
            self.tables["account_deletions"].append({"user_id": uid, "completed_at": now(), "parts_done": {}, "last_error": None})

    def handle(self, method, path, query, body, headers):
        status, result, returned = self.dispatch(method, path, query, body, headers)
        return status, result, returned

    def dispatch(self, method, path, query, body, headers):
        admin = headers.get("Authorization") == "Bearer " + SECRET
        uid = self.tokens.get(headers.get("Authorization", "").removeprefix("Bearer "))
        denied = (403, {"code": "42501", "message": SECRET + PASSWORD}, {})
        if path == "/auth/v1/admin/users" and method == "POST":
            assert admin
            uid = str(uuid4())
            self.accounts[uid] = {**body, "deleted": False}
            return 200, {"id": uid}, {}
        if path == "/auth/v1/admin/users" and method == "GET":
            assert admin
            users = [{"id": key, "email": row["email"]} for key, row in self.accounts.items() if not row["deleted"]]
            offset = (int(query.get("page", [1])[0]) - 1) * int(query.get("per_page", [100])[0])
            return 200, {"users": users[offset:offset + int(query.get("per_page", [100])[0])]}, {}
        if path == "/auth/v1/token":
            user = next(((key, row) for key, row in self.accounts.items() if row["email"] == body["email"] and row["password"] == body["password"]), None)
            if not user or user[1]["deleted"] or user[1].get("banned"):
                return 400, {"error": "invalid_credentials"}, {}
            token = "stage2-recognisable-token-" + user[0]
            self.tokens[token] = user[0]
            return 200, {"access_token": token, "user": {"id": user[0]}}, {}
        if path == "/auth/v1/logout":
            self.auth_events.append(("signout", uid))
            if self.accounts[uid].get("banned"):
                return 403, {"code": "user_banned"}, {}
            self.accounts[uid]["signed_out"] = True
            return 204, None, {}
        if path.startswith("/auth/v1/admin/users/"):
            assert admin
            target = path.rsplit("/", 1)[1]
            if method == "PUT":
                self.auth_events.append(("ban", target))
                self.accounts[target]["banned"] = True
                return 200, {"id": target}, {}
            self.auth_events.append(("delete", target))
            self.cleanup_account(target)
            return 200, {}, {}
        if path == "/auth/v1/user":
            if self.broken == 6:
                return 200, {"id": uid}, {}
            return 404, {"code": "user_not_found"}, {}
        if path == "/rest/v1/":
            assert admin
            return 200, deepcopy(self.schema), {}
        if path.startswith("/rest/v1/rpc/"):
            return denied
        if path.startswith("/rest/v1/"):
            table = path.rsplit("/", 1)[1]
            props = self.schema["definitions"][table]["properties"]
            for key, values in query.items():
                if key not in props or not values[0].startswith("eq."):
                    continue
                value, prop = values[0][3:], props[key]
                try:
                    if prop.get("format") == "uuid":
                        UUID(value)
                    elif prop.get("format") == "date":
                        datetime.strptime(value, "%Y-%m-%d")
                    elif prop.get("type") in {"integer", "number"}:
                        Decimal(value)
                except (ValueError, ArithmeticError):
                    return 400, {"code": "22P02"}, {}
            if not admin:
                if self.broken == 1 and method == "GET" and table == "new_private_table" and uid:
                    return 200, [{"private": True}], {}
                if uid and table in {"users", "user_daily_usage"} and method == "GET":
                    if self.broken == "own-read-empty":
                        return 200, [], {}
                    return 200, [row for row in self.tables[table] if row.get("id" if table == "users" else "user_id") == uid], {}
                return denied
            def matched(row):
                return all(str(row.get(key)) == values[0][3:] for key, values in query.items() if values[0].startswith("eq."))
            if table == "upload_grants" and method == "GET":
                for grant in self.tables["upload_grants"]:
                    if grant.pop("job_due", False):
                        grant["status"] = "expired"
                        self.objects.pop(("documents", grant["file_path"]), None)
                        self.tables["shared_rate_windows"] = [{"key": "daily:" + now()[:10] + ":uploads", "started_at": now()}]
            rows = [row for row in self.tables[table] if matched(row)]
            if method == "GET":
                return 200, deepcopy(rows[int(query.get("offset", [0])[0]):][:int(query.get("limit", [500])[0])]), {}
            if method == "POST":
                self.tables[table].append(deepcopy(body))
                return 201, None, {}
            if method == "PATCH":
                for row in rows:
                    row.update(body)
                    if table == "plan_limits":
                        row["value"] = float(row["value"])
                if table == "upload_grants" and "expires_at" in body:
                    # A fake daily worker runs after the replay, observed in storage listing.
                    for row in rows:
                        row["needs_job"] = True
                return 204, None, {}
            raise AssertionError((method, path))
        if path.startswith("/storage/v1/object/list/"):
            bucket = path.rsplit("/", 1)[1]
            prefix = body["prefix"].rstrip("/") + "/"
            if not admin and not prefix.startswith(str(uid) + "/"):
                return 200, [], {}
            if admin:
                for grant in self.tables["upload_grants"]:
                    if grant.get("needs_job"):
                        grant["status"] = "expired"
                        self.objects.pop(("documents", grant["file_path"]), None)
                        grant.pop("needs_job", None)
            files = []
            for b, key in self.objects:
                if b != bucket or not key.startswith(prefix):
                    continue
                name = key[len(prefix):].split("/", 1)[0]
                if not any(row["name"] == name for row in files):
                    files.append({"name": name, "id": None if "/" in key[len(prefix):] else str(uuid4()),
                                  "metadata": None if "/" in key[len(prefix):] else {"size": len(self.objects[(b, key)])}})
            return 200, files, {}
        if path.startswith("/storage/v1/object/upload/sign/documents/"):
            assert "Authorization" not in headers and "apikey" not in headers
            key = path.split("/documents/", 1)[1]
            for grant in self.tables["upload_grants"]:
                if grant["file_path"] == key and grant.get("needs_job"):
                    grant["job_due"] = True
            if len(body) > 20971520:
                return 413, {"message": "Choose a file up to 20 MB."}, {}
            if ("documents", key) in self.objects:
                return 409, {"message": "The file already exists."}, {}
            self.objects[("documents", key)] = body
            return 200, {}, {}
        if path.startswith("/storage/v1/object/public/avatars/"):
            return 200, {}, {}
        if path.startswith("/storage/v1/object/"):
            parts = path.split("/", 5)
            bucket, key = parts[4], parts[5] if len(parts) > 5 else ""
            if method == "DELETE" and not key:
                paths = body["prefixes"]
                if admin or all(bucket == "avatars" and p == str(uid) + "/avatar.png" for p in paths):
                    for p in paths:
                        self.objects.pop((bucket, p), None)
                    return 200, [], {}
                return 200, [], {}
            own_avatar = bucket == "avatars" and key == str(uid) + "/avatar.png"
            if method == "POST":
                if headers.get("Content-Type") == "image/svg+xml":
                    return 400, {"message": "Choose PNG, JPEG or WebP."}, {}
                if admin or own_avatar:
                    self.objects[(bucket, key)] = body
                    return 200, {}, {}
                return denied
            if method == "PUT":
                expected_type = "application/pdf" if bucket == "documents" else "image/png"
                if headers.get("Content-Type") != expected_type:
                    return 400, {"message": "This file type is not allowed."}, {}
                if self.broken == "storage-write" and bucket == "documents":
                    self.objects[(bucket, key)] = body
                    return 200, {}, {}
                return denied
            if method == "GET" and bucket == "avatars":
                return 200, {}, {}
            if method == "DELETE" and (admin or own_avatar):
                for key_to_remove in (body.get("prefixes", []) if admin and isinstance(body, dict) else [key]):
                    self.objects.pop((bucket, key_to_remove), None)
                return 200, {}, {}
            return denied
        if path == "/health":
            return 200, {"status": "healthy"}, {}
        if path == "/openapi.json":
            return 200, {"paths": {path: {method: {} for method in methods} for path, methods in (
                ("/documents/{id}", ["get", "delete"]), ("/documents/{id}/concepts", ["get"]),
                ("/documents/{id}/progress", ["get"]), ("/documents/{id}/search", ["post"]),
                ("/quiz/sessions/{id}", ["get"]), ("/quiz/sessions/{id}/current", ["get"]),
                ("/quiz/sessions/{id}/next", ["get"]), ("/quiz/sessions/{id}/answer", ["post", "get"]))}}, {}
        if uid and self.accounts[uid]["deleted"]:
            return 401, {"detail": "Invalid token"}, {}
        if path == "/documents/":
            return 200, {"documents": [row for row in self.tables["documents"] if row["user_id"] == uid]}, {}
        if path == "/documents/upload-url":
            if body["file_size"] > 20971520:
                return 400, {"detail": "Choose a file up to 20 MB."}, {}
            if self.limit("free", "stored_bytes") == 0 and self.broken != 4:
                return 403, {"detail": {"error": "storage_full", "scope": "user", "message": "Your storage is full."}}, {}
            gid = str(uuid4())
            key = f"{uid}/{gid}/{body['filename']}"
            self.tables["upload_grants"].append({"id": gid, "user_id": uid, "status": "pending", "file_path": key})
            return 200, {"upload_id": gid, "file_path": key, "method": "PUT", "headers": {"content-type": "application/pdf", "x-upsert": "false"},
                         "signed_url": self.url + "/storage/v1/object/upload/sign/documents/" + key + "?token=signed-capability"}, {}
        if path == "/documents/register":
            foreign = next(row for row in self.tables["upload_grants"] if row["id"] == body["upload_id"])
            if foreign["user_id"] != uid:
                return 403, {"detail": "Upload is not authorised"}, {}
            grant = next(row for row in self.tables["upload_grants"] if row["id"] == body["upload_id"])
            grant["status"] = "used"
            raw = self.objects[("documents", grant["file_path"])]
            if raw.startswith(b"not a PDF"):
                self.objects.pop(("documents", grant["file_path"]))
                return 400, {"detail": "The file is not a readable PDF."}, {}
            did = str(uuid4())
            failed = body["filename"] == "inflated.pptx" or (body["filename"] == "many-pages.pdf" and self.broken != 5)
            doc = {**body, "id": did, "user_id": uid, "status": "failed" if failed else "ready",
                   "error_message": "This document has too many pages or expanded bytes." if failed else None}
            self.tables["documents"].append(doc)
            self.tables["concepts"].append({"id": str(uuid4()), "document_id": did})
            self.tables["chunks"].append({"id": str(uuid4()), "document_id": did})
            return 200, deepcopy(doc), {}
        if path.startswith("/documents/"):
            did = path.split("/")[2]
            doc = next((row for row in self.tables["documents"] if row["id"] == did), None)
            if not doc or doc["user_id"] != uid:
                return 404, {"detail": "Document not found"}, {}
            return 200, deepcopy(doc), {}
        if path == "/quiz/sessions/":
            doc = next(row for row in self.tables["documents"] if row["id"] == body["document_id"])
            if doc["user_id"] != uid:
                return 404, {"detail": "Document not found"}, {}
            month = self.tables["model_months"][0]
            cap = self.limit("service", "model_budget_usd_month")
            # Model promises are inclusive of money already spent.
            if Decimal(str(month["reserved"])) + Decimal(".1") > cap and self.broken != 3:
                return 503, {"error": "spend_cap_reached"}, {}
            usage = next((row for row in self.tables["user_daily_usage"] if row["user_id"] == uid), None)
            if usage is None:
                usage = {"user_id": uid, "date": now()[:10], "quizzes_used": 0, "extra_quizzes": 0}
                self.tables["user_daily_usage"].append(usage)
            if usage["quizzes_used"] >= (6 if self.broken == 2 else 5):
                return 429, {"detail": {"error": "daily_limit_reached", "type": "quiz", "limit": 5,
                                       "message": "You've reached your daily quiz limit of 5."}}, {}
            usage["quizzes_used"] += 1
            sid = str(uuid4())
            session = {"id": sid, "user_id": uid, "document_id": body["document_id"], "status": "active", "total_questions": body["num_questions"]}
            self.tables["quiz_sessions"].append(session)
            month["reserved"] = float(Decimal(str(month["reserved"])) + Decimal(".1"))
            self.tables["spend_reservations"].append({"id": str(uuid4()), "user_id": uid, "feature": "quiz", "ref": sid, "reserved": ".1"})
            for index in range(1, body["num_questions"] + 1):
                self.tables["questions"].append({"id": str(uuid4()), "session_id": sid, "question_number": index,
                    "question_type": "text_mcq" if index == 1 else "text_tf", "question_text": "Which statement follows from the source?",
                    "is_correct": None, "user_answer": None, "correct_answer": "A", "explanation": "The source states this fact.", "status": "ready" if index == 1 else "pending"})
            return 200, {"session_id": sid, "first_question": self.public_question(self.question(session, 1))}, {}
        if path.startswith("/quiz/sessions/"):
            sid = path.split("/")[3]
            session = next((row for row in self.tables["quiz_sessions"] if row["id"] == sid), None)
            if not session or session["user_id"] != uid:
                if path.endswith("/answer") and method == "POST":
                    return 400, {"detail": "Session not found"}, {}
                if path.endswith("/next") and method == "GET":
                    return 200, {"status": "failed", "error": "session_not_found", "question": None,
                                 "retry_after_ms": None, "reason": None, "summary": None, "message": "Session not found."}, {}
                return 404, {"detail": "Session not found"}, {}
            if path.endswith("/answer"):
                q = next(row for row in self.tables["questions"] if row["id"] == query["question_id"][0])
                if method == "GET" and q["user_answer"] is None:
                    return 409, ({"correct_answer": "private key"} if self.broken == "verdict-key" else {"detail": "Question not answered"}), {}
                q.update(user_answer=body["answer"], is_correct=True, status="answered")
                if q["question_number"] == session["total_questions"]:
                    session["status"] = "completed"
                return 200, {"eval_status": "done"}, {}
            if path.endswith(("/next", "/current")):
                q = next(row for row in self.tables["questions"] if row["session_id"] == sid and row["user_answer"] is None)
                q["status"] = "ready"
                question = self.public_question(q)
                return 200, {"status": "ready", "question": question} if path.endswith("/next") else question, {}
            return 200, self.session(sid), {}
        if path == "/me/export":
            template = json.loads((ROOT / "ios/AutoCoachTests/Fixtures/api-stage2/me-export.response.json").read_text())
            own = next((row for row in self.tables["users"] if row["id"] == uid), {"id": uid})
            exported = {"format": "autocoach-export-v1", "exported_at": now(), "onboarding": None,
                        "user": {key: own.get(key) for key in template["user"]}, "documents": [], "sessions": [], "daily_usage": []}
            for doc in self.tables["documents"]:
                if doc["user_id"] == uid:
                    exported["documents"].append({**{key: doc.get(key) for key in template["documents"][0]}, "concepts": []})
            for row in self.tables["quiz_sessions"]:
                if row["user_id"] == uid:
                    item = {key: row.get(key) for key in template["sessions"][0]}
                    item["questions"] = [{key: q.get(key) for key in template["sessions"][0]["questions"][0]}
                        for q in self.session(row["id"])["questions"]]
                    if self.broken == "export-key":
                        for q in item["questions"]:
                            if q["is_correct"] is None:
                                q["correct_answer"] = "private key"
                    exported["sessions"].append(item)
            return 200, exported, {"content-disposition": 'attachment; filename="autocoach-export-' + now()[:10] + '.json"'}
        if path == "/me" and method == "DELETE":
            if self.broken == "cleanup500":
                return 500, {"detail": "Deletion temporarily failed"}, {}
            phases = ("ban", "signout") if self.broken == "ban-first" else ("signout", "ban")
            for phase in phases:
                if phase == "ban":
                    self.dispatch("PUT", "/auth/v1/admin/users/" + uid, {}, {"ban_duration": "876000h"}, {"Authorization": "Bearer " + SECRET})
                else:
                    status, result, _ = self.dispatch("POST", "/auth/v1/logout", {}, {}, headers)
                    if status != 204:
                        return 200, {"status": "pending"}, {}
            self.cleanup_account(uid)
            return 200, {"status": "deleted"}, {}
        if path.endswith("/points/count"):
            assert headers.get("Api-Key") == VECTOR_KEY
            return 200, {"result": {"count": 0}}, {}
        raise AssertionError((method, path))


class GatesTests(unittest.TestCase):
    def environment(self, stack, **overrides):
        environment = {key: value for key, value in os.environ.items() if not key.startswith(("SMOKE_", "GATES_"))}
        environment.update(SMOKE_BACKEND_URL=stack.url, SMOKE_SUPABASE_URL=stack.url,
            SMOKE_SUPABASE_PUBLISHABLE_KEY=PUBLISHABLE, SMOKE_SUPABASE_SECRET_KEY=SECRET,
            SMOKE_WAIT_SECONDS="3", SMOKE_POLL_SECONDS=".01", GATES_JOB_WAIT_SECONDS="1")
        environment.update(overrides)
        environment["NO_PROXY"] = environment["no_proxy"] = "127.0.0.1,localhost,::1"
        return environment

    def child(self, stack, *flags, **overrides):
        script = str(ROOT / "scripts/stage2_gates.py")
        wrapper = (
            "import runpy, sys; from unittest.mock import patch\n"
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r}); sys.argv = {[script, *flags]!r}\n"
            "def local_only(event, args):\n"
            "    if event == 'socket.getaddrinfo' and args[0] not in ('127.0.0.1', 'localhost', '::1'):\n"
            "        raise OSError('test blocked external DNS')\n"
            f"    if event == 'socket.connect' and args[1] != ('127.0.0.1', {stack.server.server_port}):\n"
            "        raise OSError('test blocked non-fixture socket')\n"
            "sys.addaudithook(local_only)\n"
            f"patch('secrets.token_urlsafe', return_value={PASSWORD!r}).start()\n"
            f"runpy.run_path({script!r}, run_name='__main__')\n")
        return subprocess.Popen([sys.executable, "-c", wrapper], env=self.environment(stack, **overrides),
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run_gate(self, stack, *flags, **overrides):
        process = self.child(stack, *flags, **overrides)
        stdout, stderr = process.communicate(timeout=20)
        output = stdout + stderr
        for secret in (PUBLISHABLE, SECRET, PASSWORD, VECTOR_KEY, "signed-capability", *stack.tokens):
            self.assertNotIn(secret, output)
        self.assertEqual(stack.tables["plan_limits"], stack.original_limits, output)
        self.assertTrue(all(row["deleted"] for row in stack.accounts.values()), output)
        self.assertEqual(stack.objects, {}, output)
        return process.returncode, output

    def assert_gate(self, number, broken=False):
        with Stack(broken=number if broken else 0) as stack:
            code, output = self.run_gate(stack, "--only", str(number), "--job-ran")
            self.assertEqual(code, 1 if broken else 0, output)
            self.assertIn(f"GATE {number} {'FAIL:' if broken else 'PASS'}", output)

    def test_gate1_isolation_passes(self):
        self.assert_gate(1)

    def test_gate1_detects_new_private_table_exposure(self):
        self.assert_gate(1, True)

    def test_gate2_parallel_quota_passes(self):
        self.assert_gate(2)

    def test_gate2_detects_an_extra_start(self):
        self.assert_gate(2, True)

    def test_gate3_backed_budget_passes(self):
        self.assert_gate(3)

    def test_gate3_detects_a_start_when_capped(self):
        self.assert_gate(3, True)

    def test_gate4_storage_and_link_expiry_pass(self):
        self.assert_gate(4)

    def test_gate4_detects_full_storage_accepting_uploads(self):
        self.assert_gate(4, True)

    def test_gate5_hostile_files_pass(self):
        self.assert_gate(5)

    def test_gate5_detects_excess_pages_becoming_ready(self):
        self.assert_gate(5, True)

    def test_gate6_erasure_passes(self):
        self.assert_gate(6)

    def test_gate6_detects_a_surviving_supabase_session(self):
        self.assert_gate(6, True)

    def test_gate7_private_keys_pass(self):
        self.assert_gate(7)

    def test_gate7_detects_ungraded_keys(self):
        self.assert_gate(7, True)

    def test_gate1_cross_folder_write_probe_uses_a_valid_document_type(self):
        with Stack(broken="storage-write") as stack:
            code, output = self.run_gate(stack, "--only", "1")
            self.assertEqual(code, 1, output)
            self.assertIn("PUT request returned HTTP 200", output)

    def test_gate1_detects_a_key_in_the_unfinished_export(self):
        with Stack(broken="export-key") as stack:
            code, output = self.run_gate(stack, "--only", "1")
            self.assertEqual(code, 1, output)
            self.assertIn("ungraded question exposed", output)

    def test_gate1_detects_a_key_in_the_unanswered_verdict_door(self):
        with Stack(broken="verdict-key") as stack:
            code, output = self.run_gate(stack, "--only", "1")
            self.assertEqual(code, 1, output)
            self.assertIn("ungraded question exposed", output)

    def test_default_runs_all_and_selectable_subset_runs_only_requested(self):
        with Stack() as stack:
            code, output = self.run_gate(stack, "--job-ran")
            self.assertEqual(code, 0, output)
            self.assertEqual(output.count(" PASS ("), 7, output)
        with Stack() as stack:
            code, output = self.run_gate(stack, "--only", "1,6")
            self.assertEqual(code, 0, output)
            self.assertNotIn("GATE 2", output)

    def test_production_is_refused_before_any_request_with_no_override(self):
        for name, value in (("SMOKE_BACKEND_URL", "https://autocoach-production.up.railway.app"),
                            ("SMOKE_SUPABASE_URL", "https://mzvpuuadfyspnkospztm.supabase.co"),
                            ("GATES_QDRANT_URL", "https://autocoach-production.up.railway.app")):
            with self.subTest(name=name), Stack() as stack:
                extra = {"GATES_QDRANT_API_KEY": VECTOR_KEY, "GATES_QDRANT_COLLECTION": "documents_staging"} if name.startswith("GATES") else {}
                code, output = self.run_gate(stack, **{name: value, **extra})
                self.assertEqual(code, 1, output)
                self.assertIn("production host refused", output)
                self.assertEqual(stack.requests, [])
        with Stack() as stack:
            code, output = self.run_gate(stack, "--allow-production")
            self.assertEqual(code, 2, output)
            self.assertEqual(stack.requests, [])

    def test_limits_restore_after_sigterm_in_gates3_and4(self):
        for number in (3, 4):
            with self.subTest(gate=number), Stack(hold=number) as stack:
                process = self.child(stack, "--only", str(number))
                try:
                    self.assertTrue(stack.paused.wait(8), "child did not reach a changed-limit request")
                    process.send_signal(signal.SIGTERM)
                    stdout, stderr = process.communicate(timeout=8)
                    self.assertEqual(process.returncode, 1, stdout + stderr)
                    self.assertIn("interrupted", stdout)
                    self.assertEqual(stack.tables["plan_limits"], stack.original_limits)
                    self.assertTrue(all(user["deleted"] for user in stack.accounts.values()))
                finally:
                    stack.release.set()
                    if process.poll() is None:
                        process.kill()
                        process.communicate(timeout=5)

    def test_sighup_restores_limits_and_accounts(self):
        for number in (3, 4):
            with self.subTest(gate=number), Stack(hold=number) as stack:
                process = self.child(stack, "--only", str(number))
                try:
                    self.assertTrue(stack.paused.wait(8))
                    process.send_signal(signal.SIGHUP)
                    stdout, stderr = process.communicate(timeout=8)
                    self.assertEqual(process.returncode, 1, stdout + stderr)
                    self.assertIn("interrupted", stdout)
                    self.assertEqual(stack.tables["plan_limits"], stack.original_limits)
                    self.assertTrue(all(user["deleted"] for user in stack.accounts.values()))
                finally:
                    stack.release.set()
                    if process.poll() is None:
                        process.kill()
                        process.communicate(timeout=5)

    def test_dirty_limit_from_an_interrupted_run_is_refused_before_accounts(self):
        for number, plan, key, dirty, original in ((3, "service", "model_budget_usd_month", .01, 15),
                                                  (4, "free", "stored_bytes", 0, 262144000)):
            with self.subTest(gate=number), Stack() as stack:
                next(row for row in stack.tables["plan_limits"] if row["plan"] == plan and row["key"] == key)["value"] = dirty
                stack.original_limits = deepcopy(stack.tables["plan_limits"])
                code, output = self.run_gate(stack, "--only", str(number))
                self.assertEqual(code, 1, output)
                self.assertIn(f"restore {plan}/{key} to {original}", output)
                self.assertEqual(stack.accounts, {})
                self.assertEqual(stack.limit(plan, key), Decimal(str(dirty)))

    def test_a_second_run_does_not_capture_the_first_runs_temporary_budget(self):
        with Stack(hold=3) as stack:
            first = self.child(stack, "--only", "3")
            second = None
            try:
                self.assertTrue(stack.paused.wait(8))
                second = self.child(stack, "--only", "3")
                out2, err2 = second.communicate(timeout=8)
                self.assertEqual(second.returncode, 1, out2 + err2)
                self.assertIn("restore service/model_budget_usd_month to 15", out2)
                stack.release.set()
                out1, err1 = first.communicate(timeout=8)
                self.assertEqual(first.returncode, 0, out1 + err1)
                self.assertEqual(stack.limit("service", "model_budget_usd_month"), 15)
            finally:
                stack.release.set()
                for process in (first, second):
                    if process is not None and process.poll() is None:
                        process.kill()
                        process.communicate(timeout=5)

    def test_pending_or_failed_backend_cleanup_still_deletes_files_and_auth(self):
        for mode in ("ban-first", "cleanup500"):
            with self.subTest(mode=mode), Stack(broken=mode) as stack:
                code, output = self.run_gate(stack, "--only", "2")
                self.assertEqual(code, 1, output)
                self.assertIn("cleanup failed", output)
                for uid, account in stack.accounts.items():
                    self.assertIn(uid, output)
                    self.assertNotIn(account["email"], output)
                    self.assertIn(("delete", uid), stack.auth_events)
                if mode == "ban-first":
                    self.assertEqual([phase for phase, _ in stack.auth_events[:2]], ["ban", "signout"])

    def test_auth_refuses_signout_after_ban(self):
        with Stack() as stack:
            uid = str(uuid4())
            stack.accounts[uid] = {"banned": True}
            stack.tokens["fixture-token"] = uid
            status, body, _ = stack.dispatch("POST", "/auth/v1/logout", {}, {}, {"Authorization": "Bearer fixture-token"})
            self.assertEqual((status, body), (403, {"code": "user_banned"}))

    def test_sigterm_during_account_creation_resolves_exact_address_and_deletes(self):
        with Stack(hold="create") as stack:
            process = self.child(stack, "--only", "2")
            try:
                self.assertTrue(stack.paused.wait(8))
                process.send_signal(signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 1, stdout + stderr)
                self.assertEqual(len(stack.accounts), 1)
                for uid, account in stack.accounts.items():
                    self.assertTrue(account["deleted"], stdout + stderr)
                    self.assertIn(uid, stdout)
                    self.assertNotIn(account["email"], stdout + stderr)
            finally:
                stack.release.set()
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)

    def test_missing_own_user_or_usage_rows_is_not_a_successful_read(self):
        with Stack(broken="own-read-empty") as stack:
            code, output = self.run_gate(stack, "--only", "1")
            self.assertEqual(code, 1, output)
            self.assertIn("client read", output)

    def test_vector_count_is_optional_and_owner_filtered(self):
        with Stack() as stack:
            code, output = self.run_gate(stack, "--only", "6", GATES_QDRANT_URL=stack.url,
                GATES_QDRANT_API_KEY=VECTOR_KEY, GATES_QDRANT_COLLECTION="documents_staging")
            self.assertEqual(code, 0, output)
            count = next(row for row in stack.requests if row[1].endswith("/points/count"))
            self.assertTrue(count[2]["exact"])
            self.assertEqual(count[2]["filter"]["must"][0]["key"], "user_id")

    def test_verify_lists_target_and_forwards_flags(self):
        listed = subprocess.run([str(ROOT / "scripts/verify"), "--list"], capture_output=True, text=True, check=True)
        self.assertIn("stage2-gates", listed.stdout.splitlines())
        result = subprocess.run([str(ROOT / "scripts/verify"), "stage2-gates", "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--only", result.stdout)

class LiveEvalWorkflowTests(unittest.TestCase):
    def test_eval_mode_and_openrouter_credentials_cover_the_live_retrieval_path(self):
        import yaml
        workflow = yaml.load((ROOT / ".github/workflows/eval-live.yml").read_text(), Loader=yaml.BaseLoader)
        step = next(step for step in workflow["jobs"]["ragas-live"]["steps"] if step.get("name") == "Run live Ragas eval")
        self.assertEqual(step["env"]["ENVIRONMENT"], "development")
        self.assertEqual(step["env"]["OPENROUTER_API_KEY"], "${{ secrets.OPENROUTER_API_KEY }}")
        self.assertEqual(step["env"]["OPENAI_API_KEY"], "${{ secrets.OPENAI_API_KEY }}")
        self.assertIn("-m evals.run_ragas --doc all", step["run"])
        guard = workflow["jobs"]["secrets-guard"]["steps"][0]["run"]
        self.assertIn('[[ -z "${{ secrets.OPENROUTER_API_KEY }}" ]] && missing+=("OPENROUTER_API_KEY")', guard)


class JobBoundaryTests(unittest.TestCase):
    def test_daily_marker_is_looked_up_on_the_day_the_job_runs(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / "scripts"))
        import stage2_gates
        gate = stage2_gates.Gates(SimpleNamespace(job_ran=False))
        gate.wait, gate.job_wait, gate.pause = .02, .02, .001
        gate.backend = "http://unused.invalid"
        first = {"id": "first"}
        def rows(table, **filters):
            if table == "upload_grants":
                return [{"status": "expired"}]
            if filters["key"] == "daily:2030-01-02:uploads":
                return [{"started_at": "2030-01-02T00:00:01+00:00"}]
            return []
        with patch.object(gate, "account", side_effect=[first, {"id": "abandoned"}, {"id": "rejected"}]), \
             patch.object(gate, "upload", return_value="document"), \
             patch.object(gate, "files", side_effect=lambda bucket, prefix: ["existing"] if prefix == "first" else []), \
             patch.object(gate, "check_starting_limit"), patch.object(gate, "set_limit"), patch.object(gate, "restore"), \
             patch.object(gate, "http", return_value=(403, {"detail": {"error": "storage_full"}}, {})), \
             patch.object(gate, "start", return_value=(200, {}, {})), patch.object(gate, "finish"), \
             patch.object(gate, "grant", return_value={"upload_id": "grant", "file_path": "orphan"}), \
             patch.object(gate, "put"), patch.object(gate, "rest"), patch.object(gate, "rows", side_effect=rows), \
             patch.object(gate, "register", return_value=(400, {"detail": "This file is not a valid PDF."}, {})), \
             patch.object(gate, "window", side_effect=lambda label: nullcontext()), \
             patch("stage2_gates.utc", side_effect=["2030-01-01T23:59:59+00:00", "2030-01-02T00:00:02+00:00", "2030-01-02T00:00:03+00:00"]):
            gate.gate4()


class EvalOwnerTests(unittest.TestCase):
    def check_adapter(self, name, missing=False):
        from contextlib import contextmanager
        from types import ModuleType, SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / "backend"))
        from evals import quiz_quality, run_ragas
        uid = "11111111-1111-4111-8111-111111111111"
        calls = []
        active = []
        class Query:
            def select(self, columns):
                self.columns = columns
                return self
            def eq(self, key, value):
                self.key, self.value = key, value
                return self
            def execute(self):
                calls.append(("owner", self.key, self.value))
                return SimpleNamespace(data=[] if missing else [{"user_id": uid}])
        @contextmanager
        def reservation(owner, feature, ref, amount, **kwargs):
            calls.append(("reserve", owner, feature, amount))
            active.append(owner)
            try:
                yield
            finally:
                active.pop()
        def paid(**kwargs):
            self.assertIn("user_id", kwargs, "live adapter omitted the trusted owner")
            self.assertEqual(kwargs["user_id"], uid)
            self.assertEqual(active, [uid])
            calls.append(("paid", kwargs["document_id"]))
            return [] if name == "retrieval" else {"question_text": "A synthetic question"}
        def module(path, **attributes):
            item = ModuleType(path)
            item.__dict__.update(attributes)
            return item
        fake = {"app": module("app"), "app.core": module("app.core", spend=SimpleNamespace(reservation=reservation)),
            "app.core.supabase": module("app.core.supabase", supabase_admin=SimpleNamespace(table=lambda table: Query())),
            "app.services": module("app.services"),
            "app.services.session_manager": module("app.services.session_manager", quiz_reservation_usd=lambda count: .5),
            "app.services.quiz_generator": module("app.services.quiz_generator", generate_single_question=paid),
            "app.services.retrieval": module("app.services.retrieval", retrieve_relevant_chunks=paid)}
        with patch.dict(sys.modules, fake):
            invoke = (lambda: run_ragas.live_retrieve("A query", "document-1", 5)) if name == "retrieval" else (
                lambda: quiz_quality._live_generate("document-1", {"id": "concept-1"}, "text_mcq", "q1"))
            if missing:
                with self.assertRaises(ValueError):
                    invoke()
                self.assertFalse(active)
                self.assertEqual([row[0] for row in calls], ["owner"])
            else:
                invoke()
                self.assertEqual([row[0] for row in calls], ["owner", "reserve", "paid"])
                self.assertEqual(calls[1][1], uid)

    def test_live_eval_adapters_bind_owner_before_reserving_and_calling(self):
        for adapter in ("retrieval", "quiz"):
            with self.subTest(adapter=adapter):
                self.check_adapter(adapter)

    def test_missing_eval_document_owner_stops_before_paid_work(self):
        for adapter in ("retrieval", "quiz"):
            with self.subTest(adapter=adapter):
                self.check_adapter(adapter, missing=True)


if __name__ == "__main__":
    unittest.main()
