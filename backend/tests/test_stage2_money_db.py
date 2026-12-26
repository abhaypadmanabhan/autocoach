"""Route/reservation integration on the foundation's disposable PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from app.api.routes import sessions, xp
from app.api.routes.documents import get_user_id_from_token
from app.core import limits, shared_rate_limit, spend
from app.core.rate_limit import enforce_write_rate_limit
from app.main import app
from app.services import embeddings, llm, session_manager, usage
from tests.money_fakes import MoneyDatabase
from tests.test_stage2_database import database, query, user
from tests.test_stage2_money import settings
from tests.test_stage2_money_privacy import transport, FACT, QUESTION


class SqlTable:
    """The small PostgREST surface used here, backed by actual migrated tables."""
    def __init__(self, url, name):
        self.url, self.name = url, name
        self.filters, self.sort, self.maximum = [], None, None
        self.values, self.method = None, "select"
        self.columns = "*"

    def select(self, columns="*", **kw):
        self.columns = columns
        return self

    def eq(self, key, value):
        expression = sql.Identifier(key)
        if "->>" in key:
            column, field = key.split("->>", 1)
            expression = sql.SQL("{}->>{}").format(sql.Identifier(column), sql.Literal(field))
        self.filters.append((sql.SQL("{} = %s").format(expression), value))
        return self

    def is_(self, key, value):
        expression = sql.Identifier(key)
        if "->>" in key:
            column, field = key.split("->>", 1)
            expression = sql.SQL("{}->>{}").format(sql.Identifier(column), sql.Literal(field))
        assert value in {None, "null"}
        self.filters.append((sql.SQL("{} IS NULL").format(expression), None))
        return self

    @property
    def not_(self):
        return SimpleNamespace(is_=self._is_not)

    def _is_not(self, key, value):
        assert value in {None, "null"}
        self.filters.append((sql.SQL("{} IS NOT NULL").format(sql.Identifier(key)), None))
        return self

    def lt(self, key, value):
        self.filters.append((sql.SQL("{} < %s").format(sql.Identifier(key)), value))
        return self

    def in_(self, key, values):
        self.filters.append((sql.SQL("{} IN ({})").format(sql.Identifier(key),
            sql.SQL(",").join(sql.Literal(value) for value in values)), None))
        return self

    def order(self, key, desc=False):
        self.sort = sql.SQL(" ORDER BY {} {}").format(sql.Identifier(key), sql.SQL("DESC" if desc else "ASC"))
        return self

    def limit(self, amount):
        self.maximum = amount
        return self

    def insert(self, values):
        self.values, self.method = values, "insert"
        return self

    def upsert(self, values):
        # Mastery writes supply no primary key, so PostgREST inserts a fresh row.
        assert "id" not in values
        return self.insert(values)

    def update(self, values):
        self.values, self.method = values, "update"
        return self

    def delete(self):
        self.method = "delete"
        return self

    def execute(self):
        table = sql.SQL("public.{}").format(sql.Identifier(self.name))
        parameters = []
        where = sql.SQL("")
        if self.filters:
            where = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(term for term, _ in self.filters)
            parameters = [value for _, value in self.filters if value is not None]
        if self.method == "select":
            columns = sql.SQL("*") if self.columns == "*" else sql.SQL(",").join(
                sql.Identifier(column.strip()) for column in self.columns.split(","))
            statement = sql.SQL("SELECT {} FROM {}{}").format(columns, table, where)
            statement += self.sort or sql.SQL("")
            if self.maximum is not None:
                statement += sql.SQL(" LIMIT {}").format(sql.Literal(self.maximum))
            statement = sql.SQL("SELECT row_to_json(result) FROM ({}) result").format(statement)
        else:
            values = self.values or {}
            # concept_ids is uuid[], while the other structured values are jsonb.
            adapted = [Json(value) if isinstance(value, (dict, list)) and key != "concept_ids" else value
                       for key, value in values.items()]
            if self.method == "insert":
                statement = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(table,
                    sql.SQL(",").join(map(sql.Identifier, values)), sql.SQL(",").join(sql.SQL("%s::uuid[]") if key == "concept_ids" else sql.Placeholder() for key in values))
                parameters = adapted
            elif self.method == "update":
                assignments = sql.SQL(",").join((sql.SQL("{}=%s::uuid[]") if key == "concept_ids" else sql.SQL("{}=%s")).format(sql.Identifier(key)) for key in values)
                statement = sql.SQL("UPDATE {} SET {}{} RETURNING *").format(table, assignments, where)
                parameters = adapted + parameters
            else:
                statement = sql.SQL("DELETE FROM {}{} RETURNING *").format(table, where)
            statement = sql.SQL("WITH result AS ({}) SELECT row_to_json(result) FROM result").format(statement)
        return SimpleNamespace(data=[row[0] for row in query(self.url, statement, tuple(parameters))])


class SqlRpc:
    """Real wrapper RPCs execute in separate PostgreSQL transactions."""
    def __init__(self, url, tables):
        self.url, self.tables = url, tables

    def rpc(self, name, params):
        args = sql.SQL(",").join(sql.SQL("{} := %s").format(sql.Identifier(k)) for k in params)
        statement = sql.SQL("SELECT public.{}({})").format(sql.Identifier(name), args)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=query(self.url, statement, tuple(params.values()))[0][0]))

    def table(self, name):
        if name in {"quiz_sessions", "questions", "spend_reservations", "spend_draws"}:
            return SqlTable(self.url, name)
        return self.tables.table(name)


@pytest.fixture
def world(database, transport, monkeypatch):
    # Production mode makes a missing context fail closed even though the
    # vendor transport is local. No development allowance can hide a lost bind.
    monkeypatch.setattr(llm, "settings", settings(environment="production"))
    monkeypatch.setattr(embeddings, "settings", settings(environment="production"))
    query(database, "TRUNCATE public.spend_draws, public.spend_reservations, public.model_months")
    query(database, "UPDATE public.plan_limits SET value=15 WHERE plan='service' AND key='model_budget_usd_month'")
    uid, doc = user(database), str(uuid4())
    cid = str(uuid4())
    query(database, "INSERT INTO public.users(id) VALUES (%s)", (uid,))
    query(database, "INSERT INTO public.documents(id,user_id,filename,file_path,file_size,file_type,status) VALUES (%s,%s,'fixture.pdf','fixture.pdf',1,'pdf','ready')", (doc, uid))
    db = MoneyDatabase(users=[{"id": uid, "total_xp": 100, "plan_type": "free"}],
        documents=[{"id": doc, "user_id": uid, "status": "ready"}])
    adapter = SqlRpc(database, db)
    monkeypatch.setattr(limits, "supabase_admin", adapter)
    monkeypatch.setattr(limits, "get_settings", lambda: settings(environment="test"))
    monkeypatch.setattr(spend, "supabase_admin", adapter)
    limits._cache.clear()
    for module in (sessions, session_manager, usage, xp):
        monkeypatch.setattr(module, "supabase_admin", adapter)
    monkeypatch.setattr(session_manager, "get_settings", lambda: settings(environment="test"))
    monkeypatch.setattr(session_manager, "_select_next_concept", lambda *a, **k: {"id": cid, "concept_name": "Photosynthesis"})
    monkeypatch.setattr(session_manager, "get_document_concepts", lambda *a, **k: [{"id": cid, "is_core": True, "mastery_score": 0}])
    monkeypatch.setattr(session_manager, "_spawn_bg", lambda fn, *args: fn(*args))
    before = dict(app.dependency_overrides)
    app.dependency_overrides[get_user_id_from_token] = lambda: uid
    def records(name):
        if name == "quiz_sessions":
            return [row[0] for row in query(database, "SELECT row_to_json(s) FROM public.quiz_sessions s WHERE s.user_id=%s ORDER BY created_at", (uid,))]
        return [row[0] for row in query(database, "SELECT row_to_json(q) FROM public.questions q JOIN public.quiz_sessions s ON s.id=q.session_id WHERE s.user_id=%s ORDER BY question_number", (uid,))]
    yield SimpleNamespace(uid=uid, doc=doc, db=db, url=database, transport=transport, rows=records,
                          patch_question=lambda qid, **values: SqlTable(database, "questions").update(values).eq("id", qid).execute(),
                          start=lambda total=3: TestClient(app).post("/quiz/sessions/", json={"document_id": doc, "num_questions": total}))
    app.dependency_overrides = before


def test_ten_parallel_starts_exactly_five_models_only_for_successes(world):
    # First question has no solver and its dedup makes exactly one embedding.
    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(lambda _: world.start(), range(10)))
    assert sorted(r.status_code for r in responses) == [200] * 5 + [429] * 5
    assert len(world.rows("quiz_sessions")) == 5
    chats = [body for path, body in world.transport.calls if path.endswith("completions")]
    embeds = [body for path, body in world.transport.calls if path.endswith("embeddings")]
    assert len(chats) == len(embeds) == 5
    assert query(world.url, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s", (world.uid,)) == [(5,)]


def test_one_cent_refuses_start_refunds_count_and_saved_session_reads(world):
    started = world.start()
    assert started.status_code == 200, started.text
    sid = started.json()["session_id"]
    query(world.url, "UPDATE public.plan_limits SET value=0.01 WHERE plan='service' AND key='model_budget_usd_month'")
    calls = len(world.transport.calls)
    refused = world.start()
    assert refused.status_code == 503 and refused.json() == {"error": "spend_cap_reached"}
    assert len(world.transport.calls) == calls
    assert query(world.url, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s", (world.uid,)) == [(1,)]
    assert TestClient(app).get(f"/quiz/sessions/{sid}").status_code == 200


def test_question_limit_refuses_before_count_and_models(world):
    refused = world.start(11)
    assert refused.status_code == 400
    assert "10 questions" in refused.json()["detail"]
    assert not world.transport.calls
    assert query(world.url, "SELECT count(*) FROM public.user_daily_usage WHERE user_id=%s", (world.uid,)) == [(0,)]


@pytest.mark.parametrize("mode", ["standard", "review"])
def test_failed_start_crossing_midnight_refunds_the_counted_day(world, monkeypatch, mode):
    # The route captured yesterday; the foundation's clock now says today.
    monkeypatch.setattr(sessions, "_get_today_str", lambda: "2026-12-24")
    monkeypatch.setattr(limits, "_day", lambda: "2026-12-25")
    query(world.url, "UPDATE public.plan_limits SET value=0.01 WHERE plan='service' AND key='model_budget_usd_month'")
    if mode == "review":
        monkeypatch.setattr(sessions, "pick_review_document", lambda uid: (world.doc, [str(uuid4())]))
        response = TestClient(app).post("/quiz/sessions/", json={"mode": "review"})
        rows = query(world.url, "SELECT day::text,used FROM public.usage_counters WHERE user_id=%s AND key='review'", (world.uid,))
    else:
        response = world.start()
        rows = query(world.url, "SELECT date::text,quizzes_used FROM public.user_daily_usage WHERE user_id=%s", (world.uid,))
    assert response.status_code == 503
    assert not world.transport.calls
    assert rows == [("2026-12-24", 0)]


def test_reserved_quiz_generates_and_grades_when_month_is_full(world, monkeypatch):
    response = world.start(3)
    assert response.status_code == 200, response.text
    sid = response.json()["session_id"]
    spent, reserved, budget = query(world.url, "SELECT spent,reserved,budget FROM public.model_months")[0]
    spend.reserve(world.uid, "other", "takes-rest", str(budget-reserved))
    # Drive each real grading caller and model boundary; generation uses the real
    # generator on the same passages, with its checking and semantic dedup.
    for number in range(1, 4):
        q = next(q for q in world.rows("questions") if q["question_number"] == number)
        world.patch_question(q["id"], question_type="text_free", user_answer=FACT, status="answered")
        world.transport.replies.append('{"score":2,"rubric":["light energy"],"points_hit":["light energy"],"feedback":"Correct"}')
        # Solver requests after the grade need their own reply.
        world.transport.replies.extend([__import__('json').dumps({"questions": [QUESTION]}), '{"answer":"true"}'] * 2)
        session_manager.evaluate_answer_bg(sid, world.uid, q["id"])
        world.transport.replies.clear()
        assert next(row for row in world.rows("questions") if row["id"] == q["id"])["is_correct"] is True
    assert world.rows("quiz_sessions")[0]["status"] == "completed"
    assert query(world.url, "SELECT spent <= budget AND reserved <= budget FROM public.model_months") == [(True,)]
    assert query(world.url, "SELECT status FROM public.spend_reservations WHERE ref=%s", (sid,)) == [("closed",)]


def test_expired_quiz_can_reserve_again_generate_and_grade(world):
    started = world.start(3)
    sid = started.json()["session_id"]
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer=FACT, question_type="text_free")
    query(world.url, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 second' WHERE ref=%s", (sid,))
    world.transport.replies.extend(['{"score":2,"rubric":["light"],"points_hit":["light"],"feedback":"Correct"}',
                                   __import__('json').dumps({"questions": [QUESTION]}), '{"answer":"true"}'])
    session_manager.evaluate_answer_bg(sid, world.uid, first["id"])
    assert next(row for row in world.rows("questions") if row["id"] == first["id"])["is_correct"] is True
    assert query(world.url, "SELECT count(*) FROM public.spend_reservations WHERE ref=%s", (sid,)) == [(2,)]
    assert any(q["status"] == "ready" and q["question_number"] == 2 for q in world.rows("questions"))


def test_stale_grade_heals_in_new_thread_when_month_is_full(world, monkeypatch):
    sid = world.start(3).json()["session_id"]
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer=FACT, question_type="text_free",
                         answered_at="2000-01-01T00:00:00+00:00")
    reserved, budget = query(world.url, "SELECT reserved,budget FROM public.model_months")[0]
    spend.reserve(world.uid, "other", "takes-rest", str(budget-reserved))
    world.transport.replies.extend(['{"score":2,"rubric":["light"],"points_hit":["light"],"feedback":"Correct"}',
                                   __import__('json').dumps({"questions": [QUESTION]}), '{"answer":"true"}'])
    errors = []
    def spawn(fn, *args):
        def run():
            try:
                assert spend.current() is None
                fn(*args)
            except BaseException as error:
                errors.append(error)
        thread = Thread(target=run)
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive()
    monkeypatch.setattr(session_manager, "_spawn_bg", spawn)
    session_manager._heal_stale_eval(world.rows("quiz_sessions")[0], world.uid, world.rows("questions")[0])
    assert not errors
    assert world.rows("questions")[0]["is_correct"] is True
    assert spend.current() is None


def test_shared_write_window_across_two_app_instances(world):
    apps = [FastAPI(), FastAPI()]
    for instance in apps:
        instance.dependency_overrides[get_user_id_from_token] = lambda: world.uid
        instance.post("/write")(lambda uid=Depends(enforce_write_rate_limit): {"ok": True})
    clients = [TestClient(instance) for instance in apps]
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda n: clients[n % 2].post("/write").status_code, range(40)))
    assert results.count(200) == 30 and results.count(429) == 10


def test_parallel_xp_redeems_have_one_credit(world):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: TestClient(app).post("/xp/redeem"), range(2)))
    assert sum(result.status_code == 200 for result in results) == 1
    assert all(result.status_code in {200, 400, 409} for result in results)
    assert world.db.tables["users"][0]["total_xp"] == 0
    assert world.db.tables["user_daily_usage"][0]["extra_quizzes"] == 1


def test_generation_claim_uses_live_enum_and_persistent_attempts(world):
    sid = world.start().json()["session_id"]
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer="true", is_correct=True)
    calls = len(world.transport.calls)
    qid = session_manager._claim_generation_slot(sid, 2, world.uid)
    assert qid
    with ThreadPoolExecutor(max_workers=10) as pool:
        claims = list(pool.map(lambda _: session_manager._claim_generation_attempt(qid, sid, world.uid), range(10)))
    assert claims.count(1) == 1 and claims.count(None) == 9
    session_manager._mark_generation_failed(qid, 1, sid, world.uid)
    assert session_manager._claim_generation_attempt(qid, sid, world.uid) == 2
    session_manager._mark_generation_failed(qid, 2, sid, world.uid)
    assert session_manager._claim_generation_attempt(qid, sid, world.uid) is None
    assert session_manager._claim_generation_slot(sid, 2, world.uid) is None
    assert session_manager._claim_generation_attempt(qid, sid, str(uuid4())) is None
    assert len(world.transport.calls) == calls
    assert query(world.url, "SELECT generation_attempts,status FROM public.questions WHERE id=%s", (qid,)) == [(2, "failed")]


def test_parallel_slot_insert_cannot_create_extra_retry_allowances(world, monkeypatch):
    sid = world.start().json()["session_id"]
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer="true", is_correct=True)
    barrier = Barrier(10)
    execute = SqlTable.execute
    def simultaneous_insert(self):
        if self.name == "questions" and self.method == "insert" and self.values["question_number"] == 2:
            barrier.wait(timeout=10)
        return execute(self)
    monkeypatch.setattr(SqlTable, "execute", simultaneous_insert)
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: session_manager._claim_generation_slot(sid, 2, world.uid), range(10)))
    assert sum(result is not None for result in results) == 1
    assert query(world.url, "SELECT count(*) FROM public.questions WHERE session_id=%s AND question_number=2", (sid,)) == [(1,)]


def test_neutral_failure_is_written_once_in_postgres(world, monkeypatch):
    sid = world.start().json()["session_id"]
    question = world.rows("questions")[0]
    world.patch_question(question["id"], question_type="text_free", status="answered", user_answer=FACT)
    session = world.rows("quiz_sessions")[0]
    finalize = MagicMock(return_value={"session_complete": True})
    monkeypatch.setattr(session_manager, "_finalize_answer", finalize)
    # Reuse the same stale pre-write snapshot, as two workers can do.
    session_manager._fail_eval_closed(session, world.uid, question, {})
    session_manager._fail_eval_closed(session, world.uid, question, {})
    finalize.assert_called_once()
    stored = world.rows("questions")[0]
    assert stored["is_correct"] is False and stored["eval_result"]["failed"] is True
