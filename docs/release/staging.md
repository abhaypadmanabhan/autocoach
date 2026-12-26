# Staging checks

Staging is a separate Supabase project (Auth, Storage and Postgres), a backend following `dev`,
and a separate Qdrant collection. Web previews and laptops use these test resources. Production
identifiers live in `backend/production_hosts.txt`; both checks use that list.

## Where staging lives

Addresses are not written here. Read them from the repository variables:
`gh variable list` shows `STAGING_BACKEND_URL`, `STAGING_SUPABASE_URL` and
`STAGING_SUPABASE_PUBLISHABLE_KEY`.

| Piece | Where |
| --- | --- |
| Backend | Railway project `autocoach backend`, environment `staging`, service `autocoach`. Follows `dev` and deploys every push without waiting for CI. |
| Database, Auth, Storage | Supabase project `autocoach-staging` (same organisation and region as production). Email confirmation is off so the smoke can sign in. |
| Vectors | Collection `documents_staging` in the same Qdrant cluster as production. `ENVIRONMENT=staging` refuses to start on `documents`. |
| Web | Vercel Preview and Development settings use the staging backend and Supabase; Production settings are separate entries. Staging's CORS list allows the `dev` branch preview and `http://localhost:3000`; other preview addresses are refused by the backend. |
| Model keys, Langfuse, Sentry | Shared with production; Langfuse and the backend report `staging` as the environment. |

Each Railway environment carries the two commands in its own service settings, because Railway
stops reading `railway.toml` for existing services on 2027-01-01: pre-deploy
`python scripts/migrate.py --predeploy`, start
`uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 2`.

Change a staging variable in the Railway dashboard with the `staging` environment selected, then
read it back: `railway variable list --environment staging --service autocoach` (this prints
values). `railway environment edit --service-config` (CLI 5.91.2) answered `No changes to apply`
and changed nothing here.

## Run the smoke

Set these environment variables in the calling shell or CI environment; the smoke does not read
settings files and never prints credentials:

| Variable | Purpose |
| --- | --- |
| `SMOKE_BACKEND_URL` | Required backend HTTP origin. |
| `SMOKE_SUPABASE_URL` | Required Supabase HTTP origin. |
| `SMOKE_SUPABASE_PUBLISHABLE_KEY` | Required public client key. |
| `SMOKE_SUPABASE_SECRET_KEY` | Optional Auth admin key for confirmed-account creation and account deletion. |
| `SMOKE_EMAIL_DOMAIN` | Optional new-account domain; default `example.com`. |
| `SMOKE_WAIT_SECONDS` | Optional limit for each document/quiz state wait; default 180 seconds. |
| `SMOKE_POLL_SECONDS` | Optional pause between state reads; default 2 seconds. |

```bash
scripts/verify stage-smoke
scripts/verify stage-smoke
# With the admin key set, also remove the account and verify sign-in fails:
scripts/verify stage-smoke --delete-user
```

Each run signs up and signs in, uploads the committed three-page original PDF to the `documents`
bucket under the user's id, registers it, waits for ready, answers two questions, reads completed
results, then deletes the document and confirms a 404. Background free-text grading is allowed to
finish before checking results; grades do not determine success. Cleanup also runs after failure,
Ctrl-C or SIGTERM and removes an uploaded blob if registration fails. CI leaves test accounts;
`--delete-user` removes its account on success or failure. With the admin key the smoke creates a confirmed
account through the admin interface and does not call sign-up: production Auth refuses a made-up
test address (HTTP 400) and rate-limits repeats (HTTP 429). Sign-up itself is proven by runs
without the key, as in CI.

Production is refused before requests. An explicitly approved production run requires
`--allow-production --delete-user` and the admin key. Never put the admin key in repository variables.

## Check laptop settings and migrations

```bash
scripts/verify env
scripts/verify env --file /path/to/backend-settings --frontend-file /path/to/frontend-settings
scripts/verify db-empty
```

