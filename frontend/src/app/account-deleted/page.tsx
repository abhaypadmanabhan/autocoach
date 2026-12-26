import type { Metadata } from "next";
import Link from "next/link";

import { BrandMark } from "@/components/primitives-acx/BrandMark";
import { Button } from "@/components/ui/button";

export const metadata: Metadata = {
  title: "Account deleted — AutoCoach",
  robots: { index: false },
};

export default async function AccountDeletedPage({
  searchParams,
}: {
  searchParams: Promise<{ status?: string | string[] }>;
}) {
  const pending = (await searchParams).status === "pending";
  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--bg-base)] px-6 py-16 text-[var(--fg-primary)]">
      <div className="w-full max-w-[560px]">
        <Link href="/" className="mb-8 flex items-center gap-2.5">
          <BrandMark size={24} />
          <span className="font-display text-[15px] font-semibold uppercase tracking-[-0.01em]">AutoCoach</span>
        </Link>
        <h1 className="font-display text-4xl font-semibold leading-tight tracking-tight">
          {pending ? "Your account is closed" : "Your account is deleted"}
        </h1>
        <p className="mt-4 text-lg leading-relaxed text-[var(--fg-secondary)]">
          {pending
            ? "Your account is closed and sign-in is off. We are still removing some stored files and will keep retrying."
            : "Your documents, questions, answers and progress are gone, and you are signed out."}
        </p>
        <Button variant="outline" size="xl" className="mt-8 text-[15px]" asChild>
          <Link href="/">Back to home</Link>
        </Button>
      </div>
    </main>
  );
}
