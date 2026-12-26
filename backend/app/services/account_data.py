"""Owner-scoped export and resumable, fail-closed account deletion."""
from datetime import datetime, timezone
import logging
from uuid import UUID

from app.core import spend
from app.core.supabase import supabase_admin
from app.core.qdrant import delete_document_vectors, delete_user_vectors, delete_legacy_document_vectors
from app.services.retrieval import drop_document_cache

logger = logging.getLogger(__name__)
PAGE = 500
PENDING = {"status": "pending", "message": "Your account is closed and sign-in is off. We are still removing some stored files and will keep retrying."}


def rows(table: str, *, since: tuple[str, str] | None = None,
         before: tuple[str, str] | None = None, **filters) -> list[dict]:
    # Most tables have id; the singleton account tables use user_id instead.
    key = {"account_deletions": "user_id", "user_onboarding": "user_id",
           "upload_consents": "user_id", "user_daily_usage": "date"}.get(table, "id")
    if table == "user_daily_usage" and "user_id" not in filters:
        raise ValueError("Daily usage paging requires an owner")
    result = []
    last = None
    while True:
        query = supabase_admin.table(table).select("*")
        for column, value in filters.items():
            query = query.is_(column, "null") if value is None else query.eq(column, str(value))
        if since:
            query = query.gt(*since)
        if before:
            query = query.lt(*before)
        query = query.order(key).limit(PAGE)
        if last is not None:
            query = query.gt(key, last)
        page = query.execute().data or []
        result.extend(page)
        if len(page) < PAGE:
            return result
        last = page[-1][key]


def storage_files(bucket: str, prefix: str = "") -> list[dict]:
    """List first, delete later: offsets must not shift while paginating."""
    result = []
    offset = 0
    while True:
        page = supabase_admin.storage.from_(bucket).list(prefix, {"limit": PAGE, "offset": offset,
            "sortBy": {"column": "name", "order": "asc"}})
        for item in page:
            path = f"{prefix}/{item['name']}".lstrip("/")
            if item.get("id") is None and item.get("metadata") is None:
                result.extend(storage_files(bucket, path))
            else:
                result.append({**item, "path": path})
        if len(page) < PAGE:
            return result
        offset += len(page)


def remove_objects(bucket: str, paths: list[str]) -> None:
    for start in range(0, len(paths), 100):
        supabase_admin.storage.from_(bucket).remove(paths[start:start + 100])


def forget_write_window(user_id: str) -> None:
    supabase_admin.table("shared_rate_windows").delete().eq("key", f"write:{user_id}").execute()


def delete_document_data(user_id: str, document: dict) -> None:
    did = str(document["id"])
    if str(document["user_id"]) != str(user_id):
        raise PermissionError("Document not found for owner")
    # The write and returned status are one atomic boundary with ingestion's
    # conditional status writes. A running writer must finish before erasure
    # may drop the only durable pointer to its vectors.
    marked = (supabase_admin.table("documents").update({"error_message": "deletion_pending"})
              .eq("user_id", user_id).eq("id", did)
              .or_("error_message.is.null,error_message.neq.deletion_pending").execute().data)
    if not marked:
        # Already marked by an earlier attempt: read it without writing. A retry must not restart the
        # row's clock, which the hourly job reads to tell a dead ingestion worker from a live one.
        marked = (supabase_admin.table("documents").select("id,status").eq("user_id", user_id).eq("id", did)
                  .eq("error_message", "deletion_pending").execute().data)
    if not marked:
        return
    if marked[0]["status"] == "processing":
        raise RuntimeError("Document processing is still stopping")
    # If a later step fails, the document must not stay usable while it waits for the retry.
    (supabase_admin.table("documents").update({"status": "failed"}).eq("user_id", user_id).eq("id", did)
     .neq("status", "processing").eq("error_message", "deletion_pending").execute())
    delete_document_vectors(did, user_id=user_id)
    delete_legacy_document_vectors(did, user_id=user_id)
    if document.get("file_path"):
        remove_objects("documents", [document["file_path"]])
    # Cascades remove questions/chunks/concepts/mastery. Session rows have their
    # own direct owner predicate as well as the document boundary.
    supabase_admin.table("quiz_sessions").delete().eq("user_id", user_id).eq("document_id", did).execute()
    supabase_admin.table("documents").delete().eq("user_id", user_id).eq("id", did).execute()
    drop_document_cache(did, user_id)


