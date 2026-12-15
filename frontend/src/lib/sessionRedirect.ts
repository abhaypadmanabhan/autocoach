import type { QuizSessionStatus } from "./types";

export function shouldRedirectCompletedSession(
  status: QuizSessionStatus | undefined,
  answeredThisVisit: boolean,
): boolean {
  return status === "completed" && !answeredThisVisit;
}
