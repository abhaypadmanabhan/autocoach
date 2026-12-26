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
    def identity(body):
        row = next((r for r in fake.tables["users"] if r["id"] == body["p_user"]), {})
        auth = next((r for r in fake.tables["auth_users"] if r["id"] == body["p_user"]), {})
        return {"plan": "pro" if str(row.get("plan_type", "")).strip().lower() == "pro" else "free", "email": auth.get("email"), "email_confirmed": auth.get("email_confirmed_at") is not None}
    fake.rpc_handlers["stage2_identity"] = identity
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


def test_consume_counts_against_the_callers_day(database):
    database.rpc_handlers["stage2_count"] = lambda body: {"allowed": True, "count": 1, "limit": 5}
    assert limits.consume(UID, "quiz", day="2026-12-24") == 1
    assert json.loads(database.requests[-1].content)["p_day"] == "2026-12-24"
    limits.consume(UID, "quiz")
    assert json.loads(database.requests[-1].content)["p_day"] == limits._day()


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
    database.tables["auth_users"].append({"id": UID, "email": "owner@example.test", "email_confirmed_at": "2026-12-25T00:00:00Z"})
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


@pytest.mark.parametrize("body_error", [False, True])
def test_close_failure_never_replaces_result_or_original_error(database, body_error, caplog):
    database.rpc_handlers["stage2_spend_reserve"] = lambda body: {"allowed": True, "id": str(uuid4()), "reserved": "1"}
    database.rpc_handlers["stage2_spend_close"] = lambda body: False
    if body_error:
        with pytest.raises(TimeoutError, match="original failure"):
            with spend.reservation(UID, "quiz", "close-failure", "1"):
                raise TimeoutError("original failure")
    else:
        def successful_result():
            with spend.reservation(UID, "quiz", "close-failure", "1"):
                return "paid result"
        assert successful_result() == "paid result"
    assert "close" in caplog.text.lower()


def test_admin_email_is_from_sign_in_identity(database, monkeypatch):
    database.tables["users"].append({"id": UID, "email": "owner@example.test", "plan_type": "free"})
    database.rpc_handlers["stage2_identity"] = lambda body: {"plan": "free", "email": "student@example.test", "email_confirmed": True}
    monkeypatch.setattr(limits, "get_settings", lambda: SimpleNamespace(get_admin_emails=lambda: {"owner@example.test"}))
    assert limits.plan_of(UID) == "free"


def test_over_ceiling_settlement_logs_once_and_clears_draw(database, caplog):
    database.rpc_handlers.update({
        "stage2_spend_reserve": lambda body: {"allowed": True, "id": str(uuid4()), "reserved": "1"},
        "stage2_spend_draw": lambda body: {"allowed": True, "draw_id": str(uuid4())},
        "stage2_spend_settle": lambda body: {"allowed": True, "over": True},
        "stage2_spend_close": lambda body: True,
    })
    with spend.reservation(UID, "quiz", "over", "1"):
        spend.draw("0.01")
        spend.settle("0.0101")
        spend.draw("0.01")
    assert caplog.text.count("exceeded its draw ceiling") == 1


def test_reject_wrapper_reports_whether_a_grant_was_released(database):
    database.rpc_handlers["stage2_upload_reject"] = lambda body: {"allowed": True}
    assert uploads.reject(UID, "44444444-4444-4444-8444-444444444444") is True
    assert json.loads(database.requests[-1].content) == {"p_user": UID, "p_id": "44444444-4444-4444-8444-444444444444"}
    database.rpc_handlers["stage2_upload_reject"] = lambda body: {"allowed": False}
    assert uploads.reject(UID, "44444444-4444-4444-8444-444444444444") is False


def test_upload_cost_and_cancel_wrappers(database):
    database.rpc_handlers["stage2_upload_authorize"] = lambda body: {"allowed": False, "error": "spend_cap_reached"}
    with pytest.raises(SpendCapReached):
        uploads.authorize(UID, "f.pdf", "pdf", 1000, True, ingestion_cost_usd="0.07")
    assert json.loads(database.requests[-1].content)["p_ingestion_cost"] == "0.07"
    database.rpc_handlers["stage2_upload_cancel"] = lambda body: {"allowed": True}
    assert uploads.cancel(UID, "44444444-4444-4444-8444-444444444444") is None
    assert json.loads(database.requests[-1].content)["p_user"] == UID
    database.rpc_handlers["stage2_upload_cancel"] = lambda body: {"allowed": False}
    with pytest.raises(HTTPException) as error:
        uploads.cancel(UID, "44444444-4444-4444-8444-444444444444")
    assert_error(error, "error.upload-not-authorised.json")


def test_settle_database_failure_preserves_paid_result_and_allows_next_draw(database, caplog):
    database.rpc_handlers.update({
        "stage2_spend_reserve": lambda body: {"allowed": True, "id": str(uuid4()), "reserved": "1"},
        "stage2_spend_draw": lambda body: {"allowed": True, "draw_id": str(uuid4())},
        "stage2_spend_close": lambda body: True,
    })
    def failed_settle(body):
        raise ConnectionError("fixture database failure")
    database.rpc_handlers["stage2_spend_settle"] = failed_settle
    with spend.reservation(UID, "quiz", "settlement-failure", "1"):
        spend.draw("0.01")
        spend.settle("0.005")
        spend.draw("0.01")
        database.rpc_handlers["stage2_spend_settle"] = lambda body: {"allowed": True}
        spend.settle("0.005")
    assert "settle" in caplog.text.lower()


def test_admin_requires_confirmed_sign_in_email(database, monkeypatch):
    monkeypatch.setattr(limits, "get_settings", lambda: SimpleNamespace(get_admin_emails=lambda: {"owner@example.test"}))
    database.rpc_handlers["stage2_identity"] = lambda body: {"plan": "free", "email": "owner@example.test", "email_confirmed": False}
    assert limits.plan_of(UID) == "free"
    database.rpc_handlers["stage2_identity"] = lambda body: {"plan": "free", "email": "owner@example.test", "email_confirmed": True}
    assert limits.plan_of(UID) == "admin"


@pytest.mark.parametrize("entry", ["consume", "reserve", "reservation", "authorize"])
def test_deleted_account_returns_exact_401(database, entry):
    refusal = lambda body: {"allowed": False, "error": "account_deleted"}
    database.rpc_handlers.update({"stage2_count": refusal, "stage2_spend_reserve": refusal, "stage2_upload_authorize": refusal})
    with pytest.raises(HTTPException) as error:
        if entry == "consume":
            limits.consume(UID, "quiz")
        elif entry == "reserve":
            spend.reserve(UID, "quiz", "deleted", "0.05")
        elif entry == "reservation":
            with spend.reservation(UID, "quiz", "deleted", "0.05"):
                pytest.fail("a deleted account entered the reservation body")
        else:
            uploads.authorize(UID, "f.pdf", "pdf", 1000, True)
    assert error.value.status_code == 401
    assert error.value.detail == "This account has been deleted."
    assert spend.current() is None
    assert not any(r.url.path in {"/rpc/stage2_spend_draw", "/rpc/stage2_spend_close"} for r in database.requests)
