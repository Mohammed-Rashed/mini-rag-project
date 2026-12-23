# Sanad dashboard — MR-25 to MR-28

**Sanad (سَنَد)** is the product name for the dashboard: in Arabic scholarship an
*isnad* is the chain of sources behind a statement, matching an assistant that cites
its sources. The UI uses a dark aurora sidebar/sign-in panel, gradient accents,
inline SVG icons and system fonts only (no remote assets, CSP-safe), English/Arabic
RTL, and honors `prefers-reduced-motion`. A reload shows a short "Restoring your
session…" splash, never the sign-in form, until the refresh cookie is checked.

React + TypeScript + Vite, backed by the existing MR-11 FastAPI authentication and
membership APIs. MR-25 provides sign-in, explicit organization selection, logout,
refreshable access/roles, empty/error/loading states and a responsive English/Arabic
shell. MR-26 adds KB creation/selection and document upload/status/retry/delete.
MR-27 adds assistant configuration/publishing and an authenticated Playground.
There are no fake metrics or customer API keys in this frontend.

## Run locally

Use Node **22.12+** (verified here with Node 26.13.1), and run your existing FastAPI
API on `http://127.0.0.1:5000` with its PostgreSQL configuration/migrations ready.
No new migration or Python dependency is introduced by MR-25, MR-26 or MR-27.

From the repository root:

```bash
cd frontend
npm ci
npm run dev
```

Open **http://127.0.0.1:5173** and sign in using an existing account. The only
organization of the account opens at once; with more than one, choose one from the
list (`/api/v1/me`). If none appear, ask the owner for an invitation link, which
their **Team** page makes. A new organization starts with a link too, from the
**Companies** page of the platform's owner ([EXT-03.H](../docs/EXT-03H-company-invite.md)).
Only the first account of a new server is made through the API
([docker/RUNTIME.md](../docker/RUNTIME.md)); do not add a public sign-up page or put admin
credentials in build configuration to work around missing membership.

If your API uses another address, create `frontend/.env.local`:

```dotenv
DASHBOARD_API_TARGET=http://127.0.0.1:8000
```

