"""Portable fingerprints for the curated excerpts used in retrieval scoring."""

from __future__ import annotations

import re
import unicodedata
from hashlib import sha256
from typing import TypedDict


class SourceRef(TypedDict):
    length: int
    sha256: str


def normalize_evidence_text(text: str) -> str:
    """Collapse PDF extraction artifacts for deterministic evidence matching."""
    normalized = unicodedata.normalize("NFKC", text).lower()
    normalized = normalized.replace("\u00ad", "")
    normalized = re.sub(r"(?<=\w)-\s+(?=\w)", "", normalized)
    normalized = re.sub(r"(?<=\w)!\s+(?=\w)", "", normalized)
    return re.sub(r"[^a-z0-9]+", "", normalized)


def make_source_ref(excerpt: str) -> SourceRef:
    """Fingerprint a privately curated excerpt with the scoring normalization."""
    normalized = normalize_evidence_text(excerpt).encode("ascii")
    if not normalized:
        raise ValueError("The source excerpt must contain evidence after normalization.")
    return {"length": len(normalized), "sha256": sha256(normalized).hexdigest()}


def reference_hit_at_k(source_ref: SourceRef, contexts: list[str]) -> bool:
    """Match a normalized excerpt-sized window within a single retrieved context."""
    length = source_ref["length"]
    expected = source_ref["sha256"]
    for context in contexts:
        normalized = normalize_evidence_text(context or "").encode("ascii")
        for start in range(len(normalized) - length + 1):
            if sha256(normalized[start:start + length]).hexdigest() == expected:
                return True
    return False