The environment report reads only `SUPABASE_URL`, `SUPABASE_POOLER_URL` (otherwise `DATABASE_URL`),
`QDRANT_URL` and `QDRANT_COLLECTION` from `backend/.env`, plus `NEXT_PUBLIC_BACKEND_URL` and
`NEXT_PUBLIC_SUPABASE_URL` from `frontend/.env.local`. It prints host names and the collection,
never URL credentials, ports, paths or queries. Production references are checked in both the host
and decoded username, because Supabase poolers share hosts. A username match prints only
`(production project)` beside the host. Empty values and missing default files say `unset`.
A set but invalid URL says `unreadable` and exits 1 without printing any of it. An explicit missing
settings file exits 2 with one error line. Database names `SUPABASE_POOLER_URL` and `DATABASE_URL`
require exact capitals, like Alembic; other backend names accept lowercase, like the settings loader.
Exit 1 means an unreadable URL, production host/project or unsafe vector collection: choose the
staging resources and set a staging collection instead of the default
`documents`. An invalid collection is also unsafe. `db-empty` needs Docker and the backend Python
dependencies; success ends with `schema diff: no differences`.

## Read failures

`stage-smoke: FAIL at <step>: <reason>` exits 1. A missing setting or production refusal means fix
configuration before retrying. `no sign-up session` means disable email confirmation on staging
or supply the admin key. `HTTP 429` means quota/rate limit; other HTTP codes identify the failing
interface without exposing its response. `timed out` means the expected ready/completed state
did not arrive within the limit. A results mismatch means both answers were not recorded.
`cleanup failed` means inspect that test account/document before retrying. Connection/JSON errors
mean the endpoint is unavailable or is not serving the expected API. Every step prints its duration.

CI pins Python to 3.11.9 on Ubuntu 24.04 and checks it against `backend/runtime.txt`. The migrations job uses
`db-empty`; frontend CI also runs `npm test`. Smoke runs twice on `dev` pushes and manual dispatch,
using repository variables `STAGING_BACKEND_URL`, `STAGING_SUPABASE_URL` and
`STAGING_SUPABASE_PUBLISHABLE_KEY`. Missing variables produce a visible warning and skip both smoke
steps; this is no evidence of a passing smoke. Disable email confirmation on the staging Auth
project for CI, which has no admin key.

Before either smoke, CI runs `python scripts/wait_for_staging_commit.py`. It reads
`SMOKE_BACKEND_URL` and `GITHUB_SHA` and polls `/health` every 15 seconds for up to 15 minutes.
The JSON `commit` must exactly match `GITHUB_SHA`; a missing field or older build eventually fails
with `stage-commit: FAIL: timed out`. Manual dispatch can explicitly set the boolean
`skip_commit_wait` to test an older staging build. A dev push always waits.
For local fixture tests only, `SMOKE_COMMIT_WAIT_SECONDS` and `SMOKE_COMMIT_POLL_SECONDS` override
the wait and interval; CI uses the defaults.

## Stage 2 gates

Run these only on an isolated copy with no real users. They create confirmed test accounts,
exercise real upload/quiz/export/deletion flows, and temporarily change shared `plan_limits`
rows for the monthly model budget, user/service stored bytes and user/service chunks. Each gate restores its original
values and attempts every cleanup phase after failure, Ctrl-C, SIGTERM or SIGHUP. Failed API
deletion still proceeds to owned files, optional vectors and Auth deletion; errors name account
UUIDs, never email addresses. Do not run two copies at once or edit those rows during a run.
Before changing shared limits, the gate requires their documented starting values: service
model_budget_usd_month = 15, free/service stored_bytes = 262144000/838860800 and
free/service stored_chunks = 10000/100000. It refuses a changed value and says
which limit to restore first. SIGKILL cannot be handled: it can leave limits, alert marks and
test accounts behind. The next run refuses the dirty limit; inspect the printed account UUIDs,
use the recovery commands below before retrying. A stopped_at mark with spend below the configured limit is also refused before accounts are created.
A lost connection or cleanup error also requires inspection before the copy is reused.

