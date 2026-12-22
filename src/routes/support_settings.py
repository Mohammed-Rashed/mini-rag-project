"""EXT-03.D: working hours, away message and overdue threshold (owner/admin)."""
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from db.tenant import bind_tenant
from models.relational import SupportSettings
from routes.auth import PrivateValidationRoute, tenant_context
from routes.projects import require_writable
from services.auth import Role
from services.support_hours import SupportSettingsBody, load, view

router = APIRouter(prefix="/api/v1/organizations/{org_id}/support-settings", tags=["support"],
                   route_class=PrivateValidationRoute)


async def context(tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    tenant.require(Role.OWNER, Role.ADMIN)
    await bind_tenant(session, tenant)
    return tenant, session


@router.get("")
async def get_settings(response: Response, ctx=Depends(context)):
    tenant, session = ctx
    response.headers["Cache-Control"] = "no-store"
    return view(await load(session, tenant.org_id), await session.scalar(select(func.now())))


@router.put("", dependencies=[Depends(require_writable)])
async def save_settings(body: SupportSettingsBody, response: Response, ctx=Depends(context)):
    tenant, session = ctx
    response.headers["Cache-Control"] = "no-store"
    row = await session.scalar(select(SupportSettings).where(SupportSettings.org_id == tenant.org_id).with_for_update())
    if (row.revision if row else 0) != body.expected_revision:
        raise HTTPException(409, "Support settings changed; reload before saving")
    if row is None:
        row = SupportSettings(org_id=tenant.org_id, revision=1)
        session.add(row)
    else:
        row.revision += 1
    row.hours_enabled, row.timezone, row.overdue_minutes = body.hours_enabled, body.timezone, body.overdue_minutes
    row.weekly = {day: [interval.model_dump() for interval in intervals] for day, intervals in body.weekly.items()}
    row.away_message_ar, row.away_message_en = body.away_message_ar, body.away_message_en
    row.updated_at, row.updated_by = func.now(), tenant.user_id
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "Support settings changed; reload before saving") from None
    await bind_tenant(session, tenant)
    return view(await load(session, tenant.org_id), await session.scalar(select(func.now())))
