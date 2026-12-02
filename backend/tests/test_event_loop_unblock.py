"""Event-loop unblocking regression tests (#18 — Scale).

Backstory: the session route handlers were `async def` but called blocking
sync I/O (Supabase, Qdrant, the LLM) inline, freezing the single event loop.
The fix:
  * route handlers are now plain `def` → Starlette runs them in a threadpool,
    keeping blocking work OFF the loop;
  * the `get_user_id_from_token` auth dependency (still `async`) offloads its
    blocking `supabase_admin.auth.get_user` call via `run_in_threadpool`.

These tests guard that the loop is no longer frozen and provide the
before/after concurrency evidence the brief asks for.
"""

import asyncio
import inspect
import threading
import time
from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from app.api.routes import documents, sessions
from app.main import app


USER_ID = UUID("eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")
SESSION_ID = "ffffffff-ffff-ffff-ffff-ffffffffffff"


# ---------------------------------------------------------------------------
# 1. Regression guard: handlers must stay sync so Starlette threadpools them.
# ---------------------------------------------------------------------------


def test_session_route_handlers_are_sync():
    """A plain `def` handler is run in the threadpool; an `async def` handler
    runs on the event loop. Every session handler calls blocking session_manager
    I/O, so they MUST be sync. If someone re-adds `async`, the loop re-freezes —
    fail loudly here."""
    for fn in (
        sessions.create_quiz_session,
        sessions.get_session_status,
        sessions.get_current_quiz_question,
        sessions.submit_quiz_answer,
        sessions.get_next_question,
    ):
        assert not inspect.iscoroutinefunction(fn), (
            f"{fn.__name__} must be a plain `def` handler so Starlette runs it "
            f"in a threadpool (it calls blocking sync I/O); found `async def`."
        )


def test_auth_dependency_stays_async():
    """The auth dependency must remain `async` because it awaits
    run_in_threadpool to offload the blocking token check."""
    assert inspect.iscoroutinefunction(documents.get_user_id_from_token)


# ---------------------------------------------------------------------------
# 2. Auth dependency offloads the blocking get_user call (not run on the loop).
# ---------------------------------------------------------------------------


def test_auth_dependency_offloads_blocking_get_user():
    """`get_user_id_from_token` must route the blocking
    `supabase_admin.auth.get_user` through run_in_threadpool, not call it
    inline on the loop."""
    offloaded: list = []

    async def spy_run_in_threadpool(func, *args, **kwargs):
        offloaded.append((func, args, kwargs))
        return func(*args, **kwargs)

    fake_supa = MagicMock()
    fake_supa.auth.get_user.return_value = MagicMock(user=MagicMock(id=str(USER_ID)))

    with patch.object(documents, "run_in_threadpool", spy_run_in_threadpool), \
         patch.object(documents, "supabase_admin", fake_supa):
        result = asyncio.run(documents.get_user_id_from_token("Bearer tok-123"))

    assert result == USER_ID
    assert offloaded, "auth check must be offloaded via run_in_threadpool"
    func, args, _ = offloaded[0]
    assert func is fake_supa.auth.get_user
    assert args == ("tok-123",)


# ---------------------------------------------------------------------------
# 3. Mechanism before/after: blocking work in an async handler serializes and
#    starves a fast endpoint; the same work in a sync (threadpooled) handler
#    runs in parallel and leaves the fast endpoint responsive.
# ---------------------------------------------------------------------------


async def _probe_blocking_async_handler(slow_seconds: float, n: int):
    """Measure the negative control where the handler blocks the loop."""
    probe = FastAPI()

    @probe.get("/slow-async")
    async def slow_async():  # blocks the event loop
        time.sleep(slow_seconds)
        return {"ok": True}

    @probe.get("/ping")
    async def ping():
        return {"pong": True}

    transport = httpx.ASGITransport(app=probe)
    t0 = 0.0
    async with httpx.AsyncClient(transport=transport, base_url="http://probe") as client:

        async def ping_timing():
            await asyncio.sleep(slow_seconds * 0.25)  # let slow reqs get in-flight
            r = await client.get("/ping")
            return time.perf_counter() - t0, r.status_code

        t0 = time.perf_counter()
        slow_tasks = [client.get("/slow-async") for _ in range(n)]
        *slow_results, ping_result = await asyncio.gather(*slow_tasks, ping_timing())
        total = time.perf_counter() - t0

    assert all(r.status_code == 200 for r in slow_results)
    ping_offset, ping_status = ping_result
    return total, ping_offset, ping_status


def test_async_handler_serializes_and_starves_loop():
    """BEFORE picture: an async handler doing blocking work serializes the
    requests and the loop cannot serve /ping until it frees."""
    slow, n = 0.2, 4
    total, ping_offset, ping_status = asyncio.run(
        _probe_blocking_async_handler(slow, n)
    )
    assert ping_status == 200
    # Serialized: total is near the SUM of the blocking calls.
    assert total >= slow * n * 0.7, (
        f"expected async handler to serialize (~{slow*n:.2f}s), got {total:.2f}s"
    )
    # Loop starved: /ping cannot complete until a blocking handler frees the
    # loop, so it lands at least one blocking unit after probe start.
    assert ping_offset >= slow * 0.7, (
        f"expected /ping to be starved (>={slow*0.7:.3f}s), got {ping_offset:.3f}s"
    )


class _ConcurrentRequests:
    """Hold four handlers in their blocking work until a fast request finishes."""

    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()
        self.started: asyncio.Queue[None] = asyncio.Queue()
        self.release = threading.Event()

    def block(self):
        assert threading.get_ident() != self.loop_thread, "blocking work ran on the event loop"
        self.loop.call_soon_threadsafe(self.started.put_nowait, None)
        self.release.wait()

    async def run(self, target: FastAPI, slow_path: str, fast_path: str):
        transport = httpx.ASGITransport(app=target)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async with asyncio.TaskGroup() as group:
                requests = [group.create_task(client.get(slow_path)) for _ in range(4)]
                try:
                    # The deadline bounds a stalled test. It does not measure latency.
                    async with asyncio.timeout(10):
                        for _ in requests:
                            await self.started.get()
                        response = await client.get(fast_path)
                    assert response.status_code == 200
                    assert all(not request.done() for request in requests)
                finally:
                    self.release.set()

        return [request.result() for request in requests]


@pytest.mark.asyncio
async def test_sync_handler_keeps_loop_free():
    """A sync handler leaves /ping responsive while all four workers wait."""
    probe = FastAPI()
    concurrent = _ConcurrentRequests()

    @probe.get("/slow-sync")
    def slow_sync():
        concurrent.block()
        return {"ok": True}

    @probe.get("/ping")
    async def ping():
        return {"pong": True}

    responses = await concurrent.run(probe, "/slow-sync", "/ping")
    assert all(response.status_code == 200 for response in responses)


@pytest.mark.asyncio
async def test_real_next_handler_runs_off_loop(monkeypatch):
    """The real /next handler leaves /health responsive during four long-polls."""
    concurrent = _ConcurrentRequests()

    def slow_wait(session_id, user_id, wait_ms):
        concurrent.block()
        return {"status": "preparing", "retry_after_ms": 500}

    monkeypatch.setitem(app.dependency_overrides, sessions.enforce_quiz_rate_limit, lambda: USER_ID)
    monkeypatch.setattr(sessions, "wait_for_next_question", slow_wait)

    next_results = await concurrent.run(app, f"/quiz/sessions/{SESSION_ID}/next", "/health")
    assert all(r.status_code == 200 for r in next_results)
    assert all(r.json()["status"] == "preparing" for r in next_results)
