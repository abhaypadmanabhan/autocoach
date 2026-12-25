import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("./globals.css", import.meta.url), "utf8")
  .replace(/\/\*[\s\S]*?\*\//g, "");

// Track brace depth so nested rules cannot be mistaken for unlayered resets.
const blocks: { selector: string; body: string; parents: string[] }[] = [];
const stack: { selector: string; start: number }[] = [];
let start = 0;
for (const match of css.matchAll(/[{};]/g)) {
  const index = match.index;
  if (match[0] === "{") {
    stack.push({ selector: css.slice(start, index).trim(), start: index + 1 });
  } else if (match[0] === "}") {
    const block = stack.pop();
    assert.ok(block, "CSS braces must be balanced");
    blocks.push({
      selector: block.selector,
      body: css.slice(block.start, index),
      parents: stack.map((parent) => parent.selector),
    });
  }
  start = index + 1;
}
assert.equal(stack.length, 0, "CSS braces must be balanced");

test("link and button resets do not override layered colour and font utilities", () => {
  const unlayered = blocks.filter((block) => block.parents.length === 0
    && !block.selector.startsWith("@"));
  for (const block of unlayered) {
    assert.doesNotMatch(
      block.selector,
      /(?:^|[\s>+~,(])(?:a|button)(?=$|[\s.#:[>+~,)])/,
      `link and button type selectors must be layered: ${block.selector}`,
    );
  }
});

for (const element of ["a", "button"]) {
  test(`${element} inherits its default colour in the base layer`, () => {
    const reset = blocks.find((block) => block.selector === element
      && block.parents.length === 1 && block.parents[0] === "@layer base");
    assert.ok(reset, `${element} reset must be inside @layer base`);
    assert.match(reset.body, /(?:^|;)\s*color\s*:\s*inherit\s*(?:;|$)/);
  });
}
