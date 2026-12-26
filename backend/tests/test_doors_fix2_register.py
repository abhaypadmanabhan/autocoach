"""Round-two registration probes, using real SQL grants and the real router."""
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore
from types import SimpleNamespace
from unittest.mock import Mock
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pptx import Presentation

from app.api.routes import documents
from app.core import uploads
from app.services import ingestion, safe_files
from test_doors_fix1 import setup_register, request, new_user
from test_stage2_database import database, query


@pytest.fixture
def register(database, monkeypatch):
    db, uid = setup_register(monkeypatch, database)
    app = FastAPI()
    app.include_router(documents.router, prefix="/documents")
    app.dependency_overrides[documents.require_write_limit] = lambda: uid
    return db, uid, TestClient(app, raise_server_exceptions=False)


def post(client, grant):
    payload = request(grant).model_dump(mode="json")
    payload["file_size"] = grant.declared_bytes
    return client.post("/documents/register", json=payload)


def state(db, grant):
    return query(db.url, "SELECT status FROM public.upload_grants WHERE id=%s", (grant.upload_id,))[0][0]


def test_r2_stranger_cannot_delete_victims_upload(register, monkeypatch):
    db, stranger, client = register
    victim = new_user(db)
    grant = uploads.authorize(victim, "file.pdf", "pdf", 100, True)
    db.objects["documents"][grant.file_path] = "now"
    check = Mock(side_effect=safe_files.FileRejected("This PDF could not be read."))
    monkeypatch.setattr(documents, "validate_content", check)
    assert post(client, grant).status_code == 403
    assert grant.file_path in db.objects["documents"] and state(db, grant) == "pending"
    check.assert_not_called()


@pytest.mark.parametrize("guard", ["path", "query"])
def test_r2_each_upload_owner_guard_is_required(register, monkeypatch, guard):
    db, stranger, client = register
    victim = new_user(db)
    grant = uploads.authorize(victim, "file.pdf", "pdf", 100, True)
    # Isolate each boundary. A corrupt grant must not bypass the path guard;
    # a path with the caller's prefix must not bypass the SQL owner guard.
    if guard == "path":
        query(db.url, "UPDATE public.upload_grants SET user_id=%s WHERE id=%s", (stranger, grant.upload_id))
    else:
        path = grant.file_path.replace(victim, stranger, 1)
        query(db.url, "UPDATE public.upload_grants SET file_path=%s WHERE id=%s", (path, grant.upload_id))
        grant = uploads.UploadGrant(grant.upload_id, victim, path, 100, "pending", grant.expires_at)
    db.objects["documents"][grant.file_path] = "now"
    monkeypatch.setattr(documents, "validate_content", Mock(side_effect=safe_files.FileRejected("This PDF could not be read.")))
    assert post(client, grant).status_code == 403
    assert grant.file_path in db.objects["documents"] and state(db, grant) == "pending"
    documents.validate_content.assert_not_called()


@pytest.mark.parametrize("guard", ["path", "query"])
def test_r2_removing_either_owner_guard_turns_its_regression_red(register, monkeypatch, guard):
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(documents._pending_upload))
    if guard == "path":
        assert isinstance(tree.body[0].body[0], ast.If)
        tree.body[0].body.pop(0)
    else:
        class WithoutOwner(ast.NodeTransformer):
            def visit_Call(self, node):
                node = self.generic_visit(node)
                if (isinstance(node.func, ast.Attribute) and node.func.attr == "eq"
                        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "user_id"):
                    return node.func.value
                return node
        WithoutOwner().visit(tree)
    namespace = dict(documents.__dict__)
    exec(compile(ast.fix_missing_locations(tree), "<upload-owner-mutation>", "exec"), namespace)
    monkeypatch.setattr(documents, "_pending_upload", namespace["_pending_upload"])
    with pytest.raises(AssertionError):
        test_r2_each_upload_owner_guard_is_required(register, monkeypatch, guard)


