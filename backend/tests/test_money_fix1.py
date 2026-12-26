"""Review round 1 regressions; all I/O is intercepted locally."""
import ast
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

from app import main
from app.config import Settings
from app.core import spend
from app.services import embeddings, llm, session_manager
from tests.test_stage2_money import settings


@pytest.mark.parametrize("environment", ["prod", "live", "unknown", "", " PRODUCTION "])
def test_every_nonlocal_environment_requires_router(environment, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        Settings(_env_file=None, environment=environment, qdrant_url="http://localhost", qdrant_api_key="dummy")


@pytest.mark.parametrize("environment", ["test", "development"])
def test_local_environment_is_refused_on_railway(environment, monkeypatch):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "staging")
    with pytest.raises(ValueError, match="RAILWAY_ENVIRONMENT_NAME"):
        settings(environment=environment)


def test_token_estimate_covers_digits_punctuation_and_unicode():
    assert llm.token_bound("abc def") == 3
    assert llm.token_bound("123!?") == 5
    assert llm.token_bound("你好🙂") == 10
    assert llm.token_bound("abc12你好") == 9


def test_all_four_real_write_routes_use_shared_dependency():
    from app.core.rate_limit import enforce_write_rate_limit
    endpoints = {("/quiz/sessions/", "POST"), ("/quiz/sessions/{session_id}/answer", "POST"),
                 ("/xp/redeem", "POST"), ("/onboarding", "POST")}
    for path, method in endpoints:
        route = next(r for r in main.app.routes if getattr(r, "path", None) == path and method in r.methods)
        assert enforce_write_rate_limit in [dependency.call for dependency in route.dependant.dependencies], path


@pytest.fixture
def paid(monkeypatch):
    cfg = settings(environment="production")
    monkeypatch.setattr(llm, "settings", cfg)
    monkeypatch.setattr(embeddings, "settings", cfg)
    monkeypatch.setattr(embeddings, "client", None)
    item = SimpleNamespace(feature="quiz", draw=MagicMock(), settle=MagicMock())
    monkeypatch.setattr(spend, "current", lambda: item)
    return item


