import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const source = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");
test("Forgot link reaches the email recovery page", () => {
  assert.match(source("./(auth)/login/page.tsx"), /href=\{FORGOT_PASSWORD_PATH\}/);
});
test("Settings email targets the public recovery page", () => {
  const page = source("./settings/page.tsx");
  assert.doesNotMatch(page, /redirectTo:.*\/settings/);
  assert.match(page, /recoveryRedirectUrl\(window.location.origin\)/);
});

// Exercise the gate with fake auth results, including an unrelated stored session.
import type * as Recovery from "../lib/passwordRecovery";
const recovery = await import(new URL("../lib/passwordRecovery.ts", import.meta.url).href) as typeof Recovery;
for (const kind of ["code", "token_hash"] as const) {
  for (const outcome of ["success", "error", "no-session", "throw"] as const) {
    test(`${kind} recovery ${outcome} uses only this verification result`, async () => {
      const calls: string[] = [];
      const result = async () => {
        if (outcome === "throw") throw Error("offline");
        return { data: { session: outcome === "no-session" ? null : { user: { id: "recovered" } } }, error: outcome === "error" ? { status: 400 } : null };
      };
      const client = { auth: {
        getSession: async () => ({ data: { session: { user: { id: "existing" } } }, error: null }),
        exchangeCodeForSession: async (code: string) => { assert.equal(code, "fixture-code"); calls.push("code"); return result(); },
        verifyOtp: async (input: { type: "recovery"; token_hash: string }) => { assert.deepEqual(input, { type: "recovery", token_hash: "fixture-hash" }); calls.push("token_hash"); return result(); },
      } };
      const link = recovery.readRecoveryLink(`https://example.com/reset-password?${kind === "code" ? "code=fixture-code" : "token_hash=fixture-hash&type=recovery"}`);
      assert.equal(await recovery.verifyRecoveryLink(client, link), outcome === "success");
      assert.deepEqual(calls, [kind]);
    });
  }
}
for (const suffix of ["", "?code=", "?type=recovery", "#access_token=untrusted&type=recovery", "?code=fixture-code#error_code=otp_expired"]) {
  test(`unverified visit ${suffix} rejects an existing session`, async () => {
    let verificationCalls = 0;
    const client = { auth: {
      getSession: async () => ({ data: { session: { user: { id: "existing" } } }, error: null }),
      exchangeCodeForSession: async () => { verificationCalls++; throw Error("must not exchange"); },
      verifyOtp: async () => { verificationCalls++; throw Error("must not verify"); },
    } };
    assert.equal(await recovery.verifyRecoveryLink(client, recovery.readRecoveryLink("https://example.com/reset-password" + suffix)), false);
    assert.equal(verificationCalls, 0);
  });
}
