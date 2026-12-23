"""Tenant-authorized version creation and immediate document deletion state."""
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import delete, select

from models.relational import Document, IngestionJob, OutboxEvent, WrittenAnswer
from repositories.document_repository import DocumentRepository
from repositories.project_repository import ProjectRepository
from repositories.ingestion_repository import create_ingestion
from services.auth import Role


class DocumentLifecycle:
    def __init__(self, session, tenant):
        self.session,self.tenant = session,tenant

    async def locked(self, document_id):
        row = await DocumentRepository.status(self.session,self.tenant.org_id,document_id)
        if row is None:
            raise HTTPException(status_code=404,detail="Document not found")
        doc,_ = row
        kb = await ProjectRepository(self.session,self.tenant.org_id).get(doc.kb_id,lock=True)
        if kb is None:
            raise HTTPException(status_code=404,detail="Knowledge base not found")
        doc = await self.session.scalar(select(Document).where(
            Document.org_id==self.tenant.org_id,Document.id==document_id)
            .with_for_update().execution_options(populate_existing=True))
        # Read latest version after acquiring the document lock.
        doc,version = await DocumentRepository.status(self.session,self.tenant.org_id,document_id)
        return kb,doc,version

    def response(self, doc, version, job):
        return {"document_id":doc.id,"version_id":version.id,"job_id":job.id,
                "status":doc.status,"version_status":version.state,"job_status":job.state}

    async def delete(self, document_id):
        kb,doc,version = await self.locked(document_id)
        if doc.status=="DELETED":
            return {"document_id":doc.id,"status":"DELETED","job_id":None}
        if doc.status=="DELETING":
            job = await self.session.scalar(select(IngestionJob).where(
                IngestionJob.org_id==self.tenant.org_id,IngestionJob.version_id==version.id,
                IngestionJob.job_type=="DELETE"))
            if job is not None:
                return self.response(doc,version,job)
        doc.status,doc.active_version_id = "DELETING",None
        kb.content_epoch += 1
        # EXT-07.D: a written answer keeps its text here too. Without it the question needs an answer again.
        await self.session.execute(delete(WrittenAnswer).where(
            WrittenAnswer.org_id==self.tenant.org_id,WrittenAnswer.document_id==document_id))
        job = await create_ingestion(self.session,doc,version,job_type="DELETE")
        return self.response(doc,version,job)

    async def retry(self, document_id, size, overlap):
        kb,doc,version = await self.locked(document_id)
        if doc.status=="DELETED":
            raise HTTPException(status_code=404,detail="Document not found")
        if doc.status=="DELETING":
            self.tenant.require(Role.OWNER,Role.ADMIN)
            # A failed cleanup is terminal and has no active worker lock. Reuse its durable job.
            job = await self.session.scalar(select(IngestionJob).where(
                IngestionJob.org_id==self.tenant.org_id,IngestionJob.version_id==version.id,
                IngestionJob.job_type=="DELETE"))
            if job is None or job.state!="FAILED":
                raise HTTPException(status_code=409,detail="Cleanup is already pending")
            job.state,job.attempts,job.error_code = "QUEUED",0,None
            job.lease_until=job.lease_token=None
            job.next_attempt_at=datetime.now(timezone.utc)
            event = await self.session.scalar(select(OutboxEvent).where(
                OutboxEvent.org_id==self.tenant.org_id,OutboxEvent.job_id==job.id))
            event.available_at=job.next_attempt_at
            event.dispatched_at=event.lease_token=event.lease_until=None
            return self.response(doc,version,job)
        size = version.chunk_size if size is None else size
        overlap = version.chunk_overlap if overlap is None else overlap
        if overlap>=size:
            raise HTTPException(status_code=422,detail="Chunk overlap must be smaller than size")
        new = await DocumentRepository(self.session,self.tenant.org_id,kb.id).add_version(
            doc,storage_key=version.storage_key,checksum=version.checksum,
            name=version.source_name or doc.name,chunk_size=size,chunk_overlap=overlap)
        job = await create_ingestion(self.session,doc,new)
        return self.response(doc,new,job)