def cleanup_user_external(user_id: str) -> None:
    """Re-sweep late workers even after the account's tombstone completed."""
    delete_user_vectors(user_id)
    for bucket in ("documents", "avatars"):
        remove_objects(bucket, [obj["path"] for obj in storage_files(bucket, user_id)])


def _pick(row: dict, fields: str) -> dict:
    return {key: row.get(key) for key in fields.split()}


def _account_details(user_id: str) -> dict:
    """The profile row, completed from the sign-in record: most accounts have no profile row."""
    found = rows("users", id=user_id)
    user = _pick(found[0] if found else {"id": user_id}, "id email full_name plan_type total_xp created_at")
    if any(user[key] is None for key in ("email", "full_name", "created_at")):
        try:
            record = supabase_admin.auth.admin.get_user_by_id(user_id).user
        except Exception as error:  # the export of everything else is still worth having
            logger.warning("export.sign_in_record_unavailable %s", type(error).__name__)
            record = None
        if record is not None:
            joined = record.created_at
            known = {"email": record.email, "full_name": (record.user_metadata or {}).get("full_name"),
                     "created_at": joined.isoformat() if hasattr(joined, "isoformat") else joined}
            user.update({key: value for key, value in known.items() if user[key] is None})
    if user["plan_type"] is None:
        user["plan_type"] = "free"
    if user["total_xp"] is None:
        user["total_xp"] = 0
    return user


def export_account(user_id: str) -> dict:
    user_id = str(UUID(str(user_id)))
    onboarding = rows("user_onboarding", user_id=user_id)
    mastery = {r["concept_id"]: r for r in rows("user_concept_mastery", user_id=user_id)}
    documents = []
    for doc in rows("documents", user_id=user_id):
        item = _pick(doc, "id filename file_type file_size status ai_title page_count created_at")
        item["concepts"] = []
        for concept in rows("concepts", document_id=doc["id"]):
            data = _pick(concept, "id concept_name concept_description importance")
            data.update(_pick(mastery.get(concept["id"], {}),
                "mastery_score times_tested times_correct last_tested_at"))
            for key in ("mastery_score", "times_tested", "times_correct"):
                if data[key] is None:
                    data[key] = 0
            item["concepts"].append(data)
        documents.append(item)
    sessions = []
    for session in rows("quiz_sessions", user_id=user_id):
        data = _pick(session, "id document_id status difficulty total_questions correct_answers started_at completed_at")
        data["session_type"] = session.get("session_type") or "standard"
        data["questions"] = []
        for question in rows("questions", session_id=session["id"]):
            q = _pick(question, "question_number question_type question_text options user_answer is_correct correct_answer explanation answered_at")
            if q["is_correct"] is None:
                q["correct_answer"] = q["explanation"] = None
            data["questions"].append(q)
        sessions.append(data)
    return {"format": "autocoach-export-v1", "exported_at": datetime.now(timezone.utc).isoformat(),
        "user": _account_details(user_id),
        "onboarding": _pick(onboarding[0], "goal experience_level study_frequency learning_topics") if onboarding else None,
        "documents": documents, "sessions": sessions,
        "daily_usage": [_pick(row, "date quizzes_used extra_quizzes") for row in rows("user_daily_usage", user_id=user_id)]}


def _retry_transaction(operation):
    """Only retry a transaction the database explicitly rolled back."""
    for attempt in range(3):
        try:
            return operation()
        except Exception as error:
            if str(getattr(error, "code", "")) not in {"40P01", "40001"} or attempt == 2:
                raise


def _save(user_id: str, data: dict) -> None:
    _retry_transaction(lambda: supabase_admin.table("account_deletions").update(data).eq("user_id", user_id)
                       .is_("completed_at", "null").execute())


