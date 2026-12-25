# Upload follow-ups (#104)

Request: https://github.com/abhaypadmanabhan/autocoach/issues/104

The shipping upload sheet owns Files selection and upload state. Library rows already navigate
through DocumentRoute to DocumentDetailView, where quiz entry lives. ProgressHairline already
has a Reduce Motion branch, but the verifier does not require that branch to run.

Acceptance checks, in checkpoint order:
1. Backend unittest runs storage3's parser and local download against keys from the real web
   slug function using the same literal vectors as iOS and web. Names cover slash, backslash,
   query, fragment, percent, traversal and Unicode. Only PDF/PPTX pass. A slug mutation must fail.
2. A ready Library row says Start a quiz and opens that document's existing detail/quiz entry.
   Check the shipping tab shell with the intercepted upload fixture in an iOS UI test.
3. Restore the framed From files picker and the concept-extraction explanation named in #102.
   UI assertions and before/after Simulator captures check the regression.
4. The UI verifier always runs a Reduce Motion pixel test after setting the preference and
   shutting down/booting an owned device. Assert full-width muted colour; a track-only mutation
   must fail. Update invalidPath copy and Cancel upload wording from the same review.

Proof: owned iPhone Simulator, base 6d551ec94030ddc855e6f51eed1b299d4b566ba9 and head
captures, focused red/green tests, factory gate and secscan. Derived data is isolated under
~/.factory/tmp/autocoach104-dd.

Out of scope: new screens, quiz generation changes, real accounts/buckets/backend writes,
release/signing configuration and all protected paths.

Assumptions: Start a quiz opens the existing document entry so the user keeps concept and
session choices. The prior From files component and exact explanation are restored as requested.
