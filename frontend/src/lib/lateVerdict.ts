import type { AnswerResponse, QuizSession, SessionQuestionDetail } from "./types";

/** Answered, but the background grade has not landed. Never-answered questions are not waiting for one. */
export function isAwaitingGrade(q: Pick<SessionQuestionDetail, "user_answer" | "is_correct">): boolean {
  return q.user_answer !== null && q.is_correct === null;
}

/**
 * Put a landed grade into the loaded session, with the answer and explanation the
 * backend held back until now. The session is not refetched: the backend writes the
 * grade before it updates the session's status, so a refetch here can still say "active".
 */
export function applyVerdict(session: QuizSession, questionId: string, verdict: AnswerResponse): QuizSession {
  const { is_correct, correct_answer, explanation = null } = verdict.result;
  return {
    ...session,
    status: verdict.session_complete ? "completed" : session.status,
    questions: session.questions.map((q) =>
      q.question_id === questionId ? { ...q, is_correct, correct_answer, explanation } : q,
    ),
  };
}
