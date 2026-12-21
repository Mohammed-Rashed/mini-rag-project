# MR-30 — Hosted embed and JS loader

Plan row: *Hosted embed/JS loader | MR-29, MR-27 | third-party page works with
public widget ID, safe postMessage.*

This MR adds three things:
- a script tag a customer pastes into their site;
- the chat window it opens;
- the dashboard screen that configures both.

It uses the MR-29 guest-session API unchanged. **There are no backend changes.**

## What a customer does

1. **Integration → Website widget**: pick a published assistant, enable it, and add
   the exact site origins (e.g. `https://shop.example.com`).
2. Optionally set the name, welcome message, color, side and source display.
3. Save, then copy the install code:

   ```html
   <script src="https://<dashboard-host>/widget/v1/widget.js"
           data-widget-id="w_…" data-color="#0e7490" data-position="right"
           data-lang="ar" defer></script>
   ```

4. Use **Try it locally** for a ready `index.html` to test with
   `python -m http.server 8080` and `http://localhost:8080`.
5. **End all visitor chats** revokes every live guest session for that widget.

## Pieces

| File | Role |
|---|---|
| `frontend/public/widget/v1/widget.js` | Loader. Plain JS with no dependencies. It reads the embed host from its own `src` and draws the launcher in a shadow root, so host CSS can't hide it. The iframe is created only on first open. It also handles Escape and focus return, and switches to full screen on phones up to 480px. A second copy of the script does nothing, and an invalid ID does nothing. Exposes `SanadWidget.open/close/destroy`. |
| `frontend/embed.html` + `src/embed/*` | Chat window inside the iframe, built as a second Vite entry. Answers are rendered as text only. It switches to RTL for Arabic and keeps the same message ID on retry. When a session ends it offers a new conversation. Its own CSP is `default-src 'self'` with no remote content. |
| `src/embed/widget-client.ts` | Guest API client. The token is kept in memory only, and requests use `credentials: 'omit'` and `no-store`. It renews the token 60 s before expiry; concurrent callers share one renewal. On a 401 it renews once and retries with the same `client_message_id`. Every response is validated. |
| `src/embed/handshake.ts` | Accepts `SANAD_INIT` only with exactly the right shape, and only from `window.parent`. |
| `src/WidgetPanel.tsx`, `widget-admin-api.ts`, `CodeBlock.tsx` | Dashboard settings for OWNER and ADMIN. Saves use the optimistic revision, so a conflict returns 409 and the UI offers a reload. A 422 shows a hint. Also generates the install code and the local test page, and handles revoke-all with a confirmation. English and Arabic copy is included. |

## Message protocol (version 1)

| Direction | Message | Target origin |
|---|---|---|
| iframe → parent | `{type:'SANAD_READY', v:1}` | `*`. It carries no data, because the iframe doesn't know the parent origin yet. |
| parent → iframe | `{type:'SANAD_INIT', v:1}` | The exact embed origin, sent only to `frame.contentWindow`. |
| iframe → parent | `{type:'SANAD_THEME', v:1, primary_color, position}` | The verified parent origin |
| iframe → parent | `{type:'SANAD_CLOSE', v:1}` | The verified parent origin |

Rules:
- The iframe uses `event.origin` of `SANAD_INIT` as `parent_origin`. That value is
  set by the browser, so the host page cannot fake it.
- The iframe accepts INIT once.
- The loader ignores any message unless its source is its own iframe and its origin
  is the embed origin. It answers READY once.
- Token, conversation and answers never leave the iframe. The test checks every
  message the host page receives.

## Security notes

- **Origin allowlist.** The server (MR-29) checks `parent_origin` against the
  widget's exact origins.
  - A site that is not listed gets 403, and the iframe shows "Chat is not available
    on this website."
  - Opening `/embed.html` directly never starts a session, because nothing sends
    INIT.
- **Framing.** `frame-ancestors` can't be set per widget on static hosting, so
  `/embed.html` must be framable. The allowlist above is the control. The dashboard
  itself stays `frame-ancestors 'none'`. Header guidance is in `frontend/README.md`
  under "Build and hosting contract".
- **What the host page can see.** The host page can read the shadow root and the
  iframe element. That is fine, because nothing secret lives in the host page.
