"""Review cases on actual migrated PostgreSQL with local SDK transport."""
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes.documents import get_user_id_from_token
from app.core import spend, limits
from app.main import app
from app.services import session_manager
from app.services import llm
from tests.test_stage2_money_db import world, SqlTable
from tests.test_stage2_database import database, query, user
from tests.test_stage2_money_privacy import transport, QUESTION


def answer_first(world):
    q = world.rows("questions")[0]
    world.patch_question(q["id"], status="answered", user_answer="true", is_correct=True)


def test_five_largest_starts_leave_room_for_another_student_and_upload(world):
    assert [world.start(10).status_code for _ in range(5)] == [200] * 5
    assert query(world.url, "SELECT count(*) FROM public.spend_reservations WHERE user_id=%s AND feature='quiz' AND status='open'", (world.uid,)) == [(5,)]
    other, doc = user(world.url), str(uuid4())
    query(world.url, "INSERT INTO public.users(id) VALUES (%s)", (other,))
    query(world.url, "INSERT INTO public.documents(id,user_id,filename,file_path,file_size,file_type,status) VALUES (%s,%s,'f.pdf','f.pdf',1,'pdf','ready')", (doc, other))
    world.db.tables["documents"].append({"id": doc, "user_id": other, "status": "ready"})
    app.dependency_overrides[get_user_id_from_token] = lambda: other
    response = TestClient(app).post("/quiz/sessions/", json={"document_id": doc, "num_questions": 10})
    assert response.status_code == 200
    from app.core import uploads
    # Use the actual upload authorization RPC through its production wrapper.
    world.db.tables["plan_limits"].append({"plan": "service", "key": "file_bytes", "value": 20971520})
    grant = uploads.authorize(other, "new.pdf", "pdf", 1024, True, ingestion_cost_usd=.20)
    assert grant.upload_id


