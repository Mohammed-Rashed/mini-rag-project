from pydantic import BaseModel, Field, field_validator, model_validator
from .client_address import trusted_networks
from .origins import normalize_origin


class WidgetOptions(BaseModel):
    WIDGET_SESSION_TTL_SECONDS: int = Field(default=900, ge=60, le=3600)
    # Renewal never extends a guest session past this total lifetime.
    WIDGET_SESSION_MAX_AGE_SECONDS: int = Field(default=7200, ge=300, le=86400)
    WIDGET_SESSION_RATE_PER_IP: int = Field(default=20, ge=1, le=10000)
    WIDGET_SESSION_RATE_PER_WIDGET: int = Field(default=120, ge=1, le=100000)
    WIDGET_REFRESH_RATE_PER_SESSION: int = Field(default=6, ge=1, le=100)
    WIDGET_MAX_TURNS_PER_SESSION: int = Field(default=30, ge=1, le=500)
    # Origins allowed to host the widget iframe and call the guest API (MR-30). Empty: not enforced.
    WIDGET_EMBED_ORIGINS: list[str] = Field(default_factory=list, max_length=10)
    # Reverse proxies (IPs or CIDRs) whose X-Forwarded-For is believed for per-IP limits (MR-33).
    # Empty: the TCP peer is the client, so behind a proxy every visitor shares its address.
    WIDGET_TRUSTED_PROXIES: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("WIDGET_TRUSTED_PROXIES")
    @classmethod
    def proxies(cls, values):
        trusted_networks(values)
        return [value.strip() for value in values]

    @field_validator("WIDGET_EMBED_ORIGINS")
    @classmethod
    def origins(cls, values):
        normalized = [normalize_origin(value) for value in values]
        if None in normalized:
            raise ValueError("WIDGET_EMBED_ORIGINS must contain exact http(s) origins")
        return normalized

    @model_validator(mode="after")
    def lifetime(self):
        if self.WIDGET_SESSION_TTL_SECONDS > self.WIDGET_SESSION_MAX_AGE_SECONDS:
            raise ValueError("Widget session TTL cannot exceed its maximum age")
        return self
