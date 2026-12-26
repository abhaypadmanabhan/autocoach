import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";

import * as account from "../lib/account";

process.env.NEXT_PUBLIC_SUPABASE_URL = "https://supabase.autocoach.test";
process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY = "fixture";

// Run the real confirmation with its real deletion and request code. Only React and the controls are replaced.
interface Props { [name: string]: unknown; children?: unknown }
interface Element { type: unknown; props: Props }
const slots: unknown[] = [];
let next = 0;
const controls = new Proxy({}, { get: (_target, name) => String(name) });
const stubs: Record<string, unknown> = {
  react: {
    useState: (initial: unknown) => {
      const slot = next++;
      if (!(slot in slots)) slots[slot] = initial;
      return [slots[slot], (value: unknown) => { slots[slot] = value; }];
    },
  },
  "@/components/ui/alert-dialog": controls,
  "@/components/ui/button": controls,
  "@/components/ui/input": controls,
  "@/components/ui/label": controls,
  "@/lib/account": account,
  "@/lib/supabase/client": { createBrowserClient: () => ({ auth: { signOut: async () => ({ error: null }) } }) },
  "@/lib/uploadConsent": { setUploadConsent: () => {} },
};
const load = createRequire(import.meta.url);
const exports: { DeleteAccount?: (props: { userId: string }) => unknown } = {};
vm.runInNewContext(
  ts.transpileModule(readFileSync(new URL("../components/settings/DeleteAccount.tsx", import.meta.url), "utf8"), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText,
  { exports, require: (name: string) => (name in stubs ? stubs[name] : load(name)), window: { location: {} } },
);

function elements(node: unknown, found: Element[] = []): Element[] {
  if (Array.isArray(node)) node.forEach((child) => elements(child, found));
  else if (node && typeof node === "object" && "props" in node) {
    const element = node as Element;
    found.push(element);
    elements(element.props.children, found);
  }
  return found;
}
function screen() {
  next = 0;
  const all = elements(exports.DeleteAccount!({ userId: "student" }));
  const one = (type: string, match: (props: Props) => boolean = () => true) =>
    all.find((element) => element.type === type && match(element.props))?.props;
  return {
    dialog: one("AlertDialog")!, form: one("form")!, input: one("Input")!, keep: one("AlertDialogCancel")!,
    submit: one("Button", (props) => props.type === "submit")!, alert: one("p", (props) => props.role === "alert"),
  };
}
const call = (handler: unknown, ...args: unknown[]) => (handler as (...values: unknown[]) => unknown)(...args);
const settle = async () => { for (let turn = 0; turn < 50; turn += 1) await new Promise((done) => setImmediate(done)); };

test("a deletion that never answers gives the confirmation back with a sentence", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(globalThis, "fetch", () => new Promise(() => {}));
  call(screen().dialog.onOpenChange, true);
  call(screen().input.onChange, { target: { value: "DELETE" } });
  void call(screen().form.onSubmit, { preventDefault() {} });
  await settle();
  assert.equal(screen().keep.disabled, true, "nothing can be pressed while the deletion runs");

  t.mock.timers.tick(30_000);
  await settle();
  const after = screen();
  assert.match(String(after.alert?.children), /can't tell whether your account was deleted/);
  assert.equal(after.input.disabled, false);
  assert.equal(after.keep.disabled, false);
  assert.equal(after.submit.disabled, false, "the student can try again");
  call(after.dialog.onOpenChange, false);
  assert.equal(screen().dialog.open, false);
});
