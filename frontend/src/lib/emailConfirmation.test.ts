import { test } from "node:test";
import assert from "node:assert/strict";

import type * as EmailConfirmation from "./emailConfirmation";

// Loaded by URL for the same reason as correctOption.test.ts.
const { readEmailConfirmation } = (await import(
  new URL("./emailConfirmation.ts", import.meta.url).href
)) as typeof EmailConfirmation;

test("a PKCE code means the address was confirmed", () => {
  assert.deepEqual(readEmailConfirmation("?code=0b9c1f", ""), { kind: "confirmed" });
});

test("a resent link's implicit-flow redirect means the address was confirmed", () => {
  // The shape Supabase sent for a Resend link, 2026-12-07 (tokens shortened).
  const hash =
    "#access_token=eyJ.a.b&expires_at=1796629796&expires_in=3600&refresh_token=r1&sb=&token_type=bearer&type=signup";
  assert.deepEqual(readEmailConfirmation("", hash), { kind: "confirmed" });
});

test("a direct visit or a refresh claims nothing", () => {
  // The page strips ?code= after reading it, so a refresh lands here too.
  assert.deepEqual(readEmailConfirmation("", ""), { kind: "unknown" });
  assert.deepEqual(readEmailConfirmation("?utm_source=mail", "#"), { kind: "unknown" });
});

test("an expired or reused link is told apart from success", () => {
  // The exact redirect Supabase sent for a spent token, 2026-12-03.
  const hash =
    "#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired&sb=";
  assert.deepEqual(readEmailConfirmation("", hash), { kind: "expired" });
});

test("an error wins over a code", () => {
  assert.deepEqual(readEmailConfirmation("?code=abc&error=server_error", ""), { kind: "failed" });
});

test("text from the URL never reaches the page", () => {
  const result = readEmailConfirmation(
    "?error=server_error&error_description=Your+account+is+locked.+Call+555-0100",
    "",
  );
  assert.deepEqual(result, { kind: "failed" });
  assert.ok(!JSON.stringify(result).includes("555-0100"));
});
