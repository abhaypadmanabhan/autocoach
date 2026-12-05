"""End-to-end orchestration tests for evals.run_ragas (SYNTHETIC fixtures).

Retrieval/answer/judge are injected as stubs — no network or API key needed.
"""

from __future__ import annotations

import json
import logging
from hashlib import sha256

import pytest

# Skip this whole module when pandas is absent. The base CI `backend·pytest`
# job installs only backend/requirements.txt + requirements-dev.txt (no
# evals/requirements.txt), so pandas/datasets/ragas are not present there.
pd = pytest.importorskip("pandas")

import evals.run_ragas as rr
from evals.config import PlaceholderDocIdError
from evals.tuples_io import load_tuples


class _StubResult:
    def __init__(self, df):
        self._df = df

    def to_pandas(self):
        return self._df


def _stub_retrieve(query, document_id, top_k):
    if "sky" in query:
        return [{"id": "pt-sky-1", "content": "Retrieved chunk. TEST FIXTURE: the toy doc states the sky is blue during the day."}]
    if "two plus two" in query:
        return [{"id": "pt-math-1", "content": "Retrieved chunk. TEST FIXTURE: the toy doc says two plus two equals four."}]
    if "animal" in query or "meows" in query:
        return [{"id": "pt-cat-1", "content": "Retrieved chunk. TEST FIXTURE: the toy doc mentions a cat that meows."}]
    return [{"id": "pt-generic-1", "content": f"TEST FIXTURE context for: {query}"}]


def _stub_empty_retrieve(query, document_id, top_k):
    return []


def _stub_answer(question, contexts):
    base = contexts[0] if contexts else ""
    return f"TEST FIXTURE answer to: {question} | {base[:30]}"


def _stub_evaluator(dataset, metrics):
    n = len(dataset)
    return _StubResult(pd.DataFrame({
        # Simulate recent Ragas output: original metadata columns are not
        # preserved, and question/answer/reference use Ragas schema names.
        "user_input": dataset["question"],
        "response": dataset["answer"],
        "reference": dataset["ground_truth"],
        "context_precision": [0.91] * n,
        "context_recall": [0.82] * n,
        "faithfulness": [1.0] * n,
        "answer_relevancy": [0.77] * n,
    }))


def test_retrieval_hit_at_k_succeeds_when_expected_evidence_is_retrieved():
    expected = "The model handles long-range dependencies with self attention."
    contexts = [
        "An unrelated lead-in.\nThe model handles long-\nrange dependencies with self-attention."
    ]

    assert rr.retrieval_hit_at_k(expected, contexts) is True


def test_retrieval_hit_at_k_fails_when_expected_evidence_is_absent():
    expected = "The toy document says the sky is blue."
    contexts = ["TEST FIXTURE: this chunk talks only about a database index."]

    assert rr.retrieval_hit_at_k(expected, contexts) is False


def test_source_reference_preserves_scores_and_csv(tmp_path, fixtures_dir):
    pytest.importorskip("datasets")
    from evals.evidence import make_source_ref

    excerpt = "The office handles long-range signals."
    normalized = b"theofficehandleslongrangesignals"
    source_ref = {"length": len(normalized), "sha256": sha256(normalized).hexdigest()}
    assert make_source_ref(excerpt) == source_ref

    def retrieve(query, document_id, top_k):
        contents = {
            "hit": ["Irrelevant chunk.", "Prefix. The oﬃce handles long-\nrange signals."],
            "miss": ["The office handles", "long-range signals."],
        }[query]
        return [{"id": i, "content": text} for i, text in enumerate(contents)]

    scores = []
    outputs = []
    for variant, evidence in (
        ("inline", {"source_chunk_text": excerpt}),
        ("referenced", {"source_ref": source_ref}),
    ):
        golden = tmp_path / variant
        golden.mkdir()
        (golden / "ddia_valid.config.json").write_bytes(
            (fixtures_dir / "ddia_valid.config.json").read_bytes()
        )
        (golden / "ddia_valid.jsonl").write_text("\n".join(
            json.dumps({"question": q, "ideal_answer": "Test answer.", **evidence})
            for q in ("hit", "miss")
        ))
        result_dir = golden / "results"
        scores.append(rr.run_one(
            "ddia_valid", limit=None, top_k=2, retrieve=retrieve, answer=_stub_answer,
            evaluator=_stub_evaluator, golden_dir=golden, results_dir=result_dir, no_langfuse=True,
        ))
        outputs.append(next(result_dir.glob("*.csv")).read_bytes())

    assert scores[1]["retrieval_hit_at_k"].tolist() == [True, False]
    pd.testing.assert_frame_equal(*scores)
    assert outputs[0] == outputs[1]


