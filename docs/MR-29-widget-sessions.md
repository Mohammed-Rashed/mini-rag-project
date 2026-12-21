# MR-29: Widget API and guest sessions

This is the backend half of the embeddable chat widget. A public widget ID plus an
exact allowed parent origin yields a short-lived guest token. That token is bound
on the server to one organization, assistant, widget, visitor, conversation and
origin. MR-30 adds the hosted iframe, the JS loader, the dashboard screen and CORS.

The work sits in the working tree, uncommitted.

## API

### Owner/admin

Editors and viewers get 403.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/organizations/{org}/assistants/{assistant}/widget` | Read the config. Returns 404 until one has been saved. |
| PATCH | same path | Create (`expected_revision: 0`) or update with an optimistic revision. Fields: `enabled`, `allowed_origins`, `theme`, `citations`. |
| POST | `…/widget/sessions/revoke` | Incident switch: ends every active guest session of the widget. |

Save rules:
- `allowed_origins` takes at most 20 exact origins. They are normalized: lowercase,
  IDNA, default port dropped, no path/query/credentials/wildcards.
- **Only `https`** origins are accepted, except loopback hosts (`localhost`,
  `127.0.0.1`, `[::1]`, `*.localhost`).
- The widget can be enabled only when the assistant is **published** and at least one
  origin is set.
- `theme` holds `name`, `welcome_message`, `primary_color` (`#rrggbb`) and
  `position` (`right`/`left`).
- `citations` is `none` (default), `title` or `page`. Document text is never sent
  to guests.
- Whoever saves the widget becomes its acting owner/admin. If that person is
  demoted or removed, the widget stops working, the same way API keys behave.

### Public (guest)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| POST | `/api/v1/widget/session` | none | `{widget_id, parent_origin}` → 201 `{session_token, expires_in, conversation_id, config}` |
| POST | `/api/v1/widget/session/refresh` | `Bearer mr_ws_…` | Rotates the token. The old token stops working immediately. The conversation stays the same. |
| POST | `/api/v1/widget/chat` | `Bearer mr_ws_…` | `{message, client_message_id}` → `{request_id, conversation_id, message_id, status, answer, sources}` |

The guest never sends `org_id`, `assistant_id`, `conversation_id` or a user ID;
extra fields are rejected (422). Errors use the same envelope as `/api/v1/chat`:

| Status | Code | Meaning |
| --- | --- | --- |
| 403 | `origin_not_allowed` | Parent origin is not on the allowlist. |
| 403 | `embed_origin_not_allowed` | The request's `Origin` is not the configured embed origin. |
| 404 | `widget_not_found` | Unknown or disabled widget, unpublished assistant, or acting admin lost their role. |
| 401 | `invalid_session` / `session_expired` | Token is invalid, revoked, rotated away, or its widget/origin/assistant/admin changed. |
| 429 | `rate_limited` | Includes `Retry-After: 60`. |
| 429 | `session_limit_reached`, `quota_exceeded` | Turn cap per session, or org budget. |
| 503 | — | Usage enforcement or control Redis is unavailable. Guests are never admitted without them. |

## Security model

**Tokens**
- Format: `mr_ws_` plus 256 random bits. Only the SHA-256 digest is stored.
- The token is re-authorized on every call, and again under row locks just before
  the answer is saved. A disable, origin removal, revoke, issuer demotion,
  unpublish or config change that happens during generation is never persisted;
  the test covers this.
- TTL is `WIDGET_SESSION_TTL_SECONDS`, default 900 s. Renewal never goes past a
  fixed `renew_until` (`WIDGET_SESSION_MAX_AGE_SECONDS`, default 2 h).

**Conversations**
- Each session creates its own visitor (`actor_kind=VISITOR`, `channel=widget`) and
  conversation, protected by the existing conversation RLS.
- One session cannot read or continue another session's conversation, and the same
  `client_message_id` in two sessions is two separate requests.

**Usage and replay**
- Every chat goes through the MR-23 QuotaService: budget, concurrency, org rate, and
  a per-session rate.
- `client_message_id` is the idempotency key. Resending it replays the stored
  reply; a different body gets 409.
- The replay stamp includes the widget revision.

**Abuse limits (control Redis, fail closed)**

| Limit | Setting | Default |
| --- | --- | --- |
| New sessions per IP | `WIDGET_SESSION_RATE_PER_IP` | 20/min |
| New sessions per widget | `WIDGET_SESSION_RATE_PER_WIDGET` | 120/min |
| Renewals per session | `WIDGET_REFRESH_RATE_PER_SESSION` | 6/min |
| Turns per session | `WIDGET_MAX_TURNS_PER_SESSION` | 30 |

