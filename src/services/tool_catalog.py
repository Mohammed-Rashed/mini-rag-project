"""EXT-01.3.A org tool catalog, assistant grants and an authorized, metered explicit preview.

Reuses the phase-1 pieces: membership revalidation (resolve_member/resolve_dashboard),
RLS-bound sessions, operator destination approval, credential references, the pinned
HTTPS reader and the MR-23 ticket/UsageMeter ledger. No business names or fields here.
"""
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from models.relational import Assistant, AssistantToolGrant, OrgTool
from repositories.assistant_repository import AssistantRepository
from services.auth import Role
from services.chat_service import resolve_dashboard, resolve_member
from services.quota_service import QuotaError
from services.credential_store import resolve as resolve_credential
from services.read_tool_http import JsonReader, approved_host
from services.tool_contract import ToolDefinition, project
from services.usage_meter import UsageMeter

MAX_TOOLS_PER_ORG = 100
MAX_GRANTS_PER_ASSISTANT = 10


@dataclass(frozen=True)
class ToolSnapshot:
    id: UUID
    name: str
    revision: int
    enabled: bool
    definition: ToolDefinition
    grant_id: Optional[UUID] = None
    assistant_id: Optional[UUID] = None
    assistant_revision: Optional[int] = None


def parse_definition(raw):
    try:
        return ToolDefinition.model_validate(raw)
    except ValueError:  # pydantic ValidationError; never echo upstream/admin values in errors
        raise QuotaError(422, "tool_definition_invalid") from None


def destination(definition, settings):
    """Operator egress approval state; never reveals the platform allowlist itself."""
    try:
        approved_host(definition, settings)
        return "approved"
    except QuotaError:
        return "pending_approval"


def serialize(value, settings):
    definition = ToolDefinition.model_validate(value.definition)
    return {"id": str(value.id), "name": value.name, "description": value.description, "enabled": value.enabled,
            "revision": value.revision, "created_at": value.created_at.isoformat(),
            "destination": destination(definition, settings), "definition": definition.model_dump(),
            "input_schema": definition.input_schema()}


async def admin(session, tenant, token, *, lock=False):
    tenant.require(Role.OWNER, Role.ADMIN)
    current = await resolve_member(session, tenant, token, lock=lock)
    current.require(Role.OWNER, Role.ADMIN)
    return current


async def load_tool(session, org_id, tool_id, *, lock=None):
    query = select(OrgTool).where(OrgTool.org_id == org_id, OrgTool.id == tool_id)
    if lock == "update":
        query = query.with_for_update()
    elif lock == "share":
        query = query.with_for_update(read=True)
    value = await session.scalar(query)
    if value is None:
        raise QuotaError(404, "tool_not_found")
    return value


