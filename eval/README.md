# Bilingual RAG evaluation

Use the app's Python environment with httpx and a running mini-RAG server.
From the repository root, run once with a fresh alphanumeric project ID.

```bash
python eval/run_eval.py --seed --project HarborEval1
```

This uploads four fictional bilingual text files, processes each as one chunk,
indexes them and asks 30 questions. It uses the server's configured providers
and may incur charges. Seeding checks for an existing vector index but cannot
detect unindexed uploads before writing. Use a new project after partial setup.
For repeat runs omit --seed. HarborEval1 is the default project in questions.jsonl.

```bash
python eval/run_eval.py
python eval/run_eval.py --judge-url http://localhost:11434/v1/chat/completions --judge-model qwen3:1.7b
```

The optional judge receives questions, references, answers and cited excerpts.
Set JUDGE_API_KEY in the shell if required. Use --base-url for a different API
server and --questions for another JSONL dataset with the same fields.

Each UTC directory under eval/results contains results.jsonl with individual
responses and summary.json with aggregate scores. Keep the corpus, model,
retrieval settings and judge fixed for comparisons. Keep both locales on the
same revision when bumping PROMPT_VERSION. A run can mix rag-en-v2 and rag-ar-v2.
Use --version baseline for older servers
without version headers. Legacy servers cannot identify parse errors or report
token counts via headers.

- Answer and citation hit rates use all 24 answerable questions. A hit requires
  at least one expected filename. Inspect the saved sources for full coverage
  on the four multi-file questions.
- Refusal rate uses the six unanswerable questions and the answer_not_found signal.
- HTTP 502 includes retrieval and generation failures. Parse failures count only
  responses marked by X-Answer-Error as invalid JSON, schema or citation selection.
- Latency is client round-trip time in milliseconds. Token averages cover only
  responses reporting generation usage. Judge averages use valid 1–5 ratings only.
  Missing averages are null. Errors and mixed revisions cause a nonzero exit.

## Clinic dataset

`eval/datasets/clinic/` is a larger fictional test set: two handbooks
(`files/handbook_en.txt`, `files/handbook_ar.txt`) that split into several chunks
each, and 32 questions in `questions.jsonl`. Each question has a `type`:
`single`, `reasoning` (needs arithmetic), `conflict` (a later fee update
overrides an earlier fee), `cross_lingual` (question and document in different
languages), `multi_file` and `unanswerable` (near misses with no answer). The
summary's `by_type` shows the share of each type answered as expected.

Seed once into a fresh project, then repeat runs without `--seed`:

```powershell
python eval/run_eval.py --seed --questions eval/datasets/clinic/questions.jsonl --fixtures eval/datasets/clinic/files
python eval/run_eval.py --questions eval/datasets/clinic/questions.jsonl --top-k 5
```

`--chunk-size` and `--chunk-overlap` (defaults 1200 and 0) set how `--seed`
splits the files. To try another chunk size, seed a new project with
`--project <NewId>`. To make your own dataset, copy the folder layout:
`files/*.txt` plus a `questions.jsonl` with one project ID.

You can also upload the two handbooks through `/docs` and ask the questions by hand.

## Tuning retrieval

`--top-k` and `--score-threshold` override the server's `RAG_TOP_K` and
`RAG_SCORE_THRESHOLD` per request, so one server can be swept without restarts.
Each summary lists `retrieval_settings`, `avg_excerpts_used` and
`structured_output_rate`. Compare runs on answer rate, refusal rate, citation hit
rate and avg_tokens. Pick a threshold by looking at the `score` of sources in
results.jsonl for answerable vs unanswerable questions.

```powershell
foreach ($k in 3, 5, 8) { python eval/run_eval.py --top-k $k }
foreach ($t in 0.2, 0.3, 0.4) { python eval/run_eval.py --top-k 5 --score-threshold $t }
```

Change one thing per run (prompt wording, an example, top-k, threshold), keep it
only if the scores improve, and bump PROMPT_VERSION in both locales for prompt edits.

Run the offline checks from src with the app environment active.

```bash
python -m unittest discover -s ../eval -v
```

## MR-17: authenticated knowledge-base evaluation

