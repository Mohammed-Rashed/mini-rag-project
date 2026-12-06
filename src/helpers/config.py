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



    model_config = SettingsConfigDict(
        env_file=".env"
    )

def get_settings() -> Settings:
    return Settings()