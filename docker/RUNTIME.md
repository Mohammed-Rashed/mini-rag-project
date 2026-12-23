# Local and production runtime

The runtime uses the existing API/domain services and PostgreSQL outbox. API,
dispatcher, Celery worker and Flower are separate nonroot services built from
the same image. PostgreSQL/pgvector, durable control Redis and disposable cache
Redis run on the Compose network. Existing `docker-compose.yml` infrastructure
commands remain available separately.

## Local startup (WSL/Linux)

Run from the repository root with your Python environment active:

```bash
python docker/configure_runtime.py --app-env src/.env
```

This creates private `docker/.runtime/` files. Provider settings are copied from
the existing application environment using an allowlist; host database/Redis URLs
and passwords are not copied. Missing infrastructure passwords and the Flower
operator login are generated. Rerunning preserves existing files and credentials.
The directory is ignored by Git and protected with mode 0700 on Linux. Local
Compose file secrets retain host file permissions, so individual mounted files
are readable by container UID 10001, inside that private host directory.
On Windows-backed WSL mounts, enforce equivalent Windows ACLs or choose a private
directory on the native WSL filesystem using `--directory`; use that directory's
`compose.env` path in the commands below.

Review these files before startup:

- `app.env`: provider credentials, reachable endpoint and model names. Host
  loopback OpenAI-compatible endpoints are translated to `host.docker.internal`
  for the local override. The host model server must accept connections from
  Docker; a server bound only to an isolated WSL loopback may need a reachable
  host address. Production needs its own provider endpoint.
- `queue.env`: verified embedding configuration UUID and ingestion/queue settings.
  The current schema requires a verified 1024-dimensional cosine model. An unset
  model size means the model's native dimensions, such as the Qwen baseline.
- `compose.env`: project name, image and published ports. Runtime files are
  referenced with their absolute host path; regenerate/review paths on a new host.
- `secrets/flower_basic_auth`: the private `operator:password` login for Flower.

Stop host processes occupying API port 5000, Flower port 5555 or web port 8090,
or choose other ports in `compose.env`. Build the dashboard bundle first, because
the `web` image only copies `frontend/dist` (MR-33):

```bash
(cd frontend && npm ci && npm run build)
```

Then start the runtime. Only `api` owns the local Python build definition.
Dispatcher, worker, Flower and the migration job use the same resulting image,
avoiding concurrent image exports. `web` builds from `frontend/Dockerfile`.

```bash
docker compose --env-file docker/.runtime/compose.env -f docker/compose.runtime.yml -f docker/compose.local.yml up -d --build --wait --wait-timeout 180
```

Open the dashboard at `http://127.0.0.1:8090` (the widget loader is at
`/widget/v1/widget.js` and its iframe at `/embed.html`). The API is at
`http://127.0.0.1:5000/docs` and Flower at `http://127.0.0.1:5555`. Local-only database ports default to PostgreSQL 55433,
control Redis 56381 and cache Redis 56382. Their defaults avoid the earlier
infrastructure-only stack's database ports. Use Compose service names and
container ports for all container-to-container connections.

The new `mini-rag-local` project has a fresh database and separate named volumes.
Its one-shot migration service applies Alembic through the current head and
provisions the configured immutable embedding config. It never calls a model.
The API, dispatcher and worker wait for successful migration completion and
healthy dependencies. A configuration conflicting with restored embedding
metadata fails startup instead of changing the stored configuration.

Existing accounts, KBs and host uploads are not imported by this command. Moving
an existing installation requires a reviewed database restore and matching source
files in the documents volume, with UID/GID 10001 ownership and the verified
embedding UUID. Do not point a new installation at an old data volume casually.

## The first account, and the companies after it (EXT-03.H)

Nobody can register or create a company over the API unless `app.env` says so. A new
server needs that once, while only you can reach it:

1. Add `REGISTRATION_OPEN=true` to `app.env` and start the runtime.
2. On the API page (`http://127.0.0.1:5000/docs`) send `POST /api/v1/auth/register` and
   `POST /api/v1/auth/login`, put the access token in **Authorize**, and send
   `POST /api/v1/organizations` with your company's name and its name in links (`slug`).
