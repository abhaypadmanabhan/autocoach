import { test, type TestContext } from "node:test";
import assert from "node:assert/strict";

import { deleteAccount } from "./account";
import { createBrowserClient } from "./supabase/client";

// The installed Supabase client with its own cookie storage. Only the browser globals and the network are replaced.
process.env.NEXT_PUBLIC_SUPABASE_URL = "https://project.supabase.test";
process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY = "fixture";
const jar = new Map<string, string>();
const document = {
  visibilityState: "hidden",
  get cookie() { return [...jar].map(([name, value]) => `${name}=${value}`).join("; "); },
  set cookie(line: string) {
    const [pair, ...attributes] = line.split(/;\s*/);
    const [name] = pair.split("=", 1);
    // A browser removes a cookie only when the path matches the one it was saved with.
    assert.ok(attributes.some((attribute) => /^path=\/$/i.test(attribute)), line);
    if (attributes.some((attribute) => /^max-age=0$/i.test(attribute))) jar.delete(name);
    else jar.set(name, pair.slice(name.length + 1));
  },
};
Object.assign(globalThis, {
  document,
  window: { document, location: { href: "https://autocoach.test/settings" }, addEventListener() {}, removeEventListener() {} },
  BroadcastChannel: undefined,
});

const settle = async () => { for (let turn = 0; turn < 100; turn += 1) await new Promise((next) => setImmediate(next)); };
const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const base64url = (value: unknown) => Buffer.from(JSON.stringify(value)).toString("base64url");
const session = (lifetime: number) => {
  const expiresAt = Math.floor(Date.now() / 1000) + lifetime;
  return {
    access_token: `${base64url({ alg: "HS256", typ: "JWT" })}.${base64url({ sub: "student", exp: expiresAt })}.c2ln`,
    token_type: "bearer", expires_in: lifetime, expires_at: expiresAt, refresh_token: "refresh",
    // Long enough that the saved session is split over several cookies, as real ones are.
    user: { id: "student", aud: "authenticated", email: "student@example.com", user_metadata: { note: "x".repeat(5000) } },
  };
};
type Reply = () => Response | Promise<Response>;

/** Sign in for real, then answer the deletion with 200 and the calls named in `replies` as told. */
async function signedIn(t: TestContext, replies: Record<string, Reply>, lifetime = 3600) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(console, "warn", () => {});
  const log: string[] = [];
  const answers: Record<string, Reply> = {
    "POST /auth/v1/token": () => json(200, session(lifetime)),
    "DELETE /me": () => json(200, { status: "deleted" }),
  };
  t.mock.method(globalThis, "fetch", async (input: string | URL | Request, init?: RequestInit) => {
    init?.signal?.throwIfAborted();
    const call = `${init?.method} ${new URL(String(input)).pathname}`;
    log.push(call);
    return answers[call]();
  });
  const client = createBrowserClient();
  const { error } = await client.auth.signInWithPassword({ email: "student@example.com", password: "password" });
  assert.equal(error, null);
  jar.set("theme", "kept");
  assert.ok([...jar.keys()].filter((name) => name.startsWith("sb-project-auth-token.")).length > 1, "a session is saved");
  log.length = 0;
  Object.assign(answers, replies);
  return { client, log };
}

for (const [name, logout] of [
  ["is refused with a 500", () => json(500, { message: "Unavailable" })],
  ["cannot reach Supabase", () => { throw new TypeError("Failed to fetch"); }],
] as [string, Reply][]) {
  test(`the saved sign-in is gone after a deletion when the logout ${name}`, async (t) => {
    const { client, log } = await signedIn(t, { "POST /auth/v1/logout": logout });
    assert.equal(await deleteAccount(client), "/account-deleted");
    assert.deepEqual(log, ["DELETE /me", "POST /auth/v1/logout"]);
    assert.deepEqual([...jar.keys()], ["theme"]);
    assert.equal((await client.auth.getSession()).data.session, null);
  });
}

test("a deletion still waiting for a fresh sign-in when time runs out is never sent", async (t) => {
  let answerRefresh: ((reply: Response) => void) | undefined;
  const { client, log } = await signedIn(t, {
    "POST /auth/v1/token": () => new Promise<Response>((resolve) => { answerRefresh = resolve; }),
  }, 1);
  let failed = false;
  void deleteAccount(client).catch(() => { failed = true; });
  await settle();
  assert.deepEqual(log, ["POST /auth/v1/token"]);
  t.mock.timers.tick(30_000);
  await settle();
  assert.equal(failed, true, "the wait never ends");
  assert.ok(answerRefresh);
  answerRefresh(json(200, session(3600)));
  await settle();
  assert.deepEqual(log, ["POST /auth/v1/token"], "the student was told it stopped");
});

// Last: the unanswered logout keeps the client's lock, as it would until the page is left.
test("the saved sign-in is gone after a deletion when the logout never answers", async (t) => {
  const { client, log } = await signedIn(t, { "POST /auth/v1/logout": () => new Promise<Response>(() => {}) });
  let page = "still waiting";
  void deleteAccount(client).then((next) => { page = next; });
  await settle();
  assert.deepEqual(log, ["DELETE /me", "POST /auth/v1/logout"]);
  t.mock.timers.tick(5_000);
  await settle();
  assert.equal(page, "/account-deleted");
  assert.deepEqual([...jar.keys()], ["theme"]);
});
