"""Final review regressions on local PostgreSQL and intercepted SDK HTTP."""
import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

from app.core import spend
from app.main import app
from app.services import answer_evaluator, embeddings, llm, quiz_generator, session_manager as sm
from tests.test_stage2_database import database, query
from tests.test_stage2_money import settings
from tests.test_stage2_money_db import world, SqlTable
from tests.test_stage2_money_privacy import transport, QUESTION
from tests.test_money_fix1 import paid, sdk

REAL_PICKER = sm._select_next_concept

ZH = "光合作用在叶绿体内把光能转化为化学能，叶绿素主要吸收红光和蓝光，并把水分解为氧气、质子和电子。"
RU = "Фотосинтез превращает свет в химическую энергию внутри хлоропласта, где хлорофилл поглощает красный и синий свет. "


def pending(world):
    sid = world.start(3).json()["session_id"]
    question = world.rows("questions")[0]
    world.patch_question(question["id"], question_type="text_free", status="answered", user_answer="a good answer")
    return sid, question["id"]


def row(world, qid):
    return next(q for q in world.rows("questions") if q["id"] == qid)


def stale_retry(world, sid, qid):
    world.patch_question(qid, answered_at="2000-01-01T00:00:00Z")
    sm._heal_stale_eval(world.rows("quiz_sessions")[0], world.uid, row(world, qid))


@pytest.mark.parametrize("fact", [ZH, RU], ids=["Chinese", "Russian"])
def test_non_english_quiz_delivers_first_and_second_question(world, monkeypatch, fact):
    text = (fact * 30)[:1000]
    question = dict(QUESTION, question_text="Photosynthesis: " + fact[:20], explanation=fact, source_quote=fact)
    def passages(*args, **kwargs):
        embeddings.get_embeddings([fact[:10]])
        return [{"id": str(i), "chunk_index": i, "content": text, "metadata": {}} for i in range(12)]
    monkeypatch.setattr(quiz_generator, "retrieve_for_concept", passages)
    world.transport.replies[:] = [json.dumps({"questions": [question]}), json.dumps({"questions": [question]}), '{"answer":"true"}']
    response = world.start(2)
    assert response.status_code == 200, response.text
    sid = response.json()["session_id"]
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer="true", is_correct=True)
    sm.generate_next_question_bg(sid, world.uid)
    assert [(q["question_number"], q["status"]) for q in world.rows("questions")] == [(1, "answered"), (2, "ready")]
    prompts = [llm.token_bound("".join(message["content"] for message in body["messages"])) + 16
               for path, body in world.transport.calls if path.endswith("completions")]
    assert 20_000 < max(prompts) < 50_000


@pytest.mark.parametrize("feature,timeout", [("quiz", 20), ("ingestion", 180)])
@pytest.mark.parametrize("embedding", [False, True])
def test_timeout_follows_feature(paid, monkeypatch, feature, timeout, embedding):
    paid.feature = feature
    _, made = sdk(monkeypatch, (200, 0))
    if embedding:
        embeddings.get_embeddings(["concept"])
    else:
        llm.call_kimi("system", "concepts", max_tokens=12_000)
    assert made[0]["timeout"] == timeout
    if feature == "quiz":
        assert timeout < llm.settings.generation_stale_ttl_seconds


def mastery(world, monkeypatch, qid):
    cid = str(uuid4())
    query(world.url, "INSERT INTO public.concepts(id,document_id,concept_name) VALUES (%s,%s,'Light')", (cid, world.doc))
    query(world.url, "INSERT INTO public.user_concept_mastery(user_id,concept_id,mastery_score,times_tested,times_correct) VALUES (%s,%s,80,5,4)", (world.uid, cid))
    world.patch_question(qid, concept_ids=[cid])
    inner = sm.supabase_admin
    monkeypatch.setattr(sm, "supabase_admin", SimpleNamespace(table=lambda name: SqlTable(world.url, name) if name == "user_concept_mastery" else inner.table(name)))
    snapshot = lambda: query(world.url, "SELECT mastery_score,times_tested,times_correct FROM public.user_concept_mastery WHERE user_id=%s AND concept_id=%s ORDER BY id", (world.uid, cid))
    return snapshot


