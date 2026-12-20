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
  const failure = next.slice(next.indexOf("} catch"));
  assert.match(failure, /await refetchSession\(\)/);
  assert.match(failure, /status === "completed"/);
  assert.match(failure, /router\.push\(`\/results\?session_id=/);
  assert.match(failure, /setNextError\(/);
  assert.match(page, /shouldShowSessionLoadError\(\{ showFeedback, session, sessionError, question, questionError \}\)/);
});

test("next disables its button and ignores Enter repeats while loading", () => {
  assert.match(page, /if \(!sessionId \|\| loadingNext\) return/);
  assert.match(page, /disabled=\{loadingNext\}/);
  assert.match(page, /loadingNext \? "Loading"/);
  assert.match(page, /if \(!loadingNext && !e\.repeat\) handleNext\(\)/);
});

// Execute the actual handler with controlled SWR responses. No React or network
// dependency: these checks exercise awaits and state changes, not source order.
function nextHarness(cached = false) {
  const start = page.indexOf('const handleNext = useCallback(async () => {');
  const end = page.indexOf('\n  }, [', start);
  assert.ok(start >= 0 && end > start);
  const body = page.slice(start + 'const handleNext = useCallback(async () => {'.length, end);
  const state = { feedback: true, answer: 'A', result: { is_correct: true } as object | null, error: null as string | null, loading: false };
  let release!: () => void;
  let entered!: () => void;
  const refreshing = new Promise<void>((resolve) => { entered = resolve; });
  const refresh = new Promise<void>((resolve) => { release = resolve; });
  const question = { question_id: 'q1' };
  let currentQuestion = question;
  let feedbackQuestion: typeof question | null = question;
  let duringFetch = question;
  // Evaluate the page's display selection when SWR publishes its cache update,
  // before the handler's await resumes (a separate React render is possible).
  const displayExpression = page.match(/const question = ([^;]+);/)?.[1] ?? 'currentQuestion';
  const display = new Function('showFeedback', 'feedbackQuestion', 'currentQuestion', `return ${displayExpression};`);
  const bindings = {
    sessionId: 's1', loadingNext: false, isComplete: false, question,
    pollUntilReady: async () => ({ status: 'ready' }),
    refetchQuestion: async () => {
      currentQuestion = cached ? question : { question_id: 'q2' };
      duringFetch = display(state.feedback, feedbackQuestion, currentQuestion);
      return currentQuestion;
    },
    refetchSession: async () => { entered(); await refresh; return { status: 'active' }; },
    router: { push: () => assert.fail('active quiz must not redirect') },
    setNextError: (v: string | null) => { state.error = v; },
    setLoadingNext: (v: boolean) => { state.loading = v; },
    setShowFeedback: (v: boolean) => { state.feedback = v; },
    setAnswer: (v: string) => { state.answer = v; },
    setLastResult: (v: object | null) => { state.result = v; },
    setFeedbackQuestion: (v: typeof question | null) => { feedbackQuestion = v; },
    setInputMethod: () => {}, setIsComplete: () => {},
  };
  const run = new Function(...Object.keys(bindings), `return (async () => {${body}})();`);
  return { state, duringFetch: () => duringFetch, refreshing, release: () => release(), run: () => run(...Object.values(bindings)) as Promise<void> };
}

test('a fresh question clears feedback and answer before a slow session refresh finishes', async () => {
  const h = nextHarness();
  const pending = h.run();
  await h.refreshing;
  try {
    assert.equal(h.duringFetch().question_id, 'q1', 'SWR publishing q2 must keep q1 beside its feedback until the handler commits');
    assert.equal(h.state.feedback, false);
    assert.equal(h.state.answer, '');
    assert.equal(h.state.result, null);
  } finally { h.release(); await pending; }
});

test('SWR returning the cached question after /current fails keeps feedback and reports an inline error', async () => {
  const h = nextHarness(true);
  const pending = h.run();
  await h.refreshing;
  h.release();
  await pending;
  assert.equal(h.state.feedback, true);
  assert.equal(h.state.answer, 'A');
  assert.deepEqual(h.state.result, { is_correct: true });
  assert.ok(h.state.error, 'cached question must be treated as a failed transition');
  assert.equal(h.state.loading, false);
});
