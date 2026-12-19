"""Shared queue configuration. The API can accept uploads while Redis is unavailable."""
from typing import Optional

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class QueueOptions(BaseModel):
    REDIS_CONTROL_URL: Optional[SecretStr] = Field(default=None, repr=False)
    INGESTION_LEASE_SECONDS: int = Field(default=60, ge=3, le=3600)
    INGESTION_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    INGESTION_RETRY_SECONDS: int = Field(default=5, ge=1, le=300)
    OUTBOX_REPLAY_SECONDS: int = Field(default=60, ge=5, le=3600)
    OUTBOX_POLL_SECONDS: float = Field(default=2, gt=0, le=60, allow_inf_nan=False)

    @field_validator("REDIS_CONTROL_URL")
    @classmethod
    def validate_redis(cls, value):
        if value is None:
            return value
        from arq.connections import RedisSettings
        from urllib.parse import urlsplit
        try:
            url = urlsplit(value.get_secret_value())
            if url.scheme not in ("redis", "rediss") or not url.hostname or not url.password or url.query:
                raise ValueError
            RedisSettings.from_dsn(value.get_secret_value())
        except (ValueError, TypeError):
            raise ValueError("Set a password-authenticated redis or rediss control URL") from None
        return value



class QueueSettings(BaseSettings, QueueOptions):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    DATABASE_URL: SecretStr = Field(repr=False)
    REDIS_CONTROL_URL: SecretStr = Field(repr=False)
