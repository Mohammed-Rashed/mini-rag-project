"""Provisioning is operator-only; tenant HTTP clients may reduce reviewed limits."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from models.relational import UsagePolicy
from services.quota_service import QuotaError, scoped


async def configure_policy(session,org_id,limits,expected_revision):
    await scoped(session,org_id)
    await session.execute(insert(UsagePolicy).values(org_id=org_id,limits=limits.model_dump(),revision=0)
        .on_conflict_do_nothing(index_elements=["org_id"]))
    row=await session.scalar(select(UsagePolicy).where(UsagePolicy.org_id==org_id).with_for_update())
    if row.revision!=expected_revision:
        raise QuotaError(409,"policy_revision_changed")
    if row.revision and row.limits["period_seconds"]!=limits.period_seconds:
        raise QuotaError(409,"policy_period_immutable")
    old_pricing=row.limits.get("pricing")
    new_pricing=limits.pricing.model_dump() if limits.pricing else None
    if old_pricing and new_pricing and old_pricing!=new_pricing and old_pricing["version"]==new_pricing["version"]:
        raise QuotaError(409,"pricing_revision_required")
    row.revision+=1
    row.limits=limits.model_dump()
    return row.revision
