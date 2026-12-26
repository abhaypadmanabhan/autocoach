import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import AccountDeletedPage from "../app/account-deleted/page";
import { apiExample } from "./apiExamples";
import type * as Account from "./account";
import { ApiError } from "./types";
import type * as Api from "./api";

process.env.NEXT_PUBLIC_SUPABASE_URL = "https://supabase.autocoach.test";
process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY = "fixture";
const { deleteAccount, deleteFailureMessage, exportAccount } =
  await import(new URL("./account.ts", import.meta.url).href) as typeof Account;
const { requestErrorMessage } = await import(new URL("./api.ts", import.meta.url).href) as typeof Api;

/** Run `action` with the backend answering `reply`; returns what was asked and how it ended. */
async function withBackend<T>(reply: { status: number; body: unknown } | Error, action: (log: string[]) => Promise<T>) {
  const realFetch = globalThis.fetch;
  const log: string[] = [];
  globalThis.fetch = async (input, init) => {
    log.push([init?.method, new URL(String(input)).pathname, init?.body].filter(Boolean).join(" "));
    if (reply instanceof Error) throw reply;
    return new Response(JSON.stringify(reply.body), { status: reply.status });
  };
  try {
    return { log, value: await action(log), error: undefined };
  } catch (error) {
    return { log, value: undefined, error };
  } finally {
    globalThis.fetch = realFetch;
  }
}
const client = (log: string[], signOut = async () => {}) => ({
  auth: { signOut: async () => { log.push("sign out"); await signOut(); return { error: null }; } },
});
// What a finished deletion does to a real saved sign-in is in accountSignIn.test.ts.
const browser = { cookie: "" };
Object.assign(globalThis, { document: browser });
/** Let everything that can finish without a timer finish. */
const settle = async () => { for (let turn = 0; turn < 50; turn += 1) await new Promise((next) => setImmediate(next)); };
const confirmBody = JSON.stringify(apiExample("me-delete.request"));

for (const [example, page] of [
  ["me-delete.response", "/account-deleted"],
  ["me-delete.pending.response", "/account-deleted?status=pending"],
] as const) {
  test(`${example}: the confirmed request goes out once, then the device signs out`, async () => {
    const { log, value } = await withBackend({ status: 200, body: apiExample(example) }, (log) => deleteAccount(client(log)));
    assert.deepEqual(log, [`DELETE /me ${confirmBody}`, "sign out"]);
    assert.equal(value, page);
  });
}

test("a failed sign-out after the deletion still counts as deleted", async () => {
  const { value } = await withBackend({ status: 200, body: { status: "deleted" } }, (log) =>
    deleteAccount(client(log, async () => { throw new Error("offline"); })));
  assert.equal(value, "/account-deleted");
});

test("a refused deletion keeps the account signed in and says nothing was removed", async () => {
  browser.cookie = "sb-supabase-auth-token=saved";
  const { log, error } = await withBackend({ status: 500, body: { detail: "Internal error" } }, (log) => deleteAccount(client(log)));
  assert.deepEqual(log, [`DELETE /me ${confirmBody}`]);
  assert.equal(browser.cookie, "sb-supabase-auth-token=saved");
  assert.match(deleteFailureMessage(error), /not deleted\. Nothing was removed and you are still signed in/);
});

test("with no answer from AutoCoach the app does not claim nothing was removed", async () => {
  for (const reply of [new TypeError("Failed to fetch"), { status: 504, body: {} }]) {
    const { log, error } = await withBackend(reply, (log) => deleteAccount(client(log)));
    assert.equal(log.length, 1);
    assert.match(deleteFailureMessage(error), /can't tell whether your account was deleted/);
  }
});

// These two keep their checks outside `withBackend`, which would swallow a failed one.
test("a deletion that never answers stops waiting and says the app can't tell", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const sent = t.mock.method(globalThis, "fetch", () => new Promise<Response>(() => {}));
  const log: string[] = [];
  let outcome: unknown = "still waiting";
  void deleteAccount(client(log)).then((page) => { outcome = page; }, (error) => { outcome = error; });
  await settle();
  assert.equal(sent.mock.callCount(), 1);
  t.mock.timers.tick(29_000);
  await settle();
  assert.equal(outcome, "still waiting", "a slow deletion gets time to finish");
  t.mock.timers.tick(1_000);
  await settle();
  assert.notEqual(outcome, "still waiting", "the wait never ends");
  assert.match(deleteFailureMessage(outcome), /can't tell whether your account was deleted/);
  assert.equal(sent.mock.callCount(), 1, "it is not sent again by itself");
  assert.deepEqual(log, [], "no sign-out: the account may still exist");
});

test("a sign-out that never answers cannot hold back the page after a deletion", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(globalThis, "fetch", async () => new Response(JSON.stringify({ status: "deleted" })));
  const log: string[] = [];
  let page = "still waiting";
  void deleteAccount(client(log, () => new Promise(() => {}))).then((next) => { page = next; });
  await settle();
  assert.deepEqual(log, ["sign out"]);
  t.mock.timers.tick(5_000);
  await settle();
  assert.equal(page, "/account-deleted");
});

// The old token is refused after a deletion, so a retry can get a 401 because the first try worked.
test("a refused sign-in is not taken as proof that nothing was removed", () => {
  assert.match(deleteFailureMessage(new ApiError("Unauthorized", 401)), /can't tell whether your account was deleted/);
});

test("the page after a deletion shows the right sentence", async () => {
  const page = async (status?: string) =>
    renderToStaticMarkup(createElement("div", null, await AccountDeletedPage({ searchParams: Promise.resolve({ status }) })));
  assert.match(await page(), /Your account is deleted/);
  const pending = await page("pending");
  assert.ok(pending.includes(apiExample<{ message: string }>("me-delete.pending.response").message));
  assert.doesNotMatch(pending, /account is deleted/);
});

test("an export holds everything the server sent, under a dated name", async () => {
  const example = apiExample("me-export.response");
  const { log, value } = await withBackend({ status: 200, body: example }, exportAccount);
  assert.deepEqual(log, ["GET /me/export"]);
  assert.deepEqual(JSON.parse(value!.json), example);
  assert.match(value!.filename, /^autocoach-export-\d{4}-\d{2}-\d{2}\.json$/);
  const failed = await withBackend(new TypeError("Failed to fetch"), exportAccount);
  assert.match(requestErrorMessage(failed.error), /couldn't reach AutoCoach/);
});
