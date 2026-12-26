import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";

import { apiExample } from "./apiExamples";
import type * as Api from "./api";
import type * as Upload from "./upload";
import type { UploadGrant } from "./upload";

process.env.NEXT_PUBLIC_SUPABASE_URL = "https://supabase.autocoach.test";
process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY = "fixture";
const api = await import(new URL("./api.ts", import.meta.url).href) as typeof Api;
const upload = await import(new URL("./upload.ts", import.meta.url).href) as typeof Upload;

interface Sent { method: string; url: string; headers: Record<string, string>; body: unknown }
type Reply = { status: number; body: unknown };
const BACKEND = "http://localhost:8000";
const grant = apiExample<UploadGrant>("upload-url.response");
const request = apiExample<{ filename: string; file_size: number }>("upload-url.request");
const lecture = () => new File([new Uint8Array(request.file_size)], request.filename);

/** The real hook with only React, SWR and analytics replaced; `replies` answers each request in turn. */
async function run(file: File, replies: (Reply | Error)[]) {
  const sent: Sent[] = [];
  const events: string[] = [];
  const state: Record<number, unknown> = {};
  let slot = 0;
  const exports: Record<string, unknown> = {};
  const modules: Record<string, unknown> = {
    react: {
      useState: (initial: unknown) => {
        const index = slot++;
        state[index] = initial;
        return [initial, (value: unknown) => { state[index] = value; }];
      },
      useCallback: (callback: unknown) => callback,
    },
    swr: { useSWRConfig: () => ({ mutate: async (key: string) => { events.push(`refresh ${key}`); } }) },
    "@/lib/api": api,
    "@/lib/upload": upload,
    "@/lib/analytics": { analytics: { capture: (name: string) => events.push(name) } },
  };
  vm.runInNewContext(
    ts.transpileModule(readFileSync(new URL("../hooks/useUploadDocument.ts", import.meta.url), "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText,
    { exports, Error, require: (name: string) => modules[name] ?? assert.fail(`Unexpected dependency: ${name}`) },
  );

  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    const body = init?.body;
    sent.push({
      method: init?.method ?? "GET",
      url: String(input),
      headers: init?.headers as Record<string, string>,
      body: typeof body === "string" ? JSON.parse(body) : body,
    });
    const reply = replies.shift() ?? assert.fail("an unexpected extra request");
    if (reply instanceof Error) throw reply;
    return new Response(JSON.stringify(reply.body), { status: reply.status });
  };
  try {
    const hook = (exports.useUploadDocument as () => { upload: (file: File, consent: true) => Promise<unknown> })();
    const result = await hook.upload(file, true).then(() => "done", (error: unknown) => error);
    return { result, sent, events, error: state[1], stage: state[3] };
  } finally {
    globalThis.fetch = realFetch;
  }
}

test("an upload asks for a link, sends the file to it once, then registers it", async () => {
  const file = lecture();
  const { result, sent, events, error } = await run(file, [
    { status: 200, body: grant }, { status: 200, body: {} }, { status: 200, body: { id: "document-1" } },
  ]);
  assert.equal(result, "done");
  assert.equal(error, null);
  assert.deepEqual(sent.map(({ method, url }) => `${method} ${url}`), [
    `POST ${BACKEND}/documents/upload-url`, `PUT ${grant.signed_url}`, `POST ${BACKEND}/documents/register`,
  ]);
  assert.deepEqual(sent[0].body, apiExample("upload-url.request"));
  assert.equal(sent[1].body, file);
  assert.deepEqual(sent[1].headers, grant.headers);
  assert.deepEqual(sent[2].body, apiExample("register.request"));
  assert.deepEqual(events, ["refresh /documents/", "document_uploaded"]);
});

for (const [step, replies] of [
  ["is refused", [{ status: 200, body: grant }, { status: 403, body: { message: "expired" } }]],
  ["loses the connection", [{ status: 200, body: grant }, new TypeError("Failed to fetch")]],
] as [string, (Reply | Error)[]][]) {
  test(`a file that ${step} is never registered, and the student gets a sentence`, async () => {
    const { sent, error, stage, events } = await run(lecture(), replies);
    assert.equal(sent.length, 2);
    assert.match(String(error), /^(The file didn't upload\.|We couldn't reach AutoCoach\.) .*try again\.$/);
    assert.equal(stage, "error");
    assert.deepEqual(events, []);
  });
}

/** `uploadFile` itself, with no waiting between tries. */
async function registerWith(replies: Reply[]) {
  const urls: string[] = [];
  const bodies: unknown[] = [];
  const waits: number[] = [];
  const queue: Reply[] = [{ status: 200, body: grant }, { status: 200, body: {} }, ...replies];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    urls.push(String(input));
    bodies.push(typeof init?.body === "string" ? JSON.parse(init.body) : null);
    const reply = queue.shift() ?? assert.fail("an unexpected extra request");
    return new Response(JSON.stringify(reply.body), { status: reply.status });
  };
  try {
    const result = await upload
      .uploadFile(lecture(), true, () => {}, async (ms) => { waits.push(ms); })
      .then((document) => document, (error: unknown) => error);
    const registers = urls.map((url, index) => ({ url, body: bodies[index] })).filter(({ url }) => url.endsWith("/documents/register"));
    return { result, registers, waits };
  } finally {
    globalThis.fetch = realFetch;
  }
}

