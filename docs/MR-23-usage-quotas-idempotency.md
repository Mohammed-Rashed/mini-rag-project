# MR-23: durable usage, admission budgets and idempotency

Branch: `feature/mr-23-usage-quota-idempotency`. Requires migration `0015`.
PostgreSQL remains authoritative; control Redis provides bounded atomic admission.
The existing RAG, conversation, cache, outbox and Celery architecture is preserved.
No commercial billing, credits, payment gateway or agent/tool runtime is added.

## Activation and scope

Usage enforcement is opt-in and defaults to false. Chat remains unavailable when
it is off. Existing authenticated KB answering and ingestion retain their previous
behavior in that compatibility mode; **false is not a production kill switch**.
Enable enforcement on API and worker together before customer exposure. To pause
an organization, disable its usage policy while leaving enforcement enabled.

With enforcement enabled, Chat, direct authenticated KB answers and missing-chunk
embedding batches require a reviewed org policy, a stable private HMAC key and
healthy authenticated **control** Redis using `noeviction`. Unconfigured/failed
admission never falls back to unmetered calls. Enforced deployments cannot enable
unauthenticated legacy rehearsal routes. Operator migration/backfill CLIs remain
separate maintenance operations under their existing explicit controls.

Default settings:

```dotenv
USAGE_ENFORCEMENT_ENABLED=false
USAGE_LEASE_SECONDS=600
USAGE_REPLAY_SECONDS=86400
# USAGE_HMAC_KEY=<independent random secret, at least 32 characters>
# REDIS_CONTROL_URL=<authenticated non-evictable control Redis URL>
```

Provider/request timeouts must remain below the usage lease with a 60-second margin.
Control Redis uses short timeouts, zero retries and a bounded connection pool. Its
ACL must permit PING, EVAL, HSET, EXPIRE and CONFIG GET for verifying maxmemory-policy;
CONFIG SET is not required by application code. Cache Redis is rejected. Readiness
checks control Redis when enforcement is enabled, without calling an LLM.

Runtime Compose now mounts the control Redis password and an independent persistent
`usage_hmac_key` secret into API/worker. Re-run `docker/configure_runtime.py` with
the **same existing runtime directory** to create the additional secret; existing
passwords/files are preserved. Then edit that private runtime `app.env` to enable
enforcement and recreate API/worker using the usual Compose files after review.
Host/WSL execution uses `src/.env` and its own configured control URL/HMAC value.
No private runtime files or live services were changed during implementation.

Local application settings accept a migration URL saved in `.env`, but exclude it
from serialization and never use it as the application connection. Production
runtime still separates migration and restricted application credentials.

## Operator-reviewed policies

Policy provisioning, increases, pricing changes and enabling a paused policy are
**operator-only server operations**. A company cannot raise its own platform spend
ceilings or set shared-provider prices to zero through HTTP. Org OWNER/ADMIN users
may view usage, lower reviewed numeric limits or pause their policy.

Start with [the disabled example](examples/mr23-usage-policy.json). Copy it to an
operator-reviewed file, replace model/provider IDs and pricing/version, review the
limits, then set enabled true only when ready. Example zero rates are placeholders,
not advertised vendor prices; use zero only for an intentionally zero-priced backend.
Rates are integer micro-USD per **million** tokens; 1 USD = 1,000,000 micro-USD.
Prices are estimates from a reviewed catalog, not provider invoices.

From `src`, using restricted app DB credentials and a reviewed org UUID:

```bash
python -m scripts.configure_usage_policy --org-id <org-UUID> \
  --file <reviewed-policy.json> --expected-revision 0
```

Use revision 0 for first provisioning, otherwise the current revision from the
usage API. Updates use optimistic revision checks. Period duration is immutable
after provisioning to prevent accidental budget reset. Pricing/model changes must
change the pricing version. Each operation retains its own pricing snapshot.
Inside API/worker containers, these CLIs automatically use the existing runtime
secrets bridge; provide the reviewed file inside the container. They do not require
granting application code the migration account.

