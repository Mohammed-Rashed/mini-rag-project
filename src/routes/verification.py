"""EXT-02.A routes.

- Chat API (server API key, chat:write): exchange a customer's signed assertion for a server-side proof
  bound to one conversation, and end it when the customer signs out.
- Dashboard (OWNER/ADMIN): manage verification issuers; the HS256 secret is returned once on create/rotate.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.exc import IntegrityError

from db.session import get_session
from helpers.config import get_settings
from routes.auth import bearer, tenant_context
from routes.chat import ChatRoute, integration_secret
from routes.projects import require_writable
from services import customer_verification as verification
from services.chat_admission import check_conversation
from services.chat_service import resolve_assistant
from services.conversation_scope import ConversationScope, bind_conversation
from services.quota_service import QuotaError
from services.tool_catalog import admin

NO_STORE = {"Cache-Control": "no-store"}
chat_router = APIRouter(prefix="/api/v1/chat/verification", tags=["chat"], route_class=ChatRoute)
router = APIRouter(prefix="/api/v1/organizations/{org_id}/verification-issuers", tags=["verification"], route_class=ChatRoute)


def reply(value, status=200):
    return JSONResponse(value, status_code=status, headers=NO_STORE)


class ConversationRef(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    assistant_id: UUID
    conversation_id: UUID
    external_user_id: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00]+$")


class ExchangeRequest(ConversationRef):
    assertion: SecretStr = Field(min_length=1, max_length=4096)


async def conversation_session(request, settings, secret, body):
    # Same resolution as /api/v1/chat: key → org/assistant, actor scope, and an owned conversation.
    async with request.app.state.postgres_sessions() as session:
        principal, _ = await resolve_assistant(session, secret, body.assistant_id)
        scope = ConversationScope(principal.tenant.org_id, "EXTERNAL", body.external_user_id, str(principal.key_id), "api")
        try:
            await check_conversation(session, principal, scope, body.conversation_id, body.assistant_id)
        except QuotaError as error:
            if error.code == "resource_not_found":
                raise verification.failed() from None  # never confirm whether another actor's conversation exists
            raise
    return principal, scope


@chat_router.post("", dependencies=[Depends(require_writable)])
async def exchange(body: ExchangeRequest, request: Request, secret=Depends(integration_secret), settings=Depends(get_settings)):
    principal, scope = await conversation_session(request, settings, secret, body)
    async with request.app.state.postgres_sessions() as session:
        await bind_conversation(session, principal.tenant, scope)
        proof = await verification.exchange(session, settings, scope, body.conversation_id, body.assertion.get_secret_value())
        value = {"verification_id": str(proof.id), "conversation_id": str(proof.conversation_id),
                 "operations": list(proof.operations), "expires_at": proof.expires_at.isoformat()}
        await session.commit()
    return reply(value, 201)


@chat_router.post("/revoke", dependencies=[Depends(require_writable)])
async def revoke(body: ConversationRef, request: Request, secret=Depends(integration_secret), settings=Depends(get_settings)):
    principal, scope = await conversation_session(request, settings, secret, body)
    async with request.app.state.postgres_sessions() as session:
        await bind_conversation(session, principal.tenant, scope)
        count = await verification.revoke_conversation(session, scope, body.conversation_id)
        await session.commit()
    return reply({"revoked": count})


class CreateIssuer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class IssuerVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)


async def commit(session):
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise QuotaError(409, "issuer_name_taken") from None


@router.get("")
async def list_issuers(tenant=Depends(tenant_context), credentials=Depends(bearer), session=Depends(get_session)):
    current = await admin(session, tenant, credentials.credentials)
    return reply(await verification.listing(session, current))


@router.post("", dependencies=[Depends(require_writable)])
async def create_issuer(body: CreateIssuer, tenant=Depends(tenant_context), credentials=Depends(bearer),
                        session=Depends(get_session), settings=Depends(get_settings)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    row, secret = await verification.create_issuer(session, current, settings, body.name)
    await commit(session)
    return reply(verification.serialize(row, secret), 201)


@router.post("/{issuer_id}/rotate", dependencies=[Depends(require_writable)])
async def rotate_issuer(issuer_id: UUID, body: IssuerVersion, tenant=Depends(tenant_context), credentials=Depends(bearer),
                        session=Depends(get_session), settings=Depends(get_settings)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    row, secret = await verification.rotate_issuer(session, current, settings, issuer_id, body.expected_version)
    await commit(session)
    return reply(verification.serialize(row, secret))


@router.post("/{issuer_id}/revoke", dependencies=[Depends(require_writable)])
async def revoke_issuer(issuer_id: UUID, body: IssuerVersion, tenant=Depends(tenant_context), credentials=Depends(bearer),
                        session=Depends(get_session)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    row = await verification.revoke_issuer(session, current, issuer_id, body.expected_version)
    await commit(session)
    return reply(verification.serialize(row))
