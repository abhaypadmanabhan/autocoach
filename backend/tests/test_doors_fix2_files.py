"""Round-two parser and shared hosted-setting checks; actual child runs."""
import json
import logging
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.config import Settings
from app.observability import langfuse as obs
from app.services import extraction_child, safe_files, text_extraction, ingestion
from test_page_aware_ingestion import _Recorder, _local_ingestion


def test_r9_dynamic_library_path_reaches_child_but_planted_secret_does_not(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/local/parser-libraries")
    monkeypatch.setenv("DOORS_PARENT_SECRET", "private")
    real = subprocess.Popen
    def launch(_command, **kwargs):
        return real([sys.executable, "-c", "import os,json; print(json.dumps({'library':os.environ.get('LD_LIBRARY_PATH'),'secret':'DOORS_PARENT_SECRET' in os.environ}))"], **kwargs)
    monkeypatch.setattr(safe_files.subprocess, "Popen", launch)
    result = safe_files.run_child([], seconds=5, memory_bytes=805306368)
    assert result == {"library": "/local/parser-libraries", "secret": False}


def test_r10_one_child_per_worker_is_default():
    assert Settings(_env_file=None).extraction_children_limit == 1


@pytest.mark.parametrize("hosted", [True, False])
def test_hosted_file_decision_reads_shared_property(monkeypatch, hosted):
    monkeypatch.setattr(safe_files, "get_settings", lambda: SimpleNamespace(is_hosted=hosted, environment="development"))
    assert safe_files._is_hosted() is hosted


@pytest.mark.parametrize("environment,hosted,allowed", [("preview", True, False), ("development", True, False), ("test", False, True), ("staging", True, True)])
def test_trace_capture_uses_shared_hosted_property_with_exact_local_staging_exception(monkeypatch, environment, hosted, allowed):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    monkeypatch.setattr(obs, "get_settings", lambda: SimpleNamespace(environment=environment, is_hosted=hosted))
    assert obs._capture_text_allowed() is allowed
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "staging")
    assert not obs._capture_text_allowed()


def test_r11_child_reports_1500_page_truncation_and_ingestion_logs_it(monkeypatch, tmp_path, capsys, caplog):
    # Reviewer's 1,500-page case: 1,802 characters/page exhausts 2M at page 1,110.
    page = SimpleNamespace(extract_text=lambda: "a" * 1802)
    monkeypatch.setattr(text_extraction, "PdfReader", lambda *_a: SimpleNamespace(pages=[page] * 1500))
    monkeypatch.setattr(extraction_child.resource, "setrlimit", lambda *_a: None)
    monkeypatch.setattr(extraction_child.logging, "disable", lambda *_a: None)
    monkeypatch.setattr(sys, "argv", ["child", "805306368", "pdf", "source", json.dumps({"pdf_pages": 1500}), "local"])
    extraction_child.main()
    data = json.loads(capsys.readouterr().out)
    assert data["truncated"] is True and data["count"] == 1500 and len(data["units"]) == 1110
    db = _Recorder({"bytes": b"%PDF-1.7", "row": {"id": "d", "user_id": "u", "file_type": "pdf", "file_size": 8, "file_path": "u/g/f.pdf"}})
    monkeypatch.setattr(ingestion, "supabase_admin", db)
    _local_ingestion(monkeypatch, tmp_path, db)
    monkeypatch.setattr(safe_files, "run_child", lambda *_a, **_kw: data)
    monkeypatch.setattr(ingestion, "_extract_document_text", lambda kind, path: safe_files.extract_isolated(kind, path))
    monkeypatch.setattr(ingestion, "get_embeddings", lambda texts: [[0.]] * len(texts))
    monkeypatch.setattr(ingestion, "store_vectors", lambda _d, chunks, _e, **_kw: ["p"] * len(chunks))
    monkeypatch.setattr("app.services.concepts.extract_concepts", lambda *_a: None)
    # Remove overlap/chunk truncation as a second reason to log: only the child flag counts.
    monkeypatch.setattr(ingestion, "_chunk_document_text", lambda units: [{"content": "a lesson", "chunk_index": 0, "metadata": {"page": 1}}])
    with caplog.at_level(logging.WARNING): ingestion.process_document("d")
    assert db.updates[-1][1]["status"] == "ready"
    assert any("ingestion.truncated" in record.message for record in caplog.records)
