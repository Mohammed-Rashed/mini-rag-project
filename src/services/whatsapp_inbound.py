"""EXT-04.B: verified Evolution webhooks -> durable, deduplicated, debounced customer turns.

The webhook only records; it never calls a model or sends. Organization, number and assistant come from the
trusted number mapping, never from the payload. A webhook is accepted only when Evolution echoes the number's
own per-instance token (stored encrypted) for the instance Sanad created for that number.
"""
import hmac
import re
from datetime import timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from db.tenant import bind_tenant
from models.relational import WhatsAppContact, WhatsAppMessage, WhatsAppNumber, WhatsAppTurn
from services.evolution_client import JID
from services.quota_service import QuotaError, database_now
from services.widget_service import issuer_tenant
from services.whatsapp_numbers import instance_token

MESSAGE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
MEDIA = ("imageMessage", "audioMessage", "videoMessage", "documentMessage", "stickerMessage", "pttMessage",
         "documentWithCaptionMessage", "locationMessage", "contactMessage")
MAX_BATCH = 20
MAX_COLLECT_SECONDS = 10  # a burst never delays the reply beyond this


def rejected():
    return QuotaError(401, "whatsapp_webhook_rejected")


def parse_message(data, now, settings):
    """(jid, message_id, from_me, kind, text) or None for anything Sanad does not answer."""
    if not isinstance(data, dict) or not isinstance(data.get("key"), dict):
        return None
    key = data["key"]
    jid, message_id = key.get("remoteJid"), key.get("id")
    # Groups (@g.us), status/broadcast lists and channels (@newsletter) fail the JID pattern: ignored.
    if not isinstance(jid, str) or not JID.fullmatch(jid) or not isinstance(message_id, str) or not MESSAGE_ID.fullmatch(message_id):
        return None
    try:
        stamp = int(data.get("messageTimestamp"))
    except (TypeError, ValueError):
        return None
    if stamp < now.timestamp() - settings.WHATSAPP_MAX_MESSAGE_AGE_SECONDS:
        return None  # history sync or a long-delayed delivery: never answered late
    message = data.get("message")
    if not isinstance(message, dict):
        return None
    body = message.get("conversation")
    if not isinstance(body, str):
        extended = message.get("extendedTextMessage")
        body = extended.get("text") if isinstance(extended, dict) else None
    if isinstance(body, str) and body.strip():
        return jid, message_id, key.get("fromMe") is True, "text", body.strip()[:4096]
    if any(name in message for name in MEDIA):
        return jid, message_id, key.get("fromMe") is True, "media", None
    return None  # reactions, edits, protocol and receipts


async def verified_number(session, settings, number_id, payload):
    await session.execute(text("RESET ROLE"))
    row = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.id == number_id))
    supplied = payload.get("apikey")
    if row is None or payload.get("instance") != row.instance_name or not isinstance(supplied, str):
        raise rejected()
    try:
        expected = instance_token(row, settings)
    except QuotaError:
        raise rejected() from None
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise rejected()
    return row


async def contact_for(session, number, jid):
    await session.execute(insert(WhatsAppContact).values(org_id=number.org_id, number_id=number.id, remote_jid=jid)
                          .on_conflict_do_nothing(index_elements=["number_id", "remote_jid"]))
    return await session.scalar(select(WhatsAppContact).where(WhatsAppContact.org_id == number.org_id,
        WhatsAppContact.number_id == number.id, WhatsAppContact.remote_jid == jid).with_for_update())


async def own_message(session, settings, contact, message_id, body, now):
    """A message sent from the number itself: the bot's own reply is ignored; a staff reply pauses the bot."""
    recent = await session.scalars(select(WhatsAppTurn).where(WhatsAppTurn.org_id == contact.org_id,
        WhatsAppTurn.contact_id == contact.id, WhatsAppTurn.state.in_(("REPLY_READY", "SENT")),
        WhatsAppTurn.updated_at > now - timedelta(seconds=120)))
    if any(turn.provider_reply_id == message_id or (body is not None and turn.reply_text == body) for turn in recent):
        return "echo"
    contact.bot_paused_until = now + timedelta(seconds=settings.WHATSAPP_STAFF_PAUSE_SECONDS)
    return "staff_pause"


