# MR-27 — assistants and playground

Implemented for review on `feature/mr-27-assistants-playground`. MR-28 has not started.
The implementation plan and earlier MR reports are unchanged.

## Delivered scope

**Assistants UI** (`frontend/src/AssistantWorkspace.tsx`, `assistant-api.ts`,
`assistant-copy.ts`): paginated list, create, and edit of name, KB (paginated,
authorized KBs only), answer language, tone, fallback, `top_k` and optional
`score_threshold`. The public ID is fixed after creation. All PATCHes carry
`expected_revision`; a 409 keeps the form's edits and asks for a reload, with no
automatic PATCH retry. Owners/admins can publish or unpublish. Editing a published
assistant returns it to draft (existing MR-20 behavior). The playground never publishes.

**Playground**: a chat panel with user/assistant bubbles, source chips
(document · page) with expandable excerpts, an answer-not-found badge, total tokens
(`Unknown` when the provider gives none), retrieval/generation latency and
**New conversation**. Everything renders as React text nodes. Raw HTML in
excerpts is shown as text.

**Backend** (`src/routes/playground.py`, `services/chat_service.py`,
`services/chat_contract.py`, `main.py`):
`POST /api/v1/organizations/{org_id}/playground/chat`. It authenticates with the
dashboard bearer session and needs an OWNER/ADMIN/EDITOR membership. It tests
draft or published assistants, and the server owns the conversation
(`ConversationScope.dashboard`, actor = signed-in user). It reuses the same
`ChatService._answer`, RAG prompt, bounded server-loaded history and MR-23
`QuotaService` reservation/ledger/idempotency as `/api/v1/chat`. Only the
transport/auth (`resolve_dashboard`, `DashboardAssistantAccess`) and the response
(`include_excerpts=True`: `chunk_id`, `text`, `timing`) differ. It does not update
API-key `last_used_at`.

The plan's table lists `/assistants/{assistant}/playground/chat`. This
implementation keeps the org-scoped path with `assistant_id` in the body, so the
request shape matches `/api/v1/chat`. The authorization is the same.

No migration, queue, Python/npm dependency, secret or deployment change.

## Roles and safety

| Operation | Owner/Admin | Editor | Viewer |
| --- | --- | --- | --- |
| List/read assistants | Yes | Yes | Yes |
| Create/edit settings | Yes | Yes | No |
| Publish/unpublish | Yes | No | No |
| Playground chat | Yes | Yes | No (403) |

- The request schema forbids extra fields. `external_user_id`, `history`, `org_id`
  and `top_k` overrides are all rejected (422).
- A foreign org, assistant or conversation returns 404, and another member's
  conversation is not reusable.
- Fails closed: enforcement disabled returns 503; a paused or missing policy
  returns 429; a Redis outage returns 503 with no secret in the body, and no model
  call is made in any of these cases.
- The idempotency stamp includes assistant revision, KB epoch, embedding config
  hash, model and prompt revision. A changed payload or a changed revision on
  replay returns 409, without generating again.
- If the assistant changes or the session is revoked during generation, the reply
  is not stored and no excerpts are returned. No SQL transaction stays open across
  model I/O.
- UI: one `Idempotency-Key` per message. **Retry request** resends the identical
  key and body. The response validator rejects malformed citations or usage and
  any substituted `conversation_id`. Switching org or role aborts a pending chat
  and drops the conversation.

## Verification (this run)

- **22 frontend unit tests passed** (`npm test`). Five are MR-27 API-contract
  tests: no implicit publish, foreign scope/revision rejection, stable idempotent
  retry without client history, malformed citation/usage/conversation rejection,
  and honest answer-not-found/unknown usage.
- **29 Chromium tests passed** (`npm run test:e2e`, mocked API, real Vite).
  Nine are MR-27 tests: create/edit/publish/unpublish, playground
  citations/excerpts/tokens/latency with escaped HTML, answer-not-found,
  explicit retry without duplicating the question, revision conflict, VIEWER/EDITOR
  controls, org switch during pending chat, and usage-admission error plus Arabic
  mobile layout.