async def page(session, tenant, token, settings, page_no, page_size):
    current = await admin(session, tenant, token)
    total = await session.scalar(select(func.count()).select_from(OrgTool).where(OrgTool.org_id == current.org_id))
    rows = await session.scalars(select(OrgTool).where(OrgTool.org_id == current.org_id)
                                 .order_by(OrgTool.name).offset((page_no - 1) * page_size).limit(page_size))
    return {"items": [serialize(row, settings) for row in rows], "page": page_no, "page_size": page_size, "total": total,
            "total_pages": -(-total // page_size)}  # same paging contract as the other dashboard lists


async def get(session, tenant, token, settings, tool_id):
    current = await admin(session, tenant, token)
    return serialize(await load_tool(session, current.org_id, tool_id), settings)


async def create(session, tenant, token, settings, body):
    current = await admin(session, tenant, token, lock=True)
    definition = parse_definition(body.definition)
    if body.enabled:
        await resolve_credential(session, settings, current.org_id, definition)
    count = await session.scalar(select(func.count()).select_from(OrgTool).where(OrgTool.org_id == current.org_id))
    if count >= MAX_TOOLS_PER_ORG:
        raise QuotaError(409, "tool_limit_reached")
    value = await session.scalar(insert(OrgTool).values(org_id=current.org_id, name=body.name,
        description=body.description, enabled=body.enabled, definition=definition.model_dump())
        .on_conflict_do_nothing(index_elements=["org_id", "name"]).returning(OrgTool))
    if value is None:
        raise QuotaError(409, "tool_name_taken")
    await session.commit()
    return serialize(value, settings)


async def update(session, tenant, token, settings, tool_id, body):
    current = await admin(session, tenant, token, lock=True)
    value = await load_tool(session, current.org_id, tool_id, lock="update")
    if body.expected_revision != value.revision:
        raise QuotaError(409, "tool_revision_changed")
    definition = parse_definition(body.definition if body.definition is not None else value.definition)
    enabled = value.enabled if body.enabled is None else body.enabled
    if enabled:
        await resolve_credential(session, settings, current.org_id, definition)
    changes = {"name": body.name or value.name, "description": value.description if body.description is None else body.description,
               "enabled": enabled, "definition": definition.model_dump()}
    if any(getattr(value, key) != change for key, change in changes.items()):
        for key, change in changes.items():
            setattr(value, key, change)
        value.revision += 1  # Any change invalidates replay stamps and later model manifests.
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise QuotaError(409, "tool_name_taken") from None
    return serialize(value, settings)


async def grants(session, tenant, token, settings, assistant_id):
    tenant.require(Role.OWNER, Role.ADMIN)
    current, _ = await resolve_dashboard(session, tenant, token, assistant_id)
    current.require(Role.OWNER, Role.ADMIN)
    rows = await session.execute(select(AssistantToolGrant, OrgTool).join(OrgTool, (OrgTool.org_id == AssistantToolGrant.org_id)
        & (OrgTool.id == AssistantToolGrant.tool_id)).where(AssistantToolGrant.org_id == current.org_id,
        AssistantToolGrant.assistant_id == assistant_id).order_by(OrgTool.name))
    return {"assistant_id": str(assistant_id), "items": [{"grant_id": str(grant.id), "granted_at": grant.created_at.isoformat(),
            "tool": serialize(tool, settings)} for grant, tool in rows]}


async def locked_assistant(session, tenant, token, assistant_id):
    """Grant changes take FOR UPDATE on the assistant directly (never FOR SHARE then upgrade, which
    deadlocks). This serializes the per-assistant cap and conflicts with a preview's FOR SHARE persist."""
    tenant.require(Role.OWNER, Role.ADMIN)
    current = await resolve_member(session, tenant, token, lock=True)
    current.require(Role.OWNER, Role.ADMIN)
    found = await session.scalar(AssistantRepository(session, current.org_id).visible()
                                 .where(Assistant.id == assistant_id).with_for_update(of=Assistant))
    if found is None:
        raise QuotaError(404, "resource_not_found")
    return current


async def grant(session, tenant, token, settings, assistant_id, tool_id):
    current = await locked_assistant(session, tenant, token, assistant_id)
    tool = await load_tool(session, current.org_id, tool_id, lock="share")
    existing = await session.scalar(select(AssistantToolGrant).where(AssistantToolGrant.org_id == current.org_id,
        AssistantToolGrant.assistant_id == assistant_id, AssistantToolGrant.tool_id == tool_id))
    created = existing is None
    if created:
        count = await session.scalar(select(func.count()).select_from(AssistantToolGrant).where(
            AssistantToolGrant.org_id == current.org_id, AssistantToolGrant.assistant_id == assistant_id))
        if count >= MAX_GRANTS_PER_ASSISTANT:
            raise QuotaError(409, "tool_grant_limit_reached")
        existing = await session.scalar(insert(AssistantToolGrant).values(org_id=current.org_id, assistant_id=assistant_id,
            tool_id=tool_id).on_conflict_do_nothing(index_elements=["org_id", "assistant_id", "tool_id"]).returning(AssistantToolGrant))
    result = {"grant_id": str(existing.id), "granted_at": existing.created_at.isoformat(), "assistant_id": str(assistant_id),
              "tool": serialize(tool, settings)}
    await session.commit()
    return created, result


async def revoke(session, tenant, token, assistant_id, tool_id):
    current = await locked_assistant(session, tenant, token, assistant_id)
    value = await session.scalar(select(AssistantToolGrant).where(AssistantToolGrant.org_id == current.org_id,
        AssistantToolGrant.assistant_id == assistant_id, AssistantToolGrant.tool_id == tool_id))
    if value is None:
        raise QuotaError(404, "tool_not_granted")
    await session.delete(value)
    await session.commit()


async def authorize(session, tenant, token, settings, tool_id, assistant_id=None, *, lock=False):
    """Resolve an executable snapshot: admin, same org, enabled, approved destination and (optionally) granted."""
    tenant.require(Role.OWNER, Role.ADMIN)
    assistant = None
    if assistant_id is None:
        current = await resolve_member(session, tenant, token, lock=lock)
    else:
        current, assistant = await resolve_dashboard(session, tenant, token, assistant_id, lock=lock)
    current.require(Role.OWNER, Role.ADMIN)
    value = await load_tool(session, current.org_id, tool_id, lock="share" if lock else None)
    grant_id = None
    if assistant is not None:
        query = select(AssistantToolGrant.id).where(AssistantToolGrant.org_id == current.org_id,
            AssistantToolGrant.assistant_id == assistant_id, AssistantToolGrant.tool_id == tool_id)
        # No row lock needed: grant/revoke take FOR UPDATE on the assistant, which conflicts with
        # resolve_dashboard's FOR SHARE when lock=True (grants are insert/delete-only for the tenant role).
        grant_id = await session.scalar(query)
        if grant_id is None:
            raise QuotaError(404, "tool_not_granted")
    if not settings.READ_TOOL_ENABLED or not value.enabled:
        raise QuotaError(503, "tool_disabled")
    if value.definition.get("customer"):
        # EXT-02.B: a private tool needs a verified customer; a dashboard test run has none.
        raise QuotaError(422, "tool_requires_verified_customer")
    definition = ToolDefinition.model_validate(value.definition)
    approved_host(definition, settings)
    return current, ToolSnapshot(value.id, value.name, value.revision, value.enabled, definition, grant_id,
                                 assistant.id if assistant else None, assistant.revision if assistant else None)


def stamp(tool, secret, settings, arguments):
    return {"tool_id": str(tool.id), "tool_revision": tool.revision, "grant_id": tool.grant_id and str(tool.grant_id),
            "assistant_id": tool.assistant_id and str(tool.assistant_id), "assistant_revision": tool.assistant_revision,
            "credential_version": secret.version, "tool_cost_micro": settings.READ_TOOL_COST_MICRO, "arguments": arguments}


async def preview(service, tenant, token, tool_id, body, ticket):
    """Explicit admin test of one tool through the same egress, ledger and replay guards as chat."""
    settings = service.settings
    expected = ticket.context["stamp"]
    async with service.sessions() as session:
        current, tool = await authorize(session, tenant, token, settings, tool_id, body.assistant_id)
        secret = await resolve_credential(session, settings, current.org_id, tool.definition)
    if stamp(tool, secret, settings, body.arguments) != expected:
        raise QuotaError(409, "replay_context_changed")
    query = tool.definition.query(body.arguments)

    async def call(usage):
        data = await JsonReader().read(tool.definition, settings, secret, query)
        return project(tool.definition.output, data)

    result, truncated = await UsageMeter(ticket).invoke("tool", "HTTPS", f"tool:{tool.id}:r{tool.revision}", 0, 0, call,
                                                        fixed_cost_micro=settings.READ_TOOL_COST_MICRO)
    reply = {"status": 200, "headers": {"Cache-Control": "no-store"}, "body": {
        "request_id": str(ticket.id), "tool_id": str(tool.id), "tool_name": tool.name, "tool_revision": tool.revision,
        "assistant_id": body.assistant_id and str(body.assistant_id), "status": "completed",
        "result": result, "truncated": truncated}}
    async with service.sessions.begin() as session:
        # Revalidate access, grant and revision under lock before the stored reply becomes replayable.
        current, fresh = await authorize(session, tenant, token, settings, tool_id, body.assistant_id, lock=True)
        fresh_secret = await resolve_credential(session, settings, current.org_id, fresh.definition, lock=True)
        if stamp(fresh, fresh_secret, settings, body.arguments) != expected:
            raise QuotaError(409, "replay_context_changed")
        await ticket.finish(reply, session=session)
    ticket.completed = True
    return reply
