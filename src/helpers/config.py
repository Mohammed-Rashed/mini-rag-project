from typing import Literal, Optional
from pathlib import Path
from uuid import UUID
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from .queue_config import QueueOptions
from .cache_config import CacheOptions
from .usage_config import UsageOptions
from .widget_config import WidgetOptions
from .tool_config import ToolOptions
from .whatsapp_config import WhatsAppOptions

class Settings(BaseSettings, QueueOptions, CacheOptions, UsageOptions, WidgetOptions, ToolOptions, WhatsAppOptions):

    App_name: str
    App_version: str
    OPENAI_API_KEY: str
    File_ALLOWED_TYPES: list
    File_MAX_SIZE: int
    File_DEFAULT_CHUNK_SIZE: int
    STORAGE_BACKEND: Literal["LOCAL", "S3"] = "LOCAL"
    STORAGE_LOCAL_ROOT: Path = Path("assets/files/documents")
    S3_BUCKET: Optional[str] = None
    S3_ENDPOINT_URL: Optional[str] = None
    S3_REGION: str = "us-east-1"
    MIGRATION_READ_ONLY: bool = False
    MIGRATION_LEGACY_ROUTES: bool = False
    # Dashboard refresh cookie. Browsers accept Secure cookies on http://localhost/127.0.0.1;
    # set false only for a plain-HTTP non-loopback development host.
    AUTH_COOKIE_SECURE: bool = True
    # EXT-03.H. People join and companies start with a link. True also lets anybody who reaches the API register and
    # create a company: for development, or for the first account of a new server.
    REGISTRATION_OPEN: bool = False
    # The slug (name in links) of the company that runs this platform: its owner adds the other companies.
    PLATFORM_COMPANY: Optional[str] = None
    MIGRATION_EMBEDDING_CONFIG_ID: Optional[UUID] = None
    DB_BACKEND: Literal["MONGODB", "POSTGRES"] = "MONGODB"
    MONGO_URL: Optional[str] = None
    MONGO_DB_NAME: Optional[str] = None
    DATABASE_URL: Optional[SecretStr] = Field(default=None, repr=False)
    # Local dotenv may contain migration credentials; never use or serialize them in the API.
    MIGRATION_DATABASE_URL: Optional[SecretStr] = Field(default=None, repr=False, exclude=True)

    @model_validator(mode="after")
    def validate_database(self):
        if self.USAGE_ENFORCEMENT_ENABLED and self.MIGRATION_LEGACY_ROUTES:
            raise ValueError("Usage enforcement cannot expose legacy rehearsal routes")
        if self.STORAGE_BACKEND == "S3" and not self.S3_BUCKET:
            raise ValueError("S3 storage requires S3_BUCKET")
        if self.DB_BACKEND == "POSTGRES" and not self.DATABASE_URL:
            raise ValueError("POSTGRES requires DATABASE_URL")
        if self.DB_BACKEND == "MONGODB" and not (self.MONGO_URL and self.MONGO_DB_NAME):
            raise ValueError("MONGODB requires MONGO_URL and MONGO_DB_NAME")
        if self.MIGRATION_LEGACY_ROUTES and not self.MIGRATION_READ_ONLY:
            raise ValueError("Legacy rehearsal routes require migration read-only mode")
        if self.VECTOR_DB_BACKEND == "PGVECTOR":
            if self.DB_BACKEND != "POSTGRES" or not self.MIGRATION_READ_ONLY:
                raise ValueError("PGVECTOR staging requires read-only POSTGRES")
            if not self.MIGRATION_EMBEDDING_CONFIG_ID:
                raise ValueError("Pin MIGRATION_EMBEDDING_CONFIG_ID for staging")
            if self.EMBEDDING_MODEL_SIZE not in (None, 1024) or self.VECTOR_DB_DISTANCE_METHOD.lower() != "cosine":
                raise ValueError("PGVECTOR requires 1024 dimensions and cosine distance")
        elif self.MIGRATION_EMBEDDING_CONFIG_ID:
            raise ValueError("MIGRATION_EMBEDDING_CONFIG_ID requires PGVECTOR")
        return self

    # LLM settings (defaults let an existing .env keep working)
    GENERATION_BACKEND: str = "OPENAI"
    EMBEDDING_BACKEND: str = "OPENAI"

    OPENAI_API_URL: Optional[str] = None
    OPENAI_GENERATION_REASONING_EFFORT: Optional[str] = None
    COHERE_API_KEY: Optional[str] = None
    XAI_API_KEY: Optional[SecretStr] = None

    GENERATION_MODEL_ID: str = "gpt-4o-mini"
    EMBEDDING_MODEL_ID: str = "text-embedding-3-small"
    EMBEDDING_MODEL_SIZE: Optional[int] = Field(default=None, gt=0)
    LLM_TIMEOUT_SECONDS: float = Field(default=60, gt=0, allow_inf_nan=False)

    INPUT_DEFAULT_MAX_CHARACTERS: int = 1000
    RAG_TOP_K: int = Field(default=3, ge=1, le=100)
    # Drop retrieved excerpts weaker than this before generation (None keeps all).
    # cosine/dot: keep score >= threshold; euclidean: keep distance <= threshold.
    RAG_SCORE_THRESHOLD: Optional[float] = None
    RAG_EXCERPT_MAX_CHARS: int = Field(default=4000, ge=200)
    RAG_CONTEXT_MAX_CHARS: int = Field(default=12000, ge=256, le=200000)
    RAG_HISTORY_MAX_CHARS: int = Field(default=4000, ge=0, le=20000)
    RAG_HISTORY_MAX_MESSAGES: int = Field(default=10, ge=0, le=50)
    RAG_TIMEOUT_SECONDS: float = Field(default=90, gt=0, le=300, allow_inf_nan=False)
    PRIMARY_LANG: Literal["en", "ar"] = "en"
    DEFAULT_LANG: Literal["en", "ar"] = "en"
    GENERATION_DEFAULT_MAX_TOKENS: int = 1000
    GENERATION_DEFAULT_TEMPERATURE: float = 0.1
    # Ask the generation backend to enforce the answer's JSON schema (falls back if unsupported)
    GENERATION_STRUCTURED_OUTPUT: bool = True

    # Vector DB settings (backend-neutral; each provider reads only what it needs)
    VECTOR_DB_BACKEND: str = "QDRANT"
    VECTOR_DB_PATH: str = "qdrant_db"           # folder under assets/database/ for local (embedded) mode
    VECTOR_DB_URL: Optional[str] = None         # set to use a server instead of the local folder
    VECTOR_DB_API_KEY: Optional[str] = None
    VECTOR_DB_DISTANCE_METHOD: str = "cosine"   # cosine, dot or euclidean



    model_config = SettingsConfigDict(
        env_file=".env", hide_input_in_errors=True
    )

def get_settings() -> Settings:
    return Settings()
