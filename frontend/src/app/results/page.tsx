"use client";

import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  Loader2,
  Minus,
  RotateCcw,
  XCircle,
} from "lucide-react";

import { useLateVerdict, useSession } from "@/hooks/useQuiz";
import { useDocument } from "@/hooks/useDocuments";
import { createBrowserClient } from "@/lib/supabase/client";
import { getErrorMessage } from "@/lib/api";
import { analytics } from "@/lib/analytics";
import { isAwaitingGrade } from "@/lib/lateVerdict";
import type { SessionQuestionDetail } from "@/lib/types";
import { cn } from "@/lib/utils";

import {
  AppShell,
  PageContainer,
  Section,
} from "@/components/layout/AppShell";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/Skeleton";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import { Badge } from "@/components/ui/badge";
import { ScoreGauge } from "@/components/primitives-acx/ScoreGauge";
import { Confetti } from "@/components/primitives-acx/Confetti";
import { Explanation } from "@/components/primitives-acx/WhyInset";

type Grade = {
  label: string;
  variant: "success" | "accent" | "warning" | "danger";
};

function gradeFor(score: number): Grade {
  if (score >= 85) return { label: "Strong", variant: "success" };
  if (score >= 70) return { label: "Solid pass", variant: "accent" };
  if (score >= 50) return { label: "Almost there", variant: "warning" };
  return { label: "Needs work", variant: "danger" };
}

function ResultsContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const sessionId = searchParams.get("session_id") ?? searchParams.get("id");

  const { session, loading, error: sessionError, mutate } = useSession(sessionId);
  const lateVerdict = useLateVerdict(session, mutate);
  const scoreIsFinal = lateVerdict === "none";
  const { document } = useDocument(session?.document_id ?? null);
  const completionTracked = useRef<Set<string>>(new Set());

  // Auth guard
  useEffect(() => {
    const supabase = createBrowserClient();
    supabase.auth.getSession().then(({ data: { session: s } }) => {
      if (!s) router.replace("/login");
    });
  }, [router]);

  useEffect(() => {
    if (!sessionId) router.replace("/dashboard");
  }, [sessionId, router]);

  const questions = useMemo(() => session?.questions ?? [], [session?.questions]);
  const total = questions.length || (session?.total_questions ?? 0);
  const correct =
    questions.length > 0
      ? questions.filter((q) => q.is_correct === true).length
      : (session?.correct_answers ?? 0);
  // Only explicitly-graded misses count as wrong; is_correct === null means
  // the async verdict hasn't landed — ungraded, not missed.
  const wrong =
    questions.length > 0
      ? questions.filter((q) => q.is_correct === false).length
      : total - correct;
  const scorePercent = total > 0 ? Math.round((correct / total) * 100) : 0;
  const grade = gradeFor(scorePercent);

  const perQuestion = useMemo(
    () => questions.map((q) => q.is_correct === true),
    [questions],
  );

  // Track completed event once
  useEffect(() => {
    if (
      total > 0 &&
      scoreIsFinal &&
      session?.status === "completed" &&
      sessionId &&
      !completionTracked.current.has(sessionId)
    ) {
      analytics.capture("quiz_session_completed", {
        session_id: sessionId,
        score_percent: scorePercent,
        total_questions: total,
        correct_answers: correct,
      });
      completionTracked.current.add(sessionId);
    }
  }, [scorePercent, scoreIsFinal, total, correct, session?.status, sessionId]);

  if (loading) {
    return (
      <AppShell title="Results" showBack backHref="/dashboard">
        <PageContainer size="lg">
          <Section className="mt-2">
            <div className="flex flex-col items-center gap-4 py-8">
              <Skeleton className="h-32 w-72" />
              <Skeleton className="h-6 w-40" />
            </div>
          </Section>
        </PageContainer>
      </AppShell>
    );
  }

  if (!session) {
    return (
      <AppShell title="Results" showBack backHref="/dashboard">
        <PageContainer size="lg">
          <Section className="mt-2">
            <div className="border-2 border-[var(--danger)] bg-[var(--bg-base)] p-6 text-center">
              <p className="text-[14px] text-[var(--danger)] mb-3">
                {sessionError ? getErrorMessage(sessionError) : "Session not found"}
              </p>
              <Button asChild variant="secondary">
                <Link href="/dashboard">
                  <ArrowLeft className="h-3.5 w-3.5" />
                  Back to dashboard
                </Link>
              </Button>
            </div>
          </Section>
        </PageContainer>
      </AppShell>
    );
  }

  return (
    <AppShell
      title={document?.ai_title ?? document?.filename ?? "Session"}
      showBack
      backHref="/dashboard"
    >
      {scoreIsFinal && <Confetti score={scorePercent} />}
      <PageContainer size="lg">
        {/* Hero score */}
        <Section className="mt-2">
          <div
            aria-live="polite"
            className="flex min-h-[320px] flex-col items-center justify-center text-center"
          >
            {scoreIsFinal ? (
              <>
                <p className="kicker mb-3">Final score</p>
                <ScoreGauge score={scorePercent} perQuestion={perQuestion} size="lg" />
                <Badge variant={grade.variant} className="mt-4">
                  {grade.label}
                </Badge>
              </>
            ) : (
              <>
                <h2 className="display text-[28px] text-[var(--fg-primary)]">
                  {lateVerdict === "overdue"
                    ? "One answer isn't graded yet"
                    : "Still grading one answer"}
                </h2>
                <p className="mt-3 max-w-[44ch] text-[16px] text-[var(--fg-secondary)]">
                  {lateVerdict === "overdue"
                    ? "Grading is taking longer than usual. Your answer is saved. Reload this page later to see your final score."
                    : "Your final score will appear here when it's done. You don't need to reload."}
                </p>
              </>
            )}
          </div>
        </Section>

        {/* Ledger */}
        <Section>
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-px bg-[var(--line-subtle)] border border-[var(--line-subtle)] rounded-md overflow-hidden">
            <Stat label="Correct" value={correct} />
            <Stat label="Wrong" value={wrong} />
            <Stat label="Total" value={total} />
            <Stat label="Accuracy" value={scoreIsFinal ? `${scorePercent}%` : "–"} />
            <Stat label="XP" value={`+${correct * 10}`} accent />
          </div>
        </Section>

        {/* Action buttons */}
        <Section>
          <div className="flex flex-col sm:flex-row gap-2 justify-center">
            <Button asChild size="lg">
              <Link href={`/dashboard/${session.document_id}`}>
                <RotateCcw className="h-3.5 w-3.5" />
                Try again
              </Link>
            </Button>
            <Button asChild variant="secondary" size="lg">
              <Link href={`/dashboard/${session.document_id}`}>
                <ArrowLeft className="h-3.5 w-3.5" />
                Back to document
              </Link>
            </Button>
          </div>
        </Section>

        {/* Review */}
        {questions.length > 0 && (
          <Section>
            <h2 className="kicker mb-4">Review</h2>
            <Tabs defaultValue="all">
              <TabsList>
                <TabsTrigger value="all" count={total}>
                  All
                </TabsTrigger>
                <TabsTrigger value="correct" count={correct}>
                  Correct
                </TabsTrigger>
                <TabsTrigger value="wrong" count={wrong}>
                  Wrong
                </TabsTrigger>
              </TabsList>
              <TabsContent value="all">
                <ReviewList items={questions} />
              </TabsContent>
              <TabsContent value="correct">
                <ReviewList items={questions.filter((q) => q.is_correct === true)} />
              </TabsContent>
              <TabsContent value="wrong">
                {/* Ungraded (is_correct === null) answers are excluded — they
                    were not missed, their verdict just hasn't landed. */}
                <ReviewList items={questions.filter((q) => q.is_correct === false)} />
              </TabsContent>
            </Tabs>
          </Section>
        )}
      </PageContainer>
    </AppShell>
  );
}

function Stat({
  label,
  value,
  accent,
}: {
  label: string;
  value: string | number;
  accent?: boolean;
}) {
  return (
    <div className="bg-[var(--bg-base)] p-4 flex flex-col gap-1">
      <span className="font-mono text-[10.5px] uppercase tracking-[0.08em] text-[var(--fg-tertiary)]">
        {label}
      </span>
      <span
        className={cn(
          "font-mono text-[24px] tabular-nums tracking-[-0.02em]",
          accent ? "text-[var(--accent-text)]" : "text-[var(--fg-primary)]",
        )}
      >
        {value}
      </span>
    </div>
  );
}

