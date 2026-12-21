# MR-24 — retrieval quality experiments and decision

Status: implemented for review. Experimental tooling only; keep the production
dense pgvector retriever, chunking defaults and MR-18/19 cache behavior unchanged.
No migration, new dependency, provider call, production flag or new API is needed.

## ADR: retain current retrieval until representative evidence supports a change

The plan makes hybrid retrieval/reranking optional, subject to measured quality.
MR-17 established a labelled bilingual corpus, evaluation metrics, an authorized
retrieval probe and an exact-search decision. MR-19 already owns retrieval-cache
identity and invalidation. Reuse these rather than building another RAG engine.
MR-23 owns all paid-call budgets/accounting, including future rewrite/rerank calls.

This MR adds a bounded offline experiment using the existing corpus and production
`split_content` function. It compares current ingestion **defaults** (800 characters,
100 overlap), smaller chunks (400/50), and paragraph-bounded 800/100 chunks. These
are character counts, not tokenizer counts. A deployed worker can override its
defaults; this experiment does not inspect private runtime settings or reproduce
an existing KB's stored chunks. Existing documents are never reprocessed.

All variants use the same diagnostic Python BM25 ranker, k=5, raw questions and
synthetic files. It normalizes Unicode/Arabic diacritics/digits with the existing
MR-17 normalizer and matches whole word tokens; it has no Arabic morphology,
synonyms or stopwords. Ranking never reads expected answers or evidence labels.
It is **not** PostgreSQL full-text search, dense retrieval, or hybrid search.
There is no comparison claiming it beats the production retriever.

## Recorded measurements

[Compact measured report](benchmarks/mr24-offline-quality.json). The full local
report, including per-question metrics, is `eval/results/mr24-quality.json`.
Corpus `support-v1`: four synthetic files, 36 questions, 18 per language,
30 answerable and six unanswerable. The report pins the corpus fingerprint,
method version, splitter version, parameters and Python version.

| Diagnostic chunking | Chunks | Evidence recall@5 | Arabic recall@5 | English recall@5 | Mean context characters |
| --- | ---: | ---: | ---: | ---: | ---: |
| Current character defaults | 5 | 0.6333 | 0.5333 | 0.7333 | 1103.53 |
| Smaller character chunks | 9 | 0.6333 | 0.5333 | 0.7333 | 860.81 |
| Paragraph-bounded | 22 | 0.6167 | 0.5000 | 0.7333 | 420.94 |

All labelled spans remain intact somewhere in each chunk corpus (capacity 1.0).
Smaller chunks reduce returned characters but increase indexed chunks; these are
not measured token savings, provider call counts or monetary cost estimates.
The number of context characters is averaged across all questions, including
unanswerable ones. Recall averages only the 30 answerable cases (15 per language).
File recall and complete-evidence hit rates are separately available in the report.

All six unanswerable questions return lexical candidates in all variants. This
is a retrieval diagnostic, **not** a failed generated refusal: no answer model or
abstention threshold is evaluated. Candidate presence does not establish relevance.
The smaller/paragraph variants do not demonstrate improved evidence recall here.

Warmup: one retrieval per question/variant, excluded from latency. Five measured
repeats produce 180 latency samples per variant. Local lexical p50/p95 are recorded
in the JSON but exclude loading, splitting, index construction, network, database,
embedding, generation and caches. Fixed variant order, tiny corpus, different
chunk counts and languages with different corpus lengths limit conclusions. This
is not a throughput, tenant-isolation or production latency benchmark.

## Decisions for the optional enhancements

