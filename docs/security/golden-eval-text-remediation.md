# Golden eval source text remediation

## Decision

For issue #90, use **option 2, replace excerpts with content fingerprints**, for the current golden datasets. A fingerprint is the SHA-256 digest and length of the normalized excerpt. The eval compares it with passages in the chunks it already retrieves. Questions and reference answers stay available to anyone running the eval against their own ingested copies. [Issue #90](https://github.com/abhaypadmanabhan/autocoach/issues/90)

Issue [#84](eval-csv-history-remediation.md) covers the older result CSVs and records the owner's decision to leave Git history in place. Apply the same history decision to this change and remove the excerpts from the current branch tips through the normal dev-to-main flow. Previously published commits and existing copies still contain the excerpts. Any request to remove those copies calls for a separate owner decision about history and distribution.

## Inventory and exposure

On 2026-12-02, `git ls-remote origin refs/heads/dev refs/heads/main` confirmed `89027aa` on dev and `a0c8010` on main. Both tips contained the same three JSONL files under `backend/evals/golden/`. Parsing the files at both revisions and counting only the `source_chunk_text` values reproduced the #90 inventory.

| Dataset | Source as recorded in #76 and the eval configs | Rows | Verbatim characters | Longest excerpt |
| --- | --- | ---: | ---: | ---: |
| `attention.jsonl` | *Attention Is All You Need* | 30 | 10,137 | 494 |
| `ddia.jsonl` | *Designing Data-Intensive Applications* | 30 | 11,184 | 520 |
| `product_analytics.jsonl` | `Product_Analytics.pdf` | 30 | 8,172 | 438 |
| Total | | 90 | 29,493 | 520 |

The [GitHub repository API](https://api.github.com/repos/abhaypadmanabhan/autocoach) reported public visibility and zero forks on that date. A reader could retrieve the excerpts directly from either branch tip. The API count measures GitHub forks. Public clones, mirrors, and caches can retain copies independently. A regular commit removes the excerpt field from future snapshots, while the old snapshots remain accessible through history. [GitHub guidance on history removal](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)

## Options assessed

| Option | Effect | Trade-off |
| --- | --- | --- |
| 1. Keep the excerpts and add a NOTICE | Preserves the current corpus and runner. | Attribution records provenance. Redistribution rights for these specific copies remain unverified, and the amount of collected text grows with curation. |
| 2. Replace excerpts with references | Removes the excerpt field from the current datasets and preserves evidence matching. | Chunk IDs or indexes need a verified mapping and can change on reingestion. A fingerprint needs a scan of the already retrieved chunks and survives index changes when the normalized passage is still present. |
| 3. Make the repository private | Limits future access to the repository. | Changes access for the entire project. Existing copies can remain outside it. This requires a repository visibility decision. [GitHub guidance on visibility changes](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility) |
| 4. Shorten or paraphrase the excerpts | Reduces the volume of verbatim text. | Shorter excerpts can yield more false hits. Paraphrases change what the substring check recognizes. Both would require a new retrieval baseline. |

For option 1, the eval purpose and technical nature of the works are relevant to a U.S. fair-use analysis. So are the amount and significance of the material across all rows and the effect of publication on the market for the originals. A short excerpt by itself gives no reliable threshold. Preserving the evidence check without publishing the text avoids relying on a fair-use conclusion. [U.S. Copyright Office fair-use factors](https://www.copyright.gov/fair-use/)

## How option 2 preserves scoring

The old retrieval check normalized each excerpt and retrieved context, then looked for the excerpt as a substring within a single context. The new check uses the same normalization and hashes each window of the recorded length within a single retrieved context. A window with the same digest counts as the same evidence. The runner continues to send the existing question, retrieved contexts, generated answer, and ideal answer to Ragas. The excerpt served only the deterministic retrieval check.

The normal `python -m evals.run_ragas --doc all` command still uses the document IDs in the golden configs. Use an ingested copy of each source in your eval environment and set the IDs for that environment. If a new extraction splits the passage across chunks or changes its normalized wording, inspect the new evidence before updating the fingerprint. See the [curation guide](../../backend/evals/tuples/README.md).

## Verification

The before/after replay used the pre-change runner and tuples from `89027aa` and the three recorded CSVs from `235262d`. It ran the `--doc all --no-langfuse` entry point for each version, read the recorded contexts and responses as the retrieval and answer adapters, and replayed the recorded Ragas scores after checking the inputs row by row. Both invocations exited zero. All 90 fingerprints matched their original excerpts, all 90 judge inputs matched, and the resulting score CSVs were byte-for-byte identical.

| Dataset | Rows | Retrieval hits before | Retrieval hits after | Ragas score changes in replay |
| --- | ---: | ---: | ---: | ---: |
| Attention | 30 | 27 | 27 | 0 |
| DDIA | 30 | 30 | 30 | 0 |
| Product Analytics | 30 | 29 | 29 | 0 |

The replay isolates the data-format change using identical inputs and saved judge outputs. A fresh live run, with current retrieval and model responses, was outside this comparison.

From `backend/`, verify the published schema and replay a synthetic hit and miss through the runner and CSV writer:

```bash
python -m pytest -q evals/tests/test_tuples_io.py evals/tests/test_run_ragas.py
```

The published-schema test fails on the original tracked files and rejects any future inline evidence field. Keep future result CSVs in the ignored results folder described in #84. If runtime matching needs a rollback, fix the matcher or use a private replay copy to keep the original text out of current public snapshots.
