"""Organization-scoped knowledge-base management."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from db.tenant import bind_tenant
from repositories.project_repository import ProjectRepository
from routes.auth import tenant_context
from routes.projects import require_writable
from services.auth import Role, TenantContext

router = APIRouter(prefix="/api/v1/organizations/{org_id}/knowledge-bases", tags=["knowledge bases"])


class CreateKnowledgeBase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    public_id: str = Field(min_length=1, max_length=63, pattern=r"^[a-zA-Z0-9]+$")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")


class UpdateKnowledgeBase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")


def serialize(kb):
    return {"id": kb.id, "public_id": kb.public_id, "name": kb.name, "status": kb.status,
            "content_epoch": kb.content_epoch}


def missing():
    return HTTPException(status_code=404, detail="Knowledge base not found")


async def scoped_repository(tenant: TenantContext = Depends(tenant_context),
                            session: AsyncSession = Depends(get_session)):
    await bind_tenant(session, tenant)
    return ProjectRepository(session, tenant.org_id)


@router.get("")
async def list_knowledge_bases(page: int = Query(1, ge=1, le=100000),
                               page_size: int = Query(20, ge=1, le=100),
                               repo=Depends(scoped_repository)):
    items, pages = await repo.page(page, page_size)
    return {"items": [serialize(kb) for kb in items], "page": page,
            "page_size": page_size, "total_pages": pages}


@router.post("", status_code=201, dependencies=[Depends(require_writable)])
async def create_knowledge_base(body: CreateKnowledgeBase, tenant=Depends(tenant_context),
                                repo=Depends(scoped_repository)):
    tenant.require(Role.OWNER, Role.ADMIN, Role.EDITOR)
    kb = await repo.create(body.public_id, body.name)
    if kb is None:
        raise HTTPException(status_code=409, detail="Knowledge base public ID already exists")
    await repo.session.commit()
    return serialize(kb)


@router.get("/{kb_id}")
async def get_knowledge_base(kb_id: UUID, repo=Depends(scoped_repository)):
    kb = await repo.get(kb_id)
    if kb is None:
        raise missing()
    return serialize(kb)


@router.patch("/{kb_id}", dependencies=[Depends(require_writable)])
async def update_knowledge_base(kb_id: UUID, body: UpdateKnowledgeBase, tenant=Depends(tenant_context),
                                repo=Depends(scoped_repository)):
    tenant.require(Role.OWNER, Role.ADMIN, Role.EDITOR)
    if not await repo.rename(kb_id, body.name):
        raise missing()
    kb = await repo.get(kb_id)
    await repo.session.commit()
    return serialize(kb)


@router.delete("/{kb_id}", status_code=204, dependencies=[Depends(require_writable)])
async def archive_knowledge_base(kb_id: UUID, tenant=Depends(tenant_context), repo=Depends(scoped_repository)):
    tenant.require(Role.OWNER, Role.ADMIN)
    if not await repo.archive(kb_id):
        raise missing()
    await repo.session.commit()
    return Response(status_code=204)
