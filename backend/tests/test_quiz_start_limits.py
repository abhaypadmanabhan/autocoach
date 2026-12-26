"""Starting a quiz or a review must not spend money past a limit.

These drive the real route and the real `create_session`. Only the edges are
faked: the database at the HTTP level, and the three clients that cost money
(models, embeddings, vector store), so any paid call is counted wherever it
comes from."""

import json
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.routes import sessions as sessions_route
from app.api.routes.documents import get_user_id_from_token
from app.core import qdrant as qdrant_module
from app.main import app
from app.services import (
    answer_evaluator,
    concepts,
    embeddings,
    llm,
    quiz_generator,
    retrieval,
    session_manager,
    usage,
)
from tests.money_fakes import MoneyDatabase as FakePostgrest
from tests.money_fakes import offline_money
from app.core import limits

FACT = "Photosynthesis turns light into chemical energy inside the chloroplast."
QUESTION = json.dumps({"questions": [{
    "question_type": "text_tf",
    "question_text": "Photosynthesis turns light into chemical energy.",
    "correct_answer": "true",
    "explanation": "Photosynthesis stores light as chemical energy.",
    "source_quote": FACT,
}]})


class World:
    """One student with one ready document, and counted paid clients."""

    def __init__(self, tmp_path):
        self.user_id, self.document_id, self.concept_id = (str(uuid4()) for _ in range(3))
        self.db = FakePostgrest(
            users=[{"id": self.user_id, "email": "s@example.com", "plan_type": "free"}],
            documents=[{"id": self.document_id, "user_id": self.user_id, "status": "ready"}],
            concepts=[{
                "id": self.concept_id, "document_id": self.document_id,
                "concept_name": "Photosynthesis", "importance": "core", "importance_score": 5,
            }],
            chunks=[{
                "id": "chunk-1", "document_id": self.document_id,
                "chunk_index": 0, "content": FACT, "metadata": {},
            }],
        )
        self.model = MagicMock(name="model client")
        self.model_replies(QUESTION)
        self.embedder = MagicMock(name="embeddings client")
        self.embedder.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(embedding=[0.1] * 1536)]
        )
        self.vectors = MagicMock(name="vector client")
        self.vectors.query_points.return_value = SimpleNamespace(points=[])
        self.ledger = tmp_path / "spend.jsonl"
        self.llm_settings = SimpleNamespace(
            openrouter_api_key="or", openrouter_model="writer/model",
            openrouter_max_price_prompt=0.15, openrouter_max_price_completion=0.60,
            openai_api_key="oa", kimi_api_key="", llm_spend_cap_usd=1.0,
            llm_spend_ledger_path=str(self.ledger),
        )

    def model_replies(self, text):
        self.model.chat.completions.create.return_value = SimpleNamespace(
            model="writer/model", usage=None,
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        )

    def reach_spend_cap(self):
        self.ledger.write_text('{"cost_usd": 1.0}\n')

    @property
    def model_calls(self) -> int:
        return self.model.chat.completions.create.call_count

    def assert_nothing_paid_was_called(self):
        assert self.model.mock_calls == []
        assert self.embedder.mock_calls == []
        assert self.vectors.mock_calls == []

    def assert_nothing_was_written_for_a_quiz(self):
        assert self.db.sent("POST", "quiz_sessions") == []
        assert self.db.sent("POST", "questions") == []

    def set_quizzes_used(self, used):
        self.db.tables["user_daily_usage"] = [{
            "user_id": self.user_id, "date": usage._get_today_str(),
            "quizzes_used": used, "extra_quizzes": 0,
        }]

    @property
    def quizzes_used(self) -> int:
        return self.db.tables["user_daily_usage"][0]["quizzes_used"]

    def add_reviews(self, n, **changes):
        uid = changes.get("user_id", self.user_id)
        day = str(changes.get("created_at", usage._get_today_str()))[:10]
        if changes.get("session_type", "review") == "review":
            self.db.tables["usage_counters"].append({"user_id": uid, "date": day, "key": "review", "count": n})
        self.db.tables["quiz_sessions"] += [{
            "id": str(uuid4()), "user_id": self.user_id, "session_type": "review",
            "created_at": datetime.now(timezone.utc).isoformat(), **changes,
        } for _ in range(n)]

    def start_quiz(self):
        return TestClient(app).post("/quiz/sessions/", json={"document_id": self.document_id})

    def start_review(self):
        return TestClient(app).post("/quiz/sessions/", json={"mode": "review"})


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    due = [{"id": world.concept_id, "document_id": world.document_id, "last_tested_at": "2026-01-01"}]
    overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_user_id_from_token] = lambda: world.user_id
    with ExitStack() as stack:
        for module in (sessions_route, session_manager, quiz_generator, retrieval, concepts, usage, limits):
            stack.enter_context(patch.object(module, "supabase_admin", world.db))
        for target, name, value in (
            (llm, "OpenAI", lambda **_kwargs: world.model),
            (session_manager, "_spawn_bg", lambda fn, *args: fn(*args)),
            (llm, "settings", world.llm_settings),
            (embeddings, "client", world.embedder),
            (qdrant_module, "qdrant_client", world.vectors),
            (quiz_generator, "get_settings", lambda: SimpleNamespace(
                quiz_verify_first_question=False, quiz_verifier_model="verifier/model")),
            (session_manager, "get_due_concepts", lambda *_args, **_kwargs: due),
        ):
            stack.enter_context(patch.object(target, name, value))
        yield world
    app.dependency_overrides = overrides


