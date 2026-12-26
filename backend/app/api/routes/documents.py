from uuid import UUID, uuid4
import math
import re

from fastapi import (
    APIRouter,
    HTTPException,
    Depends,
    Header,
    BackgroundTasks,
    Response,
)
from starlette.concurrency import run_in_threadpool

import logging

from app.core.supabase import supabase_admin
from app.core.qdrant import delete_document_vectors
from app.models.documents import (
    DocumentResponse,
    DocumentListResponse,
    RegisterDocumentRequest,
    UploadURLRequest,
    SearchRequest,
    SearchResponse,
    ChunkResult,
    DocumentConceptsResponse,
    ConceptSchema,
    DocumentProgressResponse,
    DocumentProgressSummaryResponse,
)
from app.core import uploads, limits, shared_rate_limit, spend
from app.services.safe_files import stored_file, validate_content, FileRejected
from app.services.ingestion import process_document, INGESTION_COST_USD, PUBLIC_FAILURES, REGISTRATION_FAILURE_MESSAGE
from app.services.work_stops import propagate_stop
from datetime import datetime, timezone
from app.services.retrieval import retrieve_relevant_chunks
from app.services.concepts import get_document_concepts

router = APIRouter()

# Constants for file validation
ALLOWED_EXTENSIONS = {".pdf", ".pptx"}
ALLOWED_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def get_file_extension(filename: str) -> str:
    """Get the file extension from a filename."""
    return filename[filename.rfind(".") :].lower() if "." in filename else ""


async def get_user_id_from_token(authorization: str = Header(...)) -> UUID:
    """
    Extract and verify Bearer token from authorization header.

    Args:
        authorization: The Authorization header value.

    Returns:
        The user's UUID.

    Raises:
        HTTPException: 401 if token is invalid or missing.
    """
    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization header. Expected 'Bearer <token>'",
        )

    token = authorization[len("Bearer "):]
    try:
        user_response = await run_in_threadpool(supabase_admin.auth.get_user, token)
    except Exception as error:
        status = getattr(error, "status", None) or getattr(error, "status_code", None)
        code = getattr(error, "code", None)
        invalid = {"bad_jwt", "invalid_jwt", "user_not_found", "session_not_found", "user_banned", "invalid_credentials"}
        if isinstance(status, int) and (status >= 500 or status == 429):
            raise HTTPException(503, detail="Sign-in could not be checked. Please try again.") from None
        if code in invalid or (not code and status in (401, 403)):
            raise HTTPException(401, detail="Invalid or expired token") from None
        raise HTTPException(503, detail="Sign-in could not be checked. Please try again.") from None
    if not user_response or not user_response.user:
        raise HTTPException(401, detail="Invalid or expired token")
    uid = UUID(user_response.user.id)
    try:
        deleting = await run_in_threadpool(lambda: supabase_admin.table("account_deletions")
            .select("user_id").eq("user_id", str(uid)).limit(1).execute().data)
    except Exception:
        raise HTTPException(503, detail="Sign-in could not be checked. Please try again.") from None
    if deleting:
        raise HTTPException(401, detail="Invalid or expired token")
    return uid


def require_write_limit(user_id: UUID = Depends(get_user_id_from_token)) -> UUID:
    shared_rate_limit.check(f"write:{user_id}", limits.limit_value("rate_writes_per_minute"), 60)
    return user_id


@router.post("/upload-url")
def upload_url(request: UploadURLRequest, user_id: UUID = Depends(require_write_limit)):
    grant = uploads.authorize(user_id, request.filename, request.file_type, request.file_size,
        request.consent, ingestion_cost_usd=INGESTION_COST_USD)
    try:
        signed = supabase_admin.storage.from_("documents").create_signed_upload_url(grant.file_path)
        url = signed.get("signed_url") or signed.get("signedUrl")
        if not url or not signed.get("token"):
            raise ValueError("No signed upload link")
    except Exception:
        uploads.cancel(user_id, grant.upload_id)
        raise HTTPException(503, detail="Could not start the upload. Please try again.") from None
    return {"upload_id": grant.upload_id, "bucket": "documents", "file_path": grant.file_path,
        "signed_url": url, "token": signed["token"], "method": "PUT",
        "headers": {"content-type": ALLOWED_CONTENT_TYPES[f".{request.file_type}"], "x-upsert": "false"},
        "expires_in": 7200}