def test_build_dataset_uses_injected_adapters():
    pytest.importorskip("datasets")
    tuples = [
        {"question": "q1", "ideal_answer": "a1", "source_chunk_text": "s1", "concept_label": "c1"},
        {"question": "q2", "ideal_answer": "a2", "source_chunk_text": "s2", "concept_label": "c2"},
    ]
    ds = rr.build_dataset(tuples, document_id="doc-id", top_k=3,
                          retrieve=_stub_retrieve, answer=_stub_answer, doc="t")
    assert len(ds) == 2
    assert ds["question"] == ["q1", "q2"]
    assert ds["ground_truth"] == ["a1", "a2"]
    assert all(len(c) == 1 for c in ds["contexts"])
    assert ds["answer"][0].startswith("TEST FIXTURE answer to: q1")
    assert ds["retrieved_chunk_ids"] == [["pt-generic-1"], ["pt-generic-1"]]


def test_build_dataset_preserves_chunk_ids_in_retrieval_order():
    pytest.importorskip("datasets")

    def multi_chunk_retrieve(query, document_id, top_k):
        return [
            {"id": "pt-first", "content": "TEST FIXTURE chunk one"},
            {"id": "pt-second", "content": "TEST FIXTURE chunk two"},
            {"id": "pt-third", "content": "TEST FIXTURE chunk three"},
        ]

    tuples = [{"question": "q1", "ideal_answer": "a1",
               "source_chunk_text": "s1", "concept_label": "c1"}]
    ds = rr.build_dataset(tuples, document_id="doc-id", top_k=3,
                          retrieve=multi_chunk_retrieve, answer=_stub_answer, doc="t")
    assert ds["retrieved_chunk_ids"] == [["pt-first", "pt-second", "pt-third"]]
    assert ds["contexts"] == [[
        "TEST FIXTURE chunk one", "TEST FIXTURE chunk two", "TEST FIXTURE chunk three",
    ]]


def test_build_dataset_missing_chunk_id_records_null_and_warns(caplog):
    pytest.importorskip("datasets")

    def idless_retrieve(query, document_id, top_k):
        return [
            {"id": "pt-ok", "content": "TEST FIXTURE chunk with id"},
            {"content": "TEST FIXTURE chunk without id"},
        ]

    tuples = [{"question": "q1", "ideal_answer": "a1",
               "source_chunk_text": "s1", "concept_label": "c1"}]
    with caplog.at_level(logging.WARNING):
        ds = rr.build_dataset(tuples, document_id="doc-id", top_k=3,
                              retrieve=idless_retrieve, answer=_stub_answer, doc="t")
    assert ds["retrieved_chunk_ids"] == [["pt-ok", None]]
    warnings = [r.getMessage() for r in caplog.records if "no stable ID" in r.getMessage()]
    assert len(warnings) == 1


def test_build_dataset_rejects_bare_string_items():
    """Bare-string retrieved items violate the RetrieveFn (list[dict]) protocol."""
    pytest.importorskip("datasets")

    def bare_string_retrieve(query, document_id, top_k):
        return ["TEST FIXTURE bare string chunk"]

    tuples = [{"question": "q1", "ideal_answer": "a1",
               "source_chunk_text": "s1", "concept_label": "c1"}]
    with pytest.raises(TypeError):
        rr.build_dataset(tuples, document_id="doc-id", top_k=3,
                         retrieve=bare_string_retrieve, answer=_stub_answer, doc="t")


