"""Tests for the Qdrant keep-alive background loop."""

import asyncio
from unittest.mock import patch

import pytest

from app.core import qdrant as qdrant_module


@pytest.mark.asyncio
async def test_keepalive_disabled_when_interval_zero(caplog):
    caplog.set_level("INFO")
    # Should return immediately without calling get_collections.
    with patch.object(qdrant_module.qdrant_client, "get_collections") as mock_get:
        await qdrant_module.keepalive_loop(0)
    assert mock_get.call_count == 0
    assert any("Qdrant keep-alive disabled" in r.message for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("ping_fails", [False, True], ids=["success", "retry-after-error"])
async def test_keepalive_pings_then_cancels(ping_fails):
    """Wait for repeated pings, including after a failure, before cancelling."""
    loop = asyncio.get_running_loop()
    pinged_twice = asyncio.Event()

    def ping():
        if mock_get.call_count == 2:
            loop.call_soon_threadsafe(pinged_twice.set)
        if ping_fails:
            raise RuntimeError("boom")

    with patch.object(qdrant_module.qdrant_client, "get_collections", side_effect=ping) as mock_get:
        task = asyncio.create_task(qdrant_module.keepalive_loop(0.01))
        try:
            await asyncio.wait_for(pinged_twice.wait(), timeout=10)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