def test_provider_outage_stays_pending_then_ends_neutral_without_mastery_change(world, monkeypatch):
    sid, qid = pending(world)
    snapshot = mastery(world, monkeypatch, qid)
    before = snapshot()
    monkeypatch.setattr(sm, "generate_next_question_bg", lambda *args: None)
    world.transport.replies[:] = [None] * 20
    sm.evaluate_answer_bg(sid, world.uid, qid)
    assert row(world, qid)["is_correct"] is None
    assert snapshot() == before
    for _ in range(2):
        stale_retry(world, sid, qid)
        assert row(world, qid)["is_correct"] is None
    stale_retry(world, sid, qid)
    stored = row(world, qid)
    assert stored["is_correct"] is False and stored["eval_result"]["failed"]
    assert snapshot() == before


@pytest.mark.parametrize("response", ["", "not json", "raise"])
def test_all_unavailable_grades_carry_a_marker(monkeypatch, response):
    monkeypatch.setattr(answer_evaluator, "_grading_passages", lambda *args: [])
    def fail(*args, **kwargs):
        if response == "raise":
            raise RuntimeError("controlled failure")
        return response
    monkeypatch.setattr(answer_evaluator, "call_kimi", fail)
    monkeypatch.setattr(answer_evaluator, "call_openai", fail)
    assert answer_evaluator.evaluate_free_text("answer", "key", "question").get("ungraded") is True


@pytest.mark.parametrize("rpc", ["stage2_spend_reserve", "stage2_spend_draw"])
def test_grading_database_fault_leaves_pending_and_retry_can_grade(world, monkeypatch, rpc):
    sid, qid = pending(world)
    inner = spend.supabase_admin
    calls = 0
    class Blip:
        def table(self, name):
            return inner.table(name)
        def rpc(self, name, params):
            nonlocal calls
            if name == rpc and calls == 0:
                calls += 1
                raise httpx.ReadTimeout("private row")
            return inner.rpc(name, params)
    monkeypatch.setattr(spend, "supabase_admin", Blip())
    monkeypatch.setattr(sm, "generate_next_question_bg", lambda *args: None)
    sm.evaluate_answer_bg(sid, world.uid, qid)
    assert row(world, qid)["is_correct"] is None
    world.transport.replies[:] = ['{"score":2,"rubric":["light"],"points_hit":["light"],"feedback":"Correct"}']
    stale_retry(world, sid, qid)
    assert row(world, qid)["is_correct"] is True


