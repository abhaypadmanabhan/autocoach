"""The daily quiz counter must survive every request that touches its row.

The database is faked at the HTTP level, so these tests see the exact upsert
the code sends. Before the fix, each count first reset the row to zero and the
daily limit never held."""

import json
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes import xp as xp_route
from app.services import usage
from fake_postgrest import FakePostgrest


@pytest.fixture
def user_id():
    return uuid4()


@pytest.fixture
def db(user_id):
    fake = FakePostgrest(
        users=[{"id": str(user_id), "email": "s@example.com", "plan_type": "free", "total_xp": 250}]
    )
    settings = MagicMock()
    settings.get_admin_emails.return_value = set()
    with patch.object(usage, "supabase_admin", fake), \
         patch.object(xp_route, "supabase_admin", fake), \
         patch.object(usage, "get_settings", return_value=settings):
        yield fake


def _row(user_id, **counters) -> dict:
    return {
        "user_id": str(user_id), "date": usage._get_today_str(),
        "quizzes_used": 0, "extra_quizzes": 0, **counters,
    }


def test_two_quiz_starts_leave_the_count_at_two(db, user_id):
    assert usage.consume_quiz_usage_or_429(user_id) == 1
    assert usage.consume_quiz_usage_or_429(user_id) == 2
    assert db.tables["user_daily_usage"][0]["quizzes_used"] == 2


def test_the_sixth_start_is_refused_on_every_later_attempt(db, user_id):
    for _ in range(usage.QUIZ_LIMIT):
        usage.consume_quiz_usage_or_429(user_id)

    for _ in range(3):
        with pytest.raises(HTTPException) as refused:
            usage.consume_quiz_usage_or_429(user_id)
        assert refused.value.status_code == 429
        assert refused.value.detail["type"] == "quiz"
    assert db.tables["user_daily_usage"][0]["quizzes_used"] == usage.QUIZ_LIMIT


def test_creating_the_row_cannot_overwrite_one_that_exists(db, user_id):
    """The exact upsert: no counter in the body, and duplicates are ignored."""
    usage.consume_quiz_usage_or_429(user_id)

    upserts = db.sent("POST", "user_daily_usage")
    assert upserts
    for request in upserts:
        assert "resolution=ignore-duplicates" in request.headers["prefer"]
        assert set(json.loads(request.content)) == {"user_id", "date"}


def test_a_row_created_by_another_request_keeps_its_count(db, user_id):
    """Another worker creates and counts the row between our read and our create."""
    def other_worker(request):
        if request.method == "POST" and not db.tables["user_daily_usage"]:
            db.tables["user_daily_usage"].append(_row(user_id, quizzes_used=3))

    db.before = other_worker
    assert usage.get_or_create_daily_usage(user_id)["quizzes_used"] == 3


def test_a_redeemed_credit_and_the_count_survive_each_other(db, user_id):
    from fastapi.testclient import TestClient
    from app.api.routes.documents import get_user_id_from_token
    from app.main import app

    db.tables["user_daily_usage"].append(_row(user_id, quizzes_used=usage.QUIZ_LIMIT))
    before = dict(app.dependency_overrides)
    app.dependency_overrides[get_user_id_from_token] = lambda: user_id
    try:
        assert TestClient(app).post("/xp/redeem").status_code == 200
    finally:
        app.dependency_overrides = before

    assert usage.consume_quiz_usage_or_429(user_id) == usage.QUIZ_LIMIT + 1
    with pytest.raises(HTTPException):
        usage.consume_quiz_usage_or_429(user_id)
    row = db.tables["user_daily_usage"][0]
    assert (row["quizzes_used"], row["extra_quizzes"]) == (usage.QUIZ_LIMIT + 1, 1)