- `npm run build` (TypeScript check + Vite production bundle) passed.
- **Backend not run in this session.** `eval/test_playground.py` has 1 schema test
  and 7 `MR27_INTEGRATION=1` tests. The integration tests use a disposable
  PostgreSQL and Redis in Docker, plus deterministic model doubles. No available
  local interpreter had the project dependencies (system Python 3.14 and the
  `mini-rag-app` conda env, which is 3.8, both lack `langchain_core`). Nothing was
  installed. Run:

```bash
cd src
MR27_INTEGRATION=1 PYTHONPATH=../eval python -m unittest -v test_playground
```

  Suggested regression check for the shared chat path:
  `MR22_INTEGRATION=1 MR23_INTEGRATION=1 PYTHONPATH=../eval python -m unittest -q test_chat test_usage`.

No paid provider calls. This run does not cover a live browser-to-API test,
live-model answer quality, or production hosting.

## Files

Backend: `src/routes/playground.py` (new), `src/services/chat_service.py`,
`src/services/chat_contract.py`, `src/main.py`, `eval/test_playground.py` (new).
Frontend: `AssistantWorkspace.tsx`, `assistant-api.ts`, `assistant-api.test.ts`,
`assistant-copy.ts`, `tests/assistants.spec.ts` (new); `App.tsx`, `style.css`,
`tests/dashboard.spec.ts` updated. Docs: `frontend/README.md`, `src/README.md`, this report.

## Follow-up: keep dashboard sign-in across reloads

Requested during review: a page reload used to sign the user out (MR-25 kept both
tokens in memory). The refresh token is now an `HttpOnly; Secure; SameSite=Strict`
cookie on `Path=/api/v1/auth`, opted into with `X-Auth-Mode: cookie`. The access
token stays in memory, and a reload restores it via `/auth/refresh`. CSRF layers:
the custom header, SameSite=Strict, and a 403 for a mismatched Origin/Host or a
cross-site Sec-Fetch-Site. JSON-body refresh for API clients is unchanged. New
setting `AUTH_COOKIE_SECURE` (default true). No migration.

Files: `src/routes/auth.py`, `src/helpers/config.py`, `eval/test_auth.py` (new
cookie/CSRF/replay test), `frontend/src/session.ts`, `App.tsx`, `session.test.ts`,
`tests/dashboard.spec.ts`, `frontend/README.md`.

Verified: 26 unit tests and 29 Chromium tests pass, including reload-restore,
sign-out-then-reload and a restore racing sign-out. The build passes. Against the
rebuilt live API through the Vite proxy: a restore without a cookie returns 401;
a cookie without the opt-in header returns 401; a foreign Origin or a cross-site
Sec-Fetch-Site returns 403; a failed restore clears the cookie; and legacy
JSON-body refresh still works. A real-account login then reload was not run, and
the new backend test was not run (no Python env with dependencies):
`MR11_INTEGRATION=1 PYTHONPATH=../eval python -m unittest -v test_auth`.

## Follow-up: Sanad redesign

Requested during review. The dashboard is renamed **Sanad (سَنَد)** and restyled:
- Dark aurora sign-in and sidebar, gradient accents, an SVG logo and icons.
- A sticky glass header with breadcrumbs, and a home overview with three step cards.
- Chat-style playground bubbles and source cards.

Everything uses system fonts, with no remote assets. Copy keys, labels and
accessible names are unchanged.

On reload the app now shows a splash screen until the session restore settles, so
the sign-in form never flashes. A new Chromium test delays the restore and checks
that the login form never appears.

Files: `frontend/src/App.tsx`, `style.css`, `index.html`, `tests/dashboard.spec.ts`.
Verified: 26 unit tests, 30 Chromium tests and the build pass. The screens were
reviewed from screenshots with mocked data; Playwright clears `test-results/` on
each run, so those screenshots are not kept.

Suggested commit: `Add assistant configuration and authenticated playground`.
Stop here for review.
