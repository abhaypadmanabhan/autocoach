"""Deletion/export over real disposable Postgres and fake storage/auth/vectors."""
from collections import defaultdict
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from app.core import spend, shared_rate_limit
from app.services import account_data as accounts, daily_cleanup
from test_stage2_database import database, query

FIXTURES = Path(__file__).resolve().parents[2] / 'ios/AutoCoachTests/Fixtures/api-stage2'


class PgQuery:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.op, self.filters, self.bounds, self.data = 'select', {}, None, None
        self.predicates, self.ordering = [], []
    def select(self, *_a, **_kw): return self
    def eq(self, key, value):
        self.filters[key] = value
        return self
    def gt(self, key, value):
        self.predicates.append((key, '>', value)); return self
    def lt(self, key, value):
        self.predicates.append((key, '<', value)); return self
    def is_(self, key, value):
        assert value == 'null'
        self.predicates.append((key, 'IS', None)); return self
    def neq(self, key, value):
        self.predicates.append((key, '<>', value)); return self
    def order(self, key, desc=False):
        self.ordering.append((key, desc)); return self
    def limit(self, n): return self.range(0, n-1)
    def or_(self, expression):
        assert expression == 'error_message.is.null,error_message.neq.deletion_pending'
        self.predicates.append(('error_message', 'safe_error', 'deletion_pending')); return self
    def range(self, lo, hi):
        self.bounds = lo, hi; return self
    def insert(self, data):
        self.op, self.data = 'insert', data; return self
    def update(self, data):
        self.op, self.data = 'update', data; return self
    def delete(self):
        self.op = 'delete'; return self
    def execute(self):
        if self.op == 'delete' and self.table == 'user_concept_mastery': self.db.fail('rows')
        table = sql.Identifier('public', self.table)
        values = []
        if self.op == 'select':
            statement = sql.SQL('SELECT row_to_json(t) FROM {} t').format(table)
        elif self.op == 'insert':
            keys = list(self.data)
            statement = sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(table,
                sql.SQL(',').join(map(sql.Identifier, keys)), sql.SQL(',').join(sql.Placeholder() for _ in keys))
            values = [Json(self.data[k]) if isinstance(self.data[k], (dict, list)) else self.data[k] for k in keys]
        elif self.op == 'update':
            statement = sql.SQL('UPDATE {} SET {}').format(table, sql.SQL(',').join(sql.SQL('{}=%s').format(sql.Identifier(k)) for k in self.data))
            values = [Json(v) if isinstance(v, (dict, list)) else v for v in self.data.values()]
        else: statement = sql.SQL('DELETE FROM {}').format(table)
        clauses = [sql.SQL('{}=%s').format(sql.Identifier(k)) for k in self.filters]
        values.extend(self.filters.values())
        for key, operator, value in self.predicates:
            column = sql.Identifier(key)
            clauses.append(sql.SQL('({} IS NULL OR {} <> %s)').format(column,column)
                if operator == 'safe_error' else sql.SQL('{} {} %s').format(column,sql.SQL(operator)))
            values.append(value)
        if clauses: statement += sql.SQL(' WHERE ') + sql.SQL(' AND ').join(clauses)
        if self.ordering:
            statement += sql.SQL(' ORDER BY ') + sql.SQL(',').join(sql.SQL('{} {}').format(
                sql.Identifier(k),sql.SQL('DESC' if desc else 'ASC')) for k,desc in self.ordering)
        if self.bounds:
            lo, hi = self.bounds
            statement += sql.SQL(' LIMIT %s OFFSET %s'); values.extend([hi-lo+1,lo])
        if self.op != 'select': statement += sql.SQL(' RETURNING row_to_json({}.*)').format(sql.Identifier(self.table))
        with psycopg2.connect(self.db.url) as conn, conn.cursor() as cur:
            cur.execute(statement, values)
            data = [r[0] for r in cur.fetchall()] if cur.description else []
        return SimpleNamespace(data=data)


