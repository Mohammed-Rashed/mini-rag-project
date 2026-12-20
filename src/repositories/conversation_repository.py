from sqlalchemy import func, select
from models.relational import Assistant, Conversation, KnowledgeBase, Message


class ConversationRepository:
    def __init__(self, session, scope):
        self.session, self.scope = session, scope

    def visible(self):
        return (select(Conversation).join(Assistant,
            (Assistant.org_id == Conversation.org_id) & (Assistant.id == Conversation.assistant_id))
            .join(KnowledgeBase, (KnowledgeBase.org_id == Assistant.org_id) & (KnowledgeBase.id == Assistant.kb_id))
            .where(Conversation.org_id == self.scope.org_id, Assistant.status != "ARCHIVED", KnowledgeBase.status == "ACTIVE",
                *[getattr(Conversation, key) == getattr(self.scope, key) for key in
                  ("actor_kind", "actor_id", "integration_id", "channel")]))

    async def get(self, conversation_id, assistant_id=None, *, lock=False):
        query = self.visible().where(Conversation.id == conversation_id)
        if assistant_id is not None:
            query = query.where(Conversation.assistant_id == assistant_id)
        if lock:
            query = query.with_for_update(of=Conversation)
        return await self.session.scalar(query)

    async def page(self, page, size, assistant_id=None):
        query = self.visible()
        if assistant_id is not None:
            query = query.where(Conversation.assistant_id == assistant_id)
        count = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        items = await self.session.scalars(query.order_by(Conversation.created_at.desc(), Conversation.id.desc())
                                         .offset((page - 1) * size).limit(size))
        return list(items), (count + size - 1) // size

    async def messages(self, conversation_id, after, size):
        rows = await self.session.scalars(select(Message).where(Message.org_id == self.scope.org_id,
            Message.conversation_id == conversation_id, Message.sequence > after)
            .order_by(Message.sequence).limit(size + 1))
        values = list(rows)
        return values[:size], len(values) > size

    async def history(self, conversation_id, count, characters):
        # Fetch only bounded text, never full source envelopes or arbitrarily long replies.
        return (await self.session.execute(select(Message.role, func.right(Message.text, characters))
            .where(Message.org_id == self.scope.org_id, Message.conversation_id == conversation_id,
                   Message.status == "COMPLETED").order_by(Message.sequence.desc()).limit(count))).all()
