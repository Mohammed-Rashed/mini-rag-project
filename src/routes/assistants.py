"""Authenticated assistant configuration; chat/conversations follow in later MRs."""
from typing import Literal, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from db.tenant import bind_tenant
from repositories.assistant_repository import AssistantRepository
from routes.auth import PrivateValidationRoute, tenant_context
from routes.projects import require_writable
from routes.schemes.assistants import CreateAssistant, UpdateAssistant
from services.assistant_service import AssistantService

router = APIRouter(prefix="/api/v1/organizations/{org_id}/assistants", tags=["assistants"],
                   route_class=PrivateValidationRoute)


def serialize(value):
    return {"id": value.id, "org_id": value.org_id, "kb_id": value.kb_id,
            "public_id": value.public_id, "name": value.name, "settings": value.settings,
            "status": value.status, "revision": value.revision, "created_at": value.created_at}


async def service(tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    await bind_tenant(session, tenant)
    return AssistantService(AssistantRepository(session, tenant.org_id), tenant)


@router.post("", status_code=201, dependencies=[Depends(require_writable)])
async def create_assistant(body: CreateAssistant, service=Depends(service)):
    return serialize(await service.create(body))


@router.get("")
async def list_assistants(page: int = Query(1, ge=1, le=100000), page_size: int = Query(20, ge=1, le=100),
                          kb_id: Optional[UUID] = None, status: Optional[Literal["DRAFT", "PUBLISHED"]] = None,
                          service=Depends(service)):
    items, pages = await service.repo.page(page, page_size, kb_id=kb_id, status=status)
    return {"items": [serialize(item) for item in items], "page": page, "page_size": page_size, "total_pages": pages}


@router.get("/{assistant_id}")
async def get_assistant(assistant_id: UUID, service=Depends(service)):
    return serialize(await service.get(assistant_id))


@router.patch("/{assistant_id}", dependencies=[Depends(require_writable)])
async def update_assistant(assistant_id: UUID, body: UpdateAssistant, service=Depends(service)):
    return serialize(await service.update(assistant_id, body))


@router.delete("/{assistant_id}", status_code=204, dependencies=[Depends(require_writable)])
async def archive_assistant(assistant_id: UUID, expected_revision: int = Query(ge=1), service=Depends(service)):
    await service.archive(assistant_id, expected_revision)
    return Response(status_code=204)
