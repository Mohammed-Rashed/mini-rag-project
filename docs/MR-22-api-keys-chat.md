# MR-22: integration keys and published-assistant chat

Branch: `feature/mr-22-api-keys-chat`. Implements key issuance/list/revocation and
a shared ChatService using the existing RAG and conversation services. Migration
`0014` is required. No live database was migrated and no real model calls were run.

**External execution remains blocked until MR-23.** A valid integration credential
reaches a deliberately closed admission dependency and receives 503/unavailable.
There is no environment flag to bypass it. MR-23 must replace that dependency with
quota reservation, durable usage and idempotency before public execution is enabled.
Only isolated tests override admission. Do not deploy a test override.

## Integration keys

Dashboard bearer sessions and integration API keys are separate credential types.
Only current organization OWNER/ADMIN members can manage integration keys:

| Method | Path | Result |
| --- | --- | --- |
| POST | `/api/v1/organizations/{org_id}/api-keys` | 201; secret returned once |
| GET | same prefix | Paginated metadata, including revoked entries; no secret/digest |
| DELETE | prefix/{key_id} | 204; revoke, repeat revocation is harmless |

Create with an authorized assistant UUID; additional IDs must be in the same org:

```json
{
  "name": "Store backend",
  "scopes": ["chat:write"],
  "assistant_ids": ["<assistant UUID>"]
}
```

Copy the returned `api_key` privately into the integrating application's server
configuration. It is a high-entropy `mr_live_<prefix>_<secret>` credential. PostgreSQL
stores its SHA-256 digest, nonsecret prefix, issuer, scopes, explicit assistant
grants and timestamps. Comparison uses the standard constant-time digest comparison.
An empty scope list grants no chat permission; unknown scopes/wildcard grants are
rejected. Assistant IDs are validated when issuing, and publication/active state
is checked on use. Revoke/reissue to change permissions; no editing or rotating
credentials in place was introduced.

Keys stop working when revoked, when the issuer is disabled or loses active org
membership/OWNER-or-ADMIN authority, or when the organization is disabled. Assistant
archival, KB archival, unpublishing and removal from the allowlist deny use.
Key metadata responses use `Cache-Control: no-store`.

Tenant management uses RLS and scoped composite foreign keys for assistant grants.
The application login receives authentication SELECT access to credential records
and only column-level UPDATE on `last_used_at`; it cannot issue/revoke keys through
that unscoped role. The scoped tenant role performs authorized management. The
last-used timestamp is updated atomically with a successfully committed chat turn;
it is not a provider-call ledger or a record of every failed authentication attempt.

## Chat request and response

```http
POST /api/v1/chat
Authorization: Bearer mr_live_<prefix>_<secret>
Idempotency-Key: <stable operation ID>
Content-Type: application/json
```

```json
{
  "assistant_id": "<published assistant UUID>",
  "conversation_id": null,
  "message": "What is the refund policy?",
  "external_user_id": "customer-demo-1"
}
```

The customer backend must derive its end-user identity and owned conversation ID
from authenticated records. `external_user_id` is a vouched-for opaque identity,
not verification of order/shipment/payment ownership. No such tools are introduced.
Message limit is 1000 characters; external identity is 1..255 characters. Unknown
fields, including org/actor/channel overrides and caller-supplied history, are rejected.
Idempotency-Key accepts 1..128 characters from letters/digits/`_.:-`; its presence
defines the future client contract but does not implement replay guarantees here.

After MR-23 admission is implemented, a successful response has this shape:

```json
{
  "request_id": "<UUID>",
  "conversation_id": "<UUID>",
  "message_id": "<assistant message UUID>",
  "status": "answered",
  "answer": "The supported answer.",
  "sources": [{"document_name": "policy.pdf", "page": 1}],
  "usage": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}
}
```

No raw source excerpts/storage paths are returned by this integration response.
Usage covers reported generation tokens, excludes embedding usage and remains null
when unknown; total is calculated only when both reported input/output counts exist.
Responses are `no-store`. Errors use `error.code`, a generic message and request UUID:
401 invalid_credentials, 403 insufficient_scope, 404 resource_not_found, 409 conflict,
422 validation_error, 502 provider_error, 503 unavailable, 504 timeout. Provider,
credential and validation details are not echoed. MR-23 will add quota/replay-specific
errors rather than treating this generic conflict as implemented idempotency.

## Execution, settings and concurrency

