"""EXT-04.B: answer and send debounced WhatsApp turns (Celery worker), with SQL leases as the source of truth.

State machine (whatsapp_turns.state):
  PENDING --(due, claimed)--> PROCESSING --(answered)--> REPLY_READY --(sent)--> SENT
  any open state --> SUPPRESSED (number paused, staff took over, acting admin removed) or FAILED (bounded)

Delivery is at-least-once (dispatcher + lease expiry); answering is idempotent through the MR-23 ledger keyed on
the turn ID; sending is at-most-once: a send whose outcome is unknown is never repeated.
"""
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import or_, select, text, update

from db.tenant import bind_tenant
from models.relational import WhatsAppContact, WhatsAppMessage, WhatsAppNumber, WhatsAppTurn
from services.chat_service import AssistantAccess
from services.conversation_scope import ConversationScope
from services.evolution_client import EvolutionClient, SendNotDelivered, SendUnknown
from services.quota_service import QuotaError, QuotaService, database_now
from services.widget_service import issuer_tenant, published_assistant

CHANNEL = "whatsapp"
ROUTE = "whatsapp-chat"
TASK_NAME = "mini_rag.whatsapp_turn"
MAX_MESSAGE = 1000  # same bound as the public widget; a burst is joined and cut, never split into many calls
MEDIA_REPLY = {"en": "Sorry, I can only read text messages. Please type your question.",
               "ar": "عذرًا، أستطيع قراءة الرسائل النصية فقط. من فضلك اكتب سؤالك."}


class WhatsAppAccess(AssistantAccess):
    """Revalidates the number mapping, its acting owner/admin and the published assistant around retrieval/persist."""

    def __init__(self, sessions, tenant, assistant, number_id, scope, stamp):
        super().__init__(sessions, SimpleNamespace(tenant=tenant), assistant, None, scope, stamp)
        self.number_id = number_id

    async def check(self, session, *, lock=False):
        await session.execute(text("RESET ROLE"))
        number = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.id == self.number_id))
        if number is None:
            raise QuotaError(409, "whatsapp_number_changed")
        tenant = await issuer_tenant(session, number, lock=lock)
        if tenant is None or tenant.org_id != self.principal.tenant.org_id:
            raise QuotaError(409, "whatsapp_number_changed")
        await bind_tenant(session, tenant)
        if lock:  # the tenant role may lock its own rows; held until the turn commits
            number = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.org_id == tenant.org_id,
                WhatsAppNumber.id == self.number_id).with_for_update(read=True).execution_options(populate_existing=True))
        if number is None or number.status == "paused" or number.assistant_id != self.assistant.id:
            raise QuotaError(409, "whatsapp_number_changed")
        assistant = await published_assistant(session, tenant.org_id, number.assistant_id, lock=lock)
        if assistant != self.assistant:
            raise QuotaError(409, "replay_context_changed")
        return tenant

    async def tool_scope(self, session):
        raise QuotaError(403, "tool_call_denied")  # catalog tools on WhatsApp are not part of EXT-04.B

    async def mark_used(self, session, tenant):
        pass


@dataclass(frozen=True)
class Lease:
    turn_id: UUID
    org_id: UUID
    token: UUID


def render(request_id, conversation_id, message_id, answer):
    from services.handoff import reply_status
    return {"status": 200, "headers": {"Cache-Control": "no-store"}, "body": {
        "request_id": str(request_id), "conversation_id": str(conversation_id), "message_id": str(message_id),
        "status": reply_status(answer), "answer": answer.answer}}


