from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from .client_address import trusted_networks
from .origins import normalize_origin


class WidgetOptions(BaseModel):
    WIDGET_SESSION_TTL_SECONDS: int = Field(default=900, ge=60, le=3600)
    # Renewal never extends a guest session past this total lifetime. EXT-09.D: this is also how long the same
    # browser tab can continue its conversation from page to page (owner decision: one day).
    WIDGET_SESSION_MAX_AGE_SECONDS: int = Field(default=86400, ge=300, le=86400)
    WIDGET_SESSION_RATE_PER_IP: int = Field(default=20, ge=1, le=10000)
    WIDGET_SESSION_RATE_PER_WIDGET: int = Field(default=120, ge=1, le=100000)
    WIDGET_REFRESH_RATE_PER_SESSION: int = Field(default=6, ge=1, le=100)
    WIDGET_RESUME_RATE_PER_IP: int = Field(default=60, ge=1, le=10000)  # EXT-09.D, per minute: page changes
    WIDGET_FEEDBACK_RATE_PER_SESSION: int = Field(default=30, ge=1, le=1000)  # EXT-07.A, per minute
    WIDGET_MAX_TURNS_PER_SESSION: int = Field(default=30, ge=1, le=500)
    # Origins allowed to host the widget iframe and call the guest API (MR-30). Empty: not enforced.
    WIDGET_EMBED_ORIGINS: list[str] = Field(default_factory=list, max_length=10)
    # Reverse proxies (IPs or CIDRs) whose X-Forwarded-For is believed for per-IP limits (MR-33).
    # Empty: the TCP peer is the client, so behind a proxy every visitor shares its address.
    WIDGET_TRUSTED_PROXIES: list[str] = Field(default_factory=list, max_length=20)
    # EXT-09.B: Cloudflare Turnstile for widgets that enable the bot check. The site key is public; the
    # secret stays server-side. Without both, such widgets refuse new sessions (fail closed).
    WIDGET_BOT_CHECK_SITE_KEY: str | None = Field(default=None, pattern=r"^[0-9A-Za-z_-]{1,100}$")
    WIDGET_BOT_CHECK_SECRET: SecretStr | None = Field(default=None, repr=False)
    WIDGET_BOT_CHECK_VERIFY_URL: str = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
    WIDGET_BOT_CHECK_TIMEOUT_SECONDS: float = Field(default=5, ge=1, le=15)
    # A lost session response may be retried with the same proof for this long (no second challenge).
    WIDGET_BOT_CHECK_RETRY_SECONDS: int = Field(default=300, ge=30, le=300)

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

    @field_validator("WIDGET_BOT_CHECK_VERIFY_URL")
    @classmethod
    def verify_url(cls, value):
        if not value.startswith("https://"):
            raise ValueError("WIDGET_BOT_CHECK_VERIFY_URL must use https")
        return value

    @property
    def bot_check_available(self):
        return bot_check_available(self)

    @model_validator(mode="after")
    def lifetime(self):
        if self.WIDGET_SESSION_TTL_SECONDS > self.WIDGET_SESSION_MAX_AGE_SECONDS:
            raise ValueError("Widget session TTL cannot exceed its maximum age")
        return self


def bot_check_available(settings):
    """EXT-09.B: both Turnstile keys are configured (works for any settings-like object)."""
    secret = getattr(settings, "WIDGET_BOT_CHECK_SECRET", None)
    return bool(getattr(settings, "WIDGET_BOT_CHECK_SITE_KEY", None) and secret and secret.get_secret_value().strip())
