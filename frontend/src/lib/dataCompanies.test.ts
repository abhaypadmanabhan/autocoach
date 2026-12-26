import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { ConsentScreen } from "../components/upload/ConsentScreen";
import { AI_PROMISE, DATA_COMPANIES } from "./dataCompanies";

const text = (html: string) => html.replace(/<[^>]+>/g, "").replaceAll("&#x27;", "'");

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
