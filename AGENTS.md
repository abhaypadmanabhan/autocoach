# AGENTS.md

This file provides guidance to Codex and other coding agents when working with code in this repository.

## Project Overview

AutoCoach is an AI-powered tutoring app that turns documents (PDF, PPTX) into interactive adaptive quizzes via RAG.

**Tech Stack:**
- iOS app (SwiftUI, in `/ios`, generated from `ios/project.yml` with XcodeGen): the main client. Bundle ID `com.padzy.autocoach`; Debug builds use `com.padzy.autocoach.dev` so they install beside the Release app.
- Web frontend: Next.js 16 (App Router), React 19, TypeScript, TailwindCSS 4, SWR
- Backend: FastAPI, Python 3.11.9
- DBs: Supabase (Postgres + Auth + Storage), Qdrant Cloud (vectors)
- LLMs: production/staging require OpenRouter (`OPENROUTER_MODEL`, default `deepseek/deepseek-v4.1-flash`), including fallback (`OPENROUTER_FALLBACK_MODEL`). Direct Kimi is development/eval only.
- Embeddings: `text-embedding-3-small` (1536 dim), routed through OpenRouter with the same privacy rule.
- Observability: Langfuse v4. Migrated to Langfuse Cloud free tier on 2026-07-01 (Issue #16). Tracing is fully enabled and instrumented via 6 `@observe()` decorators. Configured on Railway with production environment settings and locally for development.

**Hosting:**
- Web frontend: Vercel (`https://autocoach-rho.vercel.app`)
- Backend: Railway (`https://autocoach-production.up.railway.app`). Self-hosted Langfuse stack that was co-located here was torn down 2026-05-19.
- Migration head: `b7d2e9f1a603`

## Commands

### Frontend (`/frontend`)
```bash
npm run dev      # Dev server at localhost:3000
npm run build    # Production build
npm run lint     # ESLint
npx tsc --noEmit # Type check
```

### Backend (`/backend`)
```bash
source venv/bin/activate
uvicorn app.main:app --reload  # Dev server at localhost:8000, docs at /docs
python scripts/migrate.py      # Run migrations with lock/statement timeouts. Reads SUPABASE_POOLER_URL (else DATABASE_URL)
                               # from the shell, never from .env, and refuses a production database.
pytest                         # Run tests (history in tasks/bugs.md)
```

## Architecture

### Document Processing Pipeline
```
Consent → POST /documents/upload-url → signed PUT to Storage → POST /documents/register with upload_id → bounded extraction → chunks → reserved embeddings → owner-scoped Qdrant upsert
```
The backend chooses `<user>/<upload>/<safe-name>.<ext>`; clients send only returned headers on the signed PUT and never generate storage keys. Direct bucket uploads and `POST /documents/upload` are closed. Register consumes one owner/path grant and checks real bytes/type.
Document status: `pending` → `processing` → `ready` (or `failed`).
Extraction is per page (PDF) or per slide (PPTX: title, body, table rows as `header: value`, speaker notes); chunks never cross a page or slide and carry `metadata.page` / `metadata.slide` (1-based) in Postgres and the Qdrant payload. Documents ingested before 2026-11-23 have empty metadata and get no citation. Up to 2,500 chunks; truncation is logged as `ingestion.truncated {json}`. Vectors are upserted in batches of 64.
On ingestion, also: AI-generated title + concept extraction over the whole document in one call when it fits ~300K tokens (else 10 evenly spaced windows); each concept's evidence chunks are stored in `concepts.chunk_ids`.

### Adaptive Quiz Flow (latency-split)
1. `POST /quiz/sessions/` — creates session + first question (synchronous LLM call).
2. `POST /quiz/sessions/{id}/answer` — fast write (~250ms p50). MCQ/T-F evaluated inline; `text_free` is graded by the LLM in the background and the result is polled.
3. `GET /quiz/sessions/{id}/next` — long-polls for the *next* question, generated in background (FSM: `pending → generating → ready → answered`, 30s stale-TTL self-heals).
4. Each question is written from passages chosen by `retrieval.retrieve_for_concept` (Qdrant dense + in-process BM25, RRF, neighbours) and checked before delivery (`quiz_generator._verified_question`): structural checks, a `source_quote` that must appear word for word in the passages, and a blind solver (`QUIZ_VERIFIER_MODEL`, default `openai/gpt-6-luna`) that must reach the key. Failure → regenerate once → true/false fallback → no question. Q1 skips the solver call unless `QUIZ_VERIFY_FIRST_QUESTION=true`. The explanation ends with `\n\nSource: Page n` / `Source: Slide n` when known; the web app splits that suffix off (`frontend/src/lib/explanation.ts`). `source_quote` and `context_chunks` are never stored or returned.
5. Free-text grading (`answer_evaluator.evaluate_free_text`) retrieves source passages, scores 0-2 against a rubric and returns one hint at score 1. `is_correct` = score 2; `score`, `hint`, `points_hit` are optional fields on `AnswerResult` and live in `questions.eval_result`.
6. Question selection: mastery-weighted concept selector with `RECENT_ASK_WINDOW=3` dedup (PR #10) — excludes any concept asked in the last 3 answered Qs. Two-level fallback for tiny core pools.

### LLM Layer (`backend/app/services/llm.py`)
- `call_kimi` (historical name) picks its backend in `_primary_llm()`: OpenRouter if `OPENROUTER_API_KEY` is set (model from `OPENROUTER_MODEL`), else Kimi direct via `KIMI_MODEL` in development/evals. Production/staging refuse to start without the OpenRouter key.
- Reasoning is suppressed per backend: Kimi direct sends `extra_body={"thinking": {"type": "disabled"}}`, OpenRouter sends `{"reasoning": {"enabled": false}}` (models that force reasoning, e.g. `z-ai/glm-5.3-flash`, reject this with a 400).
- `response.model` echo-check warns on silent provider downgrade.
- Every OpenRouter request carries a provider price ceiling (`OPENROUTER_MAX_PRICE_PROMPT` / `_COMPLETION`, USD per million tokens, default 0.15 / 0.60): OpenRouter will not route above it.
- `call_kimi` takes optional `model`, `temperature`, `response_format`, `max_tokens`.
- Every OpenRouter request also sends `zdr: true` and `data_collection: "deny"`, so only hosts that keep and train on nothing are used. The OpenRouter account must also be set to "ZDR only".
- Spend guard for evals and local runs: with `LLM_SPEND_LEDGER_PATH` set, every call is appended to that JSONL and refused once `LLM_SPEND_CAP_USD` is reached. Unset in production. At the cap `SpendCapReached` ends the request (HTTP 503 `{"error": "spend_cap_reached"}`); nothing falls back to another model.
- `call_openai` is a historical name for the OpenRouter fallback. Hosted model and embedding calls require a spend reservation; per-call draws settle actual costs. Whole-quiz promises let a started quiz finish when the month fills.
- Limits and atomic daily counters live in `plan_limits` (free/pro/admin, all finite); free: 5 quizzes, 5 reviews, 5 upload links, 50 searches/day, 2 documents, 10 questions/session, 250 MB. Service budget starts at $15/month and 800 MB stored; upload cap is 20 MB. Reads cache limits for 60 seconds; SQL counters/reservations read them atomically.

### Auth Pattern
- Supabase Auth with JWT bearer tokens.
- Frontend middleware (`frontend/src/lib/supabase/middleware.ts`) refreshes session + protects routes.
- Backend dependency `get_user_id_from_token` validates token via `supabase_admin.auth.get_user(token)`. **`user_id` is always derived from the token**, never from request body.
- Backend queries use the **service-role client** (`supabase_admin`): filter parent rows with `eq("user_id", str(user_id))` and check that ownership before querying child tables without an owner column. Client grants also deny everything except own `users` and `user_daily_usage` SELECT; no client function or write is allowed.
- `apiFetch<T>(path, options)` in `frontend/src/lib/api.ts` adds Bearer token.

### Observability (Langfuse)
- **Enabled.** Production suppresses document/answer input, output and exception text; Sentry also removes request bodies, locals and user data. Connected to Langfuse Cloud. Lifespan banner reads `Langfuse: enabled`. Traces are collected and sent to cloud.langfuse.com.
- Singleton client at `backend/app/observability/langfuse.py` — exception-safe constructor, host-agnostic. Configured via environment variables: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST`.
- Lifespan flush hook in `app/main.py`.
- `@observe()` decorators on: `quiz_generator.generate_quiz_questions`, `concepts.extract_concepts`, `answer_evaluator.evaluate_free_text`, `embeddings.get_embeddings`, `retrieval.retrieve_relevant_chunks`, `session_manager._update_concept_mastery`. Still in code, inert in NOOP mode.
- Lifespan banner: `Langfuse: enabled` (or `disabled (NOOP)`) — visible thanks to `logging.basicConfig(force=True)` in `main.py:28`.

### Background Tasks
- **Qdrant keep-alive** (PR #12): `qdrant_keepalive_loop` pings every `QDRANT_KEEPALIVE_INTERVAL_S` (default 300s) to prevent Cloud cluster suspension. Wrapped in `asyncio.to_thread`. Set env to `0` to disable. Per-replica + per-process (idempotent).

- **Daily cleanup:** hourly wakeup with shared per-day claims expires upload grants/orphans, retries deletion, and reconciles expired spend/rate rows. Manual entry: `python -m app.services.daily_cleanup`.

### Health Check
- `GET /health` — static 200 (cheap, used by Railway liveness probe). Both forms carry `commit` (`RAILWAY_GIT_COMMIT_SHA`, null off Railway); the CI smoke waits on it.
- `GET /health?deep=true` requires `X-Health-Token` matching `HEALTH_DEEP_TOKEN`; missing/wrong token returns the same 404 as an unknown route. Authorized probes return 503 with a `checks` map on degraded dependencies.

## Key Directories

```
frontend/src/
├── app/           # Next.js App Router: (auth), dashboard, upload, session, results, settings, onboarding
├── components/    # ui/ (shadcn), primitives-acx/ (custom OLED+Geist primitives), auth/
├── hooks/         # useQuiz, useDocuments, useUploadDocument, useDocumentProgress, useReviewQueue,
│                  # useOnboarding, useConcepts, useAvatar, useDailySprint, useToast
└── lib/           # api.ts, analytics.ts (PostHog), supabase/, validation/, types.ts, motions.ts,
                   # date.ts, errorMessages.ts, milestones.ts, utils.ts

backend/app/
├── api/routes/    # documents, health, onboarding, review, sessions, xp
├── services/      # ingestion, text_extraction, chunking, embeddings, retrieval,
│                  # quiz_generator, session_manager, answer_evaluator, concepts,
│                  # llm, usage, abuse_controls
├── observability/ # langfuse.py (singleton + lifespan flush)
├── core/          # supabase.py (admin + public clients), qdrant.py (client + keepalive), rate_limit.py
├── db/            # SQLAlchemy base + models (alembic target)
├── models/        # Pydantic models (quiz.py, documents.py)
├── schemas/       # onboarding schemas
├── config.py      # Settings (pydantic-settings, .env-driven)
└── main.py        # FastAPI app, lifespan, CORS, router wiring
```

## API Endpoints (full list)

**Health**
- `GET /health` (+ `?deep=true`)

**Documents** (prefix `/documents`)
- `POST /upload-url` — consent, limits and monthly room checked before issuing a signed link
- `POST /register` — consume upload_id for this owner/path, verify real stored bytes, then process
- `GET /` — list user docs
- `GET /{id}` — single doc
- `GET /{id}/concepts` — extracted concepts
- `POST /{id}/search` — RAG search within doc
- `DELETE /{id}` — delete doc + chunks + Qdrant points
- `GET /progress/summary` — aggregate progress
- `GET /{id}/progress` — per-doc progress


**Quiz Sessions** (prefix `/quiz/sessions`)
- `POST /` — create session + first question
- `GET /{id}` — session status
- `GET /{id}/current` — current unanswered question
- `POST /{id}/answer` — submit answer (fast path, ~250ms p50)
- `GET /{id}/next` — long-poll for next question

**Other**
- `GET /review/today` — review-queue items
- `POST /xp/redeem` — redeem 100 XP for an extra quiz credit
- `GET /onboarding`, `POST /onboarding`
- `GET /me/export` — attachment JSON; ungraded answers stay private
- `DELETE /me` — `{ "confirm": "DELETE" }`; closes sign-in immediately and erases data, retrying failed pieces. A completed minimal UUID/time deletion record remains to deny old tokens.
- Every write route shares a database-backed 30/minute user limit. Sign-up metadata requires age 18 confirmation; web/native consent and privacy pages name the actual recipients.

## Database Tables (Supabase)

Core:
- `documents` — user_id, filename, file_type, status, chunk_count, ai_title
- `chunks` — document_id, content, chunk_index, embedding_id
- `quiz_sessions` — user_id, document_id, status, total_questions, correct_answers
- `questions` — session_id, `question_type` (real Postgres enum: `text_free`/`text_mcq`/`text_tf`/`rendered`), question_text, options, correct_answer, user_answer, is_correct, focus_concept_id, status (FSM), `render_kind` + `render_payload jsonb` (Phase 2 placeholders, currently unused)
- `concepts`, `user_concept_mastery` — adaptive selector inputs
- `user_daily_usage` — per-day quota tracking
- `user_onboarding`
- `user_xp` — XP balance
- `user_documents_progress`

Stage 2 tables: `plan_limits`, `usage_counters`, `model_months`, `spend_reservations`, `spend_draws`, `shared_rate_windows`, `upload_consents`, `upload_grants`, `account_deletions`. Every new object denies client access. `daily_sprints` is absent from the migrated schema.

## Environment Variables

Required in `.env`:
```
SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY, SUPABASE_SECRET_KEY
QDRANT_URL, QDRANT_API_KEY
OPENROUTER_API_KEY   # required on production/staging for models, fallback and embeddings
# Development/evals may use KIMI_API_KEY and OPENAI_API_KEY for direct providers
```

Optional:
```
LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST, LANGFUSE_ENVIRONMENT   # fully configured on Railway (production) and locally (development).
QDRANT_KEEPALIVE_INTERVAL_S=300         # 0 disables
GENERATION_STALE_TTL_SECONDS=30         # FSM self-heal threshold
QUIZ_VERIFIER_MODEL=openai/gpt-6-luna   # blind solver for question verification
QUIZ_VERIFY_FIRST_QUESTION=false        # true adds the solver call to the synchronous Q1
OPENROUTER_MAX_PRICE_PROMPT=0.15        # provider price ceiling, USD per million tokens
OPENROUTER_MAX_PRICE_COMPLETION=0.60
LLM_SPEND_LEDGER_PATH=, LLM_SPEND_CAP_USD=   # eval/local spend guard; leave unset in prod
NEXT_QUESTION_MAX_WAIT_MS=10000         # long-poll cap
FRONTEND_ORIGINS=...                    # comma-separated CORS allowlist
ENVIRONMENT=development|staging|production   # staging refuses to start with QDRANT_COLLECTION=documents
QDRANT_COLLECTION=documents             # vector collection; production uses the default, staging its own
HEALTH_DEEP_TOKEN=                    # required for authorized deep-health requests
OPENROUTER_FALLBACK_MODEL=            # fallback through the same private route
MIGRATION_LOCK_TIMEOUT=5s, MIGRATION_STATEMENT_TIMEOUT=60s   # scripts/migrate.py
```

Frontend needs `NEXT_PUBLIC_BACKEND_URL` and Supabase publishable keys.

## Critical Gotchas (read before touching anything)

- **`vercel.json` has NO `ignoreCommand`** — DO NOT add one. Previous attempt silently skipped every deploy for weeks.
- **Migrations run in Railway's pre-deploy step** (`python scripts/migrate.py --predeploy`), not at app start. If the step fails the deploy stops and the previous build keeps serving. The start command is uvicorn only. CWD is `backend/` (per nixpacks Python inference). DO NOT add `cd backend &&`. Railway stops reading `railway.toml` for existing services on 2027-01-01 (docs.railway.com/config-as-code/reference): the same two commands must be set in each service's settings.
- **Only the deploy step may migrate production.** `backend/alembic/env.py` refuses any write to a database named in `backend/production_hosts.txt` unless it was started by `migrate.py --predeploy` on Railway's production environment. `railway run alembic upgrade head` on a laptop is refused; `railway run alembic current` (read-only) still works. Never type `railway run python scripts/migrate.py --predeploy`: that is the one command that still gets through.
- **The migration chain starts at `000000000001` (the live shape) and stage 2 adds head `b7d2e9f1a603`.** A database built from empty is marked and skips the 16 older revisions, which also refuse to downgrade there. New migrations go after the head. Stage 2 cannot downgrade; redeploying old code keeps the closed client grants, so release backend first, then web and a compatible iPhone build. `scripts/verify db-empty` proves an empty database builds to the live shape (`backend/alembic/schema/`).
- **Alembic uses `SUPABASE_POOLER_URL`** (Session pooler, port 5432, IPv4) NOT `DATABASE_URL` (direct host, IPv6, unreachable from Railway egress). Fallback chain in `backend/alembic/env.py`.
- **CSP set in `frontend/next.config.ts` only.** Allows: Railway backend, Supabase, PostHog (`us.i.posthog.com`, `us-assets.i.posthog.com`). Do not add `app.posthog.com`.
- **Migration `6e3be108bedc` drops the stale Supabase CHECK** (`DROP CONSTRAINT IF EXISTS questions_question_type_check`, lines 28-31) before backfilling the enum — idempotent, safe on fresh + already-migrated DBs. (Previously flagged here as missing this; verified present 2026-06-27, gotcha was stale.)
- **`render_kind`/`render_payload` columns** exist but unused until Phase 2 (Mermaid + Plotly).
- **Service-role client bypasses RLS** — filter owner columns directly; child tables without user_id require an owner-checked parent in the same path. Audit every new route.
- **Read rate limiter (`core/rate_limit.py`) is per-worker**; writes share an atomic database window across workers. Daily quotas (Postgres-backed) are the plan gate: a quiz start is counted before question 1 is generated and given back if the start fails before it has spent any money; review sessions have their own daily cap. Both refuse with HTTP 429 before any model, embedding or vector call.
- **Frontend design system is "Quiet Brutalism" (Padzy OS), light-only** — warm cream `#F9F1E6` ground, ink `#171717`, single emerald accent `#109462`, error `#C2402A`. Fonts: Space Grotesk (display) / Inter (body) / Space Mono (all data) via `next/font/google`. ALL radii are 0 (zeroed in `globals.css` `@theme`). Hard offset shadow (`.shadow-hard`, 4px ink, zero blur) is reserved for primary CTA buttons + the active quiz card ONLY. No blurred shadows, gradients, `backdrop-blur`, pills, or dark mode (next-themes removed). Any future `shadcn add` pulls rounded/shadowed defaults — audit and brutalize before committing. Status = `StatusMark` (form carries state, colour only on failure). **Numbered mono kickers (`01 / DASHBOARD`) are BANNED** — overruled 2026-07-27 as AI slop; use a real title in the display face, or nothing. **Mono is for data only** (counts, percentages, timers, IDs) — labels, buttons and body copy are Inter, sentence case, never forced uppercase. Progress bars are 8pt, not hairlines. The house UI-UX vault (`~/Documents/Obsidian Vault/UI-UX`, `AI Design Tells.md`) outranks this design system wherever they conflict.

## Evals

- `backend/evals/quiz_quality.py` — question-quality eval (validity, evidence-hit, closed-book guess rate, completion, latency, cost per quiz) with `--replay`, `--gate` and `--rejudge`; see `backend/evals/README.md`.
- `backend/evals/grading_cases.py` — 20 labelled free-text grading cases, `--baseline` for the old grader.
- `backend/evals/concept_coverage.py` — share of a document's deciles that hold concept evidence.
- Frontend unit tests: `cd frontend && npm test` (Node's built-in runner, no dependency).

## Specs

- `docs/specs/kimi-k2.6-migration.md` — K2.5 → K2.6 model bump
- `docs/FEATURES.md` — current feature map (how to reach each feature, expected result, key files, verify command); the session-start read
- `docs/HANDOFF.md` — historical engineering handoff from 2026-05-10 (Phase 1.7); kept for history, not current state
- `tasks/bugs.md` — test-failure tickets, all resolved 2026-05-14 (65 passed). NOTE: gitignored, absent in fresh clones
- `tasks/lessons.md` — captured corrections (per global instructions)

## Phase 1.7 Status (current sprint — Eval & Observability)

Done:
1. ~~Self-hosted Langfuse on Railway~~ — decommissioned 2026-05-19. Migrated to Langfuse Cloud free tier on 2026-07-01. ✅
2. `@observe()` instrumentation on 6 LLM + retrieval call sites ✅
3. Smoke-test traces visible in UI (parent + generation child, env+release tags) ✅ — verified on Langfuse Cloud.

Next:
4. Golden eval set: 3 PDFs (DDIA, Product Analytics, Attention Is All You Need) × 50 (question, source_chunk, ideal_answer) tuples
5. Ragas integration (faithfulness, context_recall, context_precision)
6. Hand-grade 50 answers for human-vs-LLM-judge agreement
7. DeepEval pytest CI gates
8. Chunking sweep (size 200/500/1000 × overlap 0/50/100)
9. Optional: hybrid retrieval (BM25 + dense) for recall@5 > 0.85

## Active Branches

- `dev` — integration branch; PRs merge here
- `main` — production
- The native iOS app lives in `ios/` on `dev`. The older Expo app in `mobile/` (`feat/ios-mobile-app`) is not the current iOS client.

## Staging

A second Supabase project, its own Qdrant collection and a Railway backend that follows `dev`; web previews and laptops point at it. Addresses, the smoke (`scripts/verify stage-smoke`), the laptop check (`scripts/verify env`, must report no production host) and how to read failures: `docs/release/staging.md`.

## How To Verify Prod Is Healthy (5-min check)

1. `curl https://autocoach-production.up.railway.app/health` → 200
2. With `HEALTH_DEEP_TOKEN` already in the shell: `curl -H "X-Health-Token: $HEALTH_DEEP_TOKEN" 'https://autocoach-production.up.railway.app/health?deep=true'` → 200 with `checks: {qdrant: ok, postgres: ok}`
3. `railway run alembic current` → `b7d2e9f1a603`
4. Open https://autocoach-rho.vercel.app/ in incognito → no console errors, login works
5. Consent → signed upload of a small PDF → wait ready → Start Quiz → answer 2 questions. Langfuse carries timings/costs without private text in production. Stage 2 isolation/budget/deletion checks run only on staging: `scripts/verify stage2-gates` (see `docs/release/staging.md`).

## Herdr (multi-agent orchestration) — verified 2026-07-27

Herdr (skill: `herdr`, requires `HERDR_ENV=1`) dispatches real coding agents
(claude/codex/cursor/opencode/cline/agy) to real work in parallel panes — proven on a
live Tokei release and on AutoCoach iOS M3.

**Before fanning out on this repo, read the orchestration vault:**
`/Users/abhayp/Documents/Obsidian Vault/Herdr` — `START HERE.md`, then
`System/Orchestration Protocol.md`, `System/Agent Roster.md`,
`Herdr/Herdr - Gotchas and Limits.md`. It ships a `bin/herd` CLI that implements the
whole protocol (`herd doctor|init|task new|spawn|dispatch|wait|collect|cleanup`).
Full usage + the verified `agent_pane_busy` recovery are in the global
`~/.claude/CLAUDE.md`.

Repo-specific routing:
- Delegates write results to `~/.herd/runs/<run>/tasks/<id>.result.{md,json}` — the
  orchestrator reads files, never terminal output.
- One worktree per lane, and **lanes must not share files.** iOS lanes split cleanly by
  screen (`ios/AutoCoach/<Feature>/`); shared files like `Design/ACX.swift`,
  `Networking/Models.swift` and `project.yml` are a **serialized foundation lane** that
  must land before the feature lanes start.
- `backend/**` is frozen for iOS work — client-only changes. `frontend/**` is read-only
  reference for intended UX.
- Never assign the review of a lane to the slot that wrote it.
