"""Tests for /health and /health?deep=true."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.qdrant import DEFAULT_COLLECTION_NAME
from app.main import app


def _collections(*names):
    return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in names])


@pytest.fixture
def client(monkeypatch):
    from app.api.routes import health
    monkeypatch.setattr(health, "get_settings", lambda: SimpleNamespace(health_deep_token="test"))
    return TestClient(app, headers={"X-Health-Token": "test"})


def test_health_shallow_always_200(client, monkeypatch):
    """Default /health is shallow — must stay 200 even if a dep is down."""
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA", raising=False)
    with patch("app.api.routes.health.qdrant_client.get_collections", side_effect=RuntimeError("down")):
        r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "healthy", "service": "autocoach-api", "commit": None}


@pytest.mark.parametrize("path, status, collection", [
    ("/health", 200, DEFAULT_COLLECTION_NAME),
    ("/health?deep=true", 200, DEFAULT_COLLECTION_NAME),
    ("/health?deep=true", 503, "another_env"),
])
@pytest.mark.parametrize("sha", ["0123456789abcdef0123456789abcdef01234567", None])
def test_health_names_the_commit_it_serves(client, monkeypatch, path, status, collection, sha):
    """The CI smoke waits for the pushed commit here before it tests staging."""
    if sha is None:
        monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA", raising=False)
    else:
        monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", sha)
    with patch("app.api.routes.health.qdrant_client.get_collections", return_value=_collections(collection)), \
         patch("app.api.routes.health.supabase_admin"):
        r = client.get(path)
    assert r.status_code == status
    assert "commit" in r.json() and r.json()["commit"] == sha


def test_health_deep_all_ok(client):
    with patch("app.api.routes.health.qdrant_client.get_collections", return_value=_collections(DEFAULT_COLLECTION_NAME)), \
         patch("app.api.routes.health.supabase_admin") as mock_supa:
        # Chain table().select().limit().execute() to a no-op return.
        mock_supa.table.return_value.select.return_value.limit.return_value.execute.return_value = None
        r = client.get("/health?deep=true")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "healthy"
    assert body["checks"]["qdrant"]["status"] == "ok"
    assert body["checks"]["postgres"]["status"] == "ok"
    assert isinstance(body["checks"]["qdrant"]["latency_ms"], (int, float))
    assert isinstance(body["checks"]["postgres"]["latency_ms"], (int, float))


def test_health_deep_qdrant_down_returns_503(client):
    with patch("app.api.routes.health.qdrant_client.get_collections", side_effect=RuntimeError("qdrant unreachable")), \
         patch("app.api.routes.health.supabase_admin") as mock_supa:
        mock_supa.table.return_value.select.return_value.limit.return_value.execute.return_value = None
        r = client.get("/health?deep=true")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["checks"]["qdrant"]["status"].startswith("error: RuntimeError")
    assert body["checks"]["postgres"]["status"] == "ok"


def test_health_deep_postgres_down_returns_503(client):
    with patch("app.api.routes.health.qdrant_client.get_collections", return_value=_collections(DEFAULT_COLLECTION_NAME)), \
         patch("app.api.routes.health.supabase_admin") as mock_supa:
        mock_supa.table.return_value.select.return_value.limit.return_value.execute.side_effect = ConnectionError("pg down")
        r = client.get("/health?deep=true")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["checks"]["qdrant"]["status"] == "ok"
    assert body["checks"]["postgres"]["status"].startswith("error: ConnectionError")


def test_health_deep_missing_collection_returns_503(client):
    """A cluster that answers but lacks our collection cannot serve a quiz."""
    with patch("app.api.routes.health.qdrant_client.get_collections", return_value=_collections("another_env")), \
         patch("app.api.routes.health.supabase_admin"):
        r = client.get("/health?deep=true")
    assert r.status_code == 503
    assert r.json()["checks"]["qdrant"]["status"] == "error: LookupError"
