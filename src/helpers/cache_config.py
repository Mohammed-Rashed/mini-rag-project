"""Optional disposable cache settings, separate from durable queue/control Redis."""
from typing import Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


class CacheOptions(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    CACHE_BACKEND: Literal["NOOP", "REDIS"] = "NOOP"
    CACHE_REDIS_URL: Optional[SecretStr] = Field(default=None, repr=False)
    CACHE_HMAC_KEY: Optional[SecretStr] = Field(default=None, repr=False)
    CACHE_EMBEDDING_TTL_SECONDS: int = Field(default=86400, ge=1, le=604800)
    CACHE_RETRIEVAL_ENABLED: bool = False
    CACHE_RETRIEVAL_TTL_SECONDS: int = Field(default=300, ge=1, le=604800)
    # MR-32: static answers for first turns of public API/widget chats; also needs a
    # per-assistant opt-in. Short TTL by design; correctness never depends on expiry.
    CACHE_ANSWER_ENABLED: bool = False
    CACHE_ANSWER_TTL_SECONDS: int = Field(default=120, ge=1, le=300)
    CACHE_CONNECT_TIMEOUT_SECONDS: float = Field(default=1, gt=0, le=5, allow_inf_nan=False)
    CACHE_OPERATION_TIMEOUT_SECONDS: float = Field(default=.5, gt=0, le=5, allow_inf_nan=False)
    CACHE_MAX_CONNECTIONS: int = Field(default=16, ge=1, le=128)
    CACHE_SINGLEFLIGHT_WAIT_SECONDS: float = Field(default=1, gt=0, le=5, allow_inf_nan=False)

    @field_validator("CACHE_REDIS_URL")
    @classmethod
    def validate_cache_url(cls, value):
        if value is not None:
            from redis.connection import parse_url
            try:
                url = urlsplit(value.get_secret_value())
                if (url.scheme not in ("redis", "rediss") or not url.hostname or not url.password
                        or url.query or url.fragment or (url.port is not None and not 1 <= url.port <= 65535)):
                    raise ValueError
                parse_url(value.get_secret_value())
            except (ValueError, TypeError):
                raise ValueError("Use an authenticated redis/rediss cache URL without query/fragment") from None
        return value

    @model_validator(mode="after")
    def validate_cache(self):
        if self.CACHE_BACKEND == "REDIS":
            if not self.CACHE_REDIS_URL or not self.CACHE_HMAC_KEY or len(self.CACHE_HMAC_KEY.get_secret_value()) < 32:
                raise ValueError("REDIS cache requires CACHE_REDIS_URL and CACHE_HMAC_KEY of at least 32 characters")
        return self