Use the four `SMOKE_*` connection settings from the smoke table above; the secret key is
**required** here for schema discovery, account creation and limit restoration. The script reads
only environment variables, never a settings file or credential store. Production origins and
the production vector collection are refused before any request. There is no override flag.
The script never prints keys, passwords, JWTs or signed upload links. Every non-loopback origin
must use HTTPS and have its exact hostname in `STAGE2_ALLOWED_HOSTS` (spaces or commas). A production
host is refused even if listed. Loopback hosts are always allowed. Missing settings and refused
origins print the setting and safe reason, with a hostname only.

Fill the allow list from the repository variables and the Qdrant URL already selected from the
**staging** service's own `QDRANT_URL` setting through the approved release process. Do not type
or publish hostnames, and do not copy production settings:

```bash
export SMOKE_BACKEND_URL="$(gh variable get STAGING_BACKEND_URL)"
export SMOKE_SUPABASE_URL="$(gh variable get STAGING_SUPABASE_URL)"
# GATES_QDRANT_URL is the staging service's QDRANT_URL, already in this shell.
export STAGE2_ALLOWED_HOSTS="$(python - <<'PYHOSTS'
import os
from urllib.parse import urlsplit
names = ("SMOKE_BACKEND_URL", "SMOKE_SUPABASE_URL", "GATES_QDRANT_URL")
print(" ".join(urlsplit(os.environ[name]).hostname for name in names if os.environ.get(name)))
PYHOSTS
)"
```

```bash
scripts/verify stage2-gates
scripts/verify stage2-gates --only 1,6
```

The numbered checks are: 1 isolation across database/functions/storage/backend routes;
2 ten concurrent quiz starts and exact quota/session counts; 3 one-cent refusal and an existing
quiz's backed spend promise; 4 full storage plus expired/rejected signed-link replays;
5 generated hostile files and a planted instruction marker; 6 export/erasure and old-token
rejection; 7 graded, unanswered and pending free-text answer keys. Every selected check must
print `GATE n PASS` for exit 0. `GATE n FAIL` gives a safe description of what was seen and
exits 1. A 429 rate-limit response is not accepted as evidence of ownership or file rejection.

Optional vector proof requires all three `GATES_QDRANT_URL`, `GATES_QDRANT_API_KEY` and
`GATES_QDRANT_COLLECTION`. Gate 1 scrolls B's real document points and requires B's owner id on every one. Gate 6 requires
positive document-filtered counts before erasure, then zero by document (including ownerless
points) and owner afterwards. A second account keeps its rows, original file bytes and vectors unchanged throughout erasure. It also creates an avatar and saved onboarding data before deletion. Without all
three the configuration is refused; with none it explicitly prints `skipped: no vector settings`.
Other waits use `SMOKE_WAIT_SECONDS` and `SMOKE_POLL_SECONDS`. Each orphan-age or daily-job wait uses `GATES_JOB_WAIT_SECONDS` (default 90000 seconds,
just over a day per phase). These long waits poll once a minute and tolerate connection failures and HTTP 5xx until their deadline. Short document/quiz waits still fail promptly. The gate can renew an expired access token for cleanup after a
definite 401; it never resends an uncertain deletion.

Gate 4 first refuses an upload without consent and proves that full storage leaves no grant.
It then expires an abandoned grant and replays a rejected upload's still-valid signed link with
a valid PDF of the same declared size. Both registration attempts must be refused. Refusal frees
the slot immediately and keeps the daily upload counted; the re-sent file has no registration
grant and is an orphan. It need not disappear immediately.

`ORPHAN AGE account=<uuid> upload=<uuid>` identifies that test object. The gate waits for it to
be older than 24 hours (or already removed), then prints `JOB WINDOW START`. Leave it running:
the daily uploads/orphan pieces must remove the expired abandoned file and the old orphan. The check requires both a fresh claim and the actual
absent-file/non-pending-grant state; an old claim is insufficient. For a shorter supervised run,
start `scripts/verify stage2-gates --only 4 --job-ran`. On the local disposable stack only,
backdate the exact orphan named by the printed account/upload UUIDs, and verify that it exists
with `created_at` older than 24 hours. On hosted staging, let it age naturally. After the gate
acknowledges its age and prints `JOB WINDOW START`, run this on the isolated backend using its
already-configured environment:

