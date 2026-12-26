import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { storageFilename } from "./storageFilename.mjs";

const vectors: { filename: string; slug: string }[] = JSON.parse(readFileSync(
  new URL("../../../ios/AutoCoachTests/Fixtures/upload-filenames.json", import.meta.url), "utf8",
));

test("the shared filename vectors keep their storage slugs", () => {
  assert.ok(vectors.length > 0);
  for (const { filename, slug } of vectors) assert.equal(storageFilename(filename), slug, filename);
});
