import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import NotFound, { metadata } from "./not-found";

test("the not-found page brands the error and gives the learner a way back", () => {
  const html = renderToStaticMarkup(createElement(NotFound));

  assert.match(html, /AutoCoach/);
  assert.match(html, /<h1\b/);
  assert.match(html, /This page isn(?:&#x27;|&#39;|')t here\./);
  assert.match(html, /The link may be old or mistyped\. Your documents and quizzes are safe\./);
  assert.match(html, /href="\/dashboard"[^>]*>Go to your dashboard<\/a>/);
  assert.match(html, /href="\/"[^>]*>Back to home<\/a>/);
  assert.doesNotMatch(html, /class="[^"]*\bkicker\b/);
  assert.equal(metadata.title, "Page not found — AutoCoach");
});
