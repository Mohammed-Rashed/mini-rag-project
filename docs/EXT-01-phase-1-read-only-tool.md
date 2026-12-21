# EXT-01 phase 1 — one approved REST read tool

Branch: `feature/ext-01-read-only-api-tool`. Implemented for review; later phases
and MR-34 have not started. No live migration or deployment was performed.

## Scope and contract

This first slice adds a single **explicitly invoked** `service_info` capability to
the existing ChatService. It performs one GET against an approved fixed HTTPS
endpoint and accepts only public service information:

```json
{
  "service_name": "Parcel support",
  "status": "operational",
  "message": "Support is available"
}
```

`status` is `operational`, `degraded` or `maintenance`. Name/message are bounded
to 100/500 characters; extra fields and duplicate JSON keys are rejected. The
request body is exactly `{}`. It cannot contain customer IDs, URLs, query parameters,
headers, credentials, history or workflow instructions. This is deliberately not
an order/payment/shipment lookup; private data needs EXT-02 ownership verification.

The endpoint is not supplied by the model or customer chat prompt. A company owner/
admin approves one connector per assistant, within an operator-owned exact-host
allowlist. An editor can invoke it but cannot change its destination/credential
reference. Viewers, integration keys and widget visitors cannot invoke this phase.
Draft/published assistants can be tested without automatic publication.

**Normal RAG/chat and answer caching are unchanged.** The tool runs through
`ChatService.run_read_tool` and the existing usage ledger, not through a parallel
agent engine. It returns validated JSON directly and does not create a chat turn,
blend API data into RAG citations, run an LLM, or infer tools from message text.
There is no tools UI in this slice; use the scoped API/Postman. Native model tool
selection, tool messages/results in provider adapters, combined RAG/tool answers,
multi-step workflows, arbitrary tool schemas, writes, MCP and database access are
later separately reviewable work. No pretend provider-tool support was added to
the existing text-only LangChain adapter.

No real customer endpoint was provided for this task. Tests use synthetic data,
fake network streams and disposable SQL/Redis. Real API contract interoperability
remains pending selection of an approved endpoint matching this narrow schema.

## Operator setup (after review)

Migration **0018** adds `assistant_read_tools`, a tenant-scoped, revisioned approval
record with a composite org/assistant FK. It grants only scoped SELECT/INSERT/UPDATE;
downgrade refuses to discard populated approvals. Apply migrations using the
existing dedicated migration role/process; API credentials do not run migrations.
The migration was applied only in disposable tests during this change.

Defaults in both environment templates keep execution disabled:

```dotenv
READ_TOOL_ENABLED=false
READ_TOOL_ALLOWED_HOSTS=[]
READ_TOOL_COST_MICRO=0
```

For a reviewed real deployment, set the flag true and supply lowercase, exact DNS
hostnames as a JSON list. No wildcard, private-network or insecure development
exception exists. `READ_TOOL_COST_MICRO` is the operator-reviewed conservative
**per-attempt estimated upper cost in micro-USD**, 0–1,000,000. Zero is appropriate
only if the endpoint has no per-call fee. It is not a customer-editable price or
payment/invoice integration. Existing `USAGE_ENFORCEMENT_ENABLED`, stable usage
HMAC key, healthy noeviction control Redis and an enabled org policy are required.

Keep application env changes in the existing operator-managed `src/.env` or
Compose private `docker/.runtime/app.env` as appropriate. Existing runtime files
are preserved by configure_runtime; they were not edited/regenerated here. No
Dockerfile/Compose topology change was necessary for anonymous public endpoints.

Optional bearer credentials use a separate private file:

```dotenv
READ_TOOL_CREDENTIALS_FILE=/run/secrets/read_tool_credentials
```

The file maps **org UUID + alias** to an exact approved HTTPS origin, an explicit
credential version, and a token. Example structure only:

```json
{
  "ORG_UUID:support": {
    "origin": "https://api.example.com",
    "version": "v1",
    "token": "REPLACE_IN_PRIVATE_SECRET_FILE"
  }
}
```

