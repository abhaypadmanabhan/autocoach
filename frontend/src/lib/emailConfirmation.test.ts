import { test } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

import type * as EmailConfirmation from "./emailConfirmation";

// Loaded by URL for the same reason as correctOption.test.ts.
const { CONFIRMATION_URL_SCRUB_SCRIPT, readEmailConfirmation } = (await import(
  new URL("./emailConfirmation.ts", import.meta.url).href
)) as typeof EmailConfirmation;

/** Runs the shipped script against a fake location; returns what it replaced the URL with. */
function scrub(pathname: string, search: string, hash: string): string | undefined {
  let replaced: string | undefined;
  const window = {
    location: { pathname, search, hash },
    history: {
      replaceState: (_state: unknown, _title: string, url: string) => {
        replaced = url;
      },
    },
  };
  vm.runInNewContext(CONFIRMATION_URL_SCRUB_SCRIPT, { window, URLSearchParams });
  return replaced;
}

// The shape Supabase sent for a Resend link, 2026-12-07 (tokens shortened).
const RESEND_HASH =
  "#access_token=eyJ.a.b&expires_at=1796629796&expires_in=3600&refresh_token=r1&sb=&token_type=bearer&type=signup";

test("a resent link's tokens are dropped from the URL", () => {
  assert.equal(scrub("/auth/confirmed", "", RESEND_HASH), "/auth/confirmed");
});

test("a sign-up link's one-time code is dropped from the URL", () => {
  assert.equal(scrub("/auth/confirmed", "?code=0b9c1f", ""), "/auth/confirmed");
});

test("an expired or reused link keeps only its outcome", () => {
  // The exact redirect Supabase sent for a spent token, 2026-12-03.
  const hash =
    "#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired&sb=";
  assert.equal(scrub("/auth/confirmed", "", hash), "/auth/confirmed?outcome=expired");
});

test("any other error keeps only that it failed", () => {
  assert.equal(
    scrub("/auth/confirmed", "?code=abc&error=server_error&error_description=Call+555-0100", ""),
    "/auth/confirmed?outcome=failed",
  );
});

test("other pages are left alone", () => {
  assert.equal(scrub("/login", "?code=abc", RESEND_HASH), undefined);
});

test("the page never claims the address was confirmed", () => {
  assert.deepEqual(readEmailConfirmation(""), { kind: "returned" });
  // A hand-written URL cannot pick a success message either.
  assert.deepEqual(readEmailConfirmation("?outcome=confirmed"), { kind: "returned" });
  assert.deepEqual(readEmailConfirmation("?code=abc"), { kind: "returned" });
});

test("the outcome the script left picks the error message", () => {
  assert.deepEqual(readEmailConfirmation("?outcome=expired"), { kind: "expired" });
  assert.deepEqual(readEmailConfirmation("?outcome=failed"), { kind: "failed" });
});
