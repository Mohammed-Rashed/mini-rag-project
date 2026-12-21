<?php

use Illuminate\Support\Facades\Http;

// Server-side example only. Requires configured MR-23 admission and org policy.
// Supply customer/conversation IDs from your authenticated application's owned
// records. A supplied order number or external_user_id is not proof of ownership.
function miniRagChat(
    string $assistantId,
    string $message,
    string $externalUserId,
    ?string $conversationId,
    string $idempotencyKey,
): array {
    return Http::baseUrl(rtrim(config('services.mini_rag.url'), '/'))
        ->withToken(config('services.mini_rag.key'))
        ->acceptJson()
        ->withHeaders(['Idempotency-Key' => $idempotencyKey])
        ->connectTimeout(3)
        ->timeout(95)
        ->post('/api/v1/chat', [
            'assistant_id' => $assistantId,
            'conversation_id' => $conversationId,
            'message' => $message,
            'external_user_id' => $externalUserId,
        ])
        ->throw()
        ->json();
}