class TurnProcessor:
    def __init__(self, sessions, settings, *, chat_factory=None, client_factory=EvolutionClient):
        self.sessions, self.settings = sessions, settings
        from services.chat_service import ChatService
        self.chat_factory = chat_factory or (lambda: ChatService(settings, sessions))
        self.client_factory = client_factory

    async def owned(self, session, lease):
        """The turn row, only while this lease still owns it (fencing against a slower duplicate worker)."""
        await session.execute(text("RESET ROLE"))
        now = await database_now(session)
        turn = await session.scalar(select(WhatsAppTurn).where(WhatsAppTurn.org_id == lease.org_id,
            WhatsAppTurn.id == lease.turn_id, WhatsAppTurn.lease_token == lease.token).with_for_update())
        if turn is None or turn.lease_until is None or turn.lease_until <= now:
            return None, now
        return turn, now

    async def finish(self, lease, state, *, error=None, **values):
        async with self.sessions() as session:
            turn, now = await self.owned(session, lease)
            if turn is None:
                return "lease_lost"
            turn.state, turn.error_code, turn.updated_at = state, error, now
            turn.lease_token = turn.lease_until = None
            for name, value in values.items():
                setattr(turn, name, value)
            await session.commit()
        return state.lower()

    async def claim(self, turn_id):
        async with self.sessions() as session:
            await session.execute(text("RESET ROLE"))
            now = await database_now(session)
            turn = await session.scalar(select(WhatsAppTurn).where(WhatsAppTurn.id == turn_id).with_for_update())
            if turn is None:
                return None, "invalid_turn"
            expired = turn.lease_until is None or turn.lease_until <= now
            if turn.state == "REPLY_READY" and turn.lease_until is not None and expired and turn.send_attempts:
                # A worker died after asking Evolution to send: the outcome is unknown, so never send twice.
                turn.state, turn.error_code, turn.lease_until, turn.lease_token = "FAILED", "send_unknown", None, None
                await session.commit()
                return None, "failed"
            due = turn.due_at <= now
            if not ((turn.state in ("PENDING", "REPLY_READY") and due and expired)
                    or (turn.state == "PROCESSING" and expired)):
                return None, "not_claimed"
            contact = await session.scalar(select(WhatsAppContact).where(WhatsAppContact.org_id == turn.org_id,
                WhatsAppContact.id == turn.contact_id).with_for_update())
            if turn.state != "REPLY_READY":
                # One turn per contact at a time keeps the conversation ordered and creates it only once.
                busy = await session.scalar(select(WhatsAppTurn.id).where(WhatsAppTurn.org_id == turn.org_id,
                    WhatsAppTurn.contact_id == contact.id, WhatsAppTurn.id != turn.id,
                    or_(WhatsAppTurn.state == "REPLY_READY",
                        (WhatsAppTurn.state == "PROCESSING") & (WhatsAppTurn.lease_until > now)),
                    WhatsAppTurn.created_at < turn.created_at).limit(1))
                if busy is not None:
                    turn.due_at = now + timedelta(seconds=2)
                    turn.dispatch_until = None
                    await session.commit()
                    return None, "waiting"
                turn.attempts += 1
                if turn.attempts > self.settings.WHATSAPP_MAX_ATTEMPTS:
                    turn.state, turn.error_code, turn.lease_until = "FAILED", "attempts_exhausted", None
                    await session.commit()
                    return None, "failed"
                turn.state = "PROCESSING"
            turn.lease_token = uuid4()
            turn.lease_until = now + timedelta(seconds=self.settings.WHATSAPP_LEASE_SECONDS)
            turn.updated_at = now
            lease = Lease(turn.id, turn.org_id, turn.lease_token)
            await session.commit()
        return lease, "claimed"

    async def context(self, lease):
        """(turn, number, contact, tenant, messages) or a suppression reason."""
        async with self.sessions() as session:
            turn, now = await self.owned(session, lease)
            if turn is None:
                return None, "lease_lost"
            number = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.id == turn.number_id))
            contact = await session.get(WhatsAppContact, turn.contact_id)
            if number is None or number.status == "paused":
                return None, "number_paused"
            if turn.kind != "STAFF" and contact.bot_paused_until is not None and contact.bot_paused_until > now:
                return None, "staff_active"  # a staff reply (EXT-03.B) is sent even while the bot is paused
            tenant = await issuer_tenant(session, number)
            if tenant is None:
                return None, "no_acting_admin"
            messages = (await session.scalars(select(WhatsAppMessage).where(WhatsAppMessage.org_id == turn.org_id,
                WhatsAppMessage.turn_id == turn.id).order_by(WhatsAppMessage.created_at, WhatsAppMessage.id))).all()
            # Plain copies: the ORM rows expire when this read-only transaction ends.
            values = SimpleNamespace(turn_id=turn.id, state=turn.state, reply_text=turn.reply_text, tenant=tenant,
                number=SimpleNamespace(id=number.id, instance_name=number.instance_name, assistant_id=number.assistant_id),
                contact=SimpleNamespace(id=contact.id, remote_jid=contact.remote_jid, conversation_id=contact.conversation_id),
                messages=[SimpleNamespace(kind=m.kind, text=m.text) for m in messages])
            await session.rollback()
        return values, None

    async def answer(self, lease, ctx):
        texts = [m.text for m in ctx.messages if m.kind == "text" and m.text]
        async with self.sessions() as session:
            await session.execute(text("RESET ROLE"))
            await bind_tenant(session, ctx.tenant)
            assistant = await published_assistant(session, ctx.tenant.org_id, ctx.number.assistant_id)
            if assistant is None:
                raise QuotaError(409, "assistant_unavailable")
            if not texts:
                return MEDIA_REPLY.get(assistant.settings.get("language"), MEDIA_REPLY["en"]), None
            from services.chat_admission import knowledge_stamp
            stamp = await knowledge_stamp(session, self.settings, assistant)
        stamp["whatsapp_number"] = str(ctx.number.id)
        message = "\n".join(texts)[:MAX_MESSAGE]
        scope = ConversationScope(ctx.tenant.org_id, "EXTERNAL", ctx.contact.remote_jid, str(ctx.number.id), CHANNEL)
        actor = {"whatsapp_contact": str(ctx.contact.id)}
        quota = QuotaService(self.sessions, self.settings)
        try:
            # The turn ID is the idempotency key: a redelivered turn replays the stored answer, never re-runs it.
            ticket = await quota.reserve(ctx.tenant.org_id, actor, ROUTE, str(ctx.turn_id), {"message": message},
                                         stamp, rate_scope=actor)
            if ticket.replay:
                body = ticket.replay.get("body") or {}
                if ticket.replay.get("status") != 200 or not isinstance(body.get("answer"), str):
                    raise QuotaError(ticket.replay.get("status") or 503, (body.get("error") or {}).get("code") or "unavailable")
                # EXT-03.A: staff own the chat; the message is stored for them and nothing is sent.
                return (None if body.get("status") == "with_staff" else body["answer"]), body.get("conversation_id")
            access = WhatsAppAccess(self.sessions, ctx.tenant, assistant, ctx.number.id, scope, stamp)
            request = SimpleNamespace(conversation_id=ctx.contact.conversation_id, message=message)
            try:
                conversation_id, _, result = await self.chat_factory()._answer(ctx.tenant, assistant, scope, access,
                    request, ticket, render=render, public=True)
            except QuotaError as error:
                if not ticket.completed:
                    await ticket.fail(error.status_code, error.code)
                raise
            except Exception:
                if not ticket.completed:
                    await ticket.fail()
                raise
            return (None if getattr(result, "handoff", None) == "with_staff" else result.answer), str(conversation_id)
        finally:
            await quota.close()

    async def send(self, lease, ctx, reply):
        async with self.sessions() as session:
            turn, now = await self.owned(session, lease)
            if turn is None:
                return "lease_lost"
            contact = await session.get(WhatsAppContact, turn.contact_id, populate_existing=True)
            number = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.id == turn.number_id))
            # Late suppression: staff took over or the number was paused while the answer was generated.
            if number is None or number.status == "paused" or (turn.kind != "STAFF" and contact.bot_paused_until
                                                                and contact.bot_paused_until > now):
                turn.state, turn.error_code, turn.lease_token, turn.lease_until = "SUPPRESSED", "staff_active", None, None
                await session.commit()
                return "suppressed"
            turn.send_attempts += 1
            attempt = turn.send_attempts
            await session.commit()  # recorded before the call: a crash during it is treated as an unknown send
        try:
            provider_id = await self.client_factory(self.settings).send_text(ctx.number.instance_name,
                ctx.contact.remote_jid, reply, self.settings.WHATSAPP_REPLY_DELAY_MS)
        except SendNotDelivered:
            if attempt >= self.settings.WHATSAPP_MAX_ATTEMPTS:
                return await self.finish(lease, "FAILED", error="send_failed")
            async with self.sessions() as session:
                turn, now = await self.owned(session, lease)
                if turn is None:
                    return "lease_lost"
                turn.due_at, turn.dispatch_until = now + timedelta(seconds=5 * attempt), None
                turn.lease_token = turn.lease_until = None
                await session.commit()
            return "send_retry"
        except (SendUnknown, QuotaError):
            return await self.finish(lease, "FAILED", error="send_unknown")
        return await self.finish(lease, "SENT", provider_reply_id=provider_id)

    async def run(self, turn_id):
        try:
            key = UUID(str(turn_id))
        except ValueError:
            return "invalid_turn"
        lease, outcome = await self.claim(key)
        if lease is None:
            return outcome
        ctx, reason = await self.context(lease)
        if ctx is None:
            return "lease_lost" if reason == "lease_lost" else await self.finish(lease, "SUPPRESSED", error=reason)
        reply = ctx.reply_text
        if ctx.state != "REPLY_READY":
            try:
                reply, conversation_id = await self.answer(lease, ctx)
            except QuotaError as error:
                if error.code == "request_pending":
                    return "pending"  # another delivery is still answering; the lease expiry retries later
                return await self.finish(lease, "FAILED", error=error.code[:64])
            if reply is None and conversation_id is not None:
                await self.link_conversation(lease, conversation_id)
                return await self.finish(lease, "SUPPRESSED", error="with_staff")
            reply = (reply or "").strip()[:4096]
            if not reply:
                return await self.finish(lease, "FAILED", error="empty_answer")
            async with self.sessions() as session:
                turn, now = await self.owned(session, lease)
                if turn is None:
                    return "lease_lost"
                turn.state, turn.reply_text, turn.updated_at = "REPLY_READY", reply, now
                if conversation_id is not None:
                    await session.execute(update(WhatsAppContact).where(WhatsAppContact.org_id == turn.org_id,
                        WhatsAppContact.id == turn.contact_id).values(conversation_id=UUID(str(conversation_id))))
                await session.commit()
        return await self.send(lease, ctx, reply)


    async def link_conversation(self, lease, conversation_id):
        async with self.sessions() as session:
            turn, _ = await self.owned(session, lease)
            if turn is not None:
                await session.execute(update(WhatsAppContact).where(WhatsAppContact.org_id == turn.org_id,
                    WhatsAppContact.id == turn.contact_id).values(conversation_id=UUID(str(conversation_id))))
                await session.commit()