@router.post("/register", response_model=DocumentResponse)
def register_document(request: RegisterDocumentRequest, background_tasks: BackgroundTasks,
                      user_id: UUID = Depends(require_write_limit)):
    grant = _pending_upload(user_id, request.upload_id, request.file_path)
    ext = get_file_extension(request.file_path)
    if (ext not in ALLOWED_EXTENSIONS or request.file_type != ext[1:]
            or request.file_size != grant.declared_bytes):
        raise uploads._not_authorised()
    try:
        with stored_file(grant.file_path, grant.declared_bytes) as (path, actual_size):
            validate_content(path, request.file_type, 5.0)
    except FileRejected as error:
        _reject_uploaded_object(grant.file_path)
        uploads.reject(user_id, grant.upload_id)
        raise HTTPException(400, detail=str(error)) from None
    except Exception as error:
        propagate_stop(error)
        raise HTTPException(503, detail="The uploaded file could not be checked. Please try again.") from None
    # Only the atomic winner can insert a row. A storage failure above leaves
    # the pending grant available for the exact same registration retry.
    grant = uploads.complete(user_id, request.upload_id, request.file_path)
    document_id = str(uuid4())
    data = {"id": document_id, "user_id": str(user_id), "filename": request.filename,
        "file_path": grant.file_path, "file_type": request.file_type, "file_size": actual_size, "status": "pending"}
    rows = []
    try:
        rows = supabase_admin.table("documents").insert(data).execute().data
        if not rows:
            raise ValueError("No inserted document")
        uploads.complete(user_id, grant.upload_id, grant.file_path, document_id=document_id)
    except Exception as error:
        # An insert may have committed even when its response was lost. Read
        # it back before choosing a repair, leaving hourly recovery on outage.
        if not rows:
            try:
                rows = supabase_admin.table("documents").select("id").eq("id", document_id).eq("user_id", str(user_id)).execute().data
            except Exception:
                rows = None
        if rows == []:
            _reject_uploaded_object(grant.file_path)
            uploads.reject(user_id, grant.upload_id)
        elif rows:
            try:
                supabase_admin.table("documents").update({"status": "failed", "error_message": REGISTRATION_FAILURE_MESSAGE}).eq("id", document_id).eq("user_id", str(user_id)).execute()
            except Exception:
                logger.error("Registration repair pending")
        propagate_stop(error)
        raise HTTPException(503, detail=REGISTRATION_FAILURE_MESSAGE) from None
    background_tasks.add_task(process_document, document_id)
    return DocumentResponse(**rows[0], session_id=None)


def _pending_upload(user_id: UUID, upload_id: UUID, file_path: str):
    if not file_path.startswith(f"{user_id}/{upload_id}/"):
        raise uploads._not_authorised()
    rows = (supabase_admin.table("upload_grants").select("*").eq("user_id", str(user_id))
        .eq("id", str(upload_id)).eq("file_path", file_path).eq("status", "pending")
        .gt("expires_at", datetime.now(timezone.utc).isoformat()).limit(1).execute().data)
    if not rows:
        raise uploads._not_authorised()
    return uploads._grant(rows[0])


def _reject_uploaded_object(path: str) -> None:
    try:
        supabase_admin.storage.from_("documents").remove([path])
    except Exception:
        # The used grant retains the path; expiry + orphan sweep retry removal.
        logger.error("Rejected upload cleanup pending")
        raise HTTPException(503, detail="The uploaded file could not be removed. Please try again.") from None


