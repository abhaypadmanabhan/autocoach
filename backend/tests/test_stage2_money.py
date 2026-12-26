"""Money lane regressions: run real callers, fake only external I/O."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core import limits, spend
from app.main import app
from app.services import embeddings, llm, session_manager, usage
from app.api.routes import health
from tests.fake_postgrest import FakePostgrest


def settings(**values):
    return Settings(_env_file=None, qdrant_url="http://localhost:6333", qdrant_api_key="dummy",
                    openrouter_api_key="dummy", **values)


@pytest.mark.parametrize("path", ["primary", "fallback", "embeddings"])
def test_production_requires_reservation_before_client_creation(monkeypatch, path):
    cfg = settings(environment="production")
    monkeypatch.setattr(llm, "settings", cfg)
    monkeypatch.setattr(embeddings, "settings", cfg)
    client = MagicMock()
    monkeypatch.setattr(llm, "OpenAI", client)
    monkeypatch.setattr(embeddings, "client", client)
    action = {"primary": lambda: llm.call_kimi("sys", "text"),
              "fallback": lambda: llm.call_openai("sys", "text"),
              "embeddings": lambda: embeddings.get_embeddings(["text"])}[path]
    with pytest.raises(spend.SpendStopped):
        action()
    assert not client.mock_calls


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_hosted_settings_need_openrouter(environment, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        Settings(_env_file=None, environment=environment, qdrant_url="http://localhost",
                 qdrant_api_key="dummy", qdrant_collection="documents_test")


def test_quiz_usage_calls_atomic_foundation(monkeypatch):
    consume = MagicMock(return_value=1)
    monkeypatch.setattr(limits, "consume", consume)
    assert usage.consume_quiz_usage_or_429("owner") == 1
    consume.assert_called_once_with("owner", "quiz", day=None)


def test_unfinished_fixture_and_real_session_hide_keys(monkeypatch):
    from app.models.quiz import SessionStatus
    fixture = Path(__file__).resolve().parents[2] / "ios/AutoCoachTests/Fixtures/api-stage2/session.unfinished.json"
    payload = json.loads(fixture.read_text())
    SessionStatus.model_validate(payload)
    db = FakePostgrest(quiz_sessions=[{"id": "s", "user_id": "u", "document_id": "d",
        "status": "active", "difficulty": "medium", "total_questions": 3,
        "answered_questions": 1, "correct_answers": 1, "started_at": "now", "completed_at": None}],
        questions=[{"id": str(i), "session_id": "s", "question_number": i+1,
                    "question_type": "text_free", "question_text": "Q", "user_answer": answer,
                    "is_correct": correct, "correct_answer": "secret", "explanation": "secret"}
                   for i, (answer, correct) in enumerate([(None, None), ("answer", None), ("answer", True)])])
    monkeypatch.setattr(session_manager, "supabase_admin", db)
    questions = session_manager.get_session("s", "u")["questions"]
    assert [(q["correct_answer"], q["explanation"]) for q in questions] == [(None, None), (None, None), ("secret", "secret")]
    assert session_manager.get_session("s", "other") is None


def test_deep_health_token_and_safe_errors(monkeypatch):
    monkeypatch.setattr(health, "get_settings", lambda: settings(health_deep_token="token"), raising=False)
    probes = MagicMock(side_effect=RuntimeError("document secret"))
    monkeypatch.setattr(health.qdrant_client, "get_collections", probes)
    monkeypatch.setattr(health, "_probe_postgres", lambda: ("ok", 0))
    client = TestClient(app)
    for headers in ({}, {"X-Health-Token": "wrong"}):
        r = client.get("/health?deep=true", headers=headers)
        assert r.status_code == 404
        assert r.json() == {"detail": "Not Found"}
    probes.assert_not_called()
    r = client.get("/health?deep=true", headers={"X-Health-Token": "token"})
    assert r.status_code == 503
    assert "RuntimeError" in r.text and "document secret" not in r.text
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("path,method", [("/me", "DELETE"), ("/me/export", "GET")])
def test_account_cors_preflight(path, method):
    response = TestClient(app).options(path, headers={"Origin": "http://localhost:3000",
        "Access-Control-Request-Method": method, "Access-Control-Request-Headers": "authorization,content-type"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] in {"*", "http://localhost:3000"}


def test_sentry_event_has_no_document_locals_request_or_exception_text():
    import sentry_sdk
    from sentry_sdk.transport import Transport
    from app.main import _private_error_event
    events = []
    class Capture(Transport):
        def capture_envelope(self, envelope):
            for item in envelope.items:
                if item.type == "event":
                    events.append(item.payload.json)
    with sentry_sdk.init(dsn="http://dummy@localhost/1", transport=Capture(),
            send_default_pii=False, max_request_body_size="never",
            include_local_variables=False, before_send=_private_error_event):
        document = "private student document " + "unrepeatable"
        try:
            raise ValueError(document)
        except ValueError:
            sentry_sdk.capture_exception()
        sentry_sdk.flush()
    assert len(events) == 1
    assert document not in json.dumps(events)
    assert "request" not in events[0]
    assert all("vars" not in frame for exc in events[0]["exception"]["values"]
               for frame in exc["stacktrace"]["frames"])


def test_merged_onboarding_topics_are_validated_before_write(monkeypatch):
    from app.api.routes import onboarding
    from app.schemas.onboarding import OnboardingCreate
    from fastapi import HTTPException
    db = FakePostgrest(user_onboarding=[{"user_id": "u", "learning_topics": {"old": "x"*6000}}])
    monkeypatch.setattr(onboarding, "supabase_admin", db)
    with pytest.raises(HTTPException) as refused:
        onboarding.save_onboarding(OnboardingCreate(learning_topics={"new": "y"*6000}), "u")
    assert refused.value.status_code == 422
    assert not db.sent("POST", "user_onboarding")


def test_chat_draws_ceiling_and_settles_reported_usage(monkeypatch):
    cfg = settings(environment="production")
    monkeypatch.setattr(llm, "settings", cfg)
    item = SimpleNamespace(feature="quiz", draw=MagicMock(), settle=MagicMock())
    monkeypatch.setattr(spend, "current", lambda: item)
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(model=cfg.openrouter_model,
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
        usage=SimpleNamespace(prompt_tokens=2, completion_tokens=2, total_tokens=4, cost=0.0000001))
    monkeypatch.setattr(llm, "OpenAI", lambda **kw: client)
    assert llm.call_kimi("sys", "text", max_tokens=200) == "ok"
    assert item.draw.call_args.args[0] == pytest.approx((19*.15 + 200*.60)/1e6)
    item.settle.assert_called_once_with(0.0000001)


def test_bad_embedding_dimensions_never_reach_vectors(monkeypatch):
    cfg = settings(environment="test")
    monkeypatch.setattr(llm, "settings", cfg)
    monkeypatch.setattr(embeddings, "settings", cfg)
    client = MagicMock()
    client.embeddings.create.return_value = SimpleNamespace(data=[SimpleNamespace(embedding=[.1])], usage=None)
    monkeypatch.setattr(embeddings, "client", client)
    assert embeddings.get_embeddings(["text"]) == []
