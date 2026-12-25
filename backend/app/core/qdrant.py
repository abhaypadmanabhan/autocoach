"""Qdrant vector database client and utilities."""

import asyncio
import logging
from uuid import uuid4

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue

from app.config import get_settings

logger = logging.getLogger(__name__)

settings = get_settings()

# Initialize Qdrant client
qdrant_client = QdrantClient(
    url=settings.qdrant_url,
    api_key=settings.qdrant_api_key,
)

# Chunk location keys copied from chunk metadata into the point payload.
LOCATION_KEYS = ("page", "slide")

# Points per upsert request. 64 points of 1536 floats is about 2 MB of JSON:
# a 6 MB batch of 200 timed out on a slow uplink.
UPSERT_BATCH_SIZE = 64

# Collection settings. The name comes from QDRANT_COLLECTION, so environments
# can share a cluster without sharing vectors.
DEFAULT_COLLECTION_NAME = settings.qdrant_collection
VECTOR_SIZE = 1536  # OpenAI text-embedding-3-small dimensions


def ensure_collection_exists(collection_name: str = DEFAULT_COLLECTION_NAME) -> None:
    """
    Check if a collection exists in Qdrant, create it if not.

    Args:
        collection_name: Name of the collection to check/create.
    """
    try:
        # Get list of existing collections
        collections = qdrant_client.get_collections()
        collection_names = [c.name for c in collections.collections]
        
        if collection_name in collection_names:
            logger.info(f"Collection '{collection_name}' already exists")
            return
        
        # Create collection
        qdrant_client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(
                size=VECTOR_SIZE,
                distance=Distance.COSINE
            )
        )
        logger.info(f"Created collection '{collection_name}' with vector size {VECTOR_SIZE}")
        
        # Create payload index for document_id to enable filtering
        try:
            qdrant_client.create_payload_index(
                collection_name=collection_name,
                field_name="document_id",
                field_schema="keyword"
            )
            logger.info(f"Created payload index for document_id in '{collection_name}'")
        except Exception as e:
            # Index might already exist, which is fine
            logger.info(f"Payload index creation note: {e}")
    except Exception as e:
        logger.error(f"Failed to ensure collection exists: {e}")
        raise


def create_document_id_index(collection_name: str = DEFAULT_COLLECTION_NAME) -> None:
    """
    Create payload index for document_id field.
    Call this once for existing collections.

    Args:
        collection_name: Name of the collection to create index on.
    """
    try:
        qdrant_client.create_payload_index(
            collection_name=collection_name,
            field_name="document_id",
            field_schema="keyword"
        )
        logger.info(f"Created document_id index on '{collection_name}'")
    except Exception as e:
        logger.info(f"Index creation note: {e}")


def store_vectors(
    document_id: str,
    chunks: list[dict],
    embeddings: list[list[float]],
    collection_name: str = DEFAULT_COLLECTION_NAME
) -> list[str]:
    """
    Store vector embeddings in Qdrant.

    Args:
        document_id: The ID of the document these chunks belong to.
        chunks: List of chunk dictionaries with 'content', 'chunk_index', and 'metadata'.
        embeddings: List of embedding vectors corresponding to chunks.
        collection_name: Name of the Qdrant collection to store in.

    Returns:
        List of point IDs (UUIDs) that were stored.
    """
    if not chunks or not embeddings:
        logger.warning("No chunks or embeddings to store")
        return []
    
    if len(chunks) != len(embeddings):
        logger.error(f"Mismatch between chunks ({len(chunks)}) and embeddings ({len(embeddings)})")
        raise ValueError("Chunks and embeddings must have the same length")
    
    try:
        point_ids = []
        points = []
        
        for i, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
            point_id = str(uuid4())
            point_ids.append(point_id)
            metadata = chunk.get("metadata", {})
            
            point = PointStruct(
                id=point_id,
                vector=embedding,
                payload={
                    "document_id": document_id,
                    "content": chunk["content"],
                    "chunk_index": chunk["chunk_index"],
                    "metadata": metadata,
                    **{key: metadata[key] for key in LOCATION_KEYS if key in metadata},
                }
            )
            points.append(point)
        
        # Upload in batches: one request for a whole large document exceeds
        # Qdrant's 32 MB body limit.
        for start in range(0, len(points), UPSERT_BATCH_SIZE):
            qdrant_client.upsert(
                collection_name=collection_name,
                points=points[start:start + UPSERT_BATCH_SIZE],
            )

        logger.info(f"Stored {len(points)} vectors in collection '{collection_name}'")
        return point_ids
    except Exception as e:
        logger.error(f"Failed to store vectors: {e}")
        # A document whose upload stops part-way is marked failed; do not
        # leave its earlier batches behind as orphan points.
        delete_document_vectors(document_id, collection_name)
        raise


