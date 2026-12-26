"""Document ingestion pipeline service."""

import json
import logging
from app.core.supabase import supabase_admin
from app.services.work_stops import propagate_stop
from app.core.qdrant import store_vectors
from app.observability.langfuse import observe
from app.services.chunking import chunk_units
from app.services.embeddings import get_embeddings, MAX_EMBEDDING_INPUT_TOKENS
from app.services.file_validation import MAX_EMBEDDED_CHARACTERS

logger = logging.getLogger(__name__)

# Hard caps to prevent file-bomb / extracted-text-bomb DoS and runaway LLM
# spend. Client-supplied file_size in /documents/register is untrusted —
# enforce the real byte count after download.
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
    from app.services.llm import token_bound
    output, batch, tokens = [], [], 0
    for chunk in chunks:
        text = chunk["content"]
        size = token_bound(text)
        if size > MAX_EMBEDDING_INPUT_TOKENS:
            raise ValueError("Embedding chunk exceeds request bound")
        if batch and tokens + size > MAX_EMBEDDING_INPUT_TOKENS:
            output.extend(get_embeddings(batch))
            batch, tokens = [], 0
        batch.append(text)
        tokens += size
    if batch:
        output.extend(get_embeddings(batch))
    return output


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


# Concepts: <=800K estimated input tokens * $0.15/M + 12K * $0.60/M
# = $0.1272. Title <=2K Unicode chars + 2,048 output tokens: <$0.0026.
# Embeddings use the same token estimator, $0.02/M, and several bounded
# requests. Reject before spending when these ceilings exceed the allowance.
INGESTION_COST_USD = "0.20"
TOO_LONG_MESSAGE = "This document is too long to process."
BUDGET_MESSAGE = "AutoCoach has paused new processing for now. Everything already added still works."
CHUNKS_MESSAGE = "There is no room to process this file. Everything already added still works."
REGISTRATION_FAILURE_MESSAGE = "This upload could not be registered. Please upload the file again."
PUBLIC_FAILURES = {
    TOO_LONG_MESSAGE,
    REGISTRATION_FAILURE_MESSAGE,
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
        if not _update_live_document(document_id, {"status": "processing"}, user_id):
            return
        with stored_file(document["file_path"], document["file_size"]) as (path, _):
            validate_content(path, document["file_type"])
            extracted = _extract_document_text(document["file_type"], path)
            units, page_count = extracted
        if not units:
            raise FileRejected("No text could be extracted from the document")
        extracted_chars = sum(len(unit["text"]) for unit in units)
        units = _cap_units(units, MAX_EMBEDDED_CHARACTERS)
        chunks = _chunk_document_text(units)
        chunk_total = len(chunks)
        chunks = chunks[:MAX_CHUNKS]
        kept = []
        embedded_characters = 0
        for chunk in chunks:
            if embedded_characters + len(chunk["content"]) > MAX_EMBEDDED_CHARACTERS:
                break
            kept.append(chunk)
            embedded_characters += len(chunk["content"])
        chunks = kept
        if not chunks:
            raise FileRejected("No text could be extracted from the document")
        from app.services import llm
        from app.services.concepts import CONCEPT_PROMPT_BUDGET_TOKENS, CONCEPT_MAX_TOKENS
        from decimal import Decimal
        embed_cost = sum(llm.token_bound(c["content"]) for c in chunks) * llm.settings.openrouter_max_price_embedding / 1_000_000
        model_cost = llm.chat_ceiling(CONCEPT_PROMPT_BUDGET_TOKENS, CONCEPT_MAX_TOKENS) + llm.chat_ceiling(9_000, llm.settings.quiz_model_max_tokens)
        if Decimal(str(embed_cost + model_cost)) > Decimal(INGESTION_COST_USD):
            raise FileRejected(TOO_LONG_MESSAGE)
        if getattr(extracted, "truncated", False) or extracted_chars > MAX_EMBEDDED_CHARACTERS or chunk_total > len(chunks):
            _log_truncation(document_id, extracted_chars=extracted_chars, chunk_total=chunk_total,
                            last_unit=chunks[-1]["metadata"], kept_chunks=len(chunks))
        try:
            uploads.chunks_room(user_id, len(chunks))
        except HTTPException as error:
            if error.status_code == 403:
                raise FileRejected(CHUNKS_MESSAGE) from None
            raise
        if supabase_admin.table("account_deletions").select("user_id").eq("user_id", user_id).execute().data:
            return
        # A slot wait can outlive the recovery lease; stop before starting
        # paid work if deletion won while this worker waited or parsed.
        if not _update_live_document(document_id, {"status": "processing"}, user_id):
            return
        with spend.reservation(user_id, "ingestion", document_id, INGESTION_COST_USD):
            embeddings = _embed_chunks(chunks)
            if len(embeddings) != len(chunks):
                raise ValueError("Embedding count mismatch")
            # Refresh again after the sequence of bounded embedding requests.
            if not _update_live_document(document_id, {"status": "processing"}, user_id):
                return
            vectors_started = True
            point_ids = _upsert_vectors(document_id, chunks, embeddings, user_id=user_id)
            records = [{"document_id": document_id, "content": chunk["content"],
                "chunk_index": chunk["chunk_index"], "embedding_id": point_ids[i],
                "metadata": chunk.get("metadata", {})} for i, chunk in enumerate(chunks)]
            for start in range(0, len(records), 100):
                supabase_admin.table("chunks").insert(records[start:start+100]).execute()
            from app.services.concepts import extract_concepts
            extract_concepts(document_id, chunks)
        updated = _update_live_document(document_id, {"status": "ready", "chunk_count": len(chunks),
            "page_count": page_count, "error_message": None}, user_id)
        if not updated:
            delete_document_vectors(document_id, user_id=user_id)
            supabase_admin.table("chunks").delete().eq("document_id", document_id).execute()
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
    finally:
        if user_id:
            try:
                # Release a retained deletion only after this worker can make
                # no further writes. The hourly job owns the final cleanup.
                (supabase_admin.table("documents").update({"status": "failed"})
                 .eq("id", document_id).eq("user_id", user_id)
                 .eq("error_message", "deletion_pending").eq("status", "processing").execute())
            except Exception as cleanup_error:
                logger.error("Ingestion stop confirmation pending (%s)", type(cleanup_error).__name__)


def _log_truncation(
    document_id: str,
    *,
    extracted_chars: int,
    chunk_total: int,
    last_unit: dict,
    kept_chunks: int,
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
            "max_extracted_chars": MAX_EMBEDDED_CHARACTERS,
            "chunks_total": chunk_total,
            "chunks_kept": kept_chunks,
            "max_embedded_characters": MAX_EMBEDDED_CHARACTERS,
            "max_chunks": MAX_CHUNKS,
            "last_kept_unit": last_unit,
        }),
    )


def _update_live_document(document_id: str, data: dict, user_id: str | None = None) -> list[dict]:
    query = supabase_admin.table("documents").update(data).eq("id", document_id)
    if user_id:
        query = query.eq("user_id", user_id)
    return query.or_("error_message.is.null,error_message.neq.deletion_pending").execute().data or []


def _mark_document_failed(document_id: str, error_message: str) -> None:
    try:
        _update_live_document(document_id, {"status": "failed", "error_message": error_message})
        logger.info("Document processing failed: document_id=%s", document_id)
    except Exception as error:
        propagate_stop(error)
        logger.error("Failed to mark document: document_id=%s error=%s", document_id, type(error).__name__)
