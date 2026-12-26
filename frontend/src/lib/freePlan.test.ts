import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import LandingPage from "../app/page";
import { FREE_PLAN, PASSES_NOTE } from "./freePlan";

test("the free plan lists the limits the backend starts with", () => {
  for (const limit of [
    "2 documents", "5 quizzes a day", "5 review sessions a day", "Files up to 20 MB", "250 MB of storage",
    "Free-text answers graded by AI",
  ]) assert.ok(FREE_PLAN.includes(limit), limit);
});

test("landing pricing shows the free plan, no price, and nothing to buy", () => {
  const html = renderToStaticMarkup(createElement(LandingPage));
  const pricing = html.match(/<section id="pricing"[\s\S]*?<\/section>/)?.[0];
  assert.ok(pricing);
  for (const item of FREE_PLAN) assert.ok(pricing.includes(item), item);
  assert.ok(pricing.includes(PASSES_NOTE));
  assert.doesNotMatch(pricing, /[$]\d|month|coming soon|<button/i);
  assert.deepEqual([...pricing.matchAll(/href="([^"]+)"/g)].map((match) => match[1]), ["/signup"]);
});

test("Settings shows the same plan and no button that does nothing", () => {
  const source = readFileSync(new URL("../app/settings/page.tsx", import.meta.url), "utf8");
  assert.match(source, /FREE_PLAN\.map/);
  assert.match(source, /\{PASSES_NOTE\}/);
  assert.doesNotMatch(source, /Coming soon/);
});

test("no screen promises more than the plan gives", () => {
  const sourceRoot = fileURLToPath(new URL("../", import.meta.url));
  // Written so that this file does not contain the phrases it looks for.
  const banned = /un[l]imited|[$]8|cancel[ ]pro/i;
  const found = readdirSync(sourceRoot, { recursive: true, encoding: "utf8" })
    .filter((path) => /\.(tsx?|mjs|css)$/.test(path) && banned.test(readFileSync(join(sourceRoot, path), "utf8")));
  assert.deepEqual(found.map((path) => relative(".", path)), []);
});