class PgClient:
    def __init__(self, url):
        self.url, self.fault = url, None
        self.objects = {'documents': {}, 'avatars': {}}
        self.vectors = set()
        self.banned = False
        self.auth = SimpleNamespace(admin=SimpleNamespace(update_user_by_id=Mock(side_effect=self.ban),
            sign_out=Mock(side_effect=self.signout), delete_user=Mock(side_effect=self.auth_delete),
            get_user_by_id=Mock(side_effect=self.auth_user)))
        self.storage = SimpleNamespace(from_=lambda bucket: Storage(self, bucket))
    def auth_user(self, uid):
        email = query(self.url, 'SELECT email FROM auth.users WHERE id=%s', (uid,))[0][0]
        return SimpleNamespace(user=SimpleNamespace(id=uid, email=email, created_at=datetime(2026, 11, 2, 9, tzinfo=timezone.utc),
            user_metadata={'full_name': 'Ada Student'}))
    def table(self, name): return PgQuery(self, name)
    def rpc(self, name, params):
        def execute():
            statement = sql.SQL('SELECT public.{}({})').format(sql.Identifier(name), sql.SQL(',').join(
                sql.SQL('{} => %s').format(sql.Identifier(k)) for k in params))
            return SimpleNamespace(data=query(self.url, statement, tuple(params.values()))[0][0])
        return SimpleNamespace(execute=execute)
    def fail(self, point):
        if self.fault == point:
            self.fault = None
            raise RuntimeError('private ' + point)
    def ban(self, *_a, **_kw):
        self.fail('sign_in')
        self.banned = True
    def signout(self, *_a, **_kw):
        from supabase_auth.errors import AuthApiError
        if self.banned:
            raise AuthApiError('User is banned',403,'user_banned')
        self.fail('sign_out')
    def auth_delete(self, uid):
        self.fail('auth')
        query(self.url, 'DELETE FROM auth.users WHERE id=%s', (uid,))


class Storage:
    def __init__(self, db, bucket): self.db, self.bucket = db, bucket
    def list(self, prefix, options):
        self.db.fail('storage')
        prefix = prefix.rstrip('/') + '/' if prefix else ''
        entries = {}
        for path, created in self.db.objects[self.bucket].items():
            if path.startswith(prefix):
                relative = path[len(prefix):]
                name = relative.split('/')[0]
                entries[name] = {'name': name, 'id': None if '/' in relative else path,
                    'metadata': None if '/' in relative else {'size': 1}, 'created_at': created}
        ordered = [entries[k] for k in sorted(entries)]
        return ordered[options['offset']:options['offset'] + options['limit']]
    def remove(self, paths):
        self.db.fail('storage_remove')
        for path in paths: self.db.objects[self.bucket].pop(path, None)


@pytest.fixture
def world(database, monkeypatch):
    db = PgClient(database)
    uid, did, cid, sid = [str(uuid4()) for _ in range(4)]
    query(database, 'INSERT INTO auth.users(id,email) VALUES (%s,%s)', (uid, f'{uid}@example.com'))
    example = json.loads((FIXTURES / 'me-export.response.json').read_text())
    example['user']['email'] = f'{uid}@example.com'
    db.table('users').insert({**example['user'], 'id': uid}).execute()
    db.table('user_onboarding').insert({'user_id': uid, **example['onboarding'], 'learning_topics': {'topics': ['biology']}}).execute()
    doc = dict(example['documents'][0]); concept = doc.pop('concepts')[0]
    db.table('documents').insert({**doc, 'id': did, 'user_id': uid, 'file_path': f'{uid}/grant/file.pdf'}).execute()
    db.table('chunks').insert({'document_id': did, 'content': 'private source', 'chunk_index': 0}).execute()
    db.table('concepts').insert({**{k: v for k, v in concept.items() if k in {'concept_name','concept_description','importance'}}, 'id': cid, 'document_id': did}).execute()
    db.table('user_concept_mastery').insert({**{k: v for k, v in concept.items() if k in {'mastery_score','times_tested','times_correct','last_tested_at'}}, 'user_id': uid, 'concept_id': cid}).execute()
    session = dict(example['sessions'][0]); questions = session.pop('questions')
    db.table('quiz_sessions').insert({**session, 'id': sid, 'document_id': did, 'user_id': uid}).execute()
    for q in questions: db.table('questions').insert({**q, 'session_id': sid}).execute()
    for row in example['daily_usage']: db.table('user_daily_usage').insert({'user_id': uid, **row}).execute()
    db.table('upload_consents').insert({'user_id': uid}).execute()
    db.table('usage_counters').insert({'user_id': uid, 'key': 'search', 'day': '2026-12-20', 'used': 3}).execute()
    db.objects['documents'][f'{uid}/grant/file.pdf'] = '2026-12-01T00:00:00+00:00'
    db.objects['avatars'][f'{uid}/avatar.png'] = '2026-12-01T00:00:00+00:00'
    db.vectors.update({(uid, did), ('legacy', did)})
    def owner_delete(owner):
        db.fail('vectors')
        db.vectors.difference_update({p for p in db.vectors if p[0] == owner})
    def doc_delete(document_id, *, user_id): db.vectors.discard((user_id, document_id))
    def legacy_delete(document_id, *, user_id): db.vectors.discard(('legacy', document_id))
    for module in (accounts, daily_cleanup, spend): monkeypatch.setattr(module, 'supabase_admin', db)
    monkeypatch.setattr(accounts, 'delete_user_vectors', owner_delete)
    monkeypatch.setattr(accounts, 'delete_document_vectors', doc_delete)
    monkeypatch.setattr(accounts, 'delete_legacy_document_vectors', legacy_delete)
    return db, uid, did, sid, example


