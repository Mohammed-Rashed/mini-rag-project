# MR-20: assistant configuration and publication

Branch: `feature/mr-20`. This step adds authenticated assistant CRUD, authorized KB
binding, configuration and publication revisions. Conversation history, assistant
chat/playground, API keys and widgets remain later steps. Existing KB answering,
retrieval and cache behavior are preserved. No model/provider calls are made by CRUD.

## Storage and access

Migration `0012` adds `assistants`: UUID identity, organization/KB, globally unique
public ID, name, typed settings stored as JSONB, revision, DRAFT/PUBLISHED/ARCHIVED
status and creation time. The composite `(org_id,kb_id)` foreign key prevents a
cross-organization KB binding even through direct SQL. Tenant indexes, RLS and
SELECT/INSERT/UPDATE grants follow the existing transaction-local tenant role.
The unscoped application login receives no direct assistant-table access.

Routes use the existing bearer session, active organization membership, tenant
binding and migration read-only gate. Every KB binding must be an active KB in that
organization. Assistants attached to archived KBs become unavailable in list/detail
and update operations; IDs cannot bypass the KB check. Public IDs are immutable
and globally reserved, including after archival. Conflicts return a generic 409.

Permissions:

| Operation | Roles |
| --- | --- |
| List/detail | OWNER, ADMIN, EDITOR, VIEWER |
| Create/edit configuration or KB binding | OWNER, ADMIN, EDITOR |
| Explicit publish/unpublish; archive | OWNER, ADMIN |

Creation starts at DRAFT/revision 1. PATCH requires `expected_revision`; changes
are serialized by a row lock and stale revisions return 409. An actual configuration,
name or KB change advances revision and returns the assistant to DRAFT, unless an
owner/admin explicitly publishes the new configuration in the same PATCH. This
also applies to editor changes to a published assistant. Publishing/unpublishing
advances revision only when state changes. No-op updates preserve the revision.
DELETE archives and advances revision; it also requires the expected revision.

Publication controls assistant configuration visibility/state; it does not imply
that the KB has finished ingestion. Publishing an active empty KB is allowed.
Readiness and answer-not-found handling remain the existing RAG service's concern.

## API and sample payloads

Prefix: `/api/v1/organizations/{org_id}/assistants`, bearer access token required.

| Method | Path | Behavior |
| --- | --- | --- |
| POST | prefix | Create draft, 201 |
| GET | prefix | Paginated list; page/page_size, optional kb_id/status filters |
| GET | prefix/{assistant_id} | Authorized detail |
| PATCH | prefix/{assistant_id} | Edit configuration/publish with expected revision |
| DELETE | prefix/{assistant_id}?expected_revision=3 | Archive, 204 |

Create in Postman with raw JSON:

```json
{
  "public_id": "SupportAssistant01",
  "name": "Support assistant",
  "kb_id": "<authorized KB UUID>",
  "settings": {
    "language": "ar",
    "tone": "friendly",
    "fallback": "المعلومة دي مش موجودة في المستندات المتاحة.",
    "top_k": 3,
    "score_threshold": null
  }
}
```

Save the returned `id` and `revision`. Publish using PATCH on that assistant:

```json
{"expected_revision": 1, "status": "PUBLISHED"}
```

Use the latest revision for later edits. Nested settings patches merge with stored
settings rather than resetting omitted fields:

```json
{"expected_revision": 2, "settings": {"tone": "professional", "top_k": 5}}
```

This edit produces DRAFT/revision 3. After review, publish revision 3, then use the
new returned revision for deletion or further edits. `score_threshold: null` clears
the threshold; null is rejected for other fields. Unknown/immutable fields and
invalid settings return a content-free 422 validation response.

Settings: language `en`/`ar` (default en), tone `professional`/`friendly`/`concise`,
fallback 1..500 non-NUL characters, top_k integer 1..100 (default 3), optional finite
threshold -1..1. Name is 1..100 characters, public ID 1..63 ASCII alphanumeric
characters. Pagination limits match KB routes: page 1..100000, page_size 1..100;
status filters accept DRAFT/PUBLISHED, archived entries are excluded.

These settings are saved/versioned here. They do not change the existing direct
KB answer endpoint; assistant-specific chat will consume them in subsequent work.
No assistant configuration or answer cache was introduced.

## Upgrade and verification

33 focused tests passed: 10 assistant/schema/migration tests, 15 existing migration
and schema checks, 3 KB authorization tests and 5 RAG/lifespan/Compose regressions.
All database tests used disposable PostgreSQL containers.

From `src`, with the existing migration-role URL configured in the environment:

```bash
python -m alembic upgrade head
python -m alembic current
```

Expected head: `0012`. Runtime Compose uses its existing migrate service. The new
migration was tested only on disposable databases; no live database was migrated.
Downgrading to `0011` is permitted only when the assistant table is empty. It
explicitly refuses to discard any draft, published or archived configuration.
Back up/review data before considering any destructive rollback.

Focused checks use the application Python environment, from `src`:

```bash
PYTHONPATH=../eval MR20_INTEGRATION=1 python -m unittest test_assistants
PYTHONPATH=../eval MR04_INTEGRATION=1 python -m unittest test_migrations
PYTHONPATH=../eval MR12_INTEGRATION=1 python -m unittest test_knowledge_bases
```

Coverage includes schema validation, CRUD/publishing/revisions, nested patches,
roles/revocation, tenant/KB isolation, raw SQL RLS/composite FK enforcement,
pagination/rebinding, stale/concurrent updates, read-only/archived KB gates,
migration round trips and data-preserving downgrade refusal. The migration suite
also runs Alembic's ORM/schema drift check. Small existing RAG, API lifespan and
Compose configuration regressions were checked with deterministic providers.
No live model calls or full production deployment were performed.
