<?php

namespace App\Services;

use RuntimeException;
use Throwable;

final class SanadException extends RuntimeException
{
    public function __construct(public readonly string $errorCode, int $status, ?Throwable $previous = null)
    {
        parent::__construct('Sanad request failed: '.$errorCode, $status, $previous);
    }
}
