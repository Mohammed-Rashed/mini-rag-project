"""Read owned dashboard history; no public append/chat API before MR-22/23."""
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession
from db.session import get_session
from helpers.config import get_settings
from routes.auth import PrivateValidationRoute, tenant_context
from services.conversation_scope import ConversationScope
from services.conversation_service import ConversationService

router = APIRouter(prefix="/api/v1/organizations/{org_id}/conversations", tags=["conversations"],
                   route_class=PrivateValidationRoute)


def serialize(value):
    return {"id": value.id, "assistant_id": value.assistant_id, "channel": value.channel,
            "created_at": value.created_at, "updated_at": value.updated_at}


async def service(tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session),
                  settings=Depends(get_settings)):
    return ConversationService(session, tenant, ConversationScope.dashboard(tenant), settings)


@router.get("")
async def list_conversations(response: Response, page: int = Query(1, ge=1, le=100000),
    page_size: int = Query(20, ge=1, le=100), assistant_id: UUID | None = None, service=Depends(service)):
    response.headers["Cache-Control"] = "no-store"
    values, pages = await service.page(page, page_size, assistant_id)
    return {"items": [serialize(v) for v in values], "page": page, "page_size": page_size, "total_pages": pages}


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: UUID, response: Response, after: int = Query(0, ge=0),
    page_size: int = Query(20, ge=1, le=100), service=Depends(service)):
    response.headers["Cache-Control"] = "no-store"
    value, messages, more = await service.detail(conversation_id, after, page_size)
    return {**serialize(value), "messages": [{"id": m.id, "sequence": m.sequence, "role": m.role,
        "text": m.text, "sources": m.sources, "tool_results":m.tool_results, "status": m.status, "created_at": m.created_at} for m in messages],
        "has_more": more, "next_after": messages[-1].sequence if more else None}
