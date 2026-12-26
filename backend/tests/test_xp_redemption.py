
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient

import app.config

# Mock config
settings_mock = MagicMock()
settings_mock.supabase_url = "http://test"
settings_mock.supabase_publishable_key = "test"
settings_mock.supabase_secret_key = "test"
settings_mock.qdrant_url = "http://test"
settings_mock.qdrant_api_key = "test"
settings_mock.kimi_api_key = "test"
settings_mock.max_document_mb = 10
settings_mock.max_documents_per_user = 10
settings_mock.max_quiz_sessions_per_day = 5
settings_mock.quiz_requests_per_minute = 60
settings_mock.environment = "test"
settings_mock.get_cors_origins.return_value = ["*"]

app.config.get_settings = lambda: settings_mock

from app.main import app
from app.api.routes.documents import get_user_id_from_token
from app.api.routes import xp as xp_route

client = TestClient(app)
user_id = str(uuid4())


async def override_get_user_id_from_token():
    return user_id


app.dependency_overrides[get_user_id_from_token] = override_get_user_id_from_token


def _mock_supabase() -> MagicMock:
    mock_supabase = MagicMock()
    
    # Tables
    users_table = MagicMock()
    daily_usage_table = MagicMock()
    
    def table_side_effect(name: str):
        if name == "users":
            return users_table
        if name == "user_daily_usage":
            return daily_usage_table
        return MagicMock()

    mock_supabase.table.side_effect = table_side_effect
    return mock_supabase


def test_redeem_xp_insufficient_balance(mocker):
    mock_sb = _mock_supabase()
    mocker.patch.object(xp_route, "supabase_admin", mock_sb)
    
    # Mock user stats fetch returning low XP
    mock_sb.table("users").select().eq().single().execute.return_value = MagicMock(
        data={"total_xp": 50}
    )
    
    res = client.post("/xp/redeem", json={"amount": 100})
    
    assert res.status_code == 400
    assert "Insufficient XP" in res.json()["detail"]


def test_redeem_xp_success(mocker):
    mock_sb = _mock_supabase()
    mocker.patch.object(xp_route, "supabase_admin", mock_sb)
    mocker.patch("app.api.routes.xp.get_or_create_daily_usage", return_value={
        "extra_quizzes": 0,
        "date": "2024-01-01"
    })
    
    # 1. Fetch user (sufficient XP)
    mock_sb.table("users").select().eq().single().execute.return_value = MagicMock(
        data={"total_xp": 150}
    )
    
    # 2. Update user (deduct XP)
    mock_sb.table("users").update().eq().eq().execute.return_value = MagicMock(
        data=[{"total_xp": 50}]
    )
    
    # 3. Update daily usage (add credit)
    mock_sb.table("user_daily_usage").update().eq().eq().eq().execute.return_value = MagicMock(
        data=[{"extra_quizzes": 1}]
    )
    
    res = client.post("/xp/redeem", json={"amount": 100})
    
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["new_total_xp"] == 50
    assert data["credits_added"] == 1


def test_redeem_xp_refund_on_failure(mocker):
    mock_sb = _mock_supabase()
    mocker.patch.object(xp_route, "supabase_admin", mock_sb)
    mocker.patch("app.api.routes.xp.get_or_create_daily_usage", return_value={
        "extra_quizzes": 0,
        "date": "2024-01-01"
    })

    # 1. Fetch user (sufficient XP)
    mock_sb.table("users").select().eq().single().execute.return_value = MagicMock(
        data={"total_xp": 150}
    )

    # 2. Update user (deduct XP) - Success
    mock_sb.table("users").update().eq().eq().execute.return_value = MagicMock(
        data=[{"total_xp": 50}]
    )

    # 3. Update daily usage - Failure
    mock_sb.table("user_daily_usage").update().eq().eq().eq().execute.side_effect = Exception("DB Error")

    # Reset the update mock so setup .update() calls above don't inflate the count.
    mock_sb.table("users").update.reset_mock()

    res = client.post("/xp/redeem", json={"amount": 100})

    assert res.status_code == 500
    assert "Redemption failed" in res.json()["detail"]

    # Verify deduct + refund both fired with correct payloads.
    update_calls = mock_sb.table("users").update.call_args_list
    update_payloads = [call.args[0] for call in update_calls if call.args]
    assert {"total_xp": 50} in update_payloads, f"missing deduct call; got {update_payloads}"
    assert {"total_xp": 150} in update_payloads, f"missing refund call; got {update_payloads}"

    first_eq_calls = mock_sb.table("users").update.return_value.eq.call_args_list
    second_eq_calls = (
        mock_sb.table("users").update.return_value.eq.return_value.eq.call_args_list
    )
    eq_predicates = [
        call.args for call in [*first_eq_calls, *second_eq_calls] if call.args
    ]
    assert ("total_xp", 50) in eq_predicates