def test_run_one_end_to_end_writes_csv(fixtures_dir, tmp_path, capsys):
    pytest.importorskip("datasets")
    df = rr.run_one("ddia_valid", limit=None, top_k=3,
                    retrieve=_stub_retrieve, answer=_stub_answer, evaluator=_stub_evaluator,
                    results_dir=tmp_path, no_langfuse=True, golden_dir=fixtures_dir)
    assert len(df) == 3
    for col in rr.METRIC_COLUMNS:
        assert col in df.columns
    assert "retrieval_hit_at_k" in df.columns
    assert df["retrieval_hit_at_k"].tolist() == [True, True, True]
    csvs = list(tmp_path.glob("ddia_valid_*.csv"))
    assert len(csvs) == 1
    written = pd.read_csv(csvs[0])
    golden_rows = load_tuples("ddia_valid", golden_dir=fixtures_dir)
    assert "faithfulness" in written.columns and len(written) == 3
    assert written["concept_label"].tolist() == [r["concept_label"] for r in golden_rows]
    assert written["question"].tolist() == [r["question"] for r in golden_rows]
    assert written["reference"].tolist() == [r["ideal_answer"] for r in golden_rows]
    assert written["retrieval_hit_at_k"].tolist() == [True, True, True]
    assert "retrieved_chunk_ids" in written.columns
    assert df["retrieved_chunk_ids"].tolist() == [
        ["pt-sky-1"], ["pt-math-1"], ["pt-cat-1"],
    ]
    out = capsys.readouterr().out
    assert "ddia_valid" in out and "faithfulness" in out


def test_live_retrieve_maps_point_ids_and_content_only(monkeypatch):
    import sys
    import types

    fake = types.ModuleType("app.services.retrieval")
    fake.retrieve_relevant_chunks = lambda **_kwargs: [
        {"id": "pt-1", "content": "TEST FIXTURE c1", "chunk_index": 0, "score": 0.9},
        {"content": "TEST FIXTURE c2", "chunk_index": 1, "score": 0.8},
    ]
    monkeypatch.setitem(sys.modules, "app.services.retrieval", fake)

    out = rr.live_retrieve(query="q", document_id="d", top_k=2)

    assert out == [
        {"id": "pt-1", "content": "TEST FIXTURE c1"},
        {"id": None, "content": "TEST FIXTURE c2"},
    ]


def test_safe_chunk_ids_keeps_order_and_null_gaps():
    row = {"retrieved_chunk_ids": ["pt-a", None, 42, "pt-b"]}
    assert rr._safe_chunk_ids(row) == ["pt-a", None, "42", "pt-b"]
    assert rr._safe_chunk_ids({"retrieved_chunk_ids": "not-a-list"}) == []
    # A missing retrieved_chunk_ids column fails loudly instead of silently
    # uploading [] (the legacy chunk_ids fallback key is gone).
    with pytest.raises(KeyError):
        rr._safe_chunk_ids({})


def test_safe_chunk_ids_excludes_bool_and_empty_strings():
    row = {"retrieved_chunk_ids": ["pt-a", True, False, "", 42, None, "pt-b"]}
    assert rr._safe_chunk_ids(row) == ["pt-a", None, None, None, "42", None, "pt-b"]


def test_coerce_chunk_id_excludes_bool_and_empty_strings():
    assert rr._coerce_chunk_id("pt-a") == "pt-a"
    assert rr._coerce_chunk_id(42) == "42"
    assert rr._coerce_chunk_id(None) is None
    assert rr._coerce_chunk_id(True) is None
    assert rr._coerce_chunk_id(False) is None
    assert rr._coerce_chunk_id("") is None
    assert rr._coerce_chunk_id(3.14) is None