async def collecting_turn(session, contact, settings, now):
    due = now + timedelta(seconds=settings.WHATSAPP_DEBOUNCE_SECONDS)
    for _ in range(2):
        turn = await session.scalar(select(WhatsAppTurn).where(WhatsAppTurn.org_id == contact.org_id,
            WhatsAppTurn.contact_id == contact.id, WhatsAppTurn.state == "PENDING").with_for_update())
        if turn is not None:
            turn.due_at = min(due, turn.created_at + timedelta(seconds=MAX_COLLECT_SECONDS))
            turn.updated_at = now
            return turn
        try:
            async with session.begin_nested():
                turn = WhatsAppTurn(org_id=contact.org_id, number_id=contact.number_id, contact_id=contact.id,
                                    state="PENDING", due_at=due, created_at=now, updated_at=now)
                session.add(turn)
                await session.flush()
            return turn
        except IntegrityError:
            continue  # a concurrent webhook opened the collecting turn first; join it
    raise QuotaError(503, "whatsapp_busy")


async def customer_message(session, settings, number, contact, message_id, kind, body, now):
    stored = await session.scalar(insert(WhatsAppMessage).values(org_id=number.org_id, number_id=number.id,
        contact_id=contact.id, provider_message_id=message_id, kind=kind, text=body)
        .on_conflict_do_nothing(index_elements=["number_id", "provider_message_id"]).returning(WhatsAppMessage.id))
    if stored is None:
        return "duplicate"
    recent = await session.scalar(select(func.count()).select_from(WhatsAppMessage).where(
        WhatsAppMessage.org_id == number.org_id, WhatsAppMessage.contact_id == contact.id,
        WhatsAppMessage.created_at > now - timedelta(hours=1), WhatsAppMessage.kind != "limited"))
    if recent > settings.WHATSAPP_SENDER_MESSAGES_PER_HOUR:
        await session.execute(update(WhatsAppMessage).where(WhatsAppMessage.org_id == number.org_id,
                                                            WhatsAppMessage.id == stored).values(kind="limited"))
        return "sender_limited"
    turn = await collecting_turn(session, contact, settings, now)
    await session.execute(update(WhatsAppMessage).where(WhatsAppMessage.org_id == number.org_id,
                                                        WhatsAppMessage.id == stored).values(turn_id=turn.id))
    return "queued"


STATES = {"open": "connected", "close": "disconnected", "connecting": "pending_qr"}


async def receive(sessions, settings, number_id, payload):
    """Record one webhook; returns per-message outcomes (for tests/logs; never echoed with content)."""
    if not settings.WHATSAPP_ENABLED or not isinstance(payload, dict):
        raise rejected()
    async with sessions() as session:
        number = await verified_number(session, settings, number_id, payload)
        tenant = await issuer_tenant(session, number)
        event = payload.get("event")
        if tenant is None or event not in ("messages.upsert", "connection.update"):
            return []  # no acting owner/admin, or an event Sanad does not use
        await bind_tenant(session, tenant)
        now = await database_now(session)
        outcomes = []
        if event == "connection.update":
            state = STATES.get((payload.get("data") or {}).get("state")) if isinstance(payload.get("data"), dict) else None
            if state and number.status not in ("paused", state):
                await session.execute(update(WhatsAppNumber).where(WhatsAppNumber.org_id == number.org_id,
                    WhatsAppNumber.id == number.id).values(status=state, revision=WhatsAppNumber.revision + 1))
                outcomes.append("status")
        else:
            data = payload.get("data")
            for item in (data if isinstance(data, list) else [data])[:MAX_BATCH]:
                parsed = parse_message(item, now, settings)
                if parsed is None:
                    outcomes.append("ignored")
                    continue
                jid, message_id, from_me, kind, body = parsed
                contact = await contact_for(session, number, jid)
                if from_me:
                    outcomes.append(await own_message(session, settings, contact, message_id, body, now))
                elif number.status == "paused":
                    outcomes.append("paused")  # a paused number records nothing to answer later
                else:
                    outcomes.append(await customer_message(session, settings, number, contact, message_id, kind, body, now))
        await session.commit()
    return outcomes
