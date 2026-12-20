from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert
from db.session import get_session
from db.tenant import bind_tenant
from models.relational import UsagePolicy, UsageBucket, UsageEvent, IdempotencyRecord
from routes.auth import PrivateValidationRoute, tenant_context
from routes.projects import require_writable
from services.auth import Role
from services.usage_policy import UsageLimits

router=APIRouter(prefix="/api/v1/organizations/{org_id}/usage",tags=["usage"],route_class=PrivateValidationRoute)


async def context(tenant=Depends(tenant_context),session=Depends(get_session)):
    tenant.require(Role.OWNER,Role.ADMIN)
    await bind_tenant(session,tenant)
    return session,tenant


class PolicyUpdate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    expected_revision: int=Field(default=0,ge=0,strict=True)
    limits: UsageLimits


@router.put("/policy",dependencies=[Depends(require_writable)])
async def update_policy(body:PolicyUpdate,response:Response,context=Depends(context)):
    response.headers["Cache-Control"]="no-store"
    session,tenant=context
    row=await session.scalar(select(UsagePolicy).where(UsagePolicy.org_id==tenant.org_id).with_for_update())
    if row is None:
        raise HTTPException(503,"Usage policy requires operator provisioning")
    if row.revision!=body.expected_revision:
        raise HTTPException(409,"Usage policy revision changed")
    candidate=body.limits.model_dump()
    immutable=("period_seconds","pricing")
    if (any(candidate[k]!=row.limits[k] for k in immutable)
            or (candidate["enabled"] and not row.limits["enabled"])
            or any(candidate[k]>row.limits[k] for k in candidate.keys()-set(immutable)-{"enabled"})):
        raise HTTPException(403,"Only operators may raise ceilings, enable usage or change pricing")
    row.revision+=1
    row.limits=body.limits.model_dump()
    await session.commit()
    return {"revision":row.revision,"limits":row.limits}


@router.get("")
async def usage(response:Response,page:int=Query(1,ge=1,le=100000),page_size:int=Query(20,ge=1,le=100),context=Depends(context)):
    response.headers["Cache-Control"]="no-store"
    session,tenant=context
    policy=await session.get(UsagePolicy,tenant.org_id)
    query=select(UsageEvent).where(UsageEvent.org_id==tenant.org_id)
    total=await session.scalar(select(func.count()).select_from(query.subquery()))
    rows=list(await session.scalars(query.order_by(UsageEvent.created_at.desc(),UsageEvent.id.desc())
        .offset((page-1)*page_size).limit(page_size)))
    versions=dict((await session.execute(select(IdempotencyRecord.id,IdempotencyRecord.context["pricing"]["version"].astext)
        .where(IdempotencyRecord.org_id==tenant.org_id,IdempotencyRecord.id.in_([e.request_id for e in rows])))).all())
    operations=(await session.execute(select(IdempotencyRecord.id,IdempotencyRecord.route,IdempotencyRecord.state,
        IdempotencyRecord.created_at,IdempotencyRecord.response["body"]["error"]["code"].astext.label("failure_code"))
        .where(IdempotencyRecord.org_id==tenant.org_id).order_by(IdempotencyRecord.created_at.desc(),IdempotencyRecord.id.desc())
        .offset((page-1)*page_size).limit(page_size))).all()
    operation_count=await session.scalar(select(func.count()).select_from(IdempotencyRecord).where(IdempotencyRecord.org_id==tenant.org_id))
    buckets=list(await session.scalars(select(UsageBucket).where(UsageBucket.org_id==tenant.org_id)
        .order_by(UsageBucket.period_start.desc()).limit(12)))
    return {"policy":None if policy is None else {"revision":policy.revision,"limits":policy.limits},
        "buckets":[{"period_start":b.period_start,"admitted_operations":b.requests,"accounted_tokens_including_reservations":b.tokens,
                    "estimated_cost_micro_including_reservations":b.cost_micro} for b in buckets],
        "events":[{"id":e.id,"request_id":e.request_id,"provider_call_id":e.provider_call_id,"provider":e.provider,"model":e.model,
            "kind":e.kind,"status":e.status,"input_tokens":e.input_tokens,"output_tokens":e.output_tokens,"total_tokens":e.total_tokens,
            "accounted_tokens":e.accounted_tokens,"estimated_cost_micro":e.estimated_cost_micro,"latency_ms":e.latency_ms,
            "pricing_version":versions[e.request_id],"cost_is_estimate":True} for e in rows],
        "operations":[{"request_id":r.id,"source":r.route,"state":r.state,"created_at":r.created_at,
            "failure_code":r.failure_code} for r in operations],
        "page":page,"page_size":page_size,"total_pages":(total+page_size-1)//page_size,
        "total_operation_pages":(operation_count+page_size-1)//page_size,"cost_currency":"USD"}
