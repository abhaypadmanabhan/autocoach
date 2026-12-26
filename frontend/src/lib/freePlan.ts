export const MAX_FILE_MB = 20;

/**
 * What the free plan includes today, for the landing page and Settings.
 * The numbers are the `free` rows of the backend's plan_limits table; change both together.
 */
export const FREE_PLAN = [
  "2 documents",
  "5 quizzes a day",
  "5 review sessions a day",
  `Files up to ${MAX_FILE_MB} MB`,
  "250 MB of storage",
  "Free-text answers graded by AI",
  "Concepts and mastery tracking",
];

export const PASSES_NOTE = "Passes are not on sale yet. Everything AutoCoach does today is in the free plan.";
