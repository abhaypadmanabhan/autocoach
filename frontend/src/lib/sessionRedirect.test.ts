import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import type * as SessionRedirect from "./sessionRedirect";

const page = readFileSync(new URL("../app/session/page.tsx", import.meta.url), "utf8");

test("completed-session redirect uses the visit guard, initially unassigned", () => {
  assert.match(page, /answeredThisVisitRef\s*=\s*useRef<string \| null>\(null\)/);
  assert.match(
    page,
    /if\s*\(\s*shouldRedirectCompletedSession\(session\?\.status,\s*answeredThisVisitRef\.current,\s*sessionId\)\s*&&\s*sessionId\s*\)\s*\{\s*router\.replace\(/,
  );
});

test("submit sets the visit guard before awaiting revalidation and clears it on failure", () => {
  const submit = page.slice(page.indexOf("const handleSubmit ="), page.indexOf("const handleNext ="));
  const guard = submit.indexOf("answeredThisVisitRef.current = sessionId");
  const request = submit.indexOf("await submitAnswer(");
  assert.ok(guard >= 0 && request > guard, "guard must be set before submitAnswer can revalidate the completed session");
  assert.match(submit, /catch\s*\{\s*answeredThisVisitRef\.current\s*=\s*null/);
});

// Use a URL import for Node's type stripping, matching the other pure lib tests.
async function loadPolicy() {
  return (await import(new URL("./sessionRedirect.ts", import.meta.url).href)) as typeof SessionRedirect;
}

test("completion after an answer this visit keeps the feedback on screen", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("completed", "session-a", "session-a"), false);
});

test("opening or reloading a completed session redirects to Results", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("completed", null, "session-a"), true);
});

test("active sessions never redirect, before or after an answer", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("active", null, "session-a"), false);
  assert.equal(shouldRedirectCompletedSession("active", "session-a", "session-a"), false);
});

test("a session that has not loaded never redirects", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession(undefined, null, "session-a"), false);
  assert.equal(shouldRedirectCompletedSession(undefined, "session-a", "session-a"), false);
});

test("an answer in session A does not suppress completed-session B redirect", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("completed", "session-a", "session-b"), true);
  assert.equal(shouldRedirectCompletedSession("completed", "session-a", "session-a"), false);
});

test("next keeps feedback until a question loads and checks completion on failure", () => {
  const next = page.slice(page.indexOf("const handleNext ="), page.indexOf("// Keyboard shortcuts"));
  const poll = next.indexOf("await pollUntilReady(");
  const fetch = next.indexOf("await refetchQuestion()");
  const reset = next.indexOf("setShowFeedback(false)");
  assert.ok(poll >= 0 && fetch > poll && reset > fetch, "feedback must survive polling and question-fetch failures");
  const failure = next.slice(next.indexOf("catch (err)"));
  assert.match(failure, /await refetchSession\(\)/);
  assert.match(failure, /status === "completed"/);
  assert.match(failure, /router\.push\(`\/results\?session_id=/);
  assert.match(failure, /setNextError\(/);
  assert.match(page, /!showFeedback && \(sessionError \|\| questionError\)/);
});

test("next disables its button and ignores Enter repeats while loading", () => {
  assert.match(page, /if \(!sessionId \|\| loadingNext\) return/);
  assert.match(page, /disabled=\{loadingNext\}/);
  assert.match(page, /loadingNext \? "Loading"/);
  assert.match(page, /if \(!loadingNext && !e\.repeat\) handleNext\(\)/);
});
