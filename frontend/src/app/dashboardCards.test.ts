import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import { createElement, type ComponentType, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import * as milestoneBadge from "@/components/primitives-acx/MilestoneBadge";
import * as statusPill from "@/components/primitives-acx/StatusPill";
import * as milestones from "@/lib/milestones";
import * as utils from "@/lib/utils";

// Render the real Dashboard page with its real cards; data hooks and unrelated components are replaced. No DOM or new dependency.
const statuses = ["ready", "pending", "processing", "failed"] as const;
type Status = (typeof statuses)[number];

const Pass = ({ children }: { children?: ReactNode }) => children;
const documents = statuses.map((status) => ({ id: `doc-${status}`, filename: `${status}.pdf`, ai_title: null, status }));
let progress: { document_id: string; mastery_percent: number; concepts_practiced: number }[] = [];
const stubs: Record<string, unknown> = {
  "next/navigation": { useRouter: () => ({}) },
  "@/hooks/useDocuments": { useDocuments: () => ({ documents, isLoading: false, error: null }) },
  "@/hooks/useDocumentProgress": { useDocumentProgressSummary: () => ({ summary: { documents: progress } }) },
  "@/hooks/useOnboarding": { useOnboarding: () => ({ onboarding: null, isLoading: false }) },
  "@/lib/supabase/client": {},
  "@/lib/utils": utils,
  "@/lib/milestones": milestones,
  "@/components/primitives-acx/StatusPill": statusPill,
  "@/components/primitives-acx/MilestoneBadge": milestoneBadge,
  "@/components/primitives-acx/Kbd": { Kbd: Pass },
  "@/components/primitives-acx/LivePill": { LivePill: Pass },
  "@/components/primitives-acx/StatCell": { StatCell: () => null },
  "@/components/ui/button": { Button: Pass },
  "@/components/ui/Skeleton": { Skeleton: () => null },
  "@/components/layout/AppShell": { AppShell: Pass, PageContainer: Pass, Section: Pass },
  "@/components/dashboard/SmartReviewCard": { SmartReviewCard: () => null },
};
const load = createRequire(import.meta.url);
const pageExports: { default?: ComponentType } = {};
vm.runInNewContext(
  ts.transpileModule(readFileSync(new URL("./dashboard/page.tsx", import.meta.url), "utf8"), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText,
  { exports: pageExports, require: (name: string) => stubs[name] ?? load(name) },
);
const DashboardPage = pageExports.default;
assert.ok(DashboardPage, "the Dashboard page must have a default export");

function card(status: Status): { href: string | undefined; text: string } {
  const html = renderToStaticMarkup(createElement(DashboardPage!));
  const grid = html.slice(html.indexOf("Your documents"));
  const link = (grid.match(/<a\b[\s\S]*?<\/a>/g) ?? []).find((tag) => tag.includes(`${status}.pdf`));
  assert.ok(link, `the ${status} document must have a card`);
  return { href: link.match(/\bhref="([^"]*)"/)?.[1], text: link.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'") };
}

for (const status of statuses) {
  test(`a ${status} document's card links to that document's page`, () => {
    assert.equal(card(status).href, `/dashboard/doc-${status}`);
  });
}

test("a failed card says it could not be processed, with or without a progress row", () => {
  // The backend returns a 0% progress row for every document, failed ones included.
  for (const rows of [[], [{ document_id: "doc-failed", mastery_percent: 0, concepts_practiced: 0 }]]) {
    progress = rows;
    const { text } = card("failed");
    assert.match(text, /Couldn't process\. See why/);
    assert.doesNotMatch(text, /No sessions yet|%/);
  }
});