Use `run_scoped_eval.py` for the MR-16 organization/KB answer endpoint. The older
`run_eval.py` remains available for legacy project endpoints.
`datasets/support/` contains four fictional TXT documents and 36 labelled
questions: 18 English, 18 Arabic, including six unanswerable questions,
cross-language evidence, fee conflicts, multi-file answers and instruction
injection. Every answerable question names exact evidence spans and alternative
phrases for required concepts. Dataset changes change its SHA-256 fingerprint.

From the repository root, using the application Python environment:

```bash
# Offline: validates all labels and files; no API or model calls.
python eval/run_scoped_eval.py --dry-run

# Live: use an existing authorized account and organization with a published
# compatible embedding configuration. Run API, dispatcher and worker first.
export RAG_EVAL_ACCESS_TOKEN='<access token>'
python eval/run_scoped_eval.py --allow-provider-calls \
  --config-label 'model-and-prompt-settings' --org-id '<organization UUID>' \
  --seed --state eval/results/support-state.json

# Repeat on the same corpus; change one setting per run.
python eval/run_scoped_eval.py --allow-provider-calls \
  --config-label 'same-model-top5' --top-k 5 \
  --state eval/results/support-state.json
```

The default API is `http://127.0.0.1:5000`; set `--base-url` for another server.
Remote URLs require HTTPS. `--seed` creates a fresh synthetic KB, uploads the
files and waits for READY/COMPLETED publication. It saves state after each
upload. After interrupted ingestion, use `--resume-seed --org-id '<UUID>'`
with the same state file; successful uploads are reused. Use a new state path
for a new corpus/configuration experiment. State and result files are local
under ignored `eval/results/`; they contain synthetic excerpts but no access
token. No automatic KB/document deletion occurs.

The runner checks document checksums, versions and the complete KB document set
before and after evaluation. It stops on access/configuration conflict responses
or unexpected source filenames. `--limit 4` interleaves languages for a small
smoke test; the report records coverage, so partial runs cannot be mistaken for
full evaluation. Seeding and answering can incur provider usage, hence the
explicit `--allow-provider-calls`. `--config-label` is operator-declared and is
not proof of the remote model identity.

Reports contain per-question answers/citations, p50/p95 client/retrieval/generation
latency, reported generation tokens, per-language/type scores and a manual review
template. Missing timings/tokens remain null, with sample counts. Generation token
usage excludes embeddings and ingestion. Mixed prompt revisions, missing prompt
headers and HTTP/format failures produce a nonzero exit. An optional
`--min-success-proxy 0.8` also gates the lexical success rate.

Metric definitions:

- `source_file_recall`: fraction of labelled files among API citations.
- `citation_file_precision`: fraction of distinct cited files that are labelled.
- `evidence_span_recall`: fraction of labelled verbatim spans covered by citations.
- `citation_span_precision_proxy`: fraction of cited chunks covering a labelled span.
- `concept_match_proxy`: all required concept groups have a matching alternative.
- `success_proxy`: valid generated response, matching concepts and full evidence-span
  coverage; unanswerable cases instead require `answer_not_found` and no sources.
- Correct/false abstention rates use unanswerable/answerable cases respectively.
  Invalid responses count as failures rather than disappearing from denominators.

These are lexical diagnostics, sensitive to chunk boundaries and paraphrasing.
They do not establish semantic correctness or faithfulness. Fill in
`manual-review.json` against the supplied rubric; no automated judge model is called.
API citations are selected evidence, not the full retrieval result set.

For true pre-generation retrieval recall@k, additionally set
`RAG_EVAL_DATABASE_URL` explicitly to the **same server's application-role async
database URL** and add `--measure-retrieval`. Run with that server's embedding
settings available to `get_settings()` (including its usual `.env` location).
The probe authenticates the access token in that database, checks organization
membership and uses the existing scoped retriever/configuration. It revalidates
access/content around retrieval and reports raw and threshold-filtered evidence
coverage separately. This makes one additional embedding call per question and
requires compatible provider dependencies. It never falls back to a generic
`DATABASE_URL`. It is a separate measurement, not the API request's retrieval trace.

