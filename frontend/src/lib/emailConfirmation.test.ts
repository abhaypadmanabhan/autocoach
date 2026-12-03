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

test("an expired or reused link is told apart from success", () => {
  // The exact redirect Supabase sent for a spent token, 2026-12-03.
  const hash =
    "#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired&sb=";
  assert.deepEqual(readEmailConfirmation("", hash), { kind: "expired" });
});

test("another error shows Supabase's own description", () => {
  assert.deepEqual(
    readEmailConfirmation("?error=server_error&error_description=Database+error", ""),
    { kind: "failed", message: "Database error." },
  );
});

test("an error without a description still reads as a sentence", () => {
  assert.deepEqual(readEmailConfirmation("", "#error=access_denied"), {
    kind: "failed",
    message: "The link could not be checked.",
  });
});
