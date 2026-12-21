# MR-18: optional query embedding cache

Implemented on `feature/mr-18-query-embedding-cache`. Scope is query embeddings
for the authenticated KB answer endpoint only. Production retrieval remains exact;
retrieval/answer caching and content-epoch cache keys belong to MR-19 and later.
No migration or dependency upgrade is needed.

## Integration and behavior

The API lifespan owns one injected `CacheService` and closes its Redis clients on
shutdown or failed startup. Stores expose the existing factory/provider pattern:
`CacheInterface`, `CacheProviderFactory`, `NoOpCacheProvider`, `RedisCacheProvider`.
Controllers do not import Redis. Missing configuration defaults to `NOOP`; enabling
`REDIS` requires a validated authenticated URL and a protected HMAC secret.

After the existing repository authorizes the caller and resolves the published KB
configuration, `RAGService` wraps its LangChain `Embeddings` adapter. The wrapper
supports `embed_query` and `aembed_query`, retains model identity for the existing
scoped retriever, and leaves document embeddings uncached. The original provider
retains its existing request-owned cleanup; the shared cache is not closed per request.
Legacy endpoints, ingestion and the MR-17 direct retrieval probe remain unchanged.

Keys use `mr:v1:embed:{verified_org_id}:{configuration_digest}:{question_hmac}`.
The configuration digest includes the stored configuration hash, provider, model,
dimension, preprocessing revision and normalization revision. `exact-v1` deliberately
preserves the exact query input: whitespace, case and Unicode differences miss
rather than incorrectly merging inputs that the provider may treat differently.
Questions and secrets never appear in keys, values, metrics or application logs.
Rotating the HMAC key starts a new cache namespace; old keys expire by TTL.

Only a versioned JSON vector/dimension envelope is cached, with a 64 KiB write/read
validation limit. Finite, nonzero float32 representation and exact dimension are
checked before storing or using vectors, matching pgvector requirements. Invalid
entries are misses and are replaced after a successful provider call. Provider
errors, cancellations, invalid vectors and document embeddings are never cached.
Vectors remain sensitive data: protect Redis access and its retention settings.

Keys separate organizations and embedding configurations. Within one organization,
KBs sharing a configuration may reuse a query vector: vectors depend on the query
and model, not the document corpus. Every request still runs the existing live
authorization, active-configuration/content checks, database search and generation.
Deleting documents or revoking access cannot be bypassed by an embedding hit.
Answer responses remain `Cache-Control: no-store`.

Redis has bounded sync/async connection pools, explicit connect/socket deadlines
and zero retries. Async operations also have an overall operation deadline. Cache
errors are swallowed only at the optional cache boundary and counted as fallbacks;
provider/database/auth errors retain their existing behavior. This does not change
queue, quota or control Redis failure policies. A failed read and failed write can
each consume their configured cache deadline before normal completion.

Per-process single-flight limits concurrent identical query work. Sync and async
callers have separate locks; each lock map is capped at 512 keys and waits at most
`CACHE_SINGLEFLIGHT_WAIT_SECONDS`. Cancellation releases entries. On timeout or
capacity exhaustion, requests may independently compute the vector rather than
wait indefinitely. There is no cross-process distributed lock, so multiple API
processes can duplicate provider work on simultaneous cold misses. Correctness
does not depend on locking.

Content-free counters are available from
`app.state.embedding_cache.metrics()`: hits, misses, attempted provider calls,
invalid values, errors/fallbacks, single-flight timeouts and aggregate cache
operation milliseconds. Counters are process-local and populated on demand.
Eviction/memory monitoring remains Redis operational telemetry; no public metrics
endpoint or raw query logging was added.

## Configuration

Default settings in `src/.env.example` and `docker/app.env.example` keep caching off:

```dotenv
CACHE_BACKEND=NOOP
CACHE_EMBEDDING_TTL_SECONDS=86400
CACHE_CONNECT_TIMEOUT_SECONDS=1
CACHE_OPERATION_TIMEOUT_SECONDS=0.5
CACHE_MAX_CONNECTIONS=16
CACHE_SINGLEFLIGHT_WAIT_SECONDS=1
```

To enable, set these additional values in the API's private environment file:

```dotenv
CACHE_BACKEND=REDIS
CACHE_REDIS_URL=redis://:<URL-encoded-cache-password>@redis-cache:6379/0
CACHE_HMAC_KEY=<independent random secret of at least 32 characters>
```

For host/WSL execution, replace `redis-cache:6379` with the published loopback cache
address (runtime Compose local default `127.0.0.1:56382`). Use the **cache** Redis
password/instance, separate from the durable control/queue instance. Logical Redis
databases alone do not provide eviction isolation. Existing Compose config already
uses bounded memory and `allkeys-lru` for redis-cache. Use `rediss://` where TLS is
required by deployment.

Generate an independent secret locally, without sending it in chat:

```bash
python -c 'import secrets; print(secrets.token_hex(32))'
```

For runtime Compose, edit the existing private `docker/.runtime/app.env` (or your
chosen runtime directory); its settings are loaded by the existing container
bridge. Runtime generation preserves existing files and does not import host cache
credentials automatically. Read the cache password from that runtime directory's
`secrets/redis_cache_password` privately and URL-encode it if necessary. Recreate the
API with your usual local/production Compose file combination after configuration;
changing host `src/.env` does not update an existing container's runtime settings.
Set `CACHE_BACKEND=NOOP` and recreate the API to disable caching. No Redis flush,
database reset or migration is necessary.

## Verification

47 focused tests passed in the application WSL environment:

- 13 offline cache/configuration/lifecycle tests, including sync/async parity,
  tenant/config/model/dimension/preprocessing/key rotation isolation, exact input
  identity, invalid vectors, malformed values, concurrent repeats, bounded waits,
  failure/cancellation handling, pool deadlines and client cleanup.
- 2 tests on a fresh authenticated disposable Redis instance: real TTL expiry,
  sync/async cache hits, deletion and physical Redis shutdown with bounded fallback.
- 23 grounded-answer/API tests on disposable PostgreSQL, including two new tests
  proving fresh generation on repeated queries, deleted content exclusion, revoked
  membership rejection on a hit and denial before lookup after revocation.
- 6 existing PostgreSQL lifecycle/health tests and 3 runtime configuration/Compose
  contract tests.

Representative provider-call assertions: ten concurrent async repeats made one
embedding call and nine hits; six sync repeats made one embedding call. Two real
Redis-backed repeats made one embedding call; expiry/deletion forced fresh calls.
Repeated API answers made one embedding call but two generation calls. Providers
were deterministic test doubles; no paid/live LLM calls or model quality benchmark
was run. The complete repository suite and full Compose deployment were not rerun.
Existing project databases, volumes and runtime secrets were not modified.

Reproduce from `src`, with the application Python environment active:

```bash
PYTHONPATH=../eval MR18_INTEGRATION=1 python -m unittest \
  test_embedding_cache test_embedding_cache_redis test_postgres \
  test_compose_runtime.RuntimeConfigurationTests
PYTHONPATH=../eval MR16_INTEGRATION=1 python -m unittest test_rag_service
```

The Redis tests create and remove their own container using the repository's pinned
Redis image. PostgreSQL integration uses the existing disposable fixture. Omit
`MR18_INTEGRATION=1` to skip actual Docker Redis checks. Production cache enablement
and representative workload latency/hit-rate measurement remain deployment review
steps; the feature ships disabled by default.
