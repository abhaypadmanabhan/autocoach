from datetime import datetime, timezone
from uuid import UUID

from app.core import limits
from app.core.supabase import supabase_admin


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _get_today_str() -> str:
    """Return today's date as ISO string (YYYY-MM-DD)."""
    return datetime.now(timezone.utc).date().isoformat()


def _ensure_usage_row(uid: str, day: str) -> None:
    """Create the day's row if it is missing; never change one that exists.

    Only the key is sent (the counters default to 0 in the database) and
    duplicates are ignored, so this can never reset a count."""
    supabase_admin.table("user_daily_usage").upsert(
        {"user_id": uid, "date": day},
        on_conflict="user_id, date",
        ignore_duplicates=True,
    ).execute()


def get_or_create_daily_usage(user_id: str | UUID, day: str | None = None) -> dict:
    """Fetch the usage row for `day` (default today) or create it if missing."""
    day = day or _get_today_str()
    uid = str(user_id)

    # Try to fetch
    res = (
        supabase_admin.table("user_daily_usage")
        .select("*")
        .eq("user_id", uid)
        .eq("date", day)
        .maybe_single()
        .execute()
    )
    data = _as_dict(getattr(res, "data", None))
    if data:
        return data

    _ensure_usage_row(uid, day)

    created_res = (
        supabase_admin.table("user_daily_usage")
        .select("*")
        .eq("user_id", uid)
        .eq("date", day)
        .maybe_single()
        .execute()
    )

    return _as_dict(getattr(created_res, "data", None)) or {
        "user_id": uid,
        "date": day,
        "quizzes_used": 0,
        "extra_quizzes": 0,
    }


def is_pro(plan_type: str | None) -> bool:
    return (plan_type or "").strip().lower() == "pro"


def consume_quiz_usage_or_429(user_id: str | UUID, day: str | None = None) -> int:
    """The database checks and counts all plans in the same statement."""
    return limits.consume(user_id, "quiz", day=day)


def refund_quiz_usage(user_id: str | UUID, day: str) -> None:
    limits.give_back(user_id, "quiz", day=day)


def enforce_review_limit_or_429(user_id: str | UUID, day: str | None = None) -> int:
    return limits.consume(user_id, "review", day=day)
