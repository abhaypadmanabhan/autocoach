import { apiFetch, ApiError } from "@/lib/api";

export const ACCOUNT_DELETED_PATH = "/account-deleted";

/** Everything AutoCoach holds about the signed-in user, ready to save as a file. */
export async function exportAccount(): Promise<{ filename: string; json: string }> {
  const data = await apiFetch<unknown>("/me/export");
  return {
    filename: `autocoach-export-${new Date().toISOString().slice(0, 10)}.json`,
    json: JSON.stringify(data, null, 2),
  };
}

/**
 * Delete the signed-in account, then sign out on this device. Returns the page to open next.
 * "pending" means the account is closed but some stored files are still being removed.
 */
export async function deleteAccount(client: {
  auth: { signOut: () => Promise<unknown> };
}): Promise<string> {
  const { status } = await apiFetch<{ status: "deleted" | "pending" }>("/me", {
    method: "DELETE",
    body: { confirm: "DELETE" },
  });
  // The account is already gone, so a failed sign-out must not read as a failed deletion.
  await client.auth.signOut().catch(() => {});
  return status === "pending" ? `${ACCOUNT_DELETED_PATH}?status=pending` : ACCOUNT_DELETED_PATH;
}

/** What to say when `deleteAccount` failed. Only an answer from AutoCoach proves nothing was removed. */
export function deleteFailureMessage(error: unknown): string {
  const answered = error instanceof ApiError && error.status !== 502 && error.status !== 504;
  return answered
    ? "Your account was not deleted. Nothing was removed and you are still signed in. Please try again."
    : "We got no answer, so we can't tell whether your account was deleted. Check your connection and try again.";
}
