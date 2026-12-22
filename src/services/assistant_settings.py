"""Validated assistant configuration shared by API schemas and domain services."""
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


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
    # EXT-03.A opt-in: on the API, widget and WhatsApp, hand the conversation to staff when the customer asks
    # for a person or the bot cannot answer twice in a row. Off by default: without staff nobody would reply.
    handoff: bool = Field(default=False, strict=True)
    # EXT-03.E: with handoff on, also hand off when the customer complains or asks for a refund/return, or uses
    # one of the organization's own phrases. Plain text matched after normalization; never regex from users.
    handoff_topics: list[Literal["complaint", "refund"]] = Field(default_factory=list, max_length=2)
    handoff_phrases: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("handoff_topics")
    @classmethod
    def unique_topics(cls, value):
        return list(dict.fromkeys(value))

    @field_validator("handoff_phrases")
    @classmethod
    def phrases(cls, value):
        result = []
        for phrase in value:
            phrase = " ".join(str(phrase).split())
            if not 2 <= len(phrase) <= 80 or any(ord(c) < 32 for c in phrase):
                raise ValueError("Each phrase must be 2 to 80 characters")
            if phrase.casefold() not in (p.casefold() for p in result):
                result.append(phrase)
        return result
