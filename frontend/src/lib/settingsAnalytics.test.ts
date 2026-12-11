import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";

const { stripTypeScriptTypes } = createRequire(import.meta.url)("node:module") as {
  stripTypeScriptTypes: (source: string) => string;
};

// Exercise the page's hooks and handler without JSX, auth or analytics clients.
// D&Q additionally verifies React hydration and the rendered checkbox in a fixture.
function mountConsent(initialOptedOut: boolean) {
  const source = readFileSync(new URL("../app/settings/page.tsx", import.meta.url), "utf8");
  const preamble = source.slice(source.indexOf("export default function SettingsPage"), source.indexOf("  return (\n"));
  const executable = stripTypeScriptTypes(
    `${preamble.replace("export default ", "")}\nreturn { analyticsEnabled, onAnalyticsToggle };\n}`,
  );
  let phase: "server" | "hydration" | "client" = "server";
  let optedOut = initialOptedOut;
  let states: unknown[] = [];
  let cursor = 0;
  let subscriptions = 0;
  const calls: string[] = [];
  const context = vm.createContext({
    noopSubscribe: () => () => {},
    useRouter: () => ({}),
    useToast: () => ({}),
    useRef: () => ({}),
    useAvatar: () => ({}),
    useEffect: () => {},
    useState: (initial: unknown) => {
      const index = cursor++;
      if (!(index in states)) states[index] = typeof initial === "function" ? initial() : initial;
      return [states[index], (value: unknown) => { states[index] = value; }];
    },
    useSyncExternalStore: (subscribe: () => () => void, snapshot: () => boolean, serverSnapshot: () => boolean) => {
      subscriptions++;
      assert.equal(typeof subscribe(), "function");
      return phase === "client" ? snapshot() : serverSnapshot();
    },
    analytics: {
      hasOptedOut: () => phase === "server" ? false : optedOut,
      optIn: () => { calls.push("in"); optedOut = false; },
      optOut: () => { calls.push("out"); optedOut = true; },
    },
  });
  function render(nextPhase: typeof phase) {
    if (nextPhase === "hydration") states = []; // A new client mount, independent of SSR.
    phase = nextPhase;
    cursor = 0;
    return vm.runInContext(`${executable}\nSettingsPage()`, context) as {
      analyticsEnabled: boolean;
      onAnalyticsToggle: (enabled: boolean) => void;
    };
  }
  return { render, calls, subscriptions: () => subscriptions };
}

test("opted-out consent matches SSR during hydration, then reads the client preference", () => {
  const page = mountConsent(true);
  assert.equal(page.render("server").analyticsEnabled, true);
  assert.equal(page.render("hydration").analyticsEnabled, true);
  assert.equal(page.render("client").analyticsEnabled, false);
  assert.equal(page.subscriptions(), 3);
  assert.deepEqual(page.calls, []);
});

test("enabled consent stays enabled and both toggle directions update the control", () => {
  const page = mountConsent(false);
  assert.equal(page.render("server").analyticsEnabled, true);
  assert.equal(page.render("hydration").analyticsEnabled, true);
  let control = page.render("client");
  assert.equal(control.analyticsEnabled, true);
  control.onAnalyticsToggle(false);
  control = page.render("client");
  assert.equal(control.analyticsEnabled, false);
  control.onAnalyticsToggle(true);
  assert.equal(page.render("client").analyticsEnabled, true);
  assert.deepEqual(page.calls, ["out", "in"]);
});
