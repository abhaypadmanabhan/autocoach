# Stage 2 iPhone contract

Scope: backend-authorised uploads, consent, typed refusals, hidden ungraded answers,
account export/deletion, adult confirmation and accurate local legal pages. Existing
design components and the intercepted URLProtocol harness remain the foundation.

1. Contract and upload slice: decode all shared examples; request upload-url, perform
   exactly one signed PUT, register with upload_id, and preserve cancellation. Prove
   with AutoCoachTests including failed/cancelled PUT and consent-required recovery.
2. Account and sign-up slice: share a raw export download, require typed DELETE,
   clear the session only after accepted deletion, and require age metadata before
   email sign-up or the first Apple use. Prove intercepted request bodies and auth state.
3. UI and legal slice: consent, unfinished Results, native account actions and legal
   links. Prove through AutoCoachUploadUITests on an owned Simulator with attachments.

Gates: scripts/verify ios-upload; scripts/verify ios-upload-ui;
python3 scripts/test_debug_identity.py. Tests must be red on the original code.

Out of scope: hosted calls, backend/web changes, stage 3 plan screens, scanner,
Google sign-in, direct profile reads, unrelated screen restyling.

Assumptions: the shared examples define the wire contract; all proof is local.
The orchestrator owns staging, repository scan/review and release gates.

## Review fixes

Agreement belongs to the signed-in account on this phone. Missing identity and a legacy
phone-wide agreement both require consent. Closing an account removes that account's local
agreement, Today snapshot, streak, credit ledger, XP balance and scheduled study reminders.
Ordinary sign-out keeps local study data.

Account deletion has a 30-second deadline. A refusal keeps the sign-in; a lost answer or
502/504 says the outcome is unknown. A 401 clears the local sign-in and shows the same
unknown-outcome sentence on Welcome. Logout sets UI state before waiting for the server.

Registration retries only a per-minute refusal, three tries with the same grant and
exponential waits. A lost answer or server failure sends the student to Library, because a
document may already exist. Exports use a fixed temporary folder cleared on controller
creation and share dismissal. Example payloads are excluded from the Release app.
