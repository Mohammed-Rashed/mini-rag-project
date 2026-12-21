"""One explicitly approved, public-data-only tool invocation in ChatService."""
from dataclasses import dataclass
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from models.relational import AssistantReadTool
from services.auth import Role
from services.chat_service import resolve_dashboard
from services.quota_service import QuotaError
from services.read_tool_http import ReadToolConfig, ServiceInfoReader, approved_host, credential
from services.usage_meter import UsageMeter


@dataclass(frozen=True)
class ToolApproval:
    id: UUID
    revision: int
    config: ReadToolConfig


async def approval(session,tenant,token,assistant_id,settings,*,lock=False,execute=False):
    tenant,assistant=await resolve_dashboard(session,tenant,token,assistant_id,lock=lock)
    query=select(AssistantReadTool).where(AssistantReadTool.org_id==tenant.org_id,AssistantReadTool.assistant_id==assistant_id)
    if lock:
        query=query.with_for_update(read=True)
    value=await session.scalar(query)
    if value is None:
        raise QuotaError(404,"tool_not_configured")
    config=ReadToolConfig.model_validate(value.config)
    if execute and (not settings.READ_TOOL_ENABLED or not config.enabled):
        raise QuotaError(503,"tool_disabled")
    if execute:
        approved_host(config,settings)
    return tenant,assistant,ToolApproval(value.id,value.revision,config)


def stamp(assistant,tool,secret,settings):
    return {"assistant_id":str(assistant.id),"assistant_revision":assistant.revision,"kb_id":str(assistant.kb_id),
            "tool_id":str(tool.id),"tool_revision":tool.revision,"credential_version":secret.version,
            "tool_cost_micro":settings.READ_TOOL_COST_MICRO}


async def automatic_context(session,tenant,assistant,settings,*,lock=False):
    if not (getattr(settings,"READ_TOOL_ENABLED",False) and getattr(settings,"READ_TOOL_AUTOMATIC_ENABLED",False)):
        return None
    query=select(AssistantReadTool).where(AssistantReadTool.org_id==tenant.org_id,AssistantReadTool.assistant_id==assistant.id)
    if lock:
        query=query.with_for_update(read=True)
    value=await session.scalar(query)
    if value is None:
        return None
    config=ReadToolConfig.model_validate(value.config)
    if not config.enabled or not config.automatic:
        return None
    approved_host(config,settings)
    secret=credential(config,settings,tenant.org_id)
    from services.tool_messages import ROUTING_REVISION
    return {**stamp(assistant,ToolApproval(value.id,value.revision,config),secret,settings),"routing_revision":ROUTING_REVISION}


async def configure(session,tenant,token,assistant_id,settings,body):
    tenant.require(Role.OWNER,Role.ADMIN)
    tenant,_=await resolve_dashboard(session,tenant,token,assistant_id,lock=True)
    tenant.require(Role.OWNER,Role.ADMIN)
    config=ReadToolConfig.model_validate(body.model_dump(exclude={"expected_revision"}))
    if config.enabled:
        approved_host(config,settings)
        credential(config,settings,tenant.org_id)
    query=select(AssistantReadTool).where(AssistantReadTool.org_id==tenant.org_id,AssistantReadTool.assistant_id==assistant_id).with_for_update()
    value=await session.scalar(query)
    if value is None:
        if body.expected_revision!=0:
            raise QuotaError(409,"tool_revision_changed")
        # Scoped uniqueness atomically arbitrates concurrent first approvals.
        value=await session.scalar(insert(AssistantReadTool).values(org_id=tenant.org_id,assistant_id=assistant_id,
            config=config.model_dump()).on_conflict_do_nothing(index_elements=["org_id","assistant_id"]).returning(AssistantReadTool))
        if value is None:
            raise QuotaError(409,"tool_revision_changed")
    else:
        if body.expected_revision!=value.revision:
            raise QuotaError(409,"tool_revision_changed")
        value.config=config.model_dump()
        value.revision+=1
    await session.commit()
    return {"tool":"service_info","revision":value.revision,"config":value.config}


async def invoke_approved(service,tenant,token,assistant_id,ticket,expected):
    settings=service.settings
    async with service.sessions() as session:
        current,assistant,tool=await approval(session,tenant,token,assistant_id,settings,execute=True)
    secret=credential(tool.config,settings,current.org_id)
    if stamp(assistant,tool,secret,settings)!=expected:
        raise QuotaError(409,"replay_context_changed")
    async def call(usage):
        return await ServiceInfoReader().read(tool.config,settings,secret)
    result=await UsageMeter(ticket).invoke("tool","HTTPS",f"service_info:{tool.id}:r{tool.revision}",0,0,call,
        fixed_cost_micro=settings.READ_TOOL_COST_MICRO)
    return result,tool


async def execute(service,tenant,token,assistant_id,ticket):
    settings=service.settings
    expected=ticket.context["stamp"]
    result,tool=await invoke_approved(service,tenant,token,assistant_id,ticket,expected)
    reply={"status":200,"headers":{"Cache-Control":"no-store"},"body":{"request_id":str(ticket.id),
        "assistant_id":str(assistant_id),"tool":"service_info","status":"completed","result":result.model_dump()}}
    async with service.sessions.begin() as session:
        # Revalidate permission/config before atomically storing the public result.
        _,assistant,tool=await approval(session,tenant,token,assistant_id,settings,lock=True,execute=True)
        fresh=credential(tool.config,settings,tenant.org_id)
        if stamp(assistant,tool,fresh,settings)!=expected:
            raise QuotaError(409,"replay_context_changed")
        await ticket.finish(reply,session=session)
    ticket.completed=True
    return reply
