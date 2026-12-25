import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

test("document CTAs keep their height on phones and share the desktop row", () => {
  const source = readFileSync(new URL("./dashboard/[id]/page.tsx", import.meta.url), "utf8");
  const wrapper = [...source.matchAll(/<div className="([^"]*)">([\s\S]*?)<\/div>/g)]
    .find(([, className]) => {
      const tokens = className.split(/\s+/);
      return tokens.includes("flex-col") && tokens.includes("sm:flex-row");
    });
  assert.ok(wrapper, "document CTAs must stack on phones and form a desktop row");

  const buttons = [...wrapper[2].matchAll(/<Button\b([\s\S]*?)<\/Button>/g)]
    .filter(([, button]) => /\bsize="xl"/.test(button));
  assert.equal(buttons.length, 2, "both document CTAs must retain the 48px xl size");

  for (const [, button] of buttons) {
    const className = button.match(/\bclassName="([^"]*)"/)?.[1];
    assert.ok(className, "each CTA must have layout classes");
    const tokens = className.split(/\s+/);
    assert.ok(!tokens.includes("flex-1"), "phone CTAs must not collapse via a zero flex basis");
    assert.ok(tokens.includes("sm:flex-1"), "desktop CTAs must share the row equally");
    assert.ok(tokens.includes("justify-between"), "CTA labels and counts must stay separated");
  }
});
