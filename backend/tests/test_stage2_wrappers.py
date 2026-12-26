"""Public error contracts, real PostgREST request shapes and closed failures."""
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app.core import limits, shared_rate_limit, spend, uploads
from app.services.llm import SpendCapReached
from tests.fake_postgrest import FakePostgrest

FIXTURES = Path(__file__).resolve().parents[2] / "ios/AutoCoachTests/Fixtures/api-stage2"
UID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def database(monkeypatch):
    fake = FakePostgrest(plan_limits=[{"plan": "service", "key": "file_bytes", "value": 20971520}])
    monkeypatch.setattr(limits, "supabase_admin", fake)
    monkeypatch.setattr(spend, "supabase_admin", fake)
    # Several older modules replace app.config.get_settings during collection.
    # Keep this module's settings independent of that shared test state.
    monkeypatch.setattr(limits, "get_settings", lambda: SimpleNamespace(get_admin_emails=lambda: set()))
    limits._cache.clear()
    return fake


def assert_error(error, filename):
    example = json.loads((FIXTURES / filename).read_text())
    assert error.value.status_code == example["status"]
    assert error.value.detail == example["body"]["detail"]


@pytest.mark.parametrize("key,cap,filename", [
    ("quiz", 5, "error.daily-limit.quiz.json"),
    ("review", 5, "error.daily-limit.review.json"),
    ("upload", 5, "error.daily-limit.upload.json"),
    ("search", 50, "error.daily-limit.search.json"),
    ("documents", 2, "error.document-limit.json"),
])
def test_limit_examples_and_rpc(database, key, cap, filename):
    database.rpc_handlers["stage2_count"] = lambda body: {"allowed": False, "count": cap, "limit": cap}
    with pytest.raises(HTTPException) as error:
        limits.consume(UID, key)
    assert_error(error, filename)
    request = database.requests[-1]
    assert request.url.path == "/rpc/stage2_count"
    assert json.loads(request.content)["p_user"] == UID
    assert json.loads(request.content)["p_admin"] is None


@pytest.mark.parametrize("response,filename", [
    ({"error": "consent_required"}, "error.consent-required.json"),
    ({"error": "storage_full", "scope": "user", "limit": 262144000}, "error.storage-full.user.json"),
    ({"error": "storage_full", "scope": "service", "limit": 838860800}, "error.storage-full.service.json"),
    ({"error": "upload_not_authorised"}, "error.upload-not-authorised.json"),
])
def test_upload_error_examples(database, response, filename):
    database.rpc_handlers["stage2_upload_authorize"] = lambda body: {"allowed": False, **response}
    with pytest.raises(HTTPException) as error:
        uploads.authorize(UID, "Lecture 3 – Cells.pdf", "pdf", 1024, False)
    assert_error(error, filename)


def test_grant_uses_safe_path_and_completion_is_one_time(database):
    def authorize(body):
        assert body["p_path"].startswith(f"{UID}/{body['p_id']}/")
        assert body["p_path"].endswith("lecture-3-cells.pdf")
        return {"allowed": True, "id": body["p_id"], "user_id": UID, "file_path": body["p_path"],
                "declared_bytes": body["p_bytes"], "status": "pending", "expires_at": "2026-12-25T12:00:00Z"}
    database.rpc_handlers["stage2_upload_authorize"] = authorize
    grant = uploads.authorize(UID, "Lecture 3 – Cells.pdf", "pdf", 1024, True)
    assert grant.declared_bytes == 1024
    database.rpc_handlers["stage2_upload_complete"] = lambda body: {"allowed": False}
    with pytest.raises(HTTPException) as error:
        uploads.complete(UID, grant.upload_id, grant.file_path)
    assert_error(error, "error.upload-not-authorised.json")


def test_rate_example_and_fail_closed(database):
    database.rpc_handlers["stage2_rate_check"] = lambda body: {"allowed": False}
    with pytest.raises(HTTPException) as error:
        shared_rate_limit.check(UID, 30, 60)
    assert_error(error, "error.rate-limit.json")
    database.before = lambda request: (_ for _ in ()).throw(ConnectionError("fixture outage"))
    for action in (lambda: limits.consume(UID, "quiz"), lambda: shared_rate_limit.check(UID, 30, 60), lambda: uploads.authorize(UID, "file.pdf", "pdf", 1024, True)):
        with pytest.raises(HTTPException) as error:
            action()
        assert error.value.status_code == 503
    # Refunds are best effort, never a new exception over the original failure.
    limits.give_back(UID, "quiz", day="2026-12-24")


def test_plan_missing_row_admin_and_cache_expiry(database, monkeypatch):
    assert limits.plan_of(UID) == "free"
    database.tables["users"].append({"id": UID, "plan_type": "pro", "email": "owner@example.test"})
    assert limits.plan_of(UID) == "pro"
    monkeypatch.setattr(limits, "get_settings", lambda: type("Settings", (), {"get_admin_emails": lambda self: {"owner@example.test"}})())
    assert limits.plan_of(UID) == "admin"
    clock = [10]
    monkeypatch.setattr(limits.time, "monotonic", lambda: clock[0])
    assert limits.limit_value("file_bytes") == 20971520
    database.tables["plan_limits"][0]["value"] = 1024
    clock[0] = 69
    assert limits.limit_value("file_bytes") == 20971520
    clock[0] = 70
    assert limits.limit_value("file_bytes") == 1024


def test_spend_context_draw_settle_alerts_and_outage(database, monkeypatch, caplog):
    import asyncio
    rid = str(uuid4())
    database.rpc_handlers.update({
        "stage2_spend_reserve": lambda body: {"allowed": True, "id": rid, "reserved": "0.01", "alert50": True, "alert80": True},
        "stage2_spend_draw": lambda body: {"allowed": True, "draw_id": str(uuid4())},
        "stage2_spend_settle": lambda body: {"allowed": True},
        "stage2_spend_close": lambda body: True,
    })
    messages = []
    monkeypatch.setattr(spend.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(spend.sentry_sdk, "capture_message", lambda message, **kwargs: messages.append(message))
    assert spend.current() is None
    with spend.reservation(UID, "quiz", "session", "0.01") as item:
        assert spend.current() is item
        spend.draw("0.002")
        spend.settle("0.001")
    assert spend.current() is None
    assert len(messages) == 2
    assert caplog.text.count("Monthly model budget reached") == 2
    assert issubclass(spend.SpendStopped, SpendCapReached)
    # main resets logging with force=True; import after checking captured alerts.
    from app.main import spend_cap_exception_handler
    example = json.loads((FIXTURES / "error.spend-stopped.json").read_text())
    response = asyncio.run(spend_cap_exception_handler(None, spend.SpendStopped("fixture cap")))
    assert response.status_code == example["status"]
    assert json.loads(response.body) == example["body"]
    with pytest.raises(SpendCapReached):
        spend.draw("0.01")
    database.before = lambda request: (_ for _ in ()).throw(ConnectionError("fixture outage"))
    with pytest.raises(SpendCapReached):
        spend.reserve(UID, "quiz", "session2", "0.01")
