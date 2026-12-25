import { test } from "node:test";
import assert from "node:assert/strict";
import type { CurrentQuestion, QuizSession } from "./types";
import type * as SessionLoadError from "./sessionLoadError";

const session: QuizSession = {
  session_id: "session-a", document_id: "document-a", status: "active",
  difficulty: "medium", total_questions: 3, answered_questions: 1,
  correct_answers: 1, score_percentage: null, questions: [],
  started_at: "2026-12-20T00:00:00Z", completed_at: null,
};
const question: CurrentQuestion = {
  question_id: "question-2", question_number: 2, total_questions: 3,
  question_type: "text_mcq", question_text: "Which answer is correct?",
  options: ["A", "B"], difficulty: "medium",
};
const loaded = { showFeedback: false, session, question, sessionError: null, questionError: null };

async function loadPolicy() {
  return (await import(new URL("./sessionLoadError.ts", import.meta.url).href)) as typeof SessionLoadError;
}

test("a failed session refresh keeps a loaded question answerable", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  assert.equal(shouldShowSessionLoadError({ ...loaded, sessionError: "Failed to fetch" }), false);
});

test("a failed question refresh keeps the loaded question", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  assert.equal(shouldShowSessionLoadError({ ...loaded, questionError: "Failed to fetch" }), false);
});

test("a failed first session load still shows the full-page error", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  assert.equal(shouldShowSessionLoadError({ ...loaded, session: null, sessionError: "Failed to fetch" }), true);
});

test("a failed first question load still shows the full-page error", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  assert.equal(shouldShowSessionLoadError({ ...loaded, question: null, questionError: "Failed to fetch" }), true);
});

test("a failed session refresh shows the error when the question is missing without an error", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  assert.equal(shouldShowSessionLoadError({
    ...loaded, sessionError: "Failed to fetch", question: null, questionError: null,
  }), true);
});

test("feedback stays visible for either or both load errors", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  for (const sessionError of [null, "Session failed"]) {
    for (const questionError of [null, "Question failed"]) {
      assert.equal(shouldShowSessionLoadError({
        showFeedback: true, session: null, question: null, sessionError, questionError,
      }), false);
    }
  }
});

test("no errors never shows the full-page error, even before data loads", async () => {
  const { shouldShowSessionLoadError } = await loadPolicy();
  assert.equal(shouldShowSessionLoadError(loaded), false);
  assert.equal(shouldShowSessionLoadError({ ...loaded, session: null, question: null }), false);
});
