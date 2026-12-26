"""Explicit offline money edges for older service unit tests.

The integration gates use real PostgreSQL; these helpers never replace a
boundary globally or change production behavior in test mode.
"""
from decimal import Decimal
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.config import Settings
from app.core import limits, shared_rate_limit, spend
from tests.fake_postgrest import FakePostgrest

PLAN = {"free": {"quiz": 5, "review": 5, "documents": 2, "questions_per_session": 10},
        "pro": {"quiz": 50, "review": 50, "documents": 60, "questions_per_session": 10},
        "admin": {"quiz": 200, "review": 200, "documents": 200, "questions_per_session": 20},
        "service": {"rate_writes_per_minute": 30}}


class MoneyDatabase(FakePostgrest):
    def __init__(self, **tables):
        self.lock = RLock()
        tables.setdefault("plan_limits", [{"plan": p, "key": k, "value": v}
                          for p, keys in PLAN.items() for k, v in keys.items()])
        super().__init__(**tables)
        self.rpc_handlers.update(stage2_identity=self.identity, stage2_count=self.count,
            stage2_give_back=self.give_back, stage2_rate_check=lambda body: {"allowed": True})

    def _serve(self, request):
        with self.lock:
            return super()._serve(request)

    def identity(self, body):
        row = next((u for u in self.tables["users"] if u["id"] == body["p_user"]), {})
        return {"plan": row.get("plan_type", "free"), "email": "", "email_confirmed": False}

    def count(self, body):
        uid, day, key = body["p_user"], body["p_day"], body["p_key"]
        plan = body.get("p_admin") or self.identity(body)["plan"]
        cap = PLAN[plan][key]
        if key == "quiz":
            rows = self.tables["user_daily_usage"]
            row = next((r for r in rows if r["user_id"] == uid and r["date"] == day), None)
            if row is None:
                row = {"user_id": uid, "date": day, "quizzes_used": 0, "extra_quizzes": 0}
                rows.append(row)
            cap += row["extra_quizzes"]
            field = "quizzes_used"
        else:
            rows = self.tables["usage_counters"]
            row = next((r for r in rows if r["user_id"] == uid and r["date"] == day and r["key"] == key), None)
            if row is None:
                row = {"user_id": uid, "date": day, "key": key, "count": 0}
                rows.append(row)
            field = "count"
        allowed = row[field] + body["p_amount"] <= cap
        if allowed:
            row[field] += body["p_amount"]
        return {"allowed": allowed, "count": row[field], "limit": cap}

    def give_back(self, body):
        table, field = ("user_daily_usage", "quizzes_used") if body["p_key"] == "quiz" else ("usage_counters", "count")
        for row in self.tables[table]:
            if row["user_id"] == body["p_user"] and row["date"] == body["p_day"]:
                row[field] = max(0, row[field] - body["p_amount"])
        return True


@pytest.fixture(autouse=True)
def offline_money(monkeypatch):
    """Only imported by legacy unit modules that already fake every I/O edge."""
    cfg = Settings(_env_file=None, qdrant_url="http://localhost", qdrant_api_key="dummy")
    from app.services import session_manager
    monkeypatch.setattr(session_manager, "get_settings", lambda: cfg)
    monkeypatch.setattr(shared_rate_limit, "check", MagicMock())
    monkeypatch.setattr(limits, "plan_of", lambda uid: "free")
    monkeypatch.setattr(limits, "limit_value", lambda key, plan="service": PLAN[plan][key])
    def reserve(uid, feature, ref, amount, **kw):
        item_id = str(uuid4())
        table_data = getattr(session_manager.supabase_admin, "tables", None)
        row = {"id": item_id, "user_id": str(uid), "feature": feature, "ref": str(ref), "reserved": str(amount), "status": "open", "expires_at": "2099-01-01T00:00:00Z"}
        if isinstance(table_data, dict):
            table_data["spend_reservations"].append(row)
        def draw(maximum):
            if isinstance(table_data, dict):
                table_data["spend_draws"].append({"id": str(uuid4()), "reservation_id": item_id})
        def close():
            row["status"] = "closed"
        return SimpleNamespace(id=item_id, user_id=str(uid), feature=feature,
            ref=str(ref), reserved=Decimal(str(amount)), draw=MagicMock(side_effect=draw), settle=MagicMock(), close=MagicMock(side_effect=close))
    monkeypatch.setattr(spend, "reserve", reserve)
