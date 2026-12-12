import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, relative } from "node:path";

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
          // Also catch a number expression followed by a slash and a tag or label expression.
          if (/\b\d{2} \/ /.test(line) || /\}\s*\/\s*[<{]/.test(line)) {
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
