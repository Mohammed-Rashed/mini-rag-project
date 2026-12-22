"""EXT-03.B: minimal staff queue — list, claim, assign, reply, resume/close.

Authorization on every action: the caller is an OWNER/ADMIN/AGENT member (route dependency); an AGENT only sees
and acts on conversations that are unassigned or assigned to them; assignment to others is OWNER/ADMIN only and
the assignee must be a current OWNER/ADMIN/AGENT member. Reads use the org-wide read-only history policy; every
write runs under the conversation's own actor scope (the dedicated staff-write path), so actor RLS is never
relaxed and no same-org user can rewrite messages: staff only append new `staff` messages.
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from db.tenant import bind_tenant
from models.relational import (Conversation, Membership, Message, StaffPreference, WhatsAppContact, WhatsAppNumber,
    WhatsAppTurn)
from services.auth import Role
from services.handoff import WITH_STAFF, transition

STAFF_ROLES = ("OWNER", "ADMIN", "AGENT")
REPLY_CHANNELS = ("widget", "whatsapp")  # channels a staff reply can reach; API integrators poll nothing yet
MAX_REPLY = 2000
MAX_ALERTS = 50  # per kind and poll


def is_manager(tenant):
    return tenant.role in (Role.OWNER, Role.ADMIN)


def visible_to(tenant):
    """SQL filter: what this caller may see in the inbox."""
    clause = Conversation.channel != "dashboard"
    if not is_manager(tenant):
        clause = clause & or_(Conversation.assigned_user_id.is_(None), Conversation.assigned_user_id == tenant.user_id)
    return clause


def check_holder(tenant, conversation):
    if not is_manager(tenant) and conversation.assigned_user_id not in (None, tenant.user_id):
        raise HTTPException(404, "Conversation not found")  # another agent's conversation is not disclosed


def handoff_view(value, tenant):
    return {"state": value.handoff_state, "revision": value.handoff_revision, "reason": value.handoff_reason,
            "at": value.handoff_at, "assigned_user_id": value.assigned_user_id,
            "assigned_to_me": value.assigned_user_id == tenant.user_id}


async def read_scope(session, tenant):
    await bind_tenant(session, tenant)
    await session.execute(text("SELECT set_config('mini_rag.history_reader', 'on', true)"))


async def locate(session, tenant, conversation_id):
    """Find the conversation with the org-wide reader, then lock it under its own actor scope for writing."""
    from services.conversation_scope import ConversationScope, bind_conversation
    await read_scope(session, tenant)
    found = (await session.execute(select(Conversation.actor_kind, Conversation.actor_id, Conversation.integration_id,
        Conversation.channel).where(Conversation.org_id == tenant.org_id, Conversation.id == conversation_id))).first()
    await session.execute(text("SELECT set_config('mini_rag.history_reader', '', true)"))
    if found is None:
        raise HTTPException(404, "Conversation not found")
    if found.channel == "dashboard":
        raise HTTPException(409, "Playground conversations are never handed off")
    await bind_conversation(session, tenant, ConversationScope(tenant.org_id, *found))
    value = await session.scalar(select(Conversation).where(Conversation.org_id == tenant.org_id,
        Conversation.id == conversation_id).with_for_update().execution_options(populate_existing=True))
    if value is None:
        raise HTTPException(404, "Conversation not found")
    check_holder(tenant, value)
    return value


def overdue_clause(cutoff):
    """EXT-03.D: waiting for staff longer than the org's threshold (no staff has taken it yet)."""
    return (Conversation.handoff_state == "waiting_for_staff") & (Conversation.handoff_at <= cutoff)


def is_overdue(value, cutoff):
    return value.handoff_state == "waiting_for_staff" and value.handoff_at is not None and value.handoff_at <= cutoff


def expect(value, revision):
    if value.handoff_revision != revision:
        raise HTTPException(409, "Conversation handoff changed; reload before retrying")


async def finish(session, tenant, value):
    result = {"id": value.id, "handoff": handoff_view(value, tenant)}
    await session.commit()
    return result


