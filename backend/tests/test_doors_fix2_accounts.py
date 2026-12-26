"""Round-two deletion interruption probes over disposable PostgreSQL."""
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import account_data as accounts, daily_cleanup, ingestion
from test_doors_account_data import world, PgClient, PgQuery, assert_erased
from test_doors_fix1_database import _ingest
from test_stage2_database import database, query


def test_r5_deleted_during_processing_vector_failure_is_retried(world, monkeypatch):
    db, uid, did, *_ = world
    doc = accounts.rows("documents", id=did)[0]
    def during():
        # First vector delete sees no vectors; the ingestion upsert races it.
        monkeypatch.setattr(accounts, "delete_document_vectors", lambda *_a, **_kw: None)
        monkeypatch.setattr(accounts, "delete_legacy_document_vectors", lambda *_a, **_kw: None)
        try:
            accounts.delete_document_data(uid, doc)
        except RuntimeError:
            pass  # Processing must retain its durable deletion marker.
        monkeypatch.setattr("app.core.qdrant.delete_document_vectors", Mock(side_effect=OSError("vector store down")))
    db.vectors.clear()
    _ingest(world, monkeypatch, during)
    retained = query(db.url, "SELECT error_message FROM public.documents WHERE id=%s", (did,))
    assert retained == [("deletion_pending",)]
    monkeypatch.setattr(accounts, "delete_document_vectors", lambda d, **_kw: db.vectors.discard((uid, d)))
    daily_cleanup.retry_deletions(include_completed=False)
    assert not db.vectors
    assert query(db.url, "SELECT count(*) FROM public.documents WHERE id=%s", (did,)) == [(0,)]


def test_r6_signout_failure_still_bans_before_pending(world):
    db, uid, *_ = world
    db.fault = "sign_out"
    assert accounts.request_deletion(uid, "old-token")["status"] == "pending"
    assert db.banned
    assert accounts.rows("account_deletions", user_id=uid)[0]["last_error"] == "RuntimeError"
    daily_cleanup.retry_deletions(include_completed=False)
    assert_erased(db, uid)


def test_r7_permanent_deletion_failure_logs_identity_step_attempts_and_job_reports_count(world, monkeypatch, caplog):
    db, uid, *_ = world
    monkeypatch.setattr(accounts, "delete_user_vectors", Mock(side_effect=RuntimeError("PRIVATE_MATERIAL")))
    monkeypatch.setattr(daily_cleanup, "PIECES", {})
    assert accounts.request_deletion(uid, "old-token")["status"] == "pending"
    with caplog.at_level(logging.ERROR):
        for attempt in range(2, 5):
            outcome = daily_cleanup.run_once()
            assert outcome["unfinished_deletions"] == "pending"
            assert outcome["unfinished_deletions_count"] == 1
            assert any(r.getMessage() == f"user_id={uid} step=vectors attempts={attempt}" for r in caplog.records)
    assert "PRIVATE_MATERIAL" not in caplog.text


def test_r7_each_unfinished_record_counts_once_when_followup_bookkeeping_fails(world, monkeypatch):
    db, uid, *_ = world
    monkeypatch.setattr(accounts.spend, "forget", Mock(side_effect=ConnectionError("database unavailable")))
    assert accounts.request_deletion(uid, "old-token")["status"] == "pending"
    unfinished = accounts.rows("account_deletions", completed_at=None)
    assert daily_cleanup.retry_deletions(include_completed=False) == len(unfinished)


def test_r8_daily_completed_sweep_queries_only_last_seven_days(world, monkeypatch):
    db, uid, *_ = world
    assert accounts.request_deletion(uid, "old-token")["status"] == "deleted"
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    query(db.url, "UPDATE public.account_deletions SET completed_at=%s WHERE user_id=%s", (old, uid))
    seen = []
    monkeypatch.setattr(daily_cleanup, "cleanup_user_external", lambda owner: seen.append(owner))
    daily_cleanup.retry_deletions()
    assert uid not in seen
    query(db.url, "UPDATE public.account_deletions SET completed_at=now() WHERE user_id=%s", (uid,))
    daily_cleanup.retry_deletions()
    assert uid in seen


def test_r13_lost_insert_response_reads_durable_record_and_answers_pending(world, monkeypatch):
    db, uid, *_ = world
    original = db.table
    calls = []
    def table(name):
        q = original(name)
        execute = q.execute
        def run():
            result = execute()
            if name == "account_deletions":
                calls.append(q.op)
                if q.op == "insert": raise ConnectionError("insert answer lost")
            return result
        q.execute = run
        return q
    monkeypatch.setattr(db, "table", table)
    assert accounts.request_deletion(uid, "old-token")["status"] == "pending"
    assert calls[:3] == ["select", "insert", "select"]
    assert query(db.url, "SELECT count(*) FROM public.account_deletions WHERE user_id=%s", (uid,)) == [(1,)]


def test_r14_stale_worker_cannot_restore_paths_after_completion(world):
    db, uid, did, *_ = world
    assert accounts.request_deletion(uid, "old-token")["status"] == "deleted"
    accounts._save(uid, {"parts_done": {"documents": [{"id": did, "file_path": "private-filename.pdf"}]}, "last_error": "late"})
    record = accounts.rows("account_deletions", user_id=uid)[0]
    assert record["completed_at"] and record["parts_done"] == {} and record["last_error"] is None


def test_r5_crashed_ingestion_keeps_cleanup_pointer_until_hourly_recovery(world, monkeypatch):
    db, uid, did, *_ = world
    query(db.url, "UPDATE public.documents SET status='processing',error_message='deletion_pending' WHERE id=%s", (did,))
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return later
    monkeypatch.setattr(daily_cleanup, "datetime", Clock)
    monkeypatch.setattr(daily_cleanup, "PIECES", {})
    assert daily_cleanup.run_once()["unfinished_deletions"] == "ok"
    assert not db.vectors and not db.objects["documents"]
    assert query(db.url, "SELECT count(*) FROM public.documents WHERE id=%s", (did,)) == [(0,)]


def test_r5_worker_resuming_after_delete_cannot_begin_embedding(world, monkeypatch):
    from app.services import safe_files
    db, uid, did, *_ = world
    def extracted(*_args):
        doc = accounts.rows("documents", id=did)[0]
        with pytest.raises(RuntimeError): accounts.delete_document_data(uid, doc)
        return [{"text": "lesson", "metadata": {"page": 1}}], 1
    # Set up the same real DB pipeline without running it until the probe is installed.
    from contextlib import contextmanager, nullcontext
    @contextmanager
    def stored(*_args): yield "source", 1
    monkeypatch.setattr(ingestion, "supabase_admin", db)
    monkeypatch.setattr(safe_files, "stored_file", stored)
    monkeypatch.setattr(safe_files, "validate_content", lambda *_: None)
    monkeypatch.setattr(ingestion, "_extract_document_text", extracted)
    monkeypatch.setattr(ingestion, "get_embeddings", Mock())
    monkeypatch.setattr(ingestion, "store_vectors", Mock())
    monkeypatch.setattr("app.core.uploads.chunks_room", lambda *_: None)
    ingestion.process_document(did)
    ingestion.get_embeddings.assert_not_called()
    ingestion.store_vectors.assert_not_called()
    daily_cleanup.retry_deletions(include_completed=False)
    assert not db.vectors
