"""Backend-only limit reads and atomic counters. Database failures refuse work."""
import logging
import time
from datetime import datetime, timezone
from threading import Lock
from uuid import UUID

from fastapi import HTTPException

from app.config import get_settings
from app.core.supabase import supabase_admin

logger = logging.getLogger(__name__)
_cache: dict[tuple[str, str], tuple[float, int]] = {}
_cache_lock = Lock()


def _unavailable() -> HTTPException:
    return HTTPException(503, detail="Limits are temporarily unavailable. Please try again.")


def _rpc(name: str, params: dict) -> object:
    try:
        data = supabase_admin.rpc(name, params).execute().data
        if data is None:
            raise ValueError("empty limit response")
    except Exception as error:
        logger.error("Limit database call %s failed (%s)", name, type(error).__name__)
        raise _unavailable() from None
    if isinstance(data, dict) and data.get("error") == "account_deleted":
        raise HTTPException(401, detail="This account has been deleted.")
    return data


def _day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def plan_of(user_id: str | UUID) -> str:
    row = _rpc("stage2_identity", {"p_user": str(user_id)})
    if not isinstance(row, dict) or row.get("plan") not in {"free", "pro"}:
        raise _unavailable()
    if row.get("email_confirmed") is True and str(row.get("email") or "").strip().lower() in get_settings().get_admin_emails():
        return "admin"
    return row["plan"]


def limit_value(key: str, plan: str = "service") -> int:
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get((plan, key))
        if cached and now < cached[0]:
            return cached[1]
    try:
        data = supabase_admin.table("plan_limits").select("value").eq("plan", plan).eq("key", key).execute().data
        value = int(data[0]["value"])
        if value < 0:
            raise ValueError("negative limit")
    except Exception as error:
        logger.error("Limit lookup failed for %s/%s (%s)", plan, key, type(error).__name__)
        raise _unavailable() from None
    with _cache_lock:
        _cache[(plan, key)] = (now + 60, value)
    return value


class LimitReached(HTTPException):
    def __init__(self, key: str, limit: int):
        if key == "documents":
            detail = f"Document limit reached ({limit}). Please delete a document or upgrade your plan."
        else:
            message = (
                f"You've reached your daily {key} limit of {limit}."
                if key in {"quiz", "review"}
                else f"You've reached today's {key} limit of {limit}. It resets at midnight UTC."
            )
            detail = {"error": "daily_limit_reached", "type": key, "limit": limit, "message": message}
        super().__init__(429, detail=detail)


def consume(user_id: str | UUID, key: str, amount: int = 1, day: str | None = None) -> int:
    """Count against `day` (UTC, ISO date) when given, so a later give_back refunds the same day."""
    result = _rpc("stage2_count", {"p_user": str(user_id), "p_key": key, "p_amount": amount,
                                  "p_day": day or _day(), "p_admin": "admin" if plan_of(user_id) == "admin" else None})
    if not isinstance(result, dict) or "allowed" not in result:
        raise _unavailable()
    if not result["allowed"]:
        raise LimitReached(key, int(result["limit"]))
    return int(result["count"])


def give_back(user_id: str | UUID, key: str, amount: int = 1, day: str | None = None) -> None:
    """Refund the original UTC day; do not replace the caller's primary error."""
    try:
        supabase_admin.rpc("stage2_give_back", {"p_user": str(user_id), "p_key": key,
            "p_amount": amount, "p_day": day or _day()}).execute()
    except Exception as error:
        logger.error("Limit refund failed for %s (%s)", key, type(error).__name__)
