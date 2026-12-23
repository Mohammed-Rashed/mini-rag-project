from typing import Literal, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.assistant_settings import AssistantSettings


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
    # The same fields and rules as on creation, so an edit accepts every setting a read returns. Only the fields that
    # were sent change (the service applies model_dump(exclude_unset=True)).
    settings: Optional[AssistantSettings] = None
    status: Optional[Literal["DRAFT", "PUBLISHED"]] = None

    @model_validator(mode="after")
    def require_changes(self):
        fields = self.model_fields_set - {"expected_revision"}
        if not fields or any(getattr(self, key) is None for key in fields):
            raise ValueError("Provide non-null changes")
        return self
