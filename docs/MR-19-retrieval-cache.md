# MR-19: retrieval cache and invalidation

Branch: `feature/mr-19-retrieval-cache-invalidation`. Retrieval caching is optional
and disabled by default. No migration, dependency upgrade, answer cache or ANN
change is included. Existing MR-18 adapters, scoped LangChain retrieval, repository
queries and request-owned provider cleanup remain in place.

## Behavior and correctness

The authenticated KB answer service can reuse retrieval **references**, not stored
excerpts. Redis values contain only a schema version and an ordered list of chunk
UUIDs/scores, bounded by top-k (maximum 100) and the existing 64 KiB cache limit.
Invalid JSON, schemas, UUIDs, duplicate references, scores or oversized values miss.
Empty successful retrievals may be cached; provider/database errors are not cached.

Keys follow `mr:v1:retrieve:{org}:{kb}:{content_epoch}:{config_digest}:{query_hmac}`.
The digest includes active configuration ID/hash, provider/model/dimension/distance,
preprocessing revision, exact-query normalization, top-k, effective threshold and
the fixed exact-search/tie-break/reranking policy revision. Questions/secrets do not
appear in keys, values or metrics. A future change to retrieval/reranking behavior
must change that policy revision. Prompt/history changes do not reuse answers:
generation still runs for every request with selected evidence.

The existing repository authorizes the request and resolves current KB state before
key creation. Authorization/state are checked again after a bounded single-flight
wait, before Redis access, after hydration/retrieval, before generation and after
provider cleanup. Failures preserve existing HTTP authorization/conflict behavior.

On a hit, PostgreSQL reloads every referenced chunk using the same tenant, KB,
active embedding configuration, visible document and active READY version filters
used by exact retrieval. Trusted current text, filename and page metadata come from
SQL. A missing/inactive/foreign/wrong-generation ID makes the entire entry a miss;
partial old results are not accepted. Database/auth failures propagate rather than
falling back to cached excerpts. The optional adapter hydration method defaults to
unsupported/miss for other scoped providers.

Publication already atomically advances `content_epoch` with the active version
and configuration. Replacement/reindex jobs retain the old published version while
staging, then invalidate retrieval keys on successful publication. Deletion already
clears the active pointer and advances the epoch in the same transaction, before
background cleanup. Archiving also advances the epoch. These existing writes were
preserved. Configuration ID/hash changes independently change the key. Old Redis
entries expire naturally; correctness does not require wildcard deletion or TTL.
Query embeddings can still be reused after content changes as in MR-18.

Redis read/write failures bypass the optional cache within the existing short
deadlines. No queue/quota/control failure policy changes. Single-flight remains
bounded and per process as documented in MR-18. Additional process-local counters:
`retrieval_hits`, `retrieval_misses`, `retrieval_search_calls`,
`retrieval_invalid_values`, `retrieval_stale_entries`; generic cache fallback/error
and timing counters remain available from `app.state.embedding_cache.metrics()`.

## Enable or disable

Keep the MR-18 authenticated cache URL, independent HMAC secret, pool bounds and
timeouts. Add to the API's private environment file:

```dotenv
CACHE_BACKEND=REDIS
CACHE_RETRIEVAL_ENABLED=true
CACHE_RETRIEVAL_TTL_SECONDS=300
```

Both examples default to `CACHE_RETRIEVAL_ENABLED=false`. `NOOP` also bypasses
retrieval caching regardless of the flag. Disabling the flag retains MR-18 embedding
caching when Redis is enabled. TTL accepts 1..604800 seconds. No database migration,
Redis flush or document reindex is required to change this flag.

For host execution edit `src/.env`; for runtime Compose edit the existing private
runtime `app.env` and recreate the API with the usual Compose combination. The
runtime generator preserves existing files. Use the evictable cache instance,
separate from control Redis. See [MR-18 deployment details](MR-18-query-embedding-cache.md#configuration).

## Measured benchmark

The [recorded report](benchmarks/mr19-retrieval-cache.json) uses disposable
PostgreSQL/pgvector and authenticated Redis, the real API/scoped SQL and deterministic
embedding/generation test doubles. Corpus: 16 documents/chunks, 1024 dimensions,
k=5; four queries, one warmup round and five measured repeats (20 samples/variant).
Each mode uses a fresh HMAC namespace. Warmup is excluded from timings/call counts;
reported cache counters include it. No live provider or paid model calls were made.

| Mode | API p50 / p95 ms | Retrieval p50 / p95 ms | Vector searches | Query embedding calls | Generation calls |
| --- | --- | --- | ---: | ---: | ---: |
| NOOP | 181.85 / 233.50 | 16.1 / 43.3 | 20 | 20 | 20 |
| Embedding cache only | 161.74 / 194.11 | 13.5 / 23.0 | 20 | 0 | 20 |
| Retrieval cache | 160.26 / 223.94 | 28.6 / 45.2 | 0 | 0 | 20 |

All response bodies/citations were identical across modes. Retrieval mode had four
cold misses then 20 hits (83.3% including warmup; 100% of measured requests).
Embedding-only mode added four Redis keys using 21,408 bytes; retrieval mode added
eight keys using 24,128 bytes, including its query embeddings. Sizes are Redis
per-key memory estimates, not process peaks or total server memory. No request errors.

The small corpus does **not** demonstrate a retrieval-latency win: authorization
and SQL hydration/checks cost more than the small exact search here, and retrieval
p95 was higher than embedding-only mode. API p50 differences are insufficient to
claim a production speedup. Fixed order, local host/test client, small sample,
cache/order effects, warm-hit workload and mocked providers limit conclusions.
Keep the feature opt-in; measure representative corpus size, concurrency and hit
rate before enabling broadly. The demonstrated result is avoided vector-search
work with output consistency and live authorization, not a general latency claim.

Reproduce from the repository root, with Docker and the app environment available:

```bash
python eval/benchmark_retrieval_cache.py --rows 16 --queries 4 --repeats 5 --warmup 1
```

The CLI accepts no external database/Redis URL, creates and removes its own fixtures
and writes an ignored local report under `eval/results/`. Existing databases,
document volumes and private runtime files are untouched.

## Focused verification

73 distinct focused tests passed: 8 new retrieval-cache protocol tests, 13 MR-18
cache/configuration/lifecycle tests, 3 disposable Redis tests, 14 legacy RAG/tuning
tests, 7 pgvector integration tests and 28 grounded-answer/API tests (including
5 new retrieval-cache API cases). The independent three-mode benchmark also passed.

Tests cover cache schema/scope/policy separation, expiry, negative results,
single-flight, fail-open Redis and fail-closed SQL/auth errors; real Redis TTL and
physical outage; real PostgreSQL/API hits, foreign-tenant/sibling-KB/inactive-version
references, configuration revisions, real worker publication/replacement/reindex,
immediate deletion and races involving deletion/session revocation.

From `src`, using the app Python environment:

```bash
PYTHONPATH=../eval python -m unittest test_retrieval_cache test_embedding_cache
PYTHONPATH=../eval MR18_INTEGRATION=1 python -m unittest \
  test_embedding_cache_redis test_rag test_retrieval_tuning
PYTHONPATH=../eval MR07_INTEGRATION=1 python -m unittest test_pgvector
PYTHONPATH=../eval MR16_INTEGRATION=1 python -m unittest test_rag_service
```

Providers in tests are deterministic doubles. These checks and the benchmark do
not establish live model quality, production performance or full deployment health.
The whole repository suite and live Compose deployment are outside this focused run.
