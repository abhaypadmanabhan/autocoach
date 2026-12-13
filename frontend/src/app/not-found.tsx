import Link from "next/link";

import { BrandMark } from "@/components/primitives-acx/BrandMark";
import { Button } from "@/components/ui/button";

export const metadata = {
  title: "Page not found — AutoCoach",
};

export default function NotFound() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--bg-base)] px-6 py-16 text-[var(--fg-primary)]">
      <div className="flex w-full max-w-[560px] flex-col items-center text-center">
        <Link href="/" className="mb-12 flex items-center gap-2.5">
          <BrandMark size={24} />
          <span className="font-display text-[15px] font-semibold uppercase tracking-[-0.01em]">
            AutoCoach
          </span>
        </Link>
        <h1 className="font-display text-4xl font-semibold leading-tight tracking-tight">
          This page isn&apos;t here.
        </h1>
        <p className="mt-6 text-lg leading-relaxed text-[var(--fg-secondary)]">
          The link may be old or mistyped. Your documents and quizzes are safe.
        </p>
        <div className="mt-8 flex w-full flex-col gap-4 sm:w-auto sm:flex-row">
          <Button size="xl" className="text-[15px]" asChild>
            <Link href="/dashboard">Go to your dashboard</Link>
          </Button>
          <Button variant="outline" size="xl" className="text-[15px]" asChild>
            <Link href="/">Back to home</Link>
          </Button>
        </div>
      </div>
    </main>
  );
}
