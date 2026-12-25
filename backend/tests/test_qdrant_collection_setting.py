"""QDRANT_COLLECTION decides which vectors an environment reads and writes.

Staging shares the vector cluster with production, so one call that still
names the production collection would change or delete live vectors."""

import importlib.util
import sys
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
    staging.module.store_vectors("doc", [{"content": "c", "chunk_index": 0}], [[0.1]])
    staging.module.search_vectors([0.1], "doc")
    staging.module.delete_document_vectors("doc")

    calls = [(name, kwargs) for name, _args, kwargs in staging.client.mock_calls if name != "get_collections"]
    assert {name for name, _ in calls} == {
        "create_collection", "create_payload_index", "upsert", "query_points", "delete",
    }
    assert {kwargs["collection_name"] for _, kwargs in calls} == {COLLECTION}


def test_a_failed_upload_cleans_up_in_the_configured_collection(staging):
    staging.client.upsert.side_effect = RuntimeError("timeout")
    with pytest.raises(RuntimeError):
        staging.module.store_vectors("doc", [{"content": "c", "chunk_index": 0}], [[0.1]])
    assert staging.client.delete.call_args.kwargs["collection_name"] == COLLECTION


def test_the_health_probe_checks_the_configured_collection(staging):
    with patch.dict(sys.modules, {"app.core.qdrant": staging.module}):
        health = _load_fresh(health_module)

    status, _ = health._probe_qdrant()  # the cluster only has "documents"
    assert COLLECTION in status

    staging.client.get_collections.return_value = SimpleNamespace(
        collections=[SimpleNamespace(name=COLLECTION)]
    )
    assert health._probe_qdrant()[0] == "ok"


def test_the_collection_defaults_to_the_production_name(monkeypatch):
    monkeypatch.delenv("QDRANT_COLLECTION", raising=False)
    assert app.config.Settings(_env_file=None).qdrant_collection == "documents"
