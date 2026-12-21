# MR-28 — API integration screen and Laravel demo

Implemented for review on `feature/mr-27-assistants-playground`'s working tree (no
new branch or commit was created). MR-29 has not started.

## Delivered scope

**Integration screen** (sidebar → *Integration*, owners/admins only; editors and
viewers see it disabled and the backend still returns 403):

- **API keys**: paginated list with name, `mr_live_<prefix>_••••`, Active/Revoked,
  created, last used and granted assistants.
- **Create API key**: a name plus explicit assistant grants (checkboxes, with
  Published/Draft badges). The scope is always `chat:write`.
- **One-time secret**: the secret is shown once in a highlighted card with a Copy
  button. It lives only in component memory and is gone after *I've stored it
  safely*, navigation or an org switch. It is never written to storage, URLs or
  snippets. The client checks that the secret matches the returned prefix.
- **Revoke**: inline confirmation; *Cancel* sends nothing. Revoked keys stay
  listed, without a Revoke button. Writes are never retried automatically.
- **Connect your server**: editable API base URL (http(s) only, no
  credentials/query), an assistant picker, and cURL / Laravel / Node.js tabs with
  copy buttons. Snippets read the key from server config (`SANAD_API_KEY`), send
  one `Idempotency-Key` per message, and explain `conversation_id` /
  `external_user_id` ownership.

Backend: no change. It reuses the MR-22 endpoints `POST/GET/DELETE
/api/v1/organizations/{org}/api-keys` and MR-23 `/api/v1/chat`.

**Laravel demo** (`docs/examples/laravel/`): `SanadClient` with bounded,
idempotent retries; `SanadException`; `SupportChatController`; routes; a Blade view;
config and `.env` entries; a README with a Docker recipe for a fresh Laravel app.
These files are generated from `frontend/src/snippets.ts`. A unit test fails if
the files and the in-app snippets differ (`UPDATE_EXAMPLES=1 npx vitest run
src/snippets.test.ts` regenerates them).

**Plain PHP client** (`docs/examples/sanad-chat.php`): the same contract with curl
only, runnable from a terminal.

The product name in snippets and env vars is **Sanad** (`SANAD_URL`,
`SANAD_API_KEY`, `SANAD_ASSISTANT_ID`). The key format is still the backend's
`mr_live_…`.

## Verification (this run)

- **33 frontend unit tests passed**, 7 of them new:
  - API-key client: secret never kept from list responses; malformed
    prefix/scope/assistant/date rejected; create body; secret/prefix mismatch
    rejected; invalid input sends no request; revoke is never refreshed or retried.
  - Snippets: URL validation, assistant/URL substitution, no secrets, injection
    rejected, and the drift check against `docs/examples/laravel`.
- **36 Chromium tests passed**, 6 of them new:
  - create with a draft grant, a one-time secret copied to the clipboard and then
    gone from the DOM, nothing in storage;
  - revoke cancel/confirm;
  - snippets follow the assistant and URL, every Laravel file is shown, unsafe
    URL rejected;
  - editor blocked;
  - org switch during issuance drops the late secret;
  - Arabic 390px layout without horizontal overflow.
- `npm run build` passed.
- PHP 8.4: `php -l` passes for `sanad-chat.php` and the Laravel controller,
  client and exception.
- `sanad-chat.php` was run against a local mock API. The first call got 503 with
  `Retry-After: 1`; the client retried with the **same** idempotency key and
  printed the Arabic answer, sources, tokens and conversation ID.
- `sanad-chat.php` was also run against the **live** API with a fake key and got a
  clean `401 invalid_credentials` (exit 1). Missing env vars give exit 2.
- Live API: listing keys without a session returns 401.

**Not run:**
- Issuing a real key in the browser with your account, and a successful live chat
  through the PHP or Laravel client.
- The Laravel files inside an actual Laravel app: Composer isn't installed here,
  and nothing was downloaded. Follow `docs/examples/laravel/README.md`.
- No backend tests: the backend is unchanged.

## Try it

1. Dashboard → **Integration** → *Create API key*, grant your published assistant,
   and copy the key.
2. Run the plain PHP client:

```bash
SANAD_URL=http://127.0.0.1:5000 SANAD_API_KEY=mr_live_... SANAD_ASSISTANT_ID=<uuid> \
  php docs/examples/sanad-chat.php "ما هي مواعيد العمل؟"
```

3. Optionally, run the Laravel demo with the README's Docker recipe.

## Files

New: `frontend/src/IntegrationWorkspace.tsx`, `integration-api.ts`,
`integration-api.test.ts`, `integration-copy.ts`, `snippets.ts`, `snippets.test.ts`,
`frontend/tests/integration.spec.ts`, `docs/examples/sanad-chat.php`,
`docs/examples/laravel/**`, this report.
Updated: `frontend/src/App.tsx` (Integration nav, view and fourth home step),
`style.css`, `frontend/README.md`, `src/README.md`.

Suggested commit: `Add API key management screen, integration snippets and Laravel demo`.
Stop here for review.
