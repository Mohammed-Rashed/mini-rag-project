# MR-32 — Optional static-answer cache

Plan row: *Optional static-answer cache | MR-19, MR-23, MR-21 | off default, safe
public/stateless scope, invalidation tests.*

Section 8 of the plan sets the rules:
- exact deterministic answers only;
- only for explicitly public, static, stateless questions;
- the key binds the full security context, assistant revision, KB content epoch,
  model/prompt version and an HMAC of the request;
- no caching of history-dependent, private or insufficient-context answers;
- the cache never grants authorization, and correctness never relies on the TTL.

## When an answer is reused

All of these must be true:

1. **The operator switch is on:** `CACHE_ANSWER_ENABLED=true`, which is `false` by
   default. The Redis cache must also be enabled (`CACHE_BACKEND=REDIS`).
2. **The assistant has opted in:** a new setting `answer_cache`, which is `false` by
   default, is ticked in the dashboard. Its label is "Reuse identical answers for a
   few minutes". Changing it bumps the assistant revision. Like every edit, it puts
   a published assistant back to draft until it is republished.
3. **The question is the first turn of a public conversation.** It comes from the
   **API** (no `conversation_id`) or the **widget** (a new session). Follow-up turns,
   which have history, are never cached, and the dashboard Playground never is.
4. **The same question reaches the same integration.** The words must match exactly
   after Unicode NFC and whitespace collapse; case still matters. The integration is
   the same **API key** or the same **widget**. Different keys, widgets, channels
   and organizations never share an entry.

Only a **found** answer with sources is stored. "Not found" replies, failures and
errors are never stored. The TTL is 120 s by default, and the operator can set
anything from 1 to 300 s.

### The key

```text
mr:v1:answer:{org}:{assistant}:{content_epoch}:{assistant_revision}:{context_sha256}:{question_hmac}
```

`context_sha256` covers:
- the channel and the integration ID (API key or widget);
- the KB ID, its embedding config ID and hash;
- the prompt version;
- the generation backend, model, max tokens and temperature;
- the assistant's `top_k` and score threshold;
- the schema version.

The question is an HMAC under `CACHE_HMAC_KEY`, so it never appears in keys.

### What changes the key, so the old entry is never used again

| Change | Why it misses |
|---|---|
| Upload, reprocess or delete a document | content epoch |
| Any assistant edit (settings, KB, name, opt-in) | assistant revision |
| Switching to a new embedding config | config ID and hash |
| A new prompt template, or a model or generation setting change | context hash |
| Another API key, widget, channel or organization | context hash and org prefix |
| `answer_cache` turned off, or `CACHE_ANSWER_ENABLED=false` | no lookup at all |

### The value

`{"schema":"answer-v1","answer":"…","sources":[{"id":"<chunk uuid>","score":0.82}]}`

Excerpts are **not** stored. On a hit, the chunk IDs are reloaded from PostgreSQL
through the same `load_active` path as the MR-19 retrieval cache. If any of them is
no longer active, the entry is ignored and the answer is generated again. Values are
strictly validated, and anything malformed counts as a miss.

## Request flow and accounting

1. Authorization, idempotency and the quota reservation run first, exactly as
   before. A hit is still an admitted request and counts toward the request quota.
2. RAG takes the KB snapshot and builds the key.
3. Under a per-key single-flight (bounded wait):
   - revalidate access;
   - look up the entry and reload its sources;
   - revalidate access again;
   - return.
4. On a miss, generate normally. If the answer was found, revalidate and store it.
5. The conversation turn is saved and the usage ticket settles as usual. Then the
   existing `persist_guard` rechecks the assistant and KB epoch under lock. So an
   upload or delete that races the hit still fails with 409 rather than saving an
   outdated answer.

A hit makes no provider calls: no embedding and no generation. It records **zero
usage events**, its `usage` fields in the reply are `null`, and the reserved tokens
and cost are released at settlement. The cache metrics `answer_hits`,
`answer_misses`, `answer_stale_entries` and `answer_invalid_values` are recorded.
They never contain question text.

**If the cache fails:** the existing `CacheService` fails open. A Redis error counts
as a miss and the answer is generated normally. Quota control is a separate Redis
and still fails closed.

## Why the visitor or customer is not in the key

