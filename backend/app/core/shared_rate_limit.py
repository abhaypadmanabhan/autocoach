"""One PostgreSQL-backed fixed window shared by all backend workers."""
from fastapi import HTTPException

from app.core.limits import _rpc, _unavailable


def check(key: str, limit: int, window_seconds: int) -> None:
    result = _rpc("stage2_rate_check", {"p_key": key, "p_limit": limit, "p_window": window_seconds})
    if not isinstance(result, dict) or "allowed" not in result:
        raise _unavailable()
    if not result["allowed"]:
        raise HTTPException(429, detail="Rate limit exceeded. Please slow down and try again.")


def cleanup() -> int:
    return int(_rpc("stage2_rate_cleanup", {}))
