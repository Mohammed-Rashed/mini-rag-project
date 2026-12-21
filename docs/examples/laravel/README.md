# Sanad Laravel demo

A minimal server-side support chat for a Laravel 11+ app, calling a published
Sanad assistant through `POST /api/v1/chat`. These files are generated from
`frontend/src/snippets.ts` (the same code the dashboard's **Integration** screen
shows); `npm test` fails if they drift apart.

| File | Goes to |
| --- | --- |
| `.env.example` | append to your `.env`, then set `SANAD_API_KEY` |
| `config/services.sanad.php` | paste the `'sanad'` entry into `config/services.php` |
| `app/Services/SanadClient.php`, `SanadException.php` | as is |
| `app/Http/Controllers/SupportChatController.php` | as is |
| `routes/web.sanad.php` | append to `routes/web.php` |
| `resources/views/support.blade.php` | as is |

## Before you start

1. In the Sanad dashboard: publish an assistant, then **Integration → Create API
   key**, granting that assistant. Copy the key once.
2. The organization needs usage enforcement and a usage policy (MR-23), or chat
   returns 503/429.

## Run it in a fresh Laravel app (Docker, no local PHP tools needed)

From an empty folder, in WSL or any shell with Docker:

```bash
docker run --rm -v "$PWD:/app" -w /app composer create-project laravel/laravel sanad-demo
cd sanad-demo
docker run --rm -v "$PWD:/app" -w /app composer require laravel/breeze --dev
docker run --rm -v "$PWD:/app" -w /app php:8.3-cli php artisan breeze:install blade --no-interaction
# copy the files from the table above into sanad-demo, then edit .env:
#   SANAD_URL=http://host.docker.internal:5000   (the API as seen from the container)
#   SANAD_API_KEY=mr_live_...                    (never commit it)
#   SANAD_ASSISTANT_ID=<published assistant UUID>
docker run --rm -v "$PWD:/app" -w /app php:8.3-cli php artisan migrate --force
docker run --rm -it -p 8000:8000 -v "$PWD:/app" -w /app php:8.3-cli php artisan serve --host 0.0.0.0 --port 8000
```

Open http://127.0.0.1:8000/register, create a local user, then visit
http://127.0.0.1:8000/support and ask a question your documents cover.
Breeze provides the login the `auth` middleware needs; any existing auth works.
Breeze's own pages look unstyled until you run `npm install && npm run build` in
`sanad-demo`; the `/support` page needs no frontend build.

Installing Composer/Breeze downloads packages from the internet. The Sanad files
themselves were syntax-checked with PHP 8.4 but have not been run inside a real
Laravel app in this repository's CI.

## What the demo does on purpose

- The key is read from config on the server; it is never sent to the browser.
- Each rendered form carries one `request_id` (UUID) used as `Idempotency-Key`.
  A failed submit keeps the same value (`old('request_id')`), so resubmitting
  replays the stored answer instead of running or charging twice.
- The client retries only network errors and 429/502/503 with `Retry-After` ≤ 5s,
  always with the same idempotency key, at most 3 attempts.
- `external_user_id` is your own authenticated user ID, never request input.
- `conversation_id` is kept in the session for the demo; store it per user in
  your database in production.
- Output is rendered with Blade `{{ }}` escaping; error text shown to users is
  generic (`quota_exceeded`/`rate_limited` → "busy", everything else → "unavailable").

## Framework-free check

`../sanad-chat.php` is the same contract in plain PHP + curl:

```bash
SANAD_URL=http://127.0.0.1:5000 SANAD_API_KEY=mr_live_... SANAD_ASSISTANT_ID=<uuid> \
  php docs/examples/sanad-chat.php "ما هي مواعيد العمل؟"
```

It prints the answer, sources, tokens and the conversation ID (pass it as a second
argument to continue the conversation).
