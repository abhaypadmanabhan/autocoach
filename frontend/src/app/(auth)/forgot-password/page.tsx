"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { createBrowserClient } from "@/lib/supabase/client";
import { loginSchema } from "@/lib/validation/auth";
import { requestPasswordReset } from "@/lib/passwordRecovery";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent">("idle");
  const [error, setError] = useState("");

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (state === "sending") return;
    const parsed = loginSchema.shape.email.safeParse(email.trim());
    if (!parsed.success) { setError("Please enter a valid email address"); return; }
    setError("");
    setState("sending");
    const result = await requestPasswordReset(createBrowserClient(), parsed.data, window.location.origin);
    setState(result === "sent" ? "sent" : "idle");
    if (result === "rate_limited") setError("Too many requests. Please wait a few minutes and try again.");
    if (result === "failed") setError("Could not send the link. Check your connection and try again.");
  }

  return (
    <div>
      <h1 className="font-display text-[28px] font-medium text-[var(--fg-primary)] mb-7">Forgot password?</h1>
      {state === "sent" ? (
        <p role="status" className="text-[16px] text-[var(--fg-secondary)]">If that email has an account, we sent a link. Check your inbox.</p>
      ) : (
        <form onSubmit={onSubmit} className="space-y-5">
          <div className="space-y-1.5">
            <Label htmlFor="email">Email</Label>
            <Input id="email" type="email" autoComplete="email" required value={email} onChange={(event) => setEmail(event.target.value)} disabled={state === "sending"} aria-invalid={!!error} aria-describedby={error ? "reset-error" : undefined} />
          </div>
          {error && <p id="reset-error" role="alert" className="text-[14px] text-[var(--danger)]">{error}</p>}
          <Button type="submit" block disabled={state === "sending"}>{state === "sending" ? "Sending link…" : "Send reset link"}</Button>
        </form>
      )}
      <Link href="/login" className="mt-7 inline-block text-[14px] text-[var(--accent-text)] underline">Back to sign in</Link>
    </div>
  );
}
