"""Hourly wakeup; each independent piece claims one database window per UTC day."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
from uuid import UUID

from fastapi import HTTPException

from app.core import shared_rate_limit, spend, uploads
from app.core.supabase import supabase_admin
from app.services.account_data import rows, storage_files, remove_objects, resume_deletion, delete_document_data, forget_write_window, cleanup_user_external

logger = logging.getLogger(__name__)


def expire_uploads():
    paths = uploads.expire()
    remove_objects("documents", paths)


def _account_was_deleted(folder: str) -> bool:
    """Deleting an account removes its link rows, so a late upload is known by its account's folder."""
    try:
        owner = str(UUID(folder))
    except ValueError:
        return False
    return bool(rows("account_deletions", user_id=owner))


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
    for path in paths:
        # A document can finish registration after the initial scan.
        if supabase_admin.table("documents").select("id").eq("file_path", path).limit(1).execute().data:
            continue
        grants = supabase_admin.table("upload_grants").select("status,expires_at").eq("file_path", path).execute().data or []
        if not grants and not _account_was_deleted(path.split("/", 1)[0]):
            # No upload link is on record for this path and its account still exists, so the file
            # is older than upload links. Removing those needs the owner's yes.
            continue
        now = datetime.now(timezone.utc)
        if any(g["status"] != "expired" and datetime.fromisoformat(g["expires_at"].replace("Z", "+00:00")) > now for g in grants):
            continue
        remove_objects("documents", [path])


def retry_deletions(*, include_completed: bool = True):
    pending = 0
    records = rows("account_deletions", completed_at=None)
    if include_completed:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        records += rows("account_deletions", since=("completed_at", cutoff))
    for row in {record["user_id"]: record for record in records}.values():
        unfinished = False
        try:
            if row.get("completed_at"):
                cleanup_user_external(row["user_id"])
            else:
                if resume_deletion(row["user_id"])["status"] == "pending":
                    unfinished = True
            # Completed tombstones also catch a late pre-deletion transaction.
            spend.forget(row["user_id"])
            forget_write_window(row["user_id"])
        except Exception as error:
            unfinished = True
            logger.error("Account cleanup retry failed (%s)", type(error).__name__)
        if unfinished:
            pending += 1
    for doc in rows("documents", error_message="deletion_pending"):
        try:
            delete_document_data(doc["user_id"], doc)
        except Exception as error:
            pending += 1
            logger.error("Document cleanup pending (%s)", type(error).__name__)
    return pending


def repair_stale_documents():
    from app.services.ingestion import REGISTRATION_FAILURE_MESSAGE
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    for doc in rows("documents", status="pending", before=("created_at", cutoff)):
        (supabase_admin.table("documents").update({"status": "failed", "error_message": REGISTRATION_FAILURE_MESSAGE})
         .eq("id", doc["id"]).eq("user_id", doc["user_id"]).eq("status", "pending")
         .lt("created_at", cutoff).or_("error_message.is.null,error_message.neq.deletion_pending").execute())
    # A crashed ingestion worker cannot run its finally block. Its bounded
    # extraction/model calls finish well inside this one-hour recovery lease.
    # The lease is the row's last write: a live worker refreshes it, and the deletion marker is
    # written once only (account_data.delete_document_data), so retries do not restart it.
    for doc in rows("documents", status="processing", error_message="deletion_pending", before=("updated_at", cutoff)):
        (supabase_admin.table("documents").update({"status": "failed"}).eq("id", doc["id"])
         .eq("user_id", doc["user_id"]).eq("status", "processing").eq("error_message", "deletion_pending")
         .lt("updated_at", cutoff).execute())


PIECES = {"uploads": expire_uploads, "orphans": sweep_orphans, "deletions": retry_deletions,
          "spend": spend.release_expired, "rates": shared_rate_limit.cleanup}


def run_once() -> dict[str, str | int]:
    # Deletion recovery is hourly and is also available on every CLI invocation.
    outcomes = {}
    try:
        repair_stale_documents()
    except Exception as error:
        outcomes["pending_documents"] = "failed"
        logger.error("Pending document repair failed (%s)", type(error).__name__)
    try:
        pending = retry_deletions(include_completed=False)
        outcomes["unfinished_deletions"] = "pending" if pending else "ok"
        if pending:
            outcomes["unfinished_deletions_count"] = pending
    except Exception as error:
        outcomes["unfinished_deletions"] = "failed"
        logger.error("Hourly deletion retry failed (%s)", type(error).__name__)
    day = datetime.now(timezone.utc).date().isoformat()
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
            pending = operation()
            outcomes[name] = "pending" if name == "deletions" and pending else "ok"
            if name == "deletions" and pending:
                outcomes["deletions_count"] = pending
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
