"""Use the same durable deletion workflow as DELETE /me. Never logs identity text."""
import argparse
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uuid import UUID
from app.services.account_data import request_deletion


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("user_id", type=UUID)
    args = parser.parse_args()
    result = request_deletion(str(args.user_id))
    print(result["status"])
    return 0 if result["status"] == "deleted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
