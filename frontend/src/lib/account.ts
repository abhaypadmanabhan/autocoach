import { apiFetch, ApiError } from "@/lib/api";
import { clearSavedSignIn } from "@/lib/supabase/client";

export const ACCOUNT_DELETED_PATH = "/account-deleted";

/** Everything AutoCoach holds about the signed-in user, ready to save as a file. */
export async function exportAccount(): Promise<{ filename: string; json: string }> {
  const data = await apiFetch<unknown>("/me/export");
  return {
    filename: `autocoach-export-${new Date().toISOString().slice(0, 10)}.json`,
    json: JSON.stringify(data, null, 2),
  };
}

const DELETE_DEADLINE_MS = 30_000;
const SIGN_OUT_DEADLINE_MS = 5_000;

/**
 * Wait at most `ms` for `work`. Running out of time says nothing about what the server did with a
 * request it already has. The abort is there so that one still waiting to leave is never sent later.
 */
async function withDeadline<T>(ms: number, work: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const expired = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      reject(new Error("No answer in time"));
      controller.abort();
    }, ms);
  });
  try {
    return await Promise.race([work(controller.signal), expired]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Delete the signed-in account, then sign out on this device. Returns the page to open next.
 * "pending" means the account is closed but some stored files are still being removed.
 */
export async function deleteAccount(client: {
  auth: { signOut: () => Promise<{ error: unknown }> };
}): Promise<string> {
  const { status } = await withDeadline(DELETE_DEADLINE_MS, (signal) =>
    apiFetch<{ status: "deleted" | "pending" }>("/me", {
      method: "DELETE",
      body: { confirm: "DELETE" },
      signal,
      // Perhaps an earlier try did delete the account. Keeping the refused sign-in would send the student
      // from the sign-in page straight back into the app.
      onUnauthorized: clearSavedSignIn,
    }));
  // The account is already gone, so a failed sign-out must not read as a failed deletion. It must not
  // leave this browser signed in either, so the saved sign-in goes whatever the logout request answered.
  const { error } = await withDeadline(SIGN_OUT_DEADLINE_MS, () => client.auth.signOut())
    .catch((error: unknown) => ({ error }));
  clearSavedSignIn();
  if (error) console.warn("[account] deleted, but Supabase did not confirm the logout", error);
  return status === "pending" ? `${ACCOUNT_DELETED_PATH}?status=pending` : ACCOUNT_DELETED_PATH;
}

/**
 * What to say when `deleteAccount` failed. Only an answer from AutoCoach proves nothing was removed, and
 * a 401 does not: the old sign-in is refused after a deletion, so a retry gets one when the first try worked.
 */
export function deleteFailureMessage(error: unknown): string {
  const answered = error instanceof ApiError && ![401, 502, 504].includes(error.status);
  return answered
    ? "Your account was not deleted. Nothing was removed and you are still signed in. Please try again."
    : "We got no answer, so we can't tell whether your account was deleted. Check your connection and try again.";
}
