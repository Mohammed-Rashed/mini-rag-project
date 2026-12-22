"""Org-wide, read-only conversation history for owners/admins (MR-31).

Reads run as mini_rag_tenant in a READ ONLY transaction with the history_reader GUC,
so the database, not only this code, limits them to the caller's organization and
forbids writes. Source excerpts are never returned here; only file names and pages.
"""
from datetime import timezone
from fastapi import HTTPException
import sqlalchemy as sa
from sqlalchemy import func, select, text

from db.tenant import bind_tenant
from models.relational import ApiKey, Assistant, Conversation, Message, WidgetSession
from services.auth import Role
from services.message_feedback import feedback_for

CHANNELS = ("dashboard", "api", "widget", "whatsapp")
HANDOFF_FILTERS = ("bot", "waiting_for_staff", "staff", "closed")
PREVIEW_CHARS = 160


async def bind_reader(session, tenant):
    tenant.require(Role.OWNER, Role.ADMIN)
    # Switching an open transaction to READ ONLY is always allowed; any write now fails.
    await session.execute(text("SET TRANSACTION READ ONLY"))
    await bind_tenant(session, tenant)
    await session.execute(text("SELECT set_config('mini_rag.history_reader', 'on', true)"))


def utc(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def public_sources(sources):
    seen, result = set(), []
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict) or not isinstance(source.get("file_name"), str):
            continue
        page = source.get("page") if type(source.get("page")) is int else None
        key = (source["file_name"], page)
        if key not in seen:
            seen.add(key)
            result.append({"file_name": source["file_name"], "page": page})
    return result


class HistoryService:
    def __init__(self, session, tenant):
        self.session, self.tenant = session, tenant

    def _query(self):
        org = self.tenant.org_id
        preview = (select(func.left(Message.text, PREVIEW_CHARS))
            .where(Message.org_id == Conversation.org_id, Message.conversation_id == Conversation.id,
                   Message.role == "user").order_by(Message.sequence).limit(1)
            .correlate(Conversation).scalar_subquery())
        failed = (select(func.count()).select_from(Message)
            .where(Message.org_id == Conversation.org_id, Message.conversation_id == Conversation.id,
                   Message.role == "assistant", Message.status == "FAILED")
            .correlate(Conversation).scalar_subquery())
        key_name = (select(ApiKey.name).where(ApiKey.org_id == Conversation.org_id,
                sa.cast(ApiKey.id, sa.String) == Conversation.integration_id, Conversation.channel == "api")
            .correlate(Conversation).scalar_subquery())
        origin = (select(WidgetSession.parent_origin).where(WidgetSession.org_id == Conversation.org_id,
                WidgetSession.conversation_id == Conversation.id, Conversation.channel == "widget")
            .order_by(WidgetSession.created_at).limit(1).correlate(Conversation).scalar_subquery())
        return (select(Conversation, Assistant.name, Assistant.status, preview.label("preview"),
                       failed.label("failed"), func.coalesce(key_name, origin).label("source"))
            .join(Assistant, (Assistant.org_id == Conversation.org_id) & (Assistant.id == Conversation.assistant_id))
            .where(Conversation.org_id == org))

    @staticmethod
    def _item(row):
        value, name, status, preview, failed, source = row
        return {"id": value.id, "assistant_id": value.assistant_id, "assistant_name": name,
            "assistant_status": status, "channel": value.channel, "actor_kind": value.actor_kind,
            "actor_id": value.actor_id, "source": source, "message_count": value.next_sequence - 1,
            "failed_replies": failed or 0, "preview": preview, "created_at": value.created_at,
            "updated_at": value.updated_at,
            # EXT-03.A: who answers now; the revision guards staff changes against concurrent edits.
            "handoff": {"state": value.handoff_state, "revision": value.handoff_revision,
                        "reason": value.handoff_reason, "at": value.handoff_at}}

    async def page(self, page, size, *, assistant_id=None, channel=None, since=None, until=None, handoff=None):
        since, until = utc(since), utc(until)
        if since and until and since > until:
            raise HTTPException(422, "since must not be after until")
        if channel is not None and channel not in CHANNELS:
            raise HTTPException(422, "Unknown channel")
        if handoff is not None and handoff not in HANDOFF_FILTERS:
            raise HTTPException(422, "Unknown handoff state")
        await bind_reader(self.session, self.tenant)
        query = self._query()
        if assistant_id is not None:
            query = query.where(Conversation.assistant_id == assistant_id)
        if channel is not None:
            query = query.where(Conversation.channel == channel)
        if handoff is not None:
            query = query.where(Conversation.handoff_state == handoff)
        if since is not None:
            query = query.where(Conversation.updated_at >= since)
        if until is not None:
            query = query.where(Conversation.updated_at < until)
        total = await self.session.scalar(select(func.count()).select_from(
            query.with_only_columns(Conversation.id).subquery()))
        rows = (await self.session.execute(query.order_by(Conversation.updated_at.desc(), Conversation.id.desc())
            .offset((page - 1) * size).limit(size))).all()
        return [self._item(row) for row in rows], total

    async def detail(self, conversation_id, after, size, *, bound=False):
        if not bound:  # EXT-03.B: the staff inbox binds its own reader after its own authorization
            await bind_reader(self.session, self.tenant)
        row = (await self.session.execute(self._query().where(Conversation.id == conversation_id))).first()
        if row is None:
            raise HTTPException(404, "Conversation not found")
        messages = list(await self.session.scalars(select(Message).where(Message.org_id == self.tenant.org_id,
            Message.conversation_id == conversation_id, Message.sequence > after)
            .order_by(Message.sequence).limit(size + 1)))
        more = len(messages) > size
        messages = messages[:size]
        ratings = await feedback_for(self.session, self.tenant.org_id, [m.id for m in messages if m.role == "assistant"])
        return {**self._item(row), "messages": [{"id": m.id, "sequence": m.sequence, "role": m.role,
                "text": m.text, "status": m.status, "created_at": m.created_at,
                "sources": public_sources(m.sources),"tool_results":m.tool_results,
                "author_user_id": m.author_user_id, "feedback": ratings.get(m.id)} for m in messages],
            "has_more": more, "next_after": messages[-1].sequence if more else None}


async def move_conversation(session, tenant, conversation_id, to_state, expected_revision):
    """EXT-03.A staff path: OWNER/ADMIN change who answers, through the EXT-03.B staff-write path."""
    from services.handoff import staff_transition
    from services.staff_inbox import finish, locate
    tenant.require(Role.OWNER, Role.ADMIN)
    value = await locate(session, tenant, conversation_id)
    staff_transition(session, value, to_state, expected_revision, tenant.user_id)
    result = await finish(session, tenant, value)
    return {"id": result["id"], "handoff": {k: result["handoff"][k] for k in ("state", "revision", "reason", "at")}}