The HMAC secret is pinned to each policy on first use. Changing it in place fails
closed rather than losing the ability to recognize old idempotency keys. Preserve
it across restarts; rotation needs a separately reviewed migration/continuity plan.

## Limits and accounting

- Fixed UTC periods use PostgreSQL's clock: request count, accounted tokens and
  estimated cost limits. Operations are assigned to their admission period.
- Concurrency counts pending operations across periods. Sliding 60-second rates
  apply to admitted operations per org and per integration key/dashboard user/job.
  This is not a replacement for edge HTTP/IP/auth abuse limiting; replay, rejected
  admission and malformed transport attempts do not consume new operation units.
- Each operation reserves its configured token/cost ceiling before providers run.
  Every individual call additionally records a committed STARTED event and checks
  the remaining reservation and control Redis before invoking the delegate.
- Generation output is explicitly capped. Input bounds use rendered UTF-8 bytes
  plus fixed overhead; these are conservative engineering bounds, not a universal
  tokenizer proof. Review them against the deployed provider/model.
- Actual reported input/output/total tokens remain separate from accounted tokens.
  Missing usage stays null; conservative call bounds consume budget when usage or
  outcome is unknown. Contradictory totals never reduce accounted known usage.
- Estimated cost uses the operation's pricing snapshot. Unknown/inconsistent splits
  retain the conservative cost bound. Upstream usage beyond the reserved call bound
  pauses the org and fails the operation; already-billed upstream work cannot be
  undone. An operator must investigate before re-enabling.
- Settlement releases unused reservation, retains costs of failed/billed attempts
  and counts each accepted operation once. Idempotent replay consumes no new budget.
  New operations using cached embeddings/retrieval still count as requests, while
  only actual embedding/generation invocations create provider events.

Metering sits inside the existing embedding cache. Retrieval cache hits can avoid
embedding/search work; generation is still metered if evidence is used. No-source
fallbacks may have zero generation calls. SDK retries and structured-output fallback
retries are disabled for a metered invocation: a new attempt needs admission rather
than an unrecorded extra upstream call. Legacy unmetered compatibility is unchanged.

## Durable replay, failure and restart behavior

`idempotency_records` bind org, hashed actor/integration namespace, route, protected
idempotency key digest and request fingerprint. Questions/customer IDs/raw keys are
not stored in fingerprints or Redis keys. Chat requires Idempotency-Key; dashboard
KB answering accepts it, otherwise each HTTP call is a distinct operation.

Same key/payload returns the same stored JSON/status/headers and request/message/
conversation IDs. Changed payload returns 409/idempotency_conflict; a concurrent
pending duplicate returns 409/request_pending without calling the model twice.
Scope/key revocation and published assistant/conversation ownership are rechecked
before replay. Changed assistant revision, KB epoch/config or model/prompt identity
rejects a stale replay instead of silently rerunning the operation.

For Chat, messages, last-used metadata and the completed replay result settle in
one SQL transaction. Losing the HTTP acknowledgement after commit therefore replays
the committed success. Failure before that commit saves no partial turn. Provider
events are committed separately before calls so a crash cannot erase attempted work.

Timeouts/failures are terminal replayable outcomes; ambiguous requests are never
automatically re-executed under the same key. Expired leases become interrupted
failures and unfinished call events become UNKNOWN with conservative accounting.
Late reported usage is retained as LATE without automatically refunding the previous
uncertain charge. Redis restart/eviction of counters cannot reset budgets: admissions
are serialized per org in SQL and reconstruct Redis snapshots from durable records.

Expired replay bodies are cleared while digest tombstones remain. The same key
then returns 409/replay_expired rather than creating new paid work. Conversation
retention/erasure remains a separate privacy policy, not this replay TTL.

Recovery runs before subsequent admissions. Operators can also run:

```bash
python -m scripts.reconcile_usage --org-id <org-UUID>
```

This settles expired reservations and clears expired bodies without restarting any
provider call. It needs the stable HMAC configuration; no new scheduler was added.

## Background ingestion

