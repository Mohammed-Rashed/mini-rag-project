from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models.relational import Document, DocumentVersion, KnowledgeBase


class DocumentRepository:
    """One uploaded file is a document and its initial, inactive version."""

    def __init__(self, session: AsyncSession, org_id: UUID, kb_id: UUID):
        self.session = session
        self.scope = dict(org_id=org_id, kb_id=kb_id)

    async def create(self, *, name: str, mime: str, checksum: str,
                     storage_key: str, state: str = "UPLOADED") -> Tuple[Document, DocumentVersion]:
        document = Document(**self.scope, name=name, mime=mime, checksum=checksum, status=state)
        self.session.add(document)
        await self.session.flush()
        version = DocumentVersion(
            **self.scope, document_id=document.id, version_no=1,
            storage_key=storage_key, checksum=checksum, state=state,
        )
        self.session.add(version)
        await self.session.flush()
        return document, version

    async def get(self, document_id: UUID) -> Optional[Document]:
        return await self.session.scalar(select(Document).filter_by(**self.scope, id=document_id))

    async def files(self, storage_key: Optional[str] = None) -> List[Tuple[Document, DocumentVersion]]:
        query = (
            select(Document, DocumentVersion)
            .join(DocumentVersion, and_(
                DocumentVersion.org_id == Document.org_id,
                DocumentVersion.kb_id == Document.kb_id,
                DocumentVersion.document_id == Document.id,
            ))
            .where(
                Document.org_id == self.scope["org_id"],
                Document.kb_id == self.scope["kb_id"],
                DocumentVersion.version_no == 1,
            )
            .order_by(Document.created_at, Document.id)
        )
        if storage_key is not None:
            query = query.where(DocumentVersion.storage_key == storage_key)
        return [(doc, version) for doc, version in await self.session.execute(query)]

    @staticmethod
    async def status(session, org_id: UUID, document_id: UUID):
        query = (
            select(Document, DocumentVersion)
            .join(KnowledgeBase, and_(KnowledgeBase.org_id == Document.org_id,
                                      KnowledgeBase.id == Document.kb_id))
            .join(DocumentVersion, and_(
                DocumentVersion.org_id == Document.org_id, DocumentVersion.kb_id == Document.kb_id,
                DocumentVersion.document_id == Document.id, DocumentVersion.version_no == 1,
            ))
            .where(Document.org_id == org_id, Document.id == document_id, KnowledgeBase.status == "ACTIVE")
        )
        return (await session.execute(query)).one_or_none()

    async def page(self, page: int, page_size: int):
        count = await self.session.scalar(select(func.count()).select_from(Document).filter_by(**self.scope))
        query = (
            select(Document, DocumentVersion)
            .join(DocumentVersion, and_(
                DocumentVersion.org_id == Document.org_id, DocumentVersion.kb_id == Document.kb_id,
                DocumentVersion.document_id == Document.id, DocumentVersion.version_no == 1,
            ))
            .where(Document.org_id == self.scope["org_id"], Document.kb_id == self.scope["kb_id"])
            .order_by(Document.created_at, Document.id).offset((page-1)*page_size).limit(page_size)
        )
        return (await self.session.execute(query)).all(), (count + page_size - 1) // page_size

    async def rename(self, document_id: UUID, name: str) -> bool:
        result = await self.session.execute(
            update(Document).filter_by(**self.scope, id=document_id).values(name=name)
        )
        return result.rowcount == 1

    async def delete(self, document_id: UUID) -> bool:
        """Foreign keys prevent removal of active versions or versions with chunks."""
        await self.session.execute(
            delete(DocumentVersion).filter_by(**self.scope, document_id=document_id)
        )
        result = await self.session.execute(delete(Document).filter_by(**self.scope, id=document_id))
        return result.rowcount == 1
