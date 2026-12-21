"""Operator-only connection to the private Evolution service; disabled by default."""
import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator


class WhatsAppOptions(BaseModel):
    WHATSAPP_ENABLED: bool = False
    EVOLUTION_API_URL: str = "http://evolution:8080"
    EVOLUTION_API_KEY_FILE: Path | None = Field(default=None, repr=False, exclude=True)
    WHATSAPP_NUMBERS_PER_ORG: int = Field(default=5, ge=1, le=100)
    # EXT-04.B: Sanad's own private base URL as reachable from Evolution (webhooks never leave the private network).
    WHATSAPP_WEBHOOK_URL: str = "http://api:5000"
    WHATSAPP_DEBOUNCE_SECONDS: float = Field(default=2, ge=0, le=10, allow_inf_nan=False)
    WHATSAPP_MAX_MESSAGE_AGE_SECONDS: int = Field(default=300, ge=30, le=3600)
    WHATSAPP_SENDER_MESSAGES_PER_HOUR: int = Field(default=30, ge=1, le=1000)
    WHATSAPP_STAFF_PAUSE_SECONDS: int = Field(default=1800, ge=60, le=86400)
    WHATSAPP_REPLY_DELAY_MS: int = Field(default=1200, ge=0, le=5000)
    WHATSAPP_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)
    WHATSAPP_LEASE_SECONDS: int = Field(default=120, ge=30, le=600)

    @field_validator("EVOLUTION_API_URL", "WHATSAPP_WEBHOOK_URL")
    @classmethod
    def private_url(cls, value):
        url = urlsplit(value)
        # Accessing .port also rejects malformed/non-numeric/out-of-range ports at startup.
        port = url.port
        host = url.hostname or ""
        try:
            private = ipaddress.ip_address(host).is_private
        except ValueError:
            private = bool(host) and "." not in host and host.replace("-", "").isalnum()
        if not private or port == 0 or url.scheme not in {"http", "https"} or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}:
            raise ValueError("Evolution must use a private service URL without credentials or a path")
        return value.rstrip("/")
