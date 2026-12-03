"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { type EmailConfirmationResult, readEmailConfirmation } from "@/lib/emailConfirmation";

/** The outcome of the confirmation link, read from the redirect URL. */
export default function ConfirmationMessage() {
  // Read once, before the effect below wipes the URL. Rendered client-only
  // (see page.tsx), so `window` is always there.
  const [result] = useState<EmailConfirmationResult>(() =>
    readEmailConfirmation(window.location.search, window.location.hash),
  );

  useEffect(() => {
    // Drop the one-time code and error details from the address bar and history.
    window.history.replaceState(null, "", window.location.pathname);
  }, []);

  if (result.kind === "confirmed") {
    return (
      <div>
        <h1 className="font-display text-[32px] font-medium leading-tight tracking-[-0.02em] text-[var(--fg-primary)]">
          Email confirmed
        </h1>
        <p className="mt-3 text-[18px] leading-relaxed text-[var(--fg-secondary)]">
          Go back to the AutoCoach app. It signs you in on its own; if it doesn&apos;t, tap{" "}
          <span className="font-medium text-[var(--fg-primary)]">I&apos;ve confirmed, continue</span>.
        </p>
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

  return (
    <div role="alert">
      <h1 className="font-display text-[32px] font-medium leading-tight tracking-[-0.02em] text-[var(--fg-primary)]">
        {result.kind === "expired" ? "This link has expired" : "We couldn't confirm your email"}
      </h1>
      <p className="mt-3 text-[18px] leading-relaxed text-[var(--fg-secondary)]">
        {result.kind === "expired"
          ? "It was already used or is too old. If you confirmed already, just sign in. Otherwise open the AutoCoach app and tap Resend confirmation for a new link."
          : `${result.message} Open the AutoCoach app and tap Resend confirmation for a new link.`}
      </p>
      <p className="mt-8 text-[15px] text-[var(--fg-secondary)]">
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
