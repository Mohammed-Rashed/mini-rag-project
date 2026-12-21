"""Operator-owned boundaries for the first explicit read-only REST connector."""
from pathlib import Path
from pydantic import BaseModel, Field


class ToolOptions(BaseModel):
    READ_TOOL_ENABLED: bool = False
    READ_TOOL_AUTOMATIC_ENABLED: bool = False
    READ_TOOL_ALLOWED_HOSTS: list[str] = Field(default_factory=list)
    READ_TOOL_CREDENTIALS_FILE: Path | None = Field(default=None, repr=False, exclude=True)
    READ_TOOL_COST_MICRO: int = Field(default=0, ge=0, le=1000000)
    # EXT-01.3.D: operator-managed key file for dashboard credentials, kept outside the database.
    TOOL_CREDENTIAL_KEYS_FILE: Path | None = Field(default=None, repr=False, exclude=True)
    # EXT-02.A: a customer assertion may live at most this long; the proof it mints lasts PROOF seconds.
    VERIFICATION_ASSERTION_MAX_SECONDS: int = Field(default=300, ge=30, le=900)
    VERIFICATION_PROOF_SECONDS: int = Field(default=1800, ge=60, le=86400)