def delete_document_vectors(
    document_id: str,
    collection_name: str = DEFAULT_COLLECTION_NAME
) -> None:
    """
    Delete all vectors associated with a document from Qdrant.

    Args:
        document_id: The ID of the document whose vectors should be deleted.
        collection_name: Name of the Qdrant collection to delete from.
    """
    try:
        qdrant_client.delete(
            collection_name=collection_name,
            points_selector=Filter(
                must=[
                    FieldCondition(
                        key="document_id",
                        match=MatchValue(value=document_id)
                    )
                ]
            )
        )
        logger.info(f"Deleted vectors for document {document_id} from collection '{collection_name}'")
    except Exception as e:
        logger.warning(f"Failed to delete vectors for document {document_id}: {e}")


def search_vectors(
    query_embedding: list[float],
    document_id: str,
    top_k: int = 5,
    collection_name: str = DEFAULT_COLLECTION_NAME
) -> list[dict]:
    """
    Search for similar vectors in Qdrant filtered by document_id.

    Args:
        query_embedding: The embedding vector to search for.
        document_id: The document ID to filter by.
        top_k: Number of top results to return.
        collection_name: Name of the Qdrant collection to search.

    Returns:
        List of dictionaries containing chunk information:
        [{"id": str, "content": str, "chunk_index": int, "score": float,
          "metadata": dict}]
        where "id" is the stable Qdrant point ID (same UUID stored as
        chunks.embedding_id at ingestion) and "metadata" is {"page": n} or
        {"slide": n}, or {} for points stored before page-aware ingestion.
    """
    try:
        # Search in Qdrant using query_points (new API)
        results_wrapper = qdrant_client.query_points(
            collection_name=collection_name,
            query=query_embedding,
            query_filter=Filter(
                must=[
                    FieldCondition(
                        key="document_id",
                        match=MatchValue(value=document_id)
                    )
                ]
            ),
            limit=top_k
        )
        
        # Format results - access via results_wrapper.points
        results = [
            {
                "id": str(point.id),
                "content": point.payload.get("content", ""),
                "chunk_index": point.payload.get("chunk_index", 0),
                "score": point.score,
                "metadata": {
                    key: point.payload[key] for key in LOCATION_KEYS if key in point.payload
                },
            }
            for point in results_wrapper.points
        ]
        
        logger.info(f"Search found {len(results)} results for document {document_id}")
        return results
    except Exception as e:
        logger.error(f"Failed to search vectors: {e}")
        raise


# Ensure collection exists on module load
try:
    ensure_collection_exists()
except Exception as e:
    logger.error(f"Failed to initialize Qdrant collection: {e}")


async def keepalive_loop(interval_s: int) -> None:
    """Background task: ping Qdrant every interval_s seconds.

    Prevents the Qdrant Cloud cluster from suspending due to inactivity
    (which today blocked uploads + RAG mid-session). The ping is a cheap
    `get_collections()` call, run in a thread so it doesn't block the
    event loop.
    """
    if interval_s <= 0:
        logger.info("Qdrant keep-alive disabled (interval_s=%s)", interval_s)
        return

    logger.info("Qdrant keep-alive started (interval=%ss)", interval_s)
    try:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await asyncio.to_thread(qdrant_client.get_collections)
                logger.debug("Qdrant keep-alive ping ok")
            except Exception as e:
                logger.warning("Qdrant keep-alive ping failed: %s", e)
    except asyncio.CancelledError:
        logger.info("Qdrant keep-alive stopped")
        raise
