"""Reviewer probes (scratch export only)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.core import uploads, limits, spend
from app.services import account_data as accounts, daily_cleanup, ingestion, safe_files
from test_stage2_database import database, query
from test_doors_account_data import PgClient, world, Storage

OLD = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()

def mkuser(url):
    uid = str(uuid4()); query(url, "INSERT INTO auth.users(id,email) VALUES (%s,%s)", (uid, uid + "@x.test")); return uid

def test_orphan_sweep_keeps_every_live_file_when_someone_deletes_during_it(database, monkeypatch):
    db = PgClient(database); uid = mkuser(database)
    query(database, "INSERT INTO public.documents(id,user_id,filename,file_path,file_type,file_size,status) SELECT gen_random_uuid(),%s,'n.pdf',%s||'/'||g||'/n.pdf','pdf',10,'ready' FROM generate_series(1,700) g", (uid, uid))
    live = {r[0] for r in query(database, "SELECT file_path FROM public.documents WHERE user_id=%s", (uid,))}
    for p in live: db.objects["documents"][p] = OLD
    for m in (accounts, daily_cleanup): monkeypatch.setattr(m, "supabase_admin", db)
    real = PgClient.table; seen = []
    def table(self, name):
        q = real(self, name); ex = q.execute
        def execute():
            r = ex()
            if name == "documents" and q.op == "select" and not seen:
                seen.append(1)   # another user deletes one document between page 1 and page 2
                gone = r.data[0]
                query(database, "DELETE FROM public.documents WHERE id=%s", (gone["id"],)); live.discard(gone["file_path"])
            return r
        q.execute = execute; return q
    monkeypatch.setattr(PgClient, "table", table)
    daily_cleanup.sweep_orphans()
    lost = live - set(db.objects["documents"])
    print("live files deleted:", len(lost)); assert not lost

@pytest.fixture
def ups(database, monkeypatch):
    db = PgClient(database)
    for m in (limits, uploads): pass
    monkeypatch.setattr(limits, "supabase_admin", db); return db

def _ingest(world, monkeypatch, during):
    db, uid, did, *_ = world
    query(db.url, "UPDATE public.documents SET status='pending' WHERE id=%s", (did,))
    query(db.url, "DELETE FROM public.chunks WHERE document_id=%s", (did,)); query(db.url, "DELETE FROM public.concepts WHERE document_id=%s", (did,))
    from contextlib import contextmanager, nullcontext
    @contextmanager
    def stored(*_a): yield "x", 1
    class Many:   # the lane's fake inserts one row; PostgREST takes a list
        def __init__(self, inner): self.inner = inner
        def table(self, name):
            q = self.inner.table(name)
            if name == "chunks":
                one = self.inner.table
                q.insert = lambda rows: SimpleNamespace(execute=lambda: [one("chunks").insert(r).execute() for r in rows])
            return q
    monkeypatch.setattr(ingestion, "supabase_admin", Many(db))
    monkeypatch.setattr(safe_files, "stored_file", stored); monkeypatch.setattr(safe_files, "validate_content", lambda *_a: None)
    monkeypatch.setattr(ingestion, "_extract_document_text", lambda *_a: ([{"text": "A lesson about cells.", "metadata": {"page": 1}}], 1))
    monkeypatch.setattr(uploads, "chunks_room", lambda *_a: None); monkeypatch.setattr(spend, "reservation", lambda *_a: nullcontext())
    monkeypatch.setattr(ingestion, "get_embeddings", lambda t: [[0.0]] * len(t))
    def store(d, chunks, e, **kw): db.vectors.add((uid, d)); return ["00000000-0000-4000-8000-000000000001"] * len(chunks)
    monkeypatch.setattr(ingestion, "store_vectors", store)
    monkeypatch.setattr("app.core.qdrant.delete_document_vectors", lambda d, **kw: db.vectors.discard((uid,d)))
    monkeypatch.setattr("app.services.concepts.extract_concepts", lambda *_a: during())
    ingestion.process_document(did)

def test_document_deleted_during_ingestion_stays_scheduled_for_removal(world, monkeypatch):
    db, uid, did, *_ = world
    def during():   # DELETE /documents/{id} while concepts are being read; Storage is down -> the student gets 503 "still being removed"
        doc = accounts.rows("documents", id=did)[0]
        db.table("documents").update({"status": "failed", "error_message": "deletion_pending"}).eq("id", did).execute()
        db.fault = "storage_remove"
        with pytest.raises(RuntimeError): accounts.delete_document_data(uid, doc)
    _ingest(world, monkeypatch, during)
    print("after ingestion:", query(db.url, "SELECT status,error_message FROM public.documents WHERE id=%s", (did,)))
    daily_cleanup.retry_deletions()
    assert query(db.url, "SELECT count(*) FROM public.documents WHERE id=%s", (did,)) == [(0,)]

def test_document_deleted_between_vectors_and_row_leaves_no_vectors(world, monkeypatch):
    """The delete route already removed vectors; ingestion stores new ones before the row goes."""
    db, uid, did, *_ = world
    doc = accounts.rows("documents", id=did)[0]
    monkeypatch.setattr(accounts, "delete_document_vectors", lambda *_a, **_k: None)   # ran a moment earlier, found nothing
    monkeypatch.setattr(accounts, "delete_legacy_document_vectors", lambda *_a, **_k: None)
    db.vectors.clear()
    _ingest(world, monkeypatch, lambda: accounts.delete_document_data(uid, doc))
    daily_cleanup.retry_deletions()
    print("left in the vector store:", db.vectors, "document rows:", query(db.url, "SELECT count(*) FROM public.documents WHERE id=%s", (did,)))
    assert not db.vectors


def test_backfill_pages_by_id_while_an_earlier_document_is_deleted(database,monkeypatch):
    import importlib.util
    from pathlib import Path
    import app.core.supabase as core
    db=PgClient(database); uid=mkuser(database)
    query(database,"INSERT INTO public.documents(id,user_id,filename,file_path,file_type,file_size,status) SELECT gen_random_uuid(),%s,'n.pdf',%s||'/'||g||'/n.pdf','pdf',10,'ready' FROM generate_series(1,700) g",(uid,uid))
    expected={r[0] for r in query(database,'SELECT id::text FROM public.documents WHERE user_id=%s',(uid,))}
    original=db.table; seen=[]
    def table(name):
        q=original(name); execute=q.execute
        def run():
            result=execute()
            if name=='documents' and not seen:
                seen.append(True); gone=result.data[0]['id']
                query(database,'DELETE FROM public.documents WHERE id=%s',(gone,)); expected.discard(gone)
            return result
        q.execute=run; return q
    monkeypatch.setattr(db,'table',table); monkeypatch.setattr(core,'supabase_admin',db)
    path=Path(__file__).resolve().parents[1]/'scripts/backfill_vector_owner.py'
    spec=importlib.util.spec_from_file_location('fix1_owner_backfill',path)
    script=importlib.util.module_from_spec(spec); spec.loader.exec_module(script)
    assert expected <= {row['id'] for row in script.document_owners()}


@pytest.mark.parametrize('kind',['document','grant'])
def test_orphan_candidate_is_rechecked_before_remove(database,monkeypatch,kind):
    db=PgClient(database); uid=mkuser(database); path=uid+'/grant/file.pdf'
    monkeypatch.setattr(accounts,'supabase_admin',db); monkeypatch.setattr(daily_cleanup,'supabase_admin',db)
    def listing(_bucket):
        if kind=='document':
            query(database,"INSERT INTO public.documents(user_id,filename,file_path,file_type,file_size,status) VALUES (%s,'f.pdf',%s,'pdf',10,'ready')",(uid,path))
        else:
            query(database,"INSERT INTO public.upload_grants(id,user_id,file_path,declared_bytes) VALUES (%s,%s,%s,10)",(str(uuid4()),uid,path))
        db.objects['documents'][path]=OLD
        return [{'path':path,'created_at':OLD}]
    monkeypatch.setattr(daily_cleanup,'storage_files',listing)
    daily_cleanup.sweep_orphans()
    assert path in db.objects['documents']


def test_completed_deletion_sweeps_late_vectors_and_files(world):
    db,uid,did,*_=world
    assert accounts.request_deletion(uid,'old-token')=={'status':'deleted'}
    db.vectors.add((uid,did)); db.objects['documents'][uid+'/late/file.pdf']=OLD
    daily_cleanup.retry_deletions()
    assert not db.vectors and not db.objects['documents']
