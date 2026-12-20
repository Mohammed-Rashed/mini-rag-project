"""Owner/admin conversation history across dashboard, API and widget channels (MR-31)."""
from datetime import datetime
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from routes.auth import PrivateValidationRoute, tenant_context
from services.history_service import HistoryService

router = APIRouter(prefix="/api/v1/organizations/{org_id}/history", tags=["history"],
                   route_class=PrivateValidationRoute)


async def service(tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    return HistoryService(session, tenant)


@router.get("/conversations")
async def list_conversations(response: Response, page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(20, ge=1, le=100), assistant_id: UUID | None = None,
        channel: Literal["dashboard", "api", "widget"] | None = None,
        since: datetime | None = None, until: datetime | None = None, service=Depends(service)):
    response.headers["Cache-Control"] = "no-store"
    items, total = await service.page(page, page_size, assistant_id=assistant_id, channel=channel,
                                      since=since, until=until)
    return {"items": items, "page": page, "page_size": page_size, "total": total,
            "total_pages": (total + page_size - 1) // page_size}


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: UUID, response: Response, after: int = Query(0, ge=0),
        page_size: int = Query(50, ge=1, le=100), service=Depends(service)):
    response.headers["Cache-Control"] = "no-store"
    return await service.detail(conversation_id, after, page_size)
