"""Owner/admin widget configuration for one assistant (MR-29)."""
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from db.session import get_session
from db.tenant import bind_tenant
from helpers.config import get_settings
from helpers.widget_config import bot_check_available
from helpers.origins import normalize_origin
from models.relational import CustomerVerification, VerificationIssuer, WidgetConfig, WidgetSession, WidgetUsageDay
from repositories.assistant_repository import AssistantRepository
from routes.auth import PrivateValidationRoute, tenant_context
from routes.projects import require_writable
from services.auth import Role
from services.widget_service import CHANNEL, new_public_id

router = APIRouter(prefix="/api/v1/organizations/{org_id}/assistants/{assistant_id}/widget", tags=["widget"],
                   route_class=PrivateValidationRoute)
TEXT = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$"
# EXT-09.A: new widgets start with a daily message cap; admins can raise, lower or clear it.
DEFAULT_DAILY_MESSAGES = 500


class WidgetTheme(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60, pattern=TEXT)
    welcome_message: str = Field(default="", max_length=300, pattern=TEXT)
    primary_color: str = Field(default="#0e7490", pattern=r"^#[0-9a-fA-F]{6}$")
    position: Literal["right", "left"] = "right"


class UpdateWidget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)  # 0 creates the widget
    enabled: Optional[bool] = None
    allowed_origins: Optional[list[str]] = Field(default=None, max_length=20)
    theme: Optional[WidgetTheme] = None
    citations: Optional[Literal["none", "title", "page"]] = None
    # Omitted keeps the current cap; an explicit null removes it (org limits still apply).
    daily_message_limit: Optional[int] = Field(default=None, ge=1, le=1_000_000, strict=True)
    daily_cost_limit_micro: Optional[int] = Field(default=None, ge=1, le=1_000_000_000_000, strict=True)
    # EXT-09.C: an active verification issuer of this org enables identified visitors; explicit null disables.
    verification_issuer_id: Optional[UUID] = None
    # EXT-09.B: require an invisible Cloudflare Turnstile check before each new visitor session.
    bot_check: Optional[bool] = None

    @field_validator("allowed_origins")
    @classmethod
    def origins(cls, values):
        if values is None:
            return values
        normalized = []
        for value in values:
            origin = normalize_origin(value)
            if origin is None:
                raise ValueError("Use exact origins such as https://shop.example.com (http only for localhost)")
            if origin not in normalized:
                normalized.append(origin)
        return normalized


async def serialize(session, value, settings=None):
    # Today's usage is read-only here: config edits never reset it.
    day = await session.scalar(select(func.timezone("UTC", func.now())))
    usage = await session.scalar(select(WidgetUsageDay).where(WidgetUsageDay.widget_id == value.id,
                                                              WidgetUsageDay.day == day.date()))
    return {"id": value.id, "assistant_id": value.assistant_id, "public_id": value.public_id, "enabled": value.enabled,
            "allowed_origins": value.allowed_origins, "theme": value.theme, "citations": value.citations,
            "revision": value.revision, "created_at": value.created_at, "updated_at": value.updated_at,
            "daily_message_limit": value.daily_message_limit, "daily_cost_limit_micro": value.daily_cost_limit_micro,
            "verification_issuer_id": value.verification_issuer_id,
            "bot_check": value.bot_check, "bot_check_available": bool(settings and bot_check_available(settings)),
            "today": {"day": day.date().isoformat(), "messages": usage.messages if usage else 0,
                      "cost_micro": usage.cost_micro if usage else 0}}


