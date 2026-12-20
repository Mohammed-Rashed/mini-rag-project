import asyncio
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
                code = {401:"invalid_credentials",403:"insufficient_scope",404:"resource_not_found",
                        409:"conflict",422:"validation_error",503:"unavailable"}.get(status,"unavailable")
                headers = error.headers or {}
            except (asyncio.TimeoutError, RAGError, SQLAlchemyError, ValueError) as error:
                status = (504 if isinstance(error, asyncio.TimeoutError) else
                          502 if isinstance(error, RAGError) and error.stage != "configuration" else 503)
                code = "provider_error" if status == 502 else "timeout" if status == 504 else "unavailable"
                headers = {}
            return JSONResponse(status_code=status, headers={**headers,"Cache-Control":"no-store"},
                content={"error":{"code":code,"message":code.replace("_"," "),"request_id":request.state.request_id}})
        return wrapped


router = APIRouter(prefix="/api/v1", tags=["chat"], route_class=ChatRoute)


def public_usage(usage):
    values = {public:usage.get(internal) for public, internal in (
        ("input_tokens","prompt_tokens"),("output_tokens","completion_tokens"),("total_tokens","total_tokens"))}
    values = {key:value if type(value) is int and value >= 0 else None for key, value in values.items()}
    if values["total_tokens"] is None and values["input_tokens"] is not None and values["output_tokens"] is not None:
        values["total_tokens"] = values["input_tokens"] + values["output_tokens"]
    return values


async def integration_secret(credentials=Depends(bearer), session=Depends(get_session)):
    if credentials is None:
        raise HTTPException(401, "Invalid credentials")
    secret = SecretStr(credentials.credentials)
    principal = await authenticate_key(session, secret)
    await session.rollback()
    if "chat:write" not in principal.scopes:
        raise HTTPException(403, "Insufficient scope")
    return secret


async def require_chat_admission(secret=Depends(integration_secret)):
    # Deliberately no environment flag/bypass. MR-23 must provide reservations,
    # idempotency and durable usage before this endpoint can execute externally.
    raise HTTPException(503, "External chat is not admitted")


@router.post("/chat", dependencies=[Depends(require_writable)])
async def chat(body: ChatRequest, request: Request, secret=Depends(integration_secret),
               admission=Depends(require_chat_admission), settings=Depends(get_settings),
               idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                             pattern=r"^[A-Za-z0-9_.:-]+$")):
    result = await asyncio.wait_for(ChatService(settings, request.app.state.postgres_sessions,
        cache=getattr(request.app.state,"embedding_cache",None)).answer(secret, body), settings.RAG_TIMEOUT_SECONDS)
    conversation_id, message_id, answer = result
    return JSONResponse(headers={"Cache-Control":"no-store", "X-Prompt-Version":answer.prompt_version}, content={
        "request_id":request.state.request_id,"conversation_id":str(conversation_id),"message_id":str(message_id),
        "status":"answered" if answer.found else "answer_not_found", "answer":answer.answer,
        "sources":[{"document_name":s.metadata.get("file_name"),"page":s.metadata.get("display_page")} for s in answer.sources],
        "usage":public_usage(answer.usage)})
