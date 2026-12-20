from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from db.session import get_session
from db.tenant import bind_tenant
from repositories.api_key_repository import ApiKeyRepository
from routes.auth import PrivateValidationRoute, tenant_context
from routes.projects import require_writable
from services.auth import Role

router = APIRouter(prefix="/api/v1/organizations/{org_id}/api-keys", tags=["API keys"], route_class=PrivateValidationRoute)


class CreateKey(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")
    scopes: list[Literal["chat:write"]] = Field(default_factory=lambda:["chat:write"], max_length=1)
    assistant_ids: list[UUID] = Field(min_length=1, max_length=100)

    @field_validator("assistant_ids")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Duplicate assistant grant")
        return values


async def repo(tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    tenant.require(Role.OWNER, Role.ADMIN)
    await bind_tenant(session, tenant)
    return ApiKeyRepository(session, tenant)


def serialize(value, refs):
    return {"id":value.id, "name":value.name, "prefix":value.prefix, "scopes":value.scopes,
            "assistant_ids":sorted(refs, key=str), "created_at":value.created_at,
            "revoked_at":value.revoked_at, "last_used_at":value.last_used_at}


@router.post("", status_code=201, dependencies=[Depends(require_writable)])
async def create_key(body: CreateKey, response: Response, repo=Depends(repo)):
    response.headers["Cache-Control"] = "no-store"
    try:
        created = await repo.create(body)
    except IntegrityError:
        await repo.session.rollback()
        raise HTTPException(409, "Unable to issue credential; retry") from None
    if created is None:
        raise HTTPException(404, "Assistant not found")
    value, secret = created
    return {**serialize(value, body.assistant_ids), "api_key":secret}


@router.get("")
async def list_keys(response: Response, page: int = Query(1, ge=1, le=100000),
                    page_size: int = Query(20, ge=1, le=100), repo=Depends(repo)):
    response.headers["Cache-Control"] = "no-store"
    values, refs, pages = await repo.page(page, page_size)
    return {"items":[serialize(v, [assistant for key, assistant in refs if key == v.id]) for v in values],
            "page":page,"page_size":page_size,"total_pages":pages}


@router.delete("/{key_id}", status_code=204, dependencies=[Depends(require_writable)])
async def revoke_key(key_id: UUID, repo=Depends(repo)):
    if not await repo.revoke(key_id):
        raise HTTPException(404, "API key not found")
    return Response(status_code=204, headers={"Cache-Control":"no-store"})
