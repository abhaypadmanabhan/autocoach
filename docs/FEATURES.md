# Features

| Feature | How to reach it | Expected result | Key files | Verify |
| --- | --- | --- | --- | --- |
| iOS Files upload | Library → + → Choose file → PDF/PPTX. | Uploads to the user's Storage path, registers once and reaches ready, a designed failure or a bounded processing timeout; cancelled attempts cannot overwrite a new run. | `ios/AutoCoach/Upload/`, `ios/AutoCoachTests/DocumentUploadTests.swift` | `scripts/verify ios-upload` (synthetic in-memory session and intercepted network only). |
| Quiz request limit | Call `GET /quiz/sessions/{session_id}` with a bearer token. | Quiz requests count against a per-user, 60-second limit. Requests above the limit return HTTP 429. | `backend/app/api/routes/sessions.py`, `backend/app/core/rate_limit.py` | From `backend`, run `python -m pytest -q --ignore=tests/test_evals_review_fixes.py` with the dummy settings from `.github/workflows/ci.yml`. |
