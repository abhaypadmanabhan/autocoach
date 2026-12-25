"""Real web slug producer -> storage3 parser/download; no credentials or network."""
import json
from pathlib import Path
import subprocess
import unittest
from urllib.parse import unquote, urlsplit

import httpx
from storage3 import SyncStorageClient

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "ios/AutoCoachTests/Fixtures/upload-filenames.json"
USER = "11111111-1111-1111-1111-111111111111"
UPLOAD = "22222222-2222-4222-8222-222222222222"


class StorageFilenameContractTests(unittest.TestCase):
    def test_shared_slugs_round_trip_through_backend_storage3(self):
        vectors = json.loads(VECTORS.read_text())
        # Import the production producer, not a Python copy of its regular expression.
        producer = (ROOT / "frontend/src/lib/storageFilename.mjs").as_uri()
        result = subprocess.run(
            ["node", "--input-type=module", "-e",
             f'import {{ storageFilename }} from {json.dumps(producer)}; '
             'let input = ""; for await (const chunk of process.stdin) input += chunk; '
             'console.log(JSON.stringify(JSON.parse(input).map(({filename}) => storageFilename(filename))));'],
            input=json.dumps(vectors), capture_output=True, text=True, check=True,
        )
        slugs = json.loads(result.stdout)
        requests = []

        def download(request):
            requests.append(request)
            return httpx.Response(200, content=b"fixture document")

        with httpx.Client(transport=httpx.MockTransport(download)) as http:
            storage = SyncStorageClient("https://storage.autocoach.test/storage/v1/", {}, http_client=http)
            for vector, slug in zip(vectors, slugs, strict=True):
                with self.subTest(filename=vector["filename"]):
                    key = f"{USER}/{UPLOAD}-{slug}"
                    self.assertEqual(slug, vector["slug"])
                    self.assertTrue(key.startswith(f"{USER}/"))
                    self.assertNotIn("\\", key)
                    self.assertFalse({".", ".."}.intersection(key.split("/")))
                    self.assertEqual(key.count("/"), 1)
                    parsed = urlsplit(key)
                    self.assertEqual((parsed.query, parsed.fragment), ("", ""))
                    self.assertNotIn("%", key)
                    self.assertIn(Path(slug).suffix.lower(), {".pdf", ".pptx"})
                    self.assertEqual(storage.from_("documents").download(key), b"fixture document")
                    self.assertEqual(requests[-1].url.path, f"/storage/v1/object/documents/{key}")
                    raw = requests[-1].url.raw_path
                    prefix = b"/storage/v1/object/documents/"
                    self.assertTrue(raw.startswith(prefix), raw)
                    self.assertEqual(
                        [unquote(part) for part in raw[len(prefix):].decode("ascii").split("/")],
                        [USER, f"{UPLOAD}-{slug}"],
                    )
                    self.assertEqual(requests[-1].url.query, b"")
                    self.assertEqual(requests[-1].url.fragment, "")

    def test_unsupported_extensions_never_produce_storage_keys(self):
        producer = (ROOT / "frontend/src/lib/storageFilename.mjs").as_uri()
        result = subprocess.run(
            ["node", "--input-type=module", "-e",
             f'import {{ storageFilename }} from {json.dumps(producer)}; '
             'for (const name of ["notes.docx", "notes.pdf.exe", "notes", "notes.pdf?x"]) { '
             'try { storageFilename(name); process.exitCode = 1; } catch {} }'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
