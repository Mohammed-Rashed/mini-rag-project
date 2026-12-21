<?php

namespace App\Services;

use Illuminate\Http\Client\ConnectionException;
use Illuminate\Http\Client\Response;
use Illuminate\Support\Facades\Http;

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