def test_closed_grading_hold_waits_for_room_then_reserves_again(world, monkeypatch):
    sid, qid = pending(world)
    query(world.url, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 second' WHERE ref=%s", (sid,))
    spend.release_expired()
    reserved, budget = query(world.url, "SELECT reserved,budget FROM public.model_months")[0]
    other = spend.reserve(world.uid, "other", "rest", budget-reserved)
    monkeypatch.setattr(sm, "generate_next_question_bg", lambda *args: None)
    sm.evaluate_answer_bg(sid, world.uid, qid)
    assert row(world, qid)["is_correct"] is None
    other.close()
    world.transport.replies[:] = ['{"score":2,"rubric":["light"],"points_hit":["light"],"feedback":"Correct"}']
    stale_retry(world, sid, qid)
    assert row(world, qid)["is_correct"] is True
    assert query(world.url, "SELECT count(*) FROM public.spend_reservations WHERE ref=%s", (sid,)) == [(2,)]


def test_closed_during_grade_is_pending_and_own_used_up_hold_is_terminal(world, monkeypatch):
    sid, qid = pending(world)
    def close_before_grade(**kwargs):
        spend.current().close()
        llm.call_kimi("system", "grade")
    monkeypatch.setattr(sm, "evaluate_answer", close_before_grade)
    sm.evaluate_answer_bg(sid, world.uid, qid)
    assert row(world, qid)["is_correct"] is None
    def exhaust_before_grade(**kwargs):
        item = spend.current()
        item.draw(item.reserved)
        item.settle(item.reserved)
        llm.call_kimi("system", "grade")
    monkeypatch.setattr(sm, "evaluate_answer", exhaust_before_grade)
    monkeypatch.setattr(sm, "_spawn_bg", lambda *args: None)
    sm.evaluate_answer_bg(sid, world.uid, qid)
    assert row(world, qid)["eval_result"]["failed"] is True


def test_full_month_grading_stale_retries_end_ungraded(world, monkeypatch):
    sid, qid = pending(world)
    monkeypatch.setattr(spend, "reserve", MagicMock(side_effect=spend.SpendStopped("full")))
    monkeypatch.setattr(sm, "generate_next_question_bg", lambda *args: None)
    sm.evaluate_answer_bg(sid, world.uid, qid)
    assert row(world, qid)["is_correct"] is None
    for _ in range(3):
        stale_retry(world, sid, qid)
    assert row(world, qid)["eval_result"]["failed"]


def test_ungraded_history_never_boosts_a_mistake_or_breaks_a_streak(world, monkeypatch):
    sid = world.start(10).json()["session_id"]
    a, b = str(uuid4()), str(uuid4())
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer="true", is_correct=True, concept_ids=[a])
    for number, correct, failed in [(2, True, False), (3, True, False), (4, False, True)]:
        SqlTable(world.url, "questions").insert({"id": str(uuid4()), "session_id": sid, "question_number": number,
            "question_type": "text_tf", "question_text": "Q", "correct_answer": "true", "status": "answered",
            "user_answer": "true", "is_correct": correct, "concept_ids": [a], "eval_result": {"failed": failed}}).execute()
    for number in (5, 6, 7):
        SqlTable(world.url, "questions").insert({"id": str(uuid4()), "session_id": sid, "question_number": number,
            "question_type": "text_tf", "question_text": "Q", "correct_answer": "true", "status": "answered",
            "user_answer": "true", "is_correct": True, "concept_ids": [str(uuid4())]}).execute()
    history = sm._get_session_question_history(sid, world.uid)
    assert history[3]["is_correct"] is None
    concept = lambda cid: {"id": cid, "is_core": True, "mastery_score": 50, "importance_score": 3}
    monkeypatch.setattr(sm, "get_document_concepts", lambda *args: [concept(a), concept(b)])
    monkeypatch.setattr(sm.random, "random", lambda: .99)
    choose = MagicMock(side_effect=lambda values, **kwargs: values[:1])
    monkeypatch.setattr(sm.random, "choices", choose)
    # Call the real picker; the fixture intentionally substitutes it for other tests.
    assert REAL_PICKER(sid, world.uid, world.doc)["id"] == b
    # With fewer preceding corrects, the neutral answer must not earn a mistake boost.
    for q in history[:2]:
        world.patch_question(q["id"], concept_ids=[])
    REAL_PICKER(sid, world.uid, world.doc)
    assert choose.call_args.kwargs["weights"] == [150, 150]


