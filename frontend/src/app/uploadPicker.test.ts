import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";

import { ApiError } from "../lib/api";
import * as freePlan from "../lib/freePlan";
import * as uploadModule from "../lib/upload";

// Run the real Upload page with React state and service boundaries replaced. No DOM or new dependency.
type Handler = (event: Record<string, unknown>) => unknown;
interface Props {
  [name: string]: unknown;
  children?: unknown;
  className?: string;
  onClick?: Handler;
  onChange?: Handler;
}
interface Node { type: unknown; props: Props; parent: Node | null }

const runtime: { slots: unknown[]; next: number; opened: number } = { slots: [], next: 0, opened: 0 };
let polledDocument: { status: string; error_message: string | null } | undefined;
const Pass = ({ children }: Props) => children;
interface UploadHook {
  upload: (...args: unknown[]) => Promise<unknown>;
  uploading: boolean; progress: number; stage: string; error: string | null;
}
const idle: UploadHook = {
  upload: () => new Promise(() => {}), uploading: false, progress: 0, stage: "idle", error: null,
};
let uploadHook = idle;
let agreed = true;
const stubs: Record<string, unknown> = {
  react: {
    useState: (initial: unknown) => {
      const slot = runtime.next++;
      if (!(slot in runtime.slots)) runtime.slots[slot] = initial;
      return [runtime.slots[slot], (value: unknown) => { runtime.slots[slot] = value; }];
    },
    useCallback: (callback: unknown) => callback,
    useEffect: () => {},
    useRef: (initial: unknown) => ({ current: initial ?? { click: () => { runtime.opened++; } } }),
  },
  "next/navigation": { useRouter: () => ({}) },
  "@/hooks/useUploadDocument": {
    useUploadDocument: () => uploadHook,
  },
  "@/hooks/useDocuments": { usePollDocumentStatus: () => ({ document: polledDocument }) },
  "@/lib/supabase/client": {},
  "@/lib/analytics": {},
  "@/lib/freePlan": freePlan,
  "@/lib/upload": uploadModule,
  "@/lib/uploadConsent": {
    hasUploadConsent: () => agreed,
    setUploadConsent: (_userId: string | null, value: boolean) => { agreed = value; },
  },
  "@/components/upload/ConsentScreen": { ConsentScreen: "consent-screen" },
  "@/lib/utils": { cn: (...names: unknown[]) => names.filter(Boolean).join(" ") },
  "@/components/layout/AppShell": { AppShell: Pass, PageContainer: Pass, Section: Pass },
  "@/components/ui/button": { Button: "button" },
  "@/components/primitives-acx/CornerCrosshair": { CornerCrosshair: Pass },
};
const load = createRequire(import.meta.url);
const pageExports: { default?: () => unknown } = {};
vm.runInNewContext(
  ts.transpileModule(readFileSync(new URL("./upload/page.tsx", import.meta.url), "utf8"), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText,
  { exports: pageExports, require: (name: string) => stubs[name] ?? load(name) },
);
const UploadPage = pageExports.default;
assert.ok(UploadPage, "the Upload page must have a default export");

function render(): Node[] {
  runtime.next = 0;
  const nodes: Node[] = [];
  const walk = (value: unknown, parent: Node | null): void => {
    if (Array.isArray(value)) return value.forEach((child) => walk(child, parent));
    if (!value || typeof value !== "object" || !("props" in value) || !("type" in value)) return;
    const node: Node = { type: value.type, props: value.props as Props, parent };
    nodes.push(node);
    walk(node.props.children, node);
  };
  walk(UploadPage!(), null);
  return nodes;
}
const reset = () => { runtime.slots = []; runtime.opened = 0; uploadHook = idle; agreed = true; };
const text = (value: unknown): string =>
  Array.isArray(value) ? value.map(text).join("")
    : typeof value === "string" ? value
      : value && typeof value === "object" && "props" in value ? text((value.props as Props).children) : "";
const buttons = (nodes: Node[]) => nodes.filter((node) => node.type === "button");
const chooser = (nodes: Node[]) => {
  const found = buttons(nodes);
  assert.equal(found.length, 1, "Upload must render exactly one native button for choosing a file");
  return found[0];
};
// Native buttons turn Enter and Space into one bubbling click.
function click(target: Node) {
  let stopped = false;
  const event = { preventDefault() {}, stopPropagation: () => { stopped = true; } };
  for (let node: Node | null = target; node && !stopped; node = node.parent) node.props.onClick?.(event);
}

test("Upload offers one focusable button named for choosing a PDF or PowerPoint file", () => {
  reset();
  const { props } = chooser(render());
  assert.equal(props.type, "button");
  assert.ok(!props.disabled && props.tabIndex !== -1 && !props["aria-hidden"], "Tab must reach the button");
  const visible = text(props.children).trim();
  const name = String(props["aria-label"] ?? visible);
  assert.match(name, /PDF or PowerPoint file/);
  assert.ok(visible && name.toLowerCase().includes(visible.toLowerCase()), "the name must contain the visible words");
  assert.match(props.className ?? "", /focus-visible:outline-2/);
});

test("activating the button opens the file picker once", () => {
  reset();
  click(chooser(render()));
  assert.equal(runtime.opened, 1);
});

test("clicking elsewhere in the drop zone still opens the file picker once", () => {
  reset();
  const heading = render().find((node) => node.type === "h3");
  assert.ok(heading);
  click(heading);
  assert.equal(runtime.opened, 1);
});

test("a file being processed leaves nothing in the zone to focus or open", () => {
  reset();
  const input = render().find((node) => node.type === "input");
  assert.ok(input?.props.onChange);
  void input.props.onChange({ target: { files: [new File(["x"], "cells.pdf")] } });
  const nodes = render();
  assert.equal(buttons(nodes).length, 0);
  const zone = nodes.find((node) => node.props.onDrop);
  assert.ok(zone);
  click(zone);
  assert.equal(runtime.opened, 0);
});

test("Upload shows a failed document reason once, with a fallback for null", () => {
  try {
    for (const reason of ["No text could be extracted from the document", null]) {
      reset();
      runtime.slots = [false, { name: "scan.pdf", size: 1 }, "doc-failed"];
      polledDocument = { status: "failed", error_message: reason };
      const visible = text({ props: render()[0].props });
      assert.equal(visible.split(reason ?? "Processing failed").length - 1, 1);
      assert.match(visible, /Try another file/);
    }
  } finally {
    polledDocument = undefined;
    reset();
  }
});

const pdf = () => new File(["x"], "cells.pdf");
const settle = () => new Promise((resolve) => setImmediate(resolve));
async function pick(file: File) {
  const input = render().find((node) => node.type === "input");
  assert.ok(input?.props.onChange);
  input.props.onChange({ target: { files: [file], value: "cells.pdf" } });
  await settle();
}
const consentScreen = () => render().find((node) => node.type === "consent-screen")?.props as
  | { file: File; reason: string | null; onAgree: () => void; onBack: () => void }
  | undefined;

test("the first upload waits for consent, then sends the same file and remembers the answer", async () => {
  reset();
  agreed = false;
  const sent: unknown[][] = [];
  uploadHook = { ...idle, upload: (...args: unknown[]) => { sent.push(args); return new Promise(() => {}); } };
  const file = pdf();
  await pick(file);
  const screen = consentScreen();
  assert.ok(screen, "the consent screen must show");
  assert.equal(screen.file, file);
  assert.equal(screen.reason, null);
  assert.equal(sent.length, 0);

  screen.onAgree();
  assert.equal(consentScreen(), undefined);
  assert.deepEqual(sent.flat(), [file, true]);
  assert.equal(agreed, true);

  reset();
  uploadHook = { ...idle, upload: (...args: unknown[]) => { sent.push(args); return new Promise(() => {}); } };
  await pick(file);
  assert.equal(consentScreen(), undefined, "a remembered answer is not asked again");
  assert.equal(sent.length, 2);
});

test("going back from consent sends nothing and returns to the picker", async () => {
  reset();
  agreed = false;
  uploadHook = { ...idle, upload: () => assert.fail("nothing may be sent") };
  await pick(pdf());
  consentScreen()!.onBack();
  assert.equal(consentScreen(), undefined);
  assert.equal(agreed, false);
  chooser(render());
});

test("when the server has no consent on record the screen returns with the server's sentence", async () => {
  reset();
  uploadHook = { ...idle, upload: async () => { throw new ApiError("Please confirm first.", 403, "consent_required"); } };
  await pick(pdf());
  assert.equal(consentScreen()?.reason, "Please confirm first.");
  assert.equal(agreed, false);
});

test("a file that can never be uploaded does not ask for consent", async () => {
  reset();
  agreed = false;
  await pick(new File(["x"], "notes.txt"));
  assert.equal(consentScreen(), undefined);
});

test("a refused upload shows its sentence with a way to try again and a way back", async () => {
  reset();
  uploadHook = { ...idle, upload: async () => { throw new Error("refused"); } };
  await pick(pdf());
  uploadHook = { ...uploadHook, error: "Your storage is full." };
  const nodes = render();
  assert.equal(nodes.filter((node) => node.props.role === "alert").map((node) => text(node.props.children)).join(), "Your storage is full.");
  assert.deepEqual(buttons(nodes).map((node) => text(node.props.children).trim()), ["Try again", "Try another file"]);
});
