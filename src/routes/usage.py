from datetime import datetime, timedelta, timezone
from uuid import UUID
import sqlalchemy as sa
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
from services.quota_service import database_now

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


def source_group(route):
    # kb-answer routes carry a KB id; group them so the breakdown stays small.
    return sa.case((route.like("kb-answer:%"), "kb-answer"), (route == "/api/v1/chat", "api-chat"), else_=route)


@router.get("/summary")
async def summary(response:Response,days:int=Query(7,ge=1,le=90),context=Depends(context)):
    """Current period vs limits, daily totals and a per-source split (MR-31).

    Provider-reported tokens are kept apart from accounted tokens, which also count
    reserved caps for calls whose usage the provider never reported. Every cost is an
    estimate from the reviewed pricing version, never a bill.
    """
    response.headers["Cache-Control"]="no-store"
    session,tenant=context
    now=await database_now(session)
    policy=await session.get(UsagePolicy,tenant.org_id)
    limits=policy.limits if policy is not None else None
    current=None
    if limits:
        period=limits["period_seconds"]
        start=datetime.fromtimestamp(int(now.timestamp())//period*period,timezone.utc)
        bucket=await session.get(UsageBucket,(tenant.org_id,start))
        pending=await session.scalar(select(func.count()).select_from(IdempotencyRecord).where(
            IdempotencyRecord.org_id==tenant.org_id,IdempotencyRecord.state=="PENDING"))
        current={"period_start":start,"period_end":start+timedelta(seconds=period),
            "admitted_operations":bucket.requests if bucket else 0,
            "accounted_tokens_including_reservations":bucket.tokens if bucket else 0,
            "estimated_cost_micro_including_reservations":bucket.cost_micro if bucket else 0,
            "pending_operations":pending}
    since=datetime(now.year,now.month,now.day,tzinfo=timezone.utc)-timedelta(days=days-1)
    day=lambda column:func.date_trunc("day",func.timezone("UTC",column))
    op_day=day(IdempotencyRecord.created_at).label("day")
    ops=dict(((d.date(),(n,f)) for d,n,f in (await session.execute(
        select(op_day,func.count(),func.count().filter(IdempotencyRecord.state=="FAILED"))
        .where(IdempotencyRecord.org_id==tenant.org_id,IdempotencyRecord.created_at>=since)
        .group_by(op_day))).all()))
    event_day=day(UsageEvent.created_at).label("day")
    usage=dict(((d.date(),rest) for d,*rest in (await session.execute(
        select(event_day,func.coalesce(func.sum(UsageEvent.total_tokens),0),
               func.coalesce(func.sum(UsageEvent.accounted_tokens),0),func.coalesce(func.sum(UsageEvent.estimated_cost_micro),0),
               func.count().filter(UsageEvent.total_tokens.is_(None)))
        .where(UsageEvent.org_id==tenant.org_id,UsageEvent.created_at>=since).group_by(event_day))).all()))
    daily=[]
    for offset in range(days):
        date=(since+timedelta(days=offset)).date()
        operations,failed=ops.get(date,(0,0))
        reported,accounted,cost,unreported=usage.get(date,(0,0,0,0))
        daily.append({"date":date.isoformat(),"operations":operations,"failed_operations":failed,
            "reported_tokens":int(reported),"accounted_tokens":int(accounted),"estimated_cost_micro":int(cost),
            "unreported_calls":unreported})
    group=source_group(IdempotencyRecord.route).label("source")
    tokens=(select(UsageEvent.request_id,func.sum(UsageEvent.accounted_tokens).label("tokens"),
            func.sum(UsageEvent.estimated_cost_micro).label("cost"))
        .where(UsageEvent.org_id==tenant.org_id,UsageEvent.created_at>=since).group_by(UsageEvent.request_id).subquery())
    sources=[{"source":s,"operations":n,"failed_operations":f,"accounted_tokens":int(t),"estimated_cost_micro":int(c)}
        for s,n,f,t,c in (await session.execute(select(group,func.count(),
            func.count().filter(IdempotencyRecord.state=="FAILED"),func.coalesce(func.sum(tokens.c.tokens),0),
            func.coalesce(func.sum(tokens.c.cost),0))
        .outerjoin(tokens,tokens.c.request_id==IdempotencyRecord.id)
        .where(IdempotencyRecord.org_id==tenant.org_id,IdempotencyRecord.created_at>=since)
        .group_by(group).order_by(func.count().desc()))).all()]
    return {"generated_at":now,"days":days,"since":since,"cost_currency":"USD","cost_is_estimate":True,
        "policy":None if policy is None else {"revision":policy.revision,"enabled":limits["enabled"],
            "period_seconds":limits["period_seconds"],"request_limit":limits["request_limit"],
            "token_limit":limits["token_limit"],"cost_limit_micro":limits["cost_limit_micro"],
            "pricing_version":(limits.get("pricing") or {}).get("version")},
        "current_period":current,"daily":daily,"sources":sources}
