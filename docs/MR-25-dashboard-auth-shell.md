# MR-25 — dashboard authentication and shell

Status: implemented for review on `feature/mr-25-dashboard-auth-shell`.

The existing FastAPI/PostgreSQL authentication, refresh rotation and tenant
membership model remain authoritative. This MR adds the planned React/TypeScript/
Vite frontend in `frontend/`; it does not replace the backend or introduce a second
auth service. It provides sign-in, account email, an explicit membership-derived
organization picker, current role, logout, access refresh, useful empty/error states,
and a responsive RTL/LTR shell. Future page buttons are disabled; no MR-26 screens,
dashboard statistics, document operations or model calls are implemented.

## Implementation and scope

- `frontend/src/session.ts`: same-origin, memory-only token client; single-flight
  rotating refresh on an expired read; bounded requests, safe errors, logout and
  late-response guards. No automatic write retries or browser credential storage.
- `frontend/src/App.tsx`, `main.tsx`, `style.css`, `index.html`: bilingual login,
  explicit org selection, membership refresh/removal handling, loading/error/empty
  states and shell. Selected org data is discarded or replaced before displaying
  another workspace. Text is rendered through React, without raw HTML.
- `frontend/package.json`, `package-lock.json`, `tsconfig.json`, Vite/Vitest/
  Playwright configuration and `.gitignore`: reproducible build/test scripts,
  development-only same-origin API proxy, ignored generated assets/traces.
- `frontend/src/session.test.ts`, `frontend/tests/dashboard.spec.ts`: focused unit
  and browser coverage with synthetic identities.
- `eval/test_auth.py`: replace fixture TRUNCATE with ordered DELETEs in the class's
  own disposable database. The newer `api_keys -> users` foreign key made the old
  TRUNCATE invalid even when that referencing table was empty. No assertions or
  production constraints were removed; no shared fixture or live database changed.
- `frontend/README.md` and the dashboard link in `src/README.md`: local startup,
  session limitations, hosting and reproduction commands.

No new database migration, settings secret, API endpoint, Python dependency,
Docker/production configuration change or deployment is included. Existing dirty
files and completed MR documentation/implementation-plan entries are preserved.

## Security and operational limits

Tokens stay in memory, not cookies/storage/URLs; the page deliberately signs out
on reload. No persistent-login/refresh cookie or CSRF mechanism is added because
requests omit cookies and explicitly attach the bearer credential. HTTPS and
same-origin reverse proxying are required for production; the development Vite
proxy is not a production server. API responses must not be cached. Required host
headers/CSP and handling of failed server logout are documented in the frontend
README. Browser-managed password saving is under the user's control.

The org list comes from authenticated `/me`, not URL/local storage input. No
tenant resource list/detail data is loaded in this shell. Role display cannot
grant permission; later pages must continue to use backend tenant checks and
scoped repositories. Explicit refresh replaces revoked memberships. There is no
real-time revocation push or frontend-only permission enforcement claim.

## Verification

- **10 unit tests passed** for request security options, refresh concurrency,
  expiry/no-loop, no retries on denied reads/login, no persistence across clients,
  logout failures, late response/rotation races and malformed/safe errors.
- **8 Chromium browser tests passed** against a real Vite server with mocked API
  responses: login/org switching/logout, bad credentials, empty memberships,
  refresh/reload, Arabic RTL at 390px, revoked membership removal, retry after a
  membership error, escaped organization names and disabled later-stage pages.
- **5 existing backend tests passed** with `MR11_INTEGRATION=1`, including four
  real PostgreSQL authentication/tenant tests on a disposable database and one
  password verification test. No skips were counted as passes.
- `npm run build` passed TypeScript checking and the production Vite bundle.
- `npm audit --omit=dev --audit-level=high` reported zero production dependency
  vulnerabilities at this run; this is not a full application security audit.

Total: **23 distinct passing tests**, no paid provider calls. Initial browser
tests exposed an unbound native `fetch` invocation; the default client now invokes
global fetch through a wrapper, and all browser tests passed after correction.
The old auth reset also failed before the fixture-only fix described above.
No current failures remain in these focused checks. A live browser-to-API test,
full suite, production hosting, Compose integration and paying-customer acceptance
are not claimed by this MR.

Reproduce frontend checks in `frontend` with `npm ci`, `npm test`,
`npx playwright install chromium`, `npm run test:e2e`, `npm run build`.
Backend checks, from `src` with the existing application environment:

```bash
MR11_INTEGRATION=1 PYTHONPATH=../eval python -m unittest test_auth -q
```

See [frontend startup and hosting instructions](../frontend/README.md).
Stop for review here; MR-26 has not started. Suggested commit:
`Add dashboard sign-in and organization selection shell`.
