from pydantic import BaseModel, Field, SecretStr, field_validator


class UsageOptions(BaseModel):
    USAGE_ENFORCEMENT_ENABLED: bool = False
    USAGE_HMAC_KEY: SecretStr | None = Field(default=None, repr=False)
    USAGE_LEASE_SECONDS: int = Field(default=600, ge=600, le=3600)
    USAGE_REPLAY_SECONDS: int = Field(default=86400, ge=60, le=604800)

    @field_validator("USAGE_HMAC_KEY")
    @classmethod
    def secret(cls, value):
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("Usage HMAC key must contain at least 32 characters")
        return value
