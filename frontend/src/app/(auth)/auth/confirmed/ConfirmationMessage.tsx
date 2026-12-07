"use client";

import { useState } from "react";
import Link from "next/link";

import { type EmailConfirmationResult, readEmailConfirmation } from "@/lib/emailConfirmation";

/**
 * Fixed copy per outcome. Nothing from the URL is rendered: the outcome is only
 * a choice between these messages, so a crafted link cannot put its own words
 * under AutoCoach's heading, and none of them says the address was confirmed
 * (anyone can open this page with any URL).
 *
 * Every message ends on signing in with email and password, because that works
 * whatever the app is doing: still on Confirm your email (it also signs in on
 * its own when it comes back), closed, or reinstalled. Sign-in tells an
 * unconfirmed address apart and offers Resend confirmation there.
 */
const MESSAGES: Record<EmailConfirmationResult["kind"], { title: string; body: string }> = {
  returned: {
    title: "Go back to AutoCoach",
    body:
      "If the app still shows Confirm your email, it signs you in on its own once your email " +
      "is confirmed. If you closed the app, open it and sign in with your email and password.",
  },
  expired: {
    title: "This link has expired",
    body:
      "It was already used or is too old. Open AutoCoach and sign in with your email and " +
      "password. If your email still needs confirming, tap Resend confirmation there.",
  },
  failed: {
    title: "We couldn't confirm your email",
    body:
      "The link didn't work. Open AutoCoach and sign in with your email and password. If your " +
      "email still needs confirming, tap Resend confirmation there.",
  },
};

/** The outcome of the confirmation link, read from the URL the scrub script left. */
export default function ConfirmationMessage() {
  // The root layout's scrub script already removed the code, tokens and error
  // text before any app script ran; only `?outcome=` can be left. Rendered
  // client-only (see page.tsx), so `window` is always there.
  const [result] = useState<EmailConfirmationResult>(() =>
    readEmailConfirmation(window.location.search),
  );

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
