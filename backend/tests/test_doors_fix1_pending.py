"""A database outage after durable closure must preserve the pending answer."""
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.api.routes import me
from app.api.routes.documents import require_write_limit
from app.services import account_data as accounts

UID='aaaaaaaa-1111-4111-8111-111111111111'


@pytest.mark.parametrize('phase',['after_record','snapshot','sign_out','ban','spend','vectors','storage','rows','auth','rate','complete'])
def test_r16_database_failure_after_record_never_replaces_pending(monkeypatch,phase):
    state={'down':False,'journal':{},'recorded':False}
    def reached(step):
        if phase==step: state['down']=True
    class Query:
        def __init__(self,table): self.table,self.op,self.data=table,'select',None
        def __getattr__(self,name):
            def chain(*args,**kwargs):
                if name in {'insert','update','delete'}:
                    self.op=name; self.data=args[0] if args else None
                return self
            return chain
        def execute(self):
            if state['down']: raise ConnectionError('database gone')
            if self.table=='account_deletions':
                if self.op=='insert':
                    state['journal']={'user_id':UID,'parts_done':{},'attempts':0}; state['recorded']=True
                    reached('after_record')
                if self.op=='update':
                    if 'completed_at' in self.data:
                        reached('complete')
                        if state['down']: raise ConnectionError('database gone')
                    state['journal'].update(self.data)
                return SimpleNamespace(data=[dict(state['journal'])] if state['journal'] else [])
            if self.table=='documents' and self.op=='select': reached('snapshot')
            if self.table=='user_concept_mastery' and self.op=='delete': reached('rows')
            if self.table=='shared_rate_windows' and self.op=='delete': reached('rate')
            return SimpleNamespace(data=[])
    class Admin:
        def sign_out(self,*args,**kwargs): reached('sign_out')
        def update_user_by_id(self,*args,**kwargs): reached('ban')
        def delete_user(self,*args,**kwargs): reached('auth')
    class Bucket:
        def list(self,*args,**kwargs): reached('storage'); return []
        def remove(self,*args,**kwargs): return []
    db=SimpleNamespace(table=Query,auth=SimpleNamespace(admin=Admin()),storage=SimpleNamespace(from_=lambda _:Bucket()))
    monkeypatch.setattr(accounts,'supabase_admin',db)
    monkeypatch.setattr(accounts,'delete_user_vectors',lambda *_a,**_kw:reached('vectors'))
    monkeypatch.setattr(accounts.spend,'forget',lambda *_a: reached('spend') or 0)
    app=FastAPI(); app.include_router(me.router,prefix='/me')
    app.dependency_overrides[require_write_limit]=lambda: UUID(UID)
    response=TestClient(app,raise_server_exceptions=False).request('DELETE','/me',
        json={'confirm':'DELETE'},headers={'Authorization':'Bearer local-session'})
    expected=json.loads((Path(__file__).resolve().parents[2]/'ios/AutoCoachTests/Fixtures/api-stage2/me-delete.pending.response.json').read_text())
    assert state['recorded'] and state['down']
    assert response.status_code==200, response.text
    assert response.json()==expected
