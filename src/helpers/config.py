from typing import Literal, Optional
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):

    App_name: str
    App_version: str
    OPENAI_API_KEY: str
    File_ALLOWED_TYPES: list
    File_MAX_SIZE: int
    File_DEFAULT_CHUNK_SIZE: int
    MONGO_URL: str
    MONGO_DB_NAME: str
    DATABASE_URL: Optional[SecretStr] = Field(default=None, repr=False)

    # LLM settings (defaults let an existing .env keep working)
    GENERATION_BACKEND: str = "OPENAI"
    EMBEDDING_BACKEND: str = "OPENAI"

    OPENAI_API_URL: Optional[str] = None
    OPENAI_GENERATION_REASONING_EFFORT: Optional[str] = None
    COHERE_API_KEY: Optional[str] = None
    XAI_API_KEY: Optional[SecretStr] = None

    GENERATION_MODEL_ID: str = "gpt-4o-mini"
    EMBEDDING_MODEL_ID: str = "text-embedding-3-small"
    EMBEDDING_MODEL_SIZE: Optional[int] = None

    INPUT_DEFAULT_MAX_CHARACTERS: int = 1000
    RAG_TOP_K: int = Field(default=3, ge=1, le=100)
    # Drop retrieved excerpts weaker than this before generation (None keeps all).
    # cosine/dot: keep score >= threshold; euclidean: keep distance <= threshold.
    RAG_SCORE_THRESHOLD: Optional[float] = None
    RAG_EXCERPT_MAX_CHARS: int = Field(default=4000, ge=200)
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
        env_file=".env"
    )

def get_settings() -> Settings:
    return Settings()
