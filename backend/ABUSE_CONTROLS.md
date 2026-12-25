Basic abuse controls

File upload limit
1) Oversized upload (expect 413)
```bash
curl -X POST "${BACKEND_URL:-http://localhost:8000}/documents/upload" \
  -H "Authorization: Bearer $SUPABASE_JWT" \
  -F "file=@/path/to/large-file.pdf"
```

Document quota
1) After reaching the document cap (expect 429)
```bash
curl -X POST "${BACKEND_URL:-http://localhost:8000}/documents/upload" \
  -H "Authorization: Bearer $SUPABASE_JWT" \
  -F "file=@/path/to/small-file.pdf"
```

Daily quiz session quota
1) After reaching the daily limit (expect 429)
```bash
curl -X POST "${BACKEND_URL:-http://localhost:8000}/quiz/sessions/" \
  -H "Authorization: Bearer $SUPABASE_JWT" \
  -H "Content-Type: application/json" \
  -d '{"document_id":"DOC_ID","num_questions":5,"difficulty":"easy","question_types":["mcq"]}'
```

The start is counted before question 1 is generated, so a refused start makes no model, embedding or
vector call. A start that then fails is given back. The body is
`{"detail": {"error": "daily_limit_reached", "type": "quiz", "limit": 5, "message": "..."}}`.

Daily review session cap
1) After `REVIEW_SESSIONS_DAILY_LIMIT` review sessions in one UTC day, default 5 (expect 429 with `"type": "review"`)
```bash
curl -X POST "${BACKEND_URL:-http://localhost:8000}/quiz/sessions/" \
  -H "Authorization: Bearer $SUPABASE_JWT" \
  -H "Content-Type: application/json" \
  -d '{"mode":"review"}'
```
Review sessions do not use up the quiz quota. The cap counts today's rows in `quiz_sessions`, so deleting
a document also removes its review sessions from the count.

Model spend cap
1) With `LLM_SPEND_LEDGER_PATH` set and its total at `LLM_SPEND_CAP_USD`, start a quiz (expect 503 with
`{"error": "spend_cap_reached"}`). No other provider is tried, and the quiz is given back.

Rate limiting (quiz endpoints)
1) Burst requests (expect 429)
```bash
for i in $(seq 1 100); do
  curl -s -o /dev/null -w "%{http_code}\n" \
    -H "Authorization: Bearer $SUPABASE_JWT" \
    "${BACKEND_URL:-http://localhost:8000}/quiz/sessions/SESSION_ID/current"
done
```
