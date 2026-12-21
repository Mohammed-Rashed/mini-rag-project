from uuid import UUID
from sqlalchemy import text
from models.relational import KnowledgeBase, EmbeddingConfig
from services.chat_service import resolve_assistant
from services.conversation_scope import ConversationScope, bind_conversation
from repositories.conversation_repository import ConversationRepository
from services.quota_service import QuotaError
from services.assistant_templates import AssistantTemplates


async def knowledge_stamp(session,settings,assistant):
    """Replay context for a tenant-bound session; resets the role to read the global config."""
    kb=await session.get(KnowledgeBase,assistant.kb_id)
    stamp={"assistant_id":str(assistant.id),"assistant_revision":assistant.revision,"kb_id":str(kb.id),
        "kb_epoch":kb.content_epoch,"config_id":str(kb.active_embedding_config_id) if kb.active_embedding_config_id else None,
        "generation_provider":settings.GENERATION_BACKEND,"generation_model":settings.GENERATION_MODEL_ID,
        "prompt_revision":"assistant-rag-"+AssistantTemplates.REVISION}
    await session.execute(text("RESET ROLE"))
    config=await session.get(EmbeddingConfig,kb.active_embedding_config_id) if kb.active_embedding_config_id else None
    stamp["config_hash"]=config.config_hash if config else None
    return stamp


async def authorize_chat(sessions,settings,secret,body):
    async with sessions() as session:
        principal,assistant=await resolve_assistant(session,secret,body.assistant_id)
        stamp=await knowledge_stamp(session,settings,assistant)
        scope=ConversationScope(principal.tenant.org_id,"EXTERNAL",body.external_user_id,str(principal.key_id),"api")
        if body.conversation_id:
            await check_conversation(session,principal,scope,body.conversation_id,body.assistant_id)
            # EXT-02.B: private tools with an active customer proof for this conversation (session is conversation-bound).
            from services.catalog_routing import catalog_context
            tools=await catalog_context(session,principal.tenant,assistant,settings,verification=(scope,body.conversation_id))
            if tools is not None:
                stamp["tool_catalog"]=tools
    return principal,scope,stamp


async def check_conversation(session,principal,scope,conversation_id,assistant_id):
    await bind_conversation(session,principal.tenant,scope)
    if await ConversationRepository(session,scope).get(UUID(str(conversation_id)),assistant_id) is None:
        raise QuotaError(404,"resource_not_found")
