/*
 * Integration snippets shown on the Integration screen. They are also the source of
 * docs/examples/laravel/* (a unit test keeps those files identical), so the copyable
 * UI code and the runnable demo cannot drift apart.
 *
 * Snippets never contain a real secret: the key is always read from server config.
 */
import { uuid } from './knowledge-api'

export const PLACEHOLDER_URL = 'https://api.example.com'
export const PLACEHOLDER_ASSISTANT = '00000000-0000-4000-8000-000000000000'
export type Snippet = { id: string; file: string; language: string; code: string }

/** Accepts only a plain http(s) origin plus optional path; returns it without a trailing slash. */
export function baseUrl(value: string): string | null {
  try {
    const url = new URL(value.trim())
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    if (!/^[A-Za-z0-9._~\/-]*$/.test(url.pathname)) return null
    return (url.origin + url.pathname).replace(/\/+$/, '')
  } catch { return null }
}

function inputs(url: string, assistantId: string) {
  const base = baseUrl(url)
  if (!base || !uuid(assistantId)) throw new Error('Invalid snippet input')
  return { base, assistant: assistantId.toLowerCase() }
}

export function curlSnippet(url: string, assistantId: string): Snippet {
  const { base, assistant } = inputs(url, assistantId)
  return { id: 'curl', file: 'Terminal', language: 'bash', code: `# Keep the key on your server. Reuse the same Idempotency-Key when retrying one message.
export SANAD_API_KEY='mr_live_…'   # paste the key you created, never commit it

curl -sS -X POST '${base}/api/v1/chat' \\
  -H "Authorization: Bearer $SANAD_API_KEY" \\
  -H 'Content-Type: application/json' \\
  -H "Idempotency-Key: $(uuidgen)" \\
  -d '{"assistant_id":"${assistant}","conversation_id":null,"message":"What is your refund policy?","external_user_id":"customer-123"}'
` }
}

export function nodeSnippet(url: string, assistantId: string): Snippet {
  const { base, assistant } = inputs(url, assistantId)
  return { id: 'node', file: 'sanad.mjs', language: 'javascript', code: `// Node 18+ server code. Never ship SANAD_API_KEY to a browser.
import { randomUUID } from 'node:crypto'

export async function askSanad({ message, conversationId = null, externalUserId, idempotencyKey = randomUUID() }) {
  const response = await fetch('${base}/api/v1/chat', {
    method: 'POST',
    headers: {
      Authorization: \`Bearer \${process.env.SANAD_API_KEY}\`,
      'Content-Type': 'application/json',
      'Idempotency-Key': idempotencyKey, // reuse it if you retry this same message
    },
    body: JSON.stringify({ assistant_id: '${assistant}', conversation_id: conversationId, message, external_user_id: externalUserId }),
    signal: AbortSignal.timeout(95_000),
  })
  const body = await response.json()
  if (!response.ok) throw new Error(\`Sanad error \${response.status}: \${body?.error?.code ?? 'unknown'}\`)
  return body // { conversation_id, status, answer, sources, usage }
}
` }
}

