"""EXT-01.3.C: native tool routing from the assistant's authorized catalog grants.

The request stamp holds a snapshot of the granted, enabled, approved tools (ids, names,
revisions, grant ids, credential versions). Every step re-derives that snapshot and
refuses to continue if it changed, so revoked/disabled/edited tools never execute and
replays never mix configurations. Definitions (URL, parameters, output) are loaded
from the database by id and revision, never from the model or the caller.

EXT-02.B: a tool with a `customer` binding is private. It is offered only on the Chat API, only for an
existing conversation with an active customer proof for its operation (the proof id is part of the
snapshot), and the verified customer's id is injected server-side at execution. The dashboard
(verification=None) offers public tools only; the Chat API offers private tools only.
"""
import json
from datetime import datetime, timezone
from sqlalchemy import select
from models.relational import AssistantToolGrant, OrgTool
from services.quota_service import QuotaError
from services.credential_store import resolve as resolve_credential
from services.customer_verification import active_proof
from services.read_tool_http import JsonReader, approved_host
from services.tool_messages import CatalogEvidence
from services.tool_contract import ToolDefinition, project
from services.usage_meter import UsageMeter

ROUTING_REVISION = "catalog-native-v2"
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


async def catalog_context(session, tenant, assistant, settings, *, lock=False, verification=None):
    """Stamp entry for routing, or None when nothing is executable (no planner call then).

    verification is (conversation scope, conversation id or None) on the Chat API, None on the dashboard;
    with it, the session must already be bound to that conversation scope."""
    if not (getattr(settings, "READ_TOOL_ENABLED", False) and getattr(settings, "READ_TOOL_AUTOMATIC_ENABLED", False)):
        return None
    if verification is not None and verification[1] is None:
        return None  # private tools need an existing, verified conversation
    tools = []
    for grant_id, row in await granted_rows(session, tenant.org_id, assistant.id, lock=lock):
        definition = ToolDefinition.model_validate(row.definition)
        if (definition.customer is not None) != (verification is not None):
            continue
        proof = None
        if definition.customer is not None:
            proof = await active_proof(session, verification[0], verification[1], definition.customer.operation)
            if proof is None:
                continue  # not verified for this operation: the tool is not offered at all
        try:
            # Unapproved destinations or unavailable credentials are simply not offered to the model.
            approved_host(definition, settings)
            secret = await resolve_credential(session, settings, tenant.org_id, definition, lock=lock)
        except QuotaError:
            continue
        item = {"tool_id": str(row.id), "name": row.name, "revision": row.revision,
                "grant_id": str(grant_id), "credential_version": secret.version}
        if proof is not None:
            item["proof_id"] = str(proof.proof_id)
        tools.append(item)
    if not tools:
        return None
    return {"routing_revision": ROUTING_REVISION, "tool_cost_micro": settings.READ_TOOL_COST_MICRO, "tools": tools}


def native_definition(name, description, definition):
    # Names/descriptions are admin configuration; the model gets them as data, never permission.
    return {"type": "function", "function": {"name": name, "description": description[:500],
            "parameters": definition.input_schema()}}


async def current_context(session, access, settings):
    """Re-derive (tenant, assistant, verification, snapshot) through the request's own access path."""
    tenant, assistant, verification = await access.tool_scope(session)
    return tenant, assistant, verification, await catalog_context(session, tenant, assistant, settings, verification=verification)


async def bindings(service, access, ticket):
    """Native tool definitions for the stamped snapshot, keyed by model-visible name."""
    expected = ticket.context["stamp"]["tool_catalog"]
    async with service.sessions() as session:
        current, assistant, _, snapshot = await current_context(session, access, service.settings)
        if snapshot != expected:
            raise QuotaError(409, "replay_context_changed")
        rows = {str(row.id): row for _, row in await granted_rows(session, current.org_id, assistant.id)}
    result = {}
    for item in expected["tools"]:
        row = rows[item["tool_id"]]
        definition = ToolDefinition.model_validate(row.definition)
        result[item["name"]] = CatalogBinding(item, row.description, definition, access)
    return result


class CatalogBinding:
    def __init__(self, item, description, definition, access):
        self.item, self.definition, self.access = item, definition, access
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
            current, _, verification, snapshot = await current_context(session, self.access, settings)
            if snapshot != expected:
                raise QuotaError(409, "replay_context_changed")
            secret = await resolve_credential(session, settings, current.org_id, self.definition)
            if self.definition.customer is not None:
                # Identity comes only from the stamped, still-active proof; never from the model or caller.
                proof = await active_proof(session, verification[0], verification[1], self.definition.customer.operation)
                if proof is None or str(proof.proof_id) != self.item.get("proof_id"):
                    raise QuotaError(403, "customer_verification_required")
                query = query + self.definition.customer_query(proof.subject)
        tool_id, revision = self.item["tool_id"], self.item["revision"]

        async def call(usage):
            data = await JsonReader().read(self.definition, settings, secret, query)
            return project(self.definition.output, data)

        result, truncated = await UsageMeter(ticket).invoke("tool", "HTTPS", f"tool:{tool_id}:r{revision}", 0, 0, call,
                                                            fixed_cost_micro=settings.READ_TOOL_COST_MICRO)
        if self.definition.customer is not None:
            # Private data reaches the model only if the proof is still valid after the call returns.
            async with service.sessions() as session:
                if (await current_context(session, self.access, settings))[3] != expected:
                    raise QuotaError(403, "customer_verification_required")
        evidence = CatalogEvidence(tool_id=tool_id, tool_name=self.item["name"], revision=revision,
                                   executed_at=datetime.now(timezone.utc), arguments=arguments, result=result,
                                   truncated=truncated).model_dump(mode="json")
        content = json.dumps({"result": result, "truncated": truncated}, ensure_ascii=False, separators=(",", ":"))
        return evidence, content
