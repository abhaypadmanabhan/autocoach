"use client";

import { createBrowserClient as createClient } from "@supabase/ssr";

import { isSignInCookie } from "@/lib/supabase/savedSignIn";

export function createBrowserClient() {
  return createClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY!
  );
}

/**
 * Remove the sign-in saved in this browser without asking Supabase. `signOut()` reports a failed logout
 * request as `{ error }` and then keeps the session.
 */
export function clearSavedSignIn(): void {
  for (const cookie of document.cookie.split("; ")) {
    const [name] = cookie.split("=", 1);
    if (isSignInCookie(name)) document.cookie = `${name}=; path=/; max-age=0`;
  }
}
