"use client";

import dynamic from "next/dynamic";

/**
 * Where the sign-up confirmation email's link lands (#88). The iOS app passes
 * this URL as the redirect. The page sends the person back to the app, which
 * signs them in on its own when it comes to the foreground.
 *
 * The root layout's scrub script (`CONFIRMATION_URL_SCRUB_SCRIPT`) reduces the
 * URL to `?outcome=` before any app script runs, so the message renders in the
 * browser only.
 */
const ConfirmationMessage = dynamic(() => import("./ConfirmationMessage"), {
  ssr: false,
  loading: () => <div className="min-h-[220px]" aria-busy="true" />,
});

export default function EmailConfirmedPage() {
  return <ConfirmationMessage />;
}
