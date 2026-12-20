from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from models.relational import Assistant, KnowledgeBase


class AssistantRepository:
    def __init__(self, session, org_id):
        self.session, self.org_id = session, org_id

    def visible(self):
        return (select(Assistant).join(KnowledgeBase,
            (KnowledgeBase.org_id == Assistant.org_id) & (KnowledgeBase.id == Assistant.kb_id))
            .where(Assistant.org_id == self.org_id, Assistant.status != "ARCHIVED",
                   KnowledgeBase.status == "ACTIVE"))

    async def get(self, assistant_id, *, lock=False):
        query = self.visible().where(Assistant.id == assistant_id)
        if lock:
            query = query.with_for_update(of=Assistant)
        return await self.session.scalar(query)

    async def page(self, page, size, *, kb_id=None, status=None):
        query = self.visible()
        if kb_id is not None:
            query = query.where(Assistant.kb_id == kb_id)
        if status is not None:
            query = query.where(Assistant.status == status)
        count = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        items = await self.session.scalars(query.order_by(Assistant.created_at, Assistant.id)
                                         .offset((page - 1) * size).limit(size))
        return list(items), (count + size - 1) // size

    async def create(self, body):
        return await self.session.scalar(insert(Assistant).values(org_id=self.org_id, kb_id=body.kb_id,
            name=body.name, public_id=body.public_id, settings=body.settings.model_dump())
            .on_conflict_do_nothing(index_elements=["public_id"]).returning(Assistant))
