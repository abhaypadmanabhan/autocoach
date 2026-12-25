import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const sourceRoot = fileURLToPath(new URL("../", import.meta.url));
const source = (path: string) => readFileSync(join(sourceRoot, path), "utf8");
const theme = source("app/globals.css").match(/@theme\b[^{}]*\{([^}]+)\}/)?.[1];
assert.ok(theme, "globals.css must contain the Tailwind theme");
const spacing = new Map(
  [...theme.matchAll(/--spacing-(\d+):\s*([\d.]+)px\s*;/g)]
    .map((match) => [match[1], Number(match[2])] as const),
);
assert.ok(spacing.size > 0, "must read the app's spacing overrides");

// Tailwind v4 uses N * 0.25rem (4px) unless --spacing-N overrides it.
function pixels(className: string): number {
  const literal = className.match(/^[hw]-\[([\d.]+)px\]$/);
  if (literal) return Number(literal[1]);
  const scale = className.match(/^[hw]-([\d.]+)$/);
  assert.ok(scale, `Unsupported control dimension: ${className}`);
  return spacing.get(scale[1]) ?? Number(scale[1]) * 4;
}

function dimension(classes: string, axis: "h" | "w"): number {
  const matches = classes.split(/\s+/).filter((name) => name.startsWith(`${axis}-`));
  assert.equal(matches.length, 1, `Expected one ${axis} class in: ${classes}`);
  return pixels(matches[0]);
}

const sizes = source("components/ui/button.tsx").match(/size:\s*\{([^}]+)\}/)?.[1];
assert.ok(sizes, "Button size variants must be present");
const variants = new Map(
  [...sizes.matchAll(/(?:"([\w-]+)"|([\w-]+)):\s*"([^"]+)"/g)]
    .map((match) => [match[1] ?? match[2], match[3]]),
);
for (const [size, height] of [
  ["default", 36], ["icon", 36], ["sm", 28],
  ["icon-sm", 28], ["lg", 40], ["xl", 48],
] as const) {
  test(`Button ${size} height is ${height}px`, () => {
    const classes = variants.get(size);
    assert.ok(classes, `Missing Button size: ${size}`);
    assert.equal(dimension(classes, "h"), height);
    if (size === "icon" || size === "icon-sm") {
      assert.equal(dimension(classes, "w"), height);
    }
  });
}

test("Input base height is 36px", () => {
  const classes = source("components/ui/input.tsx").match(/className=\{cn\(\s*"([^"]+)"/)?.[1];
  assert.ok(classes, "Input base classes must be present");
  assert.equal(dimension(classes, "h"), 36);
});

test("Input caller height overrides stay at 32 or 36px", () => {
  const violations: string[] = [];
  function scan(directory: string) {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) {
        scan(path);
      } else if (entry.name.endsWith(".tsx")) {
        const text = readFileSync(path, "utf8");
        // Inputs use self-closing JSX; limit the check to literal className props.
        for (const input of text.matchAll(/<Input\b[\s\S]*?\/>/g)) {
          const classes = input[0].match(/className="([^"]*)"/)?.[1];
          if (!classes) continue;
          for (const name of classes.split(/\s+/).filter((name) => name.startsWith("h-"))) {
            const height = pixels(name);
            if (height !== 32 && height !== 36) {
              const line = text.slice(0, input.index).split("\n").length;
              violations.push(`${relative(sourceRoot, path)}:${line}: ${name} resolves to ${height}px`);
            }
          }
        }
      }
    }
  }
  scan(sourceRoot);
  assert.deepEqual(violations, [], violations.join("\n"));
});
