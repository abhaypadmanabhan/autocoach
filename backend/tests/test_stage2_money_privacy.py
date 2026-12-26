"""Seven real text paths, recorded at the SDK's HTTP transport boundary."""
import json
from types import SimpleNamespace

import httpx
from openai import OpenAI
import pytest

from app.services import answer_evaluator, concepts, embeddings, llm, quiz_generator
from tests.fake_postgrest import FakePostgrest
from tests.test_stage2_money import settings

FACT = "Photosynthesis turns light into chemical energy inside the chloroplast."
PASSAGE = {"id": "chunk", "content": FACT, "chunk_index": 0, "metadata": {}}
QUESTION = {"question_type": "text_tf", "question_text": "Photosynthesis stores light energy.",
            "correct_answer": "true", "explanation": FACT, "source_quote": FACT}


@pytest.fixture
def transport(monkeypatch):
    calls = []
    replies = []
    cfg = settings(environment="test")
    monkeypatch.setattr(llm, "settings", cfg)
    monkeypatch.setattr(embeddings, "settings", cfg)
    monkeypatch.setattr(embeddings, "client", None)
    def handle(request):
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        if request.url.path.endswith("embeddings"):
            return httpx.Response(200, json={"object": "list", "model": embeddings.EMBEDDING_MODEL,
                "data": [{"object": "embedding", "index": i, "embedding": [0.1] * 1536} for i, _ in enumerate(body["input"])],
                "usage": {"prompt_tokens": 1, "total_tokens": 1, "cost": 0.00000001}})
        reply = replies.pop(0) if replies else json.dumps({"questions": [QUESTION]})
        if reply is None:
            return httpx.Response(500, json={"error": {"message": "fixture outage"}})
        return httpx.Response(200, json={"id": "test", "object": "chat.completion", "created": 0,
            "model": body["model"], "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": reply}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2, "cost": 0.0000001}})
    def factory(**kwargs):
        assert kwargs["base_url"] == llm.OPENROUTER_BASE_URL
        assert kwargs["max_retries"] == 0
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(llm, "OpenAI", factory)
    monkeypatch.setattr(embeddings, "OpenAI", factory)
    db = FakePostgrest(documents=[{"id": "doc", "user_id": "owner", "ai_title": None}], chunks=[PASSAGE])
    monkeypatch.setattr(concepts, "supabase_admin", db)
    monkeypatch.setattr(quiz_generator, "supabase_admin", db)
    monkeypatch.setattr(quiz_generator, "get_settings", lambda: cfg)
    monkeypatch.setattr(quiz_generator, "retrieve_for_concept", lambda *a, **k: [PASSAGE])
    monkeypatch.setattr(answer_evaluator, "retrieve_relevant_chunks", lambda *a, **k: [PASSAGE])
    return SimpleNamespace(calls=calls, replies=replies, db=db)


def assert_private(transport):
    assert transport.calls
    for path, body in transport.calls:
        price = {"prompt": 0.02} if path.endswith("embeddings") else {"prompt": 0.15, "completion": 0.60}
        assert body["provider"] == {"zdr": True, "data_collection": "deny", "max_price": price}


def test_generation_private_http_body(transport):
    question = quiz_generator.generate_single_question("doc", {"id": "concept", "concept_name": "Photosynthesis"}, user_id="owner", verify=False)
    assert question
    assert_private(transport)


def test_checking_private_http_body(transport):
    transport.replies.append('{"answer":"true"}')
    assert quiz_generator._verification_failure(QUESTION, [PASSAGE], True) is None
    assert_private(transport)


def test_grading_private_http_body(transport):
    transport.replies.append(json.dumps({"score": 2, "rubric": ["light energy"], "points_hit": ["light energy"], "feedback": "Correct"}))
    assert answer_evaluator.evaluate_free_text("light energy", FACT, "What is stored?", document_id="doc")["is_correct"]
    assert_private(transport)


def test_concepts_private_http_body(transport):
    transport.replies.append('{"concepts": []}')
    concepts.extract_concepts("doc", [PASSAGE])
    assert_private(transport)


def test_title_private_http_body(transport):
    transport.replies.append("Photosynthesis")
    concepts.generate_ai_title("doc", [], [PASSAGE])
    assert transport.db.tables["documents"][0]["ai_title"] == "Photosynthesis"
    assert_private(transport)


def test_embeddings_private_http_body_and_dimensions(transport):
    assert len(embeddings.get_embeddings([FACT])[0]) == 1536
    assert transport.calls[0][1]["model"] == "openai/text-embedding-3-small"
    assert transport.calls[0][1]["dimensions"] == 1536
    assert_private(transport)


def test_fallback_private_http_body(transport):
    transport.replies.extend([None, "fallback question"])
    assert quiz_generator._call_quiz_llm("sys", FACT) == "fallback question"
    assert len(transport.calls) == 2
    assert transport.calls[-1][1]["model"] == "openai/gpt-4o-mini"
    assert_private(transport)


def test_grading_fallback_private_http_body(transport):
    transport.replies.extend([None, json.dumps({"score": 2, "rubric": ["light energy"], "points_hit": ["light energy"], "feedback": "Correct"})])
    assert answer_evaluator.evaluate_free_text("light energy", FACT, "What is stored?", document_id="doc")["is_correct"]
    assert len(transport.calls) == 2
    assert transport.calls[-1][1]["model"] == "openai/gpt-4o-mini"
    assert_private(transport)
