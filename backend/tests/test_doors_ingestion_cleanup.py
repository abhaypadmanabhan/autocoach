"""Budget order, cleanup compensation, and independently guarded daily pieces."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import HTTPException
import pytest

from app.core import spend, uploads, shared_rate_limit
from app.services import ingestion, safe_files, daily_cleanup
from test_page_aware_ingestion import _Recorder, _pdf_with_pages, _local_ingestion


@pytest.fixture
def ingest(monkeypatch, tmp_path):
    pdf = _pdf_with_pages(['A real lesson about cells.'])
    db = _Recorder({'bytes':pdf,'row':{'id':'d','user_id':'u','file_path':'u/g/file.pdf','file_type':'pdf','file_size':len(pdf)}})
    monkeypatch.setattr(ingestion,'supabase_admin',db)
    _local_ingestion(monkeypatch,tmp_path,db)
    monkeypatch.setattr('app.services.concepts.extract_concepts',Mock())
    quiz = Mock()
    monkeypatch.setattr('app.services.session_manager.create_session',quiz)
    active = []
    events = []
    @contextmanager
    def reservation(*args):
        events.append('reserve')
        active.append(True)
        yield None
        active.pop()
    monkeypatch.setattr(spend,'reservation',reservation)
    def embed(texts):
        assert active
        events.append('embed')
        return [[0.]] * len(texts)
    monkeypatch.setattr(ingestion,'get_embeddings',embed)
    monkeypatch.setattr(ingestion,'store_vectors',lambda _d,chunks,_e,**kw: ['p'] * len(chunks))
    return db, events, quiz


def test_ingestion_reserves_before_embedding_and_never_creates_a_quiz(ingest):
    db, events, quiz = ingest
    ingestion.process_document('d')
    assert events == ['reserve','embed']
    assert db.updates[-1][1]['status'] == 'ready'
    quiz.assert_not_called()


def test_refused_reservation_marks_readable_failure_before_any_embedding(ingest, monkeypatch):
    db, events, quiz = ingest
    monkeypatch.setattr(spend,'reservation',Mock(side_effect=spend.SpendStopped('private')))
    with pytest.raises(spend.SpendStopped):
        ingestion.process_document('d')
    assert events == []
    assert db.updates[-1][1] == {'status':'failed','error_message':ingestion.BUDGET_MESSAGE}
    quiz.assert_not_called()


def test_chunk_budget_is_checked_before_any_model_or_vector_call(ingest, monkeypatch):
    db, events, _ = ingest
    monkeypatch.setattr(uploads,'chunks_room',Mock(side_effect=HTTPException(403, detail='storage_full')))
    ingestion.process_document('d')
    assert events == []
    assert db.updates[-1][1] == {'status':'failed','error_message':ingestion.CHUNKS_MESSAGE}


def test_child_timeout_becomes_a_clean_failed_document(ingest, monkeypatch):
    db, events, _ = ingest
    message = 'This file took too long to read. Try a smaller file.'
    monkeypatch.setattr(safe_files,'extract_isolated',Mock(side_effect=safe_files.FileRejected(message)))
    ingestion.process_document('d')
    assert events == []
    assert db.updates[-1][1] == {'status':'failed','error_message':message}


def test_chunk_insert_failure_removes_vectors(ingest, monkeypatch):
    db, _, _ = ingest
    original = db.table
    def table(name):
        query = original(name)
        if name == 'chunks':
            query.insert = Mock(side_effect=OSError('private'))
            query.delete = lambda: query
        return query
    monkeypatch.setattr(db,'table',table)
    cleanup = Mock()
    monkeypatch.setattr('app.core.qdrant.delete_document_vectors',cleanup)
    ingestion.process_document('d')
    cleanup.assert_called_once_with('d',user_id='u')
    assert db.updates[-1][1]['status'] == 'failed'


def test_expired_grant_files_are_removed(monkeypatch):
    monkeypatch.setattr(uploads,'expire',lambda: ['u/g/file.pdf'])
    remove = Mock()
    monkeypatch.setattr(daily_cleanup,'remove_objects',remove)
    daily_cleanup.expire_uploads()
    remove.assert_called_once_with('documents',['u/g/file.pdf'])


def test_orphan_sweep_preserves_live_documents_pending_grants_and_young_objects(monkeypatch):
    now = datetime.now(timezone.utc)
    older = (now-timedelta(days=2)).isoformat()
    younger = now.isoformat()
    def rows(table, **_filters):
        return [{'file_path':'live'}] if table == 'documents' else [{'file_path':'pending'}]
    monkeypatch.setattr(daily_cleanup,'rows',rows)
    from unittest.mock import MagicMock
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
    # 'orphan' was uploaded through a link this service issued and that has since expired.
    # 'before-links' has no link row at all: it was stored before upload links existed.
    issued = {'orphan': [{'status':'expired','expires_at':older}], 'before-links': []}
    db.table.return_value.select.return_value.eq.side_effect = lambda _column, path: MagicMock(**{
        'execute.return_value.data': issued.get(path, []), 'limit.return_value.execute.return_value.data': []})
    monkeypatch.setattr(daily_cleanup,'supabase_admin',db)
    monkeypatch.setattr(daily_cleanup,'storage_files',lambda _bucket: [
        {'path':path,'created_at':older if path != 'young' else younger}
        for path in ['live','pending','orphan','young','before-links']])
    remove = Mock()
    monkeypatch.setattr(daily_cleanup,'remove_objects',remove)
    daily_cleanup.sweep_orphans()
    # Files from before upload links are never removed automatically: that deletion needs the owner's yes.
    remove.assert_called_once_with('documents',['orphan'])


def test_failed_daily_piece_does_not_stop_the_others(monkeypatch):
    monkeypatch.setattr(daily_cleanup,'repair_stale_documents',lambda: None)
    monkeypatch.setattr(shared_rate_limit,'check',lambda *_a: None)
    failed, healthy = Mock(side_effect=OSError()), Mock()
    monkeypatch.setattr(daily_cleanup,'PIECES',{'bad':failed,'good':healthy})
    monkeypatch.setattr(daily_cleanup,'retry_deletions',lambda **_kw: None)
    assert daily_cleanup.run_once() == {'unfinished_deletions':'ok','bad':'failed','good':'ok'}
    healthy.assert_called_once()


def test_completed_deletions_still_reconcile_late_spend(monkeypatch):
    monkeypatch.setattr(daily_cleanup,'rows',lambda table, **_kw:
        [{'user_id':'gone','completed_at':'earlier'}] if table == 'account_deletions' and 'since' in _kw else [])
    forget = Mock(return_value=0)
    resume = Mock()
    monkeypatch.setattr(spend,'forget',forget)
    monkeypatch.setattr(daily_cleanup,'resume_deletion',resume)
    external = Mock()
    monkeypatch.setattr(daily_cleanup,'cleanup_user_external',external)
    rate_cleanup = Mock()
    monkeypatch.setattr(daily_cleanup,'forget_write_window',rate_cleanup)
    daily_cleanup.retry_deletions()
    rate_cleanup.assert_called_once_with('gone')
    external.assert_called_once_with('gone')
    forget.assert_called_once_with('gone')
    resume.assert_not_called()


@pytest.mark.parametrize('kind',['budget','deleted'])
def test_ingestion_stop_is_the_same_object_and_no_model_is_called(ingest, monkeypatch, kind):
    db, events, quiz = ingest
    error = spend.SpendStopped('stop') if kind == 'budget' else HTTPException(401,detail='closed')
    monkeypatch.setattr(spend,'reservation',Mock(side_effect=error))
    with pytest.raises(type(error)) as caught:
        ingestion.process_document('d')
    assert caught.value is error
    assert events == []
    assert db.updates[-1][1]['status'] == 'failed'
    quiz.assert_not_called()
