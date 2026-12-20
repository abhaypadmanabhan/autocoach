import type { CurrentQuestion, QuizSession } from "./types";

export function shouldShowSessionLoadError({
  showFeedback, session, sessionError, question, questionError,
}: {
  showFeedback: boolean;
  session: QuizSession | null;
  sessionError: string | null;
  question: CurrentQuestion | null;
  questionError: string | null;
}): boolean {
  return !showFeedback && Boolean(
    (sessionError || questionError) && (!session || !question),
  );
}
