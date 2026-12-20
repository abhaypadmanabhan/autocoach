import type { QuizSessionStatus } from "./types";

export function shouldRedirectCompletedSession(
  status: QuizSessionStatus | undefined,
  answeredSessionId: string | null,
  sessionId: string | null,
): boolean {
  return status === "completed" && (!answeredSessionId || answeredSessionId !== sessionId);
}
