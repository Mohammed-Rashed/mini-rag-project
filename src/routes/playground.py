"""User-owned draft/published assistant testing through the shared bounded chat engine."""
import asyncio
from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from db.session import get_session
from helpers.config import get_settings
from models.relational import KnowledgeBase, EmbeddingConfig
from repositories.conversation_repository import ConversationRepository
from routes.auth import bearer, tenant_context
from routes.chat import ChatRoute
from routes.projects import require_writable
from services.assistant_templates import AssistantTemplates
from services.chat_service import ChatService, resolve_dashboard
from services.chat_contract import chat_reply
from services.conversation_scope import ConversationScope, bind_conversation
from services.quota_service import QuotaService, QuotaError


class PlaygroundRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    assistant_id: UUID
    conversation_id: UUID | None=None
    message: str=Field(min_length=1,max_length=1000,pattern=r"^[^\x00]+$")


router=APIRouter(prefix="/api/v1/organizations/{org_id}/playground",tags=["playground"],route_class=ChatRoute)


async def owned_conversation(session,tenant,assistant_id,conversation_id):
    scope=ConversationScope.dashboard(tenant)
    await bind_conversation(session,tenant,scope)
    if await ConversationRepository(session,scope).get(UUID(str(conversation_id)),assistant_id) is None:
        raise QuotaError(404,"resource_not_found")


async def authorized_context(sessions,settings,tenant,token,body,*,conversation_id=None):
    async with sessions() as current:
        tenant,assistant=await resolve_dashboard(current,tenant,token,body.assistant_id)
        kb=await current.get(KnowledgeBase,assistant.kb_id)
        stamp={"assistant_id":str(assistant.id),"assistant_revision":assistant.revision,"kb_id":str(kb.id),
            "kb_epoch":kb.content_epoch,"config_id":str(kb.active_embedding_config_id) if kb.active_embedding_config_id else None,
            "generation_provider":settings.GENERATION_BACKEND,"generation_model":settings.GENERATION_MODEL_ID,
            "prompt_revision":"assistant-rag-"+AssistantTemplates.REVISION}
        from services.assistant_read_tool import automatic_context
        read_tool=await automatic_context(current,tenant,assistant,settings)
        if read_tool is not None:
            stamp["read_tool"]=read_tool
        from services.catalog_routing import catalog_context
        # EXT-01.3.C: absent (not null) without grants, so existing stamps and replays are unchanged.
        tool_catalog=await catalog_context(current,tenant,assistant,settings)
        if tool_catalog is not None:
            stamp["tool_catalog"]=tool_catalog
        await current.execute(text("RESET ROLE"))
        config=await current.get(EmbeddingConfig,kb.active_embedding_config_id) if kb.active_embedding_config_id else None
        stamp["config_hash"]=config.config_hash if config else None
        if conversation_id or body.conversation_id:
            await owned_conversation(current,tenant,assistant.id,conversation_id or body.conversation_id)
    return tenant,stamp


async def admission(body:PlaygroundRequest,request:Request,tenant=Depends(tenant_context),credentials=Depends(bearer),
    session=Depends(get_session),settings=Depends(get_settings),
    idempotency_key:str=Header(alias="Idempotency-Key",min_length=1,max_length=128,pattern=r"^[A-Za-z0-9_.:-]+$")):
    await session.rollback()  # Never retain the request's auth transaction during model I/O.
    tenant,stamp=await authorized_context(request.app.state.postgres_sessions,settings,tenant,credentials.credentials,body)
    if not getattr(settings,"USAGE_ENFORCEMENT_ENABLED",False):
        raise HTTPException(503,"Playground requires usage admission")
    quota=QuotaService(request.app.state.postgres_sessions,settings)
    try:
        ticket=await quota.reserve(tenant.org_id,{"dashboard_user":str(tenant.user_id)},"playground-chat",
            idempotency_key,body.model_dump(mode="json"),stamp)
        request.state.request_id=str(ticket.id)
        request.state.usage_ticket=ticket
        if ticket.replay and ticket.replay["body"].get("conversation_id"):
            _,current_stamp=await authorized_context(quota.sessions,settings,tenant,credentials.credentials,body,
                conversation_id=ticket.replay["body"]["conversation_id"])
            if current_stamp!=stamp:
                raise QuotaError(409,"replay_context_changed")
        yield ticket
    finally:
        await quota.close()


@router.post("/chat",dependencies=[Depends(require_writable)])
async def chat(body:PlaygroundRequest,request:Request,ticket=Depends(admission),tenant=Depends(tenant_context),
    credentials=Depends(bearer),settings=Depends(get_settings)):
    if ticket.replay:
        return JSONResponse(status_code=ticket.replay["status"],headers=ticket.replay["headers"],content=ticket.replay["body"])
    conversation_id,message_id,answer=await asyncio.wait_for(ChatService(settings,request.app.state.postgres_sessions,
        cache=getattr(request.app.state,"embedding_cache",None)).answer_dashboard(tenant,credentials.credentials,body,usage_ticket=ticket),
        settings.RAG_TIMEOUT_SECONDS)
    reply=chat_reply(ticket.id,conversation_id,message_id,answer,include_excerpts=True)
    return JSONResponse(status_code=reply["status"],headers=reply["headers"],content=reply["body"])