The plan asks for "no answer cache reuse" across actors for history-dependent or
private requests. A first-turn answer here depends only on the published assistant,
its KB content and the question. No tools and no customer data are involved.
Keeping the actor out of the key is what makes the cache useful: the same FAQ
answered for many widget visitors. Sharing is still limited to one API key or one
widget.

**This must change before EXT-01 or EXT-02.** Once tools or customer verification
can make an answer depend on who asks, such turns must not be eligible. The
`eligible()` check is where that rule goes. **Please confirm this decision in
review.**

## Files

| File | Change |
|---|---|
| `src/services/answer_cache.py` | new: `AnswerCacheScope` (public channels only), `eligible()`, `AnswerCache` (key, encode/decode, lookup with source reload, store) |
| `src/services/rag_service.py` | optional `answer_scope`; retrieval and generation moved into `_generate()`, so the cache check can wrap it under single-flight |
| `src/services/chat_service.py` | builds the scope for API and widget first turns only (never Playground) |
| `src/helpers/cache_config.py` | `CACHE_ANSWER_ENABLED` (false) and `CACHE_ANSWER_TTL_SECONDS` (120, max 300) |
| `src/services/assistant_settings.py`, `src/routes/schemes/assistants.py` | `answer_cache: bool = False` (strict), editable through PATCH |
| `src/.env.example`, `docker/app.env.example` | the two new variables, off |
| `frontend/src/assistant-api.ts`, `AssistantWorkspace.tsx`, `assistant-copy.ts` | opt-in checkbox with an English and Arabic explanation; the settings decoder accepts it |
| `eval/test_answer_cache.py` | unit and integration tests |

## Verification (this run)

- **Unit tests, in the `mini-rag:local` image.**
  `test_answer_cache` plus the RAG service, retrieval cache, embedding cache and
  assistant suites: **65 ran, all passed** (33 skipped; those need a database).
  The 5 new answer-cache unit tests check that:
  - every context part changes the key;
  - whitespace is normalized, but case still matters;
  - the HMAC secret matters, and the raw question is not in the key;
  - dashboard and Playground scopes are refused;
  - the TTL is capped at 300, and the defaults are off;
  - the eligibility matrix holds;
  - the stored value has no excerpts;
  - a hit reloads current text and strips paths from file names;
  - a deleted chunk, or a malformed or empty value, counts as a miss;
  - not-found answers are not stored;
  - the no-op backend stores nothing.
- **Integration tests (`MR32_INTEGRATION=1`, disposable PostgreSQL and Redis,
  deterministic model): 4 tests, all passed.**
  - **Sharing:**
    - two customers on one API key share one model call;
    - the hit has zero usage events, null usage, its own conversation and both
      turns saved;
    - a second API key does not share;
    - the widget does not share with the API, but two widget visitors do, with the
      widget's citation mode applied.
  - **Never cached:** API and widget follow-ups, the Playground, and
    `answer_not_found`.
  - **Invalidation:** a content epoch bump misses, then the new entry is reused; an
    assistant edit misses; the opt-in turned off and the global switch turned off
    both stop reuse at once; a generation setting change misses.
  - **Cache outage:** both requests are still answered by generation.
- **Regression:** the integration suites for assistants, chat, usage, playground,
  widget, history and conversations: **88 ran, 87 passed** (8 skipped). The one
  failure is the cURL contract test: the API image has no `curl` binary (exit 127),
  as in MR-29 and MR-31.
- **Frontend:** `tsc` is clean and the build passes. **46 unit tests and 47 browser
  tests pass.** The assistant browser test now ticks the opt-in and checks that
  `answer_cache: true` is sent.

## Not done / notes

- **No benchmark of the real benefit yet.** The plan asks to measure the hit rate,
  latency and provider calls avoided. That needs real traffic with the switch on,
  and `eval/benchmark_retrieval_cache.py` can be extended for it.
- **Matching is exact.** Semantic or fuzzy matching is deliberately not done.
- **Stale entries are left to expire.** There is no explicit purge on a content
  change, and correctness does not need one: the key changes.
- **The local stack has the feature off.** To try it, set
  `CACHE_ANSWER_ENABLED=true` in `docker/.runtime/app.env` with the Redis cache on,
  then tick the box on a published assistant.
