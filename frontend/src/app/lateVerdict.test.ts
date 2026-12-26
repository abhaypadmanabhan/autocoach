import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";

import { apiExample } from "../lib/apiExamples";
import type { QuizSession, SessionQuestionDetail } from "../lib/types";

// Run the real Results page and the real useQuiz hooks. React state, SWR's cache and the API are replaced. No DOM or new dependency.
type Fn = (...args: unknown[]) => unknown;
interface Element { type: unknown; props: Record<string, unknown> }
type Verdict = Record<string, unknown>;

let session: QuizSession;
let slots: unknown[] = [];
let next = 0;
let effects: (() => void)[] = [];
let dirty = false;
let calls: string[] = [];
let events: { name: string; props: Record<string, unknown> }[] = [];
let answer: () => Promise<Verdict>;

const slot = <T,>(initial: () => T): [T, (value: T) => void] => {
  const i = next++;
  if (!(i in slots)) slots[i] = initial();
  return [slots[i] as T, (value) => { slots[i] = value; dirty = true; }];
};
const react = {
  Suspense: ({ children }: { children: unknown }) => children,
  useState: (initial: unknown) => slot(() => initial),
  useRef: (initial: unknown) => slot(() => ({ current: initial }))[0],
  useMemo: (make: () => unknown) => make(),
  useCallback: (fn: unknown) => fn,
  useEffect: (run: () => unknown, deps: unknown[]) => {
    const [state] = slot<{ deps?: unknown[]; cleanup?: unknown }>(() => ({}));
    if (state.deps?.every((dep, i) => Object.is(dep, deps[i]))) return;
    effects.push(() => {
      if (typeof state.cleanup === "function") state.cleanup();
      state.cleanup = run();
    });
    state.deps = deps;
  },
};
const mutate = async (update: (current: QuizSession) => QuizSession) => { session = update(session); dirty = true; };
const load = createRequire(import.meta.url);
const Pass = ({ children }: { children?: unknown }) => children;
const anyComponent = () => new Proxy({}, { get: () => Pass });
const stubs: Record<string, unknown> = {
  react,
  swr: { __esModule: true, default: () => ({ data: session, isLoading: false, mutate }), useSWRConfig: () => ({}) },
  "next/navigation": { useRouter: () => ({}), useSearchParams: () => new URLSearchParams("session_id=s") },
  "@/hooks/useDocuments": { useDocument: () => ({ document: null }) },
  "@/lib/supabase/client": { createBrowserClient: () => ({ auth: { getSession: () => new Promise(() => {}) } }) },
  "@/lib/analytics": { analytics: { capture: (name: string, props: Record<string, unknown>) => events.push({ name, props }) } },
  "@/lib/api": { getErrorMessage: String, apiFetch: (path: string) => { calls.push(path); return answer(); } },
  "@/components/primitives-acx/ScoreGauge": { ScoreGauge: ({ score }: { score: number }) => `${score}%` },
  "@/components/primitives-acx/WhyInset": { Explanation: ({ text }: { text: string }) => text },
  "@/components/primitives-acx/Confetti": { Confetti: () => "CONFETTI" },
};
const real: Record<string, string> = { "@/hooks/useQuiz": "../hooks/useQuiz.ts", "@/lib/lateVerdict": "../lib/lateVerdict.ts" };
const loaded: Record<string, unknown> = {};
function run(file: string): Record<string, unknown> {
  const exports: Record<string, unknown> = {};
  vm.runInNewContext(
    ts.transpileModule(readFileSync(new URL(file, import.meta.url), "utf8"), {
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText,
    {
      exports, AbortController, URLSearchParams,
      setTimeout: (resolve: () => void) => setImmediate(resolve), // no real waiting between checks
      require: (name: string) => {
        if (stubs[name]) return stubs[name];
        if (real[name]) return (loaded[name] ??= run(real[name]));
        return name.startsWith("@/") ? anyComponent() : load(name);
      },
    },
  );
  return exports;
}
const Page = run("./results/page.tsx").default as Fn;

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join(" ");
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (!node || typeof node !== "object" || !("props" in node)) return "";
  const { type, props } = node as Element;
  return text(typeof type === "function" ? (type as Fn)(props) : props.children);
}
/** Click every review row of a fresh render, so each one shows its details. */
function expandRows() {
  const walk = (node: unknown): void => {
    if (Array.isArray(node)) return node.forEach(walk);
    if (!node || typeof node !== "object" || !("props" in node)) return;
    const { type, props } = node as Element;
    if (type === "button") return void (props.onClick as Fn)();
    walk(typeof type === "function" ? (type as Fn)(props) : props.children);
  };
  next = 0;
  walk(Page({}));
  effects = [];
}
/** Render, run effects and let promises settle until nothing changes. */
async function settle(): Promise<string> {
  for (;;) {
    dirty = false;
    next = 0;
    effects = [];
    const html = text(Page({}));
    effects.forEach((effect) => effect());
    for (let i = 0; i < 200; i++) await new Promise((resolve) => setImmediate(resolve));
    if (!dirty) return html.replace(/\s+/g, " ");
  }
}
const q = (n: number, is_correct: boolean | null, user_answer: string | null = "A"): SessionQuestionDetail => ({
  question_id: `q${n}`, question_number: n, question_type: "text_free", question_text: `Question ${n}`,
  user_answer, is_correct, correct_answer: "A", explanation: null,
});
function unmount() {
  for (const value of slots) {
    const cleanup = (value as { cleanup?: unknown } | null)?.cleanup;
    if (typeof cleanup === "function") cleanup();
  }
}
function open(questions: SessionQuestionDetail[], status: QuizSession["status"], reply: () => Promise<Verdict>) {
  unmount();
  slots = []; calls = []; events = []; answer = reply;
  session = {
    session_id: "s", document_id: "d", status, difficulty: "medium", total_questions: questions.length,
    answered_questions: questions.length, correct_answers: 0, score_percentage: null, questions,
    started_at: "2026-12-23T00:00:00Z", completed_at: null,
  };
  return settle();
}
const pending = async () => ({ eval_status: "pending", result: { is_correct: null }, session_complete: false });
const graded = (is_correct: boolean) => async () => ({ eval_status: "complete", result: { is_correct }, session_complete: true });
const never = () => new Promise<Verdict>(() => {});

// The backend keeps a session "active" until its last grade lands.
const late = [q(1, true), q(2, true), q(3, true), q(4, true), q(5, null)];

test("while a grade is pending, no score is shown as final and completion is not reported", async () => {
  for (const status of ["active", "completed"] as const) {
    const page = await open(late, status, never);
    assert.match(page, /Still grading one answer/);
    assert.doesNotMatch(page, /Final score|\d%|Solid pass|CONFETTI/);
    assert.deepEqual(events, []);
  }
});

for (const [correct, score, xp] of [[true, 100, 50], [false, 80, 40]] as const) {
  test(`a late ${correct ? "correct" : "wrong"} grade updates the open page and is reported once`, async () => {
    let checks = 0;
    const page = await open(late, "active", () => (++checks < 3 ? pending() : graded(correct)()));
    assert.match(page, new RegExp(`Final score ${score}%`));
    assert.match(page, new RegExp(`XP \\+${xp}\\b`));
    assert.doesNotMatch(page, /Still grading|Not graded yet/);
    assert.equal(calls.length, 3, "checking stops once the grade lands");
    assert.ok(calls.every((path) => path.startsWith("/quiz/sessions/s/answer?question_id=q5")));
    await settle();
    assert.deepEqual(events.map((e) => [e.name, e.props.score_percent]), [["quiz_session_completed", score]]);
  });
}

test("checking gives up, and says so, when a grade never arrives or every check fails", async () => {
  for (const reply of [pending, () => Promise.reject(new Error("offline"))]) {
    const page = await open(late, "active", reply);
    assert.equal(calls.length, 24);
    assert.match(page, /One answer isn't graded yet/);
    assert.doesNotMatch(page, /Final score/);
    assert.deepEqual(events, []);
  }
});

test("a fully graded session makes no extra requests", async () => {
  const page = await open([q(1, true), q(2, false)], "completed", never);
  assert.match(page, /Final score 50%/);
  assert.deepEqual(calls, []);
  assert.equal(events.length, 1);
});

test("a question never answered is not shown as being graded", async () => {
  const page = await open([q(1, true), q(2, null, null)], "active", never);
  assert.match(page, /Final score 50%/);
  assert.match(page, /Not answered/);
  assert.doesNotMatch(page, /grading|Not graded/i);
  assert.deepEqual(calls, []);
});


test("leaving Results stops polling and ignores an in-flight grade", async () => {
  for (const reply of [await pending(), await graded(true)()]) {
    let resolve!: (value: Verdict) => void;
    await open(late, "active", () => new Promise<Verdict>((done) => { resolve = done; }));
    assert.equal(calls.length, 1);
    unmount();
    dirty = false;
    resolve(reply);
    for (let i = 0; i < 200; i++) await new Promise((done) => setImmediate(done));
    assert.equal(calls.length, 1, "no more requests after leaving");
    assert.equal(dirty, false, "no cache or state update after leaving");
    assert.deepEqual(events, []);
  }
});

/** The text of each row in the All tab, by question number. */
function rows(html: string, questions: SessionQuestionDetail[]): string[] {
  const starts = questions.map((question) => html.indexOf(question.question_text));
  return starts.map((start, i) => html.slice(start, starts[i + 1] ?? html.length));
}

test("an unfinished session shows a key and explanation only for its graded question", async () => {
  const example = apiExample<QuizSession>("session.unfinished").questions;
  // A server that still sent the keys must not get them onto the page either.
  const leaky = example.map((question) => ({
    ...question, correct_answer: question.correct_answer ?? "LEAKED KEY", explanation: question.explanation ?? "LEAKED WHY",
  }));
  for (const questions of [example, leaky]) {
    await open(questions, "active", never);
    expandRows();
    const [graded, ungraded, unanswered] = rows(await settle(), questions);
    assert.match(graded, /Correct answer B .*oxidative phosphorylation/);
    assert.match(ungraded, /Not graded yet .*You said More surface\. .*once your answer is graded/);
    assert.match(unanswered.slice(0, 200), /Not answered .*You didn't answer this question/);
    for (const row of [ungraded, unanswered.split("Which organelle")[0]]) assert.doesNotMatch(row, /Correct answer|LEAKED/);
  }
});

test("a late grade brings its answer and explanation with it", async () => {
  const questions = [q(1, true), { ...q(2, null), correct_answer: null, explanation: null }];
  await open(questions, "active", async () => ({
    eval_status: "complete", session_complete: true,
    result: { is_correct: false, correct_answer: "The late key", explanation: "The late reason" },
  }));
  expandRows();
  assert.match(rows(await settle(), questions)[1], /Correct answer The late key The late reason/);
});
