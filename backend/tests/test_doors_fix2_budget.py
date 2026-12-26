"""Reviewer language sizes through the real model price/bound layer, offline."""
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from app.core import spend
from app.services import concepts, embeddings, ingestion, llm
from test_doors_ingestion_cleanup import ingest

EN = "Photosynthesis turns light into chemical energy inside the chloroplast, where chlorophyll absorbs mostly red and blue wavelengths. "
ZH = "光合作用在叶绿体内把光能转化为化学能，叶绿素主要吸收红光和蓝光，并把水分解为氧气、质子和电子。"
HI = "प्रकाश संश्लेषण क्लोरोप्लास्ट के भीतर प्रकाश को रासायनिक ऊर्जा में बदलता है और पानी को ऑक्सीजन में तोड़ता है। "
RU = "Фотосинтез превращает свет в химическую энергию внутри хлоропласта, где хлорофилл поглощает красный и синий свет. "


@pytest.mark.parametrize("text,size", [(ZH, 400_000), (HI, 400_000), (RU, 800_000), (EN, 2_000_000), (ZH, 800_000)], ids=["Chinese400K", "Hindi400K", "Russian800K", "English2M", "Chinese800K-batched"])
def test_r15_language_sizes_reach_ready_inside_twenty_cents(ingest, monkeypatch, text, size):
    db, _, _ = ingest
    chunks = [{"chunk_index": i, "content": (text * (1000 // len(text) + 1))[:1000], "metadata": {"page": i + 1}}
              for i in range(min(2500, size // 800))]
    # Ingestion keeps the existing 2M-character cap including overlap.
    monkeypatch.setattr(ingestion, "_chunk_document_text", lambda _: chunks)
    monkeypatch.setattr(ingestion, "_extract_document_text", lambda *_: ([{"text": "lesson", "metadata": {"page": 1}}], 1))
    class Allowance:
        feature = "ingestion"
        def __init__(self): self.total = Decimal(0)
        def draw(self, cost):
            self.total += Decimal(str(cost))
            if self.total > Decimal("0.20"): raise spend.SpendStopped("allowance exhausted")
        def settle(self, _cost): pass
    allowance = Allowance()
    monkeypatch.setattr(spend, "current", lambda: allowance)
    monkeypatch.setattr(llm, "before_model_call", lambda maximum: (allowance.draw(maximum), allowance)[1])
    monkeypatch.setattr(llm, "settle_call", lambda *_: None)
    monkeypatch.setattr(llm, "_check_spend_cap", lambda: None)
    monkeypatch.setattr(llm, "_record_spend", lambda *_: None)
    monkeypatch.setattr(llm, "settings", llm.settings.model_copy(update={"environment": "test"}))
    monkeypatch.setattr(embeddings, "settings", llm.settings)
    calls = []
    def embed(**kw):
        calls.append(sum(map(llm.token_bound, kw["input"])))
        return SimpleNamespace(usage=None, data=[SimpleNamespace(index=i, embedding=[0.] * 1536) for i in range(len(kw["input"]))])
    client = Mock()
    client.embeddings.create.side_effect = embed
    tokens = []
    concept_prompts = []
    def chat(**kw):
        bound = llm.token_bound("".join(m["content"] for m in kw["messages"])) + 16
        tokens.append(bound)
        assert bound <= 800_000
        is_concepts = kw["max_tokens"] == concepts.CONCEPT_MAX_TOKENS
        if is_concepts: concept_prompts.append(kw["messages"][1]["content"])
        response = '{"concepts": []}' if is_concepts else "A lesson"
        return SimpleNamespace(model=kw["model"], usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content=response))])
    client.chat.completions.create.side_effect = chat
    monkeypatch.setattr(llm, "OpenAI", lambda **_: client)
    monkeypatch.setattr(embeddings, "client", client)
    monkeypatch.setattr(ingestion, "get_embeddings", embeddings.get_embeddings)
    class Empty:
        def __getattr__(self, _): return lambda *_a, **_kw: self
        data = []
    monkeypatch.setattr(concepts, "supabase_admin", Empty())
    monkeypatch.setattr(concepts, "call_kimi", llm.call_kimi)
    # ingest fixture replaces the concept entry point; restore the actual function.
    monkeypatch.setattr("app.services.concepts.extract_concepts", REAL_EXTRACT)
    ingestion.process_document("d")
    assert db.updates[-1][1]["status"] == "ready"
    assert tokens and calls and allowance.total <= Decimal("0.20")
    assert max(calls) <= 2_000_000
    if text == EN:
        import re
        assert sum(calls) > 600_000
        assert len(re.findall(r"\[chunk \d+\]", concept_prompts[0])) == 2000


REAL_EXTRACT = concepts.extract_concepts


def test_r15_oversized_cost_is_true_failure_sentence_before_embedding(ingest, monkeypatch):
    db, events, _ = ingest
    monkeypatch.setattr(ingestion, "_chunk_document_text", lambda _: [{"content": "漢" * 1000, "chunk_index": i, "metadata": {}} for i in range(2000)])
    ingestion.process_document("d")
    assert not events
    assert db.updates[-1][1] == {"status": "failed", "error_message": "This document is too long to process."}


def test_r16_concept_query_error_never_returns_database_text(monkeypatch):
    db = Mock()
    db.table.return_value.select.return_value.eq.return_value.order.return_value.execute.side_effect = RuntimeError("PRIVATE_DATABASE_ROW")
    monkeypatch.setattr(concepts, "supabase_admin", db)
    with pytest.raises(HTTPException) as caught: concepts.get_document_concepts("d", "u")
    assert caught.value.status_code == 500
    assert caught.value.detail == "Failed to fetch concepts. Please try again."
