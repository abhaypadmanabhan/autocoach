import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const source = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");
test("Forgot link reaches the email recovery page", () => {
  assert.match(source("./(auth)/login/page.tsx"), /href=\{FORGOT_PASSWORD_PATH\}/);
});
test("reset page saves the password and offers a fresh link", () => {
  const page = source("./(auth)/reset-password/page.tsx");
  assert.match(page, /saveNewPassword\(/);
  assert.match(page, /verifyOtp\(/);
  assert.match(page, /FORGOT_PASSWORD_PATH/);
  assert.match(page, /router.replace\("\/dashboard"\)/);
});
test("Settings email targets the public recovery page", () => {
  const page = source("./settings/page.tsx");
  assert.doesNotMatch(page, /redirectTo:.*\/settings/);
  assert.match(page, /recoveryRedirectUrl\(window.location.origin\)/);
});
