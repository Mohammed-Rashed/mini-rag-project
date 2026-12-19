from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models.relational import KnowledgeBase, Organization


class ProjectRepository:
    def __init__(self, session: AsyncSession, org_id: UUID):
        self.session = session
        self.org_id = org_id

    async def organization(self) -> Optional[Organization]:
        return await self.session.scalar(select(Organization).where(Organization.id == self.org_id))

    async def find(self, public_id: str) -> Optional[KnowledgeBase]:
        return await self.session.scalar(select(KnowledgeBase).filter_by(
            org_id=self.org_id, public_id=public_id, status="ACTIVE"
        ))

    async def get(self, kb_id: UUID, *, lock: bool = False) -> Optional[KnowledgeBase]:
        statement = select(KnowledgeBase).filter_by(org_id=self.org_id, id=kb_id, status="ACTIVE")
        if lock:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def get_or_create(self, public_id: str) -> KnowledgeBase:
        if not public_id.isalnum():
            raise ValueError("Project ID must be alphanumeric")
        statement = (
            insert(KnowledgeBase)
            .values(org_id=self.org_id, public_id=public_id, name=public_id)
            .on_conflict_do_nothing(index_elements=["org_id", "public_id"])
            .returning(KnowledgeBase)
        )
        created = await self.session.scalar(statement)
        if created is not None:
            return created
        # A concurrent first upload may have inserted this ID. Preserve its display name.
        existing = await self.find(public_id)
        if existing is None:
            raise ValueError("Knowledge base is archived")
        return existing

    async def create(self, public_id: str, name: str) -> Optional[KnowledgeBase]:
        statement = insert(KnowledgeBase).values(
            org_id=self.org_id, public_id=public_id, name=name,
        ).on_conflict_do_nothing(index_elements=["org_id", "public_id"]).returning(KnowledgeBase)
        return await self.session.scalar(statement)

    async def archive(self, kb_id: UUID) -> bool:
        result = await self.session.execute(update(KnowledgeBase).filter_by(
            org_id=self.org_id, id=kb_id, status="ACTIVE",
        ).values(status="ARCHIVED", content_epoch=KnowledgeBase.content_epoch + 1))
        return result.rowcount == 1

    async def page(self, page: int = 1, page_size: int = 10, *,
                   project_ids: Optional[List[str]] = None) -> Tuple[List[KnowledgeBase], int]:
        if any(type(value) is not int or value < 1 for value in (page, page_size)):
            raise ValueError("page and page_size must be positive integers")
        query = select(KnowledgeBase).filter_by(org_id=self.org_id, status="ACTIVE")
        if project_ids is not None:
            query = query.where(KnowledgeBase.public_id.in_(project_ids))
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await self.session.scalars(
            query.order_by(KnowledgeBase.created_at, KnowledgeBase.id)
            .offset((page - 1) * page_size).limit(page_size)
        )
        return list(rows), (total + page_size - 1) // page_size

    async def rename(self, kb_id: UUID, name: str) -> bool:
        result = await self.session.execute(
            update(KnowledgeBase).filter_by(org_id=self.org_id, id=kb_id, status="ACTIVE").values(name=name)
        )
        return result.rowcount == 1

    async def delete(self, kb_id: UUID) -> bool:
        """Only empty KBs can be deleted. Document foreign keys protect populated ones."""
        result = await self.session.execute(
            delete(KnowledgeBase).filter_by(org_id=self.org_id, id=kb_id)
        )
        return result.rowcount == 1
