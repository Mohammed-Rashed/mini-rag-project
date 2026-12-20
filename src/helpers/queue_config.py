"""Shared queue configuration. The API can accept uploads while Redis is unavailable."""
from typing import Literal, Optional
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class QueueOptions(BaseModel):
    INGESTION_EMBEDDING_CONFIG_ID: Optional[UUID] = None
    INGESTION_CHUNK_SIZE: int = Field(default=800, ge=1, le=10000)
    INGESTION_CHUNK_OVERLAP: int = Field(default=100, ge=0, le=9999)
    INGESTION_BATCH_SIZE: int = Field(default=32, ge=1, le=50)
    INGESTION_MAX_CHUNKS: int = Field(default=10000, ge=1, le=50000)
    MIGRATED_FILES_ROOT: Path = Path("assets/files/projects/pg_00000000000040008000000000000001")
    REDIS_CONTROL_URL: Optional[SecretStr] = Field(default=None, repr=False)
    CELERY_RESULT_EXPIRES: int = Field(default=86400, ge=60, le=604800)
    FLOWER_BASIC_AUTH: Optional[SecretStr] = Field(default=None, repr=False)
    FLOWER_PORT: int = Field(default=5555, ge=1, le=65535)
    FLOWER_ADDRESS: Literal["127.0.0.1", "0.0.0.0"] = "127.0.0.1"
    INGESTION_LEASE_SECONDS: int = Field(default=60, ge=3, le=3600)
    INGESTION_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=20)
    INGESTION_RETRY_SECONDS: int = Field(default=5, ge=1, le=300)
    OUTBOX_REPLAY_SECONDS: int = Field(default=60, ge=5, le=3600)
    OUTBOX_POLL_SECONDS: float = Field(default=2, gt=0, le=60, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_chunking(self):
        if self.INGESTION_CHUNK_OVERLAP >= self.INGESTION_CHUNK_SIZE:
            raise ValueError("Chunk overlap must be smaller than chunk size")
        return self

    @field_validator("REDIS_CONTROL_URL")
    @classmethod
    def validate_redis(cls, value):
        if value is None:
            return value
        from redis.connection import parse_url
        from urllib.parse import urlsplit
        try:
            url = urlsplit(value.get_secret_value())
            if url.scheme not in ("redis", "rediss") or not url.hostname or not url.password or url.query:
                raise ValueError
            parse_url(value.get_secret_value())
            if url.port is not None and not 1 <= url.port <= 65535:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Set a password-authenticated redis or rediss control URL") from None
        return value



class QueueSettings(BaseSettings, QueueOptions):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    DATABASE_URL: SecretStr = Field(repr=False)
    REDIS_CONTROL_URL: SecretStr = Field(repr=False)
