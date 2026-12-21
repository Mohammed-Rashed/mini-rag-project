"""EXT-01.3.A: org tool catalog, assistant grants and authorized explicit preview."""
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from db.session import get_session
from helpers.config import get_settings
from routes.auth import bearer, tenant_context
from routes.chat import ChatRoute
from routes.projects import require_writable
from services import tool_catalog
from services.chat_service import ChatService
from services.quota_service import QuotaError, QuotaService
from services.credential_store import resolve as resolve_credential

router = APIRouter(prefix="/api/v1/organizations/{org_id}", tags=["tools"], route_class=ChatRoute)
NO_STORE = {"Cache-Control": "no-store"}
TOOL_NAME = r"^[a-z][a-z0-9_]{0,63}$"
TEXT = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$"


class CreateTool(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(pattern=TOOL_NAME)
    description: str = Field(min_length=1, max_length=500, pattern=TEXT)
    enabled: StrictBool = False
    definition: dict[str, Any]  # Validated as ToolDefinition by the service (one source of truth).


class UpdateTool(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_revision: int = Field(ge=1, strict=True)
    name: Optional[str] = Field(default=None, pattern=TOOL_NAME)
    description: Optional[str] = Field(default=None, min_length=1, max_length=500, pattern=TEXT)
    enabled: Optional[StrictBool] = None
    definition: Optional[dict[str, Any]] = None


class PreviewTool(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Declared query arguments only. No URL, headers, credentials or tool binding come from callers.
    arguments: dict[str, Any] = Field(default_factory=dict, max_length=10)
    assistant_id: Optional[UUID] = None


def reply(value, status=200):
    return JSONResponse(value, status_code=status, headers=NO_STORE)


@router.get("/tools")
async def list_tools(page: int = Query(1, ge=1, le=10000), page_size: int = Query(20, ge=1, le=100),
                     tenant=Depends(tenant_context), credentials=Depends(bearer), session=Depends(get_session),
                     settings=Depends(get_settings)):
    return reply(await tool_catalog.page(session, tenant, credentials.credentials, settings, page, page_size))


@router.post("/tools", dependencies=[Depends(require_writable)])
async def create_tool(body: CreateTool, tenant=Depends(tenant_context), credentials=Depends(bearer),
                      session=Depends(get_session), settings=Depends(get_settings)):
    return reply(await tool_catalog.create(session, tenant, credentials.credentials, settings, body), 201)


@router.get("/tools/{tool_id}")
async def get_tool(tool_id: UUID, tenant=Depends(tenant_context), credentials=Depends(bearer),
                   session=Depends(get_session), settings=Depends(get_settings)):
    return reply(await tool_catalog.get(session, tenant, credentials.credentials, settings, tool_id))


@router.patch("/tools/{tool_id}", dependencies=[Depends(require_writable)])
async def update_tool(tool_id: UUID, body: UpdateTool, tenant=Depends(tenant_context), credentials=Depends(bearer),
                      session=Depends(get_session), settings=Depends(get_settings)):
    return reply(await tool_catalog.update(session, tenant, credentials.credentials, settings, tool_id, body))


@router.get("/assistants/{assistant_id}/tool-grants")
async def list_grants(assistant_id: UUID, tenant=Depends(tenant_context), credentials=Depends(bearer),
                      session=Depends(get_session), settings=Depends(get_settings)):
    return reply(await tool_catalog.grants(session, tenant, credentials.credentials, settings, assistant_id))


@router.put("/assistants/{assistant_id}/tool-grants/{tool_id}", dependencies=[Depends(require_writable)])
async def grant_tool(assistant_id: UUID, tool_id: UUID, tenant=Depends(tenant_context), credentials=Depends(bearer),
                     session=Depends(get_session), settings=Depends(get_settings)):
    created, value = await tool_catalog.grant(session, tenant, credentials.credentials, settings, assistant_id, tool_id)
    return reply(value, 201 if created else 200)


@router.delete("/assistants/{assistant_id}/tool-grants/{tool_id}", dependencies=[Depends(require_writable)])
async def revoke_tool(assistant_id: UUID, tool_id: UUID, tenant=Depends(tenant_context), credentials=Depends(bearer),
                      session=Depends(get_session)):
    await tool_catalog.revoke(session, tenant, credentials.credentials, assistant_id, tool_id)
    return Response(status_code=204, headers=NO_STORE)


async def admission(tool_id: UUID, body: PreviewTool, request: Request, tenant=Depends(tenant_context),
                    credentials=Depends(bearer), session=Depends(get_session), settings=Depends(get_settings),
                    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                                  pattern=r"^[A-Za-z0-9_.:-]+$")):
    if not settings.READ_TOOL_ENABLED or not settings.USAGE_ENFORCEMENT_ENABLED:
        raise QuotaError(503, "tool_disabled")
    await session.rollback()
    async with request.app.state.postgres_sessions() as current:
        tenant, tool = await tool_catalog.authorize(current, tenant, credentials.credentials, settings, tool_id, body.assistant_id)
        secret = await resolve_credential(current, settings, tenant.org_id, tool.definition)
    tool.definition.query(body.arguments)  # Invalid arguments are rejected before any reservation or charge.
    expected = tool_catalog.stamp(tool, secret, settings, body.arguments)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        ticket = await quota.reserve(tenant.org_id, {"dashboard_user": str(tenant.user_id)}, "tool-preview",
            idempotency_key, {"tool_id": str(tool_id), "assistant_id": body.assistant_id and str(body.assistant_id),
                              "arguments": body.arguments}, expected)
        request.state.request_id = str(ticket.id)
        request.state.usage_ticket = ticket
        if ticket.replay:
            async with quota.sessions() as current:
                tenant, tool = await tool_catalog.authorize(current, tenant, credentials.credentials, settings, tool_id,
                                                            body.assistant_id)
                secret = await resolve_credential(current, settings, tenant.org_id, tool.definition)
            if tool_catalog.stamp(tool, secret, settings, body.arguments) != expected:
                raise QuotaError(409, "replay_context_changed")
        yield ticket
    finally:
        await quota.close()


@router.post("/tools/{tool_id}/preview", dependencies=[Depends(require_writable)])
async def preview_tool(tool_id: UUID, body: PreviewTool, request: Request, ticket=Depends(admission),
                       tenant=Depends(tenant_context), credentials=Depends(bearer), settings=Depends(get_settings)):
    value = ticket.replay or await ChatService(settings, request.app.state.postgres_sessions).preview_tool(
        tenant, credentials.credentials, tool_id, body, usage_ticket=ticket)
    return JSONResponse(status_code=value["status"], headers=value["headers"], content=value["body"])