def request_deletion(user_id: str, token: str | None = None) -> dict:
    user_id = str(UUID(str(user_id)))
    # Never upsert over progress from a previous attempt.
    existing = rows("account_deletions", user_id=user_id)
    if not existing:
        try:
            _retry_transaction(lambda: supabase_admin.table("account_deletions").insert({"user_id": user_id}).execute())
        except Exception as error:
            # The insert can commit even when its HTTP response is lost.
            if not rows("account_deletions", user_id=user_id):
                raise
            resume_deletion(user_id, token)
            return dict(PENDING)
    return resume_deletion(user_id, token)


def resume_deletion(user_id: str, token: str | None = None) -> dict:
    record = {}
    step = "journal"
    try:
        record = rows("account_deletions", user_id=user_id)[0]
        if record.get("completed_at"):
            return {"status": "deleted"}
        done = dict(record.get("parts_done") or {})
        # Preserve document ids before any operation can cascade the rows. The
        # journal contains ids and paths, never email, token or document text.
        if "documents" not in done:
            step = "documents"
            done["documents"] = [_pick(row, "id file_path") for row in rows("documents", user_id=user_id)]
            _save(user_id, {"parts_done": done})

        def part(name, operation):
            nonlocal step
            step = name
            if done.get(name):
                return
            _retry_transaction(operation)
            done[name] = True
            _save(user_id, {"parts_done": done, "last_error": None})

        def stop_sign_in():
            # GoTrue refuses logout after a ban, so remove sessions first.
            signout_error = None
            if token:
                try:
                    supabase_admin.auth.admin.sign_out(token, scope="global")
                except Exception as error:
                    if getattr(error, "code", None) not in {"session_not_found", "user_not_found"}:
                        signout_error = error
            try:
                supabase_admin.auth.admin.update_user_by_id(user_id, {"ban_duration": "876000h"})
            except Exception as error:
                if getattr(error, "code", None) != "user_not_found":
                    raise
            if signout_error is not None:
                raise signout_error
        part("sign_in_off", stop_sign_in)

        def forget_spend():
            for _ in range(2):
                if spend.forget(user_id) == 0:
                    return
            raise RuntimeError("Work is still closing")
        part("spend", forget_spend)

        def vectors():
            delete_user_vectors(user_id)
            for doc in done["documents"]:
                delete_document_vectors(doc["id"], user_id=user_id)
                delete_legacy_document_vectors(doc["id"], user_id=user_id)
                drop_document_cache(doc["id"], user_id)
        part("vectors", vectors)

        def storage():
            for bucket in ("documents", "avatars"):
                remove_objects(bucket, [obj["path"] for obj in storage_files(bucket, user_id)])
        part("storage", storage)

        def remove_rows():
            # The missing auth FK on mastery makes this explicit deletion
            # necessary even when the final auth removal would cascade others.
            for table in ("user_concept_mastery", "quiz_sessions", "documents",
                          "user_onboarding", "user_daily_usage", "usage_counters", "upload_grants", "upload_consents"):
                supabase_admin.table(table).delete().eq("user_id", user_id).execute()
            supabase_admin.table("users").delete().eq("id", user_id).execute()
        part("rows", remove_rows)

        def remove_auth():
            try:
                supabase_admin.auth.admin.delete_user(user_id)
            except Exception as error:
                if getattr(error, "code", None) != "user_not_found":
                    raise
        part("auth", remove_auth)
        # A request admitted just before the tombstone can commit after the
        # first zero. Reconcile again after the sign-in record is gone.
        step = "spend"
        if spend.forget(user_id) != 0:
            raise RuntimeError("Work is still closing")
        step = "rates"
        forget_write_window(user_id)
        # Leave only the id/time tombstone used to reject old tokens; paths and
        # per-part progress disappear after successful erasure.
        step = "complete"
        _save(user_id, {"completed_at": datetime.now(timezone.utc).isoformat(),
                       "parts_done": {}, "last_error": None})
        return {"status": "deleted"}
    except Exception as error:
        # The durable request already closes this account. Status bookkeeping
        # is best effort and must never replace the pending answer on an outage.
        try:
            _save(user_id, {"attempts": record.get("attempts", 0) + 1,
                           "last_error": type(error).__name__})
        except Exception as bookkeeping_error:
            logger.error("Account cleanup status unavailable (%s)", type(bookkeeping_error).__name__)
        logger.error("user_id=%s step=%s attempts=%s", user_id, step, record.get("attempts", 0) + 1)
        return dict(PENDING)
