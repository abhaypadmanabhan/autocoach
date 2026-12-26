import { isAuthSessionMissingError, type AuthError } from "@supabase/supabase-js";

/**
 * Whether a cookie holds the saved sign-in. supabase-js names it `sb-<project>-auth-token`, plus `.0`, `.1`
 * and so on when it is long. `…-code-verifier` belongs to a password reset under way and is not one.
 */
export function isSignInCookie(name: string): boolean {
  const [project] = new URL(process.env.NEXT_PUBLIC_SUPABASE_URL!).hostname.split(".");
  const key = `sb-${project}-auth-token`;
  return name.startsWith(key) && /^(\.\d+)?$/.test(name.slice(key.length));
}

const INVALID_SESSION_CODES = new Set([
  "user_not_found", "user_banned", "session_expired", "refresh_token_not_found", "refresh_token_already_used",
]);

/**
 * Whether Supabase said this sign-in can never work again. Goes by the named reason, not the status: an
 * outage, a rate limit and a wrong project key are errors too, and none of them may sign anyone out.
 * `bad_jwt` is left out on purpose: it refuses one access token, and the browser may already hold a newer one.
 */
export function isSignInOver(error: AuthError | null): boolean {
  // supabase-js turns `session_not_found` into this error of its own.
  return isAuthSessionMissingError(error) || INVALID_SESSION_CODES.has(error?.code ?? "");
}