## MR-17: disposable pgvector benchmark

```bash
python eval/benchmark_pgvector.py --rows 128 --queries 8 --repeats 2 \
  --warmup 1 --indexes hnsw ivfflat --output eval/results/mr17-pgvector.json
```

Docker and the pinned PostgreSQL/pgvector image from the integration fixture are
required. The benchmark creates and removes its own tmpfs container, migrates it,
and queries through the restricted application role. It accepts no database URL
and does not touch existing Compose databases, document volumes or live indexes.
Vectors are deterministic normalized 1024-dimensional Gaussian samples; no LLM or
embedding provider is used. Defaults bound corpus/query/repeat sizes.

The exact baseline and candidates execute the production repository Select, with
the same scope, corpus, vectors, k and default planner settings. No ANN index exists
for the exact baseline. HNSW/IVFFlat indexes are created one at a time in the
disposable database only. Distractors include another tenant, sibling KB, inactive
version, deleting document and wrong embedding configuration. Known self-neighbors
and allowed IDs check baseline completeness and isolation independently of recall.

The report records warmup-excluded p50/p95, recall@k versus exact, returned counts,
scope checks, build time, index/database bytes and EXPLAIN ANALYZE/BUFFERS. Inspect
`candidate_index_used`: an available ANN index that the planner ignores provides
no ANN performance/recall evidence. Container memory is a post-query Docker sample,
not a process or index-build peak. Timings are local sequential measurements and
can reflect cache/order effects. Keep production exact retrieval unless a larger,
representative workload demonstrates quality, isolation and latency improvement.
See [MR-17 results and decision](../docs/MR-17-evaluation.md).

Focused verification, from `src` with the application environment active:

```bash
PYTHONPATH=../eval python -m unittest test_scoped_eval test_datasets test_rag test_retrieval_tuning
MR07_INTEGRATION=1 PYTHONPATH=../eval python -m unittest test_pgvector
MR16_INTEGRATION=1 PYTHONPATH=../eval python -m unittest test_rag_service
```

The evaluation tests use mock HTTP responses, including an oracle response for
each labelled case, resume/corpus drift and secret-free failures. This verifies
the evaluation protocol, not live model answer quality.

## MR-18 cache verification

See [query embedding cache verification](../docs/MR-18-query-embedding-cache.md#verification)
for focused offline, disposable Redis and authenticated PostgreSQL/API checks.
These use deterministic providers and make no live model calls. MR-18 caching is
limited to authenticated API query embeddings; the optional MR-17 retrieval probe
continues to measure its own uncached embedding call.

## MR-19 retrieval cache

See [focused tests and measured results](../docs/MR-19-retrieval-cache.md) for
epoch/config invalidation, SQL hydration, real Redis expiry/outage and API races.
The standalone benchmark uses disposable PostgreSQL and Redis plus deterministic
providers, comparing NOOP, embedding-only and retrieval-cache modes:

```bash
python eval/benchmark_retrieval_cache.py --rows 16 --queries 4 --repeats 5 --warmup 1
```

Warmup is excluded from latency/call counts. Reports check response/citation
consistency, record cache memory and distinguish avoided vector searches from
actual latency improvement. No model calls or existing project databases are used.

## MR-24: optional retrieval quality diagnostics

Run locally from the repository root using the application Python environment:

```bash
python eval/experiment_retrieval_quality.py --repeats 5 \
  --output eval/results/mr24-quality.json
```

This reuses the MR-17 synthetic dataset and production text splitter to compare
character sizes and paragraph boundaries using a diagnostic Python BM25 ranker.
It makes no model/API/database calls and needs no credentials. `--dataset` accepts
an MR-17 dataset directory, `--k` is 1–20 and `--repeats` is 1–20. Reports separate
Arabic/English and question types, evidence recall, candidate rates on unanswerable
questions, context characters and lexical latency. Unmeasured dense/hybrid/rerank/
rewrite/token results stay null. This does not measure production search or answer
quality. See the [MR-24 measurements and decision](../docs/MR-24-retrieval-quality-experiments.md)
before interpreting or promoting any candidate. Production retrieval is unchanged.