def test_export_matches_contract_and_hides_ungraded_key(world):
    db, uid, did, sid, expected = world
    exported = accounts.export_account(uid)
    expected['user']['id'] = uid
    expected['onboarding']['learning_topics'] = {'topics': ['biology']}
    expected['documents'][0]['id'] = did
    expected['documents'][0]['concepts'][0]['id'] = exported['documents'][0]['concepts'][0]['id']
    expected['sessions'][0].update(id=sid, document_id=did)
    expected['exported_at'] = exported['exported_at']
    assert exported == expected
    db.table('questions').insert({'session_id': sid, 'question_number': 2, 'question_type': 'text_free',
        'question_text': 'pending question', 'correct_answer': 'private key', 'explanation': 'private answer'}).execute()
    pending = next(q for q in accounts.export_account(uid)['sessions'][0]['questions'] if q['question_number'] == 2)
    assert pending['correct_answer'] is None and pending['explanation'] is None


def assert_erased(db, uid):
    assert query(db.url, 'SELECT count(*) FROM auth.users WHERE id=%s', (uid,)) == [(0,)]
    for table, field in [('users','id'), ('documents','user_id'), ('quiz_sessions','user_id'),
            ('user_concept_mastery','user_id'), ('user_daily_usage','user_id'), ('user_onboarding','user_id'),
            ('usage_counters','user_id'), ('upload_grants','user_id'), ('upload_consents','user_id'), ('spend_reservations','user_id')]:
        assert query(db.url, sql.SQL('SELECT count(*) FROM public.{} WHERE {}=%s').format(sql.Identifier(table), sql.Identifier(field)), (uid,)) == [(0,)], table
    for bucket in ('documents', 'avatars'): assert not any(p.startswith(uid + '/') for p in db.objects[bucket])
    assert not db.vectors
    assert accounts.rows('account_deletions', user_id=uid)[0]['completed_at']
    assert accounts.rows('account_deletions', user_id=uid)[0]['parts_done'] == {}
    db.auth.admin.delete_user.assert_called_with(uid)


def test_delete_erases_rows_files_vectors_auth_and_is_repeat_safe(world):
    db, uid, did, sid, _ = world
    assert accounts.request_deletion(uid, 'old-token') == {'status': 'deleted'}
    db.auth.admin.sign_out.assert_called_once_with('old-token', scope='global')
    assert_erased(db, uid)
    assert accounts.resume_deletion(uid) == {'status': 'deleted'}
    assert query(db.url, 'SELECT count(*) FROM public.chunks WHERE document_id=%s', (did,)) == [(0,)]
    assert query(db.url, 'SELECT count(*) FROM public.questions WHERE session_id=%s', (sid,)) == [(0,)]


@pytest.mark.parametrize('step', ['sign_in','sign_out','vectors','storage','storage_remove','rows','auth'])
def test_failed_step_is_pending_and_daily_retry_finishes(world, step):
    db, uid, *_ = world
    db.fault = step
    assert accounts.request_deletion(uid, 'old-token') == json.loads((FIXTURES / 'me-delete.pending.response.json').read_text())
    record = accounts.rows('account_deletions', user_id=uid)[0]
    assert record['attempts'] == 1 and 'private' not in record['last_error']
    daily_cleanup.retry_deletions()
    assert_erased(db, uid)


def test_open_spend_waits_then_cleans_external_state(world, monkeypatch):
    db, uid, *_ = world
    monkeypatch.setattr(spend, 'forget', Mock(side_effect=[1, 1, 0, 0]))
    assert accounts.request_deletion(uid, 'old-token')['status'] == 'pending'
    assert db.vectors
    assert accounts.resume_deletion(uid)['status'] == 'deleted'
    assert_erased(db, uid)


