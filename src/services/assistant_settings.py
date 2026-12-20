"""Validated assistant configuration shared by API schemas and domain services."""
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class AssistantSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    language: Literal["en", "ar"] = "en"
    tone: Literal["professional", "friendly", "concise"] = "professional"
    fallback: str = Field(default="I couldn't find an answer in the available documents.", min_length=1,
                          max_length=500, pattern=r"^[^\x00]+$")
    top_k: int = Field(default=3, ge=1, le=100, strict=True)
    score_threshold: Optional[float] = Field(default=None, ge=-1, le=1, allow_inf_nan=False, strict=True)
    # MR-32 opt-in: reuse identical first-turn answers on the API and widget for a short time.
    answer_cache: bool = Field(default=False, strict=True)
