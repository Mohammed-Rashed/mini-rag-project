# MR-17: evaluation and pgvector decision

Status: implemented and verified for review. Live provider answer quality remains
unmeasured; the offline oracle tests establish runner/metric behavior only.

## Delivered scope

- A fictional parcel-support corpus: four documents, 36 labelled questions,
  18 English and 18 Arabic; 30 answerable and six unanswerable.
- A separate authenticated organization/KB runner, preserving the legacy runner.
  Fresh/resumable seeding, corpus fingerprint/version checks, explicit provider
  opt-in, citation/abstention/concept diagnostics, latency and token reporting.
- Optional authorized retrieval measurement through the existing adapters;
  selected API citations and full retrieval recall are reported separately.
- A disposable database benchmark using the production scoped retrieval Select.
  The repository now exposes that Select through `nearest_statement`; executing
  `nearest` retains the same query and response behavior.

No migration, production ANN index, cache, architecture replacement or MR-18 work
is included. Existing unrelated working-tree changes were preserved.

## Measured database result

Run environment: WSL application Python 3.11, disposable PostgreSQL 17.12,
pgvector 1.0.0, Docker memory limit reported as 17.57 GiB. These are local
measurements, not a production capacity estimate.

Fixture: seed 17, 128 target chunks, 768 total embedding rows, normalized synthetic
1024-dimensional vectors, cosine distance, k=5. Eight distinct queries, one warmup
round and two measured rounds give 16 latency samples per variant. Distractors
clone target vectors into other tenants/KBs, inactive/deleting content and another
embedding configuration. Each exact query must include its known self-neighbor.

| Available index | p50 ms | p95 ms | Recall vs exact | Build ms | Index bytes | Candidate used |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| None (exact baseline) | 4.888 | 5.935 | 1.0 | 0 | 0 | n/a |
| HNSW | 5.131 | 6.138 | 1.0 | 67.427 | 1,056,768 | No |
| IVFFlat | 4.913 | 6.082 | 1.0 | 40.915 | 6,520,832 | No |

All variants returned at least five results, retained every known self-neighbor,
and passed the allowed-ID/no-duplicates scope checks. The default planner did
**not** choose either candidate ANN index for the real scoped query. Their recall
of 1.0 therefore describes the executed exact plans, not ANN recall. Index creation
alone is not evidence of accelerated retrieval. EXPLAIN ANALYZE/BUFFERS is saved
in the raw local report; the review artifact retains compact plan structure/index
names without repeating long vector filter expressions.

Post-query container memory samples were 88.05 MiB (exact), 90 MiB (HNSW), and
104 MiB (IVFFlat). Process/index-build peak memory was not measured. Fixed variant
order, small synthetic corpus, cache effects and single-host timings limit inference.
The benchmark used no embedding/generation provider and consumed no model tokens.

Decision: **keep exact retrieval**. There is no demonstrated ANN improvement for
this workload. A future proposal needs representative corpus sizes and filters,
actual ANN plan use, repeated/controlled latency measurements, acceptable recall,
scope correctness and memory/build costs before any production migration.

Review artifact: [compact measured report](benchmarks/mr17-pgvector.json).
Raw local report: `eval/results/mr17-pgvector.json` (ignored).

Reproduce from the repository root with Docker available:

```bash
python eval/benchmark_pgvector.py --rows 128 --queries 8 --repeats 2 \
  --warmup 1 --indexes hnsw ivfflat --output eval/results/mr17-pgvector.json
```

## Verification and remaining quality evidence

52 tests passed in the application WSL environment:

- 9 new evaluation/probe tests: all labelled oracle responses, invalid contracts,
  evidence omissions, numeric/Arabic normalization, metric denominators, locale
  revisions, opt-in, seed/resume, corpus drift, reporting and access revalidation.
- 7 existing pgvector integration tests using disposable PostgreSQL.
- 36 dataset, legacy RAG, retrieval tuning and MR-16 tests, including authenticated
  answer integration tests with real PostgreSQL and mocked providers.

The independent disposable benchmark also completed all three variants. The
scope of verification was deliberately focused; the whole repository suite was
not rerun. No live provider evaluation or semantic judge was run. Lexical proxies
cannot prove factual correctness/faithfulness, so semantic scores remain null
until the manual rubric is completed. Optional direct-probe retrieval handling is
covered offline; live same-server provider configuration still needs an explicit
evaluation run. See [commands and metric definitions](../eval/README.md#mr-17-authenticated-knowledge-base-evaluation).
