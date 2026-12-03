"use client";

import dynamic from "next/dynamic";

/**
 * Where the sign-up confirmation email's link lands (#88). The iOS app passes
 * this URL as the redirect; Supabase has already confirmed the address by the
 * time the browser gets here. The page says so and sends the person back to the
 * app, which signs them in on its own when it comes to the foreground.
 *
 * The outcome lives in the URL fragment, which never reaches the server, so the
 * message renders in the browser only.
 */
const ConfirmationMessage = dynamic(() => import("./ConfirmationMessage"), {
  ssr: false,
  loading: () => <div className="min-h-[220px]" aria-busy="true" />,
});

export default function EmailConfirmedPage() {
  return <ConfirmationMessage />;
}
