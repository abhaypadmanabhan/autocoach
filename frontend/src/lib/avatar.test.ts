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
  const uploads: { path: string; file: File; contentType: string }[] = [];
  let requests = 0;
  const source = readFileSync(new URL("../hooks/useAvatar.ts", import.meta.url), "utf8");
  const executable = stripTypeScriptTypes(source)
    .replace(/^import .*;$/gm, "")
    .replaceAll("export ", "");
  const context = vm.createContext({
    useState: (initial: unknown) => [initial, (value: unknown) => updates.push(value)],
    useCallback: (callback: unknown) => callback,
    useEffect: (effect: () => void | (() => void)) => effects.push(effect),
    createBrowserClient: () => ({ storage: { from: () => ({
      getPublicUrl: () => ({ data: { publicUrl: "https://avatar.autocoach.test/avatar.png" } }),
      upload: async (path: string, file: File, { contentType }: { contentType: string }) => {
        uploads.push({ path, file, contentType });
        return { error: null };
      },
      list: async () => { requests++; return { data: files, error: null }; },
    }) } }),
    userId,
  });
  const hook = vm.runInContext(`${executable}\nuseAvatar(userId)`, context) as {
    refreshAvatar: () => Promise<void>;
    uploadAvatar: (file: File) => Promise<string>;
  };
  return { hook, effects, updates, uploads, requests: () => requests };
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

test("a PNG, JPEG or WebP avatar is stored with its own content type", async () => {
  for (const type of ["image/png", "image/jpeg", "image/webp"]) {
    const { hook, uploads } = mountAvatar("fixture-user");
    const file = new File([new Uint8Array(2 * 1024 * 1024)], "me", { type });
    await hook.uploadAvatar(file);
    assert.deepEqual(uploads.map(({ path, contentType }) => [path, contentType]), [["fixture-user/avatar.png", type]]);
    assert.equal(uploads[0].file, file);
  }
});

test("any other type, or a picture over 2 MB, is refused with a sentence and never stored", async () => {
  for (const [type, size, sentence] of [
    ["image/svg+xml", 1, /Use a PNG, JPEG or WebP\.$/],
    ["image/gif", 1, /Use a PNG, JPEG or WebP\.$/],
    ["", 1, /Use a PNG, JPEG or WebP\.$/],
    ["image/png", 2 * 1024 * 1024 + 1, /over the 2 MB limit\.$/],
  ] as const) {
    const { hook, uploads } = mountAvatar("fixture-user");
    await assert.rejects(hook.uploadAvatar(new File([new Uint8Array(size)], "me", { type })), { message: sentence });
    assert.deepEqual(uploads, []);
  }
});

test("the avatar picker offers exactly the types the check accepts", () => {
  const page = readFileSync(new URL("../app/settings/page.tsx", import.meta.url), "utf8");
  assert.match(page, /accept=\{AVATAR_TYPES\.join\(","\)\}/);
  assert.doesNotMatch(page, /image\/\*/);
});

// Next's image optimiser answers 400 for hosts that next.config.ts does not list, so the picture never shows.
test("the avatar picture loads straight from storage", () => {
  const source = readFileSync(new URL("../app/settings/page.tsx", import.meta.url), "utf8");
  const images = source.match(/<Image\b[\s\S]*?\/>/g) ?? [];
  assert.equal(images.length, 1);
  assert.match(images[0], /^\s+unoptimized$/m);
});
