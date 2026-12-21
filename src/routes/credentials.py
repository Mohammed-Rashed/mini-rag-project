"""EXT-01.3.D: write-only org credentials for catalog tools (OWNER/ADMIN).

Create and rotate accept a secret; no endpoint ever returns it. ChatRoute (PrivateValidationRoute)
replaces request-validation errors, which could echo the submitted token, with a generic 422.
"""
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.exc import IntegrityError

from db.session import get_session
from helpers.config import get_settings
from routes.auth import bearer, tenant_context
from routes.chat import ChatRoute
from routes.projects import require_writable
from services import credential_store
from services.quota_service import QuotaError
from services.tool_catalog import admin

router = APIRouter(prefix="/api/v1/organizations/{org_id}/credentials", tags=["credentials"], route_class=ChatRoute)
NO_STORE = {"Cache-Control": "no-store"}


class CreateCredential(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    # Origin binding: the secret is only ever sent to this exact HTTPS host.
    origin: str = Field(pattern=r"^https://[a-z0-9.-]{1,253}$")
    token: SecretStr = Field(min_length=1, max_length=2048)


class RotateCredential(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)
    token: SecretStr = Field(min_length=1, max_length=2048)


class RevokeCredential(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)


def reply(value, status=200):
    return JSONResponse(value, status_code=status, headers=NO_STORE)


async def commit(session):
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise QuotaError(409, "credential_name_taken") from None


@router.get("")
async def list_credentials(tenant=Depends(tenant_context), credentials=Depends(bearer), session=Depends(get_session)):
    current = await admin(session, tenant, credentials.credentials)
    return reply(await credential_store.listing(session, current))


@router.post("", dependencies=[Depends(require_writable)])
async def create_credential(body: CreateCredential, tenant=Depends(tenant_context), credentials=Depends(bearer),
                            session=Depends(get_session), settings=Depends(get_settings)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    row = await credential_store.create(session, current, settings, body)
    await commit(session)
    return reply(credential_store.serialize(row), 201)


@router.post("/{credential_id}/rotate", dependencies=[Depends(require_writable)])
async def rotate_credential(credential_id: UUID, body: RotateCredential, tenant=Depends(tenant_context),
                            credentials=Depends(bearer), session=Depends(get_session), settings=Depends(get_settings)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    row = await credential_store.rotate(session, current, settings, credential_id, body)
    await commit(session)
    return reply(credential_store.serialize(row))


@router.post("/{credential_id}/revoke", dependencies=[Depends(require_writable)])
async def revoke_credential(credential_id: UUID, body: RevokeCredential, tenant=Depends(tenant_context),
                            credentials=Depends(bearer), session=Depends(get_session)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    row = await credential_store.revoke(session, current, credential_id, body.expected_version)
    await commit(session)
    return reply(credential_store.serialize(row))
