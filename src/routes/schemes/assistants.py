from typing import Literal, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.assistant_settings import AssistantSettings


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    language: Optional[Literal["en", "ar"]] = None
    tone: Optional[Literal["professional", "friendly", "concise"]] = None
    fallback: Optional[str] = Field(default=None, min_length=1, max_length=500, pattern=r"^[^\x00]+$")
    top_k: Optional[int] = Field(default=None, ge=1, le=100, strict=True)
    score_threshold: Optional[float] = Field(default=None, ge=-1, le=1, allow_inf_nan=False, strict=True)
    answer_cache: Optional[bool] = Field(default=None, strict=True)

    @model_validator(mode="after")
    def reject_nulls(self):
        if any(getattr(self, key) is None for key in self.model_fields_set - {"score_threshold"}):
            raise ValueError("Only score_threshold can be null")
        return self


class CreateAssistant(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    public_id: str = Field(min_length=1, max_length=63, pattern=r"^[a-zA-Z0-9]+$")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")
    kb_id: UUID
    settings: AssistantSettings = Field(default_factory=AssistantSettings)


class UpdateAssistant(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_revision: int = Field(ge=1, strict=True)
    name: Optional[str] = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\x00]+$")
    kb_id: Optional[UUID] = None
    settings: Optional[SettingsPatch] = None
    status: Optional[Literal["DRAFT", "PUBLISHED"]] = None

    @model_validator(mode="after")
    def require_changes(self):
        fields = self.model_fields_set - {"expected_revision"}
        if not fields or any(getattr(self, key) is None for key in fields):
            raise ValueError("Provide non-null changes")
        return self
