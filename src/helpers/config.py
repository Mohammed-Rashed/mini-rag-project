from typing import Optional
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

    # LLM settings (defaults let an existing .env keep working)
    GENERATION_BACKEND: str = "OPENAI"
    EMBEDDING_BACKEND: str = "OPENAI"

    OPENAI_API_URL: Optional[str] = None
    COHERE_API_KEY: Optional[str] = None

    GENERATION_MODEL_ID: str = "gpt-4o-mini"
    EMBEDDING_MODEL_ID: str = "text-embedding-3-small"
    EMBEDDING_MODEL_SIZE: Optional[int] = None

    INPUT_DEFAULT_MAX_CHARACTERS: int = 1000
    GENERATION_DEFAULT_MAX_TOKENS: int = 1000
    GENERATION_DEFAULT_TEMPERATURE: float = 0.1



    model_config = SettingsConfigDict(
        env_file=".env"
    )

def get_settings() -> Settings:
    return Settings()