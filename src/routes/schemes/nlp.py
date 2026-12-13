from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class PushRequest(BaseModel):
    do_reset: Optional[int] = 0


class SearchRequest(BaseModel):
    text: str = Field(..., min_length=1)
    limit: Optional[int] = Field(default=5, gt=0, le=100)


class AnswerRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=1000)


class AnswerSource(BaseModel):
    chunk_id: str
    text: str
    file_name: Optional[str] = None
    page: Optional[int] = None


class AnswerResponse(BaseModel):
    signal: str
    answer: str
    sources: List[AnswerSource]
