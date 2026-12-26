"""The backend is the only producer of authorized Storage paths."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID
import unittest

import httpx
from storage3 import SyncStorageClient

from app.core import uploads

USER = "11111111-1111-1111-1111-111111111111"
UPLOAD = "22222222-2222-4222-8222-222222222222"


class StorageFilenameContractTests(unittest.TestCase):
    def test_backend_slugs_round_trip_through_storage3(self):
        vectors = [
            ("Résumé – Week 2 [final] #3.pdf", "resume-week-2-final-3.pdf"),
            ("Résumé.pdf", "resume.pdf"), ("Coach’s notes.pdf", "coachs-notes.pdf"),
            ("Week 2 ?#%+ slides.PPTX", "week-2-slides.pptx"),
            ("query?notes.pdf", "query-notes.pdf"), ("fragment#notes.pdf", "fragment-notes.pdf"),
            ("percent%20notes.pdf", "percent-20notes.pdf"),
            ("folder\\notes.pdf", "folder-notes.pdf"), ("folder/notes.pdf", "folder-notes.pdf"),
            ("../notes.pdf", "notes.pdf"), (".pdf", "document.pdf"),
            ("....pdf", "document.pdf"), ("你好.pdf", "document.pdf")]
        requests = []
        def rpc(_name, args):
            return {"allowed": True, "id": UPLOAD, "user_id": USER,
                "file_path": args["p_path"], "declared_bytes": 10, "status": "pending", "expires_at": "later"}
        def download(request):
            requests.append(request)
            return httpx.Response(200, content=b"fixture document")
        with patch.object(uploads, "limit_value", return_value=20971520), \
             patch.object(uploads, "plan_of", return_value="free"), \
             patch.object(uploads, "uuid4", return_value=UUID(UPLOAD)), \
             patch.object(uploads, "_rpc", side_effect=rpc), \
             httpx.Client(transport=httpx.MockTransport(download)) as http:
            storage = SyncStorageClient("https://storage.autocoach.test/storage/v1/", {}, http_client=http)
            for filename, slug in vectors:
                with self.subTest(filename=filename):
                    grant = uploads.authorize(USER, filename, filename.rsplit(".", 1)[-1].lower(), 10, True)
                    key = f"{USER}/{UPLOAD}/{slug}"
                    self.assertEqual(grant.file_path, key)
                    self.assertEqual(storage.from_("documents").download(key), b"fixture document")
                    self.assertEqual(requests[-1].url.path, f"/storage/v1/object/documents/{key}")
                    self.assertEqual(requests[-1].url.query, b"")
                    self.assertEqual(requests[-1].url.fragment, "")

    def test_unsupported_extensions_never_produce_storage_keys(self):
        from fastapi import HTTPException
        for filename in ("notes.docx", "notes.pdf.exe", "notes", "notes.pdf?x"):
            with self.subTest(filename=filename), self.assertRaises(HTTPException):
                uploads.authorize(USER, filename, "pdf", 10, True)
