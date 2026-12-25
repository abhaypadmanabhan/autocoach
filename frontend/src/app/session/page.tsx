"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  CircleDashed,
  Loader2,
  XCircle,
} from "lucide-react";

import {
  useSession,
  useSubmitAnswer,
  useCurrentQuestion,
  useNextQuestion,
} from "@/hooks/useQuiz";
import { useDocument } from "@/hooks/useDocuments";
import { createBrowserClient } from "@/lib/supabase/client";
import { getErrorMessage } from "@/lib/api";
import { analytics } from "@/lib/analytics";
import { cn } from "@/lib/utils";
import { resolveCorrectOptionIndex } from "@/lib/correctOption";
import { shouldRedirectCompletedSession } from "@/lib/sessionRedirect";
import { shouldShowSessionLoadError } from "@/lib/sessionLoadError";
import {
  LEARNING_TIP_ROTATION_MS,
  LEARNING_TIPS,
  getNextTipIndex,
  getRotatingTip,
} from "@/lib/tips";
import { ToastProvider } from "@/components/ui/Toast";
import type { AnswerResult, CurrentQuestion, QuestionType } from "@/lib/types";

import { TopNav } from "@/components/layout/TopNav";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { ProgressHairline } from "@/components/primitives-acx/ProgressHairline";
import { Kbd } from "@/components/primitives-acx/Kbd";
import { Explanation } from "@/components/primitives-acx/WhyInset";
import { KeyboardHints } from "@/components/primitives-acx/KeyboardHints";

const LETTERS = ["A", "B", "C", "D", "E", "F"] as const;

function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
}

function SessionContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const sessionId = searchParams.get("session_id") ?? searchParams.get("id");
  const isReview = searchParams.get("mode") === "review";
  const timerParam = searchParams.get("t");
  const initialTimer = timerParam ? parseInt(timerParam, 10) : null;

  const {
    session,
    loading: sessionLoading,
    error: sessionError,
    refetch: refetchSession,
  } = useSession(sessionId);
  const {
    question: currentQuestion,
    loading: questionLoading,
    error: questionError,
    refetch: refetchQuestion,
  } = useCurrentQuestion(sessionId);
  const { submitAnswer, submitting, error: submitError } =
    useSubmitAnswer(sessionId);
  const { pollUntilReady } = useNextQuestion(sessionId);
  const { document } = useDocument(session?.document_id ?? null);

  const [answer, setAnswer] = useState("");
  const [showFeedback, setShowFeedback] = useState(false);
  const [feedbackQuestion, setFeedbackQuestion] = useState<CurrentQuestion | null>(null);
  // SWR may publish a new question before refetch resolves. Keep the answered
  // question paired with its feedback until the transition is committed.
  const question = showFeedback ? feedbackQuestion : currentQuestion;
  const [lastResult, setLastResult] = useState<AnswerResult | null>(null);
  // Free-text partial credit: graded "not correct" but some points landed.
  const partlyRight = lastResult?.is_correct === false && lastResult.score === 1;
  const [isComplete, setIsComplete] = useState(false);
  const [inputMethod, setInputMethod] = useState<"click" | "typed" | "voice">(
    "typed",
  );
  const [nextError, setNextError] = useState<string | null>(null);
  const [loadingNext, setLoadingNext] = useState(false);
  const startedTrackedRef = useRef(false);
  const answeredThisVisitRef = useRef<string | null>(null);

  // Timer — init from sessionStorage to handle page refresh mid-session
  const [remaining, setRemaining] = useState<number | null>(() => {
    if (typeof window === "undefined" || !sessionId || !initialTimer) {
      return initialTimer;
    }
    const key = `quiz_timer_start_${sessionId}`;
    let start = sessionStorage.getItem(key);
    if (!start) {
      start = String(Date.now());
      sessionStorage.setItem(key, start);
    }
    const elapsed = Math.floor((Date.now() - parseInt(start, 10)) / 1000);
    return Math.max(0, initialTimer - elapsed);
  });
  const [timerActive, setTimerActive] = useState<boolean>(() => {
    if (typeof window === "undefined" || !sessionId || !initialTimer) return false;
    const key = `quiz_timer_start_${sessionId}`;
    const start = sessionStorage.getItem(key);
    if (!start) return Boolean(initialTimer);
    const elapsed = Math.floor((Date.now() - parseInt(start, 10)) / 1000);
    return initialTimer - elapsed > 0;
  });
  const [timeUp, setTimeUp] = useState<boolean>(() => {
    if (typeof window === "undefined" || !sessionId || !initialTimer) return false;
    const key = `quiz_timer_start_${sessionId}`;
    const start = sessionStorage.getItem(key);
    if (!start) return false;
    const elapsed = Math.floor((Date.now() - parseInt(start, 10)) / 1000);
    return initialTimer - elapsed <= 0;
  });

  useEffect(() => {
    if (!sessionId) {
      router.push("/dashboard");
      return;
    }
    const supabase = createBrowserClient();
    supabase.auth.getSession().then(({ data: { session: s } }) => {
      if (!s) router.push("/login");
    });
  }, [sessionId, router]);

  // Tick timer
  useEffect(() => {
    if (!timerActive || remaining === null || remaining <= 0) return;
    const id = setInterval(() => {
      setRemaining((p) => {
        if (p === null || p <= 1) {
          clearInterval(id);
          setTimerActive(false);
          setTimeUp(true);
          return 0;
        }
        return p - 1;
      });
    }, 1000);
    return () => clearInterval(id);
  }, [timerActive, remaining]);

  // Time-up redirect
  useEffect(() => {
    if (timeUp && sessionId) {
      const t = setTimeout(() => {
        router.push(`/results?session_id=${sessionId}`);
      }, 1800);
      return () => clearTimeout(t);
    }
  }, [timeUp, sessionId, router]);

  // Redirect completed visits, but let an answer submitted here keep its feedback.
  useEffect(() => {
    if (
      shouldRedirectCompletedSession(session?.status, answeredThisVisitRef.current, sessionId) &&
      sessionId
    ) {
      router.replace(`/results?session_id=${sessionId}`);
    }
  }, [session?.status, sessionId, router]);

  // Track quiz_session_started once
  useEffect(() => {
    if (!sessionId || !session || !question || startedTrackedRef.current) return;
    if (question.question_number !== 1) return;
    analytics.capture("quiz_session_started", {
      document_id: session.document_id,
      session_id: sessionId,
      question_id: question.question_id,
    });
    startedTrackedRef.current = true;
  }, [sessionId, session, question]);

  const handleSubmit = useCallback(async () => {
    if (!question || !answer.trim() || timeUp || submitting) return;
    try {
      const trimmed = answer.trim();
      // Session revalidation can mark it completed before submitAnswer returns.
      answeredThisVisitRef.current = sessionId;
      const result = await submitAnswer(question.question_id, trimmed, inputMethod);
      setFeedbackQuestion(question);
      setLastResult(result.result);
      setIsComplete(result.session_complete);
      setShowFeedback(true);
    } catch {
      answeredThisVisitRef.current = null;
      // surfaced via submitError
    }
  }, [answer, inputMethod, question, sessionId, submitAnswer, submitting, timeUp]);

  const handleNext = useCallback(async () => {
    if (!sessionId || loadingNext) return;
    setNextError(null);
    if (isComplete) {
      router.push(`/results?session_id=${sessionId}`);
      return;
    }

    setLoadingNext(true);
    try {
      const result = await pollUntilReady({ waitMs: 5000, maxAttempts: 4 });
      if (result.status === "ended") {
        setIsComplete(true);
        router.push(`/results?session_id=${sessionId}`);
        return;
      }
      if (result.status === "failed") {
        throw new Error(result.message ?? "Couldn't load next question.");
      }
      const nextQuestion = await refetchQuestion();
      // A failed SWR revalidation can resolve with the cached question.
      if (!nextQuestion || nextQuestion.question_id === question?.question_id) {
        throw new Error("Couldn't load the next question. Try again.");
      }
      setShowFeedback(false);
      setAnswer("");
      setLastResult(null);
      setInputMethod("typed");
      setFeedbackQuestion(null);
      await refetchSession();
    } catch {
      // Grading may have completed the session while /next was failing.
      try {
        const s = await refetchSession();
        if (s?.status === "completed") {
          router.push(`/results?session_id=${sessionId}`);
          return;
        }
      } catch {
        // Keep the original error visible even if session refresh also fails.
      }
      setNextError("Couldn't load the next question. Try again.");
    } finally {
      setLoadingNext(false);
    }
  }, [isComplete, loadingNext, pollUntilReady, refetchQuestion, refetchSession, router, sessionId, question]);

  const answerLocked = showFeedback || submitting || timeUp;

  // Keyboard shortcuts
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // Ignore typing in textareas (free text)
      const t = e.target as HTMLElement | null;
      const isTextarea =
        t?.tagName === "TEXTAREA" || (t as HTMLElement)?.isContentEditable;

      if (e.key === "Enter" && !e.shiftKey) {
        if (showFeedback) {
          e.preventDefault();
          if (!loadingNext && !e.repeat) handleNext();
          return;
        }
        if (!isTextarea && answer.trim()) {
          e.preventDefault();
          handleSubmit();
          return;
        }
        if (isTextarea && (e.metaKey || e.ctrlKey)) {
          e.preventDefault();
          handleSubmit();
          return;
        }
      }

      // MCQ A-D / 1-4
      if (
        question?.options &&
        question.options.length > 0 &&
        !isTextarea &&
        !answerLocked
      ) {
        const upper = e.key.toUpperCase();
        const letterIdx = LETTERS.indexOf(upper as (typeof LETTERS)[number]);
        if (letterIdx >= 0 && letterIdx < question.options.length) {
          e.preventDefault();
          setAnswer(question.options[letterIdx]);
          setInputMethod("click");
          return;
        }
        const num = parseInt(e.key, 10);
        if (!isNaN(num) && num >= 1 && num <= question.options.length) {
          e.preventDefault();
          setAnswer(question.options[num - 1]);
          setInputMethod("click");
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [answer, answerLocked, handleNext, handleSubmit, loadingNext, question, showFeedback]);

  const progress = session
    ? (session.answered_questions / session.total_questions) * 100
    : 0;

  const timerStatus =
    remaining === null
      ? null
      : remaining <= 10
        ? "critical"
        : remaining <= 30
          ? "warning"
          : "normal";

  const sessionComplete = !sessionLoading && !question && session?.status === "completed";

  return (
    <div className="min-h-screen flex flex-col bg-[var(--bg-base)] text-[var(--fg-primary)]">
      <TopNav
        showBack
        backHref="/dashboard"
        eyebrow={isReview ? "Smart Review" : (document?.ai_title ?? document?.filename)}
        title={
          session && question
            ? `Question ${question.question_number} of ${session.total_questions}`
            : "Loading"
        }
        showHud
        showSidebarTrigger={false}
        rightContent={
          remaining !== null ? (
            <span
              className={cn(
                "inline-flex items-center gap-1.5 h-[30px] px-3 border font-mono text-[12px] tabular-nums",
                timerStatus === "critical" &&
                  "border-[var(--danger)] text-[var(--danger)]",
                timerStatus === "warning" &&
                  "border-[var(--ink)] text-[var(--ink)]",
                timerStatus === "normal" &&
                  "border-[var(--line-default)] text-[var(--fg-secondary)]",
              )}
            >
              {formatTime(remaining)}
            </span>
          ) : undefined
        }
      />

      <ProgressHairline value={progress} />

      <main className="flex-1 px-4 sm:px-6 py-8 sm:py-10">
        <div
          className={cn(
            "mx-auto transition-[max-width] duration-[240ms]",
            showFeedback ? "max-w-[1040px]" : "max-w-[720px]",
          )}
        >
          {sessionLoading || questionLoading ? (
            <QuizLoadingTips kicker={isReview ? "Smart review" : undefined} />
          ) : shouldShowSessionLoadError({ showFeedback, session, sessionError, question, questionError }) ? (
            <ErrorState
              message={sessionError ?? questionError ?? "Failed to load session"}
              onRetry={() => {
                refetchSession();
                refetchQuestion();
              }}
              onExit={() => router.push("/dashboard")}
            />
          ) : sessionComplete ? (
            <CompletionState sessionId={sessionId!} onView={() => router.push(`/results?session_id=${sessionId}`)} />
          ) : question ? (
            <div
              className={cn(
                "grid gap-6",
                showFeedback ? "lg:grid-cols-[1fr_320px]" : "grid-cols-1",
              )}
            >
              <div className="border-2 border-[var(--ink)] shadow-hard bg-[var(--bg-base)] p-6 sm:p-8">
                <QuestionView
                  question={question}
                  answer={answer}
                  setAnswer={(v, m = "click") => {
                    setAnswer(v);
                    setInputMethod(m);
                  }}
                  showFeedback={showFeedback}
                  correctAnswer={lastResult?.correct_answer}
                  isCorrect={lastResult?.is_correct}
                  disabled={answerLocked}
                />

                {!showFeedback && (
                  <div className="mt-6 flex items-center justify-between">
                    {submitError && (
                      <p className="text-[12px] text-[var(--danger)] flex items-center gap-1.5">
                        <AlertCircle className="h-3 w-3" />
                        {getErrorMessage(submitError)}
                      </p>
                    )}
                    <Button
                      onClick={handleSubmit}
                      disabled={!answer.trim() || submitting || timeUp}
                      size="lg"
                      className="ml-auto"
                    >
                      {submitting ? (
                        <>
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          Submitting
                        </>
                      ) : timeUp ? (
                        "Time's up"
                      ) : (
                        <>
                          Submit
                          <Kbd className="ml-1">↵</Kbd>
                        </>
                      )}
                    </Button>
                  </div>
                )}
              </div>

              {showFeedback && lastResult && (
                <aside className="anim-marg-in space-y-4 lg:pl-2">
                  {lastResult.is_correct === null ? (
                    // Async grading (text_free) still in flight — this is NOT
                    // an incorrect answer: neutral state, no verdict, no XP,
                    // no model answer (the backend withholds it while
                    // pending). The user can move on; grading continues in
                    // the background and counts settle on the results page.
                    <div className="p-4 border border-[var(--line-default)]">
                      <div className="flex items-center gap-2">
                        <Loader2 className="h-4 w-4 animate-spin text-[var(--fg-tertiary)]" />
                        <span className="font-mono text-[11px] uppercase tracking-[0.08em] text-[var(--fg-secondary)]">
                          Still grading…
                        </span>
                      </div>
                      <p className="mt-2 text-[13px] text-[var(--fg-secondary)]">
                        Your answer is saved. You can keep going — the verdict
                        will show up in your results.
                      </p>
                    </div>
                  ) : (
                    <>
                      <div
                        className={cn(
                          "p-4 border",
                          lastResult.is_correct
                            ? "border-[var(--accent)]"
                            : partlyRight
                              ? "border-[var(--ink)]"
                              : "border-[var(--danger)]",
                        )}
                      >
                        <div className="flex items-center gap-2">
                          {lastResult.is_correct ? (
                            <CheckCircle2 className="h-4 w-4 text-[var(--accent-text)]" />
                          ) : partlyRight ? (
                            <CircleDashed className="h-4 w-4 text-[var(--fg-primary)]" />
                          ) : (
                            <XCircle className="h-4 w-4 text-[var(--danger)]" />
                          )}
                          <span
                            className={cn(
                              "font-mono text-[11px] uppercase tracking-[0.08em]",
                              lastResult.is_correct
                                ? "text-[var(--accent-text)]"
                                : partlyRight
                                  ? "text-[var(--fg-primary)]"
                                  : "text-[var(--danger)]",
                            )}
                          >
                            {lastResult.is_correct
                              ? "Correct"
                              : partlyRight
                                ? "Partly right"
                                : "Incorrect"}
                          </span>
                          {lastResult.xp_awarded != null && lastResult.xp_awarded !== 0 && (
                            <span className="ml-auto font-mono text-[11px] tabular-nums text-[var(--fg-secondary)]">
                              +{lastResult.xp_awarded} XP
                            </span>
                          )}
                        </div>
                      </div>

                      {lastResult.is_correct === false && (
                        <div className="space-y-1.5">
                          <span className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-[var(--fg-tertiary)]">
                            You said
                          </span>
                          <p
                            className={cn(
                              "text-[14px] text-[var(--fg-secondary)]",
                              // A partly right answer is not struck out.
                              !partlyRight && "line-through decoration-[var(--line-default)]",
                            )}
                          >
                            {answer || "—"}
                          </p>
                        </div>
                      )}

                      {lastResult.correct_answer != null && (
                        <div className="space-y-1.5 border-l-2 border-[var(--accent)] bg-[var(--bg-inset)] pl-3 py-2">
                          <span className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-[var(--fg-tertiary)]">
                            Correct answer
                          </span>
                          <p className="text-[14px] font-medium text-[var(--fg-primary)]">
                            {lastResult.correct_answer}
                          </p>
                        </div>
                      )}

                      {partlyRight && lastResult.hint && (
                        <div className="space-y-1.5 border border-[var(--line-default)] p-4">
                          {lastResult.points_hit && lastResult.points_hit.length > 0 && (
                            <p className="text-[14px] text-[var(--fg-secondary)]">
                              You covered: {lastResult.points_hit.join("; ")}
                            </p>
                          )}
                          <p className="text-[15px] font-medium text-[var(--fg-primary)]">
                            {lastResult.hint}
                          </p>
                        </div>
                      )}

                      {lastResult.explanation && (
                        <Explanation text={lastResult.explanation} />
                      )}
                    </>
                  )}

                  {nextError && (
                    <p role="alert" className="text-[12px] text-[var(--danger)]">{nextError}</p>
                  )}

                  <Button onClick={handleNext} disabled={loadingNext} block size="lg">
                    {loadingNext ? "Loading" : isComplete ? "View results" : "Next question"}
                    <ArrowRight className="h-3.5 w-3.5" />
                  </Button>
                </aside>
              )}
            </div>
          ) : null}
        </div>
      </main>

      {!showFeedback && question && (
        <KeyboardHints
          hints={[
            ...(question.options && question.options.length > 0
              ? [{ keys: ["A", "/", "1"], label: "Select" }]
              : []),
            { keys: ["↵"], label: "Submit" },
            { keys: ["esc"], label: "Exit" },
          ]}
        />
      )}

      {timeUp && (
        <div className="fixed inset-0 z-40 grid place-items-center bg-[rgba(23,23,23,0.4)]">
          <div className="text-center px-8 py-8 border-2 border-[var(--ink)] bg-[var(--bg-base)]">
            <div className="mx-auto h-14 w-14 grid place-items-center border border-[var(--danger)] mb-4">
              <AlertCircle className="h-6 w-6 text-[var(--danger)]" />
            </div>
            <h2 className="text-[24px] font-medium tracking-[-0.02em] text-[var(--fg-primary)] mb-2">
              Time&apos;s up
            </h2>
            <p className="text-[13px] text-[var(--fg-secondary)] mb-4">
              Redirecting to results…
            </p>
            <ProgressHairline value={100} className="w-48 mx-auto" />
          </div>
        </div>
      )}
    </div>
  );
}