const TRY_AGAIN: Reply = { status: 503, body: { detail: "We couldn't check your file. Please try again." } };

test("a register that answers try again is sent again with the same upload id, six times at most", async () => {
  const saved = await registerWith([TRY_AGAIN, TRY_AGAIN, { status: 200, body: { id: "document-1" } }]);
  assert.deepEqual(saved.result, { id: "document-1" });
  assert.deepEqual(saved.waits, [1000, 2000]);
  assert.deepEqual(saved.registers.map(({ body }) => body), Array(3).fill(apiExample("register.request")));

  // A busy server holds each try for up to five seconds, so six tries outlast about a minute of it.
  const failed = await registerWith(Array(6).fill(TRY_AGAIN));
  assert.equal(failed.registers.length, 6);
  assert.deepEqual(failed.waits, [1000, 2000, 4000, 8000, 8000]);
  assert.equal((failed.result as Error).message, "We couldn't check your file. Please try again.");
});

test("a register that is refused, or stopped for the budget, is sent once", async () => {
  for (const refusal of [apiExample<Reply>("error.spend-stopped"), apiExample<Reply>("error.upload-not-authorised"), { status: 500, body: {} }]) {
    const { registers, waits } = await registerWith([refusal]);
    assert.equal(registers.length, 1);
    assert.deepEqual(waits, []);
  }
});

const FIXED_SENTENCES: Record<string, string> = {
  "document-limit": "You've reached your limit of 2 documents. Everything you already added still works.",
  "spend-stopped": "We can't write new questions right now. Please try again later.",
};
for (const name of [
  "consent-required", "storage-full.user", "storage-full.service", "daily-limit.quiz", "daily-limit.review",
  "daily-limit.search", "daily-limit.upload", "document-limit", "upload-not-authorised", "spend-stopped", "rate-limit",
]) {
  test(`the ${name} refusal reaches the student as a sentence`, async () => {
    const example = apiExample<Reply & { body: { detail?: string | { message: string } } }>(`error.${name}`);
    const { detail } = example.body;
    const expected = FIXED_SENTENCES[name] ?? (typeof detail === "string" ? detail : detail?.message);
    assert.ok(expected);
    const { result, sent, error } = await run(lecture(), [example]);
    assert.equal(error, expected);
    assert.doesNotMatch(expected, /delete a document|upgrade/i);
    assert.equal(sent.length, 1, "nothing is stored after a refusal");
    assert.equal(upload.isConsentRequired(result), name === "consent-required");
  });
}

test("files that cannot be uploaded are refused before any request", async () => {
  for (const [file, sentence] of [
    [new File(["x"], "notes.txt"), "Only PDF and PowerPoint (.pptx) files work here."],
    [new File([], "empty.pdf"), "This file is empty."],
    [new File([new Uint8Array(20 * 1024 * 1024 + 1)], "big.pdf"), "This file is over the 20 MB limit."],
  ] as const) {
    const { sent, error } = await run(file, []);
    assert.equal(error, sentence);
    assert.deepEqual(sent, []);
  }
  assert.equal(upload.fileProblem({ name: "Slides.PPTX", size: 20 * 1024 * 1024 }), null);
});
