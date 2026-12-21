"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { createBrowserClient } from "@/lib/supabase/client";
import { FORGOT_PASSWORD_PATH, readRecoveryLink, saveNewPassword } from "@/lib/passwordRecovery";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function ResetPasswordPage() {
  const router = useRouter();
  const [state, setState] = useState<"checking" | "invalid" | "form" | "saving" | "saved">("checking");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const initialization = useRef<Promise<boolean> | null>(null);

  useEffect(() => {
    let active = true;
    // Share one verification across Strict Mode effect replay: tokens are single-use.
    initialization.current ??= (async () => {
      const url = new URL(window.location.href);
      const link = readRecoveryLink(url.href);
      if (link.kind === "invalid") return false;
      const client = createBrowserClient();
      if (link.kind === "token_hash") {
        const { data, error } = await client.auth.verifyOtp({ type: "recovery", token_hash: link.tokenHash });
        return !error && !!data.session;
      }
      // Subscribe before getSession waits for the browser client's automatic PKCE exchange.
      let recovered = false;
      const { data: { subscription } } = client.auth.onAuthStateChange((event) => {
        if (event === "PASSWORD_RECOVERY") recovered = true;
      });
      try {
        const { data, error } = await client.auth.getSession();
        // A failed code exchange must not fall back to an unrelated existing session.
        return !error && !!data.session && (!url.searchParams.has("code") || recovered);
      } finally { subscription.unsubscribe(); }
    })().catch(() => false);
    initialization.current.then((valid) => {
      if (!active) return;
      window.history.replaceState(null, "", window.location.pathname);
      setState(valid ? "form" : "invalid");
    });
    return () => { active = false; };
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (state !== "form") return;
    if (password.length < 8) { setError("At least 8 characters"); return; }
    if (password !== confirm) { setError("Passwords do not match"); return; }
    setError("");
    setState("saving");
    const result = await saveNewPassword(createBrowserClient(), password);
    if (!result.ok) {
      setState(result.invalidLink ? "invalid" : "form");
      setError(result.message);
      return;
    }
    setState("saved");
    router.replace("/dashboard");
    router.refresh();
  }

  if (state === "checking") return <p role="status">Checking reset link…</p>;
  if (state === "invalid") return (
    <div>
      <h1 className="font-display text-[28px] font-medium text-[var(--fg-primary)] mb-7">This reset link has expired or was already used</h1>
      <Link href={FORGOT_PASSWORD_PATH} className="text-[16px] text-[var(--accent-text)] underline">Send a new link</Link>
    </div>
  );
  if (state === "saved") return <p role="status">Password saved. Opening your dashboard…</p>;

  return (
    <div>
      <h1 className="font-display text-[28px] font-medium text-[var(--fg-primary)] mb-7">Set a new password</h1>
      <form onSubmit={onSubmit} className="space-y-5">
        <div className="space-y-1.5">
          <Label htmlFor="new-password">New password</Label>
          <Input id="new-password" type={showPassword ? "text" : "password"} autoComplete="new-password" minLength={8} required value={password} onChange={(event) => setPassword(event.target.value)} disabled={state === "saving"} aria-describedby="password-help" />
          <p id="password-help" className="text-[14px] text-[var(--fg-secondary)]">At least 8 characters</p>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="confirm-password">Confirm password</Label>
          <Input id="confirm-password" type={showPassword ? "text" : "password"} autoComplete="new-password" minLength={8} required value={confirm} onChange={(event) => setConfirm(event.target.value)} disabled={state === "saving"} aria-invalid={!!error} aria-describedby={error ? "save-error" : undefined} />
        </div>
        <Button type="button" variant="ghost" onClick={() => setShowPassword((show) => !show)} aria-pressed={showPassword} disabled={state === "saving"}>{showPassword ? "Hide passwords" : "Show passwords"}</Button>
        {error && <p id="save-error" role="alert" className="text-[14px] text-[var(--danger)]">{error}</p>}
        <Button type="submit" block disabled={state === "saving"}>{state === "saving" ? "Saving password…" : "Save password"}</Button>
      </form>
    </div>
  );
}
