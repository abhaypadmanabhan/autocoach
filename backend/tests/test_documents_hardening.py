"""The HTTP upload boundary, with storage and paid work replaced locally."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import Mock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routes import documents
from app.core.uploads import UploadGrant
from app.core import uploads, limits, spend
from app.main import spend_cap_exception_handler

FIXTURES = Path(__file__).resolve().parents[2] / "ios/AutoCoachTests/Fixtures/api-stage2"
UID = "11111111-1111-4111-8111-111111111111"
GID = "44444444-4444-4444-8444-444444444444"
PATH = f"{UID}/{GID}/lecture-3-cells.pdf"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def api(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(documents.router, prefix="/documents")
    app.add_exception_handler(spend.SpendCapReached, spend_cap_exception_handler)
    app.dependency_overrides[documents.get_user_id_from_token] = lambda: UUID(UID)
    monkeypatch.setattr(documents.shared_rate_limit, "check", Mock())
    monkeypatch.setattr(documents.limits, "limit_value", lambda _key: 30)
    db = MagicMock()
    row = {"id": str(uuid4()), "user_id": UID, "filename": "Lecture 3 – Cells.pdf",
           "file_type": "pdf", "file_size": 1048576, "status": "pending",
           "created_at": datetime.now(timezone.utc).isoformat()}
    db.table.return_value.insert.return_value.execute.return_value.data = [row]
    db.storage.from_.return_value.create_signed_upload_url.return_value = {
        "signed_url": fixture("upload-url.response.json")["signed_url"], "token": "signed-token"}
    monkeypatch.setattr(documents, "supabase_admin", db)
    grant = UploadGrant(GID, UID, PATH, 1048576, "pending", "2026-12-25T12:00:00Z")
    monkeypatch.setattr(uploads, "authorize", Mock(return_value=grant))
    monkeypatch.setattr(uploads, "complete", Mock(return_value=grant))
    monkeypatch.setattr(uploads, "cancel", Mock())
    monkeypatch.setattr(uploads, "reject", Mock(return_value=True))
    def pending(user, upload, path):
        if str(user) != UID or str(upload) != GID or path != PATH:
            raise uploads._not_authorised()
        return grant
    monkeypatch.setattr(documents, "_pending_upload", pending, raising=False)
    source = tmp_path / "file"
    source.write_bytes(b"%PDF-1.7")
    @contextmanager
    def stored(_path, _expected):
        yield source, 1048576
    monkeypatch.setattr(documents, "stored_file", stored)
    monkeypatch.setattr(documents, "validate_content", Mock())
    monkeypatch.setattr(documents, "process_document", Mock())
    return TestClient(app), db, grant


def test_signed_upload_response_matches_contract(api):
    client, db, grant = api
    result = client.post("/documents/upload-url", json=fixture("upload-url.request.json"))
    assert result.status_code == 200
    assert result.json() == fixture("upload-url.response.json")
    uploads.authorize.assert_called_once_with(UUID(UID), "Lecture 3 – Cells.pdf", "pdf", 1048576,
        True, ingestion_cost_usd=documents.INGESTION_COST_USD)
    db.storage.from_.return_value.create_signed_upload_url.assert_called_once_with(PATH)


@pytest.mark.parametrize("name,error", [
    ("error.consent-required.json", HTTPException(403, detail=fixture("error.consent-required.json")["body"]["detail"])),
    ("error.storage-full.user.json", uploads._storage_full("user", 262144000)),
    ("error.storage-full.service.json", uploads._storage_full("service", 838860800)),
    ("error.daily-limit.upload.json", limits.LimitReached("upload", 5)),
    ("error.document-limit.json", limits.LimitReached("documents", 2)),
    ("error.spend-stopped.json", spend.SpendStopped("refused")),
])
def test_upload_refusals_match_examples_before_storage(api, name, error):
    client, db, _ = api
    uploads.authorize.side_effect = error
    response = client.post("/documents/upload-url", json=fixture("upload-url.request.json"))
    assert response.json() == fixture(name)["body"]
    assert response.status_code == (503 if name == "error.spend-stopped.json" else 429 if "limit" in name else 403)
    db.storage.from_.assert_not_called()


def test_signed_link_failure_refunds_only_unissued_grant(api):
    client, db, _ = api
    db.storage.from_.return_value.create_signed_upload_url.side_effect = OSError("private")
    response = client.post("/documents/upload-url", json=fixture("upload-url.request.json"))
    assert response.status_code == 503
    assert "private" not in response.text
    uploads.cancel.assert_called_once_with(UUID(UID), GID)


def test_register_consumes_then_links_grant_and_returns_no_auto_quiz(api):
    client, db, _ = api
    response = client.post("/documents/register", json=fixture("register.request.json"))
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] is None
    assert uploads.complete.call_count == 2
    assert uploads.complete.call_args.kwargs["document_id"]
    documents.process_document.assert_called_once()


def test_register_rejects_unissued_path_before_storage(api):
    client, db, _ = api
    uploads.complete.side_effect = uploads._not_authorised()
    request = fixture("register.request.json")
    request["file_path"] = f"{UID}/../other-user/notes.pdf"
    response = client.post("/documents/register", json=request)
    assert response.status_code == 403
    assert response.json() == fixture("error.upload-not-authorised.json")["body"]
    db.storage.from_.assert_not_called()
    db.table.assert_not_called()


@pytest.mark.parametrize("message", ["The stored file size does not match this upload.",
    "This file could not be read. Choose a PDF or PPTX file."])
def test_register_refuses_and_removes_bad_bytes(api, monkeypatch, message):
    from app.services.safe_files import FileRejected
    client, db, _ = api
    monkeypatch.setattr(documents, "validate_content", Mock(side_effect=FileRejected(message)))
    response = client.post("/documents/register", json=fixture("register.request.json"))
    assert response.status_code == 400
    db.storage.from_.return_value.remove.assert_called_once_with([PATH])
    db.table.assert_not_called()


def test_storage_failure_is_a_refusal_and_never_registers(api, monkeypatch):
    client, db, _ = api
    monkeypatch.setattr(documents, "stored_file", Mock(side_effect=OSError("private service detail")))
    response = client.post("/documents/register", json=fixture("register.request.json"))
    assert response.status_code == 503
    assert "private" not in response.text
    db.table.assert_not_called()


def test_rate_refusal_matches_example(api, monkeypatch):
    client, db, _ = api
    monkeypatch.setattr(documents.shared_rate_limit, "check", Mock(side_effect=HTTPException(429,
        detail="Rate limit exceeded. Please slow down and try again.")))
    for path, body in [("/documents/upload-url", fixture("upload-url.request.json")),
                       ("/documents/register", fixture("register.request.json")),
                       (f"/documents/{uuid4()}/search", {"query": "test"})]:
        response = client.post(path, json=body)
        assert response.status_code == 429
        assert response.json() == fixture("error.rate-limit.json")["body"]
    db.table.assert_not_called()


def test_old_whole_body_upload_route_is_removed(api):
    client, _, _ = api
    response = client.post("/documents/upload", files={"file": ("notes.pdf", b"%PDF-1.7", "application/pdf")})
    assert response.status_code == 405


def test_search_counts_daily_use_and_spend_stop_keeps_503_shape(api, monkeypatch):
    client, db, _ = api
    query = db.table.return_value
    query.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{'status': 'ready'}]
    count = Mock()
    monkeypatch.setattr(limits, 'consume', count)
    monkeypatch.setattr(spend, 'reservation', Mock(side_effect=spend.SpendStopped('private')))
    response = client.post(f'/documents/{uuid4()}/search', json={'query': 'mitochondria'})
    assert response.status_code == 503
    assert response.json() == fixture('error.spend-stopped.json')['body']
    count.assert_called_once_with(UUID(UID), 'search')


def test_failed_document_delete_is_journalled_and_never_204(api, monkeypatch):
    from app.services import account_data
    client, db, _ = api
    did = str(uuid4())
    query = db.table.return_value
    doc = {'id': did, 'user_id': UID, 'file_path': PATH, 'status': 'ready'}
    query.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [
        doc]
    query.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = [doc]
    monkeypatch.setattr(account_data, 'supabase_admin', db)
    monkeypatch.setattr(account_data, 'delete_document_vectors', Mock(side_effect=OSError('private')))
    response = client.delete(f'/documents/{did}')
    assert response.status_code == 503
    assert [c.args for c in query.update.call_args_list] == [({'error_message': 'deletion_pending'},), ({'status': 'failed'},)]


def test_me_export_is_a_download_and_delete_forwards_own_token(api, monkeypatch):
    from app.api.routes import me
    client, db, _ = api
    client.app.include_router(me.router, prefix='/me')
    example = fixture('me-export.response.json')
    monkeypatch.setattr(me, 'export_account', Mock(return_value=example))
    erase = Mock(return_value={'status': 'deleted'})
    monkeypatch.setattr(me, 'request_deletion', erase)
    response = client.get('/me/export')
    assert response.status_code == 200 and response.json() == example
    assert response.headers['Content-Disposition'].startswith('attachment; filename="autocoach-export-')
    assert response.headers['Cache-Control'] == 'no-store'
    response = client.request('DELETE', '/me', headers={'Authorization': 'Bearer own-token'}, json={'confirm': 'DELETE'})
    assert response.status_code == 200 and response.json() == {'status': 'deleted'}
    erase.assert_called_once_with(UID, 'own-token')


def test_me_routes_share_the_write_rate_limit(api, monkeypatch):
    from app.api.routes import me
    client, _, _ = api
    client.app.include_router(me.router, prefix='/me')
    monkeypatch.setattr(documents.shared_rate_limit, 'check', Mock(side_effect=HTTPException(429,
        detail='Rate limit exceeded. Please slow down and try again.')))
    for method, path, options in [('GET', '/me/export', {}), ('DELETE', '/me',
            {'json': {'confirm': 'DELETE'}, 'headers': {'Authorization': 'Bearer own-token'}})]:
        response = client.request(method, path, **options)
        assert response.status_code == 429 and response.json() == fixture('error.rate-limit.json')['body']
