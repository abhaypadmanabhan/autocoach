"""Health endpoints — shallow (always 200) and deep (probes Qdrant + Postgres)."""

import hmac
import logging
import os
import time

from fastapi import APIRouter, Header, HTTPException, Query, Response, status

from app.config import get_settings

from app.core.qdrant import DEFAULT_COLLECTION_NAME, qdrant_client
from app.core.supabase import supabase_admin

logger = logging.getLogger(__name__)
router = APIRouter()

DEEP_PROBE_TIMEOUT_S = 5.0


def _probe_qdrant() -> tuple[str, float]:
    """Return (status_str, latency_ms). status_str is 'ok' or 'error: ...'.

    A reachable cluster without this environment's collection is an error:
    every upload and search would fail."""
    t0 = time.perf_counter()
    try:
        names = {c.name for c in qdrant_client.get_collections().collections}
        if DEFAULT_COLLECTION_NAME not in names:
            raise LookupError(f"collection '{DEFAULT_COLLECTION_NAME}' does not exist")
        return "ok", (time.perf_counter() - t0) * 1000.0
    except Exception as e:
        latency = (time.perf_counter() - t0) * 1000.0
        logger.warning("Qdrant deep-health probe failed (%s)", type(e).__name__)
        return f"error: {type(e).__name__}", latency


def _probe_postgres() -> tuple[str, float]:
    """Cheap COUNT against the documents table — verifies Supabase auth + DB reachability."""
    t0 = time.perf_counter()
    try:
        supabase_admin.table("documents").select("id", count="exact").limit(0).execute()
        return "ok", (time.perf_counter() - t0) * 1000.0
    except Exception as e:
        latency = (time.perf_counter() - t0) * 1000.0
        logger.warning("Postgres deep-health probe failed (%s)", type(e).__name__)
        return f"error: {type(e).__name__}", latency


@router.get("/health")
async def health_check(
    response: Response,
    deep: bool = Query(False, description="Probe Qdrant + Postgres connectivity"),
    x_health_token: str | None = Header(None),
):
    """Health endpoint.

    Default (`/health`): shallow — always 200 with a static body. Used by
    Railway / load-balancer healthchecks where flapping on a downstream
    failure is undesirable.

    Deep (`/health?deep=true`): probes Qdrant + Postgres. Returns 503 if any
    check fails, with a `checks` map showing per-dep status and latency.

    Both name the `commit` this process was built from (null outside Railway),
    so a caller can wait for a deploy to go live.
    """
    commit = os.environ.get("RAILWAY_GIT_COMMIT_SHA") or None
    if not deep:
        return {"status": "healthy", "service": "autocoach-api", "commit": commit}

    expected = get_settings().health_deep_token
    if not expected or not x_health_token or not hmac.compare_digest(x_health_token.encode(), expected.encode()):
        raise HTTPException(404, detail="Not Found")

    qdrant_status, qdrant_ms = _probe_qdrant()
    pg_status, pg_ms = _probe_postgres()

    all_ok = qdrant_status == "ok" and pg_status == "ok"
    if not all_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "healthy" if all_ok else "degraded",
        "service": "autocoach-api",
        "commit": commit,
        "checks": {
            "qdrant": {"status": qdrant_status, "latency_ms": round(qdrant_ms, 1)},
            "postgres": {"status": pg_status, "latency_ms": round(pg_ms, 1)},
        },
    }
