import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import type * as SessionRedirect from "./sessionRedirect";

const page = readFileSync(new URL("../app/session/page.tsx", import.meta.url), "utf8");

test("completed-session redirect uses the visit guard, initially false", () => {
  assert.match(page, /answeredThisVisitRef\s*=\s*useRef\(false\)/);
  assert.match(
    page,
    /if\s*\(\s*shouldRedirectCompletedSession\(session\?\.status,\s*answeredThisVisitRef\.current\)\s*&&\s*sessionId\s*\)\s*\{\s*router\.replace\(/,
  );
});

test("submit sets the visit guard before awaiting revalidation and clears it on failure", () => {
  const submit = page.slice(page.indexOf("const handleSubmit ="), page.indexOf("const handleNext ="));
  const guard = submit.indexOf("answeredThisVisitRef.current = true");
  const request = submit.indexOf("await submitAnswer(");
  assert.ok(guard >= 0 && request > guard, "guard must be set before submitAnswer can revalidate the completed session");
  assert.match(submit, /catch\s*\{\s*answeredThisVisitRef\.current\s*=\s*false/);
});

// Use a URL import for Node's type stripping, matching the other pure lib tests.
async function loadPolicy() {
  return (await import(new URL("./sessionRedirect.ts", import.meta.url).href)) as typeof SessionRedirect;
}

test("completion after an answer this visit keeps the feedback on screen", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("completed", true), false);
});

test("opening or reloading a completed session redirects to Results", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("completed", false), true);
});

test("active sessions never redirect, before or after an answer", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession("active", false), false);
  assert.equal(shouldRedirectCompletedSession("active", true), false);
});

test("a session that has not loaded never redirects", async () => {
  const { shouldRedirectCompletedSession } = await loadPolicy();
  assert.equal(shouldRedirectCompletedSession(undefined, false), false);
  assert.equal(shouldRedirectCompletedSession(undefined, true), false);
});