export function laravelSnippets(url: string, assistantId: string): Snippet[] {
  const { base, assistant } = inputs(url, assistantId)
  return [
    { id: 'env', file: '.env', language: 'dotenv', code: `SANAD_URL=${base}
SANAD_API_KEY=
SANAD_ASSISTANT_ID=${assistant}
` },
    { id: 'config', file: 'config/services.php', language: 'php', code: `    // Add inside the array returned by config/services.php
    'sanad' => [
        'url' => env('SANAD_URL', '${base}'),
        'key' => env('SANAD_API_KEY'),
        'assistant_id' => env('SANAD_ASSISTANT_ID'),
    ],
` },
    { id: 'client', file: 'app/Services/SanadClient.php', language: 'php', code: `<?php

namespace App\\Services;

use Illuminate\\Http\\Client\\ConnectionException;
use Illuminate\\Http\\Client\\Response;
use Illuminate\\Support\\Facades\\Http;

final class SanadClient
{
    /**
     * Ask the published assistant. Reuse $idempotencyKey when retrying the same
     * message: Sanad then replays the stored answer instead of charging twice.
     *
     * @return array{conversation_id: string, status: string, answer: string, sources: array, usage: array}
     */
    public function chat(string $message, ?string $conversationId, string $externalUserId, string $idempotencyKey): array
    {
        $attempt = 0;
        while (true) {
            $attempt++;
            try {
                $response = $this->send($message, $conversationId, $externalUserId, $idempotencyKey);
            } catch (ConnectionException $error) {
                if ($attempt < 3) { usleep(400_000 * $attempt); continue; }
                throw new SanadException('unavailable', 0, $error);
            }
            if ($response->successful()) {
                return $response->json();
            }
            // Retry briefly only when the server says it is worth it (short Retry-After).
            $wait = (int) $response->header('Retry-After');
            $retryable = in_array($response->status(), [429, 502, 503], true) && $wait >= 1 && $wait <= 5;
            if ($retryable && $attempt < 3) { sleep($wait); continue; }
            throw new SanadException($response->json('error.code') ?? 'http_'.$response->status(), $response->status());
        }
    }

    private function send(string $message, ?string $conversationId, string $externalUserId, string $idempotencyKey): Response
    {
        return Http::baseUrl(rtrim((string) config('services.sanad.url'), '/'))
            ->withToken((string) config('services.sanad.key'))
            ->withHeaders(['Idempotency-Key' => $idempotencyKey])
            ->acceptJson()
            ->connectTimeout(5)
            ->timeout(95)
            ->post('/api/v1/chat', [
                'assistant_id' => config('services.sanad.assistant_id'),
                'conversation_id' => $conversationId,
                'message' => $message,
                'external_user_id' => $externalUserId,
            ]);
    }
}
` },
    { id: 'exception', file: 'app/Services/SanadException.php', language: 'php', code: `<?php

namespace App\\Services;

use RuntimeException;
use Throwable;

final class SanadException extends RuntimeException
{
    public function __construct(public readonly string $errorCode, int $status, ?Throwable $previous = null)
    {
        parent::__construct('Sanad request failed: '.$errorCode, $status, $previous);
    }
}
` },
    { id: 'controller', file: 'app/Http/Controllers/SupportChatController.php', language: 'php', code: `<?php

namespace App\\Http\\Controllers;

use App\\Services\\SanadClient;
use App\\Services\\SanadException;
use Illuminate\\Http\\Request;
use Illuminate\\Support\\Str;

final class SupportChatController extends Controller
{
    public function show(Request $request)
    {
        return view('support', [
            'turns' => $request->session()->get('sanad.turns', []),
            'requestId' => (string) Str::uuid(), // one idempotency key per message form
        ]);
    }

    public function send(Request $request, SanadClient $sanad)
    {
        $data = $request->validate([
            'message' => ['required', 'string', 'max:1000'],
            'request_id' => ['required', 'uuid'],
        ]);
        // Identity comes from your own auth; never from the request body.
        $userId = 'user-'.$request->user()->getAuthIdentifier();
        // Demo storage: the session. In production keep it in your DB, per user.
        $conversationId = $request->session()->get('sanad.conversation_id');

        try {
            $reply = $sanad->chat($data['message'], $conversationId, $userId, $data['request_id']);
        } catch (SanadException $error) {
            $text = match ($error->errorCode) {
                'quota_exceeded', 'rate_limited' => 'The assistant is busy. Please try again shortly.',
                default => 'The assistant is unavailable right now. Please try again.',
            };
            return back()->withInput()->with('sanad_error', $text);
        }

        $request->session()->put('sanad.conversation_id', $reply['conversation_id']);
        $request->session()->push('sanad.turns', ['question' => $data['message'], 'reply' => $reply]);
        return redirect()->route('support.show');
    }
}
` },
    { id: 'routes', file: 'routes/web.php', language: 'php', code: `use App\\Http\\Controllers\\SupportChatController;

Route::middleware('auth')->group(function () {
    Route::get('/support', [SupportChatController::class, 'show'])->name('support.show');
    Route::post('/support', [SupportChatController::class, 'send'])->name('support.send');
});
` },
    { id: 'view', file: 'resources/views/support.blade.php', language: 'blade', code: `<!doctype html>
<html lang="{{ app()->getLocale() }}">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Support</title></head>
<body>
  <h1>Support</h1>
  @foreach ($turns as $turn)
    <p><strong>You:</strong> {{ $turn['question'] }}</p>
    <p dir="auto"><strong>Assistant:</strong> {{ $turn['reply']['answer'] }}</p>
    @foreach ($turn['reply']['sources'] as $source)
      <small>{{ $source['document_name'] }}@if ($source['page']) · page {{ $source['page'] }}@endif</small><br>
    @endforeach
  @endforeach
  @if (session('sanad_error')) <p role="alert">{{ session('sanad_error') }}</p> @endif
  <form method="post" action="{{ route('support.send') }}">
    @csrf
    <input type="hidden" name="request_id" value="{{ old('request_id', $requestId) }}">
    <textarea name="message" maxlength="1000" required>{{ old('message') }}</textarea>
    <button>Send</button>
  </form>
</body>
</html>
` },
  ]
}
