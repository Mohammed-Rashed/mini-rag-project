"""EXT-04.A connection lifecycle, isolated from ChatService until EXT-04.B."""
import secrets

from sqlalchemy import func, select, text

from models.relational import WhatsAppNumber
from repositories.assistant_repository import AssistantRepository
from services.credential_store import KeyRing, open_value, seal_value
from services.evolution_client import EvolutionClient, webhook_config
from services.quota_service import QuotaError


def enabled(settings):
    if not settings.WHATSAPP_ENABLED:
        raise QuotaError(503, "whatsapp_disabled")


def serialize(row):
    return {"id": str(row.id), "assistant_id": str(row.assistant_id), "display_name": row.display_name,
            "status": row.status, "customer_identity": row.customer_identity, "revision": row.revision,
            "created_at": row.created_at.isoformat()}


def bound(row, key_id):
    return f"sanad/whatsapp/v1|{row.org_id}|{row.id}|{row.instance_name}|{key_id}".encode()


async def load(session, org_id, number_id):
    row = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.org_id == org_id,
        WhatsAppNumber.id == number_id).with_for_update())
    if row is None:
        raise QuotaError(404, "whatsapp_number_not_found")
    return row


async def listing(session, org_id):
    rows = await session.scalars(select(WhatsAppNumber).where(WhatsAppNumber.org_id == org_id)
                                 .order_by(WhatsAppNumber.created_at, WhatsAppNumber.id))
    return {"items": [serialize(row) for row in rows]}


async def create(session, current, settings, body):
    # Strict encryption here even if other MVP credential types permit a plain fallback.
    ring = KeyRing.load(settings)
    # Serialize number-limit checks across all admins of this organization.
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                          {"key": "whatsapp:" + str(current.org_id)})
    existing = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.id == body.request_id,
                                                                WhatsAppNumber.org_id == current.org_id))
    if existing:
        if existing.display_name != body.display_name or existing.assistant_id != body.assistant_id:
            raise QuotaError(409, "whatsapp_request_changed")
        return existing
    assistant = await AssistantRepository(session, current.org_id).get(body.assistant_id, lock=True)
    if assistant is None:
        raise QuotaError(404, "assistant_not_found")
    count = await session.scalar(select(func.count()).select_from(WhatsAppNumber).where(WhatsAppNumber.org_id == current.org_id))
    if count >= settings.WHATSAPP_NUMBERS_PER_ORG:
        raise QuotaError(409, "whatsapp_number_limit")
    row = WhatsAppNumber(id=body.request_id, org_id=current.org_id, assistant_id=body.assistant_id,
        display_name=body.display_name, instance_name="sanad_" + body.request_id.hex,
        status="disconnected", customer_identity=False, revision=1)
    row.key_id, row.nonce, row.ciphertext = seal_value(ring, secrets.token_urlsafe(32), lambda key: bound(row, key))
    session.add(row)
    await session.flush()
    return row


async def provision(row, settings):
    ring = KeyRing.load(settings)
    token = open_value(ring, row.key_id, row.nonce, row.ciphertext, lambda key: bound(row, key))
    return await EvolutionClient(settings).ensure(row.instance_name, token, webhook_config(settings, row.id))


def instance_token(row, settings):
    """The per-instance token Evolution echoes as `apikey` in each webhook (EXT-04.B verification)."""
    return open_value(KeyRing.load(settings), row.key_id, row.nonce, row.ciphertext, lambda key: bound(row, key))


def check_revision(row, expected):
    if row.revision != expected:
        raise QuotaError(409, "whatsapp_number_changed")