3. Give your company its usage limits with
   [`scripts.configure_usage_policy`](../docs/MR-23-usage-quotas-idempotency.md).
4. In `app.env`, remove `REGISTRATION_OPEN=true`, add `PLATFORM_COMPANY=<that name in links>`
   and start the runtime again, with `--force-recreate api web` at the end of the command.
   Compose does not notice a change inside `app.env`, so without it the old settings stay.

An installation that already has its company only needs the `PLATFORM_COMPANY` line. The owner
of that company then adds the others on the dashboard's **Companies** page: a name, the owner's
email, and a link to send. Each one starts with a copy of your company's usage limits; the
command of step 3 changes them for one company, by the `id` that
`GET /api/v1/organizations/{org_id}/companies` lists. When you change the model or its prices,
run it for **every** company, because an assistant does not answer while its company's copy
names another model. Then press **New link** for those who have not joined yet: an open link
carries the older copy. See [the report](../docs/EXT-03H-company-invite.md).

## Production on one Docker host

Generate a separate configuration on the production host:

```bash
python docker/configure_runtime.py --directory docker/.runtime-production --project mini-rag-production
```

Set production provider credentials and endpoint in its `app.env`, then pin the
verified embedding config in `queue.env`. In `compose.env`, add `MINI_RAG_RELEASE_IMAGE`
to your published, reviewed release image, preferably an immutable digest. Build
that image using `src/Dockerfile` in your release process; it excludes `.env`,
uploaded files and local index data from the build context. The production
override requires an image value and pulls that release for every app service.
The separate release variable prevents the local image default from being used
accidentally in production.

Before deploying an existing database, take a verified PostgreSQL backup and a
matching source-volume backup. Review the release's forward migrations. The
`migrate` container is the only app container receiving the administrator password;
it runs once for this deployment before dependent application processes start.

```bash
docker compose --env-file docker/.runtime-production/compose.env -f docker/compose.runtime.yml -f docker/compose.production.yml pull
docker compose --env-file docker/.runtime-production/compose.env -f docker/compose.runtime.yml -f docker/compose.production.yml up -d --no-build --wait --wait-timeout 180
```

API, web and Flower publish only on host loopback. Point your host's TLS reverse
proxy at **web** (`WEB_PORT`, default 8090). It serves the dashboard and widget
with their security headers and proxies `/api/` to the API on the same origin.
The proxy must pass the original `Host` header and append `X-Forwarded-For`.
Add `MINI_RAG_WEB_RELEASE_IMAGE` (built from `frontend/Dockerfile` after
`npm run build`) to `compose.env`; the production override requires it. Set
`WIDGET_EMBED_ORIGINS` in `app.env` to the dashboard's public origin. Access Flower through a trusted tunnel or protected TLS endpoint;
it is an operator view across organizations. PostgreSQL and Redis have no host
ports in production. Enable Docker startup on the host so restart policies also
take effect after a reboot.

These files target a single Docker host. The named source volume is shared by API
and worker at `/app/assets/files`; PostgreSQL, control Redis and Flower state have
separate persistent volumes. Cache Redis is intentionally disposable. Back up
PostgreSQL and source objects together; Redis is not the lifecycle ledger. Never
use `down --volumes` against an installation whose data must be retained.

The transitional API startup still initializes its existing embedded legacy index
on a private API volume. Keep one API replica until that initialization is
retired/scoped in the application roadmap. Multi-host workers need shared object
storage such as the existing S3 adapter rather than a host-local named volume;
this stack deliberately selects local shared-volume storage.

### Web host and visitor addresses (MR-33)

`web` and `api` share a private `edge` network (`EDGE_SUBNET`, default
`172.29.153.0/24`; change it in `compose.env` if it overlaps a local network).
Compose sets the API's `WIDGET_TRUSTED_PROXIES` to that subnet. The widget's per-IP
limits then use the nearest untrusted address in `X-Forwarded-For`, not the proxy's
address. Keep other services off `edge`. Only publish `web` on loopback behind your
TLS proxy: a client reaching it through the subnet's gateway would be trusted.
Outside Compose, `WIDGET_TRUSTED_PROXIES` is empty by default. Every visitor is then
seen at the proxy address; set it to your proxy's IP/CIDR as a JSON list.