Restart Vite after changing it. This is a development-server proxy target; it is
not a browser setting and is not prefixed `VITE_`. No secrets are needed here.
Browser requests always use `/api/v1/...` on the frontend's own origin. The Vite
proxy forwards `/api` to FastAPI, so no broad CORS change is needed. The dev server
binds loopback only. Existing API/database/worker commands and Compose remain
unchanged. See the [Vite guide](https://vite.dev/guide/) for build-tool setup.

## Links — UX-01

Every page has its own address. Reload, back/forward, "open in a new tab" and a copied
link return to the same place:

| Address | Opens |
|---|---|
| `/` | sign-in, then the only organization or the list to choose from |
| `/app/<slug>` | the organization's home page |
| `/app/<slug>/<page>` | `inbox`, `conversations`, `questions`, `knowledge`, `assistants`, `playground`, `integrations`, `usage`, `team`, or `companies` for the platform's owner |
| `/app/<slug>/<page>/<id>` | one conversation, knowledge base or assistant |
| `/app/<slug>/integrations/<section>` | `widget`, `whatsapp`, `api`, `tools` or `verification` |
| `/invite#<ar\|en>.<token>` | an invitation: the person joins the team ([EXT-03.G](../docs/EXT-03G-invite-link.md)) or opens their own company ([EXT-03.H](../docs/EXT-03H-company-invite.md)), and is signed in |

`src/routes.ts` knows the addresses, and `src/router.tsx` is a small router on the
browser's History API (no dependency). Addresses never hold filters, typed text or
tokens. The one exception is an invitation's one-time token: it comes after the `#`,
which browsers send to no server. Without a session, sign-in keeps the address and
then opens its page. An unknown address, an organization that the account is not in,
a deleted item and a page that the role may not open each say so; the server still
checks every request.
To add a page, add its name in `routes.ts` and its icon, roles and component in
`App.tsx`. The web server must send unknown paths to `index.html` (see below).
See [UX-01 report](../docs/UX-01-links-and-dashboard-refresh.md).

## Session behavior

- Login, rotating refresh, logout and membership reads reuse `/auth/login`,
  `/auth/refresh`, `/auth/logout` and `/me` under `/api/v1`.
- The access token (15 minutes) stays in a private in-memory client. The refresh
  token (7-day absolute session) is an `HttpOnly; Secure; SameSite=Strict` cookie
  `mr_refresh` scoped to `Path=/api/v1/auth`, which JavaScript cannot read. **A
  reload keeps you signed in**: on load the client calls `/auth/refresh` with the
  cookie and receives a fresh in-memory access token. Tokens never enter local/
  session storage, URLs, React state or logs; password input is cleared on submit.
- The browser flow is opt-in per request with `X-Auth-Mode: cookie`; in that mode
  login/refresh omit `refresh_token` from the JSON body. CSRF defenses: the custom
  header (forces a CORS preflight the API never grants), SameSite=Strict, and
  rejecting a mismatched `Origin`/`Host` or cross-site `Sec-Fetch-Site` with 403.
  The reverse proxy must preserve the `Host` header. API clients that send
  `{"refresh_token": ...}` in the body keep the previous behavior.
- Rotation is single-use, and it ends the access token before it. The tabs of one
  browser therefore share one token: a new tab asks an open one for it
  (`BroadcastChannel`, in memory only), and one tab at a time renews it
  (`navigator.locks`). Signing in or out in one tab reloads the others.
- Browsers accept `Secure` cookies on `http://127.0.0.1` and
  `localhost`; for another plain-HTTP dev host set `AUTH_COOKIE_SECURE=false`.
- An expired access token triggers one serialized refresh, and the refused request is
  sent again. This includes writes, because the server checks the session before it
  does anything. Concurrent refused requests share the rotation. Failed refresh does
  not loop. Auth
  requests have a 15-second deadline, omit cookies, refuse redirects and disable
  browser caching. Only `/auth/*` requests send cookies; all other API calls omit
  them and use the bearer access token. A write with an uncertain outcome (lost
  connection, timeout) is never repeated automatically.
- Logout immediately clears the UI and local credentials, then requests server
  revocation. Late login/refresh results cannot restore a logged-out session;
  late returned credentials receive a best-effort logout. If server logout fails,
  the UI explicitly warns that server revocation was not confirmed. Logout revokes
  the server session and clears the cookie; closing the tab without signing out
  leaves the session valid until its 7-day expiry.
- The organization in the address must be one of the server-returned memberships.
  Refresh clears the visible workspace while loading and closes an organization whose
  membership was removed. A switch opens the same page in the other organization if
  the role allows it, never the same item, and replaces the workspace subtree. Names
  render as React text,
  never raw HTML. MR-26 calls the existing scoped management APIs. Changing org,
  role or KB cancels the previous screen's requests/polls and clears its data.
- Membership/role display is a snapshot, refreshed explicitly. The UI is not an
  authorization boundary; backend membership, account status and RLS remain
  authoritative. No live revocation push channel is introduced.

## Knowledge bases and documents — MR-26

Open **Knowledge bases** in the menu. Owners/admins/editors can create a KB (its
public ID is made from the name), open it and upload one PDF or UTF-8 TXT using file
input or drag/drop anywhere on the page. Viewers can browse.
The client checks non-empty input and extension; the server enforces its configured
size, MIME, PDF/text and content limits. Browser MIME is normalized from the file
extension; server content validation remains authoritative. Scanned PDFs need OCR.

Lists paginate in pages of 20. A document card says in one word where the document
stands, and explains a failure. Expand **Details** for the version and job states,
attempts, error code, IDs and checksum. An old active version may remain searchable while a
newer version has failed. Pending work on the current page refreshes every three
seconds after the previous read completes; polling stops on terminal states,
errors or navigation. Use **Refresh** for work started elsewhere or a failed read.

**Retry processing** is offered for failed jobs: editors can retry ingestion;
failed deletion cleanup requires owner/admin. Owners/admins can **Delete document**
and review an inline confirmation. Accepted deletion excludes it from search
immediately while cleanup runs asynchronously. Cancel sends no delete request.

If the outcome of a write is uncertain, refresh the list before repeating it.
Cancelled requests cannot roll back server-accepted
work. Upload requests allow 120 seconds; ordinary requests retain 15 seconds.
KB rename/archive, replacement uploads, custom chunk settings, healthy-version
reprocessing and assistant/playground screens are outside this UI slice.
Ingestion still needs the configured dispatcher/worker, embedding model and MR-23
policy when enforcement is enabled; the dashboard does not bypass/provision them.
See [MR-26 implementation and checks](../docs/MR-26-knowledge-base-documents-ui.md).

## Assistants and Playground — MR-27

Open **Assistants** in the menu. Owners/admins/editors can create an assistant (name,
authorized KB, answer language, tone, fallback answer, retrieved chunks and optional
minimum score; its public ID is made from the name) and edit saved settings. Every
save sends `expected_revision`; a revision conflict keeps your edits and asks you to
reload. A changed assistant becomes a draft unless the save publishes it, so on a
published one owners/admins choose **Save and publish** or **Save as a draft**. An
editor's save makes it a draft, and the form says so before saving. Only
owners/admins see **Publish / Unpublish**; the playground never publishes.
Viewers can read configuration but cannot open the Playground.

**Playground** (menu, or the tab inside an assistant) tests the *saved*
configuration — draft or published — with the signed-in user's own conversation,
through `POST /api/v1/organizations/{org}/playground/chat`. It uses the same
ChatService, retrieval, prompt, history and usage admission as the public chat API,
but authenticates with the dashboard session, not an integration key. Answers show
source chips (document/page) with expandable excerpts (authorized users only),
total tokens (or "Unknown") and retrieval/generation latency. "No supported answer
found" is shown when the fallback is returned, with no invented sources.

Each message gets one `Idempotency-Key`. On a failed/uncertain request, **Retry
request** resends the identical key and payload, so a completed turn is replayed
rather than generated or charged twice. **New conversation** starts a fresh
server-owned conversation; history is loaded by the server, never sent by the
browser. Playground requires `USAGE_ENFORCEMENT_ENABLED=true`, an active MR-23
organization policy, control Redis and a configured generation model; otherwise it
returns 503/429 and the UI shows operator guidance. Org/role switches cancel pending
chat and discard the previous conversation from the screen.
See [MR-27 implementation and checks](../docs/MR-27-assistants-playground.md).

## Integration — MR-28

Owners/admins open **Integrations → Server API** to create API keys limited to chosen
assistants, copy the secret once, revoke keys, and copy ready cURL / Laravel /
Node.js code filled with the API URL and assistant ID. Snippets never contain the
secret. The Laravel files match `docs/examples/laravel` (checked by `npm test`).
See [MR-28 report](../docs/MR-28-api-integration.md).

## Website widget — MR-30

Owners/admins configure a chat bubble per published assistant in **Integrations →
Website widget** and copy one `<script>` tag. `public/widget/v1/widget.js` (the
loader) draws a launcher in a shadow root and lazily opens `embed.html`, a
cross-origin iframe from this host. The iframe learns the host page's origin only
from the browser-verified `MessageEvent.origin` of `SANAD_INIT`; the API then
checks it against the widget's allowlist. The guest token lives only in the
iframe's memory. A separate resume key in the iframe's own `sessionStorage` continues
the chat on the next page of the same tab, for a day at most. See the
[MR-30](../docs/MR-30-widget-embed.md) and
[EXT-09.D](../docs/EXT-09D-widget-continuity.md) reports.

## Conversations and usage — MR-31

Owners/admins get **Conversations**, which lists every conversation from all three
channels: dashboard, API and widget. They can filter by assistant, channel and
period, and read a transcript with source names and pages; excerpts stay in the
Playground. They also get **Usage**: limit-period meters with labelled near and
over alerts, requests per day with a table, and a split by source. Reported tokens,
counted tokens and estimated cost are kept apart. The menu shows both only to owners
and admins. See [MR-31 report](../docs/MR-31-conversations-usage.md).

## Answer reuse opt-in — MR-32

The assistant form has a "Reuse identical answers for a few minutes" checkbox
(`settings.answer_cache`, default off). It only takes effect when the operator
enables `CACHE_ANSWER_ENABLED`; see [MR-32 report](../docs/MR-32-static-answer-cache.md).

## Build and hosting contract

```bash
npm run build
```

Serve `frontend/dist` from your web server over HTTPS. Reverse-proxy `/api/` to
the existing FastAPI service **on the same public origin**, preserve Authorization
and request bodies, disable caching for API/auth responses, and never log tokens,
passwords or request bodies. Do not redirect API requests to another origin. Route
remaining dashboard paths to `index.html`; missing assets must return 404. Deploy
the dashboard at the origin root for this initial shell.

Configure host response headers: a CSP allowing only same-origin scripts/styles,
`connect-src 'self'`, `object-src 'none'`, `base-uri 'self'`,
`frame-ancestors 'none'`; `X-Content-Type-Options: nosniff`; and an appropriate
HTTPS/HSTS policy. This app uses no remote fonts, scripts, images or telemetry.
The HttpOnly refresh cookie and memory-only access token reduce token theft but do
not protect against an active same-origin script compromise; maintain CSP and
dependency controls.

**Widget paths need different headers** (the dashboard must stay unframable):

| Path | Headers |
|---|---|
| `/embed.html` and `/assets/embed-*` | **no** `frame-ancestors 'none'` and no `X-Frame-Options`; either omit `frame-ancestors` or list your customers' origins. Keep `default-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'`, `Referrer-Policy: no-referrer`, `nosniff`. Cache `embed.html` with `no-cache`. |
| `/widget/v1/widget.js` | `Content-Type: text/javascript`, `nosniff`; no CORS header is needed (it loads as a classic script). Cache briefly (e.g. `max-age=300`) so fixes roll out; the `v1` path is the compatibility contract. |
| everything else | the dashboard headers above, including `frame-ancestors 'none'`. |

Embed security does not rely on `frame-ancestors`: a page not on the allowlist gets
403 from `/api/v1/widget/session`, because the parent origin comes from the browser.
Set `WIDGET_EMBED_ORIGINS` on the API to this host's public origin.

`npm run preview` is a local static build check on port 4173, not a production
server, and intentionally has no API proxy.

**Compose host (MR-33).** `frontend/Dockerfile` packages `dist/` into an
unprivileged, read-only nginx image. Its config is in `deploy/nginx.conf` and
`deploy/snippets/`, and implements the header table above plus the same-origin
`/api/` proxy. Missing assets return 404, deep links fall back to `index.html`,
and logs contain no query strings or bodies. Run `npm run build` before
`docker compose ... up --build`; see `docker/RUNTIME.md`. Persistent login uses the HttpOnly refresh cookie
described above; do not add localStorage/sessionStorage tokens (the bubble's resume key,
EXT-09.D, is the one approved exception).

## Focused tests

```bash
npm test
npx playwright install chromium
npm run test:e2e
npm run build
```

Playwright owns a temporary loopback Vite server on port 5177 and uses mocked API
responses in a real Chromium browser. It checks sign-in/errors, org switching and
revocation refresh, empty state, expiry rotation, reload restore/logout, RTL/mobile layout,
and escaped names. MR-26 adds KB/document creation,
multipart upload, polling, retry/delete, role controls, pagination, scope-switch
races and expired-session checks. MR-27 adds assistant create/edit/publish,
revision conflicts, role controls, playground citations/excerpts, answer-not-found,
idempotent retry, org switch during chat and Arabic mobile chat. MR-30 adds a
cross-origin widget test (fixture shop on `localhost:5177`, embed on
`127.0.0.1:5177`): lazy iframe, origin handshake, hostile host CSS, text-only answers,
denied origin, busy retry with the same message ID, duplicate installs, phone full
screen, and the dashboard widget settings. MR-31 adds history filters and transcript
paging, text-only previews, usage meters and alerts, the daily and source tables,
editor lockout, and the Arabic phone layout. UX-01 adds page links (reload, back/forward,
new tab, unknown, deleted and closed pages, another organization), two tabs sharing one
session, the phone menu and the home page. The test server uses its own Vite cache and an
explicit multi-server flag to coexist with a port-5173 dev server. Unit tests check
session races, scoped contracts and failure handling. These do not claim a browser-to-live-API end-to-end deployment
test. Existing real PostgreSQL auth/tenant tests are run separately; see the
[MR-25 review report](../docs/MR-25-dashboard-auth-shell.md).

Browser traces/screenshots live under ignored `test-results/`; never commit traces
from real accounts because request headers/bodies may contain credentials. The
included tests use only synthetic credentials. `package-lock.json` pins the
installed dependency tree; use `npm ci` for reproduction.
