import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { StorageClient } from "@supabase/storage-js";

// Execute the real hook with only its service/React boundaries replaced.
// No DOM, credentials, network, or additional test dependency is needed.
const source = readFileSync(new URL("../hooks/useUploadDocument.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

test("upload hook uses Storage-safe unique keys and registers original filenames", async () => {
  const uploads: { path: string; file: File }[] = [];
  const registrations: { filename: string; file_path: string; file_type: string; file_size: number }[] = [];
  const invalidations: string[] = [];
  let nextID = 0;
  class ApiError extends Error {}
  const dependencies: Record<string, unknown> = {
    react: {
      useState: (value: unknown) => [value, () => {}],
      useCallback: (callback: unknown) => callback,
    },
    swr: { useSWRConfig: () => ({ mutate: async (key: string) => { invalidations.push(key); } }) },
    uuid: { v4: () => `00000000-0000-4000-8000-${String(++nextID).padStart(12, "0")}` },
    "@/lib/supabase/client": {
      createBrowserClient: () => ({
        auth: { getUser: async () => ({ data: { user: { id: "fixture-user" } }, error: null }) },
        storage: { from: (bucket: string) => {
          assert.equal(bucket, "documents");
          return { upload: async (path: string, file: File, options: { upsert: boolean }) => {
            assert.equal(options.upsert, false);
            uploads.push({ path, file });
            // Exercise the installed client's upload path builder; intercept only fetch.
            const storage = new StorageClient("https://storage.autocoach.test/storage/v1", {},
              async (input) => {
                const url = new URL(input instanceof Request ? input.url : String(input));
                assert.equal(url.search, "", path);
                assert.equal(url.hash, "", path);
                assert.equal(decodeURIComponent(url.pathname), `/storage/v1/object/${bucket}/${path}`);
                assert.match(path, /^[A-Za-z0-9_/!.*'() &$=@;:+,?-]*$/);
                return new Response(JSON.stringify({ Id: "fixture-id", Key: `${bucket}/${path}` }), {
                  status: 200, headers: { "Content-Type": "application/json" },
                });
              });
            return storage.from(bucket).upload(path, file, options);
          } };
        } },
      }),
    },
    "@/lib/api": {
      ApiError,
      apiFetch: async (path: string, options: { method: string; body: typeof registrations[number] }) => {
        assert.equal(path, "/documents/register");
        assert.equal(options.method, "POST");
        registrations.push(options.body);
        return { id: `document-${nextID}`, ...options.body };
      },
    },
    "@/lib/analytics": { analytics: { capture: () => {} } },
  };
  const exports: Record<string, unknown> = {};
  vm.runInNewContext(compiled, {
    exports,
    require: (name: string) => {
      assert.ok(name in dependencies, `Unexpected dependency: ${name}`);
      return dependencies[name];
    },
  });
  const { uploadDocument } = (exports.useUploadDocument as () => {
    uploadDocument: (file: File) => Promise<unknown>;
  })();
  // Same vectors as DocumentUploadTests on iOS.
  const cases = [
    ["Résumé – Week 2 [final] #3.pdf", "Resume - Week 2 -final- -3.pdf"],
    ["Re\u0301sume\u0301.pdf", "Resume.pdf"],
    ["Coach’s notes.pdf", "Coach-s notes.pdf"],
    ["Week 2 ?#%+ slides.PPTX", "Week 2 -+ slides.PPTX"],
    ["query?notes.pdf", "query-notes.pdf"],
    ["fragment#notes.pdf", "fragment-notes.pdf"],
    ["percent%20notes.pdf", "percent-20notes.pdf"],
    ["folder\\notes.pdf", "folder-notes.pdf"],
    [".pdf", "document.pdf"],
    ["....pdf", "document.pdf"],
    ["你好.pdf", "document.pdf"],
  ];
  for (const [filename, slug] of [...cases, cases[0]]) {
    const file = new File(["%PDF-1.4 fixture"], filename);
    await uploadDocument(file);
    const upload = uploads.at(-1)!;
    const registration = registrations.at(-1)!;
    assert.match(upload.path, /^fixture-user\/00000000-0000-4000-8000-\d{12}-/);
    assert.equal(upload.path.split("/").at(-1)!.slice(37), slug, filename);
    assert.equal(upload.file, file);
    assert.equal(registration.filename, filename);
    assert.equal(registration.file_path, upload.path);
    assert.equal(registration.file_type, filename.endsWith("PPTX") ? "pptx" : "pdf");
    assert.equal(registration.file_size, file.size);
  }
  assert.equal(new Set(uploads.map(({ path }) => path)).size, cases.length + 1);
  assert.equal(invalidations.length, cases.length + 1);
  assert.ok(invalidations.every((key) => key === "/documents/"));
});