def test_redeem_xp_cas_mismatch_returns_409(mocker):
    """Concurrent-update CAS contract: if the optimistic `eq('total_xp', current_xp)`
    predicate matches zero rows, the route raises 409 and never grants credit."""
    mock_sb = _mock_supabase()
    mocker.patch.object(xp_route, "supabase_admin", mock_sb)
    grant_credit = mocker.patch("app.api.routes.xp.get_or_create_daily_usage")

    mock_sb.table("users").select().eq().single().execute.return_value = MagicMock(
        data={"total_xp": 150}
    )

    # CAS mismatch: another request already deducted, so WHERE total_xp=150 returns no rows.
    mock_sb.table("users").update().eq().eq().execute.return_value = MagicMock(data=[])

    res = client.post("/xp/redeem", json={"amount": 100})

    assert res.status_code == 409
    assert "concurrent" in res.json()["detail"].lower()
    grant_credit.assert_not_called()
    # And no update on user_daily_usage was attempted.
    mock_sb.table("user_daily_usage").update.assert_not_called()


from tests.money_fakes import offline_money  # explicit offline unit edges


def test_credit_compare_and_swap_rereads_once_then_succeeds(monkeypatch):
    from app.services import usage
    from tests.money_fakes import MoneyDatabase
    uid = str(uuid4())
    db = MoneyDatabase(users=[{"id": uid, "total_xp": 150}], user_daily_usage=[{
        "user_id": uid, "date": usage._get_today_str(), "quizzes_used": 0, "extra_quizzes": 0}])
    misses = []
    def race(request):
        if request.method == "PATCH" and request.url.path == "/user_daily_usage" and not misses:
            misses.append(True)
            db.tables["user_daily_usage"][0]["extra_quizzes"] = 1
    db.before = race
    monkeypatch.setattr(xp_route, "supabase_admin", db)
    monkeypatch.setattr(usage, "supabase_admin", db)
    assert xp_route.redeem_xp(uid).success
    assert db.tables["users"][0]["total_xp"] == 50
    assert db.tables["user_daily_usage"][0]["extra_quizzes"] == 2
    writes = db.sent("PATCH", "user_daily_usage")
    assert len(writes) == 2
    assert [r.url.params["extra_quizzes"] for r in writes] == ["eq.0", "eq.1"]


def test_credit_compare_and_swap_two_misses_refunds_xp(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app.services import usage
    from tests.money_fakes import MoneyDatabase
    uid = str(uuid4())
    db = MoneyDatabase(users=[{"id": uid, "total_xp": 150}], user_daily_usage=[{
        "user_id": uid, "date": usage._get_today_str(), "quizzes_used": 0, "extra_quizzes": 0}])
    def race(request):
        if request.method == "PATCH" and request.url.path == "/user_daily_usage":
            db.tables["user_daily_usage"][0]["extra_quizzes"] += 1
    db.before = race
    monkeypatch.setattr(xp_route, "supabase_admin", db)
    monkeypatch.setattr(usage, "supabase_admin", db)
    with pytest.raises(HTTPException) as refused:
        xp_route.redeem_xp(uid)
    assert refused.value.status_code == 500
    assert db.tables["users"][0]["total_xp"] == 150
    assert len(db.sent("PATCH", "user_daily_usage")) == 2