# --- The quiz limit comes before the first question ------------------------


def test_a_quiz_start_is_counted_and_returns_its_first_question(world):
    response = world.start_quiz()

    assert response.status_code == 200, response.text
    assert response.json()["first_question"]["question_type"] == "text_tf"
    assert world.quizzes_used == 1
    assert world.model_calls == 1


def test_a_refused_quiz_start_spends_nothing_and_writes_nothing(world):
    world.set_quizzes_used(5)

    for _ in range(2):
        response = world.start_quiz()
        assert response.status_code == 429
        assert response.json()["detail"] == {
            "error": "daily_limit_reached",
            "type": "quiz",
            "limit": 5,
            "message": "You've reached your daily quiz limit of 5.",
        }

    world.assert_nothing_paid_was_called()
    world.assert_nothing_was_written_for_a_quiz()
    assert world.quizzes_used == 5


def test_a_quiz_start_that_raises_is_given_back(world):
    world.set_quizzes_used(2)
    counted = []

    def fail(**_kwargs):
        counted.append(world.quizzes_used)
        raise RuntimeError("database went away")

    with patch.object(sessions_route, "create_session", side_effect=fail):
        assert world.start_quiz().status_code == 500

    assert counted == [3]  # counted first, then given back
    assert world.quizzes_used == 2


def test_a_paid_start_without_a_usable_question_stays_counted(world):
    world.set_quizzes_used(2)
    world.model_replies("")

    assert world.start_quiz().status_code == 500
    assert world.quizzes_used == 3
    assert world.db.tables["quiz_sessions"] == []


def test_a_paid_failed_start_of_a_pro_user_stays_counted(world):
    world.db.tables["users"][0]["plan_type"] = "pro"
    world.set_quizzes_used(3)
    world.model_replies("")

    assert world.start_quiz().status_code == 500
    assert world.quizzes_used == 4


def test_a_refund_touches_only_the_day_it_was_counted_on(world):
    world.set_quizzes_used(4)
    world.db.tables["user_daily_usage"].append({
        "user_id": world.user_id, "date": "2026-01-01", "quizzes_used": 1, "extra_quizzes": 0,
    })

    usage.refund_quiz_usage(world.user_id, "2026-01-01")
    usage.refund_quiz_usage(world.user_id, "2026-01-01")  # never below zero

    assert [r["quizzes_used"] for r in world.db.tables["user_daily_usage"]] == [4, 0]


def test_a_refund_keeps_a_quiz_counted_at_the_same_moment(world):
    world.set_quizzes_used(2)
    raced = []

    def other_request(request):
        if request.url.path == "/rpc/stage2_give_back" and not raced:
            raced.append(True)
            world.db.tables["user_daily_usage"][0]["quizzes_used"] = 3

    world.db.before = other_request
    usage.refund_quiz_usage(world.user_id, usage._get_today_str())
    assert world.quizzes_used == 2


def test_a_refund_that_fails_does_not_hide_the_first_error(world):
    world.set_quizzes_used(2)

    def outage(request):
        if request.url.path == "/rpc/stage2_give_back" and world.quizzes_used == 3:
            raise RuntimeError("database went away")

    world.db.before = outage
    world.reach_spend_cap()
    assert world.start_quiz().json() == {"error": "spend_cap_reached"}


# --- Review sessions have their own daily cap ------------------------------


def test_the_fifth_review_of_a_day_is_allowed_and_leaves_the_quiz_count_alone(world):
    world.add_reviews(4)

    response = world.start_review()

    assert response.status_code == 200, response.text
    assert world.db.tables["quiz_sessions"][-1]["session_type"] == "review"
    assert world.db.tables["user_daily_usage"] == []


def test_the_sixth_review_of_a_day_is_refused_and_spends_nothing(world):
    world.add_reviews(5)

    response = world.start_review()

    assert response.status_code == 429
    assert response.json()["detail"] == {
        "error": "daily_limit_reached",
        "type": "review",
        "limit": 5,
        "message": "You've reached your daily review limit of 5.",
    }
    world.assert_nothing_paid_was_called()
    world.assert_nothing_was_written_for_a_quiz()


