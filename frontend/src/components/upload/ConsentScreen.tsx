"use client";

import { useEffect, useRef } from "react";

import { Button } from "@/components/ui/button";
import { AI_PROMISE, DATA_COMPANIES } from "@/lib/dataCompanies";

/** Asked before a student's first upload, and again when the server has no record of an answer. */
export function ConsentScreen({
  file,
  reason,
  onAgree,
  onBack,
}: {
  file: Pick<File, "name" | "size">;
  reason: string | null;
  onAgree: () => void;
  onBack: () => void;
}) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => headingRef.current?.focus(), []);

  return (
    <div className="mt-2 max-w-[60ch]">
      <h1
        ref={headingRef}
        tabIndex={-1}
        className="font-display uppercase text-[28px] sm:text-[36px] leading-[1.1] font-medium tracking-[-0.02em] text-[var(--fg-primary)] outline-none"
      >
        Your file goes to outside AI companies
      </h1>
      {reason && (
        <p role="alert" className="mt-4 border-2 border-[var(--danger)] p-4 text-[15px] text-[var(--fg-primary)]">
          {reason}
        </p>
      )}
      <p className="mt-4 text-[16px] leading-[1.6] text-[var(--fg-secondary)]">
        To make your questions, AutoCoach sends the text of{" "}
        <strong className="break-words font-medium text-[var(--fg-primary)]">{file.name}</strong> to
        outside AI companies. {AI_PROMISE}
      </p>

      <h2 className="mt-6 text-[16px] font-medium text-[var(--fg-primary)]">Who gets your file or its text</h2>
      <ul className="mt-2 list-none space-y-2 p-0 text-[15px] leading-[1.6] text-[var(--fg-secondary)]">
        {DATA_COMPANIES.filter((company) => company.getsUploads).map((company) => (
          <li key={company.name}>
            <strong className="font-medium text-[var(--fg-primary)]">{company.name}</strong> {company.handles}
          </li>
        ))}
      </ul>
      <p className="mt-4 text-[15px] text-[var(--fg-secondary)]">
        <a
          href="/privacy"
          target="_blank"
          rel="noopener"
          className="text-[var(--accent-text)] underline underline-offset-4 hover:text-[var(--ink)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ink)]"
        >
          Read the privacy page (opens in a new tab)
        </a>
      </p>

      <div className="mt-6 flex flex-wrap gap-4">
        <Button size="xl" className="text-[15px]" onClick={onAgree}>
          Agree and upload
        </Button>
        <Button size="xl" variant="outline" className="text-[15px]" onClick={onBack}>
          Go back
        </Button>
      </div>
    </div>
  );
}
