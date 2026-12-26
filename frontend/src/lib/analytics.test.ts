import { test } from "node:test";
import assert from "node:assert/strict";
import posthog from "posthog-js";

import { analytics } from "./analytics";

// Without these, PostHog's automatic click events carry the text a student clicked on.
test("automatic click events are set up without on-screen text or attributes", () => {
  const started: Record<string, unknown>[] = [];
  posthog.init = ((_key: string, options: Record<string, unknown>) => { started.push(options); }) as typeof posthog.init;
  process.env.NEXT_PUBLIC_POSTHOG_KEY = "fixture";
  Object.assign(globalThis, { window: {} });
  try {
    analytics.init();
  } finally {
    Reflect.deleteProperty(globalThis, "window");
    delete process.env.NEXT_PUBLIC_POSTHOG_KEY;
  }
  assert.equal(started.length, 1);
  assert.equal(started[0].mask_all_text, true);
  assert.equal(started[0].mask_all_element_attributes, true);
  assert.equal(started[0].disable_session_recording, true);
});
