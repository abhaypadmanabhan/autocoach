"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { type EmailConfirmationResult, readEmailConfirmation } from "@/lib/emailConfirmation";

/**
 * Fixed copy per outcome. Nothing from the URL is rendered: the outcome is only
 * a choice between these messages, so a crafted link cannot put its own words
 * under AutoCoach's heading.
 *
 * Every message ends on signing in with email and password, because that works
 * whatever the app is doing: still on Confirm your email (it also signs in on
 * its own when it comes back), closed, or reinstalled.
 */
const MESSAGES: Record<EmailConfirmationResult["kind"], { title: string; body: string }> = {
  confirmed: {
    title: "Email confirmed",
    body:
      "Go back to AutoCoach. If it still shows Confirm your email, it signs you in on its own. " +
      "If you closed the app, open it and sign in with your email and password.",
  },
  unknown: {
    title: "Finish in the AutoCoach app",
    body:
      "Open AutoCoach and sign in with your email and password. If it says your email isn't " +
      "confirmed yet, open the link in the email we sent you.",
  },
  expired: {
    title: "This link has expired",
    body:
      "It was already used or is too old. If you confirmed already, sign in with your email and " +
      "password. If not, open AutoCoach and tap Resend confirmation for a new link.",
  },
  failed: {
    title: "We couldn't confirm your email",
    body:
      "The link didn't work. Open AutoCoach and tap Resend confirmation for a new link, or sign " +
      "in if you confirmed already.",
  },
};

/** The outcome of the confirmation link, read from the redirect URL. */
export default function ConfirmationMessage() {
  // Read once, before the effect below wipes the URL. Rendered client-only
  // (see page.tsx), so `window` is always there.
  const [result] = useState<EmailConfirmationResult>(() =>
    readEmailConfirmation(window.location.search, window.location.hash),
  );

  useEffect(() => {
    // Drop the one-time code, the tokens a resent link carries and any error
    // details from the address bar and history.
    window.history.replaceState(null, "", window.location.pathname);
  }, []);

  const { title, body } = MESSAGES[result.kind];
  const isError = result.kind === "expired" || result.kind === "failed";

  return (
    <div role={isError ? "alert" : undefined}>
      <h1 className="font-display text-[32px] font-medium leading-tight tracking-[-0.02em] text-[var(--fg-primary)]">
        {title}
      </h1>
      <p className="mt-3 text-[18px] leading-relaxed text-[var(--fg-secondary)]">{body}</p>
      <p className="mt-8 text-[15px] text-[var(--fg-secondary)]">
        Using AutoCoach on the web?{" "}
        <Link
          href="/login"
          className="font-medium text-[var(--accent-text)] underline-offset-4 hover:underline"
        >
          Sign in
        </Link>
      </p>
    </div>
  );
}
