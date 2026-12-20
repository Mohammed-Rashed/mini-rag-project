"""Authenticated KB answers. Conversation storage and usage quotas follow later."""
import asyncio
import json
import re
from dataclasses import asdict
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
from services.quota_service import QuotaService, QuotaError
from services.usage_meter import UsageMeter
from stores.llm.templates import TemplateParser, detect_language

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


async def _answer_knowledge_base(kb_id: UUID, body: KnowledgeAnswerRequest, request: Request, response: Response,
                                tenant=Depends(tenant_context), credentials=Depends(bearer),
                                session: AsyncSession = Depends(get_session), settings=Depends(get_settings),
                                usage_ticket=None,expected_snapshot=None):
    # End the authentication dependency's transaction before any provider call.
    await session.rollback()
    headers = {"Cache-Control": "no-store", "Pragma": "no-cache"}
    access = RAGRepository(request.app.state.postgres_sessions, tenant, kb_id, credentials.credentials)
    if expected_snapshot is not None:
        original=access.snapshot
        async def snapshot():
            value=await original()
            if value!=expected_snapshot:
                raise QuotaError(409,"replay_context_changed")
            return value
        access.snapshot=snapshot
    service = RAGService(settings, access, cache=getattr(request.app.state, "embedding_cache", None),
                         usage_meter=UsageMeter(usage_ticket) if usage_ticket else None)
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


@router.post("/{kb_id}/answer",response_model=AnswerResponse,dependencies=[Depends(require_writable)])
async def answer_knowledge_base(kb_id:UUID,body:KnowledgeAnswerRequest,request:Request,response:Response,
    tenant=Depends(tenant_context),credentials=Depends(bearer),session:AsyncSession=Depends(get_session),settings=Depends(get_settings)):
    args=dict(kb_id=kb_id,body=body,request=request,response=response,tenant=tenant,credentials=credentials,session=session,settings=settings)
    if not getattr(settings,"USAGE_ENFORCEMENT_ENABLED",False):
        return await _answer_knowledge_base(**args)
    await session.rollback()
    quota=QuotaService(request.app.state.postgres_sessions,settings)
    ticket=None
    try:
        access=RAGRepository(quota.sessions,tenant,kb_id,credentials.credentials)
        snapshot=await access.snapshot()
        stamp=json.loads(json.dumps(asdict(snapshot),default=str))
        language=detect_language(body.question,settings.PRIMARY_LANG,settings.DEFAULT_LANG)
        stamp.update(generation_provider=settings.GENERATION_BACKEND,generation_model=settings.GENERATION_MODEL_ID,
                     prompt_revision=TemplateParser(language,settings.DEFAULT_LANG).get("rag","SERVICE_PROMPT_VERSION"))
        key=request.headers.get("Idempotency-Key") or str(__import__("uuid").uuid4())
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}",key):
            raise HTTPException(422,"Invalid idempotency key")
        ticket=await quota.reserve(tenant.org_id,{"dashboard_user":str(tenant.user_id)},f"kb-answer:{kb_id}",
                                   key,body.model_dump(mode="json"),stamp)
        if ticket.replay:
            return JSONResponse(status_code=ticket.replay["status"],headers=ticket.replay["headers"],content=ticket.replay["body"])
        value=await _answer_knowledge_base(**args,usage_ticket=ticket,expected_snapshot=snapshot)
        if isinstance(value,JSONResponse):
            reply={"status":value.status_code,"headers":dict(value.headers),"body":json.loads(value.body)}
        else:
            reply={"status":200,"headers":dict(response.headers),"body":value.model_dump(mode="json")}
        await ticket.finish(reply)
        return JSONResponse(status_code=reply["status"],headers=reply["headers"],content=reply["body"])
    except BaseException as error:
        if ticket is not None and not ticket.completed:
            try:
                await ticket.fail(getattr(error,"status_code",503),getattr(error,"code","unavailable"))
            except Exception:
                raise HTTPException(503,"Usage settlement unavailable") from None
        raise
    finally:
        await quota.close()