```bash
python -c 'from app.services.daily_cleanup import expire_uploads, sweep_orphans; expire_uploads(); sweep_orphans()'
```

`--job-ran` replaces only the claim-marker check: it still proves age, refused registration,
expired-grant and absent-file results. The local proof supervisor verifies one orphan before
backdating and zero afterwards; it never reopens a grant to make cleanup pass. Running the job before the handoff does not satisfy it. The daily CLI claims pieces once
per UTC day, so rerunning that CLI after an earlier claim may say `already claimed`; the manual
piece calls above perform the requested work without deleting shared claim rows.

Each budget/quota/storage refusal prints `LOG WINDOW ... START/END` in UTC. Read deployed backend
and provider-call logs for precisely those windows, using the separate window for the eleventh, isolated refused start. Gate 2 also requires exactly one quiz reservation per accepted start. No paid model, embedding or vector request may come from a refused start
or refused upload. These log checks are a release responsibility: HTTP alone cannot prove absence
of an external call. A local fake's passing gate does not establish that hosted provider property. For a disposable
local stack, `GATES_MODEL_CALL_LOG` may name an existing append-only provider-request log; zero-call
windows fail if that file grows. Hosted release proof still reads the real provider logs.
Gate 3 first sets the configured cap to current reserved money (or $0.000001 if zero), leaving no room for a new charge. It tests upload links and search for the exact 503 spend refusal, plus registration of a link
issued before the cap: registration accepts it, processing must fail with the budget sentence,
and no provider call occurs. Its reserved one-question free-text quiz must settle a new positive
grading charge after submission, with no next-question generation to confuse the evidence.

The one-cent phase sets the **configured** budget to $0.01, so it cannot admit a new whole-quiz
reservation. It does not rewrite aggregate spent/reserved money or invent charges. The next phase
measures a real completed quiz's reservation, permits one equivalent quiz, then returns the configured cap to $0.01 and proves that quiz finishes and grades with `spent <= reserved <= budget` in the monthly ledger.
The ledger preserves earlier promises when a configured cap is lowered below them. The gate
requires positive recorded cost and settled draws for its completed quizzes, and checks spent
against the backed ceiling measured before lowering the cap rather than just the ledger's CHECK constraint. It restores
the month row's alert50_at, alert80_at and stopped_at marks to their original values on exit;
actual aggregate spent remains truthfully counted. Account cleanup removes the test accounts'
personal reservations and draw rows.

Erasure checks every service-discovered table, including indirect document/session/concept/draw
references captured before deletion. The one intentional remaining row is a completed minimal
`account_deletions` tombstone with no paths, progress or error. Supabase's `/auth/v1/user` must
also refuse the old token; the command prints its status and a safe known error code. Repeated
DELETE, upload-url, quiz start and document listing must each return backend 401, and sign-in
must fail. Auth admin lookup of the deleted UUID must return 404, proving the sign-in record itself was removed. Avatar object addresses remain public; listing is own-folder only, including for anon.

Local proof, without any hosted requests:

```bash
backend/venv/bin/python -m unittest discover -s scripts/tests -p test_stage2_gates.py
backend/venv/bin/python -m unittest discover -s scripts/tests
```

The subprocess tests use one loopback HTTP fake, block every other socket, exercise all seven
successes and individual review break cases, verify cleanup after failure/SIGTERM, and check complete
output for credentials.

### Recovery after SIGKILL

Stop the old gate process before recovery. Use the isolated target database already configured
in the shell, from `backend/`. Restore only limits this run changed; these are the gate's required
starting values. These commands are for the operator after inspecting the failed run, never production:

