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
rows for the monthly model budget and free storage allowance. Each gate restores its original
values and removes its accounts/files even on failure, Ctrl-C or SIGTERM. Do not run two copies
at once or change those rows while the command is running. A hard kill or lost connection can
prevent cleanup; a cleanup failure requires inspection before the copy is reused.

Use the four `SMOKE_*` connection settings from the smoke table above; the secret key is
**required** here for schema discovery, account creation and limit restoration. The script reads
only environment variables, never a settings file or credential store. Production origins and
the production vector collection are refused before any request. There is no override flag.
The script never prints keys, passwords, JWTs or signed upload links.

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
`GATES_QDRANT_COLLECTION`. It counts exact owner-filtered points after erasure. Without all
three the configuration is refused; with none it explicitly prints `skipped: no vector settings`.
Other waits use `SMOKE_WAIT_SECONDS` and `SMOKE_POLL_SECONDS`. The daily-job wait uses
`GATES_JOB_WAIT_SECONDS` (default 90000 seconds, just over a day).

Gate 4 prints `JOB WINDOW START` after expiring two grants and attempting old-link replays.
Leave it running: the normal daily uploads piece must claim a new window after that timestamp,
expire the grants and remove both files. The check requires both a fresh claim and the actual
absent-file/non-pending-grant state; an old claim is insufficient. For a shorter supervised run,
start `scripts/verify stage2-gates --only 4 --job-ran`, then, **after** its printed handoff, run
this on the isolated backend using its already-configured environment:

```bash
python -c 'from app.services.daily_cleanup import expire_uploads, sweep_orphans; expire_uploads(); sweep_orphans()'
```

`--job-ran` replaces only the claim-marker check: it still waits for the database and storage
results. Running the job before the handoff does not satisfy it. The daily CLI claims pieces once
per UTC day, so rerunning that CLI after an earlier claim may say `already claimed`; the manual
piece calls above perform the requested work without deleting shared claim rows.

Each budget/quota/storage refusal prints `LOG WINDOW ... START/END` in UTC. Read deployed backend
and provider-call logs for precisely those windows, correlating accepted/refused requests in the
parallel-start window. No paid model, embedding or vector request may come from a refused start
or refused upload. These log checks are a release responsibility: HTTP alone cannot prove absence
of an external call. A local fake's passing gate does not establish that hosted provider property.

The one-cent phase sets the **configured** budget to $0.01, so it cannot admit a new whole-quiz
reservation. It does not rewrite aggregate spent/reserved money or invent charges. The next phase
measures a real completed quiz's reservation, permits one equivalent quiz, then removes remaining
headroom and proves that quiz finishes with `spent <= reserved <= budget` in the monthly ledger.
The ledger preserves earlier promises when a configured cap is lowered below them.

Erasure checks every service-discovered table, including indirect document/session/concept/draw
references captured before deletion. The one intentional remaining row is a completed minimal
`account_deletions` tombstone with no paths, progress or error. Supabase's `/auth/v1/user` must
also refuse the old token; the command prints its status and a safe known error code. Repeated
DELETE, upload-url, quiz start and document listing must each return backend 401, and sign-in
must fail. Avatar object addresses remain public; listing is own-folder only, including for anon.

Local proof, without any hosted requests:

```bash
backend/venv/bin/python -m unittest discover -s scripts/tests -p test_stage2_gates.py
backend/venv/bin/python -m unittest discover -s scripts/tests
```

The subprocess tests use one loopback HTTP fake, block every other socket, exercise all seven
successes and seven broken properties, verify cleanup after failure/SIGTERM, and check complete
output for credentials.

## Stage 2 release order

Migration head is `b7d2e9f1a603`. Before production, run the vector owner backfill
(`backend/scripts/backfill_vector_owner.py`) in dry-run mode first; review its counts, then apply
it through the approved release process. Set `HEALTH_DEEP_TOKEN` and `OPENROUTER_API_KEY` on the
backend, and check the OpenRouter account's no-retention setting. Deep health now needs the
`X-Health-Token` header; shallow health and the commit-wait check remain unchanged.

Release at a quiet time. The migration takes table locks with a 5-second lock limit and is safe
to rerun. Backend goes first and the compatible web build follows immediately; the iPhone build
must be available before or with that release. The migration closes direct uploads as soon as it
runs: older clients cannot upload into the bucket directly. Redeploying the previous backend does
not reopen those grants or restore the old upload flow. Keep the compatible backend/clients
available for rollback, then run the staging gates and hosted log checks before production.

The weekly live Ragas workflow is an operator eval in `development` mode, preserving its
independent default OpenAI judge and judge embeddings. It now requires the OpenRouter repository
secret for app retrieval embeddings and synthetic answers through the current primary; trusted
document ownership and retrieval reservations are enforced by the adapter. The workflow wiring
is checked locally; it is unproven until the next scheduled run.
