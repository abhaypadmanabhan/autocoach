# Features

| Feature | How to reach it | Expected result | Key files | Verify |
| --- | --- | --- | --- | --- |
| Quiz request limit | Call `GET /quiz/sessions/{session_id}` with a bearer token. | Quiz requests count against a per-user, 60-second limit. Requests above the limit return HTTP 429. | `backend/app/api/routes/sessions.py`, `backend/app/core/rate_limit.py` | From `backend`, run `python -m pytest -q --ignore=tests/test_evals_review_fixes.py` with the dummy settings from `.github/workflows/ci.yml`. |
