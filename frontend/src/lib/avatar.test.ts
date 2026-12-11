import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";

// The test runner supports type stripping; the app still uses Node 20 type definitions.
const { stripTypeScriptTypes } = createRequire(import.meta.url)("node:module") as {
  stripTypeScriptTypes: (source: string) => string;
};

function mountAvatar(userId: string | null, files = [{ name: "avatar.png" }]) {
  const effects: (() => void | (() => void))[] = [];
  const updates: unknown[] = [];
  let requests = 0;
  const source = readFileSync(new URL("../hooks/useAvatar.ts", import.meta.url), "utf8");
  const executable = stripTypeScriptTypes(source)
    .replace(/^import .*;$/gm, "")
    .replace("export function useAvatar", "function useAvatar");
  const context = vm.createContext({
    useState: (initial: unknown) => [initial, (value: unknown) => updates.push(value)],
    useCallback: (callback: unknown) => callback,
    useEffect: (effect: () => void | (() => void)) => effects.push(effect),
    createBrowserClient: () => ({ storage: { from: () => ({
      getPublicUrl: () => ({ data: { publicUrl: "https://avatar.autocoach.test/avatar.png" } }),
      list: async () => { requests++; return { data: files, error: null }; },
    }) } }),
    userId,
  });
  const hook = vm.runInContext(`${executable}\nuseAvatar(userId)`, context) as {
    refreshAvatar: () => Promise<void>;
  };
  return { hook, effects, updates, requests: () => requests };
}

test("avatar effect does not synchronously update state for an anonymous user", async () => {
  const mounted = mountAvatar(null);
  mounted.effects[0]();
  assert.deepEqual(mounted.updates, []);
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.deepEqual(mounted.updates, [null]);
  assert.equal(mounted.requests(), 0);
});

test("avatar effect loads an existing avatar and refresh still updates state", async () => {
  const mounted = mountAvatar("fixture-user");
  mounted.effects[0]();
  assert.deepEqual(mounted.updates, []);
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.match(String(mounted.updates[0]), /^https:\/\/avatar.autocoach.test\/avatar.png\?t=\d+$/);
  await mounted.hook.refreshAvatar();
  assert.equal(mounted.updates.length, 2);
});

test("avatar effect resolves a missing file to null", async () => {
  const mounted = mountAvatar("fixture-user", []);
  mounted.effects[0]();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.deepEqual(mounted.updates, [null]);
});

test("avatar effect ignores a result after cleanup", async () => {
  const mounted = mountAvatar("fixture-user");
  const cleanup = mounted.effects[0]();
  assert.equal(typeof cleanup, "function");
  if (cleanup) cleanup();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.deepEqual(mounted.updates, []);
});