def test_twelve_paid_failures_are_counted_and_stop_after_five(world):
    statuses = []
    after_fifth = None
    for number in range(12):
        world.transport.replies[:] = [json.dumps({"questions": []})] * 10
        statuses.append(world.start(1).status_code)
        if number == 4:
            after_fifth = len(world.transport.calls)
    assert statuses == [500] * 5 + [429] * 7
    assert len(world.transport.calls) == after_fifth
    assert query(world.url, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s", (world.uid,)) == [(5,)]


def test_five_started_quizzes_keep_their_holds_and_a_closed_quiz_reserves_again(world):
    first = None
    for _ in range(5):
        response = world.start(10)
        assert response.status_code == 200
        first = first or response.json()["session_id"]
        query(world.url, "UPDATE public.spend_reservations SET created_at=now()-interval '3 minutes' WHERE user_id=%s", (world.uid,))
    open_holds = "SELECT count(*) FROM public.spend_reservations WHERE user_id=%s AND feature='quiz' AND status='open'"
    assert query(world.url, open_holds, (world.uid,)) == [(5,)]
    # The foundation closes the least recently used idle hold when a sixth quiz starts.
    held = query(world.url, "SELECT id::text FROM public.spend_reservations WHERE ref=%s AND status='open'", (first,))[0][0]
    assert query(world.url, "SELECT public.stage2_spend_close(%s)", (held,)) == [(True,)]
    assert query(world.url, open_holds, (world.uid,)) == [(4,)]
    q = next(q for q in world.rows("questions") if q["session_id"] == first)
    world.patch_question(q["id"], status="answered", user_answer="true", is_correct=True)
    world.transport.replies.extend([json.dumps({"questions": [QUESTION]}), '{"answer":"true"}'] * 2)
    session_manager.generate_next_question_bg(first, world.uid)
    assert query(world.url, "SELECT count(*) FROM public.spend_reservations WHERE ref=%s", (first,)) == [(2,)]
    assert any(q["session_id"] == first and q["question_number"] == 2 and q["status"] == "ready" for q in world.rows("questions"))


def test_closed_during_generation_is_retryable_and_next_call_reserves_again(world, monkeypatch):
    sid = world.start().json()["session_id"]
    answer_first(world)
    original = session_manager.generate_single_question
    def close_then_call(**kwargs):
        spend.current().close()
        llm.call_kimi("sys", "question")
    monkeypatch.setattr(session_manager, "generate_single_question", close_then_call)
    with pytest.raises(spend.SpendStopped):
        session_manager.generate_next_question_bg(sid, world.uid)
    assert world.rows("quiz_sessions")[0]["status"] == "active"
    assert world.rows("questions")[-1]["generation_attempts"] == 0
    monkeypatch.setattr(session_manager, "generate_single_question", original)
    world.transport.replies.extend([json.dumps({"questions": [QUESTION]}), '{"answer":"true"}'] * 2)
    session_manager.generate_next_question_bg(sid, world.uid)
    assert world.rows("questions")[-1]["status"] == "ready"


def test_database_draw_fault_is_retryable_without_attempt(world, monkeypatch):
    sid = world.start(3).json()["session_id"]
    answer_first(world)
    inner = spend.supabase_admin
    class Blip:
        def rpc(self, name, params):
            if name == "stage2_spend_draw":
                raise httpx.ReadTimeout("fault")
            return inner.rpc(name, params)
    monkeypatch.setattr(spend, "supabase_admin", Blip())
    with pytest.raises(spend.SpendStopped):
        session_manager.generate_next_question_bg(sid, world.uid)
    assert world.rows("quiz_sessions")[0]["status"] == "active"
    assert world.rows("questions")[-1]["generation_attempts"] == 0
    assert len(session_manager.get_session(sid, world.uid)["questions"]) == 1


def test_database_claim_fault_does_not_spin_or_use_an_attempt(world, monkeypatch):
    from unittest.mock import MagicMock
    sid = world.start().json()["session_id"]
    answer_first(world)
    claim = MagicMock(side_effect=[httpx.ReadTimeout("fault"), None])
    monkeypatch.setattr(session_manager, "_claim_generation_attempt", claim)
    with pytest.raises(spend.SpendStopped):
        session_manager.generate_next_question_bg(sid, world.uid)
    assert claim.call_count == 1
    assert world.rows("questions")[-1]["generation_attempts"] == 0


def test_expired_quiz_waits_for_room_and_resumes(world):
    sid = world.start(3).json()["session_id"]
    answer_first(world)
    query(world.url, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 second' WHERE ref=%s", (sid,))
    spend.release_expired()
    reserved, budget = query(world.url, "SELECT reserved,budget FROM public.model_months")[0]
    other = spend.reserve(world.uid, "other", "rest", str(budget-reserved))
    response = TestClient(app).get(f"/quiz/sessions/{sid}/next?wait_ms=0")
    assert response.status_code == 503
    assert world.rows("quiz_sessions")[0]["status"] == "active"
    other.close()
    world.transport.replies.extend([json.dumps({"questions": [QUESTION]}), '{"answer":"true"}'] * 2)
    session_manager.generate_next_question_bg(sid, world.uid)
    assert world.rows("questions")[-1]["status"] == "ready"


def test_stranger_cannot_claim_first_attempt_or_discard_session(world):
    sid = world.start().json()["session_id"]
    answer_first(world)
    qid = session_manager._claim_generation_slot(sid, 2, world.uid)
    stranger = str(uuid4())
    assert session_manager._claim_generation_attempt(qid, sid, stranger) is None
    assert world.rows("questions")[-1]["generation_attempts"] == 0
    session_manager._discard_session(sid, stranger)
    assert len(world.rows("quiz_sessions")) == 1


def test_newest_stale_attempt_can_deliver_valid_question(world):
    sid = world.start().json()["session_id"]
    answer_first(world)
    qid = session_manager._claim_generation_slot(sid, 2, world.uid)
    attempt = session_manager._claim_generation_attempt(qid, sid, world.uid)
    session_manager._mark_generation_failed(qid, attempt, sid, world.uid)
    session_manager._fill_ready_question(qid, dict(QUESTION, question_embedding=[.1]*1536), str(uuid4()), attempt, sid, world.uid)
    assert world.rows("questions")[-1]["status"] == "ready"


def test_terminal_ungraded_answer_is_compatible_on_both_reads(world, monkeypatch):
    sid = world.start().json()["session_id"]
    question = world.rows("questions")[0]
    world.patch_question(question["id"], question_type="text_free", status="answered", user_answer="answer")
    monkeypatch.setattr(session_manager, "_spawn_bg", lambda *args: None)
    session_manager._fail_eval_closed(world.rows("quiz_sessions")[0], world.uid, question, {})
    client = TestClient(app)
    answer_response = client.get(f"/quiz/sessions/{sid}/answer?question_id={question['id']}&wait_ms=0")
    detail_response = client.get(f"/quiz/sessions/{sid}")
    assert answer_response.status_code == detail_response.status_code == 200
    answer = answer_response.json()
    detail = detail_response.json()["questions"][0]
    assert answer["eval_status"] == "complete"
    assert answer["result"]["is_correct"] is False and answer["result"]["ungraded"] is True
    assert detail["is_correct"] is False and detail["ungraded"] is True
    assert answer["result"]["xp_awarded"] == 0 and answer["result"]["mastery_delta"] == 0


def test_question_one_budget_blocks_an_overlong_inner_call_loop(world, monkeypatch):
    def excessive(**kwargs):
        for _ in range(100):
            llm.call_kimi("system", "question")
        return dict(QUESTION, question_embedding=[.1]*1536)
    monkeypatch.setattr(session_manager, "generate_single_question", excessive)
    assert world.start(1).status_code == 503
    assert sum(path.endswith("completions") for path, _ in world.transport.calls) == 30


def test_grading_budget_blocks_an_overlong_inner_call_loop(world, monkeypatch):
    sid = world.start().json()["session_id"]
    question = world.rows("questions")[0]
    world.patch_question(question["id"], question_type="text_free", status="answered", user_answer="answer")
    before = len(world.transport.calls)
    def excessive(**kwargs):
        for _ in range(100):
            llm.call_kimi("system", "grade")
        return {"is_correct": True}
    monkeypatch.setattr(session_manager, "evaluate_answer", excessive)
    monkeypatch.setattr(session_manager, "_spawn_bg", lambda *args: None)
    session_manager.evaluate_answer_bg(sid, world.uid, question["id"])
    assert len(world.transport.calls) - before == 3