def test_r1_busy_parser_slot_answers_503_then_same_grant_registers(register, monkeypatch, tmp_path):
    db, uid, client = register
    grant = uploads.authorize(uid, "file.pptx", "pptx", 100, True)
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = "Ordinary slide"
    path = tmp_path / "file.pptx"
    deck.save(path)
    @contextmanager
    def stored(*_args):
        yield path, 100
    monkeypatch.setattr(documents, "stored_file", stored)
    monkeypatch.setattr(documents, "validate_content", safe_files.validate_content)
    real = BoundedSemaphore(1)
    class Busy:
        def __enter__(self):
            # Old code waits without a deadline. Bound that reproduction too.
            time.sleep(6)
            raise TimeoutError("unbounded slot wait")
        def __exit__(self, *_args): pass
        def acquire(self, *, timeout=None):
            assert timeout is not None and 0 < timeout <= 5
            return real.acquire(timeout=timeout)
        def release(self): real.release()
    monkeypatch.setattr(safe_files, "_CHILD_SLOTS", Busy())
    real.acquire()
    payload = request(grant).model_dump(mode="json")
    payload.update(file_type="pptx")
    start = time.monotonic()
    response = client.post("/documents/register", json=payload)
    elapsed = time.monotonic() - start
    assert response.status_code == 503 and elapsed < 5.8
    assert response.json().get("error") != "spend_cap_reached"
    assert state(db, grant) == "pending"
    real.release()
    assert client.post("/documents/register", json=payload).status_code == 200


def test_r3_slow_storage_keeps_file_and_grant_then_retry_works(register, monkeypatch):
    db, uid, client = register
    grant = uploads.authorize(uid, "file.pdf", "pdf", 8, True)
    db.objects["documents"][grant.file_path] = "now"
    bucket = Mock()
    bucket.info.return_value = {"metadata": {"size": 8}}
    bucket.create_signed_url.return_value = {"signedURL": "http://storage.local/file"}
    bucket.remove.side_effect = lambda paths: [db.objects["documents"].pop(p, None) for p in paths]
    monkeypatch.setattr(safe_files, "supabase_admin", SimpleNamespace(storage=SimpleNamespace(from_=lambda _: bucket)))
    monkeypatch.setattr(documents, "stored_file", safe_files.stored_file)
    clock = iter([0., 121.])
    monkeypatch.setattr(safe_files, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    original = httpx.Client
    monkeypatch.setattr(safe_files.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"%PDF-1.7")), **kw))
    assert post(client, grant).status_code == 503
    assert state(db, grant) == "pending" and grant.file_path in db.objects["documents"]
    clock = iter([0., 1.])
    assert post(client, grant).status_code == 200


def test_r3_insert_failure_releases_grant_and_requires_new_upload(register, monkeypatch):
    db, uid, client = register
    grant = uploads.authorize(uid, "file.pdf", "pdf", 100, True)
    db.objects["documents"][grant.file_path] = "now"
    original = db.table
    def table(name):
        q = original(name)
        if name == "documents": q.insert = Mock(side_effect=ConnectionError("private row"))
        return q
    monkeypatch.setattr(db, "table", table)
    response = post(client, grant)
    assert response.status_code == 503 and response.json()["detail"] == ingestion.REGISTRATION_FAILURE_MESSAGE
    assert grant.file_path not in db.objects["documents"] and state(db, grant) == "expired"


def test_r4_link_and_repair_outage_answers_503_and_hourly_job_repairs(register, monkeypatch):
    from app.services import daily_cleanup
    db, uid, client = register
    grant = uploads.authorize(uid, "file.pdf", "pdf", 100, True)
    complete = uploads.complete
    down = False
    def fail_link(*args, document_id=None):
        nonlocal down
        if document_id:
            down = True
            raise ConnectionError("private link failure")
        return complete(*args)
    table = db.table
    def offline(name):
        if down: raise ConnectionError("database unavailable")
        return table(name)
    monkeypatch.setattr(uploads, "complete", fail_link)
    monkeypatch.setattr(db, "table", offline)
    assert post(client, grant).status_code == 503
    down = False
    query(db.url, "UPDATE public.documents SET created_at=now()-interval '61 minutes' WHERE user_id=%s", (uid,))
    monkeypatch.setattr(daily_cleanup, "supabase_admin", db)
    monkeypatch.setattr("app.services.account_data.supabase_admin", db)
    monkeypatch.setattr(daily_cleanup, "PIECES", {})
    monkeypatch.setattr(daily_cleanup, "retry_deletions", lambda **_kw: 0)
    daily_cleanup.run_once()
    assert query(db.url, "SELECT status,error_message FROM public.documents WHERE user_id=%s", (uid,)) == [("failed", ingestion.REGISTRATION_FAILURE_MESSAGE)]
