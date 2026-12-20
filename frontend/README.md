# Mini RAG dashboard — MR-25 / MR-26

React + TypeScript + Vite, backed by the existing MR-11 FastAPI authentication and
membership APIs. MR-25 provides sign-in, explicit organization selection, logout,
refreshable access/roles, empty/error/loading states and a responsive English/Arabic
shell. MR-26 adds KB creation/selection and document upload/status/retry/delete.
Assistants and Playground remain disabled until MR-27. There are no fake metrics
or customer API keys in this frontend.

## Run locally

Use Node **22.12+** (verified here with Node 26.13.1), and run your existing FastAPI
API on `http://127.0.0.1:5000` with its PostgreSQL configuration/migrations ready.
No new migration or Python dependency is introduced by MR-25 or MR-26.

From the repository root:

```bash
cd frontend
npm ci
npm run dev
```

Open **http://127.0.0.1:5173** and sign in using an existing account. Select an
organization returned by `/api/v1/me`. If none appear, ask an owner/administrator
to provision membership through the existing management API, then use **Refresh
access**. Account registration, organization creation and member administration
are outside this MR; do not add a public sign-up endpoint or put admin credentials
in build configuration to work around missing membership.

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

## Session behavior

- Login, rotating refresh, logout and membership reads reuse `/auth/login`,
  `/auth/refresh`, `/auth/logout` and `/me` under `/api/v1`.
- Access and refresh tokens stay in a private in-memory client. Password input is
  cleared on submit. Tokens never enter local/session storage, cookies, URLs,
  React state or logs. **Reloading the page requires signing in again**; no
  persistent or silent cross-tab login is provided.
- An expired access token triggers one serialized refresh and one read retry.
  Concurrent expired reads share rotation. Failed refresh does not loop. Auth
  requests have a 15-second deadline, omit cookies, refuse redirects and disable
  browser caching. Writes are not automatically retried.
- Logout immediately clears the UI and local credentials, then requests server
  revocation. Late login/refresh results cannot restore a logged-out session;
  late returned credentials receive a best-effort logout. If server logout fails,
  the UI explicitly warns that server revocation was not confirmed. Reloading or
  closing a tab drops memory but is not a server revocation; existing backend
  session expiry still applies.
- The organization picker uses only server-returned memberships. Refresh clears
  the visible workspace while loading and drops a selection whose membership was
  removed. A switch replaces the workspace subtree. Names render as React text,
  never raw HTML. MR-26 calls the existing scoped management APIs. Changing org,
  role or KB cancels the previous screen's requests/polls and clears its data.
- Membership/role display is a snapshot, refreshed explicitly. The UI is not an
  authorization boundary; backend membership, account status and RLS remain
  authoritative. No live revocation push channel is introduced.

## Knowledge bases and documents — MR-26

Select an organization, then **Knowledge bases** in the sidebar. Owners/admins/
editors can create a KB (name and alphanumeric public ID), select **Open documents**
and upload one PDF or UTF-8 TXT using file input or drag/drop. Viewers can browse.
The client checks non-empty input and extension; the server enforces its configured
size, MIME, PDF/text and content limits. Browser MIME is normalized from the file
extension; server content validation remains authoritative. Scanned PDFs need OCR.

Lists paginate in pages of 20. Document cards separate document state, latest
version state, job state, attempts and error code. Expand **Details** for IDs,
active version and checksum. An old active version may remain searchable while a
newer version has failed. Pending work on the current page refreshes every three
seconds after the previous read completes; polling stops on terminal states,
errors or navigation. Use **Refresh** for work started elsewhere or a failed read.

**Retry processing** is offered for failed jobs: editors can retry ingestion;
failed deletion cleanup requires owner/admin. Owners/admins can **Delete document**
and review an inline confirmation. Accepted deletion excludes it from search
immediately while cleanup runs asynchronously. Cancel sends no delete request.

Writes are never automatically retried. If an outcome is uncertain, refresh the
list before repeating it. Cancelled requests cannot roll back server-accepted
work. Upload requests allow 120 seconds; ordinary requests retain 15 seconds.
KB rename/archive, replacement uploads, custom chunk settings, healthy-version
reprocessing and assistant/playground screens are outside this UI slice.
Ingestion still needs the configured dispatcher/worker, embedding model and MR-23
policy when enforcement is enabled; the dashboard does not bypass/provision them.
See [MR-26 implementation and checks](../docs/MR-26-knowledge-base-documents-ui.md).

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
Memory-only tokens reduce persistent exposure but do not protect against an
active same-origin script compromise; maintain CSP and dependency controls.

`npm run preview` is a local static build check on port 4173, not a production
server, and intentionally has no API proxy. Production frontend container/Compose
integration remains a later deployment step; MR-25 does not alter private runtime
files or deploy anything. Future cookie-based persistent login would require
server changes and explicit CSRF/refresh design; do not add localStorage tokens.

## Focused tests

```bash
npm test
npx playwright install chromium
npm run test:e2e
npm run build
```

Playwright owns a temporary loopback Vite server on port 5177 and uses mocked API
responses in a real Chromium browser. It checks sign-in/errors, org switching and
revocation refresh, empty state, expiry rotation, reload/logout, RTL/mobile layout,
escaped names, and disabled future features. MR-26 adds KB/document creation,
multipart upload, polling, retry/delete, role controls, pagination, scope-switch
races and expired-session checks. The test server uses its own Vite cache and an
explicit multi-server flag to coexist with a port-5173 dev server. Unit tests check
session races, scoped contracts and failure handling. These do not claim a browser-to-live-API end-to-end deployment
test. Existing real PostgreSQL auth/tenant tests are run separately; see the
[MR-25 review report](../docs/MR-25-dashboard-auth-shell.md).

Browser traces/screenshots live under ignored `test-results/`; never commit traces
from real accounts because request headers/bodies may contain credentials. The
included tests use only synthetic credentials. `package-lock.json` pins the
installed dependency tree; use `npm ci` for reproduction.