@pytest.mark.parametrize("status", [402, 429])
def test_zero_settled_refused_starts_are_refunded(world, monkeypatch, status):
    def factory(**kwargs):
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json={"error": {"message": "refused"}}))))
    monkeypatch.setattr(llm, "OpenAI", factory)
    assert [world.start(1).status_code for _ in range(6)] == [500] * 6
    assert query(world.url, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s", (world.uid,)) == [(0,)]
    assert query(world.url, "SELECT spent FROM public.model_months")[0][0] == 0


def test_paid_and_unsettled_draws_keep_start_count_but_zero_settlement_does_not(world):
    with spend.reservation(world.uid, "quiz", "accounting", .02, close_on_exit=False) as item:
        assert not sm.start_drew_money(world.uid, "accounting")
        item.draw(.001)
        assert sm.start_drew_money(world.uid, "accounting")
        item.settle(0)
        assert not sm.start_drew_money(world.uid, "accounting")
        item.draw(.001)
        item.settle(.0001)
        assert sm.start_drew_money(world.uid, "accounting")


@pytest.mark.parametrize("fault", ["full_month", "slot", "end"])
def test_route_background_fault_is_contained_without_exception_text(world, monkeypatch, caplog, fault):
    sid = world.start(3).json()["session_id"]
    qid = world.rows("questions")[0]["id"]
    marker = "PRIVATE_ANSWER_BACKGROUND_FAILURE"
    if fault == "full_month":
        monkeypatch.setattr(spend, "reserve", MagicMock(side_effect=spend.SpendStopped(marker)))
    else:
        target = "_claim_generation_slot" if fault == "slot" else "_end_no_question"
        monkeypatch.setattr(sm, target, MagicMock(side_effect=RuntimeError(marker)))
        if fault == "end":
            monkeypatch.setattr(sm, "_generate_claimed_question", MagicMock(side_effect=ValueError("controlled")))
    with caplog.at_level(logging.WARNING):
        response = TestClient(app).post(f"/quiz/sessions/{sid}/answer?question_id={qid}", json={"answer": "true"})
    assert response.status_code == 200
    assert row(world, qid)["status"] == "answered"
    assert marker not in caplog.text


def test_thread_background_fault_is_contained(monkeypatch, caplog):
    marker = "PRIVATE_THREAD_FAILURE"
    def fail(*args):
        raise RuntimeError(marker)
    class InlineThread:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args
        def start(self):
            self.target(*self.args)
    monkeypatch.setattr(sm.threading, "Thread", InlineThread)
    with caplog.at_level(logging.WARNING):
        sm._spawn_bg(fail, "session-id", "user-id")
    assert "RuntimeError" in caplog.text and marker not in caplog.text


def test_old_generation_attempt_cannot_replace_new_attempt(world):
    sid = world.start(3).json()["session_id"]
    first = world.rows("questions")[0]
    world.patch_question(first["id"], status="answered", user_answer="true", is_correct=True)
    slot = sm._claim_generation_slot(sid, 2, world.uid)
    old = sm._claim_generation_attempt(slot, sid, world.uid)
    sm._mark_generation_failed(slot, old, sid, world.uid)
    new = sm._claim_generation_attempt(slot, sid, world.uid)
    answer = lambda text: dict(QUESTION, question_text=text, question_embedding=[.1] * 1536)
    sm._fill_ready_question(slot, answer("old"), str(uuid4()), old, sid, world.uid)
    assert row(world, slot)["status"] == "generating" and not row(world, slot)["question_text"]
    sm._fill_ready_question(slot, answer("new"), str(uuid4()), new, sid, world.uid)
    sm._fill_ready_question(slot, answer("old"), str(uuid4()), old, sid, world.uid)
    assert row(world, slot)["question_text"] == "new"


def test_ungraded_mastery_row_is_unchanged_and_both_reads_include_final_key(world, monkeypatch):
    sid, qid = pending(world)
    snapshot = mastery(world, monkeypatch, qid)
    before = snapshot()
    monkeypatch.setattr(sm, "_spawn_bg", lambda *args: None)
    sm._fail_eval_closed(world.rows("quiz_sessions")[0], world.uid, row(world, qid), {})
    assert snapshot() == before
    client = TestClient(app)
    result = client.get(f"/quiz/sessions/{sid}/answer?question_id={qid}&wait_ms=0").json()["result"]
    detail = client.get(f"/quiz/sessions/{sid}").json()["questions"][0]
    for value in (result, detail):
        assert value["is_correct"] is False and value["ungraded"] is True
        assert value["correct_answer"] == QUESTION["correct_answer"]
        assert value["explanation"] == QUESTION["explanation"]


def test_first_question_rebinds_a_reservation_closed_by_a_later_start(world, monkeypatch):
    original = sm.generate_single_question
    first = True
    def closed_once(**kwargs):
        nonlocal first
        if first:
            first = False
            spend.current().close()
            llm.call_kimi("system", "question")
        return original(**kwargs)
    monkeypatch.setattr(sm, "generate_single_question", closed_once)
    response = world.start(3)
    assert response.status_code == 200, response.text
    assert query(world.url, "SELECT count(*) FROM public.spend_reservations WHERE ref=%s", (response.json()["session_id"],)) == [(2,)]
