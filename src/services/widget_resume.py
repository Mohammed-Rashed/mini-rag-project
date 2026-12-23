"""EXT-09.D: the bubble continues its conversation after a page change in the same browser tab.

The hosted iframe keeps a resume key in its own sessionStorage (the customer's page cannot read it) and exchanges it
here for a fresh short-lived session token and the messages the visitor already saw. The key opens only its own
conversation, only for the same widget and website, and only until the session's fixed deadline. It does not rotate:
a lost response or a quick second page change must not lose the chat.

The key proves "this tab had this chat", not who is sitting at the device. So a conversation in which a customer was
signed in (EXT-09.C) reopens only with a fresh assertion for that same customer.
"""
from sqlalchemy import func, select, update

from models.relational import Message, WidgetConfig, WidgetSession
from repositories.conversation_repository import ConversationRepository
from services.conversation_scope import bind_conversation
from services.conversation_service import GREETING
from services.message_feedback import feedback_for, is_notice
from services.widget_service import (WidgetError, guest_sources, prove_customer, public_config, resolve_session, rotate)

HISTORY_LIMIT = 100  # the newest messages; WIDGET_MAX_TURNS_PER_SESSION keeps a default session well below this


async def resume_session(sessions, settings, public_id, origin, key, *, assertion=None):
    from services.customer_verification import was_verified
    async with sessions() as session:
        principal, assistant = await resolve_session(session, key, lock=True, resume=True)
        if (principal.public_id, principal.parent_origin) != (public_id, origin):
            raise WidgetError(401, "invalid_session")
        await bind_conversation(session, principal.tenant, principal.scope)
        conversation = await ConversationRepository(session, principal.scope).get(principal.conversation_id, assistant.id)
        if conversation is None:  # the widget now uses another assistant
            raise WidgetError(401, "invalid_session")
        verified_for = None
        if assertion is not None:
            verified_for = await prove_customer(session, settings, principal, assertion)
        elif await was_verified(session, principal.scope, principal.conversation_id):
            raise WidgetError(403, "customer_verification_required")
        widget = await session.get(WidgetConfig, principal.widget_id)
        result = {"config": public_config(widget, assistant), "handoff": conversation.handoff_state,
                  "verified_for": verified_for, "messages": await seen_messages(session, principal),
                  **await rotate(session, settings, principal)}
        await session.commit()
    return result


async def seen_messages(session, principal):
    """This visitor's conversation as the bubble showed it, oldest first: no excerpts, usage or staff identity."""
    org_id = principal.tenant.org_id
    rows = (await session.execute(select(Message, is_notice().label("notice")).where(Message.org_id == org_id,
        Message.conversation_id == principal.conversation_id, Message.status == "COMPLETED")
        .order_by(Message.sequence.desc()).limit(HISTORY_LIMIT))).all()
    ratings = await feedback_for(session, org_id, [message.id for message, _ in rows if message.role == "assistant"])
    result = []
    for message, notice in reversed(rows):
        item = {"id": str(message.id), "sequence": message.sequence, "role": message.role, "text": message.text}
        if message.role == "assistant":
            item["status"] = ("handed_off" if notice else "answer_not_found" if message.outcome == "not_found" else "answered")
            item["sources"] = guest_sources(((s["file_name"], s.get("page")) for s in message.sources), principal.citations)
            item["rateable"] = not notice and message.outcome != GREETING
            item["rating"] = ratings[message.id]["rating"] if message.id in ratings else None
        result.append(item)
    return result


async def end_session(sessions, key):
    """The visitor started over: neither this key nor the current token opens the conversation again."""
    async with sessions() as session:
        principal, _ = await resolve_session(session, key, lock=True, resume=True)
        await session.execute(update(WidgetSession).where(WidgetSession.org_id == principal.tenant.org_id,
            WidgetSession.id == principal.session_id).values(revoked_at=func.now()))
        await session.commit()
    return {"ended": True}