```bash
psql "$SUPABASE_POOLER_URL" -v ON_ERROR_STOP=1 <<'SQL'
UPDATE public.plan_limits SET value=15 WHERE plan='service' AND key='model_budget_usd_month';
UPDATE public.plan_limits SET value=262144000 WHERE plan='free' AND key='stored_bytes';
UPDATE public.plan_limits SET value=838860800 WHERE plan='service' AND key='stored_bytes';
UPDATE public.plan_limits SET value=10000 WHERE plan='free' AND key='stored_chunks';
UPDATE public.plan_limits SET value=100000 WHERE plan='service' AND key='stored_chunks';
SQL
# Repeat for every test-account UUID printed by this run; do not use resident/customer UUIDs.
psql "$SUPABASE_POOLER_URL" -v ON_ERROR_STOP=1 -v test_user='PRINTED-TEST-ACCOUNT-UUID' <<'SQL'
INSERT INTO public.account_deletions(user_id) VALUES (:'test_user'::uuid) ON CONFLICT DO NOTHING;
SQL
python -m app.services.daily_cleanup
```

Restore month marks to the `MONTH MARKS BEFORE` line from that run. Empty variables below mean
null; replace them with the recorded timestamp if the original mark was non-null. This preserves
previous alerts and never resets real spend:

```bash
psql "$SUPABASE_POOLER_URL" -v ON_ERROR_STOP=1 -v before50='' -v before80='' -v before_stop='' <<'SQL'
UPDATE public.model_months
SET alert50_at=NULLIF(:'before50','')::timestamptz,
    alert80_at=NULLIF(:'before80','')::timestamptz,
    stopped_at=NULLIF(:'before_stop','')::timestamptz
WHERE month=date_trunc('month',now() AT TIME ZONE 'UTC')::date;
SELECT plan,key,value FROM public.plan_limits
WHERE key IN ('model_budget_usd_month','stored_bytes','stored_chunks');
SELECT month,spent,reserved,budget,alert50_at,alert80_at,stopped_at FROM public.model_months
WHERE month=date_trunc('month',now() AT TIME ZONE 'UTC')::date;
SELECT user_id,completed_at FROM public.account_deletions WHERE completed_at IS NULL;
SQL
```

Confirm each printed test account has completed deletion and has no Auth record, stored file or
vector point before reusing the copy. If the daily deletion piece already claimed today, run
`python -c 'from app.services.daily_cleanup import retry_deletions; retry_deletions()'`.
The normal hourly task retries it as well.

Gate 4 additionally checks service-wide bytes, pending-link byte reservations, both user/service
chunk limits, and preservation of the registered file after cleanup. Gate 5 adds a valid 501-slide
presentation and HTML-avatar rejection. On a disposable local stack, set `GATES_BACKEND_PID` to
the actual loopback backend process id: gate 5 samples its resident bytes and all parser descendants
every 100 ms, prints the peak and refuses a peak above `extract_memory_bytes`. Hosted runs must
capture equivalent backend/parser memory metrics for the gate 5 window; without a local PID the
script explicitly skips local sampling, so memory remains an operator proof obligation.

Gate 8 is `scripts/verify model-privacy`; it runs the transport-boundary tests for generation,
checking, grading (including its fallback), title, concepts, embeddings and quiz fallback without
hosted calls.

## Stage 2 release order