def test_only_this_users_reviews_of_today_count(world):
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    world.add_reviews(5, created_at=yesterday)
    world.add_reviews(5, session_type="standard")
    world.add_reviews(5, user_id=str(uuid4()))

    assert world.start_review().status_code == 200


def test_pro_users_have_a_finite_review_cap(world):
    world.db.tables["users"][0]["plan_type"] = "pro"
    world.add_reviews(50)

    assert world.start_review().status_code == 429


def _fail_question_insert(world):
    def outage(request):
        if request.method == "POST" and request.url.path == "/questions":
            raise RuntimeError("database went away")

    world.db.before = outage


@pytest.mark.parametrize("break_it", [
    pytest.param(lambda world: world.model_replies(""), id="no-question"),
    pytest.param(World.reach_spend_cap, id="spend-cap"),
    pytest.param(_fail_question_insert, id="question-insert-fails"),
])
def test_a_review_that_failed_to_start_does_not_use_up_the_cap(world, break_it):
    world.add_reviews(4)
    break_it(world)

    assert world.start_review().status_code >= 500
    assert len(world.db.tables["quiz_sessions"]) == 4


# --- A reached spend cap ends the request ----------------------------------


@pytest.mark.parametrize("start", [World.start_quiz, World.start_review])
def test_the_spend_cap_ends_a_start_with_503(world, start):
    world.reach_spend_cap()
    with patch.object(quiz_generator, "call_openai") as other_provider:
        response = start(world)

    assert response.status_code == 503
    assert response.json() == {"error": "spend_cap_reached"}
    other_provider.assert_not_called()
    assert world.model_calls == 0
    assert world.db.tables["quiz_sessions"] == []


def test_the_spend_cap_gives_the_quiz_back(world):
    world.set_quizzes_used(1)
    world.reach_spend_cap()

    assert world.start_quiz().status_code == 503
    assert world.quizzes_used == 1


def test_background_generation_marks_the_question_failed_after_one_try(world):
    session_id = world.start_quiz().json()["session_id"]
    world.db.tables["questions"][0].update(status="answered", user_answer="true", is_correct=True)
    world.reach_spend_cap()
    calls_before = world.model_calls

    with patch.object(quiz_generator, "call_openai") as other_provider, \
         patch.object(quiz_generator, "call_kimi", side_effect=llm.call_kimi) as primary:
        session_manager.generate_next_question_bg(session_id, world.user_id)

    question = world.db.tables["questions"][-1]
    assert (question["status"], question["generation_attempts"]) == ("failed", 1)
    assert primary.call_count <= 1
    other_provider.assert_not_called()
    assert world.model_calls == calls_before


def test_a_cap_reached_before_the_solver_call_does_not_deliver_an_unverified_question(world):
    def answer_then_cap(**_kwargs):
        world.reach_spend_cap()
        return world.model.chat.completions.create.return_value

    world.model.chat.completions.create.side_effect = answer_then_cap
    with pytest.raises(llm.SpendCapReached):
        quiz_generator.generate_single_question(
            world.document_id, {"id": world.concept_id, "concept_name": "Photosynthesis"}, verify=True, user_id=world.user_id,
        )
    assert world.model_calls == 1


def test_a_cap_reached_during_the_duplicate_retry_ends_the_request(world):
    def cap_then_duplicate(*_args):
        world.reach_spend_cap()
        return True, None

    with patch.object(session_manager, "_semantic_duplicate_check", cap_then_duplicate), \
         pytest.raises(llm.SpendCapReached):
        quiz_generator.generate_single_question(
            world.document_id, {"id": world.concept_id, "concept_name": "Photosynthesis"},
            session_id="session", verify=False, user_id=world.user_id,
        )
    assert world.model_calls == 1


def test_free_text_grading_raises_instead_of_trying_the_second_provider(world):
    world.reach_spend_cap()
    with patch.object(answer_evaluator, "call_openai") as other_provider, \
         pytest.raises(llm.SpendCapReached):
        answer_evaluator.evaluate_free_text("light", "light energy", "What is stored?")
    other_provider.assert_not_called()
    assert world.model_calls == 0


def test_an_answer_graded_under_the_cap_stays_ungraded_not_wrong(world):
    """The existing stale-answer retry grades it later or gives up; the cap
    itself must not record the student's answer as incorrect."""
    session_id = world.start_quiz().json()["session_id"]
    question = world.db.tables["questions"][0]
    question.update(question_type="text_free", status="answered", user_answer="light", is_correct=None)
    world.reach_spend_cap()

    with patch.object(answer_evaluator, "call_openai") as other_provider:
        session_manager.evaluate_answer_bg(session_id, world.user_id, question["id"])

    assert question["is_correct"] is False
    assert question["eval_result"]["failed"] is True
    other_provider.assert_not_called()