class TurnDispatcher:
    """Publishes due turns to Celery. A short dispatch lease limits duplicates; worker leases fence them."""

    def __init__(self, sessions, queue, *, dispatch_seconds=30):
        self.sessions, self.queue, self.dispatch_seconds = sessions, queue, dispatch_seconds
        self.failed = 0

    async def tick(self, limit=20):
        async with self.sessions() as session:
            await session.execute(text("RESET ROLE"))
            now = await database_now(session)
            turns = (await session.scalars(select(WhatsAppTurn).where(
                or_(WhatsAppTurn.state.in_(("PENDING", "REPLY_READY")) & (WhatsAppTurn.due_at <= now),
                    (WhatsAppTurn.state == "PROCESSING") & (WhatsAppTurn.lease_until <= now)),
                or_(WhatsAppTurn.dispatch_until.is_(None), WhatsAppTurn.dispatch_until <= now))
                .order_by(WhatsAppTurn.due_at).limit(limit).with_for_update(skip_locked=True))).all()
            for turn in turns:
                turn.dispatch_until = now + timedelta(seconds=self.dispatch_seconds)
            ids = [str(turn.id) for turn in turns]
            await session.commit()
        delivered = 0
        for turn_id in ids:
            try:
                await self.queue.publish_whatsapp(turn_id)
                delivered += 1
            except Exception:
                self.failed += 1  # the dispatch lease expires and the turn is published again
        return delivered


async def execute_turn(turn_id):
    """Celery entry point: full application settings, own connection pool."""
    from db.session import postgres_pool
    from helpers.config import get_settings
    settings = get_settings()
    async with postgres_pool(settings.DATABASE_URL) as sessions:
        return await TurnProcessor(sessions, settings).run(turn_id)
