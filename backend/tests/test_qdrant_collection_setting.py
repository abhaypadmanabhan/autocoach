"""QDRANT_COLLECTION decides which vectors an environment reads and writes.

Staging shares the vector cluster with production, so one call that still
names the production collection would change or delete live vectors."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import qdrant_client as qdrant_package

import app.api.routes.health as health_module
import app.config
import app.core.qdrant as qdrant_module

COLLECTION = "staging_chunks"


def _load_fresh(module):
    """A second copy of `module`, as a process with other settings loads it."""
    spec = importlib.util.spec_from_file_location("fresh_copy", module.__file__)
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    return copy


@pytest.fixture
def staging(monkeypatch):
    monkeypatch.setenv("QDRANT_COLLECTION", COLLECTION)
    client = MagicMock(name="vector client")
    client.get_collections.return_value = SimpleNamespace(collections=[SimpleNamespace(name="documents")])
    client.query_points.return_value = SimpleNamespace(points=[])
    with patch.object(qdrant_package, "QdrantClient", return_value=client), \
         patch.object(app.config, "get_settings", lambda: app.config.Settings(_env_file=None)):
        module = _load_fresh(qdrant_module)  # also runs the startup collection check
    return SimpleNamespace(module=module, client=client)


def test_every_vector_call_uses_the_configured_collection(staging):
    staging.module.create_document_id_index()
    staging.module.store_vectors("doc", [{"content": "c", "chunk_index": 0}], [[0.1]], user_id="u")
    staging.module.search_vectors([0.1], "doc", user_id="u")
    staging.module.delete_document_vectors("doc", user_id="u")

    calls = [(name, kwargs) for name, _args, kwargs in staging.client.mock_calls if name != "get_collections"]
    assert {name for name, _ in calls} == {
        "create_collection", "create_payload_index", "upsert", "query_points", "delete",
    }
    assert {kwargs["collection_name"] for _, kwargs in calls} == {COLLECTION}


def test_a_failed_upload_cleans_up_in_the_configured_collection(staging):
    staging.client.upsert.side_effect = RuntimeError("timeout")
    with pytest.raises(RuntimeError):
        staging.module.store_vectors("doc", [{"content": "c", "chunk_index": 0}], [[0.1]], user_id="u")
    assert staging.client.delete.call_args.kwargs["collection_name"] == COLLECTION


def test_the_health_probe_checks_the_configured_collection(staging):
    with patch.dict(sys.modules, {"app.core.qdrant": staging.module}):
        health = _load_fresh(health_module)

    status, _ = health._probe_qdrant()  # the cluster only has "documents"
    assert status == "error: LookupError"

    staging.client.get_collections.return_value = SimpleNamespace(
        collections=[SimpleNamespace(name=COLLECTION)]
    )
    assert health._probe_qdrant()[0] == "ok"


def test_the_collection_defaults_to_the_production_name(monkeypatch):
    monkeypatch.delenv("QDRANT_COLLECTION", raising=False)
    assert app.config.Settings(_env_file=None).qdrant_collection == "documents"


# ---- staging must name its own collection ------------------------------------


def _settings(monkeypatch, environment, collection=None):
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy")
    if collection is None:
        monkeypatch.delenv("QDRANT_COLLECTION", raising=False)
    else:
        monkeypatch.setenv("QDRANT_COLLECTION", collection)
    return app.config.Settings(_env_file=None)


@pytest.mark.parametrize("environment, collection", [
    ("staging", None), ("staging", "documents"), ("Staging", None), (" staging ", " documents "),
])
def test_staging_refuses_the_production_collection(monkeypatch, environment, collection):
    with pytest.raises(ValueError) as refused:
        _settings(monkeypatch, environment, collection)
    assert "Set QDRANT_COLLECTION" in str(refused.value)


def test_the_refusal_prints_no_setting_into_the_deploy_log(monkeypatch):
    """By default the message quotes the first and last settings it was given."""
    monkeypatch.setenv("SUPABASE_URL", "first-value")
    monkeypatch.setenv("SENTRY_DSN", "last-value")
    with pytest.raises(ValueError) as refused:
        _settings(monkeypatch, "staging")
    assert "first-value" not in str(refused.value) and "last-value" not in str(refused.value)


def test_staging_starts_with_a_collection_of_its_own(monkeypatch):
    assert _settings(monkeypatch, "staging", COLLECTION).qdrant_collection == COLLECTION


@pytest.mark.parametrize("environment", ["development", "test", "production"])
def test_other_environments_need_no_new_variable(monkeypatch, environment):
    assert _settings(monkeypatch, environment).qdrant_collection == "documents"


def test_the_app_process_does_not_start_on_staging_without_a_collection(tmp_path):
    """The real import uvicorn makes, away from any local .env file."""
    env = {**os.environ, "ENVIRONMENT": "staging", "OPENROUTER_API_KEY": "dummy", "PYTHONPATH": str(Path(__file__).parents[1])}
    env.pop("QDRANT_COLLECTION", None)
    started = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert started.returncode != 0
    assert "Set QDRANT_COLLECTION" in started.stderr
