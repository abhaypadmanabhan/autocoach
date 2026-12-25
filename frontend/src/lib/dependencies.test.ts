import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

type Manifest = {
  dependencies: Record<string, string>;
  devDependencies: Record<string, string>;
};

const manifest = JSON.parse(
  readFileSync(new URL("../../package.json", import.meta.url), "utf8"),
) as Manifest;
const lockfile = JSON.parse(
  readFileSync(new URL("../../package-lock.json", import.meta.url), "utf8"),
) as {
  packages: Record<string, Partial<Manifest> & {
    version?: string;
    hasInstallScript?: boolean;
  }>;
};

test("lockfile root dependency ranges match package.json", () => {
  assert.deepEqual(lockfile.packages[""].dependencies, manifest.dependencies);
  assert.deepEqual(lockfile.packages[""].devDependencies, manifest.devDependencies);
});

function assertAtLeast(actual: string | undefined, minimum: string, label: string) {
  assert.ok(actual, `${label} is missing`);
  // These approved dependencies use stable versions and caret range floors.
  assert.match(actual, /^\^?\d+\.\d+\.\d+$/, `${label} has an unsupported version`);
  const parts = actual.replace(/^\^/, "").split(".").map(Number);
  const floor = minimum.split(".").map(Number);
  const difference = parts.map((part, index) => part - floor[index]).find((part) => part !== 0) ?? 0;
  assert.ok(difference >= 0, `${label}: ${actual} must be >= ${minimum}`);
}

const minimumVersions = {
  "@ai-sdk/openai": "3.0.149",
  ai: "6.0.347",
  "@hookform/resolvers": "5.9.2",
  "date-fns": "4.4.0",
  motion: "12.43.0",
};

for (const [name, minimum] of Object.entries(minimumVersions)) {
  test(`${name} range floor and locked version meet the approved minimum`, () => {
    assertAtLeast(manifest.dependencies[name], minimum, `${name} range floor`);
    assertAtLeast(lockfile.packages[`node_modules/${name}`]?.version, minimum, `${name} locked version`);
  });
}

test("only the existing core-js and unrs-resolver packages have install scripts", () => {
  const allowed = new Set(["core-js", "unrs-resolver"]);
  for (const [path, entry] of Object.entries(lockfile.packages)) {
    if (entry.hasInstallScript) {
      assert.ok(allowed.has(path.split("node_modules/").pop() ?? ""), `${path} adds an install script`);
    }
  }
});
