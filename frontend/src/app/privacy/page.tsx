import type { Metadata } from "next";
import Link from "next/link";

import { AI_PROMISE, DATA_COMPANIES } from "@/lib/dataCompanies";

export const metadata: Metadata = {
  title: "Privacy Policy — AutoCoach",
  description: "How AutoCoach collects, uses, and protects your data.",
};

const LAST_UPDATED = "December 25, 2026";
const CONTACT_EMAIL = "abhaypadmanabhan98@gmail.com";

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="border-t border-[var(--line-default)] pt-8 pb-10">
      <p className="kicker mb-2">
        {title.toUpperCase()}
      </p>
      <div className="space-y-4 text-[14px] leading-relaxed text-[var(--fg-secondary)] [&_strong]:text-[var(--fg-primary)] [&_ul]:list-disc [&_ul]:pl-5 [&_ul]:space-y-1.5">
        {children}
      </div>
    </section>
  );
}

export default function PrivacyPolicyPage() {
  return (
    <div className="min-h-screen bg-[var(--bg-base)] text-[var(--fg-primary)]">
      <main className="mx-auto max-w-[720px] px-6 py-16">
        <p className="kicker mb-3">LEGAL / PRIVACY</p>
        <h1 className="font-display uppercase text-[32px] font-medium tracking-[-0.02em]">
          Privacy Policy
        </h1>
        <p className="mt-2 font-mono text-[12px] text-[var(--fg-tertiary)]">
          Last updated: {LAST_UPDATED}
        </p>

        <p className="mt-8 mb-10 text-[14px] leading-relaxed text-[var(--fg-secondary)]">
          AutoCoach (&ldquo;we&rdquo;, &ldquo;us&rdquo;) is an AI-powered study tool that turns
          documents you upload into interactive quizzes. This policy explains what data we collect,
          how we use it, and the choices you have. By using AutoCoach you agree to this policy.
        </p>

        <Section title="Data we collect">
          <ul>
            <li>
              <strong>Account data.</strong> Your email address, name, and password (stored as a
              hash) via our authentication provider, Supabase. We also keep when you confirmed that
              you are 18 or older, and when you agreed to send files to outside AI companies.
            </li>
            <li>
              <strong>Uploaded documents.</strong> PDF and PPTX files you upload, the text extracted
              from them, AI-generated titles and concept lists, and vector embeddings derived from
              that text.
            </li>
            <li>
              <strong>Study activity.</strong> Quiz sessions, questions, your answers, correctness,
              mastery scores, XP, and daily usage counts.
            </li>
            <li>
              <strong>Usage analytics.</strong> Product events (e.g. &ldquo;document uploaded&rdquo;,
              &ldquo;quiz started&rdquo;) collected via PostHog and linked to your account ID. We strip emails, tokens, and
              document content from analytics events before they are sent.
            </li>
          </ul>
        </Section>

        <Section title="How we use your data">
          <ul>
            <li>To generate quizzes, evaluate answers, and adapt question difficulty to you.</li>
            <li>To enforce fair-use limits (daily quotas, file size limits).</li>
            <li>To understand product usage and fix problems.</li>
            <li>We do <strong>not</strong> sell your personal data or use it for advertising.</li>
          </ul>
        </Section>

        <Section title="Companies that handle your data">
          <p>These companies process data for us so that AutoCoach works:</p>
          <ul>
            {DATA_COMPANIES.map((company) => (
              <li key={company.name}>
                <strong>{company.name}</strong> {company.handles}
              </li>
            ))}
          </ul>
          <p>
            {AI_PROMISE} We send this data only to AI hosts that have agreed to that, and we rely on
            their agreements.
          </p>
        </Section>

        <Section title="Export, deletion & retention">
          <ul>
            <li>
              <strong>Export.</strong> In Settings, &ldquo;Export my data&rdquo; downloads your
              account details, documents list, quizzes, answers and progress as one file.
            </li>
            <li>
              <strong>Delete a document.</strong> This removes the file, its extracted text, and its
              entries in the search index.
            </li>
            <li>
              <strong>Delete your account.</strong> In Settings, &ldquo;Delete account&rdquo; removes
              your documents, files, search index entries, questions, answers, progress and your
              sign-in. If one part fails, your account is still closed and we keep retrying until it
              is done. We keep your account number and the time it was deleted, with nothing else,
              so that old sign-ins stay refused. Usage events already sent to PostHog, error
              reports already sent to Sentry and records of AI calls already sent to Langfuse are
              not removed by this.
            </li>
            <li>We keep account and study data for as long as your account exists.</li>
          </ul>
        </Section>

        <Section title="Your rights">
          <p>
            Depending on where you live (e.g. GDPR in the EU/UK, CCPA in California), you may have
            the right to access, correct, export, or delete your personal data, and to object to or
            restrict certain processing. You can export and delete your data yourself in Settings. For
            anything else, email{" "}
            <a className="text-[var(--accent-text)]" href={`mailto:${CONTACT_EMAIL}`}>
              {CONTACT_EMAIL}
            </a>
            .
          </p>
        </Section>

        <Section title="Security">
          <p>
            Data is encrypted in transit (TLS) and at rest by our infrastructure providers. Access
            to your documents and study data is scoped to your account. No method of storage is
            100% secure; we cannot guarantee absolute security.
          </p>
        </Section>

        <Section title="Age">
          <p>AutoCoach is for people who are 18 or older. You confirm this when you sign up.</p>
        </Section>

        <Section title="Changes & contact">
          <p>
            We may update this policy and will revise the date above when we do. Material changes
            will be announced in the app. Questions:{" "}
            <a className="text-[var(--accent-text)]" href={`mailto:${CONTACT_EMAIL}`}>
              {CONTACT_EMAIL}
            </a>
            .
          </p>
        </Section>

        <div className="border-t border-[var(--line-default)] pt-8 flex items-center justify-between">
          <Link
            href="/"
            className="font-mono text-[12px] uppercase tracking-[0.08em] text-[var(--accent-text)] hover:text-[var(--ink)]"
          >
            ← AutoCoach
          </Link>
          <Link
            href="/terms"
            className="font-mono text-[12px] uppercase tracking-[0.08em] text-[var(--accent-text)] hover:text-[var(--ink)]"
          >
            Terms of Service →
          </Link>
        </div>
      </main>
    </div>
  );
}
