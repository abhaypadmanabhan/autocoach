"""Wait for the staging backend to report the commit CI is about to smoke."""
import json
from http.client import HTTPException
import os
import re
import time
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from stage_smoke import NoRedirects, SmokeFailure, positive_seconds
from verify_hosts import production_identifiers, production_match


WAIT_SECONDS = 900
POLL_SECONDS = 15


def main() -> int:
    try:
        backend = os.environ.get("SMOKE_BACKEND_URL", "").strip().rstrip("/")
        commit = os.environ.get("GITHUB_SHA", "")
        parsed = urlsplit(backend)
        if (not backend or production_match(backend, production_identifiers())
                or parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment):
            raise SmokeFailure("SMOKE_BACKEND_URL must be a readable staging HTTP origin")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
            raise SmokeFailure("GITHUB_SHA must contain the expected 40-character commit")
        wait = positive_seconds("SMOKE_COMMIT_WAIT_SECONDS", WAIT_SECONDS)
        pause = positive_seconds("SMOKE_COMMIT_POLL_SECONDS", POLL_SECONDS)
    except (OSError, ValueError, SmokeFailure) as error:
        reason = str(error) if isinstance(error, SmokeFailure) else "configuration unavailable"
        print(f"stage-commit: FAIL: {reason}", flush=True)
        return 1
    opener = build_opener(NoRedirects())
    deadline = time.monotonic() + wait
    print("stage-commit: waiting for health.commit to match GITHUB_SHA", flush=True)
    while time.monotonic() < deadline:
        try:
            request = Request(backend + "/health", headers={"Accept": "application/json"})
            with opener.open(request, timeout=min(pause, deadline - time.monotonic())) as response:
                health = json.loads(response.read())
            if isinstance(health, dict) and health.get("commit") == commit:
                print("stage-commit: PASS", flush=True)
                return 0
        except (HTTPException, URLError, OSError, ValueError):
            # A deploy can briefly make health unavailable. Never echo a response body.
            pass
        time.sleep(min(pause, max(0, deadline - time.monotonic())))
    print("stage-commit: FAIL: timed out waiting for health.commit to match GITHUB_SHA (missing field or older build)", flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
