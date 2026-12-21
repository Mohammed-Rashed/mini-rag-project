# MR-33 — Runtime/CI hardening

Plan row: *Runtime/CI hardening | MR-30, MR-31 | clean Compose, SQL migrations,
full integration tests, no legacy runtime dependency after cutover.*

## What already existed

These parts were already in place before this MR, and MR-33 kept them.

**Runtime Compose (`docker/compose.runtime.yml`):**
- pinned image digests;
- file secrets, with no secrets in environment variables;
- read-only, non-root containers with no capabilities;
- a one-shot `migrate` job, which is the only container holding the admin DB
  password;
- separate DB roles for migrations and the app;
- health checks;
- no PostgreSQL or Redis host ports in production.

**Health and tests:**
- `/health/live` and `/health/ready`. Ready checks PostgreSQL, the index and, when
  enforcing, control Redis. It never makes a provider call.
- Integration suites that each start throwaway PostgreSQL+pgvector, Redis or
  MongoDB containers, including Alembic upgrade and downgrade on an empty database.

**The gaps** were:
- no CI;
- no frontend in Compose: the dashboard and widget had only a written header
  contract;
- per-IP widget limits saw the proxy's address.

## Changes

### 1. CI: `.github/workflows/ci.yml`

| Job | What it does |
|---|---|
| `backend` | Python 3.11 with pinned `requirements.txt` and `pip check`; byte-compile lint of `src` and `eval`; every unit/schema test; then **every integration suite** (all `MRxx_INTEGRATION` flags) against real disposable PostgreSQL+pgvector, Redis and MongoDB containers. Alembic runs from an empty database inside those fixtures. |
| `frontend` | `npm ci`, type check plus build, Vitest, Playwright (Chromium); uploads `dist/`. |
| `runtime` | Builds the API and web images and runs the **full Compose smoke test**: migrate, api, worker, dispatcher, Flower and web. It signs in through the web proxy, uploads, waits for READY and gets a grounded answer, checks Flower, then restarts the worker and the stack, retries and deletes. Then Trivy scans both images and fails on **fixed CRITICAL** CVEs. |

The CI needs no secrets: model and embedding calls use deterministic local
fixtures. Permissions are `contents: read`.

### 2. Dashboard and widget in Compose: the `web` service

**`frontend/Dockerfile`** is a pinned `nginx:alpine` image that copies the built
`dist/`. It needs no Node toolchain, because CI and local runs build first.

**The container runs:**
- as UID 101 on a read-only filesystem, with `/tmp` as tmpfs;
- with `cap_drop: ALL` and `no-new-privileges`;
- with the image's config-rewriting entrypoint skipped;
- with a `/healthz` health check.

**`frontend/deploy/nginx.conf`** implements the header table in the frontend
README:

| Path | Result (verified) |
|---|---|
| `/` and deep links such as `/conversations` | `index.html`; strict CSP with `frame-ancestors 'none'`, `X-Frame-Options: DENY`, nosniff, `no-cache` |
| `/embed.html` | framable: same CSP without `frame-ancestors`, `Referrer-Policy: no-referrer`, `no-cache` |
| `/widget/v1/widget.js` | `text/javascript`, nosniff, `max-age=300` |
| `/assets/*` | immutable caching on success; a missing file is a plain **404** and is not cached |
| `/api/` | same-origin proxy to `api:5000`, with `Host` kept exactly and `X-Forwarded-For` appended |

The server banner carries no version. Access logs hold the method, path, status
and timing only: no query strings, bodies, cookies or Authorization headers.

**Networking.** `web` sits only on a new private `edge` network, together with
`api`. It cannot reach PostgreSQL or Redis. The local overlay publishes it at
`127.0.0.1:${WEB_PORT:-8090}`. The production overlay needs
`MINI_RAG_WEB_RELEASE_IMAGE`, and the host TLS proxy should point at `web`.

**A bug found and fixed while checking.** The first proxy config sent `Host: $host`,
which drops the port. The API's refresh-cookie CSRF check compares Origin with
Host, so session restore returned **403** through the proxy. It now sends
`$http_host`. Through the proxy, the checks now give:
- register 201;
- cookie login 200;
- same-origin refresh 200;
- cross-origin refresh 403.

### 3. The visitor's real IP for widget limits

**New `helpers/client_address.py`.** `X-Forwarded-For` is believed only when the
TCP peer is in `WIDGET_TRUSTED_PROXIES`, a list of IPs or CIDRs that defaults to
empty. The chain is walked from the right, and the first untrusted address is the
client. That means:
- a visitor's own fake entries on the left are ignored;
- an untrusted peer can't spoof the address at all;
- a malformed hop stops the walk.

