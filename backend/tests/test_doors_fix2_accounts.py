"""Round-two deletion interruption probes over disposable PostgreSQL."""
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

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


def _age(db, did, minutes):
    """Time passes: move the row's clocks back without firing the updated_at trigger."""
    query(db.url, "ALTER TABLE public.documents DISABLE TRIGGER documents_updated_at")
    query(db.url, "UPDATE public.documents SET updated_at=updated_at-%s*interval '1 minute', "
          "created_at=created_at-%s*interval '1 minute' WHERE id=%s", (minutes, minutes, did))
    query(db.url, "ALTER TABLE public.documents ENABLE TRIGGER documents_updated_at")


def _just_made(db, did, status):
    query(db.url, "ALTER TABLE public.documents DISABLE TRIGGER documents_updated_at")
    query(db.url, "UPDATE public.documents SET status=%s,error_message=NULL,created_at=now(),updated_at=now() WHERE id=%s", (status, did))
    query(db.url, "ALTER TABLE public.documents ENABLE TRIGGER documents_updated_at")


def _dead_worker_then_delete(world, monkeypatch):
    db, uid, did, *_ = world
    monkeypatch.setattr(daily_cleanup, "PIECES", {})
    _just_made(db, did, "processing")
    with pytest.raises(RuntimeError):
        accounts.delete_document_data(uid, accounts.rows("documents", id=did)[0])
    return db, uid, did


def _left(db, did):
    return query(db.url, "SELECT status FROM public.documents WHERE id=%s", (did,))


def test_r3_dead_workers_document_is_removed_although_two_hourly_jobs_keep_touching_it(world, monkeypatch):
    db, uid, did = _dead_worker_then_delete(world, monkeypatch)
    _age(db, did, 20)
    daily_cleanup.run_once()
    assert _left(db, did) == [("processing",)]  # under an hour old: its worker may still be writing
    for _ in range(3):
        _age(db, did, 30)
        daily_cleanup.run_once()
        if not _left(db, did):
            break
    assert not _left(db, did) and not db.vectors and not db.objects["documents"]


def test_r3_dead_workers_document_is_removed_although_the_student_presses_delete_again(world, monkeypatch):
    db, uid, did = _dead_worker_then_delete(world, monkeypatch)
    for _ in range(3):
        _age(db, did, 40)
        with pytest.raises(RuntimeError):
            accounts.delete_document_data(uid, accounts.rows("documents", id=did)[0])
        _age(db, did, 21)
        daily_cleanup.run_once()
        if not _left(db, did):
            break
    assert not _left(db, did)


def test_r3_finished_document_is_not_usable_after_a_failed_delete(world, monkeypatch):
    db, uid, did, *_ = world
    query(db.url, "UPDATE public.documents SET status='ready',error_message=NULL WHERE id=%s", (did,))
    monkeypatch.setattr(accounts, "remove_objects", Mock(side_effect=OSError("storage down")))
    with pytest.raises(OSError):
        accounts.delete_document_data(uid, accounts.rows("documents", id=did)[0])
    assert query(db.url, "SELECT status,error_message FROM public.documents WHERE id=%s", (did,)) == [("failed", "deletion_pending")]


def test_r3_a_registration_under_an_hour_old_is_left_waiting(world, monkeypatch):
    db, uid, did, *_ = world
    monkeypatch.setattr(daily_cleanup, "PIECES", {})
    _just_made(db, did, "pending")
    _age(db, did, 50)
    daily_cleanup.run_once()
    assert _left(db, did) == [("pending",)]
    _age(db, did, 15)
    daily_cleanup.run_once()
    assert _left(db, did) == [("failed",)]


def test_r3_old_document_with_a_live_worker_keeps_its_pointer_while_it_is_being_deleted(world, monkeypatch):
    db, uid, did, *_ = world
    monkeypatch.setattr(ingestion, "supabase_admin", db)
    monkeypatch.setattr(daily_cleanup, "PIECES", {})
    query(db.url, "ALTER TABLE public.documents DISABLE TRIGGER documents_updated_at")
    query(db.url, "UPDATE public.documents SET status='processing',error_message=NULL,"
          "created_at=now()-interval '61 minutes',updated_at=now()-interval '61 minutes' WHERE id=%s", (did,))
    query(db.url, "ALTER TABLE public.documents ENABLE TRIGGER documents_updated_at")
    # The worker has just come back from a wait and refreshed its row.
    assert ingestion._update_live_document(did, {"status": "processing"}, uid)
    with pytest.raises(RuntimeError):
        accounts.delete_document_data(uid, accounts.rows("documents", id=did)[0])
    daily_cleanup.run_once()
    assert query(db.url, "SELECT status,error_message FROM public.documents WHERE id=%s", (did,)) == [("processing", "deletion_pending")]


def test_r4_a_late_upload_of_a_deleted_account_is_swept_even_after_its_retries_ended(world, monkeypatch):
    db, uid, *_ = world
    gid = str(uuid4()); path = f"{uid}/{gid}/late.pdf"
    query(db.url, "INSERT INTO public.upload_grants(id,user_id,file_path,declared_bytes) VALUES (%s,%s,%s,1)", (gid, uid, path))
    assert accounts.request_deletion(uid, "old-token")["status"] == "deleted"
    assert query(db.url, "SELECT id FROM public.upload_grants WHERE file_path=%s", (path,)) == []
    # A link issued before the deletion is used after it, and storage is down for the week of retries.
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    query(db.url, "UPDATE public.account_deletions SET completed_at=now()-interval '8 days' WHERE user_id=%s", (uid,))
    db.objects["documents"][path] = old
    stranger = f"{uuid4()}/before-links.pdf"
    db.objects["documents"][stranger] = old
    retried = Mock()
    monkeypatch.setattr(daily_cleanup, "cleanup_user_external", retried)
    daily_cleanup.retry_deletions()
    assert uid not in [call.args[0] for call in retried.call_args_list]  # the week of retries is over
    daily_cleanup.sweep_orphans()
    assert path not in db.objects["documents"]
    assert stranger in db.objects["documents"]
