# Files upload (#64)

The existing `UploadSheet` and `DocumentUploadController` already implement Files →
Storage → register → poll. Keep that structure, the shared `APIClient`, Supabase's
live session and AutoCoach's cream/emerald design tokens.

Acceptance and proof:
- PDF and PPTX upload bytes to `documents/{user_id}/{uuid}/{filename}` and register
  that exact object path. URLProtocol tests inspect the requests and MIME types.
- Ready and failed processing responses terminate polling. A two-minute processing
  deadline ends the spinner with a message that the document remains in Library.
- Unsupported types and files over 20 MB never reach the network; server errors
  map to designed messages. Network tests cover validation, rejection and retries.
- Cancelling/resetting/replacing a run cannot publish stale state or register a
  cancelled transfer. A regression test resets during an actual stubbed upload.
- Simulator proof opens the shipping Files importer and exercises the shipping
  controller and sheet through uploading, processing, ready and error with fixtures.

Verify with `scripts/verify ios-upload`; it owns a temporary Simulator and shuts
it down. The feature map is `docs/FEATURES.md`.

Out of scope: camera scanning, backend/frontend changes, signing configuration,
real accounts, real Storage/backend requests, paid calls, publishing.

Assumptions: processing may continue after the client times out; retries after a
registered document must check that same document rather than upload a duplicate.

## Simulator proof

`scripts/verify ios-upload-ui` runs two XCUITests against the shipping sheet and
controller. `-uploadHarness` is DEBUG-only and bypasses normal authentication and
configuration. Its synthetic SDK session lives only in memory; all three HTTP
clients exclusively use a URLProtocol fixture at `https://upload-fixture.invalid`.
There is no sign-in, stored session or external request. The fixture preserves
the real Storage POST, register POST and status GET sequence with delayed replies.

The first UI test opens the real Files importer, cancels it and starts a sample
PDF from the fixture action. It checks uploading → processing → ready. The second
checks processing failure and the return to picking after Try again. The sample
file is not passed through a document provider; a real provider file and a real
Supabase upload remain unverified.

To keep device stills as well as the test attachments:

```sh
IOS_UPLOAD_PROOF_DIR="$HOME/Downloads/Factory Proofs/autocoach/autocoach-64-ios-upload" \
  scripts/verify ios-upload-ui
```

The runner captures each asserted state with `xcrun simctl io <device> screenshot`.
`IOS_UPLOAD_SIMULATOR=<owned-device-udid>` selects an existing scratch device;
the runner shuts that device down on exit. Live byte-progress accuracy is not
established by URLProtocol replies; the fixture displays 0% until its upload
response succeeds. The app's delegate still uses actual sent-byte callbacks.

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
