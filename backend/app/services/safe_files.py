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
import selectors
import signal
from threading import BoundedSemaphore

from app.config import get_settings
from app.services.file_validation import FileRejected, check_zip

import httpx

from app.core import limits
from app.core.supabase import supabase_admin

logger = logging.getLogger(__name__)


# 2M characters may need 24M bytes with JSON surrogate escaping, plus
# per-unit metadata. 32 MiB fits the maximum extraction without unbounded pipes.
MAX_CHILD_OUTPUT_BYTES = 32 * 1024 * 1024
_CHILD_SLOTS = BoundedSemaphore(get_settings().extraction_children_limit)
_BACKEND = Path(__file__).resolve().parents[2]


def _is_hosted() -> bool:
    return "RAILWAY_ENVIRONMENT_NAME" in os.environ or get_settings().environment not in {"development", "test"}


def _child_environment() -> dict[str, str]:
    allowed = {key: os.environ[key] for key in
        ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP") if key in os.environ}
    allowed.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    return allowed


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
    with _CHILD_SLOTS:
        arguments = [sys.executable, "-m", "app.services.extraction_child", str(memory_bytes),
                     *command, "hosted" if _is_hosted() else "local"]
        process = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, env=_child_environment(), cwd=_BACKEND, start_new_session=True)
        output = bytearray()
        deadline = time.monotonic() + seconds
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise FileRejected("This file took too long to read. Try a smaller file.")
                    if not selector.select(remaining):
                        raise FileRejected("This file took too long to read. Try a smaller file.")
                    room = MAX_CHILD_OUTPUT_BYTES - len(output)
                    if room <= 0:
                        raise FileRejected("This file produced too much extraction output.")
                    chunk = os.read(process.stdout.fileno(), min(64 * 1024, room))
                    if not chunk:
                        break
                    output.extend(chunk)
                process.wait(timeout=max(0.001, deadline-time.monotonic()))
            if process.returncode:
                raise FileRejected("This file could not be read within the file safety limits.")
            try:
                data = json.loads(output)
            except (ValueError, UnicodeError):
                raise FileRejected("This file could not be read.") from None
            if not isinstance(data, dict):
                raise FileRejected("This file could not be read.")
            if data.get("memory_limit_warning"):
                logger.warning("Extraction memory limit is unavailable in development; the timeout remains active")
            if data.get("error"):
                raise FileRejected(data["error"])
            return data
        except subprocess.TimeoutExpired:
            raise FileRejected("This file took too long to read. Try a smaller file.") from None
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
            process.stdout.close()


def extract_isolated(file_type: str, path: Path) -> tuple[list[dict], int]:
    caps = {key: limits.limit_value(key) for key in
            ("pdf_pages", "pptx_slides", "unzipped_bytes", "extract_seconds", "extract_memory_bytes")}
    data = run_child([file_type, str(path), json.dumps(caps)],
        seconds=caps["extract_seconds"], memory_bytes=caps["extract_memory_bytes"])
    return data["units"], data["count"]