**Replies**
- Guest replies contain no excerpts, usage or timing data.
- Sources follow the widget's citation mode, de-duplicated.

**Embed origin**
- Optional `WIDGET_EMBED_ORIGINS` makes the API accept guest calls only from the
  hosted iframe origin (MR-30).
- Browser `Origin` and `parent_origin` checks are defense in depth, not proof of
  identity. A script can claim any origin, which is why the limits and budgets
  above apply.

**Database**
- Migration `0016` adds `widget_configs` and `widget_sessions` with tenant RLS.
- The app role may only *read* them before the tenant is known (lookup by public
  ID or token digest), the same way API-key lookup works.
- Downgrade refuses while any widget data exists.

## Verification (this run)

The backend tests ran inside the project's own API image (`mini-rag:local`, which
has all dependencies). A test-only Docker wrapper and port forwarder in the session
scratchpad let the existing disposable-database fixtures reach their Postgres and
Redis containers. Nothing was installed on the host.

- `test_widget`, **14 tests, all passed**:
  - 5 schema tests:
    - origin rules, including IDNA, http-only-for-loopback, wildcard, path and
      credentials;
    - guest fields cannot be injected;
    - admin validation;
    - token and ID formats, lifetime settings;
    - reply filtering by citation mode.
  - 8 integration tests (`MR29_INTEGRATION=1`, real PostgreSQL + pgvector and Redis,
    deterministic model):
    - chat with title citations, replay by `client_message_id`, 409 on a changed body,
      a single model call, VISITOR conversation, raw token not stored;
    - denied origin, http origin, unknown widget and disabled widget are rejected;
    - disable, origin removal, revoke-all and issuer demotion end live sessions;
    - renewal rotates the token, keeps the conversation and is bounded; expiry rejects;
    - two sessions stay isolated; a foreign org can't read or change the config;
    - IP rate limit with `Retry-After`, turn cap, Redis outage fails closed without
      leaking details, enforcement off gives 503;
    - embed-origin enforcement; editor gets 403; stale revision gets 409; draft
      assistant can't be enabled;
    - a config change during generation is not persisted.
  - 1 migration test:
    - `0015 → 0016` round trip;
    - `alembic check` confirms the models match the migration;
    - RLS is enabled;
    - downgrade refuses while widget data exists.
- Regression: the integration suites for auth (MR-11), conversations (MR-21),
  chat (MR-22), usage (MR-23) and playground (MR-27) were rerun, because the
  replay-stamp code was shared and `ChatService` gained a reply renderer.
  Result: **63 of 64 passed**.
  - The first run had 5 failures, and 4 of them were test problems, not code
    regressions:
    - Three migration-guard assertions hard-coded `0015`. They now use the
      migration head.
    - One cookie-logout assertion checked a hand-set cookie at path `/`. The
      server correctly deletes the cookie at `/api/v1/auth`.
  - Those 4 pass after the fix.
  - The remaining test, the MR-22 cURL contract check, fails only because the
    API image has no `curl` binary (exit 127). It needs a host or CI with curl.

**Not done:**
- No dashboard screen, hosted iframe or JS loader. These were added in MR-30.
- No CORS headers. MR-30 serves the iframe from the dashboard origin, so
  `/api` is same-origin and needs no CORS.
- Per-IP limits see the proxy's address when the API runs behind Vite or a reverse
  proxy. Trusted forwarded-for handling belongs to deployment hardening (MR-33).
- No cleanup job for expired session rows yet (MR-33).
- Guest conversations are not listed in the dashboard yet (MR-31).

## Files

**New:**
- `src/helpers/origins.py`
- `src/helpers/widget_config.py`
- `src/services/widget_service.py`
- `src/routes/widget.py` (public)
- `src/routes/widgets.py` (admin)
- `src/migrations/versions/0016_widgets.py`
- `eval/test_widget.py`
- this report

**Updated:**
- `src/models/relational.py`: `WidgetConfig`, `WidgetSession`
- `src/helpers/config.py`: widget settings
- `src/services/chat_service.py`: `WidgetAccess`, `answer_widget`, pluggable reply
  renderer
- `src/services/chat_admission.py`: shared `knowledge_stamp`
- `src/stores/cache/QuotaRedis.py`: fixed-window `hit`
- `src/main.py`: routers
- `src/README.md`

Suggested commit: `Add widget configuration, guest sessions and bounded widget chat API`.
Stop here for review.
