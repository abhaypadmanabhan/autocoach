import { test } from "node:test";
import assert from "node:assert/strict";
import type * as Recovery from "./passwordRecovery";
const { requestPasswordReset, readRecoveryLink, saveNewPassword, recoveryRedirectUrl } = await import(new URL("./passwordRecovery.ts", import.meta.url).href) as typeof Recovery;

for (const [error, expected] of [
  [null, "sent"], [{ status: 400 }, "sent"], [{ status: 404 }, "sent"],
  [{ status: 429 }, "rate_limited"], [{ code: "over_email_send_rate_limit" }, "rate_limited"],
  [{ status: 503 }, "failed"], [{ message: "network" }, "failed"],
] as const) {
  test(`reset request maps ${JSON.stringify(error)} to ${expected}`, async () => {
    const client = { auth: { resetPasswordForEmail: async (email: string, options: { redirectTo: string }) => {
      assert.equal(email, "learner@example.com");
      assert.deepEqual(options, { redirectTo: "https://example.com/reset-password" });
      return { error };
    } } };
    assert.equal(await requestPasswordReset(client, "learner@example.com", "https://example.com"), expected);
  });
}
test("network rejection offers retry without exposing provider details", async () => {
  assert.equal(await requestPasswordReset({ auth: { resetPasswordForEmail: async () => { throw Error("offline"); } } }, "a@b.com", "https://example.com"), "failed");
});
test("redirect and query/hash link formats", () => {
  assert.equal(recoveryRedirectUrl("https://example.com"), "https://example.com/reset-password");
  for (const suffix of ["?error_code=otp_expired", "#error=access_denied", "?code=x#error_code=otp_expired"]) {
    assert.deepEqual(readRecoveryLink("https://example.com/reset-password" + suffix), { kind: "invalid" });
  }
  assert.deepEqual(readRecoveryLink("https://example.com/reset-password?token_hash=abc&type=recovery"), { kind: "token_hash", tokenHash: "abc" });
  assert.deepEqual(readRecoveryLink("https://example.com/reset-password?code=abc"), { kind: "session" });
});
test("save passes only the new password", async () => {
  assert.deepEqual(await saveNewPassword({ auth: { updateUser: async (input: { password: string }) => {
    assert.deepEqual(input, { password: "new-password" }); return { error: null };
  } } }, "new-password"), { ok: true });
});
for (const [error, invalidLink] of [
  [{ code: "weak_password" }, false], [{ code: "same_password" }, false],
  [{ name: "AuthSessionMissingError", status: 400 }, true], [{ status: 401 }, true], [{ code: "session_not_found" }, true],
] as const) {
  test(`save handles ${JSON.stringify(error)}`, async () => {
    const result = await saveNewPassword({ auth: { updateUser: async () => ({ error }) } }, "new-password");
    assert.equal(result.ok, false);
    if (!result.ok) { assert.equal(result.invalidLink, invalidLink); assert.ok(result.message); }
  });
}

test("save network failure stays retryable", async () => {
  const result = await saveNewPassword({ auth: { updateUser: async () => { throw Error("offline"); } } }, "new-password");
  assert.equal(result.ok, false);
  if (!result.ok) assert.equal(result.invalidLink, false);
});