def test_retrieved_chunk_ids_csv_round_trips_through_json_with_null_holes(fixtures_dir, tmp_path):
    pytest.importorskip("datasets")

    def retrieve(query, document_id, top_k):
        return [
            {"id": "pt-a", "content": "TEST FIXTURE first chunk"},
            {"content": "TEST FIXTURE chunk without ID"},
            {"id": 42, "content": "TEST FIXTURE third chunk"},
        ]

    df = rr.run_one("ddia_valid", limit=1, top_k=3,
                    retrieve=retrieve, answer=_stub_answer, evaluator=_stub_evaluator,
                    results_dir=tmp_path, no_langfuse=True, golden_dir=fixtures_dir)
    written = pd.read_csv(next(tmp_path.glob("ddia_valid_*.csv")))

    expected = ["pt-a", None, "42"]
    assert df["retrieved_chunk_ids"].tolist() == [expected]
    assert json.loads(written.loc[0, "retrieved_chunk_ids"]) == expected
    assert rr._safe_chunk_ids(written.iloc[0]) == expected


def test_warn_all_chunk_ids_missing_fires_when_every_id_is_null(caplog):
    df = pd.DataFrame([
        {"retrieved_chunk_ids": [None, None]},
        {"retrieved_chunk_ids": []},
    ])
    with caplog.at_level(logging.WARNING):
        rr._warn_all_chunk_ids_missing("ddia", df)
    warnings = [r.getMessage() for r in caplog.records if "ALL" in r.getMessage()]
    assert len(warnings) == 1
    assert "missing" in warnings[0].lower()


def test_warn_all_chunk_ids_missing_silent_when_some_id_present(caplog):
    df = pd.DataFrame([{"retrieved_chunk_ids": ["pt-a", None]}])
    with caplog.at_level(logging.WARNING):
        rr._warn_all_chunk_ids_missing("ddia", df)
    warnings = [r.getMessage() for r in caplog.records if "ALL" in r.getMessage()]
    assert len(warnings) == 0


def test_warn_all_chunk_ids_missing_noop_on_empty_or_missing_column(caplog):
    with caplog.at_level(logging.WARNING):
        rr._warn_all_chunk_ids_missing("ddia", pd.DataFrame())
        rr._warn_all_chunk_ids_missing("ddia", pd.DataFrame({"other": [1]}))
    warnings = [r.getMessage() for r in caplog.records if "ALL" in r.getMessage()]
    assert len(warnings) == 0


def test_run_one_zero_context_retrieval_aborts_before_csv(fixtures_dir, tmp_path):
    pytest.importorskip("datasets")

    with pytest.raises(rr.RetrievalCoverageError) as exc:
        rr.run_one("ddia_valid", limit=None, top_k=3,
                   retrieve=_stub_empty_retrieve, answer=_stub_answer,
                   evaluator=_stub_evaluator, results_dir=tmp_path,
                   no_langfuse=True, golden_dir=fixtures_dir)

    msg = str(exc.value)
    assert "row 1" in msg
    assert "what does the toy doc say the sky is" in msg
    assert list(tmp_path.glob("*.csv")) == []


def test_csv_metric_means_match_recomputed_csv_means(fixtures_dir, tmp_path):
    pytest.importorskip("datasets")
    rr.run_one("ddia_valid", limit=None, top_k=3,
               retrieve=_stub_retrieve, answer=_stub_answer, evaluator=_stub_evaluator,
               results_dir=tmp_path, no_langfuse=True, golden_dir=fixtures_dir)
    written = pd.read_csv(next(tmp_path.glob("ddia_valid_*.csv")))

    means = rr.metric_means(written)

    for col in rr.REPORTED_METRIC_COLUMNS:
        assert means[col] == pytest.approx(float(written[col].mean()))


def test_run_one_limit_caps_rows(fixtures_dir, tmp_path):
    pytest.importorskip("datasets")
    df = rr.run_one("ddia_valid", limit=1, top_k=3,
                    retrieve=_stub_retrieve, answer=_stub_answer, evaluator=_stub_evaluator,
                    results_dir=tmp_path, no_langfuse=True, golden_dir=fixtures_dir)
    assert len(df) == 1


