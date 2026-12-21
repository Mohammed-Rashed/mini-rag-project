"""Owner/admin number management. QR is returned only from an explicit, non-cacheable POST."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from db.session import get_session
from helpers.config import get_settings
from routes.auth import bearer, tenant_context
from routes.chat import ChatRoute
from routes.credentials import reply
from routes.projects import require_writable
from services import whatsapp_numbers as service
from services.evolution_client import EvolutionClient
from services.quota_service import QuotaError
from services.tool_catalog import admin

router = APIRouter(prefix="/api/v1/organizations/{org_id}/whatsapp-numbers", tags=["whatsapp"], route_class=ChatRoute)


class CreateNumber(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    display_name: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")
    assistant_id: UUID
    # Reserved until the verified WhatsApp identity flow in B; never enabled by A.
    customer_identity: Literal[False] = False
    accept_unofficial_risk: Literal[True]


class ChangeNumber(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, strict=True)


async def context(tenant=Depends(tenant_context), credentials=Depends(bearer), session=Depends(get_session),
                  settings=Depends(get_settings)):
    current = await admin(session, tenant, credentials.credentials, lock=True)
    service.enabled(settings)
    return current, session, settings, credentials.credentials


async def commit(session):
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise QuotaError(409, "whatsapp_number_changed") from None


@router.get("")
async def listing(ctx=Depends(context)):
    current, session, _, _ = ctx
    return reply(await service.listing(session, current.org_id))


@router.post("", dependencies=[Depends(require_writable)])
async def create(body: CreateNumber, ctx=Depends(context)):
    current, session, settings, token = ctx
    row = await service.create(session, current, settings, body)
    number_id = row.id
    # Retain the stable local mapping even if a remote creation succeeds but its response is lost.
    await commit(session)
    current = await admin(session, current, token, lock=True)
    row = await service.load(session, current.org_id, number_id)
    state = await service.provision(row, settings)
    if row.status != "paused" and row.status != state:
        row.status = state
        row.revision += 1
    await commit(session)
    return reply(service.serialize(row), 201)


@router.post("/{number_id}/status", dependencies=[Depends(require_writable)])
async def status(number_id: UUID, ctx=Depends(context)):
    current, session, settings, _ = ctx
    row = await service.load(session, current.org_id, number_id)
    state = await EvolutionClient(settings).state(row.instance_name)
    if row.status != "paused" and row.status != (state or "disconnected"):
        row.status = state or "disconnected"
        row.revision += 1
    await commit(session)
    return reply(service.serialize(row))


@router.post("/{number_id}/connect", dependencies=[Depends(require_writable)])
async def connect(number_id: UUID, body: ChangeNumber, ctx=Depends(context)):
    current, session, settings, _ = ctx
    row = await service.load(session, current.org_id, number_id)
    service.check_revision(row, body.expected_revision)
    state = await service.provision(row, settings)
    qr = None if state == "connected" else await EvolutionClient(settings).connect(row.instance_name)
    row.status = "connected" if state == "connected" else "pending_qr"
    row.revision += 1
    await commit(session)
    return reply({"number": service.serialize(row), "qr": qr})


@router.post("/{number_id}/pause", dependencies=[Depends(require_writable)])
async def pause(number_id: UUID, body: ChangeNumber, ctx=Depends(context)):
    current, session, _, _ = ctx
    row = await service.load(session, current.org_id, number_id)
    service.check_revision(row, body.expected_revision)
    row.status = "paused"
    row.revision += 1
    await commit(session)
    return reply(service.serialize(row))


@router.delete("/{number_id}", dependencies=[Depends(require_writable)])
async def delete(number_id: UUID, body: ChangeNumber, ctx=Depends(context)):
    current, session, settings, _ = ctx
    row = await service.load(session, current.org_id, number_id)
    service.check_revision(row, body.expected_revision)
    # Keep the mapping on failure; a provider 404 is safe on retry after a lost delete response.
    await EvolutionClient(settings).delete(row.instance_name)
    await session.delete(row)
    await commit(session)
    return reply({"deleted": True})