def test_delete_retries_database_deadlock_only():
    class Deadlock(Exception): code = '40P01'
    operation = Mock(side_effect=[Deadlock(), True])
    assert accounts._retry_transaction(operation) is True and operation.call_count == 2
    operation = Mock(side_effect=OSError('not a rolled-back transaction'))
    with pytest.raises(OSError): accounts._retry_transaction(operation)
    assert operation.call_count == 1


def test_storage_deletion_paginates_without_offset_shift(world, monkeypatch):
    db, uid, *_ = world
    monkeypatch.setattr(accounts, 'PAGE', 2)
    for index in range(7): db.objects['documents'][f'{uid}/folder/{index}.pdf'] = '2026-12-01T00:00:00+00:00'
    assert len(accounts.storage_files('documents', uid)) == 8
    assert accounts.request_deletion(uid, 'old-token')['status'] == 'deleted'
    assert_erased(db, uid)


def test_two_daily_instances_claim_each_piece_once(database, monkeypatch):
    db = PgClient(database)
    monkeypatch.setattr(accounts, 'supabase_admin', db)
    monkeypatch.setattr(shared_rate_limit, '_rpc', lambda name, params: db.rpc(name, params).execute().data)
    counts = defaultdict(int)
    from threading import Lock
    lock = Lock()
    def piece(name):
        with lock: counts[name] += 1
    names = ['uploads','orphans','deletions','spend','rates']
    monkeypatch.setattr(daily_cleanup, 'PIECES', {n: lambda name=n: piece(name) for n in names})
    with ThreadPoolExecutor(max_workers=2) as pool: list(pool.map(lambda _: daily_cleanup.run_once(), range(2)))
    assert dict(counts) == dict.fromkeys(names, 1)


def test_delete_erases_own_write_window_and_keeps_other_users_window(world):
    db, uid, *_ = world
    other = str(uuid4())
    for owner in (uid, other):
        query(db.url, "INSERT INTO public.shared_rate_windows(key,started_at,hits,window_seconds) VALUES (%s,now(),1,60)", (f'write:{owner}',))
    assert accounts.request_deletion(uid, 'old-token') == {'status':'deleted'}
    assert query(db.url, 'SELECT count(*) FROM public.shared_rate_windows WHERE key=%s', (f'write:{uid}',)) == [(0,)]
    assert query(db.url, 'SELECT count(*) FROM public.shared_rate_windows WHERE key=%s', (f'write:{other}',)) == [(1,)]


def test_daily_retry_erases_a_late_write_window_for_completed_deletion(world):
    db, uid, *_ = world
    assert accounts.request_deletion(uid, 'old-token') == {'status':'deleted'}
    query(db.url, "INSERT INTO public.shared_rate_windows(key,started_at,hits,window_seconds) VALUES (%s,now(),1,60)", (f'write:{uid}',))
    daily_cleanup.retry_deletions()
    assert query(db.url, 'SELECT count(*) FROM public.shared_rate_windows WHERE key=%s', (f'write:{uid}',)) == [(0,)]


def test_export_takes_email_name_and_join_date_from_the_sign_in_record_when_there_is_no_profile_row(world):
    db, uid, *_ = world
    query(db.url, 'DELETE FROM public.users WHERE id=%s', (uid,))
    user = accounts.export_account(uid)['user']
    assert user == {'id': uid, 'email': f'{uid}@example.com', 'full_name': 'Ada Student', 'plan_type': 'free',
                    'total_xp': 0, 'created_at': '2026-11-02T09:00:00+00:00'}
    db.auth.admin.get_user_by_id.assert_called_once_with(uid)


def test_export_fills_only_the_missing_profile_fields_and_survives_a_sign_in_service_outage(world):
    db, uid, *_ = world
    query(db.url, 'UPDATE public.users SET email=NULL, full_name=NULL WHERE id=%s', (uid,))
    user = accounts.export_account(uid)['user']
    assert (user['email'], user['full_name']) == (f'{uid}@example.com', 'Ada Student')
    assert user['created_at'] != '2026-11-02T09:00:00+00:00' and user['plan_type'] == 'free'
    db.auth.admin.get_user_by_id.side_effect = RuntimeError('sign-in service down')
    assert accounts.export_account(uid)['user']['email'] is None


def test_export_of_a_complete_profile_does_not_read_the_sign_in_record(world):
    db, uid, *_ = world
    query(db.url, "UPDATE public.users SET full_name='Ada' WHERE id=%s", (uid,))
    accounts.export_account(uid)
    db.auth.admin.get_user_by_id.assert_not_called()
