import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, relative } from "node:path";
import type * as NumberedKickers from "./numberedKickers";

// Loaded by URL for the same reason as correctOption.test.ts.
const { isNumberedKickerLine } = (await import(
  new URL("./numberedKickers.ts", import.meta.url).href
)) as typeof NumberedKickers;

for (const [line, expected] of [
  ["01 / DASHBOARD", true],
  ["{n} / {title.toUpperCase()}", true],
  ['{String(groupIdx + 1).padStart(2, "0")} / {group}', true],
  ["{n} / <span>", true],
  ['{String(n).padStart(2, "0")} / {text}', true],
  ["{n} / {label}", true],
  ["{n} / {name}", true],
  ["{n} / {group}", true],
  ["{n} / {section}", true],
  ["{n} / {heading}", true],
  ["{a} / {b}", false],
  ["{correct} / {total}", false],
  ["{currentIndex + 1} / {totalQuestions}", false],
] as const) {
  test(`numbered kicker guard: ${line}`, () => {
    assert.equal(isNumberedKickerLine(line), expected);
  });
}

test("screens and components do not contain numbered kickers", () => {
  const sourceRoot = fileURLToPath(new URL("../", import.meta.url));
  const violations: string[] = [];

  function scan(directory: string) {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) {
        scan(path);
      } else if (entry.name.endsWith(".tsx")) {
        readFileSync(path, "utf8").split("\n").forEach((line, index) => {
          if (isNumberedKickerLine(line)) {
            violations.push(`${relative(sourceRoot, path)}:${index + 1}`);
          }
        });
      }
    }
  }

  scan(join(sourceRoot, "app"));
  scan(join(sourceRoot, "components"));
  assert.deepEqual(violations, [], `Numbered kickers found (${violations.length}):\n${violations.join("\n")}`);
});
