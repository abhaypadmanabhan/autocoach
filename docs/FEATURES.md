# Features

| Feature | How to reach it | Expected result | Key files | Verify |
| --- | --- | --- | --- | --- |
| iOS Files upload | Library → + → Choose file → PDF/PPTX. | Uploads with an indeterminate bar; Cancel stops the current attempt and returns to picking. Registers once and reaches ready, Choose another file after failure, or Check status after a bounded processing timeout. | `ios/AutoCoach/Upload/`, `ios/AutoCoachTests/DocumentUploadTests.swift`, `ios/AutoCoachUploadUITests/UploadFlowUITests.swift` | `scripts/verify ios-upload` and `scripts/verify ios-upload-ui` (synthetic in-memory session and intercepted network only). |
| Quiz request limit | Call `GET /quiz/sessions/{session_id}` with a bearer token. | Quiz requests count against a per-user, 60-second limit. Requests above the limit return HTTP 429. | `backend/app/api/routes/sessions.py`, `backend/app/core/rate_limit.py` | From `backend`, run `python -m pytest -q --ignore=tests/test_evals_review_fixes.py` with the dummy settings from `.github/workflows/ci.yml`. |