function QuestionView({
  question,
  answer,
  setAnswer,
  showFeedback,
  correctAnswer,
  isCorrect,
  disabled,
}: {
  question: CurrentQuestion;
  answer: string;
  setAnswer: (v: string, method?: "click" | "typed" | "voice") => void;
  showFeedback: boolean;
  correctAnswer?: string | null;
  // null → verdict still pending (async text_free grading)
  isCorrect?: boolean | null;
  disabled: boolean;
}) {
  const isMcq = (question.options?.length ?? 0) > 0;
  const isFreeText = question.question_type === "text_free";
  const correctIndex = resolveCorrectOptionIndex(question.options ?? [], correctAnswer);

  return (
    <div className="space-y-6">
      <div className="flex items-baseline justify-between">
        <span className="font-mono text-[11px] uppercase tracking-[0.1em] text-[var(--fg-tertiary)]">
          {questionTypeLabel(question.question_type)}
        </span>
        <span className="font-mono text-[11px] tabular-nums text-[var(--fg-tertiary)]">
          {String(question.question_number).padStart(2, "0")}
        </span>
      </div>

      <h1 className="text-[20px] sm:text-[24px] font-medium leading-[1.4] tracking-[-0.01em] text-[var(--fg-primary)]">
        {question.question_text}
      </h1>

      {isMcq && question.options && (
        <div className="space-y-2">
          {question.options.map((opt, i) => {
            const letter = LETTERS[i] ?? String(i + 1);
            const selected = answer === opt;
            const correct = showFeedback && correctIndex === i;
            // Pending verdict (null) must not paint the selection as wrong.
            const wrong = showFeedback && selected && isCorrect === false;
            return (
              <button
                key={i}
                type="button"
                disabled={disabled}
                onClick={() => setAnswer(opt, "click")}
                className={cn(
                  "group relative w-full flex items-start gap-3 text-left p-3.5 border bg-[var(--bg-base)]",
                  "transition-[border-color,background-color] duration-[180ms]",
                  !showFeedback &&
                    !selected &&
                    "border-[var(--line-default)] hover:border-[var(--ink)]",
                  !showFeedback && selected && "border-2 border-[var(--ink)]",
                  correct && "border-2 border-[var(--accent)]",
                  wrong && "border-2 border-[var(--danger)]",
                  showFeedback && "cursor-default",
                  disabled && !showFeedback && "opacity-60 cursor-not-allowed",
                )}
              >
                {!showFeedback && selected && (
                  <span
                    aria-hidden
                    className="absolute left-0 top-0 bottom-0 w-0.5 bg-[var(--accent)]"
                  />
                )}
                <span
                  className={cn(
                    "shrink-0 h-6 w-6 grid place-items-center border font-mono text-[11px]",
                    !showFeedback &&
                      !selected &&
                      "border-[var(--line-default)] text-[var(--fg-tertiary)] group-hover:text-[var(--fg-secondary)]",
                    !showFeedback &&
                      selected &&
                      "border-[var(--ink)] bg-[var(--ink)] text-[#F9F1E6]",
                    correct && "border-[var(--accent)] bg-[var(--accent)] text-[var(--ink)]",
                    wrong && "border-[var(--danger)] bg-[var(--danger)] text-[#F9F1E6]",
                  )}
                >
                  {letter}
                </span>
                <span className="text-[14px] flex-1 text-[var(--fg-primary)]">
                  {opt}
                </span>
                {correct && <CheckCircle2 className="h-4 w-4 text-[var(--accent-text)]" />}
                {wrong && <XCircle className="h-4 w-4 text-[var(--danger)]" />}
              </button>
            );
          })}
        </div>
      )}

      {!isMcq && isFreeText && (
        <div className="space-y-1.5">
          <Textarea
            placeholder="Type your answer…"
            value={answer}
            disabled={disabled}
            onChange={(e) => setAnswer(e.target.value, "typed")}
            className="min-h-32"
          />
          <div className="flex items-center justify-between text-[11px] font-mono text-[var(--fg-tertiary)]">
            <span>Cmd/Ctrl + ↵ to submit</span>
            <span className="tabular-nums">{answer.length}</span>
          </div>
        </div>
      )}

      {!isMcq && !isFreeText && (
        <div className="grid grid-cols-2 gap-2">
          {["True", "False"].map((opt, i) => {
            const selected = answer.toLowerCase() === opt.toLowerCase();
            const correct = showFeedback && correctAnswer?.toLowerCase() === opt.toLowerCase();
            // Pending verdict (null) must not paint the selection as wrong.
            const wrong = showFeedback && selected && isCorrect === false;
            return (
              <button
                key={opt}
                type="button"
                disabled={disabled}
                onClick={() => setAnswer(opt, "click")}
                className={cn(
                  "relative p-4 border bg-[var(--bg-base)] transition-[border-color,background-color] duration-[180ms]",
                  !showFeedback && !selected && "border-[var(--line-default)] hover:border-[var(--ink)]",
                  !showFeedback && selected && "border-2 border-[var(--ink)] text-[var(--ink)]",
                  correct && "border-2 border-[var(--accent)] text-[var(--accent-text)]",
                  wrong && "border-2 border-[var(--danger)] text-[var(--danger)]",
                  showFeedback && "cursor-default",
                )}
              >
                {!showFeedback && selected && (
                  <span
                    aria-hidden
                    className="absolute left-0 top-0 bottom-0 w-0.5 bg-[var(--accent)]"
                  />
                )}
                <span className="font-mono text-[13px] uppercase tracking-[0.06em]">
                  {opt}
                </span>
                <span className="block mt-1 font-mono text-[10.5px] text-[var(--fg-tertiary)]">
                  {i + 1}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function questionTypeLabel(t: QuestionType) {
  switch (t) {
    case "text_mcq":
      return "Multiple choice";
    case "text_tf":
      return "True / False";
    case "text_free":
      return "Free response";
    default:
      return "Question";
  }
}

function QuizLoadingTips({ kicker = "Quiz launch" }: { kicker?: string }) {
  const [tipIndex, setTipIndex] = useState(0);
  const tip = getRotatingTip(LEARNING_TIPS, tipIndex) ?? LEARNING_TIPS[0];

  useEffect(() => {
    if (LEARNING_TIPS.length <= 1) return;

    const intervalId = window.setInterval(() => {
      setTipIndex((currentIndex) =>
        getNextTipIndex(currentIndex, LEARNING_TIPS.length),
      );
    }, LEARNING_TIP_ROTATION_MS);

    return () => window.clearInterval(intervalId);
  }, []);

  if (!tip) return null;

  return (
    <section
      aria-busy="true"
      aria-label={`Loading quiz. Learning tip ${tipIndex + 1} of ${LEARNING_TIPS.length}: ${tip.title}`}
      className="relative border-2 border-[var(--ink)] bg-[var(--bg-base)]"
    >
      <span
        aria-hidden
        className="absolute inset-y-0 left-0 w-0.5 bg-[var(--accent)]"
      />
      <div className="flex items-center justify-between gap-3 border-b border-[var(--line-default)] px-5 py-3 sm:px-6">
        <p className="kicker">{kicker}</p>
        <p className="font-mono text-[11px] uppercase tracking-[0.08em] tabular-nums text-[var(--fg-tertiary)]">
          Rotates 03.5s
        </p>
      </div>

      <div className="grid gap-6 p-5 sm:grid-cols-[minmax(0,1fr)_132px] sm:p-6">
        <div className="flex min-h-[180px] flex-col justify-center">
          <p className="font-mono text-[11px] uppercase tracking-[0.12em] text-[var(--fg-tertiary)]">
            {tip.label}
          </p>
          <h2 className="mt-3 font-display text-[24px] font-medium uppercase leading-[1.14] text-[var(--fg-primary)] sm:text-[28px]">
            {tip.title}
          </h2>
          <p className="mt-3 max-w-[560px] text-[15px] leading-[1.7] text-[var(--fg-secondary)]">
            {tip.body}
          </p>
        </div>

        <div className="border-t border-[var(--line-subtle)] pt-4 sm:border-l sm:border-t-0 sm:pl-5 sm:pt-0">
          <p className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-[var(--fg-tertiary)]">
            Tip
          </p>
          <p className="mt-2 font-mono text-[42px] leading-none tabular-nums text-[var(--fg-primary)]">
            {String(tipIndex + 1).padStart(2, "0")}
          </p>
          <p className="mt-2 font-mono text-[11px] uppercase tracking-[0.08em] tabular-nums text-[var(--fg-tertiary)]">
            of {String(LEARNING_TIPS.length).padStart(2, "0")}
          </p>
        </div>
      </div>

      <div
        aria-hidden
        className="grid border-t border-[var(--line-default)]"
        style={{
          gridTemplateColumns: `repeat(${LEARNING_TIPS.length}, minmax(0, 1fr))`,
        }}
      >
        {LEARNING_TIPS.map((learningTip, index) => (
          <span
            key={learningTip.id}
            className={cn(
              "h-1 border-r border-[var(--bg-base)] bg-[var(--line-subtle)] last:border-r-0",
              index === tipIndex && "bg-[var(--accent)]",
            )}
          />
        ))}
      </div>
    </section>
  );
}

function ErrorState({
  message,
  onRetry,
  onExit,
}: {
  message: string;
  onRetry: () => void;
  onExit: () => void;
}) {
  return (
    <div className="border-2 border-[var(--danger)] bg-[var(--bg-base)] p-8 text-center">
      <div className="mx-auto h-12 w-12 grid place-items-center border border-[var(--danger)] mb-4">
        <AlertCircle className="h-5 w-5 text-[var(--danger)]" />
      </div>
      <h2 className="text-[20px] font-medium text-[var(--fg-primary)] mb-2">
        Something went wrong
      </h2>
      <p className="text-[13px] text-[var(--fg-secondary)] mb-6 max-w-md mx-auto">
        {message}
      </p>
      <div className="flex gap-2 justify-center">
        <Button variant="secondary" onClick={onRetry}>
          Try again
        </Button>
        <Button onClick={onExit}>Back to dashboard</Button>
      </div>
    </div>
  );
}

function CompletionState({
  onView,
}: {
  sessionId: string;
  onView: () => void;
}) {
  return (
    <div className="border border-[var(--line-subtle)] bg-[var(--bg-base)] p-12 text-center">
      <div className="mx-auto h-14 w-14 grid place-items-center border border-[var(--accent)] mb-5">
        <CheckCircle2 className="h-6 w-6 text-[var(--accent-text)]" />
      </div>
      <h2 className="text-[24px] font-medium tracking-[-0.02em] text-[var(--fg-primary)] mb-2">
        Session complete
      </h2>
      <Button onClick={onView} size="lg">
        View results
        <ArrowRight className="h-3.5 w-3.5" />
      </Button>
    </div>
  );
}

export default function SessionPage() {
  return (
    <ToastProvider>
      <Suspense
        fallback={
          <div className="min-h-screen grid place-items-center bg-[var(--bg-base)]">
            <Loader2 className="h-5 w-5 animate-spin text-[var(--fg-tertiary)]" />
          </div>
        }
      >
        <SessionContent />
      </Suspense>
    </ToastProvider>
  );
}
