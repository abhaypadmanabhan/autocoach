"""Hourly wakeup; each independent piece claims one database window per UTC day."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging

from fastapi import HTTPException

from app.core import shared_rate_limit, spend, uploads
from app.core.supabase import supabase_admin
from app.services.account_data import rows, storage_files, remove_objects, resume_deletion, delete_document_data, forget_write_window

logger = logging.getLogger(__name__)


def expire_uploads():
    paths = uploads.expire()
    remove_objects("documents", paths)


def sweep_orphans():
    documents = {row["file_path"] for row in rows("documents")}
    grants = {row["file_path"] for row in rows("upload_grants", status="pending")}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    paths = []
    for obj in storage_files("documents"):
        created = obj.get("created_at")
        if not created:
            continue
        created = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if created < cutoff and obj["path"] not in documents | grants:
            paths.append(obj["path"])
    remove_objects("documents", paths)


def retry_deletions():
    for row in rows("account_deletions"):
        try:
            if not row.get("completed_at"):
                resume_deletion(row["user_id"])
            # Completed tombstones also catch a late pre-deletion transaction.
            spend.forget(row["user_id"])
            forget_write_window(row["user_id"])
        except Exception as error:
            logger.error("Account cleanup retry failed (%s)", type(error).__name__)
    for doc in rows("documents", error_message="deletion_pending"):
        try:
            delete_document_data(doc["user_id"], doc)
        except Exception as error:
            logger.error("Document cleanup pending (%s)", type(error).__name__)


PIECES = {"uploads": expire_uploads, "orphans": sweep_orphans, "deletions": retry_deletions,
          "spend": spend.release_expired, "rates": shared_rate_limit.cleanup}


def run_once() -> dict[str, str]:
    day = datetime.now(timezone.utc).date().isoformat()
    outcomes = {}
    for name, operation in PIECES.items():
        try:
            # Same atomic database counter used by all API workers. A dated key
            # plus its 24h window prevents both concurrent workers from winning.
            shared_rate_limit.check(f"daily:{day}:{name}", 1, 86400)
        except HTTPException as error:
            outcomes[name] = "already claimed" if error.status_code == 429 else "claim failed"
            continue
        except Exception as error:
            outcomes[name] = "claim failed"
            logger.error("Daily cleanup claim %s failed (%s)", name, type(error).__name__)
            continue
        try:
            operation()
            outcomes[name] = "ok"
        except Exception as error:
            outcomes[name] = "failed"
            logger.error("Daily cleanup %s failed (%s)", name, type(error).__name__)
    return outcomes


async def loop():
    while True:
        await asyncio.to_thread(run_once)
        await asyncio.sleep(3600)


if __name__ == "__main__":
    print(run_once())
