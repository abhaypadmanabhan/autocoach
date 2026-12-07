/**
 * Where Supabase's email-confirmation redirect lands, and what the page may say
 * about it (#88).
 *
 * Supabase redirects to the page after it has handled the link. A success carries
 * a one-time `?code=` (the sign-up's own link, PKCE) or, for a link from Resend,
 * which Supabase issues without PKCE, `#access_token=…&refresh_token=…` (observed
 * live 2026-12-07). A failure carries `error` and `error_code`.
 *
 * Two rules follow:
 * - The tokens must be gone before any of the page's own scripts run. The root
 *   layout's analytics provider builds a Supabase client (which reads the URL on
 *   start) and PostHog, both before this page's component mounts. So
 *   {@link CONFIRMATION_URL_SCRUB_SCRIPT} runs ahead of every Next.js chunk and
 *   replaces the URL with the bare path plus, on failure, `?outcome=expired` or
 *   `?outcome=failed`. Nothing else from the redirect survives.
 * - Anyone can craft a URL, so the page never claims the address was confirmed.
 *   Without an error it says to go back to the app, which only signs in once
 *   Supabase accepts the password for a confirmed address.
 */
export const EMAIL_CONFIRMED_PATH = "/auth/confirmed";

/**
 * Inline script for the root layout (`next/script`, `beforeInteractive`). Plain
 * ES5 so it runs as shipped; tested by executing this exact string.
 */
export const CONFIRMATION_URL_SCRUB_SCRIPT = `(function () {
  var l = window.location;
  if (l.pathname.replace(/\\/+$/, "") !== "${EMAIL_CONFIRMED_PATH}") return;
  var outcome = "";
  try {
    var h = new URLSearchParams(l.hash.replace(/^#/, ""));
    var q = new URLSearchParams(l.search.replace(/^\\?/, ""));
    var code = h.get("error_code") || q.get("error_code");
    var error = h.get("error") || q.get("error");
    outcome = code === "otp_expired" ? "expired" : code || error ? "failed" : "";
  } catch (e) {}
  try {
    window.history.replaceState(null, "", l.pathname + (outcome ? "?outcome=" + outcome : ""));
  } catch (e) {}
})();`;

export type EmailConfirmationResult =
  | { kind: "returned" }
  | { kind: "expired" }
  | { kind: "failed" };

/** Reads the outcome the scrub script left in the query. Anything else is `returned`. */
export function readEmailConfirmation(search: string): EmailConfirmationResult {
  const outcome = new URLSearchParams(search.replace(/^\?/, "")).get("outcome");
  if (outcome === "expired") return { kind: "expired" };
  if (outcome === "failed") return { kind: "failed" };
  return { kind: "returned" };
}
