"""Document ingestion pipeline service."""

import json
import logging
from app.core.supabase import supabase_admin
from app.services.work_stops import propagate_stop
from app.core.qdrant import store_vectors
from app.observability.langfuse import observe
from app.services.chunking import chunk_units
from app.services.embeddings import get_embeddings

logger = logging.getLogger(__name__)

# Hard caps to prevent file-bomb / extracted-text-bomb DoS and runaway LLM
# spend. Client-supplied file_size in /documents/register is untrusted —
# enforce the real byte count after download.
MAX_EXTRACTED_CHARS = 2_000_000
MAX_CHUNKS = 2500


@observe(
    name="ingestion.extract",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def _extract_document_text(file_type: str, path) -> tuple[list[dict], int]:
    """All production parsing crosses the same bounded process boundary."""
    from app.services.safe_files import extract_isolated
    return extract_isolated(file_type, path)


def _cap_units(units: list[dict], max_chars: int) -> list[dict]:
    """Keep units in order until max_chars total; cut the unit that crosses it."""
    kept = []
    remaining = max_chars
    for unit in units:
        if remaining <= 0:
            break
        text = unit["text"][:remaining]
        kept.append({**unit, "text": text})
        remaining -= len(text)
    return kept


@observe(
    name="ingestion.chunk",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def _chunk_document_text(units: list[dict]) -> list[dict]:
    return chunk_units(units)


@observe(
    name="ingestion.embed",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def _embed_chunks(chunks: list[dict]) -> list[list[float]]:
    texts = [chunk["content"] for chunk in chunks]
    return get_embeddings(texts)


@observe(
    name="ingestion.upsert",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def _upsert_vectors(
    document_id: str,
    chunks: list[dict],
    embeddings: list[list[float]],
    *, user_id: str,
) -> list[str]:
    return store_vectors(document_id, chunks, embeddings, user_id=user_id)


# Conservative draws use characters / 3 tokens, $0.15/M prompt,
# $0.60/M completion and $0.02/M embeddings (the money lane's ceilings).
# Concepts: 1.2M chars / 3 * .15/M + 12K * .60/M = .0672; twice
# including one fallback = .1344. Embeddings: 2M / 3 * .02/M = .0134.
# Title < .002. Total < .15, rounded up to .20; unused allocation returns.
INGESTION_COST_USD = "0.20"
BUDGET_MESSAGE = "AutoCoach has paused new processing for now. Everything already added still works."
CHUNKS_MESSAGE = "There is no room to process this file. Everything already added still works."
PUBLIC_FAILURES = {
    BUDGET_MESSAGE, CHUNKS_MESSAGE, "No text could be extracted from the document",
    "This file could not be read.", "This PDF could not be read.",
    "This presentation could not be read.", "This file exceeds the size limit.",
    "The stored file size does not match this upload.",
    "This file could not be read. Choose a PDF or PPTX file.",
    "This file could not be read within the file safety limits.",
    "This file took too long to read. Try a smaller file.",
    "This PDF has too many pages. Try a shorter file.",
    "This presentation has too many slides. Try a shorter file.",
    "This presentation has too many nested groups.",
    "This presentation expands beyond the file safety limit.",
    "This file could not be read as a PPTX document.",
    "The file download took too long. Please try again.",
}


@observe(name="ingestion.process_document", as_type="span", capture_output=False)
def process_document(document_id: str) -> None:
    from app.core import spend, uploads
    from app.core.qdrant import delete_document_vectors
    from app.services.safe_files import stored_file, validate_content, FileRejected
    from fastapi import HTTPException
    user_id = None
    vectors_started = False
    try:
        rows = supabase_admin.table("documents").select("*").eq("id", document_id).execute().data
        if not rows:
            return
        document = rows[0]
        user_id = str(document["user_id"])
        if supabase_admin.table("account_deletions").select("user_id").eq("user_id", user_id).execute().data:
            return
        supabase_admin.table("documents").update({"status": "processing"}).eq("id", document_id).eq("user_id", user_id).execute()
        with stored_file(document["file_path"], document["file_size"]) as (path, _):
            validate_content(path, document["file_type"])
            units, page_count = _extract_document_text(document["file_type"], path)
        if not units:
            raise FileRejected("No text could be extracted from the document")
        extracted_chars = sum(len(unit["text"]) for unit in units)
        units = _cap_units(units, MAX_EXTRACTED_CHARS)
        chunks = _chunk_document_text(units)
        chunk_total = len(chunks)
        chunks = chunks[:MAX_CHUNKS]
        if not chunks:
            raise FileRejected("No text could be extracted from the document")
        if extracted_chars > MAX_EXTRACTED_CHARS or chunk_total > MAX_CHUNKS:
            _log_truncation(document_id, extracted_chars=extracted_chars, chunk_total=chunk_total,
                            last_unit=chunks[-1]["metadata"])
        try:
            uploads.chunks_room(user_id, len(chunks))
        except HTTPException as error:
            if error.status_code == 403:
                raise FileRejected(CHUNKS_MESSAGE) from None
            raise
        if supabase_admin.table("account_deletions").select("user_id").eq("user_id", user_id).execute().data:
            return
        with spend.reservation(user_id, "ingestion", document_id, INGESTION_COST_USD):
            embeddings = _embed_chunks(chunks)
            if len(embeddings) != len(chunks):
                raise ValueError("Embedding count mismatch")
            vectors_started = True
            point_ids = _upsert_vectors(document_id, chunks, embeddings, user_id=user_id)
            records = [{"document_id": document_id, "content": chunk["content"],
                "chunk_index": chunk["chunk_index"], "embedding_id": point_ids[i],
                "metadata": chunk.get("metadata", {})} for i, chunk in enumerate(chunks)]
            for start in range(0, len(records), 100):
                supabase_admin.table("chunks").insert(records[start:start+100]).execute()
            from app.services.concepts import extract_concepts
            extract_concepts(document_id, chunks)
        supabase_admin.table("documents").update({"status": "ready", "chunk_count": len(chunks),
            "page_count": page_count, "error_message": None}).eq("id", document_id).eq("user_id", user_id).execute()
    except Exception as error:
        if vectors_started and user_id:
            try:
                delete_document_vectors(document_id, user_id=user_id)
                supabase_admin.table("chunks").delete().eq("document_id", document_id).execute()
            except Exception as cleanup_error:
                propagate_stop(cleanup_error)
                logger.error("Ingestion cleanup pending (%s)", type(cleanup_error).__name__)
        message = BUDGET_MESSAGE if isinstance(error, spend.SpendCapReached) else (
            str(error) if isinstance(error, FileRejected) and str(error) in PUBLIC_FAILURES
            else "This file could not be read.")
        logger.error("Ingestion failed (%s)", type(error).__name__)
        _mark_document_failed(document_id, message)
        propagate_stop(error)


def _log_truncation(
    document_id: str,
    *,
    extracted_chars: int,
    chunk_total: int,
    last_unit: dict,
) -> None:
    """
    Record that a ready document was only partly ingested.

    A structured warning rather than documents.error_message: both web screens
    render error_message only for failed documents and iOS never reads it, so
    a ready document's note there would be seen by nobody and would read as an
    error to any future consumer.
    """
    logger.warning(
        "ingestion.truncated %s",
        json.dumps({
            "document_id": document_id,
            "extracted_chars": extracted_chars,
            "max_extracted_chars": MAX_EXTRACTED_CHARS,
            "chunks_total": chunk_total,
            "chunks_kept": min(chunk_total, MAX_CHUNKS),
            "max_chunks": MAX_CHUNKS,
            "last_kept_unit": last_unit,
        }),
    )


def _mark_document_failed(document_id: str, error_message: str) -> None:
    """
    Mark a document as failed with an error message.

    Args:
        document_id: The ID of the document to mark as failed.
        error_message: The error message to store.
    """
    try:
        supabase_admin.table("documents").update({
            "status": "failed",
            "error_message": error_message
        }).eq("id", document_id).execute()
        logger.info(f"Marked document {document_id} as failed: {error_message}")
    except Exception as e:
        propagate_stop(e)
        logger.error(f"Failed to mark document {document_id} as failed: {e}")