1. On the isolated staging copy, run `scripts/verify stage2-gates` and inspect every printed hosted
   log window first. Budget gate 3 may send real 50%/80%/stop alerts. Gate 4 needs one to two days on staging for orphan age and daily cleanup. Confirm all seven gates and the no-provider-call checks before production.
   Set `HEALTH_DEEP_TOKEN` and `OPENROUTER_API_KEY` through the approved release process and
   check the OpenRouter account's no-retention setting. Deep health requires `X-Health-Token`;
   shallow health and commit waiting remain unchanged.
   Before production also settle these, each with the owner:
   - **Stored data against the service limits.** The migration sets service-wide limits (800 MB of
     files and 100,000 chunks to start) and existing documents count. Read `sum(file_size)` of
     `documents` and the row count of `chunks` on the target database first. If either is above
     its limit every upload is refused from the first minute: raise the two `plan_limits` rows
     for plan `service` in the same release.
   - **Files stored before upload links.** The hourly job removes only files that an upload link
     was issued for. Files that no document names and that predate this release stay where they
     are. List their count and total size read-only, and remove them only with the owner's yes.
   - **Old traces.** Traces written before this release can hold question and answer text and
     are not removed by account deletion. Deleting them in the tracing service needs the owner's yes.
   - **Hosted settings the privacy page relies on.** The model account is set to route only to
     providers that keep nothing; `SENTRY_DSN` is set on the backend (without it the 50% and 80%
     budget alerts are log lines only); leaked-password protection is switched on in the sign-in
     service, or the page does not claim it.
   - **Whether an iPhone build is in the hands of users.** A build from before this release
     cannot upload and cannot open results that hold an ungraded question. If one is out,
     release the new build first.
2. On the target database/vector collection, dry-run the owner backfill, review its counts, then
   apply it before deployment, running both commands from `backend/`:

   ```bash
   python scripts/backfill_vector_owner.py --dry-run
   python scripts/backfill_vector_owner.py --apply
   ```

3. Deploy the backend at a quiet time, then the compatible web build immediately. A push to the
   production branch starts both hosts at once, so hold the web production deploy (or promote it
   by hand) until the backend's `/health` reports the new commit: until then the new web build's
   uploads, export and account deletion answer 404. Make the
   iPhone build available before or with it. Migration head is `b7d2e9f1a603`; it takes table
   locks with a 5-second lock limit and is safe to rerun. Direct uploads close when it runs.
   Open web tabs keep the old upload code until reloaded, and older iPhone builds cannot upload
   until updated. If migration succeeds but the new backend fails to start, the old backend keeps
   serving with uploads closed: fix forward to the compatible backend. Do not downgrade the migration.
   After deploy, from `backend/` on the target environment, run `alembic current` and require
   `b7d2e9f1a603` before publishing the compatible clients.
4. Once the new backend is live and all old workers and ingestion tasks have drained, backfill again. The old backend could have indexed more
   ownerless points between the first pass and deployment. Run both commands from `backend/`:

   ```bash
   python scripts/backfill_vector_owner.py --dry-run
   python scripts/backfill_vector_owner.py --apply
   ```

5. Check every point for a valid owner. From `backend/`, with the target environment already
   configured, this read-only command prints counts only and fails if any point lacks an owner:

   ```bash
   python - <<'PY'
   from contextlib import closing
   from uuid import UUID
   from qdrant_client import QdrantClient
   from app.config import get_settings

   settings = get_settings()
   missing = scanned = 0
   offset = None
   with closing(QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key)) as client:
       while True:
           points, offset = client.scroll(collection_name=settings.qdrant_collection,
               offset=offset, limit=256, with_payload=True, with_vectors=False)
           for point in points:
               scanned += 1
               try:
                   UUID((point.payload or {}).get("user_id", ""))
               except (ValueError, TypeError, AttributeError):
                   missing += 1
           if offset is None:
               break
   print(f"vector owners: {scanned} checked; {missing} missing or invalid")
   raise SystemExit(1 if missing else 0)
   PY
   ```

Redeploying the previous backend does not reopen client grants or restore the old direct-upload
flow. Keep compatible backend and client builds available for rollback.

The weekly live Ragas workflow is an operator eval in `development` mode, preserving its
independent default OpenAI judge and judge embeddings. Its database must be staging or a dedicated
eval project already migrated to stage 2, never production. It requires the OpenRouter repository
secret for app retrieval embeddings and synthetic answers through the current primary. The job
supplies no Langfuse keys, disables SDK tracing and passes `--no-langfuse`, so document and answer
text cannot reach Langfuse through this job. The workflow wiring is checked locally; it is
unproven until the next scheduled run.
