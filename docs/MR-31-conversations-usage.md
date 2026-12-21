# MR-31 — Conversation history and usage UI

Plan row: *Conversation and usage UI | MR-27, MR-23 | scoped history/metrics.*
Section 10 lists the screens:
- **Conversations:** "filters by assistant/time/channel, detail; no cross-tenant
  data; role checks".
- **Usage:** "requests, tokens, cost estimates, quota and alerts; show
  actual/estimated distinction".

## What owners and admins get

**Conversations.** Every conversation in the organization, from all three channels:
the dashboard Playground, the API and the website widget.
- **Filters:** assistant, channel and period (24 h / 7 d / 30 d / all; default 30 d).
- **Each row shows:**
  - the first question;
  - who asked: you, a teammate's email, `Customer · <external_user_id>`, or
    "Website visitor";
  - where it came from: API key name or widget site;
  - message count and failed replies.
- **Detail:** the full transcript, 50 messages at a time with "Load more". Each
  answer shows source chips (file name and page) and failed replies are labelled.
- **Phones:** the list and the transcript stack, with a "Back to list" link.

**Usage.**
- **Current limit period:** three meters (requests, tokens, estimated cost) against
  the operator's limits.
  - Each meter has a status icon and label: Within limit, Near limit (≥ 80%) or
    Limit reached (100%).
  - A labelled alert appears above the meters when any of them is near or over.
- **Requests per day** over 7, 30 or 90 days. Hovering a bar shows that day's
  count and cost, and a "Daily details" table has every number.
- **By source:** API chat, Playground, website widget, knowledge-base answers and
  document processing.
- **Notes on the page** keep three numbers apart:
  - *reported* tokens, as the provider counts them;
  - *counted* tokens, which add the reserved maximum for calls the provider never
    reported;
  - *estimated* cost, from the reviewed price list. It is not a bill.
- **When usage isn't set up:** if the operator hasn't configured limits, or usage
  is switched off, the page says so.

Both screens are in the sidebar and are disabled for EDITOR and VIEWER.

## Backend

| Piece | What it does |
|---|---|
| `migrations/versions/0017_history_reader.py` | Adds a **SELECT-only** RLS policy `history_reader` on `conversations` and an activity index `(org_id, updated_at, id)`. The policy needs both of these: the org GUC, and a second transaction-local GUC `mini_rag.history_reader = 'on'`. Messages need no change, because their existing policy already follows the parent conversation's visibility. |
| `services/history_service.py` | Read path. It checks the caller is OWNER or ADMIN, then switches the transaction to `READ ONLY`, binds `mini_rag_tenant` and sets the reader GUC. The list query joins the assistant name and status, the first question (160 characters), the failed-reply count, the API key name and the widget's parent origin. Sources come back as `{file_name, page}` only; stored excerpts never leave this API. |
| `routes/history.py` | `GET /api/v1/organizations/{org}/history/conversations`, with `page`, `page_size`, `assistant_id`, `channel` (`dashboard`, `api` or `widget`), `since` and `until`. Also `GET .../history/conversations/{id}?after=&page_size=`. Responses are `no-store`. If `since` is after `until`, or the channel is unknown, the response is 422. |
| `routes/usage.py` → `GET .../usage/summary?days=1..90` | OWNER/ADMIN. Returns the policy, the current period, one row per UTC day and a per-source split. **Current period:** bucket totals, which include reservations, plus the number of pending operations. **Each day:** operations, failed operations, reported tokens, counted tokens, estimated cost, and calls with no reported usage. **Sources:** route names are normalized to `api-chat`, `playground-chat`, `widget-chat`, `kb-answer` and `ingestion-batch`. |

The existing endpoints are unchanged. `GET /conversations` still shows each user
only their own dashboard chats, and `GET /usage` still returns the raw ledger.

## Security notes

