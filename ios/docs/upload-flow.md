# Files upload

## Stage 2: backend-authorised uploads

The app checks device consent, asks POST /documents/upload-url for an upload grant,
sends one PUT to the returned signed_url with the returned headers, and registers
with upload_id and the backend's file_path. Only the backend chooses storage names.
Registration and Library keep the original filename. The app has no direct bucket
write path and never retries a registration after an uncertain response.

Progress and cancellation remain on the signed PUT. The first-upload consent view
links to the local privacy page; consent_required returns to it. Typed plan, storage,
rate and spend refusals show safe messages, without document-deletion advice.

Proof: scripts/verify ios-upload checks request order, headers, identity, failures,
cancellation and shared API examples. scripts/verify ios-upload-ui checks the real
sheet, Library refresh, consent and all stage 2 settings/auth/results screens with
intercepted requests. The simulator uses an in-memory keyed credential store.

The earlier implementation and proof rounds below are historical.

## Storage keys and Library refresh (#101)

Reuse the existing upload pipeline and Library revision. Keep the original
filename for registration and display; only the Storage object component changes.

Acceptance and checks:
1. iOS and web decompose accents, remove combining accents, replace runs outside
   the ASCII Storage component allowlist with `-`, trim edge dots/spaces/hyphens,
   and use `document` for an empty stem. Preserve the extension and each upload's
   UUID. Both request-level tests use the same filename/slug pairs, including
   accents, smart apostrophes, en dashes, reserved punctuation and empty stems.
   Check: `scripts/verify ios-upload` and the frontend upload-hook unit tests.
2. Closing the sheet refreshes Library even before ready. UI tests use the
   shipping tab shell and local fixture: one uploads the accented filename into
   Library; another closes a second file after a processing timeout and checks
   its original name in Library.
   Each row has a stable document identifier. Tests wait for that row and compare
   its complete label after canonical Unicode composition; an absent Close button
   is not a ready signal because uploading uses Cancel.
3. The verify runner deletes only devices it creates, including on failure.
   Check: lifecycle tests, two UI runs with unchanged device inventories, and a
   supplied owned Simulator that remains present after verification.

Out of scope: shared services, accounts, signing/configuration, publishing and
other app screens. The DEBUG fixture intercepts every request and never uses a
stored login. Assumption: a timed-out registered document may still process.

The existing `UploadSheet` and `DocumentUploadController` already implement Files →
Storage → register → poll. Keep that structure, the shared `APIClient`, Supabase's
live session and AutoCoach's cream/emerald design tokens.

Acceptance and proof:
- PDF and PPTX upload bytes to `documents/{user_id}/{uuid}/{safe-filename}` and
  register that exact object path with the original filename. URLProtocol tests
  inspect the requests and MIME types.
- Ready and failed processing responses terminate polling. A two-minute processing
  deadline ends the spinner with a message that the document remains in Library.
- Unsupported types and files over 20 MB never reach the network; server errors
  map to designed messages. Network tests cover validation, rejection and retries.
- Cancelling/resetting/replacing a run cannot publish stale state or register a
  cancelled transfer. A regression test resets during an actual stubbed upload.
- Simulator proof opens the shipping Files importer and exercises the shipping
  controller and sheet through uploading, processing, ready and error with fixtures.

Verify with `scripts/verify ios-upload`; it owns a temporary Simulator and shuts
it down and deletes it on exit. A supplied `IOS_UPLOAD_SIMULATOR` is shut down
but never deleted. The feature map is `docs/FEATURES.md`.

Out of scope: camera scanning, backend changes, signing configuration,
real accounts, real Storage/backend requests, paid calls, publishing.

Assumptions: processing may continue after the client times out; retries after a
registered document must check that same document rather than upload a duplicate.

## Design correction round (#102)

- A failed upload offers **Choose another file**, which returns to picking. Only
  a processing timeout offers **Check status**, which polls the registered document.
  Proof: the processing-failure and timeout UI tests assert these actions.
- Uploading uses the existing indeterminate bar without a percentage. The byte
  callbacks remain available in the controller; this sheet makes no byte-progress
  claim. Proof: the UI test reads the bar's accessibility value as `In progress`.
- During uploading the header reads **Cancel** and resets to picking, cancelling
  the current task. Registration uses **Close**, because the server may already
  have accepted it. Proof: UI tests check both phases, and the network regression
  asserts no registration after an upload is cancelled.

Out of scope for this round: the three P2 follow-ups tracked separately in #101,
other screens, backend/frontend changes, signing, real accounts and live services.

## Simulator proof

`scripts/verify ios-upload-ui` runs XCUITests against the shipping sheet and
controller. `-uploadHarness` is DEBUG-only and bypasses normal authentication and
configuration. Its synthetic SDK session lives only in memory; all three HTTP
clients exclusively use a URLProtocol fixture at `https://upload-fixture.invalid`.
There is no sign-in, stored session or external request. The fixture preserves
the upload-url POST, signed PUT, register POST and status GET sequence with delayed replies.

The first UI test opens the real Files importer, cancels it and starts a sample
PDF from the fixture action. It checks uploading → processing → ready. The others
check processing failure and Choose another file, indeterminate progress, Cancel
returning to picking, and a stalled status request reaching timeout and Check status.
The sample file is not passed through a document provider; a real provider file and a real
Supabase upload remain unverified.