class StaffInbox:
    def __init__(self, session, tenant):
        self.session, self.tenant = session, tenant

    async def page(self, page, size, *, state=None):
        from services.history_service import HistoryService
        if state is not None and state not in WITH_STAFF + ("closed", "bot"):
            raise HTTPException(422, "Unknown handoff state")
        await read_scope(self.session, self.tenant)
        history = HistoryService(self.session, self.tenant)
        from services.support_hours import load, overdue_minutes
        query = history._query().where(visible_to(self.tenant),
            Conversation.handoff_state.in_((state,) if state else WITH_STAFF))
        total = await self.session.scalar(select(func.count()).select_from(
            query.with_only_columns(Conversation.id).subquery()))
        now = await self.session.scalar(select(func.now()))
        cutoff = now - timedelta(minutes=overdue_minutes(await load(self.session, self.tenant.org_id)))
        overdue = overdue_clause(cutoff)
        # EXT-03.D: overdue first, then oldest waiting first: the queue is served in order.
        rows = (await self.session.execute(query.order_by(case((overdue, 0), else_=1),
            Conversation.handoff_at.asc().nulls_last(), Conversation.id).offset((page - 1) * size).limit(size))).all()
        items = [{**history._item(row), "handoff": {**handoff_view(row[0], self.tenant),
                  "overdue": is_overdue(row[0], cutoff)}} for row in rows]
        await self.session.rollback()
        return items, total

    async def summary(self):
        from services.support_hours import load, mark_present, overdue_minutes
        # EXT-03.D: the dashboard polls this, so it also says "a staff member is here" for the away message.
        await mark_present(self.session, self.tenant)
        await read_scope(self.session, self.tenant)
        base = select(func.count()).select_from(Conversation).where(Conversation.org_id == self.tenant.org_id,
                                                                     visible_to(self.tenant))
        waiting = await self.session.scalar(base.where(Conversation.handoff_state == "waiting_for_staff"))
        mine = await self.session.scalar(base.where(Conversation.handoff_state == "staff",
                                                     Conversation.assigned_user_id == self.tenant.user_id))
        now = await self.session.scalar(select(func.now()))
        cutoff = now - timedelta(minutes=overdue_minutes(await load(self.session, self.tenant.org_id)))
        overdue = await self.session.scalar(base.where(overdue_clause(cutoff)))
        alerts = await self.alerts(cutoff)
        await self.session.rollback()
        return {"waiting": waiting, "mine": mine, "overdue": overdue, "alerts": alerts}

    async def alerts(self, cutoff):
        """EXT-03.F: current events with a stable key, so a client alerts once per event, not once per poll.
        IDs only: customer text never leaves the inbox through a notification."""
        scope = (Conversation.org_id == self.tenant.org_id, visible_to(self.tenant), Conversation.handoff_at.is_not(None))
        async def queued(kind, *clauses):
            rows = await self.session.execute(select(Conversation.id, Conversation.handoff_at).where(*scope, *clauses)
                .order_by(Conversation.handoff_at.desc(), Conversation.id).limit(MAX_ALERTS))
            return [{"key": f"{kind}:{id}:{int(at.timestamp() * 1000)}", "kind": kind, "conversation_id": id}
                    for id, at in rows]
        result = await queued("waiting", Conversation.handoff_state == "waiting_for_staff")
        result += await queued("overdue", overdue_clause(cutoff))
        # Only messages after the last state change: claiming a conversation does not announce its old messages.
        latest = func.max(Message.sequence)
        rows = await self.session.execute(select(Conversation.id, latest).join(Message,
            (Message.org_id == Conversation.org_id) & (Message.conversation_id == Conversation.id)).where(*scope,
                Conversation.handoff_state.in_(WITH_STAFF), Conversation.assigned_user_id == self.tenant.user_id,
                Message.role == "user", Message.created_at > Conversation.handoff_at)
            .group_by(Conversation.id).order_by(func.max(Message.created_at).desc(), Conversation.id).limit(MAX_ALERTS))
        return result + [{"key": f"message:{id}:{sequence}", "kind": "message", "conversation_id": id}
                         for id, sequence in rows]

    async def preferences(self):
        await bind_tenant(self.session, self.tenant)
        row = await self.session.scalar(select(StaffPreference).where(StaffPreference.org_id == self.tenant.org_id,
                                                                      StaffPreference.user_id == self.tenant.user_id))
        return {"browser": bool(row and row.notify_browser), "sound": bool(row and row.notify_sound)}

    async def save_preferences(self, browser, sound):
        await bind_tenant(self.session, self.tenant)
        values = {"notify_browser": browser, "notify_sound": sound, "updated_at": func.now()}
        await self.session.execute(insert(StaffPreference).values(org_id=self.tenant.org_id,
            user_id=self.tenant.user_id, **values).on_conflict_do_update(index_elements=["org_id", "user_id"], set_=values))
        await self.session.commit()
        return {"browser": browser, "sound": sound}

    async def detail(self, conversation_id, after, size):
        from services.history_service import HistoryService
        await read_scope(self.session, self.tenant)
        value = await self.session.scalar(select(Conversation).where(Conversation.org_id == self.tenant.org_id,
            Conversation.id == conversation_id, visible_to(self.tenant)))
        if value is None:
            raise HTTPException(404, "Conversation not found")
        result = await HistoryService(self.session, self.tenant).detail(conversation_id, after, size, bound=True)
        result["handoff"] = handoff_view(value, self.tenant)
        await self.session.rollback()
        return result

    async def claim(self, conversation_id, expected_revision):
        value = await locate(self.session, self.tenant, conversation_id)
        expect(value, expected_revision)
        if value.assigned_user_id not in (None, self.tenant.user_id):
            raise HTTPException(409, "Conversation is assigned to someone else")
        if value.handoff_state == "closed":
            raise HTTPException(409, "Closed conversations are not claimed")
        transition(self.session, value, "staff", "claimed", actor_user_id=self.tenant.user_id, assigned=self.tenant.user_id)
        return await finish(self.session, self.tenant, value)

    async def assign(self, conversation_id, expected_revision, user_id):
        self.tenant.require(Role.OWNER, Role.ADMIN)
        if user_id is not None:
            # Checked before the tenant role is bound, like every membership lookup; held until commit.
            role = await self.session.scalar(select(Membership.role).where(Membership.org_id == self.tenant.org_id,
                Membership.user_id == user_id).with_for_update(read=True))
            if role not in STAFF_ROLES:
                raise HTTPException(422, "Assignee must be an owner, admin or support agent")
        value = await locate(self.session, self.tenant, conversation_id)
        expect(value, expected_revision)
        if value.handoff_state not in WITH_STAFF:
            raise HTTPException(409, "Only conversations with staff are assigned")
        transition(self.session, value, value.handoff_state, "assigned", actor_user_id=self.tenant.user_id, assigned=user_id)
        return await finish(self.session, self.tenant, value)

    async def move(self, conversation_id, expected_revision, state):
        value = await locate(self.session, self.tenant, conversation_id)
        expect(value, expected_revision)
        allowed = {"waiting_for_staff": ("staff",), "bot": WITH_STAFF, "closed": WITH_STAFF}
        if value.handoff_state not in allowed.get(state, ()):
            raise HTTPException(409, "This handoff change is not allowed from the current state")
        if not is_manager(self.tenant) and value.assigned_user_id != self.tenant.user_id:
            raise HTTPException(409, "Claim the conversation first")
        reason = {"waiting_for_staff": "released", "bot": "resumed", "closed": "closed"}[state]
        transition(self.session, value, state, reason, actor_user_id=self.tenant.user_id, assigned=None)
        return await finish(self.session, self.tenant, value)

    async def reply(self, conversation_id, expected_revision, body):
        if not isinstance(body, str) or not body.strip() or len(body) > MAX_REPLY or "\x00" in body:
            raise HTTPException(422, "Invalid reply")
        value = await locate(self.session, self.tenant, conversation_id)
        expect(value, expected_revision)
        if value.channel not in REPLY_CHANNELS:
            raise HTTPException(409, "Staff replies are not delivered on this channel")
        if value.handoff_state not in WITH_STAFF:
            raise HTTPException(409, "Take over the conversation before replying")
        if value.assigned_user_id is None:  # replying from the queue claims the conversation
            transition(self.session, value, "staff", "claimed", actor_user_id=self.tenant.user_id,
                       assigned=self.tenant.user_id)
        elif value.assigned_user_id != self.tenant.user_id:
            raise HTTPException(409, "Conversation is assigned to someone else")
        elif not transition(self.session, value, "staff", "claimed", actor_user_id=self.tenant.user_id):
            value.handoff_revision += 1  # a reply also bumps the revision: a double submit gets 409, not a resend
        if value.channel == "whatsapp":
            await self.queue_whatsapp(value, body.strip())
        message = Message(org_id=value.org_id, conversation_id=value.id, sequence=value.next_sequence, role="staff",
            text=body.strip(), sources=[], status="COMPLETED", tool_results=[], author_user_id=self.tenant.user_id)
        self.session.add(message)
        value.next_sequence += 1
        value.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        result = {"id": value.id, "message_id": message.id, "sequence": message.sequence,
                  "handoff": handoff_view(value, self.tenant)}
        await self.session.commit()
        return result

    async def queue_whatsapp(self, value, body):
        """Hand the reply to the existing fenced WhatsApp send path (dispatcher -> worker -> Evolution)."""
        from uuid import UUID
        try:
            number_id = UUID(value.integration_id)
        except ValueError:
            raise HTTPException(409, "WhatsApp number unavailable")
        number = await self.session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.org_id == value.org_id,
            WhatsAppNumber.id == number_id))
        contact = await self.session.scalar(select(WhatsAppContact).where(WhatsAppContact.org_id == value.org_id,
            WhatsAppContact.number_id == number_id, WhatsAppContact.remote_jid == value.actor_id))
        if number is None or number.status == "paused" or contact is None:
            raise HTTPException(409, "WhatsApp number unavailable")
        self.session.add(WhatsAppTurn(org_id=value.org_id, number_id=number.id, contact_id=contact.id, kind="STAFF",
            state="REPLY_READY", reply_text=body[:4096], due_at=datetime.now(timezone.utc)))


async def widget_staff_messages(sessions, token, after):
    """EXT-03.B: the widget polls for staff replies in its own conversation while it is with staff."""
    from services.conversation_scope import bind_conversation
    from services.widget_service import resolve_session
    async with sessions() as session:
        principal, _ = await resolve_session(session, token)
        await bind_conversation(session, principal.tenant, principal.scope)
        value = await session.scalar(select(Conversation).where(Conversation.org_id == principal.tenant.org_id,
            Conversation.id == principal.conversation_id))
        if value is None:
            return {"handoff": "bot", "messages": []}
        rows = (await session.scalars(select(Message).where(Message.org_id == value.org_id,
            Message.conversation_id == value.id, Message.role == "staff", Message.sequence > after)
            .order_by(Message.sequence).limit(20))).all()
        result = {"handoff": value.handoff_state, "messages": [{"id": str(m.id), "sequence": m.sequence,
                  "text": m.text, "created_at": m.created_at.isoformat()} for m in rows]}
        await session.rollback()
        return result
