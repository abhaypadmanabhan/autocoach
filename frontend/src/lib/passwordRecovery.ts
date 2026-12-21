export const RESET_PASSWORD_PATH = "/reset-password";
export const FORGOT_PASSWORD_PATH = "/forgot-password";
export const recoveryRedirectUrl = (origin: string) => `${origin}${RESET_PASSWORD_PATH}`;

type AuthError = { status?: number; code?: string; message?: string; name?: string };
type ResetClient = { auth: { resetPasswordForEmail: (email: string, options: { redirectTo: string }) => Promise<{ error: AuthError | null }> } };
type SaveClient = { auth: { updateUser: (input: { password: string }) => Promise<{ error: AuthError | null }> } };

export async function requestPasswordReset(client: ResetClient, email: string, origin: string): Promise<"sent" | "failed"> {
  try {
    const { error } = await client.auth.resetPasswordForEmail(email, { redirectTo: recoveryRedirectUrl(origin) });
    if (!error) return "sent";
    if (error.status === 429 || error.code === "over_email_send_rate_limit") return "sent";
    // Never reveal whether an account exists, including provider 4xx messages.
    if (error.status && error.status >= 400 && error.status < 500) return "sent";
    return "failed";
  } catch {
    return "failed";
  }
}

export function readRecoveryLink(url: string): { kind: "invalid" } | { kind: "token_hash"; tokenHash: string } | { kind: "code"; code: string } {
  const link = new URL(url);
  const hash = new URLSearchParams(link.hash.slice(1));
  for (const params of [link.searchParams, hash]) {
    if (params.has("error") || params.has("error_code")) return { kind: "invalid" };
  }
  for (const params of [link.searchParams, hash]) {
    const tokenHash = params.get("token_hash");
    if (tokenHash && params.get("type") === "recovery") return { kind: "token_hash", tokenHash };
  }
  const code = link.searchParams.get("code");
  return code ? { kind: "code", code } : { kind: "invalid" };
}

// Accept only the session returned by verification in this page load. Stored
// sessions and SIGNED_IN/PASSWORD_RECOVERY events cannot prove link validity.
type VerificationResult = { data: { session: unknown | null }; error: AuthError | null };
type RecoveryClient = { auth: {
  exchangeCodeForSession: (code: string) => Promise<VerificationResult>;
  verifyOtp: (input: { type: "recovery"; token_hash: string }) => Promise<VerificationResult>;
} };
export async function verifyRecoveryLink(client: RecoveryClient, link: ReturnType<typeof readRecoveryLink>): Promise<boolean> {
  if (link.kind === "invalid") return false;
  try {
    const { data, error } = link.kind === "code"
      ? await client.auth.exchangeCodeForSession(link.code)
      : await client.auth.verifyOtp({ type: "recovery", token_hash: link.tokenHash });
    return !error && !!data.session;
  } catch {
    return false;
  }
}

type SaveResult = { ok: true } | { ok: false; invalidLink: boolean; message: string };
export async function saveNewPassword(client: SaveClient, password: string): Promise<SaveResult> {
  try {
    const { error } = await client.auth.updateUser({ password });
    if (!error) return { ok: true };
    const invalidLink = error.name === "AuthSessionMissingError" || error.status === 401 || error.status === 403 || ["session_not_found", "session_expired", "refresh_token_not_found", "refresh_token_already_used"].includes(error.code ?? "");
    const message = error.code === "weak_password" ? "Choose a stronger password with at least 8 characters."
      : error.code === "same_password" ? "Choose a password different from your old password."
      : "Could not save your password. Please try again.";
    return { ok: false, invalidLink, message };
  } catch {
    return { ok: false, invalidLink: false, message: "Could not connect. Check your connection and try again." };
  }
}
