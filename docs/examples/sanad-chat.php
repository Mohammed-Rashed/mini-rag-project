<?php
/**
 * Sanad chat from any PHP backend: plain PHP + curl, no framework.
 * The Laravel demo in ./laravel uses the same contract through Laravel's Http client.
 *
 *   SANAD_URL=http://127.0.0.1:5000 SANAD_API_KEY=mr_live_... SANAD_ASSISTANT_ID=<uuid> \
 *     php docs/examples/sanad-chat.php "What are your working hours?" [conversation-id]
 *
 * The key is read from the environment only; never put it in browser code or git.
 * One idempotency key is used for the message and reused on every retry, so a
 * retried request replays the stored answer instead of being charged twice.
 */

declare(strict_types=1);

final class SanadError extends RuntimeException
{
    public function __construct(public readonly string $errorCode, public readonly int $status)
    {
        parent::__construct("Sanad request failed ($status): $errorCode");
    }
}

/** @return array{status:int, retry_after:int, body:mixed} */
function sanad_post(string $url, string $key, string $idempotencyKey, array $payload): array
{
    $retryAfter = 0;
    $curl = curl_init($url);
    curl_setopt_array($curl, [
        CURLOPT_POST => true,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_CONNECTTIMEOUT => 5,
        CURLOPT_TIMEOUT => 95,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_HTTPHEADER => [
            'Authorization: Bearer '.$key,
            'Content-Type: application/json',
            'Accept: application/json',
            'Idempotency-Key: '.$idempotencyKey,
        ],
        CURLOPT_POSTFIELDS => json_encode($payload, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE),
        CURLOPT_HEADERFUNCTION => function ($curl, string $header) use (&$retryAfter): int {
            if (stripos($header, 'Retry-After:') === 0) {
                $retryAfter = (int) trim(substr($header, 12));
            }
            return strlen($header);
        },
    ]);
    $raw = curl_exec($curl);
    $status = (int) curl_getinfo($curl, CURLINFO_RESPONSE_CODE);
    $failed = $raw === false;
    curl_close($curl);
    if ($failed) {
        return ['status' => 0, 'retry_after' => 0, 'body' => null];
    }
    return ['status' => $status, 'retry_after' => $retryAfter, 'body' => json_decode((string) $raw, true)];
}

function sanad_chat(string $message, ?string $conversationId, string $externalUserId, ?string $idempotencyKey = null): array
{
    $base = rtrim((string) getenv('SANAD_URL'), '/');
    $key = (string) getenv('SANAD_API_KEY');
    $assistant = (string) getenv('SANAD_ASSISTANT_ID');
    if ($base === '' || $key === '' || $assistant === '') {
        throw new InvalidArgumentException('Set SANAD_URL, SANAD_API_KEY and SANAD_ASSISTANT_ID');
    }
    $idempotencyKey ??= bin2hex(random_bytes(16));
    $payload = [
        'assistant_id' => $assistant,
        'conversation_id' => $conversationId,
        'message' => $message,
        'external_user_id' => $externalUserId,
    ];
    for ($attempt = 1; ; $attempt++) {
        $result = sanad_post($base.'/api/v1/chat', $key, $idempotencyKey, $payload);
        if ($result['status'] >= 200 && $result['status'] < 300 && is_array($result['body'])) {
            return $result['body'];
        }
        $wait = $result['retry_after'];
        $networkError = $result['status'] === 0;
        $shortWait = in_array($result['status'], [429, 502, 503], true) && $wait >= 1 && $wait <= 5;
        if (($networkError || $shortWait) && $attempt < 3) {
            sleep($networkError ? $attempt : $wait); // same idempotency key on every retry
            continue;
        }
        $code = is_array($result['body']) ? ($result['body']['error']['code'] ?? null) : null;
        throw new SanadError(is_string($code) ? $code : ($networkError ? 'network_error' : 'http_'.$result['status']), $result['status']);
    }
}

if (PHP_SAPI === 'cli' && realpath($argv[0] ?? '') === __FILE__) {
    $message = $argv[1] ?? 'What are your working hours?';
    $conversation = $argv[2] ?? null;
    try {
        $reply = sanad_chat($message, $conversation, 'cli-demo-user');
    } catch (SanadError $error) {
        fwrite(STDERR, $error->getMessage().PHP_EOL);
        exit(1);
    } catch (InvalidArgumentException $error) {
        fwrite(STDERR, $error->getMessage().PHP_EOL);
        exit(2);
    }
    echo 'Status:       ', $reply['status'], PHP_EOL;
    echo 'Answer:       ', $reply['answer'], PHP_EOL;
    foreach ($reply['sources'] as $source) {
        echo 'Source:       ', $source['document_name'], isset($source['page']) ? ' · page '.$source['page'] : '', PHP_EOL;
    }
    echo 'Tokens:       ', $reply['usage']['total_tokens'] ?? 'unknown', PHP_EOL;
    echo 'Conversation: ', $reply['conversation_id'], '  (pass it as the 2nd argument to continue)', PHP_EOL;
}