Never commit this real file or put tokens in Postman configuration/payloads,
URLs, prompts or logs. Limit host access; mount read-only into the API container
with access for its existing nonroot UID. This optional mount is an operator
deployment choice, not automatically added here. The file is bounded to 64 KiB;
aliases cannot select another path, org or origin. The database stores only the
alias. Rotate the token **and increment its version**; deleting the entry revokes
it. Credential availability/version is rechecked before revealing a result/replay.
There is no new custom encryption or general-purpose secret-management service.

## API / Postman

Import [the phase-1 collection](examples/ext01-service-info.postman_collection.json).
Set `baseUrl`, a dashboard `accessToken`, `orgId`, `assistantId`, and the real
approved `toolUrl`. The included `.test` URL is a placeholder, not a live service.
`toolEnabled` defaults false so importing/configuring does not enable network work.

- `PUT /api/v1/organizations/{org}/assistants/{assistant}/tools/service-info`:
  owner/admin approval, expected revision 0 to create, current revision to update.
- `GET` on that path: owner/admin configuration, never the bearer secret.
- `POST .../tools/service-info/run`: owner/admin/editor, empty JSON body and
  required `Idempotency-Key` (1–128 safe ASCII characters).

Configuration example after an operator has approved the hostname:

```json
{
  "expected_revision": 0,
  "enabled": true,
  "url": "https://api.example.com/service-info",
  "credential_ref": null,
  "timeout_seconds": 5,
  "max_response_bytes": 8192
}
```

Public result shape:

```json
{
  "request_id": "REQUEST_UUID",
  "assistant_id": "ASSISTANT_UUID",
  "tool": "service_info",
  "status": "completed",
  "result": {
    "service_name": "Parcel support",
    "status": "operational",
    "message": "Support is available"
  }
}
```

Use the same key for retrying/checking **one operation** after uncertain delivery.
Use a new key for a fresh status read; replay is not a freshness cache. The Postman
collection creates a key only when `toolRequestKey` is empty; clear it for a new
operation. No automatic HTTP retry is performed. Responses use no-store.

## Bounds, authorization and audit

- HTTPS/port 443 only, exact approved hostname and fixed ASCII path. No userinfo,
  IP literal, query, fragment, path traversal, dynamic parameters or custom headers.
- Resolve DNS inside the total timeout; reject the entire answer set if any
  address is private, loopback, link-local, reserved, multicast or an unsupported
  IPv6 transition/translation address. Pin one permitted IP for one connection;
  HTTP Host and TLS certificate/SNI identity remain the approved hostname.
