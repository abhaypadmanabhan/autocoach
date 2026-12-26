"use client";

import { createBrowserClient as createClient } from "@supabase/ssr";

export function createBrowserClient() {
  return createClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY!
  );
}

/**
 * Remove the sign-in saved in this browser without asking Supabase. `signOut()` reports a failed logout
 * request as `{ error }` and then keeps the session. The cookies carry supabase-js's default name,
 * `sb-<project>-auth-token`, plus `.0`, `.1` and so on when the session is long.
 */
export function clearSavedSignIn(): void {
  const [project] = new URL(process.env.NEXT_PUBLIC_SUPABASE_URL!).hostname.split(".");
  for (const cookie of document.cookie.split("; ")) {
    const [name] = cookie.split("=", 1);
    if (name.startsWith(`sb-${project}-auth-token`)) document.cookie = `${name}=; path=/; max-age=0`;
  }
}