- **The org-wide view is enforced by the database, not just the code.**
  - Without the reader flag, the tenant role sees only its own actor's
    conversations, as before.
  - With the flag, it sees its own organization only, and the policy is read-only.
  - Updates still need the original actor-scoped policy, so the flag never widens
    writes. The history transaction is also `READ ONLY`, so any write in it fails.
  - Tests cover all four of these.
- **The flag is a GUC, the same kind of control as `mini_rag.org_id`.** The
  application is the database's only client. Only `bind_reader` sets the flag, and
  only after the role check.
- **Who sees what.** Visitor and customer messages are personal data, so only
  OWNER and ADMIN see history. Source excerpts stay in the Playground, as the plan's
  UI contract requires.
- **Untrusted text is shown as text.** Questions, answers, `external_user_id` and
  origins are rendered as React text with `dir="auto"`; a test checks that an
  `<img onerror>` preview stays text.

## Verification (this run)

- **Backend, in the `mini-rag:local` image, disposable PostgreSQL and Redis:**
  - **`test_history`: 6 tests, all passed.**
    - schema: excerpts are dropped and sources de-duplicated; bad filters are
      rejected before any query;
    - integration, all channels: one widget, one API and one Playground chat, then:
      - all three listed, with origin, key name, actor and preview;
      - every filter, including `until` and the 422 cases;
      - a detail with sources but no excerpts, and paging;
    - integration, access: EDITOR gets 403, an unknown ID gets 404, and another of
      the user's orgs sees 0 conversations and gets 404;
    - integration, database policy checked directly in SQL:
      - 0 rows without the flag, 3 with it, 6 messages;
      - another org sees 0;
      - an update with the flag changes 0 rows;
    - integration, usage summary:
      - estimate flag, policy and current period;
      - 7 days, with today's numbers matching;
      - counted tokens ≥ reported tokens;
      - sources `widget-chat`, `api-chat` and `playground-chat`;
      - per-source totals equal per-day totals;
      - `days` 0 and 91 are rejected, and VIEWER gets 403;
    - migration: `0016 → 0017` round trip, `alembic check` clean, and the policy is
      SELECT-only.
  - **Regression:** the suites for widget, conversations, usage, playground and chat
    ran again: 72 tests, 70 passed.
    - The widget migration guard hard-coded `0016`. A refused downgrade rolls back
      as a whole, so it now expects the migration head; it passes after the fix.
    - The cURL contract test fails only because the image has no `curl` (exit 127),
      as in MR-29.
- **Frontend:**
  - `tsc` is clean and the build passes.
  - **Unit tests: 46 passed, 4 of them new.** They cover filter encoding, row and
    transcript validation (excerpts in sources are refused, as are out-of-order
    messages), usage shape checks, members, and money, share and time-window
    helpers. Costs under $0.0001 show as "<$0.0001", never "$0.00".
  - **Browser tests: 47 passed, 4 of them new in `tests/insights.spec.ts`:**
    - channel and period filters, with request checks;
    - actor labels from members;
    - HTML in a preview stays text;
    - transcript with sources, "Load more" and a failed reply;
    - usage meters with ARIA values, near and over alerts with labels, 7 bars, the
      daily table, the source table and the token note;
    - editors see both items disabled and make no requests;
    - Arabic RTL phone layout, list → transcript → back.
  - **Bug found and fixed:** under React development mode, "Load more" got stuck on
    "Loading…". The abort controller was created once and aborted by the
    double-mounted effect. It is now created inside the effect.

## Not done / follow-ups

- **No deletion or retention control for conversations.** The plan lists
  configurable retention and delete as a privacy risk. This needs a
  delete/retention policy that also covers widget sessions and usage records, so it
  is a separate MR.
- **No CSV export or text search** in history.
- **The usage page reads summaries on demand.** For large organizations, the daily
  groupings may need a materialized rollup (MR-33 performance work).
- **Usage alerts show on the page only.** There is no email or webhook alert yet.
- **No dark mode.** The dashboard has none yet; the chart uses the dashboard's
  light tokens.
