import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import type * as OnboardingSubmit from "./onboardingSubmit";

async function loadSubmit() {
  return (await import(new URL("./onboardingSubmit.ts", import.meta.url).href)) as typeof OnboardingSubmit;
}

test("a rejected save shows the save error without analytics or navigation", async (t) => {
  const { submitOnboarding, ONBOARDING_SAVE_ERROR } = await loadSubmit();
  const logged = t.mock.method(console, "error", () => {});
  const errors: (string | null)[] = [];
  const failure = new Error("Save failed");
  await submitOnboarding({
    save: async () => { throw failure; },
    setError: (message) => errors.push(message),
    afterSave: () => assert.fail("analytics must not run"),
    navigate: () => assert.fail("must stay on onboarding"),
  });
  assert.equal(ONBOARDING_SAVE_ERROR, "We couldn't save your answers. Try again.");
  assert.deepEqual(errors, [null, ONBOARDING_SAVE_ERROR]);
  assert.equal(logged.mock.calls.length, 1);
  assert.equal(logged.mock.calls[0].arguments[1], failure);
});

test("retry clears the error before saving and navigates once after success", async (t) => {
  const { submitOnboarding, ONBOARDING_SAVE_ERROR } = await loadSubmit();
  t.mock.method(console, "error", () => {});
  const calls: unknown[] = [];
  let attempt = 0;
  const deps = {
    save: async () => {
      calls.push("save");
      if (++attempt === 1) throw new Error("Temporary failure");
    },
    setError: (message: string | null) => { calls.push(message); },
    afterSave: async () => { await Promise.resolve(); calls.push("analytics"); },
    navigate: () => { calls.push("navigate"); },
  };
  await submitOnboarding(deps);
  await submitOnboarding(deps);
  assert.deepEqual(calls, [null, "save", ONBOARDING_SAVE_ERROR, null, "save", "analytics", "navigate"]);
});

test("analytics failures leave the save error clear and still navigate", async (t) => {
  const { submitOnboarding } = await loadSubmit();
  const logged = t.mock.method(console, "error", () => {});
  for (const afterSave of [
    () => { throw new Error("Identify failed"); },
    async () => { throw new Error("Get user failed"); },
  ]) {
    const calls: unknown[] = [];
    await submitOnboarding({
      save: async () => { calls.push("save"); },
      setError: (message) => { calls.push(message); },
      afterSave,
      navigate: () => { calls.push("navigate"); },
    });
    assert.deepEqual(calls, [null, "save", "navigate"]);
  }
  assert.equal(logged.mock.calls.length, 2);
});

test("onboarding page uses the submit helper and renders its error as an alert", async () => {
  const page = await readFile(new URL("../app/onboarding/page.tsx", import.meta.url), "utf8");
  assert.match(page, /import\s*\{\s*submitOnboarding\s*\}\s*from\s*["']@\/lib\/onboardingSubmit["']/);
  assert.match(page, /await submitOnboarding\(\{/);
  assert.match(page, /setError:\s*setSaveError/);
  assert.match(page, /step === 3 && saveError &&\s*\(\s*<p\s+role="alert"[^>]*>\s*\{saveError\}/);
});
