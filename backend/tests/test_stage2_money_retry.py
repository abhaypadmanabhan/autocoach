"""Persisted retry claims and neutral grading failures."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import HTTPException
import pytest

from app.core import spend
from app.services import llm, session_manager
from tests.money_fakes import MoneyDatabase, offline_money
from tests.test_stage2_money import settings


@pytest.fixture
def state(monkeypatch):
    session = {"id": "s", "user_id": "u", "document_id": "d", "status": "active",
               "total_questions": 3, "answered_questions": 1, "correct_answers": 1, "difficulty": "medium"}
    question = {"id": "q1", "session_id": "s", "question_number": 1, "status": "answered",
                "user_answer": "answer", "is_correct": True, "question_type": "text_tf",
                "question_text": "Q", "correct_answer": "true", "explanation": "because", "concept_ids": []}
    db = MoneyDatabase(quiz_sessions=[session], questions=[question])
    monkeypatch.setattr(session_manager, "supabase_admin", db)
    monkeypatch.setattr(session_manager, "_select_next_concept", lambda *a: {"id": "c"})
    monkeypatch.setattr(session_manager, "get_document_concepts", lambda *a: [])
    monkeypatch.setattr(session_manager, "_spawn_bg", MagicMock())
    monkeypatch.setattr(llm, "settings", settings(environment="test"))
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(model="m", usage=None,
        choices=[SimpleNamespace(message=SimpleNamespace(content=""))])
    monkeypatch.setattr(llm, "OpenAI", lambda **kw: client)
    return SimpleNamespace(db=db, session=session, question=question, client=client)


def test_highest_generation_call_count_is_sixty_even_after_retriggers(state, monkeypatch):
    # Simulate the maximum inner retry/fallback/dedup tree; every attempted
    # generation spends its full allowed 30 physical requests then fails.
    def fail(**kw):
        for _ in range(100):
            llm.call_kimi("system", "question")
        return None
    monkeypatch.setattr(session_manager, "generate_single_question", fail)
    session_manager.generate_next_question_bg("s", "u")
    for _ in range(10):
        session_manager.generate_next_question_bg("s", "u")
        session_manager.get_current_question("s", "u")
        assert session_manager.check_next_question("s", "u")["status"] == "ended"
    assert state.client.chat.completions.create.call_count == 60
    assert state.db.tables["questions"][-1]["generation_attempts"] == 2


def test_inner_request_budget_stops_before_sixty_first_call(state):
    with llm.model_call_budget(30):
        for _ in range(30):
            llm.call_kimi("sys", "user")
        with pytest.raises(llm.CallAllowanceReached):
            llm.call_openai("sys", "user")
    assert state.client.chat.completions.create.call_count == 30


def test_stale_claim_cannot_reset_generation_attempts(state, monkeypatch):
    placeholder = {"id": "q2", "session_id": "s", "question_number": 2,
                   "status": "generating", "generation_attempts": 2, "created_at": "2000-01-01T00:00:00+00:00"}
    state.db.tables["questions"].append(placeholder)
    generation = MagicMock()
    monkeypatch.setattr(session_manager, "generate_single_question", generation)
    session_manager.check_next_question("s", "u")
    session_manager.check_next_question("s", "u")
    generation.assert_not_called()
    assert placeholder["generation_attempts"] == 2


@pytest.mark.parametrize("operation", ["generation", "grading"])
def test_deleted_account_stops_background_without_retry_or_model(state, monkeypatch, operation):
    reserve = MagicMock(side_effect=HTTPException(401, detail="This account has been deleted."))
    monkeypatch.setattr(spend, "reserve", reserve)
    if operation == "grading":
        state.question.update(question_type="text_free", is_correct=None)
        session_manager.evaluate_answer_bg("s", "u", "q1")
    else:
        session_manager.generate_next_question_bg("s", "u")
    reserve.assert_called_once()
    state.client.chat.completions.create.assert_not_called()


def test_missing_reservation_grade_stays_pending_for_stale_retry(state, monkeypatch):
    state.question.update(question_type="text_free", is_correct=None)
    monkeypatch.setattr(spend, "reserve", MagicMock(side_effect=spend.SpendStopped("month full")))
    mastery = MagicMock()
    monkeypatch.setattr(session_manager, "_update_concept_mastery", mastery)
    session_manager.evaluate_answer_bg("s", "u", "q1")
    verdict = session_manager.check_answer_verdict("s", "u", "q1")
    assert verdict["eval_status"] == "pending"
    assert verdict["result"]["is_correct"] is None
    assert verdict["result"]["ungraded"] is False
    assert verdict["result"]["correct_answer"] is None
    assert not (state.question.get("eval_result") or {}).get("failed")
    mastery.assert_not_called()
    state.client.chat.completions.create.assert_not_called()
