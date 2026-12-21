# MR-21: owned conversations and bounded history

Branch: `feature/mr-21-conversation-history`. Implemented for review against the
updated plan. Migration `0013` adds conversations/messages; no existing production
database was changed. Assistant chat/API keys, provider-setting application,
quotas/idempotency and widget sessions remain MR-22/23/29 work.

## Ownership and persistence

Every conversation has an organization, assistant, actor kind/ID, integration ID
and channel. Assistant binding uses a composite organization/assistant foreign key;
messages use a composite organization/conversation foreign key. Opaque external
customer IDs are namespaced by organization, integration and channel. Reusing
`customer-1` in another integration/channel never grants access to an existing
conversation. Actor kind separates dashboard users, external actors and visitors.

HTTP reads derive USER identity from the authenticated organization membership,
with fixed `dashboard` integration/channel. No request body, query parameter or
supplied conversation UUID can choose another owner. Even an organization admin
cannot read another user's conversations through these routes. Staff-wide access
requires future explicit authorization; no implicit administrative override exists.

Internal `ConversationScope` values must come from verified server identity.
EXTERNAL/VISITOR namespaces are storage foundations only: no integration-key,
customer-verification or guest-token authentication was introduced here. MR-22/29
must validate their identities and permissions before constructing those scopes.

Transaction-local role/GUC binding enforces organization and actor/integration/channel
RLS. Message policies resolve the owned parent conversation. Missing scope denies
access; scope disappears on commit/rollback. SQL repositories repeat scope filters
and require an active assistant/KB. Archived assistants/KBs and revoked memberships
are unavailable. The application login receives no new direct table access;
tenant-role messages are SELECT/INSERT only, with no UPDATE/DELETE grant.

Internal creation and `append_turn` own short transactions and reject sessions
with unrelated pending writes. Each turn atomically appends user/assistant messages
under a conversation row lock, allocating monotonically increasing sequence numbers
and updating the conversation timestamp. Concurrent appends cannot interleave a
pair or reuse sequence numbers. These sequence guarantees do not establish model
execution order or request idempotency; those belong to later chat orchestration.

Only user/assistant roles are stored, with COMPLETED/FAILED status. Failed turns
remain visible in owned history details but are excluded from model history.
Text/source validation runs before writes; source metadata is bounded and excludes
storage paths. Sources must originate from validated server output; `append_turn`
is not a public API for submitting citations. Current answer routes remain unchanged.

## Bounded LangChain history

`ConversationService.history(conversation_id, assistant_id)` checks the complete
owner namespace and assistant binding before reading messages. It loads only the
latest COMPLETED user/assistant text columns, capped in SQL by
`RAG_HISTORY_MAX_MESSAGES` (0..50); individual fetched text is capped before transfer.
The final history is chronological and limited to `RAG_HISTORY_MAX_CHARS` (0..20000),
keeping the most recent text when truncating. Zero disables history after checking
access. Citation JSON is not fetched into model history.

The method returns LangChain HumanMessage/AIMessage values and ends its read
transaction before a provider call. An integration test passes this server-loaded
history through the existing RAGService and inspects the actual grounded prompt.
Existing generator bounds and rejection of system/tool history remain in place.
Historical dialogue is untrusted conversation context, not authority to execute
tools or a substitute for current grounded evidence.

Future ChatService must load this owned history server-side, check assistant
publication/settings, and revalidate access/state around provider calls; it must
never accept caller-supplied history or treat this ownership check as token/customer
authentication. Saved conversation text/citations are historical records: document
deletion does not erase them automatically. Retention/erasure and customer-data
release gates from the updated plan still apply before external exposure.

## Read API

Bearer session required; responses use `Cache-Control: no-store`.

| Method | Path | Parameters |
| --- | --- | --- |
| GET | `/api/v1/organizations/{org_id}/conversations` | page 1..100000, page_size 1..100, optional assistant_id |
| GET | `/api/v1/organizations/{org_id}/conversations/{conversation_id}` | after sequence >=0, page_size 1..100 |

List results include owned dashboard conversations only. Detail returns conversation
metadata plus ordered messages with IDs, sequence, role, text, sources, status and
creation time. `has_more` and `next_after` provide bounded message pagination;
`next_after` is null when no additional page exists. Missing/inaccessible resources
return 404, absent authentication 401 and invalid parameters a content-free 422.

Postman examples:

```text
GET {{base_url}}/api/v1/organizations/{{org_id}}/conversations?page_size=20
GET {{base_url}}/api/v1/organizations/{{org_id}}/conversations/{{conversation_id}}?after=0&page_size=20
Authorization: Bearer {{access_token}}
```

There is no public conversation/message writer or new chat endpoint in MR-21.
Lists can therefore remain empty until trusted server code creates records; the
existing direct KB answer endpoint does not persist conversations automatically.
No UI, new cache or external customer/channel connection was added.

## Migration and verification

With the migration role URL configured, run from `src` when deployment is approved:

```bash
python -m alembic upgrade head
python -m alembic current
```

Expected head: `0013`. Downgrade to `0012` refuses to discard any conversation or
message, including an empty conversation. Existing schema tests now expect the new
head. Empty upgrade/downgrade and Alembic ORM/schema consistency checks passed.

39 focused tests passed in the application WSL environment:

- 11 new scope/conversation/migration tests: actor/tenant/assistant/integration/channel
  separation, pagination, bounded/disabled/failed history, membership revocation,
  archival, atomic concurrent appends, source validation, SQL foreign keys/RLS,
  forbidden system roles, append-only permissions, clean-session protection and
  populated downgrade refusal.
- 10 existing assistant tests and 15 existing migration/schema tests.
- 3 targeted regressions: SQL history reaching grounded RAG, generator history-role
  limits, and API lifespan/resource cleanup.

Reproduce from `src`, using the app Python environment with Docker available:

```bash
PYTHONPATH=../eval MR21_INTEGRATION=1 MR20_INTEGRATION=1 python -m unittest \
  test_conversations test_assistants
PYTHONPATH=../eval MR04_INTEGRATION=1 MR16_INTEGRATION=1 python -m unittest \
  test_migrations \
  test_rag_service.RAGApiTests.test_server_loaded_conversation_history_reaches_grounded_prompt \
  test_rag_service.GroundedPipelineTests.test_history_is_bounded_and_cannot_supply_system_messages \
  test_embedding_cache.EmbeddingCacheTests.test_app_cache_closes_on_shutdown_and_startup_failure
```

Database tests use fresh disposable PostgreSQL containers; RAG providers are test
doubles. No live provider calls, production migration or full deployment/suite run
was performed. Existing unrelated working-tree changes were preserved.