To keep device stills as well as the test attachments:

```sh
IOS_UPLOAD_PROOF_DIR="$HOME/Downloads/Factory Proofs/autocoach/autocoach-64-ios-upload/r2" \
  scripts/verify ios-upload-ui
```

The runner captures each asserted state with `xcrun simctl io <device> screenshot`.
`IOS_UPLOAD_SIMULATOR=<owned-device-udid>` selects an existing scratch device;
the runner shuts that device down on exit. Create a private device for this round
and delete it after both verification commands with `xcrun simctl delete <udid>`.
The timeout fixture shortens the processing deadline to ten seconds and stalls
the status GET; all other controller timing stays at its shipping default.
The upload bar is indeterminate in the fixture and shipping sheet alike.

## Design correction round 3 (#102)

Request: Lead's approved option A, in `autocoach64r3.brief.md` (2026-12-07).
Reuse the existing header, shared progress primitive, failure enum and DEBUG fixture.

Acceptance criteria and proof:
1. **Cancel** appears only during uploading; **Close** appears during registration.
   `testRegisteringOffersCloseInsteadOfCancel` holds the real register request and
   checks the header. `testCancelUploadReturnsToPicker` and the existing unit
   cancellation regression still check that cancelling an upload prevents register.
2. Reduce Motion renders a full-width muted indeterminate bar, with accessible
   value **In progress**. `testUploadingBarRespectsMotionSetting` compares
   rendered pixels across the bar. Default motion retains
   the sweeping segment and the existing accessible-value test.
3. No failure message promises **Try again** beside **Choose another file**.
   `testEveryFailureMessageMatchesItsRecoveryAction` covers every failure case.
   `testChangedFailureMessagesOfferFileSelection` reaches all six changed messages
   through intercepted Storage/register responses, checks the copy, then selects
   another file. Interrupted upload proof backgrounds only the private Simulator app.
4. Error/timeout uses the header's **Close** only; the processing-failure UI test
   rejects a duplicate in-body Close.

Assumptions: registration may have succeeded before a connection error; copy must
not claim that an interrupted request proves no document was registered. File
selection remains the existing recovery action. A timeout still checks the same
registered document. The shared bar's determinate path remains unchanged.

Out of scope: #101 follow-ups, other screens, signing/configuration, live services,
accounts, paid calls and publishing. Reduce Motion is enabled only on the private
Simulator; no Mac setting is changed. Write the preference, then shut down and
boot that device before launching the UI runner:

```sh
xcrun simctl spawn <udid> defaults write com.apple.Accessibility ReduceMotionEnabled -bool YES
xcrun simctl shutdown <udid>
xcrun simctl boot <udid>
```

The test reads the Simulator's actual UIKit setting and asserts rendered bar pixels.
A preference write/read without the restart did not activate the reduced-motion
branch. New fixture outcomes are `slow-register`, `register-invalid-path`,
`register-mismatch`, `register-missing-file`, `register-rejected`, `interrupted`,
and `storage-failed`.

Regression command before committing, with HEAD at `495213e`:

```sh
PROVE_RED_PATTERN='Tests\.swift$|(^|/)UploadHarness\.swift$' \
IOS_UPLOAD_SIMULATOR=<owned-device-udid> ~/agent-kit/bin/prove-red \
  scripts/verify ios-upload-ui \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testRegisteringOffersCloseInsteadOfCancel \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testUploadingBarRespectsMotionSetting \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testChangedFailureMessagesOfferFileSelection \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testProcessingFailureChoosesAnotherFile
```

The pattern overlays the new fixture as test scaffolding; the old sheet,
controller and progress primitive remain untouched. The failure-copy unit test
also runs red on that old controller. Full proof runs both verify targets and
saves state stills under the proof folder's `r3/` directory.

## Regression proof for the design correction

Run before committing, while HEAD is `2f02a45`:

```sh
IOS_UPLOAD_SIMULATOR=<owned-device-udid> ~/agent-kit/bin/prove-red \
  scripts/verify ios-upload-ui \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testProcessingFailureChoosesAnotherFile \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testUploadingProgressIsIndeterminate \
  -only-testing:AutoCoachUploadUITests/UploadFlowUITests/testCancelUploadReturnsToPicker
```

These tests use the previous fixture API, so all three reach assertions on the
old sheet. The old code lacks Choose another file and Cancel and reports
`0 percent` instead of `In progress`.

## Regression proof on the base

The default prove-red command cannot see a runner that did not exist on the base.
Copy only the new cancellation test and test-project scaffolding onto the base:

```sh
PROVE_RED_PATTERN='(^|/)(project\.yml|verify|CancellationRegressionTests\.swift|UploadFlowUITests\.swift)$' \
  ~/agent-kit/bin/prove-red bash -c \
  'touch ios/Config.xcconfig; xcodegen generate --spec ios/project.yml && scripts/verify ios-upload'
```

The regression uses the original initializer and resets before the upload task
starts. It needs no file access or network; old code publishes a type failure
after the reset, while the fixed controller stays in picking with no failure.
