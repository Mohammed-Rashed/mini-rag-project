"""EXT-01.3.C: native tool routing from the assistant's authorized catalog grants.

The request stamp holds a snapshot of the granted, enabled, approved tools (ids, names,
revisions, grant ids, credential versions). Every step re-derives that snapshot and
refuses to continue if it changed, so revoked/disabled/edited tools never execute and
replays never mix configurations. Definitions (URL, parameters, output) are loaded
from the database by id and revision, never from the model or the caller.
"""
import json
from datetime import datetime, timezone
from sqlalchemy import select
from models.relational import AssistantToolGrant, OrgTool
from services.chat_service import resolve_dashboard
from services.quota_service import QuotaError
from services.credential_store import resolve as resolve_credential
from services.read_tool_http import JsonReader, approved_host
from services.tool_messages import CatalogEvidence
from services.tool_contract import ToolDefinition, project
from services.usage_meter import UsageMeter

ROUTING_REVISION = "catalog-native-v1"
MAX_GRANTS = 10  # Same cap as assistant grants in EXT-01.3.A.


async def granted_rows(session, org_id, assistant_id, *, lock=False):
    query = (select(AssistantToolGrant.id, OrgTool).join(OrgTool, (OrgTool.org_id == AssistantToolGrant.org_id)
             & (OrgTool.id == AssistantToolGrant.tool_id))
             .where(AssistantToolGrant.org_id == org_id, AssistantToolGrant.assistant_id == assistant_id,
                    OrgTool.enabled.is_(True)).order_by(OrgTool.name).limit(MAX_GRANTS))
    if lock:
        # Grants are insert/delete-only for the tenant; grant/revoke serialize on the assistant row,
        # which resolve_dashboard(lock=True) already holds FOR SHARE. Tool edits conflict here.
        query = query.with_for_update(read=True, of=OrgTool)
    return (await session.execute(query)).all()


async def catalog_context(session, tenant, assistant, settings, *, lock=False):
    """Stamp entry for routing, or None when nothing is executable (no planner call then)."""
    if not (getattr(settings, "READ_TOOL_ENABLED", False) and getattr(settings, "READ_TOOL_AUTOMATIC_ENABLED", False)):
        return None
    tools = []
    for grant_id, row in await granted_rows(session, tenant.org_id, assistant.id, lock=lock):
        definition = ToolDefinition.model_validate(row.definition)
        try:
            # Unapproved destinations or unavailable credentials are simply not offered to the model.
            approved_host(definition, settings)
            secret = await resolve_credential(session, settings, tenant.org_id, definition, lock=lock)
        except QuotaError:
            continue
        tools.append({"tool_id": str(row.id), "name": row.name, "revision": row.revision,
                      "grant_id": str(grant_id), "credential_version": secret.version})
    if not tools:
        return None
    return {"routing_revision": ROUTING_REVISION, "tool_cost_micro": settings.READ_TOOL_COST_MICRO, "tools": tools}


def native_definition(name, description, definition):
    # Names/descriptions are admin configuration; the model gets them as data, never permission.
    return {"type": "function", "function": {"name": name, "description": description[:500],
            "parameters": definition.input_schema()}}


async def bindings(service, tenant, token, assistant_id, ticket):
    """Native tool definitions for the stamped snapshot, keyed by model-visible name."""
    expected = ticket.context["stamp"]["tool_catalog"]
    async with service.sessions() as session:
        current, assistant = await resolve_dashboard(session, tenant, token, assistant_id)
        if await catalog_context(session, current, assistant, service.settings) != expected:
            raise QuotaError(409, "replay_context_changed")
        rows = {str(row.id): row for _, row in await granted_rows(session, current.org_id, assistant.id)}
    result = {}
    for item in expected["tools"]:
        row = rows[item["tool_id"]]
        definition = ToolDefinition.model_validate(row.definition)
        result[item["name"]] = CatalogBinding(item, row.description, definition)
    return result


class CatalogBinding:
    def __init__(self, item, description, definition):
        self.item, self.definition = item, definition
        self.schema = native_definition(item["name"], description, definition)

    def validate(self, arguments):
        # Unknown, missing or ill-typed arguments fail here, before any HTTP request.
        try:
            return self.definition.query(arguments)
        except QuotaError:
            raise QuotaError(502, "tool_call_denied") from None

    async def execute(self, service, tenant, token, assistant_id, ticket, arguments):
        settings = service.settings
        query = self.validate(arguments)
        expected = ticket.context["stamp"]["tool_catalog"]
        async with service.sessions() as session:
            current, assistant = await resolve_dashboard(session, tenant, token, assistant_id)
            if await catalog_context(session, current, assistant, settings) != expected:
                raise QuotaError(409, "replay_context_changed")
            secret = await resolve_credential(session, settings, current.org_id, self.definition)
        tool_id, revision = self.item["tool_id"], self.item["revision"]

        async def call(usage):
            data = await JsonReader().read(self.definition, settings, secret, query)
            return project(self.definition.output, data)

        result, truncated = await UsageMeter(ticket).invoke("tool", "HTTPS", f"tool:{tool_id}:r{revision}", 0, 0, call,
                                                            fixed_cost_micro=settings.READ_TOOL_COST_MICRO)
        evidence = CatalogEvidence(tool_id=tool_id, tool_name=self.item["name"], revision=revision,
                                   executed_at=datetime.now(timezone.utc), arguments=arguments, result=result,
                                   truncated=truncated).model_dump(mode="json")
        content = json.dumps({"result": result, "truncated": truncated}, ensure_ascii=False, separators=(",", ":"))
        return evidence, content
