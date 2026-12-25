from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from app.core import rate_limit


@pytest.fixture
def clock(monkeypatch):
    clock = Mock(return_value=100)
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=clock))
    return clock


def test_check_removes_idle_keys_and_keeps_active_limits(clock):
    limiter = rate_limit.InMemoryRateLimiter(window_seconds=10, requests_per_window=1)
    limiter.check("idle")
    assert "idle" in limiter.buckets

    clock.return_value = 101
    limiter.check("active")
    clock.return_value = 111
    limiter.check("another-user")

    assert "idle" not in limiter.buckets
    with pytest.raises(HTTPException) as exc:
        limiter.check("active")
    assert exc.value.status_code == 429
    assert exc.value.detail == "Rate limit exceeded. Please slow down and try again."
    limiter.check("idle")


def test_idle_cleanup_uses_each_keys_window(clock):
    limiter = rate_limit.InMemoryRateLimiter(window_seconds=10, requests_per_window=1)
    limiter.check("short", window_seconds=5)
    limiter.check("long", window_seconds=20)

    clock.return_value = 106
    limiter.check("another-user")

    assert "short" not in limiter.buckets
    clock.return_value = 111
    with pytest.raises(HTTPException) as exc:
        limiter.check("long", window_seconds=20)
    assert exc.value.status_code == 429

    clock.return_value = 121
    limiter.check("another-user")
    assert "long" not in limiter.buckets


def test_cleanup_keeps_active_hits_after_clock_moves_back(clock):
    limiter = rate_limit.InMemoryRateLimiter(window_seconds=10, requests_per_window=2)
    limiter.check("active")
    clock.return_value = 98
    limiter.check("active")

    clock.return_value = 109
    limiter.check("another-user")

    with pytest.raises(HTTPException) as exc:
        limiter.check("active", requests_per_window=1)
    assert exc.value.status_code == 429
