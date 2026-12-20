"""Authenticated KB answers. Conversation storage and usage quotas follow later."""
import asyncio
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from helpers.config import get_settings
from models import ResponseSignal
from repositories.rag_repository import RAGRepository
from routes.auth import PrivateValidationRoute, bearer, tenant_context
from routes.projects import require_writable
from routes.schemes.nlp import AnswerResponse, AnswerSource
from services.rag_service import RAGError, RAGService

router = APIRouter(prefix="/api/v1/organizations/{org_id}/knowledge-bases", tags=["answers"],
                   route_class=PrivateValidationRoute)


class KnowledgeAnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)
    top_k: Optional[int] = Field(default=None, ge=1, le=100, strict=True)
    score_threshold: Optional[float] = Field(default=None, ge=-1, le=1, allow_inf_nan=False, strict=True)


def usage_headers(usage):
    headers = {}
    total = usage.get("total_tokens")
    if total is None and all(type(usage.get(key)) is int and usage[key] >= 0
                             for key in ("prompt_tokens", "completion_tokens")):
        total = usage["prompt_tokens"] + usage["completion_tokens"]
    if type(total) is int and total >= 0:
        headers["X-Total-Tokens"] = str(total)
    if type(usage.get("structured_output")) is bool:
        headers["X-Structured-Output"] = "schema" if usage["structured_output"] else "off"
    if usage.get("parse_failed"):
        headers["X-Answer-Error"] = "parse"
    return headers


@router.post("/{kb_id}/answer", response_model=AnswerResponse, dependencies=[Depends(require_writable)])
async def answer_knowledge_base(kb_id: UUID, body: KnowledgeAnswerRequest, request: Request, response: Response,
                                tenant=Depends(tenant_context), credentials=Depends(bearer),
                                session: AsyncSession = Depends(get_session), settings=Depends(get_settings)):
    # End the authentication dependency's transaction before any provider call.
    await session.rollback()
    headers = {"Cache-Control": "no-store", "Pragma": "no-cache"}
    access = RAGRepository(request.app.state.postgres_sessions, tenant, kb_id, credentials.credentials)
    service = RAGService(settings, access, cache=getattr(request.app.state, "embedding_cache", None))
    try:
        result = await asyncio.wait_for(service.answer(body.question, top_k=body.top_k,
                                        score_threshold=body.score_threshold), timeout=settings.RAG_TIMEOUT_SECONDS)
    except HTTPException as error:
        error.headers = {**headers, **(error.headers or {})}
        raise
    except asyncio.TimeoutError:
        return JSONResponse(status_code=504, headers={**headers, "X-Answer-Error": "timeout"},
                            content={"signal": ResponseSignal.ANSWER_GENERATION_ERROR.value})
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable", headers=headers) from None
    except RAGError as error:
        if error.stage == "configuration":
            raise HTTPException(status_code=503, detail="Answer configuration unavailable", headers=headers) from None
        signal = (ResponseSignal.VECTORDB_SEARCH_ERROR if error.stage == "retrieval"
                  else ResponseSignal.ANSWER_GENERATION_ERROR)
        return JSONResponse(status_code=502, headers={**headers, **usage_headers(error.usage)},
                            content={"signal": signal.value})
    headers.update(usage_headers(result.usage))
    headers.update({
        "X-Prompt-Version": result.prompt_version,
        "X-Retrieval": f"top_k={result.top_k};threshold={result.threshold if result.threshold is not None else 'none'};"
                       f"retrieved={result.retrieved};used={result.used}",
        "Server-Timing": f"retrieval;dur={result.retrieval_ms:.1f}, generation;dur={result.generation_ms:.1f}",
    })
    response.headers.update(headers)
    return AnswerResponse(signal=(ResponseSignal.ANSWER_GENERATED if result.found else ResponseSignal.ANSWER_NOT_FOUND).value,
                          answer=result.answer, sources=[AnswerSource(chunk_id=source.id, text=source.text,
                          file_name=source.metadata.get("file_name"), page=source.metadata.get("display_page"))
                          for source in result.sources])
