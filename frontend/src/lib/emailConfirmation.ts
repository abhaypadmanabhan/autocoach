/**
 * Reads where Supabase's email-confirmation redirect landed (#88).
 *
 * Supabase confirms the address before it redirects here. A success carries a
 * one-time `?code=` for the PKCE flow (useless without the verifier the app
 * holds); a failure carries `error`, `error_code` and `error_description` in the
 * fragment (or, for some flows, the query). Anything else is treated as success:
 * the page is only ever reached from the email link.
 */
export type EmailConfirmationResult =
  | { kind: "confirmed" }
  | { kind: "expired" }
  | { kind: "failed"; message: string };

export function readEmailConfirmation(search: string, hash: string): EmailConfirmationResult {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const query = new URLSearchParams(search.replace(/^\?/, ""));
  const code = params.get("error_code") ?? query.get("error_code");
  const error = params.get("error") ?? query.get("error");
  if (!code && !error) return { kind: "confirmed" };
  if (code === "otp_expired") return { kind: "expired" };
  const description = params.get("error_description") ?? query.get("error_description");
  const message = (description ?? "").trim() || "The link could not be checked";
  // Supabase's descriptions carry no full stop; the page puts a sentence after it.
  return { kind: "failed", message: /[.!?]$/.test(message) ? message : `${message}.` };
}
