"""Phase 1: configure and explicitly invoke a single public service-info reader."""
from uuid import UUID
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from db.session import get_session
from helpers.config import get_settings
from routes.auth import tenant_context, bearer
from routes.chat import ChatRoute
from routes.projects import require_writable
from services.auth import Role
from services.chat_service import ChatService
from services.assistant_read_tool import approval, configure, stamp
from services.read_tool_http import ReadToolConfig, credential
from services.quota_service import QuotaService, QuotaError

router=APIRouter(prefix="/api/v1/organizations/{org_id}/assistants/{assistant_id}/tools/service-info",tags=["assistant tools"],route_class=ChatRoute)


class ConfigureReadTool(ReadToolConfig):
    expected_revision: int=Field(ge=0,strict=True)


class ReadToolInput(BaseModel):
    model_config=ConfigDict(extra="forbid")  # No customer ID, arbitrary URL, headers or arguments.


@router.put("",dependencies=[Depends(require_writable)])
async def put_tool(assistant_id:UUID,body:ConfigureReadTool,tenant=Depends(tenant_context),credentials=Depends(bearer),
    session=Depends(get_session),settings=Depends(get_settings)):
    value=await configure(session,tenant,credentials.credentials,assistant_id,settings,body)
    return JSONResponse(value,headers={"Cache-Control":"no-store"})


@router.get("")
async def get_tool(assistant_id:UUID,tenant=Depends(tenant_context),credentials=Depends(bearer),session=Depends(get_session),settings=Depends(get_settings)):
    tenant.require(Role.OWNER,Role.ADMIN)
    current,_,tool=await approval(session,tenant,credentials.credentials,assistant_id,settings)
    current.require(Role.OWNER,Role.ADMIN)
    return JSONResponse({"tool":"service_info","revision":tool.revision,"config":tool.config.model_dump()},headers={"Cache-Control":"no-store"})


async def admission(assistant_id:UUID,body:ReadToolInput,request:Request,tenant=Depends(tenant_context),credentials=Depends(bearer),
    session=Depends(get_session),settings=Depends(get_settings),
    idempotency_key:str=Header(alias="Idempotency-Key",min_length=1,max_length=128,pattern=r"^[A-Za-z0-9_.:-]+$")):
    if not settings.READ_TOOL_ENABLED or not settings.USAGE_ENFORCEMENT_ENABLED:
        raise QuotaError(503,"tool_disabled")
    await session.rollback()
    async with request.app.state.postgres_sessions() as current:
        tenant,assistant,tool=await approval(current,tenant,credentials.credentials,assistant_id,settings,execute=True)
    expected=stamp(assistant,tool,credential(tool.config,settings,tenant.org_id),settings)
    quota=QuotaService(request.app.state.postgres_sessions,settings)
    try:
        ticket=await quota.reserve(tenant.org_id,{"dashboard_user":str(tenant.user_id)},"assistant-read-tool",
            idempotency_key,{"assistant_id":str(assistant_id),"tool":"service_info"},expected)
        request.state.request_id=str(ticket.id)
        request.state.usage_ticket=ticket
        if ticket.replay:
            async with quota.sessions() as current:
                _,assistant,tool=await approval(current,tenant,credentials.credentials,assistant_id,settings,execute=True)
            if stamp(assistant,tool,credential(tool.config,settings,tenant.org_id),settings)!=expected:
                raise QuotaError(409,"replay_context_changed")
        yield ticket
    finally:
        await quota.close()


@router.post("/run",dependencies=[Depends(require_writable)])
async def run_tool(assistant_id:UUID,body:ReadToolInput,request:Request,ticket=Depends(admission),tenant=Depends(tenant_context),
    credentials=Depends(bearer),settings=Depends(get_settings)):
    reply=ticket.replay or await ChatService(settings,request.app.state.postgres_sessions).run_read_tool(
        tenant,credentials.credentials,assistant_id,usage_ticket=ticket)
    return JSONResponse(status_code=reply["status"],headers=reply["headers"],content=reply["body"])
