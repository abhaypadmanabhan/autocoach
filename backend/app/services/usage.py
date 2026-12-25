import logging
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException

from app.config import get_settings
from app.core.supabase import supabase_admin

logger = logging.getLogger(__name__)

# Limits
QUIZ_LIMIT = 5
MAX_USAGE_UPDATE_RETRIES = 5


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
    """Check if plan type is pro."""
    return (plan_type or "").lower().strip() == "pro"


def is_pro_user(user_id: str | UUID) -> bool:
    """Check if user has pro plan."""
    try:
        res = (
            supabase_admin.table("users")
            .select("plan_type")
            .eq("id", str(user_id))
            .single()
            .execute()
        )
        data = _as_dict(getattr(res, "data", None))
        return is_pro(data.get("plan_type"))
    except Exception:
        # #31: some DBs may not have users.plan_type yet; fail closed, never 500.
        return False


def is_admin_user(user_id: str | UUID) -> bool:
    """Check if user email is configured for unlimited access."""
    admin_emails = get_settings().get_admin_emails()
    if not admin_emails:
        return False

    try:
        res = (
            supabase_admin.table("users")
            .select("email")
            .eq("id", str(user_id))
            .single()
            .execute()
        )
        email = str(_as_dict(getattr(res, "data", None)).get("email") or "")
        return email.strip().lower() in admin_emails
    except Exception:
        return False


def has_unlimited(user_id: str | UUID) -> bool:
    """Return whether the user bypasses usage quotas."""
    return is_pro_user(user_id) or is_admin_user(user_id)


def _build_limit_error(limit_type: str, limit: int, message: str) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail={
            "error": "daily_limit_reached",
            "type": limit_type,
            "limit": limit,
            "message": message,
        },
    )


def _read_counter(uid: str, day: str, field: str) -> int:
    res = (
        supabase_admin.table("user_daily_usage")
        .select(field)
        .eq("user_id", uid)
        .eq("date", day)
        .single()
        .execute()
    )
    return int(_as_dict(res.data).get(field, 0))


def _swap_counter(uid: str, day: str, field: str, current: int, new: int) -> bool:
    """Write `new` only while the stored value is still `current`."""
    res = (
        supabase_admin.table("user_daily_usage")
        .update({field: new, "updated_at": datetime.now(timezone.utc).isoformat()})
        .eq("user_id", uid)
        .eq("date", day)
        .eq(field, current)
        .execute()
    )
    return bool(res.data)


def _consume_usage_or_raise(
    user_id: UUID,
    *,
    day: str,
    field: str,
    limit: int,
    limit_type: str,
    message: str,
) -> int:
    """Atomically increment usage with optimistic retry and limit enforcement.

    The day's row must already exist (`get_or_create_daily_usage`)."""
    uid = str(user_id)
    for _ in range(MAX_USAGE_UPDATE_RETRIES):
        current_value = _read_counter(uid, day, field)
        if current_value >= limit:
            raise _build_limit_error(limit_type, limit, message)
        if _swap_counter(uid, day, field, current_value, current_value + 1):
            return current_value + 1

    raise HTTPException(
        status_code=503,
        detail="Failed to update daily usage due to high contention. Please retry.",
    )


def consume_quiz_usage_or_429(user_id: UUID, day: str | None = None) -> int:
    """Atomically consume one quiz from the quota of `day` (default today) or
    raise 429. Returns the new count, or 0 when an unlimited user was not
    counted."""
    if has_unlimited(user_id):
        return 0

    day = day or _get_today_str()
    usage = get_or_create_daily_usage(user_id, day)
    allowed = QUIZ_LIMIT + usage.get("extra_quizzes", 0)

    return _consume_usage_or_raise(
        user_id,
        day=day,
        field="quizzes_used",
        limit=allowed,
        limit_type="quiz",
        message=f"You've reached your daily quiz limit of {allowed}.",
    )


def refund_quiz_usage(user_id: UUID, day: str) -> None:
    """Give back one quiz counted on `day` whose session could not be created.

    Never raises: the caller is already reporting the failure that matters."""
    uid = str(user_id)
    try:
        for _ in range(MAX_USAGE_UPDATE_RETRIES):
            used = _read_counter(uid, day, "quizzes_used")
            if used <= 0 or _swap_counter(uid, day, "quizzes_used", used, used - 1):
                return
        logger.error("Quiz refund for user %s on %s lost every retry", uid, day)
    except Exception:
        logger.exception("Quiz refund for user %s on %s failed", uid, day)


def enforce_review_limit_or_429(user_id: UUID) -> None:
    """Refuse a review session once today's review sessions reach the cap.

    Counts sessions instead of keeping a counter, so two requests in the same
    instant can both pass."""
    if has_unlimited(user_id):
        return

    limit = get_settings().review_sessions_daily_limit
    started_today = (
        supabase_admin.table("quiz_sessions")
        .select("id", count="exact")
        .eq("user_id", str(user_id))
        .eq("session_type", "review")
        .gte("created_at", f"{_get_today_str()}T00:00:00+00:00")
        .limit(1)
        .execute()
    )
    if started_today.count >= limit:
        raise _build_limit_error(
            "review", limit, f"You've reached your daily review limit of {limit}."
        )