function ReviewList({ items }: { items: SessionQuestionDetail[] }) {
  if (items.length === 0) {
    return (
      <div className="p-8 rounded-md border border-dashed border-[var(--line-default)] text-center text-[13px] text-[var(--fg-tertiary)]">
        No questions in this view.
      </div>
    );
  }
  return (
    <div className="divide-y divide-[var(--line-subtle)] border border-[var(--line-subtle)] rounded-md overflow-hidden">
      {items.map((q) => (
        <ReviewRow key={q.question_id} q={q} />
      ))}
    </div>
  );
}

function ReviewRow({ q }: { q: SessionQuestionDetail }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="w-full flex items-start gap-3 p-4 text-left transition-colors hover:bg-[var(--bg-surface)]"
      >
        <span
          className={cn(
            "shrink-0 grid place-items-center h-6 w-6",
            q.is_correct === true && "text-[var(--accent-text)]",
            q.is_correct === false && "text-[var(--danger)]",
            q.is_correct === null && "text-[var(--fg-tertiary)]",
          )}
        >
          {q.is_correct === true ? (
            <CheckCircle2 className="h-3.5 w-3.5" />
          ) : q.is_correct === false ? (
            <XCircle className="h-3.5 w-3.5" />
          ) : isAwaitingGrade(q) ? (
            // Verdict still pending (async grading) — ungraded, not missed.
            <Loader2 className="h-3.5 w-3.5" />
          ) : (
            <Minus className="h-3.5 w-3.5" />
          )}
        </span>
        <div className="flex-1 min-w-0">
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-[11px] tabular-nums text-[var(--fg-tertiary)]">
              Q{String(q.question_number).padStart(2, "0")}
            </span>
            <span className="text-[14px] text-[var(--fg-primary)] truncate">
              {q.question_text}
            </span>
          </div>
          {q.is_correct === null && (
            <span className="block text-[13px] text-[var(--fg-secondary)]">
              {isAwaitingGrade(q) ? "Not graded yet" : "Not answered"}
            </span>
          )}
        </div>
        <ChevronDown
          className={cn(
            "h-3.5 w-3.5 text-[var(--fg-tertiary)] transition-transform shrink-0",
            open && "rotate-180",
          )}
        />
      </button>
      {open && (
        <div className="px-4 pb-4 pt-0 space-y-3 anim-step-in">
          {q.user_answer && (
            <div>
              <span className="block font-mono text-[10.5px] uppercase tracking-[0.12em] text-[var(--fg-tertiary)] mb-1">
                You said
              </span>
              <p
                className={cn(
                  "text-[13px] text-[var(--fg-secondary)]",
                  // Strike through only confirmed misses — never ungraded.
                  q.is_correct === false &&
                    "line-through decoration-[var(--line-default)]",
                )}
              >
                {q.user_answer}
              </p>
            </div>
          )}
          {q.is_correct === null && (
            <p className="text-[14px] text-[var(--fg-secondary)]">
              {isAwaitingGrade(q)
                ? "The correct answer shows here once your answer is graded."
                : "You didn't answer this question, so its answer stays hidden."}
            </p>
          )}
          {q.is_correct !== null && q.correct_answer && (
            <div>
              <span className="block font-mono text-[10.5px] uppercase tracking-[0.12em] text-[var(--fg-tertiary)] mb-1">
                Correct answer
              </span>
              <p className="text-[13px] font-medium text-[var(--fg-primary)]">
                {q.correct_answer}
              </p>
            </div>
          )}
          {q.is_correct !== null && q.explanation && <Explanation text={q.explanation} />}
        </div>
      )}
    </div>
  );
}

export default function ResultsPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen grid place-items-center bg-[var(--bg-base)]">
          <Loader2 className="h-5 w-5 animate-spin text-[var(--fg-tertiary)]" />
        </div>
      }
    >
      <ResultsContent />
    </Suspense>
  );
}