## Operations

### PostgreSQL UI (optional pgAdmin)

Rerun the configuration helper to provision a separate pgAdmin login and an app-role
connection password file. Existing passwords, provider settings and volumes are preserved:

```bash
python docker/configure_runtime.py
```

Add the optional operator overlay to the same runtime project:

```bash
docker compose --env-file docker/.runtime/compose.env -f docker/compose.runtime.yml -f docker/compose.local.yml -f docker/compose.pgadmin.yml --profile tools up -d --no-deps --wait pgadmin
```

Open `http://127.0.0.1:5050`. The login is `admin@example.com` by default; its
password is in private `secrets/pgadmin_password`. Override `PGADMIN_PORT` and
`PGADMIN_DEFAULT_EMAIL` in `compose.env` if needed. Expand `mini-RAG` then
`mini-RAG runtime PostgreSQL` then `Databases / mini_rag / Schemas / public / Tables`.
Use View/Edit Data to inspect documents, versions, ingestion jobs and organizations.
The server is preconfigured for the current runtime database with the existing
restricted `mini_rag` application role. This is not a read-only database role;
SQL actions retain that role's permissions. No PostgreSQL administrator password
is mounted in pgAdmin. The tool has its own persistent settings volume and does
not create, replace or migrate the application's database.

Keep this operator UI on loopback. For production use the production environment
and override pair instead of local, plus a trusted tunnel. Use the same overlay
for pgAdmin operations so Compose includes its service/volume definitions. If the
database app password is rotated, refresh the private pgpass file and recreate
pgAdmin; the initial pgAdmin login password applies only when its settings volume
is initialized.

Use the matching environment/override pair for every command. Local examples:

```bash
docker compose --env-file docker/.runtime/compose.env -f docker/compose.runtime.yml -f docker/compose.local.yml ps
docker compose --env-file docker/.runtime/compose.env -f docker/compose.runtime.yml -f docker/compose.local.yml logs -f --tail 100 api dispatcher worker flower
docker compose --env-file docker/.runtime/compose.env -f docker/compose.runtime.yml -f docker/compose.local.yml restart worker
docker compose --env-file docker/.runtime/compose.env -f docker/compose.runtime.yml -f docker/compose.local.yml down
```

Long-running services use `restart: unless-stopped`; the migration job uses
`restart: no`. Logs rotate at 10 MB with three files per service. App filesystems
are read-only except named data volumes and bounded `/tmp`; app processes run as
UID/GID 10001 with dropped capabilities. Worker shutdown has 330 seconds to finish
its bounded tasks. On a crash, SQL leases/outbox recovery fence and redeliver work.

Health checks cover API SQL readiness, dispatcher SQL/Redis reachability, Celery
worker ping and authenticated Flower HTTP access. Health status alone does not
trigger Docker's restart policy; that policy restarts exited processes. Add
production alerting for unhealthy or stalled services. Flower shows deliveries
observed while running; the document API/PostgreSQL remain the durable status.

Secret changes are deployment changes. Editing a password file does not rotate
an existing PostgreSQL role automatically. Coordinate role password changes and
service recreation. Keep source and database backups outside the Docker host.

## Verification

The smoke test uses a unique disposable Compose project, real PostgreSQL/Redis,
and an internal deterministic OpenAI-compatible embedding fixture. It exercises
registration, upload, SQL publication, Flower, automatic worker crash recovery,
volume persistence across stack recreation, reprocessing and deletion. It does
not call your configured provider or deploy the production override externally.

From the repository root build the test image, then run from `src/`:

```bash
docker build -t mini-rag:compose-review src
```

```bash
RUNTIME_INTEGRATION=1 RUNTIME_TEST_IMAGE=mini-rag:compose-review python -m unittest discover -s ../eval -p 'test_compose_runtime.py' -v
```

The test removes only its uniquely named disposable project and volumes.
