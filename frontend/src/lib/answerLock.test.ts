import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as nodeModule from "node:module";
import { isValidElement, type ReactNode } from "react";
import ts from "typescript";
import type { CurrentQuestion } from "./types";

const pageUrl = new URL("../app/session/page.tsx", import.meta.url);
const source = readFileSync(pageUrl, "utf8");
function transpile(source: string): string {
  return ts.transpileModule(source, {
    fileName: "page.tsx",
    compilerOptions: {
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.ESNext,
      target: ts.ScriptTarget.ESNext,
    },
  }).outputText;
}

// The repo's Node 20 types predate the synchronous hooks available on Node >=22.15.
const { registerHooks } = nodeModule as unknown as {
  registerHooks(hooks: {
    load(url: string, context: unknown, nextLoad: (url: string, context: unknown) => unknown): unknown;
  }): void;
};
// Expose the real component only in this test module; production exports stay unchanged.
registerHooks({
  load(url, context, nextLoad) {
    return url === pageUrl.href + "?answer-lock"
      ? { format: "module", source: transpile(source + "\nexport { QuestionView };"), shortCircuit: true }
      : nextLoad(url, context);
  },
});
type QuestionProps = {
  question: CurrentQuestion;
  answer: string;
  setAnswer: (value: string) => void;
  showFeedback: boolean;
  correctAnswer?: string;
  isCorrect?: boolean;
  disabled: boolean;
};
const { QuestionView } = await import(pageUrl.href + "?answer-lock") as {
  QuestionView: (props: QuestionProps) => ReactNode;
};
type ButtonProps = {
  children?: ReactNode;
  disabled?: boolean;
  onClick: () => void;
  className: string;
};
function buttons(node: ReactNode, result: ButtonProps[] = []): ButtonProps[] {
  if (Array.isArray(node)) {
    for (const child of node) buttons(child, result);
  } else if (isValidElement<{ children?: ReactNode }>(node)) {
    if (node.type === "button") result.push(node.props as ButtonProps);
    buttons(node.props.children, result);
  }
  return result;
}

const base = { question_id: "q", question_number: 1, total_questions: 2, difficulty: "medium" as const, question_text: "Which answer?" };
const cases: { name: string; question: CurrentQuestion; answer: string; correct: string }[] = [
  { name: "multiple choice", question: { ...base, question_type: "text_mcq", options: ["Mitochondria", "Nucleus", "Membrane"] }, answer: "Mitochondria", correct: "Membrane" },
  { name: "true/false", question: { ...base, question_type: "text_tf", options: null }, answer: "True", correct: "False" },
];
for (const { name, question, answer, correct } of cases) {
  for (const showFeedback of [true, false]) {
    test(`${name}: feedback=${showFeedback} preserves the selection contract`, () => {
      const calls: string[] = [];
      const options = buttons(QuestionView({
        question, answer, setAnswer: (value) => calls.push(value), showFeedback,
        correctAnswer: showFeedback ? correct : undefined,
        isCorrect: showFeedback ? false : undefined,
        disabled: showFeedback,
      }));
      assert.equal(options.length, question.options?.length ?? 2);
      // Native disabled buttons suppress activation by pointer, Space and focus traversal.
      for (const option of options) if (!option.disabled) option.onClick();
      assert.deepEqual(calls, showFeedback ? [] : question.options ?? ["True", "False"]);
      if (showFeedback) {
        for (const option of options) assert.doesNotMatch(option.className, /opacity-60/);
      }
    });
  }
}

// Run the actual page handler with isolated state; no browser or service clients run.
const handlerStart = source.indexOf("const onKey = (e: KeyboardEvent) =>");
const handlerEnd = source.indexOf('window.addEventListener("keydown", onKey)');
assert.ok(handlerStart >= 0 && handlerEnd > handlerStart, "page keydown handler exists");
function press(key: string, state: Partial<Record<"submitting" | "timeUp" | "showFeedback", boolean>>): string[] {
  const calls: string[] = [];
  const env = {
    showFeedback: false, submitting: false, timeUp: false, loadingNext: false,
    answer: "Mitochondria", question: { options: ["Mitochondria", "Nucleus"] },
    LETTERS: ["A", "B", "C", "D", "E", "F"],
    setAnswer: (value: string) => calls.push(value),
    setInputMethod() {}, handleNext() {}, handleSubmit() {}, ...state,
  };
  const handler = new Function(...Object.keys(env), "answerLocked",
    transpile(source.slice(handlerStart, handlerEnd)) + "\nreturn onKey;")(
      ...Object.values(env), env.showFeedback || env.submitting || env.timeUp,
    ) as (event: { key: string; target: null; preventDefault: () => void }) => void;
  handler({ key, target: null, preventDefault() {} });
  return calls;
}
test("letter shortcut selects while idle", () => assert.deepEqual(press("b", {}), ["Nucleus"]));
for (const state of ["submitting", "timeUp", "showFeedback"] as const) {
  for (const key of ["b", "2"]) {
    test(`shortcut ${key} cannot change answer while ${state}`, () => {
      assert.deepEqual(press(key, { [state]: true }), []);
    });
  }
}
