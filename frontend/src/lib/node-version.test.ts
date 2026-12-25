import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const frontend = new URL("../../", import.meta.url);
const read = (path: string) => readFileSync(new URL(path, frontend), "utf8");

test("Node engines require registerHooks support and cap supported majors at 24", () => {
  assert.equal(JSON.parse(read("package.json")).engines?.node, "^22.15.0 || ^24.0.0");
});

test("the nvm pin selects Node 22.15+ or 24", () => {
  const version = read(".nvmrc").trim();
  assert.match(version, /^\d+(?:\.\d+){0,2}$/);
  const [major, minor = 0] = version.split(".").map(Number);
  assert.ok((major === 22 && minor >= 15) || major === 24, `Unsupported Node pin: ${version}`);
});

test("the lockfile root engines match the package manifest", () => {
  assert.deepEqual(
    JSON.parse(read("package-lock.json")).packages[""].engines,
    JSON.parse(read("package.json")).engines,
  );
});

test("every CI setup-node step uses the shared nvm pin", () => {
  const steps = read("../.github/workflows/ci.yml")
    .split(/^\s*-\s+/m)
    .filter((step) => /^\s*uses:\s*actions\/setup-node@/m.test(step));
  assert.ok(steps.length > 0, "CI must set up Node");
  for (const step of steps) {
    assert.match(step, /^\s*node-version-file:\s*frontend\/\.nvmrc\s*$/m);
    assert.doesNotMatch(step, /^\s*node-version:/m);
  }
});
