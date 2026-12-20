from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models.relational import Document, DocumentVersion, IngestionJob, KnowledgeBase


class DocumentRepository:
    """One uploaded file is a document and its initial, inactive version."""

    def __init__(self, session: AsyncSession, org_id: UUID, kb_id: UUID):
        self.session = session
        self.scope = dict(org_id=org_id, kb_id=kb_id)

    async def create(self, *, name: str, mime: str, checksum: str,
                     storage_key: str, state: str = "UPLOADED", chunk_size: int = 800, chunk_overlap: int = 100) -> Tuple[Document, DocumentVersion]:
        document = Document(**self.scope, name=name, mime=mime, checksum=checksum, status=state)
        self.session.add(document)
        await self.session.flush()
        version = DocumentVersion(
            **self.scope, document_id=document.id, version_no=1,
            storage_key=storage_key, checksum=checksum, state=state,
            chunk_size=chunk_size, chunk_overlap=chunk_overlap,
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
    def latest_query(org_id):
        latest = (select(DocumentVersion.document_id,func.max(DocumentVersion.version_no).label("number"))
                  .where(DocumentVersion.org_id == org_id).group_by(DocumentVersion.document_id).subquery())
        return (select(Document,DocumentVersion)
                .join(KnowledgeBase,and_(KnowledgeBase.org_id==Document.org_id,KnowledgeBase.id==Document.kb_id))
                .join(latest,latest.c.document_id==Document.id)
                .join(DocumentVersion,and_(DocumentVersion.org_id==Document.org_id,
                      DocumentVersion.kb_id==Document.kb_id,DocumentVersion.document_id==Document.id,
                      DocumentVersion.version_no==latest.c.number))
                .where(Document.org_id==org_id,KnowledgeBase.status=="ACTIVE"))

    @staticmethod
    async def status(session, org_id: UUID, document_id: UUID):
        return (await session.execute(DocumentRepository.latest_query(org_id).where(
            Document.id==document_id).execution_options(populate_existing=True))).one_or_none()

    async def page(self, page: int, page_size: int):
        count = await self.session.scalar(select(func.count()).select_from(Document).filter_by(**self.scope))
        query = (self.latest_query(self.scope["org_id"]).where(Document.kb_id==self.scope["kb_id"])
                 .order_by(Document.created_at,Document.id).offset((page-1)*page_size).limit(page_size))
        return (await self.session.execute(query)).all(), (count + page_size - 1) // page_size

    async def writable(self, document_id):
        from fastapi import HTTPException
        doc = await self.session.scalar(select(Document).filter_by(**self.scope,id=document_id).with_for_update())
        if doc is None or doc.status in ("DELETING","DELETED"):
            raise HTTPException(status_code=404,detail="Document not found")
        return doc

    async def add_version(self, document, *, storage_key, checksum, name, chunk_size, chunk_overlap):
        from fastapi import HTTPException
        latest = await self.session.scalar(select(DocumentVersion).filter_by(
            **self.scope,document_id=document.id).order_by(DocumentVersion.version_no.desc()).limit(1))
        state = await self.session.scalar(select(IngestionJob.state).where(
            IngestionJob.org_id==self.scope["org_id"],IngestionJob.version_id==latest.id,
            IngestionJob.job_type=="INGEST"))
        if state in ("QUEUED","PROCESSING","RETRY_WAIT"):
            raise HTTPException(status_code=409,detail="Document processing is already pending")
        version = DocumentVersion(**self.scope,document_id=document.id,version_no=latest.version_no+1,
            storage_key=storage_key,checksum=checksum,state="QUEUED",source_name=name,
            chunk_size=chunk_size,chunk_overlap=chunk_overlap)
        self.session.add(version)
        if document.active_version_id is None:
            document.status="QUEUED"
        await self.session.flush()
        return version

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
