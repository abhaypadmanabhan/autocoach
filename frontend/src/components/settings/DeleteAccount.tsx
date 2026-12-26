"use client";

import { useState, type FormEvent } from "react";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { deleteAccount, deleteFailureMessage } from "@/lib/account";
import { createBrowserClient } from "@/lib/supabase/client";
import { setUploadConsent } from "@/lib/uploadConsent";

export function DeleteAccount({ userId }: { userId: string | null }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const confirmed = typed.trim() === "DELETE";

  const onOpenChange = (next: boolean) => {
    if (deleting) return;
    setOpen(next);
    setTyped("");
    setFailure(null);
  };

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!confirmed || deleting) return;
    setDeleting(true);
    setFailure(null);
    try {
      const nextPage = await deleteAccount(createBrowserClient());
      setUploadConsent(userId, false);
      // A full page load, so nothing of the deleted account stays in memory.
      window.location.replace(nextPage);
    } catch (error) {
      setFailure(deleteFailureMessage(error));
      setDeleting(false);
    }
  };

  return (
    <div className="flex items-center justify-between gap-4 border-2 border-[var(--danger)] p-4">
      <div>
        <p className="text-[14px] font-medium text-[var(--danger)]">Delete account</p>
        <p className="mt-0.5 text-[13px] text-[var(--fg-secondary)]">
          Remove your account and everything in it, for good.
        </p>
      </div>
      <AlertDialog open={open} onOpenChange={onOpenChange}>
        <AlertDialogTrigger asChild>
          <Button variant="destructive">Delete account</Button>
        </AlertDialogTrigger>
        <AlertDialogContent>
          <form onSubmit={onSubmit} className="grid gap-4">
            <AlertDialogHeader>
              <AlertDialogTitle>Delete your account?</AlertDialogTitle>
              <AlertDialogDescription className="text-[15px]">
                This removes everything below and can&apos;t be undone. Export your data first if you want a copy.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <ul className="list-disc space-y-1 pl-5 text-[15px] text-[var(--fg-primary)]">
              <li>Your documents and the files you uploaded</li>
              <li>Your questions and answers</li>
              <li>Your progress and XP</li>
              <li>The account itself, including your sign-in</li>
            </ul>
            <div className="space-y-2">
              <Label htmlFor="confirm-delete">Type DELETE to confirm</Label>
              <Input
                id="confirm-delete"
                value={typed}
                onChange={(event) => setTyped(event.target.value)}
                autoComplete="off"
                autoCapitalize="characters"
                spellCheck={false}
                disabled={deleting}
              />
            </div>
            {failure && (
              <p role="alert" className="text-[14px] text-[var(--danger)]">
                {failure}
              </p>
            )}
            <AlertDialogFooter>
              <AlertDialogCancel type="button" disabled={deleting}>
                Keep my account
              </AlertDialogCancel>
              <Button type="submit" variant="destructive" disabled={!confirmed || deleting}>
                {deleting ? "Deleting" : "Delete account"}
              </Button>
            </AlertDialogFooter>
          </form>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
