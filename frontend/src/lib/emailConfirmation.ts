/**
 * Reads where Supabase's email-confirmation redirect landed (#88).
 *
 * Supabase confirms the address before it redirects here. A success carries
 * either a one-time `?code=` (the sign-up's own link, PKCE: useless without the
 * verifier the app holds) or, for a link from Resend, which Supabase issues
 * without PKCE, `#access_token=…&type=signup` (observed live 2026-12-07). A
 * failure carries `error` and `error_code` in the fragment (or, for some flows,
 * the query). Nothing else counts as proof: a direct visit, a
 * bookmark or a refresh (the page strips the code) reads as `unknown`, and the
 * page must not claim the address was confirmed.
 *
 * `error_description` is never read: anyone can put text in a URL, and the page
 * must not show it under its own heading.
 */
export type EmailConfirmationResult =
  | { kind: "confirmed" }
  | { kind: "expired" }
  | { kind: "failed" }
  | { kind: "unknown" };

export function readEmailConfirmation(search: string, hash: string): EmailConfirmationResult {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const query = new URLSearchParams(search.replace(/^\?/, ""));
  const errorCode = params.get("error_code") ?? query.get("error_code");
  const error = params.get("error") ?? query.get("error");
  if (errorCode === "otp_expired") return { kind: "expired" };
  if (errorCode || error) return { kind: "failed" };
  if (query.get("code")) return { kind: "confirmed" };
  if (params.get("access_token") && params.get("type") === "signup") return { kind: "confirmed" };
  return { kind: "unknown" };
}
