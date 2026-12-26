"""Repeat-safe owner backfill. Default is read-only dry-run; prints counts only."""
import argparse
from contextlib import closing
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def document_owners() -> list[dict]:
    from app.core.supabase import supabase_admin
    documents = []
    last = None
    while True:
        query = supabase_admin.table("documents").select("id,user_id").order("id").limit(500)
        if last is not None:
            query = query.gt("id", last)
        page = query.execute().data or []
        documents.extend(page)
        if len(page) < 500:
            return documents
        last = page[-1]["id"]


def backfill(*, client, documents: list[dict], collection: str, dry_run: bool = True) -> dict:
    from qdrant_client.models import Filter, FieldCondition, MatchValue
    scanned = changed = 0
    for doc in documents:
        offset = None
        while True:
            points, offset = client.scroll(collection_name=collection, scroll_filter=Filter(must=[
                FieldCondition(key="document_id", match=MatchValue(value=str(doc["id"])))]),
                offset=offset, limit=256, with_payload=True, with_vectors=False)
            scanned += len(points)
            missing = [point.id for point in points if (point.payload or {}).get("user_id") != str(doc["user_id"])]
            changed += len(missing)
            if missing and not dry_run:
                client.set_payload(collection_name=collection, payload={"user_id": str(doc["user_id"])},
                    points=missing, wait=True)
            if offset is None:
                break
    return {"documents": len(documents), "points": scanned, "would_change" if dry_run else "changed": changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    # Do not import core.qdrant here: its server-startup helper creates indexes,
    # which would turn a dry run into a write before parsing the flag.
    from qdrant_client import QdrantClient
    from app.config import get_settings
    settings = get_settings()
    # The pinned client has close() but is not a context manager.
    with closing(QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key)) as client:
        if args.apply:
            for key in ('document_id', 'user_id'):
                client.create_payload_index(collection_name=settings.qdrant_collection,
                    field_name=key, field_schema='keyword', wait=True)
        print(backfill(dry_run=not args.apply, client=client,
            documents=document_owners(), collection=settings.qdrant_collection))


if __name__ == "__main__":
    main()
