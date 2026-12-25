# Staging checks

Staging is a separate Supabase project (Auth, Storage and Postgres), a backend following `dev`,
and a separate Qdrant collection. Web previews and laptops use these test resources. Production
identifiers live in `backend/production_hosts.txt`; both checks use that list.

**Staging addresses: PLACEHOLDER — orchestrator fills in backend, Supabase and web addresses.**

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
`--delete-user` removes its account on success or failure. If email confirmation is enabled, an
admin key lets the smoke replace its newly created unconfirmed account with a confirmed account.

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
