import asyncio
import json
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.exc import SQLAlchemyError
from db.session import get_session
from helpers.config import get_settings
from routes.auth import PrivateValidationRoute, bearer
from routes.projects import require_writable
from services.api_key_service import authenticate_key
from services.chat_service import ChatService
from services.rag_service import RAGError
from services.chat_contract import chat_reply, public_usage
from services.quota_service import QuotaService, UsageTicket
from services.chat_admission import authorize_chat, check_conversation


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    assistant_id: UUID
    conversation_id: UUID | None = None
    message: str = Field(min_length=1, max_length=1000, pattern=r"^[^\x00]+$")
    external_user_id: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00]+$")


class ChatRoute(PrivateValidationRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def wrapped(request):
            request.state.request_id = str(uuid4())
            try:
                return await handler(request)
            except HTTPException as error:
                status = error.status_code
                code = getattr(error,"code",None) or {401:"invalid_credentials",403:"insufficient_scope",404:"resource_not_found",
                        409:"conflict",422:"validation_error",429:"quota_exceeded",503:"unavailable"}.get(status,"unavailable")
                headers = error.headers or {}
            except (asyncio.TimeoutError, RAGError, SQLAlchemyError, ValueError) as error:
                status = (504 if isinstance(error, asyncio.TimeoutError) else
                          502 if isinstance(error, RAGError) and error.stage != "configuration" else 503)
                code = "provider_error" if status == 502 else "timeout" if status == 504 else "unavailable"
                headers = {}
            payload={"error":{"code":code,"message":code.replace("_"," "),"request_id":request.state.request_id}}
            ticket=getattr(request.state,"usage_ticket",None)
            if ticket is not None and not ticket.completed:
                try:
                    await ticket.fail(status,code)
                except Exception:
                    status,code,headers=503,"usage_settlement_unavailable",{}
                    payload={"error":{"code":code,"message":"usage settlement unavailable","request_id":request.state.request_id}}
            return JSONResponse(status_code=status, headers={**headers,"Cache-Control":"no-store"},content=payload)
        return wrapped


router = APIRouter(prefix="/api/v1", tags=["chat"], route_class=ChatRoute)


async def integration_secret(credentials=Depends(bearer), session=Depends(get_session)):
    if credentials is None:
        raise HTTPException(401, "Invalid credentials")
    secret = SecretStr(credentials.credentials)
    principal = await authenticate_key(session, secret)
    await session.rollback()
    if "chat:write" not in principal.scopes:
        raise HTTPException(403, "Insufficient scope")
    return secret


async def require_chat_admission(body: ChatRequest, request: Request, secret=Depends(integration_secret),
    settings=Depends(get_settings),idempotency_key: str=Header(alias="Idempotency-Key",min_length=1,max_length=128,pattern=r"^[A-Za-z0-9_.:-]+$")):
    if not getattr(settings,"USAGE_ENFORCEMENT_ENABLED",False):
        raise HTTPException(503,"External chat is not admitted")
    quota=QuotaService(request.app.state.postgres_sessions,settings)
    try:
        principal,scope,stamp=await authorize_chat(quota.sessions,settings,secret,body)
        ticket=await quota.reserve(principal.tenant.org_id,{"integration":str(principal.key_id),"actor":body.external_user_id},
            "/api/v1/chat",idempotency_key,body.model_dump(mode="json"),stamp,rate_scope={"key":str(principal.key_id)})
        request.state.request_id=str(ticket.id)
        request.state.usage_ticket=ticket
        if ticket.replay and ticket.replay["body"].get("conversation_id"):
            async with quota.sessions() as current:
                await check_conversation(current,principal,scope,ticket.replay["body"]["conversation_id"],body.assistant_id)
        yield ticket
    finally:
        await quota.close()


@router.post("/chat", dependencies=[Depends(require_writable)])
async def chat(body: ChatRequest, request: Request, secret=Depends(integration_secret),
               admission=Depends(require_chat_admission), settings=Depends(get_settings),
               idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                             pattern=r"^[A-Za-z0-9_.:-]+$")):
    ticket=admission if isinstance(admission,UsageTicket) else None
    if ticket and ticket.replay:
        return JSONResponse(status_code=ticket.replay["status"],headers=ticket.replay["headers"],content=ticket.replay["body"])
    result = await asyncio.wait_for(ChatService(settings, request.app.state.postgres_sessions,
        cache=getattr(request.app.state,"embedding_cache",None)).answer(secret, body,usage_ticket=ticket), settings.RAG_TIMEOUT_SECONDS)
    conversation_id, message_id, answer = result
    reply=chat_reply(request.state.request_id,conversation_id,message_id,answer)
    return JSONResponse(status_code=reply["status"],headers=reply["headers"],content=reply["body"])