async def context(assistant_id: UUID, tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    tenant.require(Role.OWNER, Role.ADMIN)
    await bind_tenant(session, tenant)
    return tenant, session, assistant_id


async def current(session, tenant, assistant_id, *, lock=False):
    query = select(WidgetConfig).where(WidgetConfig.org_id == tenant.org_id, WidgetConfig.assistant_id == assistant_id)
    return await session.scalar(query.with_for_update() if lock else query)


def no_store(response):
    response.headers["Cache-Control"] = "no-store"


@router.get("")
async def get_widget(response: Response, ctx=Depends(context), settings=Depends(get_settings)):
    tenant, session, assistant_id = ctx
    no_store(response)
    if await AssistantRepository(session, tenant.org_id).get(assistant_id) is None:
        raise HTTPException(404, "Assistant not found")
    value = await current(session, tenant, assistant_id)
    if value is None:
        raise HTTPException(404, "Widget not configured")
    return await serialize(session, value, settings)


@router.patch("", dependencies=[Depends(require_writable)])
async def save_widget(body: UpdateWidget, response: Response, ctx=Depends(context), settings=Depends(get_settings)):
    tenant, session, assistant_id = ctx
    no_store(response)
    assistant = await AssistantRepository(session, tenant.org_id).get(assistant_id, lock=True)
    if assistant is None:
        raise HTTPException(404, "Assistant not found")
    value = await current(session, tenant, assistant_id, lock=True)
    if (value.revision if value else 0) != body.expected_revision:
        raise HTTPException(409, "Widget changed; reload before saving")
    if value is None:
        value = WidgetConfig(org_id=tenant.org_id, assistant_id=assistant_id, issuer_id=tenant.user_id,
            public_id=new_public_id(), enabled=False, allowed_origins=[], citations="none", revision=1,
            theme=WidgetTheme(name=assistant.name[:60]).model_dump(), daily_message_limit=DEFAULT_DAILY_MESSAGES)
        session.add(value)
    else:
        value.revision += 1
        value.updated_at = datetime.now(timezone.utc)
    # Whoever saves becomes the acting owner/admin; losing that role disables guest access.
    value.issuer_id = tenant.user_id
    if body.bot_check is not None:
        if body.bot_check and not value.bot_check and not bot_check_available(settings):
            raise HTTPException(422, "The bot check is not configured on this server yet")
        value.bot_check = body.bot_check
    for name in ("enabled", "allowed_origins", "citations"):
        if getattr(body, name) is not None:
            setattr(value, name, getattr(body, name))
    if body.theme is not None:
        value.theme = body.theme.model_dump()
    for name in ("daily_message_limit", "daily_cost_limit_micro"):
        if name in body.model_fields_set:
            setattr(value, name, getattr(body, name))
    if "verification_issuer_id" in body.model_fields_set and body.verification_issuer_id != value.verification_issuer_id:
        if body.verification_issuer_id is not None:
            issuer = await session.scalar(select(VerificationIssuer).where(VerificationIssuer.org_id == tenant.org_id,
                VerificationIssuer.id == body.verification_issuer_id).with_for_update(read=True))
            if issuer is None or issuer.revoked_at is not None:
                raise HTTPException(422, "Choose an active verification issuer")
        if value.id is not None:
            # Changing or disabling the issuer ends every visitor proof minted for this widget.
            await session.execute(update(CustomerVerification).where(CustomerVerification.org_id == tenant.org_id,
                CustomerVerification.integration_id == str(value.id), CustomerVerification.channel == CHANNEL,
                CustomerVerification.revoked_at.is_(None)).values(revoked_at=func.now()))
        value.verification_issuer_id = body.verification_issuer_id
    if value.enabled and not value.allowed_origins:
        raise HTTPException(422, "Add at least one allowed origin before enabling the widget")
    if value.enabled and assistant.status != "PUBLISHED":
        raise HTTPException(422, "Publish the assistant before enabling its widget")
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "Widget changed; reload before saving") from None
    # Commit ended the tenant-bound transaction; bind again so today's usage is read under RLS.
    await bind_tenant(session, tenant)
    await session.refresh(value)
    return await serialize(session, value, settings)


@router.post("/sessions/revoke", dependencies=[Depends(require_writable)])
async def revoke_sessions(response: Response, ctx=Depends(context)):
    """Incident switch: end every active guest session of this widget immediately."""
    tenant, session, assistant_id = ctx
    no_store(response)
    value = await current(session, tenant, assistant_id)
    if value is None:
        raise HTTPException(404, "Widget not configured")
    result = await session.execute(update(WidgetSession).where(WidgetSession.org_id == tenant.org_id,
        WidgetSession.widget_id == value.id, WidgetSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc)))
    await session.commit()
    return {"revoked": result.rowcount}