- **What a malicious allowed page could do.** It could open sessions in its own
  name. Per-IP and per-widget limits, the turn cap and usage quotas (MR-29/MR-23)
  bound that.
- **Iframe settings.** The iframe uses `sandbox="allow-scripts allow-same-origin
  allow-forms"` and `referrerpolicy="no-referrer"`. Same-origin is needed so the
  iframe can call its own `/api`.
- **Production setting.** Set `WIDGET_EMBED_ORIGINS` on the API to the dashboard's
  public origin. Then only the hosted iframe can create sessions.

## Security follow-ups (planned: EXT-09)

Visitors do not sign in; that is by design. The origin allowlist holds in browsers,
but a scripted client (curl, a bot) can claim any allowed origin and open sessions.
Today only per-IP and per-widget rate limits, the 30-turn cap and org quotas bound
that, so abuse can spend LLM budget up to those limits. Three follow-ups are planned
in `docs/IMPLEMENTATION_PLAN.md` as **EXT-09**:

1. **Per-widget daily budget.** A cap on messages and/or cost per widget per day,
   set from the widget settings screen. It gives the worst case a known ceiling.
   This must be done before any public customer launch.
2. **Invisible bot check.** For example Cloudflare Turnstile, verified on the server
   before a session opens. Optional per widget.
3. **Signed visitors.** The customer's backend signs a short-lived token for its
   logged-in user, and the widget won't open without it. This also tells us who the
   visitor is (EXT-02).

## Verification (this run)

- **Type check and build:** `tsc --noEmit` is clean. `npm run build` emits
  `index.html`, `embed.html` and `widget/v1/widget.js`; the embed bundle is about
  10 kB JS and 4 kB CSS.
- **Unit tests (`npm test`): 42 passed, 9 of them new.** They cover:
  - the client: request shape, no credentials, malformed responses rejected, renew
    and retry with the same ID, ended session, error mapping, timed renewal, local
    validation;
  - the handshake: wrong source, `null` origin, extra fields;
  - the admin API: 404 means not configured, the PATCH body, revoke, ID checks;
  - install-code escaping and origin parsing.
- **Browser tests (`npm run test:e2e`): 43 passed, 7 of them new in
  `tests/widget.spec.ts`.**
  - **Setup.** A fixture shop at `http://localhost:5177` (a different origin)
    embeds the loader and iframe from `http://127.0.0.1:5177`. Only the API is
    mocked.
  - **Main flow:**
    - no requests before the widget opens;
    - the launcher is visible despite hostile `display:none !important` host CSS;
    - the handshake sends `parent_origin` = the shop origin;
    - the theme color is applied;
    - Arabic RTL chat with a page citation;
    - the host page receives no token or answer text;
    - close and reopen keep the same session;
    - Escape closes.
  - **Edge cases:**
    - an HTML answer is shown as text, and no script runs;
    - a site that is not allowed sees "not available";
    - a 429 keeps the question, and the retry uses the same message ID;
    - duplicate or invalid installs add one launcher only;
    - opening the embed page directly makes no API call;
    - a 390×844 phone gets a full-screen iframe.
  - **Dashboard:** create with an http origin (422 hint), fix and create, install
    code shown, revoke-all with the count, then disable with revision 1.
- **Live check against the real stack**, with one real LLM call:
  - **Setup.** A widget was created in the local database for the published
    assistant, allowing `http://localhost:8080`. A plain page was served from that
    port with the install code pointing at the Vite dev server on `127.0.0.1:5173`.
  - **Result.** The launcher appeared and the chat opened.
    `POST /widget/session` → 201 and `POST /widget/chat` → 200. The session row is
    bound to `http://localhost:8080`. The conversation is stored as channel `widget`
    with actor `VISITOR` and 2 messages.
  - **The answer was the assistant's "not found" fallback.** This comes from
    retrieval or the model over the current knowledge base, not from the widget. The
    dashboard Playground behaves the same way.

**Not done / notes**
- Chrome blocks a public site (https) from loading scripts from a loopback address.
  So locally, the test page must also be on localhost. With a real https host this
  does not apply.
- The loader has no versioned integrity hash (SRI). The customer loads a moving
  `v1` script by design. Use pinned filenames if a customer needs SRI.
- No streaming of answers, no persistence across page reloads (the token lives
  only in memory, by design), and no file upload in the widget.
- Production hosting and container work for the static files is MR-33.
