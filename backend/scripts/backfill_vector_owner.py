"""Repeat-safe owner backfill. Default is dry-run; prints counts only."""
import argparse
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_client.models import Filter, FieldCondition, MatchValue

from app.core.qdrant import qdrant_client, DEFAULT_COLLECTION_NAME, create_document_id_index
from app.services.account_data import rows


def backfill(*, dry_run: bool = True, client=None, documents=None, collection=DEFAULT_COLLECTION_NAME) -> dict:
    client = client or qdrant_client
    documents = rows("documents") if documents is None else documents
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
    if args.apply:
        create_document_id_index()
    print(backfill(dry_run=not args.apply))


if __name__ == "__main__":
    main()