| Enhancement | Decision in this MR | Evidence required before implementation/enabling |
| --- | --- | --- |
| Chunking | Keep current splitter/defaults. Paragraph and size variants stay offline. Defer model-token-aware, true heading-aware and semantic chunking. | Representative Arabic/English PDFs, headings/tables and long documents; selected tokenizer/model; compare dense evidence recall, context tokens, chunk/embedding volume, citation pages and reprocessing costs. Paragraph boundaries alone are not semantic or heading segmentation. |
| PostgreSQL lexical + dense fusion | Defer production hybrid and its schema/index changes. Python BM25 is diagnostic only; no hybrid scores are fabricated. | Same authorized snapshot/candidate universe, representative exact identifiers/dialects, actual PostgreSQL Arabic tokenization results, dense baseline and lexical candidate ranks, bounded fusion, per-language recall/citation/latency measurements. |
| Reranking | Defer new model/client. No quality evidence currently justifies its latency/cost. | Fixed authorized dense/hybrid candidates, labelled hard negatives and dated conflicts, measured improvement and bounded candidate count. External rerankers need approved data handling and MR-23 metering/pricing before calls. |
| Conversation-aware query rewrite | Keep the raw question. No extra LLM call or concatenation of customer histories. | Owned MR-21 history, approved multi-turn cases and standalone-query references, preservation of identifiers/language/intent, no unauthorized history or instruction execution; compare quality, extra tokens, latency and failure behavior against raw queries. |

These are scoped deferrals permitted by the optional MR-24 acceptance criteria,
not claims that all proposed retrieval methods have been implemented or evaluated.
Dense, hybrid, rerank, rewrite and model tokens remain explicitly null in this
report. Live correctness, citation faithfulness, successful refusals and actual
costs remain unmeasured. Customer acceptance still uses MR-17's live evaluation
and manual rubric; this diagnostic is insufficient to approve a paying pilot.

## Promotion and rollback gates

Before changing production, agree the customer's acceptance thresholds and freeze
held-out Arabic/English cases, identifiers, absent answers, version conflicts,
injection and multi-turn questions. Compare against the existing dense baseline
on the same snapshot/configuration, with separate language/type results. Require
measured benefit and no unacceptable correctness, evidence, abstention, privacy,
latency or cost regressions; manually review citation support. Tune on development
cases, not on held-out acceptance results. Do not promote from these lexical scores.

Any later candidate must reuse the scoped repository/retriever and authorization
revalidation, active document/version filters and MR-23 budgets. Introduce a
versioned retrieval policy in MR-19 cache identity before serving changed ranks;
include rewrite/history provenance when retrieval depends on history. Test
revocation, deletion/epoch changes, cross-tenant/KB distractors, stale cache entries,
timeouts, paid-call accounting and raw/dense fallback semantics. Rechunking requires
new staged versions and atomic activation through existing ingestion services.

A future rollout must preserve the dense policy as a measured rollback path and
invalidate by policy/config revision. This MR needs no runtime rollback: its only
executable additions are local evaluation tooling and tests. It adds no production
tenant access path and does not write to PostgreSQL/Redis, load credentials, seed
an API, invoke a model or send telemetry. Custom datasets and local reports may
contain sensitive material; committed evidence here uses only the synthetic corpus.

## Reproduce and verify

From the repository root, with the existing application Python environment:

```bash
python eval/experiment_retrieval_quality.py --repeats 5 \
  --output eval/results/mr24-quality.json
```

`--dataset` accepts an existing MR-17 dataset directory; `--k` is 1–20 and
`--repeats` is 1–20. No API/server/database or live-call opt-in is involved.
The full report omits question/source text, keeping case IDs, metrics and corpus
fingerprint. Timing values vary across runs.

From `src`, focused verification:

```bash
PYTHONPATH=../eval python -m unittest test_quality_experiments -q
PYTHONPATH=../eval python -m unittest test_scoped_eval test_parsing \
  test_retrieval_cache test_rag test_retrieval_tuning -q
```

**45 distinct tests passed**: nine new diagnostic checks and 36 existing checks.
New checks cover production splitter equivalence/provenance, paragraph boundaries,
Arabic/digit/identifier matching, BM25 ordering, invalid bounds, metric denominators,
missing measurements, label-independent ranking and direct CLI invocation from
another working directory. Existing checks cover parsing/citation metadata, MR-17
evaluation/probe authorization, MR-19 scoped cache/invalidation/races, and legacy
RAG/retrieval behavior. No integration/full-suite/live-provider result is claimed.
The standalone three-variant measured experiment also completed with zero calls.

Files added: `eval/experiment_retrieval_quality.py`,
`eval/test_quality_experiments.py`, this decision record and the compact JSON.
`eval/README.md` links the experiment. No implementation-plan milestones or
completed MRs were rewritten; MR-25 has not started.

Suggested commit: `Add offline retrieval quality experiments and MR-24 decision`
