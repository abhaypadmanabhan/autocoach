import { test, type TestContext } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import { NextRequest } from "next/server";
import ts from "typescript";

import { middleware } from "../middleware";
import { deleteAccount, deleteFailureMessage } from "./account";
import { createBrowserClient } from "./supabase/client";
import * as validation from "./validation/auth";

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
const savedSignIn = () => [...jar.keys()].filter((name) => /^sb-project-auth-token(\.\d+)?$/.test(name));
/** Every address the page was sent to, with the sign-in cookies the browser would take along. */
const moves: { to: string; carrying: string[] }[] = [];
const location = {
  get href() { return "https://autocoach.test/settings"; },
  set href(to: string) { moves.push({ to, carrying: savedSignIn() }); },
};
Object.assign(globalThis, {
  document,
  window: { document, location, addEventListener() {}, removeEventListener() {} },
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
  assert.ok(savedSignIn().length > 1, "a session is saved");
  log.length = 0;
  moves.length = 0;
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

/** Ask the real middleware for a page as this browser would, and keep the cookies it answers with. */
async function open(path: string) {
  const request = new NextRequest(`https://autocoach.test${path}`, { headers: { cookie: document.cookie } });
  // The middleware runs on a server. With a window, its Supabase client would share the page's lock.
  const { window } = globalThis;
  Reflect.deleteProperty(globalThis, "window");
  const answering = middleware(request);
  Object.assign(globalThis, { window });
  const answer = await answering;
  for (const { name, value } of answer.cookies.getAll()) {
    if (value) jar.set(name, value);
    else jar.delete(name);
  }
  const target = answer.headers.get("location");
  return target ? new URL(target).pathname : path;
}

const load = createRequire(import.meta.url);
/** Run what the real sign-in page does when it opens. Returns the pages it sends the student to. */
async function openSignInPage() {
  const pushed: string[] = [];
  const effects: (() => void)[] = [];
  const stubs: Record<string, unknown> = {
    react: { useState: (initial: unknown) => [initial, () => {}], useEffect: (effect: () => void) => effects.push(effect) },
    "next/navigation": { useRouter: () => ({ push: (path: string) => pushed.push(path) }) },
    "react-hook-form": { useForm: () => ({ register: () => ({}), handleSubmit: () => () => {}, formState: { errors: {} } }) },
    "@/lib/supabase/client": { createBrowserClient },
    "@/lib/validation/auth": validation,
  };
  const page: { default?: () => unknown } = {};
  vm.runInNewContext(
    ts.transpileModule(readFileSync(new URL("../app/(auth)/login/page.tsx", import.meta.url), "utf8"), {
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText,
    { exports: page, require: (name: string) => stubs[name] ?? (name.startsWith("@/") ? {} : load(name)) },
  );
  page.default!();
  effects.forEach((effect) => effect());
  await settle();
  return pushed;
}

const NO_SUCH_USER = { code: 403, error_code: "user_not_found", msg: "User from sub claim in JWT does not exist" };

test("a deletion refused with a 401 forgets the saved sign-in before moving to the sign-in page", async (t) => {
  const { client } = await signedIn(t, {
    "DELETE /me": () => json(401, { detail: "Invalid or expired token" }),
    "GET /auth/v1/user": () => json(403, NO_SUCH_USER),
  });
  const error = await deleteAccount(client).then(() => assert.fail("a 401 is not a deletion"), (reason: unknown) => reason);
  assert.deepEqual(moves, [{ to: "/login", carrying: [] }]);
  assert.match(deleteFailureMessage(error), /can't tell whether your account was deleted/);
  assert.deepEqual([...jar.keys()], ["theme"]);
  assert.equal(await open("/login"), "/login");
  assert.deepEqual(await openSignInPage(), []);
});

for (const path of ["/dashboard", "/login"]) {
  test(`another browser of a deleted account that opens ${path} can use the sign-in page`, async (t) => {
    await signedIn(t, { "GET /auth/v1/user": () => json(403, NO_SUCH_USER) });
    assert.deepEqual(await openSignInPage(), ["/dashboard"], "the page trusts whatever sign-in is saved");
    assert.equal(await open(path), "/login");
    assert.deepEqual(await openSignInPage(), [], "sent back into the app");
    assert.deepEqual([...jar.keys()], ["theme"]);
  });
}

test("a late answer about an old access token does not erase the sign-in that replaced it", async (t) => {
  let answerOldRequest: ((reply: Response) => void) | undefined;
  const { client, log } = await signedIn(t, {
    "GET /auth/v1/user": () => new Promise<Response>((resolve) => { answerOldRequest = resolve; }),
    "POST /auth/v1/token": () => json(200, { ...session(7200), refresh_token: "fresh" }),
  });
  const oldRequest = open("/dashboard");
  await settle();
  assert.deepEqual(log, ["GET /auth/v1/user"]);

  assert.equal((await client.auth.refreshSession()).error, null);
  assert.ok(answerOldRequest);
  answerOldRequest(json(403, { code: 403, error_code: "bad_jwt", msg: "token is expired" }));
  assert.equal(await oldRequest, "/login");
  assert.equal((await client.auth.getSession()).data.session?.refresh_token, "fresh");
});

test("only Supabase saying the session is not valid removes it", async (t) => {
  let answer: Reply = () => json(500, {});
  await signedIn(t, { "GET /auth/v1/user": () => answer() });
  const saved = new Map(jar);
  // Password reset keeps its half of the exchange here. It is not a sign-in and must survive.
  saved.set("sb-project-auth-token-code-verifier", "reset");
  const cookiesAfter = async (reply: Reply) => {
    answer = reply;
    jar.clear();
    for (const [name, value] of saved) jar.set(name, value);
    assert.equal(await open("/dashboard"), "/login");
    return [...jar.keys()];
  };
  const refusal = (status: number, error_code: string) => () => json(status, { code: status, error_code, msg: "refused" });

  for (const [name, reply] of Object.entries<Reply>({
    "no connection": () => { throw new TypeError("fetch failed"); },
    "500": refusal(500, "unexpected_failure"),
    "503": () => json(503, { message: "Unavailable" }),
    "a page instead of an answer": () => new Response("<html>", { status: 520 }),
    "too many requests": refusal(429, "over_request_rate_limit"),
    "a wrong project key": () => json(401, { message: "Invalid API key" }),
    // Refuses one access token. The sign-in may still be good for a new one.
    "a refused access token": refusal(403, "bad_jwt"),
  })) assert.deepEqual(await cookiesAfter(reply), [...saved.keys()], name);

  for (const code of ["user_not_found", "user_banned", "session_not_found", "session_expired"]) {
    assert.deepEqual(await cookiesAfter(refusal(403, code)), ["theme", "sb-project-auth-token-code-verifier"], code);
  }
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
