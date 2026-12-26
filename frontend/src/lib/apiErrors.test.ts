import { test } from "node:test";
import assert from "node:assert/strict";
import type * as Api from "./api";

process.env.NEXT_PUBLIC_SUPABASE_URL = "https://supabase.autocoach.test";
process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY = "fixture";
const { apiFetch, getErrorMessage, ApiError } = await import(new URL("./api.ts", import.meta.url).href) as typeof Api;

/** What a screen shows when the server refuses with this status and body. */
async function refusal(status: number, body: unknown) {
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify(body), { status });
  try {
    await apiFetch("/quiz/sessions/", { method: "POST", body: { mode: "review" } });
  } catch (error) {
    assert.ok(error instanceof ApiError);
    return { status: error.status, details: error.details, message: getErrorMessage(error) };
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.fail("apiFetch did not throw");
}

for (const type of ["quiz", "review"]) {
  test(`a daily ${type} limit shows the server's sentence`, async () => {
    const message = `You've reached your daily ${type} limit of 5.`;
    const body = { detail: { error: "daily_limit_reached", type, limit: 5, message } };
    assert.deepEqual(await refusal(429, body), { status: 429, details: body, message });
  });
}

test("a reached spend cap shows a sentence, not a code", async () => {
  const body = { error: "spend_cap_reached" };
  assert.deepEqual(await refusal(503, body), {
    status: 503, details: body, message: "We can't write new questions right now. Please try again later.",
  });
});

test("the document limit never tells a student to delete a document or to pay", async () => {
  const body = { detail: "Document limit reached (2). Please delete a document or upgrade your plan." };
  assert.deepEqual(await refusal(429, body), {
    status: 429, details: body,
    message: "You've reached your limit of 2 documents. Everything you already added still works.",
  });
});

for (const [name, status, body, message] of [
  ["a string detail", 404, { detail: "Document not found" }, "Document not found"],
  ["a top-level message", 400, { message: "Bad input" }, "Bad input"],
  ["a validation list", 422, { detail: [{ msg: "field required" }] }, "HTTP 422 Error"],
  ["an object without a message", 429, { detail: { error: "other" } }, "HTTP 429 Error"],
  ["an empty detail", 500, { detail: null }, "HTTP 500 Error"],
] as const) {
  test(`${name} reads as before`, async () => {
    assert.equal((await refusal(status, body)).message, message);
  });
}