@router.get("/", response_model=DocumentListResponse)
def list_documents(user_id: UUID = Depends(get_user_id_from_token)):
    """
    List all documents for the authenticated user.

    Args:
        user_id: The authenticated user's ID (from token).

    Returns:
        DocumentListResponse with a list of documents.

    Raises:
        HTTPException: 500 if query fails.
    """
    try:
        response = (
            supabase_admin.table("documents")
            .select("*")
            .eq("user_id", str(user_id))
            .order("created_at", desc=True)
            .execute()
        )

        if not response.data:
            return DocumentListResponse(documents=[])

        # Fetch all session IDs for these documents
        doc_ids = [str(doc["id"]) for doc in response.data]
        sessions_map = {}
        if doc_ids:
            sessions_response = (
                supabase_admin.table("quiz_sessions")
                .select("id, document_id, created_at")
                .eq("user_id", str(user_id))
                .in_("document_id", doc_ids)
                .order("created_at", desc=True)
                .execute()
            )
            for session in (sessions_response.data or []):
                doc_id = session["document_id"]
                if doc_id not in sessions_map:
                    sessions_map[doc_id] = session["id"]

        documents = [
            DocumentResponse(
                id=UUID(doc["id"]),
                filename=doc["filename"],
                file_type=doc["file_type"],
                file_size=doc["file_size"],
                status=doc["status"],
                created_at=doc["created_at"],
                ai_title=doc.get("ai_title"),
                session_id=sessions_map.get(str(doc["id"])),
            )
            for doc in response.data
        ]

        return DocumentListResponse(documents=documents)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail="Failed to fetch documents"
        )


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(
    document_id: UUID, user_id: UUID = Depends(get_user_id_from_token)
):
    """
    Get a specific document by ID.

    Args:
        document_id: The ID of the document to retrieve.
        user_id: The authenticated user's ID (from token).

    Returns:
        DocumentResponse with the document's details.

    Raises:
        HTTPException: 404 if document not found or doesn't belong to user.
        HTTPException: 500 if query fails.
    """
    try:
        response = (
            supabase_admin.table("documents")
            .select("*")
            .eq("id", str(document_id))
            .eq("user_id", str(user_id))
            .execute()
        )

        if not response.data or len(response.data) == 0:
            raise HTTPException(status_code=404, detail="Document not found")

        doc = response.data[0]

        # Stored failures can contain provider exception text. Match the entire
        # known ingestion message and return fixed public copy, never raw text.
        error_message = None
        if doc["status"] == "failed":
            stored_reason = doc.get("error_message") or ""
            if stored_reason in PUBLIC_FAILURES:
                error_message = stored_reason
            elif re.fullmatch(r"File exceeds [0-9]+MB limit", stored_reason):
                error_message = "File exceeds the size limit"
            elif re.fullmatch(r"Unsupported file type: [a-z0-9]{1,10}", stored_reason):
                error_message = "Unsupported file type"

        # Fetch latest session ID for this document
        session_id = None
        session_response = (
            supabase_admin.table("quiz_sessions")
            .select("id")
            .eq("document_id", str(document_id))
            .eq("user_id", str(user_id))
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        if session_response.data:
            session_id = session_response.data[0]["id"]

        # Count concepts for this document
        concept_count = None
        try:
            concepts_count_response = (
                supabase_admin.table("concepts")
                .select("id", count="exact")
                .eq("document_id", str(document_id))
                .execute()
            )
            concept_count = concepts_count_response.count
        except Exception:
            pass

        return DocumentResponse(
            id=UUID(doc["id"]),
            filename=doc["filename"],
            file_type=doc["file_type"],
            file_size=doc["file_size"],
            status=doc["status"],
            created_at=doc["created_at"],
            ai_title=doc.get("ai_title"),
            session_id=session_id,
            concept_count=concept_count,
            error_message=error_message,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail="Failed to fetch document"
        )


@router.get("/{document_id}/concepts", response_model=DocumentConceptsResponse)
def get_document_concepts_endpoint(
    document_id: UUID, user_id: UUID = Depends(get_user_id_from_token)
):
    """
    Get concepts for a document with user mastery data.

    Args:
        document_id: The ID of the document.
        user_id: The authenticated user's ID.

    Returns:
        DocumentConceptsResponse with list of concepts.

    Raises:
        HTTPException: 404 if document not found.
        HTTPException: 500 if query fails.
    """
    logger.info(
        f"[documents/concepts] Route called: document_id={document_id}, resolved user_id={user_id}"
    )

    try:
        # Verify document existence/ownership (light check)
        logger.info(
            f"[documents/concepts] Verifying document ownership: document_id={document_id}, user_id={user_id}"
        )
        doc_response = (
            supabase_admin.table("documents")
            .select("id")
            .eq("id", str(document_id))
            .eq("user_id", str(user_id))
            .execute()
        )

        if not doc_response.data:
            logger.warning(
                f"[documents/concepts] Document {document_id} not found for user {user_id}"
            )
            raise HTTPException(status_code=404, detail="Document not found")

        logger.info(
            f"[documents/concepts] Document verified, calling service: document_id={document_id}, user_id={user_id}"
        )
        concepts = get_document_concepts(str(document_id), str(user_id))
        logger.info(
            f"[documents/concepts] Service returned {len(concepts)} concepts for document {document_id}"
        )
        logger.info(
            f"[documents/concepts] First concept keys={list(concepts[0].keys()) if concepts else 'EMPTY'}"
        )

        return DocumentConceptsResponse(
            document_id=document_id, concepts=[ConceptSchema(**c) for c in concepts]
        )
    except HTTPException:
        # Re-raise HTTP exceptions (404, 500 from service, etc.)
        raise
    except Exception as e:
        logger.error("[documents/concepts] Unexpected error: %s", type(e).__name__)
        raise HTTPException(
            status_code=500, detail="Failed to get document concepts"
        )


@router.post("/{document_id}/search", response_model=SearchResponse)
def search_document(
    document_id: UUID,
    search_request: SearchRequest,
    user_id: UUID = Depends(require_write_limit),
):
    """
    Search for relevant chunks within a document.

    Args:
        document_id: The ID of the document to search within.
        search_request: The search request containing query and top_k.
        user_id: The authenticated user's ID (from token).

    Returns:
        SearchResponse with the query and relevant chunks.

    Raises:
        HTTPException: 404 if document not found or doesn't belong to user.
        HTTPException: 400 if document is not ready for search.
        HTTPException: 500 if search fails.
    """
    try:
        # Verify document exists and belongs to user
        response = (
            supabase_admin.table("documents")
            .select("*")
            .eq("id", str(document_id))
            .eq("user_id", str(user_id))
            .execute()
        )

        if not response.data or len(response.data) == 0:
            raise HTTPException(status_code=404, detail="Document not found")

        doc = response.data[0]

        # Check if document is ready for search
        if doc["status"] != "ready":
            raise HTTPException(
                status_code=400,
                detail=f"Document is not ready for search. Current status: {doc['status']}",
            )

        limits.consume(user_id, "search")
        with spend.reservation(user_id, "search", str(uuid4()), "0.001"):
            results = retrieve_relevant_chunks(query=search_request.query,
                document_id=str(document_id), user_id=str(user_id), top_k=search_request.top_k)

        # Convert to ChunkResult models
        chunk_results = [
            ChunkResult(
                content=result["content"],
                chunk_index=result["chunk_index"],
                score=result["score"],
            )
            for result in results
        ]

        return SearchResponse(
            query=search_request.query,
            document_id=str(document_id),
            results=chunk_results,
        )
    except spend.SpendCapReached:
        raise
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail="Failed to search document"
        )


