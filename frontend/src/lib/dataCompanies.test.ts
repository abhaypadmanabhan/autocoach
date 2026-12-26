import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import PrivacyPolicyPage from "../app/privacy/page";
import TermsPage from "../app/terms/page";
import { ConsentScreen } from "../components/upload/ConsentScreen";
import { AI_PROMISE, DATA_COMPANIES } from "./dataCompanies";

const text = (html: string) => html.replace(/<[^>]+>/g, "").replaceAll("&#x27;", "'").replace(/\s+/g, " ");
const page = (component: () => ReactNode) => text(renderToStaticMarkup(createElement(component)));

test("the list names every company that handles data and nobody else", () => {
  assert.deepEqual(DATA_COMPANIES.map(({ name }) => name).sort(), [
    "Langfuse", "OpenRouter", "PostHog", "Qdrant Cloud", "Railway", "Sentry", "Supabase", "Vercel",
  ]);
  assert.doesNotMatch(JSON.stringify(DATA_COMPANIES), /moonshot|kimi|openai/i);
});

test("the consent screen says where the file goes, with the shared promise and a link", () => {
  const html = renderToStaticMarkup(createElement(ConsentScreen, {
    file: { name: "cells.pdf", size: 1 }, reason: null, onAgree: () => {}, onBack: () => {},
  }));
  const words = text(html);
  assert.match(words, /cells\.pdf to outside AI companies\./);
  assert.ok(words.includes(AI_PROMISE));
  for (const company of DATA_COMPANIES) {
    assert.equal(words.includes(`${company.name} ${company.handles}`), company.getsUploads, company.name);
  }
  assert.match(html, /href="\/privacy"/);
  assert.deepEqual([...html.matchAll(/<button[^>]*>([^<]+)</g)].map((match) => match[1]), ["Agree and upload", "Go back"]);
});

test("the privacy page names every company with what it handles, and no former one", () => {
  const words = page(PrivacyPolicyPage);
  for (const company of DATA_COMPANIES) assert.ok(words.includes(`${company.name} ${company.handles}`), company.name);
  assert.ok(words.includes(AI_PROMISE));
  assert.doesNotMatch(words, /moonshot|kimi|openai/i);
});

test("the legal pages say deletion and export are in Settings, and that students are 18 or older", () => {
  const privacy = page(PrivacyPolicyPage);
  assert.match(privacy, /In Settings, .Export my data/);
  assert.match(privacy, /In Settings, .Delete account/);
  assert.match(privacy, /We keep your account number and the time it was deleted, with nothing else/);
  assert.match(privacy, /18 or older/);
  assert.doesNotMatch(privacy, /under 13|within 30 days|To delete your account/);
  assert.match(page(TermsPage), /delete your account in Settings/);
});