def test_run_one_empty_tuples_returns_empty_no_csv(fixtures_dir, tmp_path):
    df = rr.run_one("ddia_empty", limit=None, top_k=3,
                    retrieve=_stub_retrieve, answer=_stub_answer, evaluator=_stub_evaluator,
                    results_dir=tmp_path, no_langfuse=True, golden_dir=fixtures_dir)
    assert len(df) == 0
    assert list(tmp_path.glob("*.csv")) == []


def test_run_one_placeholder_doc_id_raises(fixtures_dir, tmp_path):
    with pytest.raises(PlaceholderDocIdError):
        rr.run_one("ddia_placeholder", limit=None, top_k=3,
                   retrieve=_stub_retrieve, answer=_stub_answer, evaluator=_stub_evaluator,
                   results_dir=tmp_path, no_langfuse=True, golden_dir=fixtures_dir)


def test_default_evaluator_calls_ragas_with_resolved_metrics(monkeypatch):
    ragas = pytest.importorskip("ragas")
    from ragas.metrics import (answer_relevancy, context_precision,
                               context_recall, faithfulness)
    captured = {}

    def fake_evaluate(dataset, metrics=None, llm=None, embeddings=None):
        captured.update(dataset=dataset, metrics=list(metrics or []),
                        llm=llm, embeddings=embeddings)
        return _StubResult(pd.DataFrame({"faithfulness": [1.0]}))

    monkeypatch.setattr(ragas, "evaluate", fake_evaluate)
    sentinel = object()
    res = rr.default_evaluator(sentinel, list(rr.METRIC_COLUMNS),
                               llm="STUB_LLM", embeddings="STUB_EMB")
    assert isinstance(res.to_pandas(), pd.DataFrame)
    assert captured["dataset"] is sentinel
    # ragas metric objs are unhashable — compare by identity, not via set().
    expected = [context_precision, context_recall, faithfulness, answer_relevancy]
    assert len(captured["metrics"]) == len(expected)
    assert all(any(m is e for e in expected) for m in captured["metrics"])
    assert captured["llm"] == "STUB_LLM" and captured["embeddings"] == "STUB_EMB"


def test_cli_placeholder_doc_id_clean_error(fixtures_dir, capsys, caplog):
    with caplog.at_level(logging.ERROR):
        rc = rr.main(["--doc", "ddia_placeholder", "--limit", "5"], golden_dir=fixtures_dir)
    assert rc == 1
    assert "Traceback" not in capsys.readouterr().err
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "placeholder" in joined.lower() or "document_id" in joined
    assert "Supabase" in joined or "documents.id" in joined


def test_cli_doc_all_discovers_configs(fixtures_dir, monkeypatch):
    calls = []

    def fake_run_one(doc, **kwargs):
        calls.append(doc)
        if doc == "ddia_placeholder":
            raise PlaceholderDocIdError("placeholder")
        return pd.DataFrame({"faithfulness": [1.0]})

    monkeypatch.setattr(rr, "run_one", fake_run_one)
    rc = rr.main(["--doc", "all"], golden_dir=fixtures_dir)
    assert rc == 1
    assert "ddia_valid" in calls and "ddia_placeholder" in calls


def test_cli_retrieval_coverage_error_returns_nonzero(fixtures_dir, monkeypatch, caplog):
    def fake_run_one(doc, **kwargs):
        raise rr.RetrievalCoverageError("row 1: TEST FIXTURE broken retrieval")

    monkeypatch.setattr(rr, "run_one", fake_run_one)
    with caplog.at_level(logging.ERROR):
        rc = rr.main(["--doc", "ddia_valid"], golden_dir=fixtures_dir)

    assert rc == 1
    assert "broken retrieval" in "\n".join(r.getMessage() for r in caplog.records)


def test_cli_missing_doc_clean_error(fixtures_dir, capsys, caplog):
    with caplog.at_level(logging.ERROR):
        rc = rr.main(["--doc", "nonexistent_doc"], golden_dir=fixtures_dir)
    assert rc == 1
    assert "Traceback" not in capsys.readouterr().err
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Missing config" in joined or "nonexistent_doc" in joined
