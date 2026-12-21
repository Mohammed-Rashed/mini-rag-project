# MR-26 — knowledge-base and documents UI

Implemented for review on `feature/mr-26-knowledge-base-documents-ui`.
MR-27 has not started. The implementation plan and completed MR reports are unchanged.

## Delivered scope

The MR-25 React/TypeScript/Vite shell enables **Knowledge bases** after organization
selection. It lists, creates and selects KBs through existing FastAPI endpoints.
Document screens support one-file PDF/UTF-8 TXT upload (file input/drag-drop),
paginated status, latest/active version and job details, failed-job retry and
confirmed asynchronous deletion. Loading, empty, errors and uncertain-write
outcomes have explicit messages. English/Arabic and responsive RTL/LTR are retained.

PostgreSQL/RLS and existing repositories remain authoritative; the SQL outbox,
dispatcher/Celery worker and existing ingestion services own processing/cleanup.
There is no new backend route, migration, queue, dependency, secret or deployment.
Earlier MR-25 and unrelated working-tree changes are preserved. No commit/push.

| Operation | Owner/Admin | Editor | Viewer |
| --- | --- | --- | --- |
| List/read KBs and documents | Yes | Yes | Yes |
| Create KB / upload | Yes | Yes | No |
| Retry failed ingestion | Yes | Yes | No |
| Delete / retry failed cleanup | Yes | No | No |

Backend checks still enforce current roles; hidden buttons do not confer access.
Pending ingestion cannot be retried from this UI. An older active version is
explicitly distinguished from a failed/pending latest version. Delete confirmation
is inline, cancel performs no write, and accepted deletion is not presented as
completed cleanup. Details show document/version/active-version/job IDs, attempt
count, checksum and the server's machine error code.

## Isolation and failure handling

- Lists request bounded pages of 20. Document reads poll every three seconds
  **after** the previous request finishes, only while that page contains pending
  jobs or pending cleanup. Terminal/error pages stop polling. External/new work
  on a terminal page requires Refresh; this is not a separate scheduler.
- Org/role changes, access refresh, KB switch and navigation unmount request owners.
  Cleanup aborts requests/timers and drops selected files/confirmation state. Late
  old-scope responses cannot repopulate another screen. Failed reads clear data;
  failed refresh credentials return to sign-in and remove tenant UI.
- API wrappers validate UUIDs, page contracts, duplicate IDs and returned document
  KB identity. URLs use selected server-returned scope; backend membership and RLS
  remain authoritative. Names/codes render as text, without raw HTML.
- The existing memory-only bearer client is reused. Scoped GETs can rotate expired
  credentials once; writes are never automatically retried. Requests omit cookies,
  disable caching and reject redirects. No tokens or uploads are logged/persisted.
- Multipart uses the browser-generated boundary. The client checks extension and
  non-empty input and normalizes MIME; the server enforces size/PDF/UTF-8/content.
  Upload requests allow 120 seconds; ordinary requests retain 15 seconds.
- One mutation is allowed in flight per screen. Timeout/server/network failures
  may have an unknown commit outcome: refresh before repeating. Aborting navigation
  cannot roll back accepted work. Only allowlisted file-validation errors get
  specific messages; raw API diagnostics are not displayed.

KB rename/archive, replacement uploads, custom chunk controls, healthy-version
reprocessing and MR-27 assistant/playground pages are outside this focused UI slice.
Existing API capabilities remain available. Ingestion still needs configured
worker/dispatcher, embedding model and MR-23 policies when enforcement is enabled.

## Verification

**47 distinct tests passed**, with zero paid provider calls:

- 17 frontend unit tests: ten existing session checks plus seven scoped API,
  multipart, cancellation, contract, role and no-write-replay checks.
- 20 Chromium browser tests with a real Vite server and mocked API responses:
  eight MR-25 regressions plus twelve MR-26 cases covering creation/empty state,
  Arabic multipart upload, queued-to-ready polling, retry/delete confirmation,
  previous active version, role controls, org/KB switch races, pagination,
  file/OCR/conflict/uncertain-write errors, expired polling and RTL/mobile safety.
- Ten existing backend checks on disposable PostgreSQL: KB CRUD/RLS/isolation
  and legacy gate (three); document upload/invalid-content/authorization (three);
  retry/delete/failed-cleanup/lifecycle authorization (four). Provider doubles
  are deterministic; live databases, uploads and providers are not used.
- TypeScript checking and production Vite build passed.

Initial browser startup conflicted with the user's existing Vite server. Only
test configuration changed: an isolated E2E cache and explicit multi-server flag
let owned port-5177 tests coexist with port 5173. No user process was stopped.
An expiry test's request-count assumption was also replaced with explicit expiry
after visible data, avoiding React StrictMode's initial cancelled read.
No current focused-check failure remains. Full-suite, live-model, production
hosting and browser-to-live-API test results are not claimed.

Frontend checks, from `frontend`:

```bash
npm ci
npm test
npx playwright install chromium
npm run test:e2e
npm run build
```

Backend checks, from `src` with the application environment and Docker:

```bash
MR12_INTEGRATION=1 MR13_INTEGRATION=1 MR15_INTEGRATION=1 PYTHONPATH=../eval \
python -m unittest -q \
  test_knowledge_bases \
  test_documents.DocumentTests.test_upload_status_listing_and_inactive_version \
  test_documents.DocumentTests.test_invalid_uploads_create_neither_objects_nor_rows \
  test_documents.DocumentTests.test_authorization_archive_and_read_only \
  test_versioned_ingestion.VersionedTests.test_retry_reindexes_same_immutable_source_and_validates_settings \
  test_versioned_ingestion.VersionedTests.test_delete_excludes_immediately_and_cleanup_retries_partial_file_deletion \
  test_versioned_ingestion.VersionedTests.test_failed_cleanup_can_be_retried_without_restoring_search_visibility \
  test_versioned_ingestion.VersionedTests.test_document_lifecycle_authorization
```

## Files and review boundary

New: `frontend/src/knowledge-api.ts`, `knowledge-api.test.ts`, `knowledge-copy.ts`,
`KnowledgeWorkspace.tsx`, `frontend/tests/knowledge.spec.ts`, and this report.

Updated: `frontend/src/session.ts`, `App.tsx`, `style.css`,
`frontend/tests/dashboard.spec.ts` (the disabled future-page assertion now targets
Assistants), `frontend/playwright.config.ts`, `vite.config.ts`,
`frontend/README.md`, and `src/README.md`. Backend implementation/tests are unchanged
by MR-26; the existing MR-25 auth fixture edit was preserved.

See [startup and operator flow](../frontend/README.md#knowledge-bases-and-documents--mr-26).
Suggested commit: `Add scoped knowledge-base and document management UI`.
Stop here for review.