def sdk(monkeypatch, response):
    calls = []
    def handle(request):
        calls.append(json.loads(request.content))
        if isinstance(response, Exception):
            raise response
        status, cost = response
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "private answer"}})
        return httpx.Response(200, json={"id": "test", "object": "chat.completion", "created": 0,
            "model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2, "cost": cost}})
    made = []
    def factory(**kwargs):
        made.append(kwargs)
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(llm, "OpenAI", factory)
    monkeypatch.setattr(embeddings, "OpenAI", factory)
    return calls, made


def test_quiz_output_cap_is_enforced(paid, monkeypatch):
    calls, made = sdk(monkeypatch, (200, .000001))
    llm.call_kimi("sys", "user", max_tokens=12000)
    assert calls[0]["max_tokens"] == 2048
    assert 0 < made[0]["timeout"] < 30


def test_token_prompt_bound_refuses_without_request(paid, monkeypatch):
    calls, _ = sdk(monkeypatch, (200, .000001))
    with pytest.raises(spend.SpendStopped):
        llm.call_kimi("sys", "9" * 50_001)
    assert not calls
    paid.draw.assert_not_called()


@pytest.mark.parametrize("outcome,charged", [(400, False), (401, False), (402, False), (404, False), (408, True), (429, False), (500, True), (503, True), ("timeout", True), ("connection", True)])
@pytest.mark.parametrize("embedding", [False, True])
def test_refused_and_unknown_calls_have_distinct_settlement(paid, monkeypatch, outcome, charged, embedding):
    response = httpx.ReadTimeout("private answer") if outcome == "timeout" else httpx.ConnectError("private answer") if outcome == "connection" else (outcome, 0)
    calls, made = sdk(monkeypatch, response)
    if embedding:
        assert embeddings.get_embeddings(["user"]) == []
        assert calls[0]["provider"]["max_price"] == {"prompt": .02}
        assert 0 < made[0]["timeout"] < 30
    else:
        assert llm.call_kimi("sys", "user") == ""
    maximum = paid.draw.call_args.args[0]
    paid.settle.assert_called_once_with(maximum if charged else 0)


def test_alert_filter_keeps_fixed_messages_and_safe_templates():
    for message in ("Monthly model budget reached 50%", "Monthly model budget reached 80%", "Model call cost exceeded its ceiling"):
        event = main._private_error_event({"message": message, "extra": {"actual_usd": .5, "draw_usd": .001, "document": "private"}, "request": {"data": "private"}}, {})
        assert event["message"] == message
        assert "private" not in json.dumps(event)
    event = main._private_error_event({"logentry": {"message": "failed %s", "formatted": "failed private answer", "params": ["private answer"]}}, {})
    assert event["logentry"] == {"message": "failed %s"}
    event = main._private_error_event({"logentry": {"message": "private document %s", "params": []}}, {})
    assert "private document" not in json.dumps(event)


def test_fixed_budget_alerts_arrive_through_sentry_transport():
    import sentry_sdk
    from sentry_sdk.transport import Transport
    events = []
    class Capture(Transport):
        def capture_envelope(self, envelope):
            events.extend(item.payload.json for item in envelope.items if item.type == "event")
    with sentry_sdk.init(dsn="http://dummy@localhost/1", transport=Capture(), before_send=main._private_error_event,
                         send_default_pii=False, max_request_body_size="never", include_local_variables=False):
        for number in (50, 80):
            sentry_sdk.capture_message(f"Monthly model budget reached {number}%", level="error")
        logging.getLogger("app.core.spend").error("Provider fault %s", "PRIVATE document answer")
        sentry_sdk.flush()
    encoded = json.dumps(events)
    assert "Monthly model budget reached 50%" in encoded and "Monthly model budget reached 80%" in encoded
    assert "Provider fault %s" in encoded and "PRIVATE document answer" not in encoded


def test_cost_overage_reports_only_fixed_alert_and_two_numbers(paid, monkeypatch):
    import sentry_sdk
    sdk(monkeypatch, (200, .5))
    capture = MagicMock()
    monkeypatch.setattr(sentry_sdk, "capture_event", capture)
    llm.call_kimi("system", "private answer")
    event = capture.call_args.args[0]
    assert event["message"] == "Model call cost exceeded its ceiling"
    assert set(event["extra"]) == {"actual_usd", "draw_usd"}
    assert "private" not in json.dumps(event)


def test_invalid_answer_logs_no_submitted_value(caplog):
    from app.api.routes.documents import get_user_id_from_token
    from app.core import shared_rate_limit, limits
    from unittest.mock import patch
    secret = "PRIVATE ANSWER " * 200
    previous = dict(main.app.dependency_overrides)
    main.app.dependency_overrides[get_user_id_from_token] = lambda: "u"
    try:
        with patch.object(shared_rate_limit, "check"), patch.object(limits, "limit_value", return_value=30), caplog.at_level(logging.WARNING):
            response = TestClient(main.app).post("/quiz/sessions/11111111-1111-4111-8111-111111111111/answer?question_id=11111111-1111-4111-8111-111111111111", json={"answer": secret})
        assert response.status_code == 422
        assert "PRIVATE ANSWER" not in caplog.text
        assert "string_too_long" in caplog.text and "answer" in caplog.text
    finally:
        main.app.dependency_overrides = previous


def test_generation_budget_is_smaller_than_a_service_stopping_hold():
    assert session_manager.quiz_reservation_usd(1) == pytest.approx(.026747, abs=.0000001)


@pytest.mark.parametrize("path", ["chat", "embedding", "generation_fetch", "grading_fetch", "dedup", "tag_generation", "tag_error", "spend_refusal"])
def test_production_logs_never_include_exception_text(paid, monkeypatch, caplog, path):
    monkeypatch.setenv("ENVIRONMENT", "production")
    marker = "PRIVATE_DOCUMENT_ANSWER_EXCEPTION_MARKER"
    failure = RuntimeError(marker)
    if path in {"chat", "embedding"}:
        sdk(monkeypatch, failure)
        run = lambda: embeddings.get_embeddings(["question"]) if path == "embedding" else llm.call_kimi("sys", "answer")
    elif path in {"generation_fetch", "grading_fetch"}:
        database = MagicMock()
        database.table.side_effect = failure
        monkeypatch.setattr(session_manager, "supabase_admin", database)
        run = lambda: session_manager.generate_next_question_bg("session-id", "user-id") if path == "generation_fetch" else session_manager.evaluate_answer_bg("session-id", "user-id", "question-id")
    elif path == "dedup":
        monkeypatch.setattr(session_manager, "get_embeddings", MagicMock(side_effect=failure))
        run = lambda: session_manager._embed_question("question")
    elif path in {"tag_generation", "tag_error"}:
        monkeypatch.setattr(llm, "get_client", MagicMock(side_effect=failure))
        run = lambda: llm.tag_current_generation(llm.LLMText("response", model="model-id")) if path == "tag_generation" else llm.mark_current_observation_error(failure)
    else:
        run = lambda: llm._report_spend_cap("OpenRouter", llm.SpendCapReached(marker))
    with caplog.at_level(logging.INFO):
        run()
    records = [record for record in caplog.records if record.name in {llm.__name__, embeddings.__name__, session_manager.__name__}]
    assert records, "the exception path must actually log"
    assert all(marker not in record.getMessage() and marker not in repr(record.__dict__) for record in caplog.records)


def test_all_model_and_session_logs_accept_only_ids_and_exception_classes():
    from app.api.routes import sessions, xp, onboarding, health
    for module in (llm, embeddings, session_manager, sessions, xp, onboarding, health):
        tree = ast.parse(Path(module.__file__).read_text())
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == "logger"]
        assert calls
        for call in calls:
            location = f"{module.__name__}:{call.lineno}"
            assert call.func.attr != "exception", location
            assert isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str), location
            assert not call.keywords, location
            for value in call.args[1:]:
                identifier = isinstance(value, ast.Name) and value.id.endswith("_id")
                row_id = isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Constant) and value.slice.value == "id"
                optional_id = isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "get" and len(value.args) == 1 and isinstance(value.args[0], ast.Constant) and value.args[0].value == "id"
                exception_class = isinstance(value, ast.Attribute) and value.attr == "__name__" and isinstance(value.value, ast.Call) and isinstance(value.value.func, ast.Name) and value.value.func.id == "type"
                assert identifier or row_id or optional_id or exception_class, location