- Use established httpcore/AnyIO networking with normal verified TLS, zero retries,
  no ambient proxy/cookie jar, no redirects and no connection reuse across calls.
  See [httpcore network backends](https://www.encode.io/httpcore/network-backends/)
  and [pool configuration](https://www.encode.io/httpcore/connection-pools/).
- One step, one upstream request, zero model calls. Total timeout is 1–10 seconds;
  raw body bound is 256–16,384 bytes. Require HTTP 200/application-json, identity
  encoding, bounded headers, strict UTF-8 and the fixed output schema. Compressed,
  oversized, invalid or unexpected responses fail closed.
- Infrastructure must also restrict API outbound traffic to reviewed destinations
  and deny internal/metadata ranges, including IPv6. Code checks do not replace
  deployment egress policy or review of the remote API's data/fees. Only enable
  after the provider confirms that this endpoint returns public, non-customer data.
- Input/output text is data, not a prompt or executable instruction. This phase
  never feeds remote text to a model, executes commands, or lets documents choose
  destination, credential or permissions.
- Reauthorize the session/membership/assistant and approval revision before the
  call and before storing/returning a successful result. Locks protect final session,
  membership, assistant/KB and approval settlement. Revocation/config changes
  suppress the result but retain the attempt's usage/audit record.
- Reuse MR-23's org request/rate/concurrency/budget admission. The existing generic
  reservation envelope is conservative: token/cost budget admission can refuse a
  request even though this tool's final model-token usage is zero. Unused reservation
  is settled through the same bucket, not another billing pipeline.
- Commit a `usage_events` STARTED record before upstream I/O: `kind=tool`, provider
  HTTPS, model identity `service_info:TOOL_UUID:rREVISION`, provider-call UUID,
  zero model tokens, estimated fixed attempt cost, final state and latency. Existing
  owner/admin usage reporting exposes the event without storing raw credentials,
  URL, headers or response in the event. The scoped replay record stores the bounded
  public result; existing replay expiry/reconciliation rules apply.
- Failed/uncertain/cancelled attempts retain the conservative fixed cost. A crash
  leaves a pending lease that reconciles to failure without reexecuting. Concurrent
  duplicate keys produce one winner; revision/credential-version/cost changes
  invalidate replay. This does not promise exactly-once remote side effects: only
  approved GETs are allowed, and the remote endpoint must itself be side-effect free.

## Verification and changed files

Focused checks run incrementally, using no paid provider or external HTTP calls:

**54 distinct tests passed:** eight HTTP/schema/credential checks, thirteen
tool SQL/Redis/migration checks, seventeen existing Playground/usage/assistant
regressions, and sixteen existing migration/privilege checks. The HTTP stack's
already installed `httpcore==1.0.9` is now an explicit direct requirement; no new
provider SDK or agent framework was introduced. Changed Python modules compile,
the router imports and the Postman JSON parses successfully.

**Environment check limitation:** `pip check` on the existing WSL Python
environment reports `wheel 0.48.0` requiring `packaging>=24.0`, while that environment
has `packaging 23.2`. This run did not install/upgrade packages, so this is a
pre-existing environment conflict, not a successful dependency-health check. It
was not repaired by changing shared tooling or the legacy LangChain packaging
constraints. The 54 focused tests above passed despite it; review/reconcile build
tooling in an isolated environment before treating that environment as clean.

```bash
# From src in the existing application environment:
PYTHONPATH=../eval python -m unittest test_read_tool_http -q
EXT01_INTEGRATION=1 PYTHONPATH=../eval python -m unittest test_assistant_read_tool -q
```

The HTTP tests exercise real HTTP parsing over fake byte streams, including the
pinned connection target and TLS-verification configuration. They do not claim a
live TLS handshake with a real provider. SQL/Redis checks use disposable containers
for admission, RLS, role changes, FK/metadata/upgrade/downgrade guards, cancellation,
usage settlement, replay/concurrency, failure and mid-flight revocation/config changes.

Regression checks cover existing Playground, model metering/quotas/reconciliation,
assistant schemas and migration tests. The CI integration job now enables
`EXT01_INTEGRATION`; GitHub execution, full-suite success and deployment are not
claimed. No frontend, native model-tool or real-provider interoperability test is
claimed. Existing stale hardcoded head expectations in two migration test files
now use the repository's existing `migration_head()` helper. Old grant snapshots
were also brought in line with the existing MR-29 widget SELECT grants and their
removal during downgrade; no production permission was broadened. The privilege
test additionally rejects unscoped application-role reads of the new approval table.

New: `src/helpers/tool_config.py`, `src/services/read_tool_http.py`,
`src/services/assistant_read_tool.py`, `src/routes/assistant_tools.py`, migration
`0018_assistant_read_tools.py`, `eval/test_read_tool_http.py`,
`eval/test_assistant_read_tool.py`, this report and the Postman collection.
Updated: settings/relational metadata, ChatService, UsageMeter, router registration,
environment templates, explicit HTTP dependency pin, CI integration flag,
migration test expectations and README.
The implementation plan/completed MRs and unrelated dirty files are preserved.
No commit/push, live migration, private environment edits or real endpoint call.

Suggested commit: `Add approved assistant service-info read tool with bounded execution`.
Stop after this phase for review.