Each missing embedding batch reserves an operation scoped to job/version/lease and
batch position. Reported document embedding usage is captured. Vectors and request
settlement commit atomically under existing lease fencing. Committed batches are
skipped by existing resume behavior. A new leased retry after an uncertain attempt
can incur a new, budgeted call; it is recorded rather than treated as free work.
Quota failures use safe job error codes and existing bounded SQL/Celery retry rules.
Existing byte/type/chunk limits remain; this MR does not introduce per-org storage
capacity quotas, CPU allocation accounting or general product scheduling.

## Usage API and errors

OWNER/ADMIN dashboard bearer session required:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/organizations/{org_id}/usage` | Policy, up to 12 recent buckets, paginated event/operation metadata |
| PUT | same prefix + `/policy` | Full limits body + expected_revision; only decrease or pause |

Policy PUT uses `{"expected_revision":1,"limits":{...}}`, with the complete reviewed
limits from GET. It cannot provision, increase, change pricing/period or re-enable.
Responses are no-store; metrics query projections do not load/expose saved answers.
Events distinguish reported tokens, accounted tokens, estimated cost, pricing version,
provider/model, unique call ID, status and latency. Bucket counters include pending
reservations and conservative unknown usage. These are engineering estimates, not
billing credits, infrastructure allocation, tool/messaging fees or subscription charges.

Chat preserves the existing response shape and adds specific error codes:
429 quota_exceeded/quota_disabled/rate_limited/concurrency_limited/request_budget_exceeded
(Retry-After supplied); 409 conflict/pending/expired/context-changed replay outcomes;
503 unconfigured policy/control failure, interrupted request, unsafe pricing/HMAC
configuration or settlement failure; 504 timeout. Direct KB answering keeps its
existing body/error conventions. Failures before admission can be retried safely
with the same key because no provider ran; admitted terminal failures replay rather
than creating another charge. Do not replace keys automatically on ambiguous errors.

The existing [cURL](examples/mr22-chat.sh) and [Laravel helper](examples/mr22-laravel.php)
contracts now execute when all MR-23 prerequisites are enabled. No Laravel framework
runtime or live provider interoperability was newly certified by this work.

## Deployment and verification

After review, apply migration `0015` using the existing migration-role procedure;
Alembic reads MIGRATION_DATABASE_URL from process environment. Empty downgrade to
`0014` works; any usage policy, bucket, event or replay data blocks destructive
rollback. Do not reset org policies/buckets or Redis to clear spend history.

80 distinct focused tests passed across incremental runs: 23 usage/policy/recovery/
fault tests, 15 existing migration checks, 15 key/chat tests, 3 Compose configuration
checks, 4 grounded pipeline tests, 1 API lifespan check, 11 provider adapter tests,
2 versioned ingestion regressions and 6 PostgreSQL lifecycle/readiness checks.
Schema drift and populated rollback guards were checked. Tests use fresh disposable
PostgreSQL/control Redis and deterministic providers; no real model calls or user
database/runtime changes occurred. The whole repository suite and live production
deployment/load tests were not run.

From `src`, using the app environment and Docker:

```bash
PYTHONPATH=../eval MR23_INTEGRATION=1 python -m unittest test_usage
PYTHONPATH=../eval MR04_INTEGRATION=1 MR22_INTEGRATION=1 python -m unittest \
  test_migrations test_chat test_compose_runtime.RuntimeConfigurationTests \
  test_rag_service.GroundedPipelineTests \
  test_embedding_cache.EmbeddingCacheTests.test_app_cache_closes_on_shutdown_and_startup_failure
PYTHONPATH=../eval MR15_INTEGRATION=1 python -m unittest test_langchain_providers \
  test_versioned_ingestion.VersionedTests.test_initial_publication_bilingual_pdf_and_duplicate_delivery \
  test_versioned_ingestion.VersionedTests.test_failed_update_preserves_old_index_and_resume_skips_committed_batches \
  test_postgres
```

Before external onboarding, review real model prices/bounds, aggregate platform
exposure across org budgets, edge rate limits, retention, alerts and restore/runbooks
under milestone A. Future tools must share and extend this reservation/ledger;
this MR does not implement autonomous workflows or commercial billing.
