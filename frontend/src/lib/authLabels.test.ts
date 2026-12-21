import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

test("form labels and auth helper labels avoid uppercase mono typography", () => {
  const sourceRoot = fileURLToPath(new URL("../", import.meta.url));
  const violations: string[] = [];

  for (const file of [
    "components/ui/label.tsx",
    "app/(auth)/login/page.tsx",
    "app/(auth)/signup/page.tsx",
    "app/(auth)/forgot-password/page.tsx",
    "app/(auth)/reset-password/page.tsx",
  ]) {
    const source = readFileSync(join(sourceRoot, file), "utf8");
    const lines = new Set<number>();
    // Include template strings: the strength label previously appended a dynamic colour.
    for (const match of source.matchAll(/"[^"]*"|'[^']*'|`[^`]*`/g)) {
      if (/\bfont-mono\b/.test(match[0]) && /\buppercase\b/.test(match[0])) {
        lines.add(source.slice(0, match.index).split("\n").length);
      }
    }
    if (file === "components/ui/label.tsx") {
      for (const match of source.matchAll(/\bmono\s*:/g)) {
        lines.add(source.slice(0, match.index).split("\n").length);
      }
    }
    for (const line of lines) violations.push(`${file}:${line}: uppercase mono label`);
  }

  const monoCallers: string[] = [];
  function scan(directory: string) {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) {
        scan(path);
      } else if (/\.tsx?$/.test(entry.name)) {
        const source = readFileSync(path, "utf8");
        for (const match of source.matchAll(/\bvariant\s*=\s*["']mono["']/g)) {
          monoCallers.push(`${relative(sourceRoot, path)}:${source.slice(0, match.index).split("\n").length}`);
        }
      }
    }
  }
  scan(join(sourceRoot, "app"));
  if (monoCallers.length > 0) {
    violations.push(`variant="mono" callers (${monoCallers.length}):\n${monoCallers.join("\n")}`);
  }

  assert.deepEqual(violations, [], `Label typography violations (${violations.length}):\n${violations.join("\n")}`);
});
