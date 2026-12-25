from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.routes import documents
from app.main import app


@pytest.fixture
def document_api(monkeypatch):
    user_id, document_id = uuid4(), uuid4()
    row = {
        "id": str(document_id), "filename": "scan.pdf", "file_type": "pdf",
        "file_size": 1, "status": "failed", "ai_title": None,
        "created_at": "2026-12-23T00:00:00Z",
    }
    queries = {}

    def table(name):
        query = MagicMock()
        for method in ("select", "eq", "order", "limit"):
            getattr(query, method).return_value = query
        query.execute.return_value = SimpleNamespace(
            data=[row] if name == "documents" else [], count=0,
        )
        queries[name] = query
        return query

    supabase = MagicMock()
    supabase.table.side_effect = table
    monkeypatch.setattr(documents, "supabase_admin", supabase)
    monkeypatch.setitem(app.dependency_overrides, documents.get_user_id_from_token, lambda: user_id)
    return TestClient(app), row, queries, user_id


@pytest.mark.parametrize(("stored", "expected"), [
    ("No text could be extracted from the document", "No text could be extracted from the document"),
    ("File exceeds 10MB limit", "File exceeds the size limit"),
    ("Unsupported file type: txt", "Unsupported file type"),
])
def test_failed_document_returns_known_reason(document_api, stored, expected):
    client, row, queries, user_id = document_api
    row["error_message"] = stored
    response = client.get(f"/documents/{row['id']}")
    assert response.status_code == 200
    assert response.json()["error_message"] == expected
    queries["documents"].eq.assert_any_call("user_id", str(user_id))


@pytest.mark.parametrize("stored", [
    "Vector storage failed: private-service-detail",
    "Embedding generation failed: private-service-detail",
    "No text could be extracted from the document: private-service-detail",
    "No text could be extracted from the document\nprivate-service-detail",
    "File exceeds 10MB limit: private-service-detail",
    "Unsupported file type: txt\nprivate-service-detail",
    "Unsupported file type: private-service-detail",
    "unknown private-service-detail", None,
])
def test_failed_document_hides_unknown_or_extended_reason(document_api, stored):
    client, row, _, _ = document_api
    row["error_message"] = stored
    response = client.get(f"/documents/{row['id']}")
    assert response.status_code == 200
    assert response.json()["error_message"] is None
    assert "private-service-detail" not in response.text


@pytest.mark.parametrize("status", ["pending", "processing", "ready"])
def test_nonfailed_document_hides_stored_reason(document_api, status):
    client, row, _, _ = document_api
    row.update(status=status, error_message="No text could be extracted from the document")
    response = client.get(f"/documents/{row['id']}")
    assert response.status_code == 200
    assert response.json()["error_message"] is None
