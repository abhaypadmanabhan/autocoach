# Features

| Feature | How to reach it | Expected result | Key files | Verify |
| --- | --- | --- | --- | --- |
| Quiz request limit | Call `GET /quiz/sessions/{session_id}` with a bearer token. | Quiz requests count against a per-user, 60-second limit. Requests above the limit return HTTP 429. | `backend/app/api/routes/sessions.py`, `backend/app/core/rate_limit.py` | From `backend`, run `python -m pytest -q --ignore=tests/test_evals_review_fixes.py` with the dummy settings from `.github/workflows/ci.yml`. |
| Golden retrieval eval | From `backend`, run `python -m evals.run_ragas --doc all` with the eval environment. | Reports Ragas scores and matches curated evidence fingerprints against retrieved contexts. | `backend/evals/golden/`, `backend/evals/evidence.py`, `backend/evals/run_ragas.py` | From `backend`, run `python -m pytest -q evals/tests/test_tuples_io.py evals/tests/test_run_ragas.py` with the CI eval test dependencies. |