ChatService resolves a published assistant using a verified key and explicit grant.
The saved language, fixed tone instruction, top_k, threshold and literal fallback
are applied by RAGService. A null assistant threshold clears the deployment default.
Configure fallback text in the desired language; it is returned literally and is
never inserted as a system instruction. Assistant prompt version is
`assistant-rag-{en|ar}-v1`; direct KB answering retains its existing language detection,
prompt version and response contract. Model credentials remain deployment-wide;
this is not BYOK or model routing.

Conversation ownership is org + assistant + external user + key identity + `api`
channel. Another customer, assistant or key cannot reuse a conversation UUID. Each
new key is a separate integration namespace, so revoke/reissue does not transfer
old conversations to the replacement credential. A future stable integration/rotation
policy must explicitly authorize continuity; no history is silently shared.

History is loaded server-side using MR-21 bounds. Short database transactions end
before embedding/generation. Key grants, membership, publication, assistant revision
and KB state are rechecked around provider work. Before persisting, a transaction
reauthorizes and locks the key/membership and assistant/KB, then checks the expected
conversation sequence. Changed content/configuration/access rejects stale output.
Messages and last-used metadata commit together. Concurrent continuations using the
same old history have at most one committed winner; the other returns 409.

This is not duplicate-provider-call prevention: both concurrent requests can have
already generated output. Failures/timeouts can leave an empty conversation or an
unacknowledged committed turn. Those are additional reasons execution stays gated
until MR-23 reservations, durable request accounting and replay/recovery are in place.
No public playground/widget, tool calling or staff-wide history access was added.

## cURL and Laravel examples

- [cURL script](examples/mr22-chat.sh): set MINI_RAG_URL, MINI_RAG_API_KEY,
  ASSISTANT_ID and REQUEST_ID locally; run `bash docs/examples/mr22-chat.sh`.
  The shipping MR-22 endpoint returns 503 for a valid chat credential.
- [Laravel server helper](examples/mr22-laravel.php): uses the same endpoint, header
  and JSON contract. Add `services.mini_rag.url` and `services.mini_rag.key` using
  your backend environment. Provide validated message, trusted user/conversation
  IDs and a stable operation ID. Never put the integration credential in browser JS.

There is no automatic retry in either example. MR-23 must establish safe same-key
replay before retrying ambiguous requests. Keep provider/dependency failures generic
in the customer-facing application.

## Migration and verification

From `src`, with the existing migration-role URL configured and deployment approved:

```bash
python -m alembic upgrade head
python -m alembic current
```

Expected head: `0014`. Empty downgrade to `0013` works; any credential/grant data,
including revoked keys, prevents destructive downgrade. Existing migration tests
were advanced to the new head and verify the narrow authentication grants.

58 focused tests passed across the incremental runs:

- 15 new key/chat/schema/contract/migration tests: secret digest/one-time response,
  admin roles, scopes, assistant/tenant grants, issuer removal, default admission,
  server settings/fallback, owned history, revision/key revocation races, final
  persist guard, sanitized errors and concurrent continuation conflict.
- 36 migration, conversation and assistant regressions, including schema drift checks.
- 7 existing grounded pipeline, API lifespan and authenticated RAG regressions.

cURL executed the example over a local HTTP bridge to the real ASGI app with
disposable PostgreSQL, checking both the shipping 503 and test-admitted success.
Laravel payload/header/error handling is covered by a source contract check and
the matching API request tests. PHP/Laravel runtime was unavailable: the helper was
not executed inside a Laravel application, so framework/deployment interoperability
still needs a later integration check. No dependency installation was added for it.

Reproduce from `src` in the app environment:

```bash
PYTHONPATH=../eval MR22_INTEGRATION=1 python -m unittest test_chat
PYTHONPATH=../eval MR04_INTEGRATION=1 MR21_INTEGRATION=1 MR20_INTEGRATION=1 \
  python -m unittest test_migrations test_conversations test_assistants
PYTHONPATH=../eval MR16_INTEGRATION=1 python -m unittest \
  test_rag_service.GroundedPipelineTests \
  test_rag_service.RAGApiTests.test_bilingual_answers_trusted_pdf_citations_and_usage_headers \
  test_rag_service.RAGApiTests.test_server_loaded_conversation_history_reaches_grounded_prompt \
  test_embedding_cache.EmbeddingCacheTests.test_app_cache_closes_on_shutdown_and_startup_failure
```

Tests use disposable PostgreSQL and deterministic model doubles. The whole repository
suite, live provider quality, customer Laravel deployment and production rollout
were not run. Existing unrelated working-tree changes and live databases were preserved.
