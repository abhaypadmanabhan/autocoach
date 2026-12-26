import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { createAccount } from "./signup";
import { signupSchema } from "./validation/auth";

const form = {
  name: "Sam Student", email: "student@example.com", password: "long enough", agreedToTerms: true, isAdult: true,
};
type Answer = Awaited<ReturnType<Parameters<typeof createAccount>[0]["auth"]["signUp"]>>;
const client = (answer: Answer, sent: unknown[] = []) => ({
  auth: { signUp: async (input: unknown) => { sent.push(input); return answer; } },
});

test("the form does not submit until both boxes are ticked", () => {
  assert.equal(signupSchema.safeParse(form).success, true);
  for (const box of ["isAdult", "agreedToTerms"]) {
    const result = signupSchema.safeParse({ ...form, [box]: false });
    assert.deepEqual(result.error?.issues.map(({ path }) => path), [[box]]);
  }
});

test("sign-up records that the student confirmed they are 18 or older, and when", async () => {
  const sent: { email: string; password: string; options: { data: Record<string, unknown> } }[] = [];
  const before = Date.now();
  assert.deepEqual(await createAccount(client({ data: { user: { identities: [{}] } }, error: null }, sent), form), { kind: "created" });
  assert.equal(sent.length, 1);
  const { age_confirmed_at, ...data } = sent[0].options.data;
  assert.deepEqual({ ...sent[0], options: { data } }, {
    email: form.email, password: form.password, options: { data: { full_name: form.name, age_confirmed_18: true } },
  });
  assert.match(String(age_confirmed_at), /^\d{4}-\d{2}-\d{2}T[\d:.]+Z$/);
  const at = Date.parse(String(age_confirmed_at));
  assert.ok(at >= before && at <= Date.now());
});

test("an email that already has an account is recognised in both of Supabase's answers", async () => {
  for (const answer of [
    { data: { user: { identities: [] } }, error: null },
    { data: { user: null }, error: { code: "user_already_exists", message: "User already registered" } },
  ]) {
    assert.deepEqual(await createAccount(client(answer), form), { kind: "exists" });
  }
});

test("another refusal keeps its own message", async () => {
  const answer = { data: { user: null }, error: { code: "over_email_send_rate_limit", message: "Slow down" } };
  assert.deepEqual(await createAccount(client(answer), form), { kind: "failed", message: "Slow down" });
});

test("the sign-up page creates accounts only through createAccount", () => {
  const page = readFileSync(new URL("../app/(auth)/signup/page.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(page, /auth\.signUp/);
  assert.match(page, /createAccount\(createBrowserClient\(\), data\)/);
});