**Settings.** Invalid entries fail at startup. Compose sets the API's value to the
`edge` subnet, which holds only `web`, `api` and the gateway, where a host TLS
proxy arrives.

**Limit.** If `web` were published publicly *without* a TLS proxy, the gateway is
trusted, so a client could choose its widget rate-limit address. The guide says to
publish only on loopback behind the proxy.

### 4. Test fixes

- **Compose contract tests** now cover `web`:
  - it is on the edge network only, and only `api` and `web` are on edge;
  - it is read-only, runs as UID 101, has no capabilities and no secrets;
  - its pull policy is right for each mode;
  - api trusts exactly the edge subnet;
  - production requires the web release image.
- **The full runtime test:**
  - also checks the web headers and signs in through the proxy;
  - uses a random edge subnet, so it can run beside a local stack.
- **Its worker-crash step** picked `children[0]` of init. A health-check process
  can be that child, so the test killed itself (exit 137). It now finds the worker
  by its command line.

## Not changed — needs your decision

**"No legacy runtime dependency after cutover."** The API still starts the
embedded legacy Qdrant index, and MongoDB, Qdrant and the legacy routes remain in
the code. The plan makes cutover and legacy removal a **separate user approval**
(MR-10 and section 20), so MR-33 does not remove them.

What is true today:
- No MongoDB or Qdrant *server* runs in the runtime Compose.
- Legacy unauthenticated routes are forced off (`MIGRATION_LEGACY_ROUTES=false`).
- Every SaaS path uses PostgreSQL and pgvector.

When you approve cutover, the follow-up removes:
- the embedded index start-up and the `legacy_indexes` volume;
- the Mongo and Qdrant settings and dependencies;
- the single-API-replica limit.

## Verification (this run)

- **New unit tests:** `test_client_address` (6) all pass.
- **Compose contracts:** `RuntimeConfigurationTests` (3) all pass.
- **Full Compose runtime smoke, with the new `web` service:** passed in 147 s. It
  ran with the same-path mounts CI uses: web headers, sign-in through the proxy,
  upload, READY, grounded answer, Flower, worker kill and restart, stack
  down/up, retry, delete, and a not-found reply after delete.
- **Live local stack** (`compose up --build`): every service is healthy, with web at
  `127.0.0.1:8090`. The dashboard loads with no CSP violations in the console, and
  the cookie checks above passed.
- **Full backend suite with every integration flag, run together for the first
  time: 375 ran, 28 failed or errored.** None of them involve code changed in
  MR-33. They fall into two groups:
  - **This machine's harness, not the code (16).**
    - `test_baseline` (10) and `test_postgres_integration` (2) **pass** when run
      CI-style.
    - `test_cutover_staging` (1) can't find a `docker` binary inside the harness.
    - `test_ingestion` (4) can't reach the disposable Redis through the harness's
      port forwarding.
    - The cURL test (1) fails because the image has no curl.
  - **Stale tests that would also make CI red (10).**
    - `test_assistants` migration guard (1) and `test_migrations` (7): they
      hard-code migration head `0015` and grant lists from before the
      `0016`/`0017` tables (for example `widget_sessions`).
    - `test_vector_backfill` (2): the MR-09 legacy re-embed counts are wrong
      (`(2,1,0)` instead of `(4,2,2)`). The cause is not investigated yet.
  - These still need fixing before CI can be green. They were not fixed here,
    because new uncommitted work (migration `0018`, assistant read tools) started
    in the same checkout during this run and changes the same migration head and
    grants.
- **Frontend:** unchanged since MR-32 (46 Vitest and 47 Playwright tests pass,
  build OK).

## Not verified here

- **The workflow has not run on GitHub yet.** Nothing was pushed. Its steps
  mirror the commands run locally, but the first run may need small fixes, for
  example runner Docker versions or Playwright system packages.
- **Actions are pinned by major tag** (`@v4`, `@v5`, Trivy `0.28.0`), not by
  commit SHA. Pin by SHA if your policy needs it.
- **Trivy was not run locally.** The base `nginx:alpine` digest is from April 2025
  (the image already on this machine), so refresh it if the scan flags it. Lint
  is byte-compilation only; no style linter was added, since none was configured.
- **The `curl` contract test** still fails inside the API image, which has no curl.
  On a CI runner it runs on the host, which has curl.
