import time
from _thread import LockType
from collections import deque
from dataclasses import dataclass, field
from threading import Lock

from fastapi import HTTPException, Depends

from app.api.routes.documents import get_user_id_from_token
from app.core import limits, shared_rate_limit


_SWEEP_INTERVAL_SECONDS = 1


def enforce_write_rate_limit(user_id=Depends(get_user_id_from_token)):
    """All write routes share one window, including the document routes."""
    shared_rate_limit.check(
        key=f"write:{user_id}",
        limit=limits.limit_value("rate_writes_per_minute"),
        window_seconds=60,
    )
    return user_id


@dataclass
class InMemoryRateLimiter:
    window_seconds: int
    requests_per_window: int
    buckets: dict[str, deque[float]] = field(default_factory=dict)
    _bucket_windows: dict[str, int] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _next_sweep_at: float = field(default=0, init=False, repr=False, compare=False)
    _lock: LockType = field(default_factory=Lock, init=False, repr=False, compare=False)

    def check(
        self,
        key: str,
        requests_per_window: int | None = None,
        window_seconds: int | None = None,
    ) -> None:
        limit = (
            requests_per_window
            if requests_per_window is not None
            else self.requests_per_window
        )
        window = window_seconds if window_seconds is not None else self.window_seconds
        with self._lock:
            now = time.time()
            cutoff = now - window
            bucket = self.buckets.get(key)
            if bucket is None:
                bucket = deque()
            while bucket and bucket[0] < cutoff:
                bucket.popleft()

            limited = len(bucket) >= limit
            if not limited:
                bucket.append(now)
            if bucket:
                self.buckets[key] = bucket
                self._bucket_windows[key] = window
            else:
                self.buckets.pop(key, None)
                self._bucket_windows.pop(key, None)

            if now >= self._next_sweep_at:
                self._sweep_idle_buckets(now)
                self._next_sweep_at = now + _SWEEP_INTERVAL_SECONDS

        if limited:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded. Please slow down and try again.",
            )

    def _sweep_idle_buckets(self, now: float) -> None:
        idle_keys = []
        for key, bucket in self.buckets.items():
            cutoff = now - self._bucket_windows.get(key, self.window_seconds)
            # Start at the newest entry, but account for wall-clock jumps.
            if all(hit < cutoff for hit in reversed(bucket)):
                idle_keys.append(key)
        for key in idle_keys:
            del self.buckets[key]
            self._bucket_windows.pop(key, None)


rate_limiter = InMemoryRateLimiter(window_seconds=60, requests_per_window=60)
