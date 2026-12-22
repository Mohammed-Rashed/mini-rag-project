"""EXT-07.A: a widget visitor rates one assistant answer in its own conversation.

The conversation comes only from the session token. Ratings and comments are shown to staff in history and the
inbox; they are never logged, metered or sent to a model."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert

from models.relational import ConversationHandoffEvent, Message, MessageFeedback
from services.conversation_service import GREETING

MAX_COMMENT = 300


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message_id: UUID
    rating: Literal["up", "down"]
    reason: Literal["wrong", "not_answered", "unclear", "other"] | None = None
    comment: str | None = Field(default=None, max_length=MAX_COMMENT, pattern=r"^[^\x00]*$")

    @model_validator(mode="after")
    def details_explain_a_down_rating(self):
        self.comment = self.comment or None
        if self.rating == "up" and (self.reason or self.comment):
            raise ValueError("Only a down rating carries a reason or comment")
        return self


def is_notice():
    """A handoff notice is stored as an assistant message in the same transaction as its handoff event, so both
    carry the same database timestamp. Notices are not answers and are not rated."""
    return exists().where(ConversationHandoffEvent.org_id == Message.org_id,
        ConversationHandoffEvent.conversation_id == Message.conversation_id,
        ConversationHandoffEvent.to_state == "waiting_for_staff",
        ConversationHandoffEvent.created_at == Message.created_at)


async def rate_message(sessions, token, body):
    """Store or replace the visitor's rating. Sending the same rating again changes nothing visible."""
    from services.conversation_scope import bind_conversation
    from services.widget_service import WidgetError, resolve_session
    async with sessions() as session:
        principal, _ = await resolve_session(session, token)
        await bind_conversation(session, principal.tenant, principal.scope)
        found = await session.scalar(select(Message.id).where(Message.org_id == principal.tenant.org_id,
            Message.conversation_id == principal.conversation_id, Message.id == body.message_id,
            Message.role == "assistant", Message.status == "COMPLETED", ~is_notice(),
            Message.outcome.is_distinct_from(GREETING)))
        if found is None:  # one answer for staff, notice, greeting, foreign and unknown messages
            raise WidgetError(404, "message_not_found")
        values = {"rating": body.rating, "reason": body.reason, "comment": body.comment, "updated_at": func.now()}
        await session.execute(insert(MessageFeedback).values(message_id=found, org_id=principal.tenant.org_id,
            conversation_id=principal.conversation_id, channel=principal.scope.channel, **values)
            .on_conflict_do_update(index_elements=["message_id"], set_=values))
        await session.commit()
    return {"message_id": str(found), "rating": body.rating}


async def feedback_for(session, org_id, message_ids):
    """Ratings by message ID, inside a transaction the caller already authorized and bound."""
    if not message_ids:
        return {}
    rows = await session.scalars(select(MessageFeedback).where(MessageFeedback.org_id == org_id,
                                                               MessageFeedback.message_id.in_(message_ids)))
    return {row.message_id: {"rating": row.rating, "reason": row.reason, "comment": row.comment} for row in rows}
