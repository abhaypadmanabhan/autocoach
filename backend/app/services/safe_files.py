"""Bounded Storage downloads and isolated parsers. No file body lives in the web process."""
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile, BadZipFile

import httpx

from app.core import limits
from app.core.supabase import supabase_admin

logger = logging.getLogger(__name__)


class FileRejected(ValueError):
    pass


def copy_stream(chunks, target, cap: int) -> int:
    size = 0
    for chunk in chunks:
        size += len(chunk)
        if size > cap:
            raise FileRejected("This file exceeds the size limit.")
        target.write(chunk)
    return size


@contextmanager
def stored_file(file_path: str, expected_bytes: int | None = None):
    cap = limits.limit_value("file_bytes")
    bucket = supabase_admin.storage.from_("documents")
    info = bucket.info(file_path)
    metadata = info.get("metadata") or {}
    size = int(metadata.get("size", info.get("size", -1)))
    if size <= 0 or size > cap or (expected_bytes is not None and size != expected_bytes):
        raise FileRejected("The stored file size does not match this upload.")
    signed = bucket.create_signed_url(file_path, 60)
    url = signed.get("signedURL") or signed.get("signedUrl") or signed.get("signed_url")
    if not url:
        raise OSError("Storage did not return a download link")
    with tempfile.TemporaryDirectory(prefix="autocoach-file-") as folder:
        path = Path(folder) / "source"
        started = time.monotonic()
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            with client.stream("GET", url) as response, path.open("wb") as target:
                response.raise_for_status()
                def chunks():
                    for chunk in response.iter_bytes(64 * 1024):
                        if time.monotonic() - started > 120:
                            raise FileRejected("The file download took too long. Please try again.")
                        yield chunk
                actual = copy_stream(chunks(), target, cap)
        if actual != size or (expected_bytes is not None and actual != expected_bytes):
            raise FileRejected("The stored file size does not match this upload.")
        yield path, actual


def check_zip(source, max_unzipped: int, max_entries: int = 10000) -> None:
    try:
        with ZipFile(source) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if "[Content_Types].xml" not in names or not any(n.startswith("ppt/") for n in names):
                raise FileRejected("This file could not be read as a PPTX document.")
            if len(entries) > max_entries or sum(e.file_size for e in entries) > max_unzipped:
                raise FileRejected("This presentation expands beyond the file safety limit.")
            actual = 0
            for entry in entries:
                with archive.open(entry) as stream:
                    while chunk := stream.read(64 * 1024):
                        actual += len(chunk)
                        if actual > max_unzipped:
                            raise FileRejected("This presentation expands beyond the file safety limit.")
    except (BadZipFile, RuntimeError, OSError) as error:
        raise FileRejected("This file could not be read as a PPTX document.") from error


def validate_content(path: Path, file_type: str) -> None:
    with path.open("rb") as source:
        prefix = source.read(5)
    if file_type == "pdf" and prefix == b"%PDF-":
        return
    if file_type == "pptx" and prefix[:2] == b"PK":
        # Even ZipFile's central-directory allocation belongs in the child.
        caps = {key: limits.limit_value(key) for key in
                ("unzipped_bytes", "extract_seconds", "extract_memory_bytes")}
        run_child(["pptx-check", str(path), json.dumps(caps)],
            seconds=caps["extract_seconds"], memory_bytes=caps["extract_memory_bytes"])
        return
    raise FileRejected("This file could not be read. Choose a PDF or PPTX file.")


def run_child(command: list[str], *, seconds: float, memory_bytes: int) -> dict:
    # The child sets the address-space ceiling before importing either parser.
    environment = dict(os.environ, LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="", LANGFUSE_HOST="")
    try:
        result = subprocess.run([sys.executable, "-m", "app.services.extraction_child",
            str(memory_bytes), *command], timeout=seconds, capture_output=True, text=True, env=environment)
    except subprocess.TimeoutExpired:
        raise FileRejected("This file took too long to read. Try a smaller file.") from None
    if "extraction.memory_limit_unavailable_development" in result.stderr:
        logger.warning("Extraction memory limit is unavailable in development; the timeout remains active")
    if result.returncode:
        raise FileRejected("This file could not be read within the file safety limits.")
    try:
        data = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise FileRejected("This file could not be read.") from None
    if data.get("error"):
        raise FileRejected(data["error"])
    return data


def extract_isolated(file_type: str, path: Path) -> tuple[list[dict], int]:
    caps = {key: limits.limit_value(key) for key in
            ("pdf_pages", "pptx_slides", "unzipped_bytes", "extract_seconds", "extract_memory_bytes")}
    data = run_child([file_type, str(path), json.dumps(caps)],
        seconds=caps["extract_seconds"], memory_bytes=caps["extract_memory_bytes"])
    return data["units"], data["count"]
