# Golden eval tuples — human curation guide

This directory holds **human-fillable templates** for the AutoCoach RAG eval
golden set. The Ragas runner (`backend/evals/run_ragas.py`) does **not** read
from here — it reads the filled data from `backend/evals/golden/`. Your job:
fill a template, then save the filled file as `golden/<doc>.jsonl`.

Curate an exact excerpt from the ingested document as the evidence for each
question. Keep the excerpt locally and commit its fingerprint. Write each
question and reference answer in your own words.

## The 3 target docs

| slug | source PDF | config | template |
| --- | --- | --- | --- |
| `ddia` | Designing Data-Intensive Applications (Kleppmann) | `../golden/ddia.config.json` | `ddia.template.jsonl` |
| `product_analytics` | a product-analytics PDF | `../golden/product_analytics.config.json` | `product_analytics.template.jsonl` |
| `attention` | Attention Is All You Need (Vaswani et al.) | `../golden/attention.config.json` | `attention.template.jsonl` |

Target: **30 tuples per doc** (10 easy / 10 medium / 10 hard), spread across
different chapters/sections. Each template below ships a few starter rows —
duplicate them and fill until you reach 30.

## Tuple format

One JSON object per line (JSONL). Required fields:

| field | type | meaning |
| --- | --- | --- |
| `question` | string | A real question a learner would ask. |
| `source_ref` | object | `length` is the positive character count after normalization. `sha256` is the 64-character lowercase hexadecimal SHA-256 digest of the normalized excerpt. Copy the full object from the command below. |
| `ideal_answer` | string | 1–3 sentence reference answer. Used as the Ragas reference for `context_precision` and `context_recall`. |
| `concept_label` | string (optional) | Short label for grouping in the CSV output. |

Example using synthetic evidence `abc`.
```json
{"question": "What string does the test document define?", "source_ref": {"length": 3, "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}, "ideal_answer": "It defines the string abc.", "concept_label": "Test fixture"}
```

## Step-by-step: from template to first Ragas baseline

1. **Upload the PDF to your DEV environment** through the AutoCoach app. Wait
   until the document `status` becomes `ready`.
2. **Copy the real `documents.id` UUID** from Supabase: Table editor →
   `documents` → find your row → copy the `id` column (a UUID like
   `550e8400-e29b-41d4-a716-446655440000`).
3. **Paste that UUID into `../golden/<doc>.config.json`** under `document_id`,
   replacing the `REPLACE_WITH_...` placeholder. You may also set `top_k`,
   `max_zero_context_rows`, and `notes`.
4. **Fill the template.** For each row, pick a passage of about 200–500
   characters from one ingested chunk. Save the passage in a local UTF-8 file
   outside the repository and generate its fingerprint from `backend/`:
   ```bash
   python -c 'import json, sys; from evals.evidence import make_source_ref; print(json.dumps(make_source_ref(sys.stdin.read())))' < /path/to/local/excerpt.txt
   ```
   Replace the template's `source_ref` object with the output. Add rows until
   you have about 30 across chapters (10 easy, 10 medium, 10 hard).
5. **Save the filled file as `../golden/<doc>.jsonl`** (overwrite the sample
   scaffold if present).
6. **Install eval deps + run**:
   ```bash
   cd backend
   python3 -m venv .venv-evals
   . .venv-evals/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -r evals/requirements.lock.txt
   python -m evals.run_ragas --doc ddia --limit 5   # smoke run on 5 rows
   python -m evals.run_ragas --doc ddia              # full 30
   python -m evals.run_ragas --doc all               # all 3 docs
   ```
7. **Read the output**:
   - Stdout: per-metric mean ± std.
   - `evals/results/<doc>_<utc-timestamp>.csv`: local per-row scores, including `concept_label`, `reference`, and `retrieval_hit_at_k` (gitignored).
   - Langfuse Cloud (if `LANGFUSE_*` keys set): one aggregate trace plus one trace per golden row.

## What the runner checks for you

- **Placeholder `document_id`** → clear, actionable error (no stack trace):
  upload the PDF, paste the UUID, re-run.
- **Placeholder / empty tuple fields** → `TupleError` naming the file + line.
- **Missing required fields** → helpful message pointing back to this README.
- **Invalid evidence reference** → file and line, with the expected length and digest format.
- **Bad JSON** → the offending file + line number.
- **Zero-context live retrieval** → the run aborts when more than `max_zero_context_rows` rows return no contexts. The default is `0`; the error lists row indexes and questions.

## What the runner CANNOT check

- Whether the chosen evidence is the right passage for the question.
- Whether `ideal_answer` is factually correct.
- Whether a question is at the right difficulty.

Those are curation quality — a human step.

## Metrics + starting bars

| metric | measures | starting bar |
| --- | --- | --- |
| `context_precision` | Of retrieved chunks, how many are relevant? | ≥ 0.6 |
| `context_recall` | Whether claims in the `ideal_answer` reference are supported by retrieved contexts. | ≥ 0.7 |
| `retrieval_hit_at_k` | Whether a normalized passage in one retrieved context matches the curated evidence fingerprint. | ≥ 0.85 |
| `faithfulness` | Is the generated answer grounded in retrieved contexts? Uses generated answer + retrieved contexts. | ≥ 0.8 |
| `answer_relevancy` | Does the answer address the question? Uses question + generated answer. | ≥ 0.75 |

Bars are starting points — re-baseline after the first real run.

The answer-generation prompt in `run_ragas.py` is an eval-only synthetic QA path, not an exact copy of the current AutoCoach adaptive quiz product flow.