logger = logging.getLogger(__name__)


def _normalize_mastery_percent(value: object) -> float:
    """Normalize mastery value to 0..100 float and guard invalid values."""
    try:
        score = float(value if value is not None else 0.0)
    except (TypeError, ValueError):
        return 0.0

    if not math.isfinite(score):
        return 0.0

    # Backward compatibility: accept either ratio (0..1) or percent (0..100)
    if 0.0 <= score <= 1.0:
        score *= 100.0

    return min(100.0, max(0.0, score))


def _milestone_from_percent(mastery_percent: int) -> str:
    if mastery_percent >= 100:
        return "100"
    if mastery_percent >= 75:
        return "75"
    if mastery_percent >= 50:
        return "50"
    if mastery_percent >= 25:
        return "25"
    return "none"


def _calculate_progress(concepts: list[dict]) -> tuple[int, int, int, int, int, str]:
    total_concepts = len(concepts)
    practiced_concepts = sum(
        1 for c in concepts if int(c.get("times_tested", 0) or 0) > 0
    )
    normalized_scores = [
        _normalize_mastery_percent(c.get("mastery_score", 0)) for c in concepts
    ]

    # Weak concepts should be concepts the user has practiced and is still weak at.
    weak_concepts = sum(
        1
        for c, score in zip(concepts, normalized_scores)
        if int(c.get("times_tested", 0) or 0) > 0 and score < 60.0
    )
    mastered_concepts = sum(1 for score in normalized_scores if score >= 85.0)

    mastery_percent = 0
    if total_concepts > 0:
        mastery_percent = int(sum(normalized_scores) / total_concepts)

    milestone = _milestone_from_percent(mastery_percent)
    return (
        total_concepts,
        practiced_concepts,
        weak_concepts,
        mastered_concepts,
        mastery_percent,
        milestone,
    )


@router.delete("/{document_id}", status_code=204)
def delete_document(document_id: UUID, user_id: UUID = Depends(require_write_limit)):
    from app.services.account_data import delete_document_data
    rows = supabase_admin.table("documents").select("*").eq("id", str(document_id)).eq("user_id", str(user_id)).execute().data
    if not rows:
        raise HTTPException(404, detail="Document not found")
    doc = rows[0]
    # Retain the owner/path until every external delete succeeds. Daily cleanup
    # retries this state; 204 is reserved for a completed removal.
    try:
        delete_document_data(str(user_id), doc)
    except Exception:
        raise HTTPException(503, detail="The document is still being removed. Please try again.") from None
    return Response(status_code=204)


