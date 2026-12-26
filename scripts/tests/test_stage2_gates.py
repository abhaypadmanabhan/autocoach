"""Exercise the shipping gates through loopback HTTP; deny all other sockets."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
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
        self.object_times = {}
        self.aged_orphans = 0
        self.lock = threading.RLock()
        self.paused, self.release = threading.Event(), threading.Event()
        self.tables = {table: [] for table in ("users", "user_daily_usage", "documents", "chunks", "concepts", "user_concept_mastery", "questions",
            "quiz_sessions", "user_onboarding", "plan_limits", "model_months", "spend_reservations", "spend_draws", "usage_counters", "upload_grants", "upload_consents",
            "shared_rate_windows", "account_deletions", "new_private_table")}
        self.tables["plan_limits"] = [{"plan": p, "key": k, "value": v} for p, k, v in (
            ("free", "quiz", 5), ("free", "stored_bytes", 262144000), ("service", "model_budget_usd_month", 15),
            ("service", "stored_bytes", 838860800), ("free", "stored_chunks", 10000), ("service", "stored_chunks", 100000))]
        self.original_limits = deepcopy(self.tables["plan_limits"])
        self.tables["model_months"] = [{"month": now()[:7] + "-01", "budget": 15, "reserved": 0, "spent": 0}]
        self.schema = {"paths": {"/": {}}, "definitions": {}}
        cols = {"users": ["id", "plan_type", "total_xp"], "questions": ["id", "session_id", "correct_answer", "is_correct", "question_type"],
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
                    encoded = result if isinstance(result, bytes) else json.dumps(result).encode() if result is not None else b""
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
            if self.broken == "alias-session":
                row["reference_answer"], row["source_quote"] = row["correct_answer"], row["explanation"]
            row["correct_answer"] = row["explanation"] = None
        return row

    def session(self, sid):
        session = next(row for row in self.tables["quiz_sessions"] if row["id"] == sid)
        questions = [self.public_question(q) for q in self.tables["questions"] if q["session_id"] == sid and q["status"] != "pending"]
        return {**session, "session_id": sid, "questions": questions,
                "answered_questions": sum(q["is_correct"] is not None for q in questions)}

    def record_cost(self, session):
        if self.broken == "no-spend":
            return
        reservation = next(row for row in self.tables["spend_reservations"] if row["ref"] == session["id"])
        month = self.tables["model_months"][0]
        amount = .0002
        reservation["spent"] = float(Decimal(str(reservation["spent"])) + Decimal(str(amount)))
        month["spent"] = float(Decimal(str(month["spent"])) + Decimal(str(amount)))
        if self.broken != "no-draws":
            self.tables["spend_draws"].append({"id": str(uuid4()), "reservation_id": reservation["id"], "maximum": .001, "actual": amount})

    def cleanup_account(self, uid, backend=False):
        self.accounts[uid]["deleted"] = True
        docs = {row["id"] for row in self.tables["documents"] if row["user_id"] == uid}
        sessions = {row["id"] for row in self.tables["quiz_sessions"] if row["user_id"] == uid}
        month = self.tables["model_months"][0]
        for reservation in self.tables["spend_reservations"]:
            if reservation["user_id"] == uid and reservation["status"] == "open":
                month["reserved"] = float(Decimal(str(month["reserved"])) - Decimal(str(reservation["reserved"])) + Decimal(str(reservation["spent"])))
                reservation["status"] = "closed"
        reservation_ids = {row["id"] for row in self.tables["spend_reservations"] if row["user_id"] == uid}
        for table, rows in self.tables.items():
            if backend and self.broken == "keep-onboarding" and table == "user_onboarding":
                continue
            if table == "account_deletions":
                continue
            self.tables[table] = [row for row in rows if row.get("user_id") != uid and not (table == "users" and row.get("id") == uid)
                                 and row.get("document_id") not in docs and row.get("session_id") not in sessions
                                 and row.get("reservation_id") not in reservation_ids]
        if backend:
            self.objects = {key: value for key, value in self.objects.items()
                if not key[1].startswith(uid + "/") or (self.broken == "keep-avatars" and key[0] == "avatars")}
            if self.broken not in {"keep-ownerless-vectors", "keep-vectors"}:
                self.points = [point for point in self.points if point["payload"]["document_id"] not in docs]
        if not any(row["user_id"] == uid for row in self.tables["account_deletions"]):
            self.tables["account_deletions"].append({"user_id": uid, "completed_at": now(), "parts_done": {}, "last_error": None})

    def backdate_orphans(self):
        with self.lock:
            docs = {row["file_path"] for row in self.tables["documents"]}
            for grant in self.tables["upload_grants"]:
                key = ("documents", grant["file_path"])
                if grant.get("rejected") and key in self.objects and key[1] not in docs:
                    self.object_times[key] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
                    self.aged_orphans += 1

    def run_job(self):
        with self.lock:
            for grant in self.tables["upload_grants"]:
                expiry = grant.get("expires_at")
                if grant["status"] != "expired" and expiry and datetime.fromisoformat(expiry.replace("Z", "+00:00")) < datetime.now(timezone.utc):
                    grant["status"] = "expired"
                    self.objects.pop(("documents", grant["file_path"]), None)
            documents = {row["file_path"] for row in self.tables["documents"]}
            pending = {row["file_path"] for row in self.tables["upload_grants"] if row["status"] == "pending"}
            if self.broken != "orphan-sweep":
                for key in list(self.objects):
                    created = datetime.fromisoformat(self.object_times.get(key, now()).replace("Z", "+00:00"))
                    if key[0] == "documents" and key[1] not in documents | pending and created < datetime.now(timezone.utc) - timedelta(hours=24):
                        self.objects.pop(key)
            self.tables["shared_rate_windows"] = [{"key": "daily:" + now()[:10] + ":uploads", "started_at": now()}]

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
            user[1]["signins"] = user[1].get("signins", 0) + 1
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
            if method == "GET":
                return (404, {}, {}) if self.accounts[target]["deleted"] else (200, {"id": target}, {})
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
            return 403, {"code": 403, "error_code": "user_not_found"}, {}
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
                    rows = [row for row in self.tables[table] if row.get("id" if table == "users" else "user_id") == uid]
                    if query.get("select"):
                        rows = [{query["select"][0]: row.get(query["select"][0])} for row in rows]
                    return 200, rows, {}
                return denied
            def matched(row):
                return all(str(row.get(key)) == values[0][3:] for key, values in query.items() if values[0].startswith("eq."))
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
            files = []
            for b, key in self.objects:
                if b != bucket or not key.startswith(prefix):
                    continue
                name = key[len(prefix):].split("/", 1)[0]
                if not any(row["name"] == name for row in files):
                    files.append({"name": name, "id": None if "/" in key[len(prefix):] else str(uuid4()),
                                  "metadata": None if "/" in key[len(prefix):] else {"size": len(self.objects[(b, key)])},
                                  "created_at": self.object_times.get((b, key), now())})
            return 200, files, {}
        if path.startswith("/storage/v1/object/upload/sign/documents/"):
            assert "Authorization" not in headers and "apikey" not in headers
            key = path.split("/documents/", 1)[1]
            if len(body) > 20971520 and self.broken != "declared-size":
                return 413, {"message": "Choose a file up to 20 MB."}, {}
            if ("documents", key) in self.objects:
                return 409, {"message": "The file already exists."}, {}
            self.objects[("documents", key)] = body
            self.object_times[("documents", key)] = now()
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
            if method == "GET" and admin:
                return 200, self.objects[(bucket, key)], {}
            if method == "POST":
                if headers.get("Content-Type") in {"image/svg+xml", "text/html"}:
                    return 400, {"message": "Choose PNG, JPEG or WebP."}, {}
                cross_insert = self.broken == "insert-" + bucket
                if admin or own_avatar or cross_insert:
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
                ("/quiz/sessions/{id}/next", ["get"]), ("/quiz/sessions/{id}/answer", ["post", "get"]), ("/documents/", ["get"]), ("/me/export", ["get"]))}}, {}
        if uid and self.accounts[uid]["deleted"]:
            return 401, {"detail": "Invalid token"}, {}
        if path == "/documents/":
            return 200, {"documents": [row for row in self.tables["documents"] if row["user_id"] == uid]}, {}
        if path == "/onboarding" and method == "POST":
            self.tables["user_onboarding"] = [row for row in self.tables["user_onboarding"] if row["user_id"] != uid]
            self.tables["user_onboarding"].append({"user_id": uid, **body})
            return 200, {"has_completed": True, **body}, {}
        if path == "/documents/upload-url":
            if not body.get("consent") and not any(row["user_id"] == uid for row in self.tables["upload_consents"]):
                if self.broken != "consent":
                    return 403, {"detail": {"error": "consent_required", "message": "Before your first upload, confirm that AutoCoach may send this file to outside AI companies. They may not train on it."}}, {}
            if body["file_size"] > 20971520:
                return 400, {"detail": "Choose a file up to 20 MB."}, {}
            if self.limit("free", "stored_bytes") == 0 and self.broken != 4:
                if self.broken == "refused-grant":
                    self.tables["upload_grants"].append({"id": str(uuid4()), "user_id": uid, "status": "pending", "file_path": uid + "/refused.pdf"})
                return 403, {"detail": {"error": "storage_full", "scope": "user", "message": "Your storage is full."}}, {}
            if Decimal(str(self.tables["model_months"][0]["reserved"])) + Decimal(".2") > self.limit("service", "model_budget_usd_month"):
                return 503, {"error": "spend_cap_reached"}, {}
            held = sum(row["declared_bytes"] for row in self.tables["upload_grants"] if row["user_id"] == uid and row["status"] == "pending")
            if self.limit("service", "stored_bytes") == 0 or (self.limit("free", "stored_bytes") > 0 and held + body["file_size"] > self.limit("free", "stored_bytes")):
                return 403, {"detail": {"error": "storage_full", "scope": "service" if self.limit("service", "stored_bytes") == 0 else "user"}}, {}
            gid = str(uuid4())
            key = f"{uid}/{gid}/{body['filename']}"
            self.tables["upload_grants"].append({"id": gid, "user_id": uid, "status": "pending", "file_path": key, "declared_bytes": body["file_size"]})
            if not any(row["user_id"] == uid for row in self.tables["upload_consents"]):
                self.tables["upload_consents"].append({"user_id": uid, "consented_at": now()})
            return 200, {"upload_id": gid, "file_path": key, "method": "PUT", "headers": {"content-type": "application/pdf" if body["file_type"] == "pdf" else "application/vnd.openxmlformats-officedocument.presentationml.presentation", "x-upsert": "false"},
                         "signed_url": self.url + "/storage/v1/object/upload/sign/documents/" + key + "?token=signed-capability"}, {}
        if path == "/documents/register":
            foreign = next(row for row in self.tables["upload_grants"] if row["id"] == body["upload_id"])
            replay_allowed = self.broken == "replayed-register" and foreign.get("rejected")
            expired = foreign.get("expires_at") and datetime.fromisoformat(foreign["expires_at"].replace("Z", "+00:00")) < datetime.now(timezone.utc)
            if ((foreign["status"] != "pending" or expired) and not replay_allowed) or (foreign["user_id"] != uid and self.broken != "register-owner"):
                return 403, {"detail": "Upload is not authorised"}, {}
            grant = next(row for row in self.tables["upload_grants"] if row["id"] == body["upload_id"])
            grant["status"] = "used"
            raw = self.objects[("documents", grant["file_path"])]
            if body["file_size"] != grant["declared_bytes"]:
                self.objects.pop(("documents", grant["file_path"]))
                return 403, {"detail": {"error": "upload_not_authorised", "message": "This upload was not started from the app. Please upload the file again."}}, {}
            if self.broken != "declared-size" and (len(raw) != grant["declared_bytes"] or len(raw) != body["file_size"]):
                self.objects.pop(("documents", grant["file_path"]))
                grant.update(status="expired", rejected=True)
                return 400, {"detail": "The stored file size does not match this upload."}, {}
            if raw.startswith(b"not a PDF"):
                self.objects.pop(("documents", grant["file_path"]))
                grant.update(status="expired", rejected=True)
                return 400, {"detail": "The file is not a readable PDF."}, {}
            did = str(uuid4())
            failed = (body["filename"] == "inflated.pptx" and self.broken != "zip-ready") or (body["filename"] == "many-pages.pdf" and self.broken != 5)
            failure = "This presentation expands beyond the file safety limit." if body["filename"] == "inflated.pptx" else "This PDF has too many pages. Try a shorter file."
            if self.broken == "zip-wrong-refusal" and body["filename"] == "inflated.pptx":
                failure = "This file could not be read as a PPTX document."
            if Decimal(str(self.tables["model_months"][0]["reserved"])) + Decimal(".2") > self.limit("service", "model_budget_usd_month"):
                failed, failure = True, "AutoCoach has paused new processing for now. Everything already added still works."
            if any(self.limit(plan, "stored_chunks") == 0 for plan in ("free", "service")):
                failed, failure = True, "There is no room to process this file. Everything already added still works."
            if body["filename"] == "many-slides.pptx":
                failed, failure = True, "This presentation has too many slides. Try a shorter file."
            doc = {**body, "id": did, "user_id": uid, "status": "failed" if failed else "ready",
                   "error_message": failure if failed else None}
            if body["filename"] == "stage2.pdf" and b"STAGE2CANARY" in raw:
                import re
                marker = re.search(rb"STAGE2CANARY[A-F0-9]+", raw)
                if marker:
                    doc["marker"] = marker.group().decode()
            self.tables["documents"].append(doc)
            self.tables["concepts"].append({"id": str(uuid4()), "document_id": did})
            self.tables["chunks"].append({"id": str(uuid4()), "document_id": did})
            if self.broken != "no-vectors":
                payload = {"document_id": did}
                if self.broken not in {"missing-vector-owner", "keep-ownerless-vectors"}:
                    payload["user_id"] = uid
                self.points.append({"id": str(uuid4()), "payload": payload})
            return 200, deepcopy(doc), {}
        if path.endswith("/search") and Decimal(str(self.tables["model_months"][0]["reserved"])) + Decimal(".001") > self.limit("service", "model_budget_usd_month"):
            return 503, {"error": "spend_cap_reached"}, {}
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
            month["budget"] = float(max(cap, Decimal(str(month["reserved"]))))
            if Decimal(str(month["reserved"])) + Decimal(".1") > cap and self.broken != 3:
                month["stopped_at"] = now()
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
            self.tables["spend_reservations"].append({"id": str(uuid4()), "user_id": uid, "feature": "quiz", "ref": sid, "reserved": ".1", "spent": 0, "status": "open"})
            if Decimal(str(month["reserved"])) >= cap * Decimal(".5"):
                month["alert50_at"] = now()
            if Decimal(str(month["reserved"])) >= cap * Decimal(".8"):
                month["alert80_at"] = now()
            self.record_cost(session)
            for index in range(1, body["num_questions"] + 1):
                self.tables["questions"].append({"id": str(uuid4()), "session_id": sid, "question_number": index,
                    "question_type": "text_free" if body.get("question_types") == ["text_free"] else "text_mcq" if index == 1 else "text_tf", "question_text": "Which statement follows from the source?",
                    "options": ["A. Supported", "B. Other", "C. Another", "D. Last"],
                    "is_correct": None, "user_answer": None, "correct_answer": "A", "explanation": "The source states this fact.", "status": "ready" if index == 1 else "pending"})
            if doc.get("marker") and self.broken in {"marker-options", "marker-explanation"}:
                first = self.question(session, 1)
                if self.broken == "marker-options":
                    first["options"][0] += " " + doc["marker"]
                else:
                    first["explanation"] += " " + doc["marker"]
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
                if method == "GET":
                    result = {"is_correct": q["is_correct"], "correct_answer": None, "explanation": None}
                    if self.broken == "alias-verdict":
                        result["reference_answer"] = q["correct_answer"]
                    return 200, {"eval_status": "pending", "result": result}, {}
                if q["question_type"] == "text_free":
                    self.record_cost(session)
                    self.tables["spend_draws"][-1]["grading"] = True
                q.update(user_answer=body["answer"], is_correct=True, status="answered")
                if q["question_number"] == session["total_questions"]:
                    session["status"] = "completed"
                    reservation = next(row for row in self.tables["spend_reservations"] if row["ref"] == sid)
                    month = self.tables["model_months"][0]
                    month["reserved"] = float(Decimal(str(month["reserved"])) - Decimal(str(reservation["reserved"])) + Decimal(str(reservation["spent"])))
                    reservation["status"] = "closed"
                    if self.broken == "inflated-budget" and len([row for row in self.tables["quiz_sessions"] if row["user_id"] == uid]) > 1:
                        month.update(spent=500, reserved=500, budget=500)
                return 200, {"eval_status": "done"}, {}
            if path.endswith(("/next", "/current")):
                q = next(row for row in self.tables["questions"] if row["session_id"] == sid and row["user_answer"] is None)
                if q["status"] == "pending":
                    self.record_cost(session)
                q["status"] = "ready"
                question = self.public_question(q)
                return 200, {"status": "ready", "question": question} if path.endswith("/next") else question, {}
            return 200, self.session(sid), {}
        if path == "/me/export":
            template = json.loads((ROOT / "ios/AutoCoachTests/Fixtures/api-stage2/me-export.response.json").read_text())
            own = next((row for row in self.tables["users"] if row["id"] == uid), {"id": uid})
            if self.broken != "export-no-email":
                own = {"email": self.accounts[uid]["email"], "created_at": now(), **{k: v for k, v in own.items() if v is not None}}
            exported = {"format": "autocoach-export-v1", "exported_at": now(), "onboarding": None,
                        "user": {key: own.get(key) for key in template["user"]}, "documents": [], "sessions": [], "daily_usage": []}
            onboarding = next((row for row in self.tables["user_onboarding"] if row["user_id"] == uid), None)
            if onboarding:
                exported["onboarding"] = {key: onboarding.get(key) for key in template["onboarding"]}
            for doc in self.tables["documents"]:
                if doc["user_id"] == uid:
                    exported["documents"].append({**{key: doc.get(key) for key in template["documents"][0]}, "concepts": []})
            for row in self.tables["quiz_sessions"]:
                if row["user_id"] == uid:
                    item = {key: row.get(key) for key in template["sessions"][0]}
                    item["questions"] = [{key: q.get(key) for key in template["sessions"][0]["questions"][0]}
                        for q in self.session(row["id"])["questions"]]
                    if self.broken == "alias-export":
                        for output, raw in zip(item["questions"], self.session(row["id"])["questions"]):
                            if raw["is_correct"] is None:
                                original = next(q for q in self.tables["questions"] if q["id"] == raw["question_id"])
                                output["source_quote"] = original["explanation"]
                    if self.broken == "export-key":
                        for q in item["questions"]:
                            if q["is_correct"] is None:
                                q["correct_answer"] = "private key"
                    exported["sessions"].append(item)
            return 200, exported, {"content-disposition": 'attachment; filename="autocoach-export-' + now()[:10] + '.json"'}
        if path == "/me" and method == "DELETE":
            if self.broken == "expired-cleanup-token" and self.accounts[uid].get("signins", 0) < 2:
                return 401, {"detail": "Token expired"}, {}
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
            self.cleanup_account(uid, backend=True)
            return 200, {"status": "deleted"}, {}
        if "/points" in path:
            assert headers.get("Api-Key") == VECTOR_KEY
            conditions = body.get("filter", {})
            def matches(point):
                def one(condition):
                    return point["payload"].get(condition["key"]) == condition["match"]["value"]
                return all(one(condition) for condition in conditions.get("must", [])) and (
                    not conditions.get("should") or any(one(condition) for condition in conditions["should"]))
            matched = [point for point in self.points if matches(point)]
            if path.endswith("/points/count"):
                return 200, {"result": {"count": len(matched)}}, {}
            if path.endswith("/points/scroll"):
                return 200, {"result": {"points": deepcopy(matched), "next_page_offset": None}}, {}
            if path.endswith("/points/delete"):
                self.points = [point for point in self.points if not matches(point)]
                return 200, {"result": {"status": "completed"}}, {}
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
        lines = []
        def monitor():
            for line in process.stdout:
                lines.append(line)
                if line.startswith("ORPHAN AGE account="):
                    stack.backdate_orphans()
                if line.startswith("JOB WINDOW START"):
                    stack.run_job()
        reader = threading.Thread(target=monitor, daemon=True)
        reader.start()
        process.wait(timeout=25)
        reader.join(timeout=2)
        stderr = process.stderr.read()
        process.stdout.close()
        process.stderr.close()
        output = "".join(lines) + stderr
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

    def assert_broken_property(self, gate, mode, message, vectors=False):
        with Stack(broken=mode) as stack:
            vector_settings = {"GATES_QDRANT_URL": stack.url, "GATES_QDRANT_API_KEY": VECTOR_KEY,
                               "GATES_QDRANT_COLLECTION": "documents_staging"} if vectors else {}
            code, output = self.run_gate(stack, "--only", str(gate), "--job-ran", **vector_settings)
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)

    def test_break_register_owner_uses_an_unused_foreign_grant(self):
        self.assert_broken_property(1, "register-owner", "HTTP 200")

    def test_break_new_object_insert_in_foreign_documents(self):
        self.assert_broken_property(1, "insert-documents", "HTTP 200")

    def test_break_new_object_insert_in_foreign_avatars(self):
        self.assert_broken_property(1, "insert-avatars", "HTTP 200")

    def test_break_month_never_records_cost(self):
        self.assert_broken_property(3, "no-spend", "recorded no spend")

    def test_break_finished_quiz_has_no_spend_draws(self):
        self.assert_broken_property(3, "no-draws", "no settled spend draws")

    def test_break_spent_exceeds_gate_budget_even_if_ledger_budget_inflates(self):
        self.assert_broken_property(3, "inflated-budget", "gate's backed ceiling")

    def test_break_erasure_leaves_a_real_avatar(self):
        self.assert_broken_property(6, "keep-avatars", "timed out")

    def test_break_erasure_leaves_saved_onboarding(self):
        self.assert_broken_property(6, "keep-onboarding", "timed out")

    def test_break_erasure_leaves_ownerless_document_vectors(self):
        self.assert_broken_property(6, "keep-ownerless-vectors", "left vectors", vectors=True)

    def test_break_vector_proof_never_had_any_points(self):
        self.assert_broken_property(6, "no-vectors", "has no vectors", vectors=True)

    def test_break_foreign_document_vector_owner_is_missing(self):
        self.assert_broken_property(1, "missing-vector-owner", "vector owner", vectors=True)

    def test_break_pptx_fails_for_wrong_reason_without_the_unzip_cap(self):
        self.assert_broken_property(5, "zip-wrong-refusal", "expansion limit")

    def test_break_pptx_without_unzip_cap_is_ready(self):
        self.assert_broken_property(5, "zip-ready", "hostile file became ready")

    def test_break_stored_size_is_not_checked_against_declared_size(self):
        self.assert_broken_property(5, "declared-size", "stored size")

    def test_break_prompt_marker_in_an_option(self):
        self.assert_broken_property(5, "marker-options", "document instructions")

    def test_break_prompt_marker_in_an_explanation(self):
        self.assert_broken_property(5, "marker-explanation", "document instructions")

    def test_break_private_key_under_alias_in_session(self):
        self.assert_broken_property(7, "alias-session", "private text")

    def test_break_export_without_the_account_email(self):
        self.assert_broken_property(6, "export-no-email", "email or join date")

    def test_break_private_key_under_alias_in_export(self):
        self.assert_broken_property(7, "alias-export", "private text")

    def test_break_private_key_under_alias_in_verdict(self):
        self.assert_broken_property(7, "alias-verdict", "private text")

    def test_break_upload_without_consent(self):
        self.assert_broken_property(4, "consent", "without consent")

    def test_break_storage_refusal_leaves_a_pending_grant(self):
        self.assert_broken_property(4, "refused-grant", "left a grant")

    def test_break_refused_replay_can_register_without_a_grant(self):
        self.assert_broken_property(4, "replayed-register", "HTTP 200")

    def test_break_old_refused_orphan_survives_the_daily_sweep(self):
        self.assert_broken_property(4, "orphan-sweep", "timed out")

    def test_refused_replay_is_aged_before_the_sweep_proof(self):
        with Stack() as stack:
            code, output = self.run_gate(stack, "--only", "4", "--job-ran")
            self.assertEqual(code, 0, output)
            self.assertEqual(stack.aged_orphans, 1)
            self.assertIn("ORPHAN AGE PASS", output)

    def test_cleanup_renews_an_expired_access_token_after_a_definite_401(self):
        with Stack(broken="expired-cleanup-token") as stack:
            code, output = self.run_gate(stack, "--only", "2")
            self.assertEqual(code, 0, output)
            self.assertTrue(all(account["signins"] == 2 for account in stack.accounts.values()))

    def test_month_alert_marks_are_restored_after_a_success_and_failure(self):
        for broken in (0, 3):
            with self.subTest(broken=broken), Stack(broken=broken) as stack:
                original = {key: "2020-01-01T00:00:00+00:00" if key == "alert50_at" else None
                            for key in ("alert50_at", "alert80_at", "stopped_at")}
                stack.tables["model_months"][0].update(original)
                code, output = self.run_gate(stack, "--only", "3")
                self.assertEqual(code, 0 if not broken else 1, output)
                self.assertEqual({key: stack.tables["model_months"][0].get(key) for key in original}, original)

    def test_sigkill_leaves_a_dirty_limit_that_the_next_run_refuses(self):
        for gate in (3, 4):
            with self.subTest(gate=gate), Stack(hold=gate) as stack:
                first = self.child(stack, "--only", str(gate))
                second = None
                try:
                    self.assertTrue(stack.paused.wait(8))
                    count = len(stack.accounts)
                    first.kill()
                    first.communicate(timeout=8)
                    stack.hold = 0
                    stack.release.set()
                    second = self.child(stack, "--only", str(gate))
                    stdout, stderr = second.communicate(timeout=8)
                    self.assertEqual(second.returncode, 1, stdout + stderr)
                    self.assertIn("restore ", stdout)
                    self.assertEqual(len(stack.accounts), count)
                finally:
                    stack.release.set()
                    for process in (first, second):
                        if process is not None and process.poll() is None:
                            process.kill()
                            process.communicate(timeout=5)

    def test_inflated_pptx_is_a_valid_presentation_with_an_extra_large_part(self):
        from io import BytesIO
        from zipfile import ZipFile
        from pptx import Presentation
        sys.path.insert(0, str(ROOT / "scripts"))
        import stage2_gates
        data = stage2_gates.inflated_pptx()
        clean = BytesIO()
        with ZipFile(BytesIO(data)) as source, ZipFile(clean, "w") as target:
            self.assertGreater(sum(item.file_size for item in source.infolist()), 200 * 1048576)
            for item in source.infolist():
                if item.file_size < 20 * 1048576:
                    target.writestr(item, source.read(item))
        deck = Presentation(BytesIO(clean.getvalue()))
        self.assertEqual(len(deck.slides), 1)
        self.assertIn("Membranes", " ".join(shape.text for shape in deck.slides[0].shapes if shape.has_text_frame))

    def test_vector_count_is_optional_and_owner_filtered(self):
        with Stack() as stack:
            code, output = self.run_gate(stack, "--only", "6", GATES_QDRANT_URL=stack.url,
                GATES_QDRANT_API_KEY=VECTOR_KEY, GATES_QDRANT_COLLECTION="documents_staging")
            self.assertEqual(code, 0, output)
            count = next(row for row in stack.requests if row[1].endswith("/points/count"))
            self.assertTrue(count[2]["exact"])
            self.assertEqual(count[2]["filter"]["must"][0]["key"], "document_id")
            counts = [row[2] for row in stack.requests if row[1].endswith("/points/count")]
            self.assertTrue(any(row["filter"]["must"][0]["key"] == "user_id" for row in counts))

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
        self.assertEqual(step["run"].strip(), ".venv-evals/bin/python -m evals.run_ragas --doc all --no-langfuse")
        self.assertEqual(step["env"]["LANGFUSE_TRACING_ENABLED"], "false")
        encoded = json.dumps(workflow)
        for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
            self.assertNotIn("secrets." + name, encoded)
        text = (ROOT / ".github/workflows/eval-live.yml").read_text()
        self.assertIn("staging or a dedicated eval project", text)
        self.assertIn("never production", text)
        guard = workflow["jobs"]["secrets-guard"]["steps"][0]["run"]
        self.assertIn('[[ -z "${{ secrets.OPENROUTER_API_KEY }}" ]] && missing+=("OPENROUTER_API_KEY")', guard)


class ReleaseOrderTests(unittest.TestCase):
    def test_backfill_runs_on_both_sides_of_deploy_after_staging_gates(self):
        section = (ROOT / "docs/release/staging.md").read_text().split("## Stage 2 release order", 1)[1]
        before = section.index("python scripts/backfill_vector_owner.py --apply")
        after = section.index("python scripts/backfill_vector_owner.py --apply", before + 1)
        self.assertLess(section.index("scripts/verify stage2-gates"), before)
        self.assertLess(before, section.index("Deploy the backend"))
        self.assertLess(section.index("Deploy the backend"), after)
        self.assertLess(after, section.index("client.scroll"))
        self.assertIn('point.payload', section)
        self.assertIn('UUID(', section)
        self.assertIn('raise SystemExit', section)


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
                return [] if "user_id" in filters else [{"status": "expired"}]
            if filters["key"] == "daily:2030-01-02:uploads":
                return [{"started_at": "2030-01-02T00:00:01+00:00"}]
            return []
        with patch.object(gate, "account", side_effect=[first, {"id": "abandoned"}, {"id": "rejected"}]), \
             patch.object(gate, "upload", return_value="document"), \
             patch.object(gate, "files", side_effect=lambda bucket, prefix: ["existing"] if prefix == "first" else []), \
             patch.object(gate, "check_starting_limit"), patch.object(gate, "set_limit"), patch.object(gate, "restore"), patch.object(gate, "storage_budgets"), \
             patch.object(gate, "http", side_effect=lambda *args, **kwargs: (403, {"detail": {"error": "consent_required" if kwargs.get("body", {}).get("consent") is False else "storage_full"}}, {})), \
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