@router.get("/progress/summary", response_model=DocumentProgressSummaryResponse)
def get_progress_summary(user_id: UUID = Depends(get_user_id_from_token)):
    """
    Get progress summary for all documents.

    Args:
        user_id: The authenticated user's ID.

    Returns:
        DocumentProgressSummaryResponse with list of progress summaries.
    """
    try:
        # Get all documents for user
        docs_response = (
            supabase_admin.table("documents")
            .select("id, ai_title, filename")
            .eq("user_id", str(user_id))
            .order("created_at", desc=True)
            .execute()
        )

        if not docs_response.data:
            return DocumentProgressSummaryResponse(documents=[])

        doc_ids = [doc["id"] for doc in docs_response.data]
        concepts_by_doc: dict[str, list[dict]] = {doc_id: [] for doc_id in doc_ids}

        concepts_response = (
            supabase_admin.table("concepts")
            .select("id, document_id")
            .in_("document_id", doc_ids)
            .execute()
        )
        concept_rows = concepts_response.data or []

        concept_to_doc = {row["id"]: row["document_id"] for row in concept_rows}
        concept_ids = [row["id"] for row in concept_rows]

        mastery_map: dict[str, dict] = {}
        if concept_ids:
            mastery_response = (
                supabase_admin.table("user_concept_mastery")
                .select("concept_id, mastery_score, times_tested")
                .eq("user_id", str(user_id))
                .in_("concept_id", concept_ids)
                .execute()
            )
            mastery_map = {
                row["concept_id"]: row
                for row in (mastery_response.data or [])
                if row.get("concept_id")
            }

        for concept_id, document_id in concept_to_doc.items():
            mastery = mastery_map.get(concept_id, {})
            concepts_by_doc[document_id].append(
                {
                    "mastery_score": mastery.get("mastery_score", 0),
                    "times_tested": mastery.get("times_tested", 0),
                }
            )

        progress_list = []
        for doc in docs_response.data:
            doc_id = doc["id"]
            (
                total_concepts,
                practiced_concepts,
                weak_concepts,
                mastered_concepts,
                mastery_percent,
                milestone,
            ) = _calculate_progress(concepts_by_doc.get(doc_id, []))

            progress_list.append(
                DocumentProgressResponse(
                    document_id=UUID(doc_id),
                    document_title=doc.get("ai_title") or doc.get("filename"),
                    mastery_percent=mastery_percent,
                    concepts_total=total_concepts,
                    concepts_practiced=practiced_concepts,
                    weak_concepts_count=weak_concepts,
                    mastered_concepts_count=mastered_concepts,
                    milestone=milestone,
                )
            )

        return DocumentProgressSummaryResponse(documents=progress_list)

    except Exception as e:
        logger.error(f"[documents/progress] Failed to get summary: {type(e).__name__}")
        raise HTTPException(
            status_code=500, detail="Failed to get progress summary"
        )


@router.get("/{document_id}/progress", response_model=DocumentProgressResponse)
def get_document_progress(
    document_id: UUID, user_id: UUID = Depends(get_user_id_from_token)
):
    """
    Get progress stats for a specific document.

    Args:
        document_id: The ID of the document.
        user_id: The authenticated user's ID.

    Returns:
        DocumentProgressResponse with detailed stats.
    """
    try:
        # Verify document exists
        doc_response = (
            supabase_admin.table("documents")
            .select("id, ai_title, filename")
            .eq("id", str(document_id))
            .eq("user_id", str(user_id))
            .execute()
        )

        if not doc_response.data:
            raise HTTPException(status_code=404, detail="Document not found")

        doc = doc_response.data[0]

        concepts = get_document_concepts(str(document_id), str(user_id))

        (
            total_concepts,
            practiced_concepts,
            weak_concepts,
            mastered_concepts,
            mastery_percent,
            milestone,
        ) = _calculate_progress(concepts)

        return DocumentProgressResponse(
            document_id=document_id,
            document_title=doc.get("ai_title") or doc.get("filename"),
            mastery_percent=mastery_percent,
            concepts_total=total_concepts,
            concepts_practiced=practiced_concepts,
            weak_concepts_count=weak_concepts,
            mastered_concepts_count=mastered_concepts,
            milestone=milestone,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[documents/progress] Failed to get progress: {type(e).__name__}")
        raise HTTPException(
            status_code=500, detail="Failed to get document progress"
        )

