"""Authenticated document upload and status. Each upload creates an inactive version."""
import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile, Form
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional

from db.session import get_session
from db.tenant import bind_tenant
from helpers.config import get_settings
from models.relational import WrittenAnswer
from repositories.document_repository import DocumentRepository
from repositories.ingestion_repository import create_ingestion, jobs_for_versions
from repositories.membership_repository import MembershipRepository
from repositories.project_repository import ProjectRepository
from routes.auth import bearer, tenant_context
from routes.projects import require_writable
from services.auth import Role, authenticate
from services.document_storage import document_storage
from services.document_upload import prepare_upload
from services.written_answers import written_answers

router = APIRouter(prefix="/api/v1/organizations/{org_id}", tags=["documents"])
logger = logging.getLogger(__name__)
WRITERS = (Role.OWNER, Role.ADMIN, Role.EDITOR)


class RetryDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_size: Optional[int] = Field(default=None,ge=1,le=10000)
    chunk_overlap: Optional[int] = Field(default=None,ge=0,le=9999)


def serialize(document, version, written=None):
    return {"document_id": document.id, "kb_id": document.kb_id, "name": version.source_name or document.name,
            "mime": "application/pdf" if version.storage_key.lower().endswith(".pdf") else "text/plain",
            "checksum": version.checksum, "status": document.status,
            "active_version_id": document.active_version_id, "version_id": version.id, "version_no": version.version_no, "version_status": version.state,
            "written_answer": written}


def job_status(job):
    return {"job_id": job.id if job else None, "job_status": job.state if job else None,
            "job_attempts": job.attempts if job else 0, "error_code": job.error_code if job else None}


async def job_fields(session, org_id, version_ids):
    rows = await jobs_for_versions(session, org_id, version_ids)
    result = {}
    for row in rows:
        if row.version_id not in result or row.job_type == "DELETE":
            result[row.version_id] = job_status(row)
    return result


async def answers_of(session, org_id, document_ids):
    rows = await written_answers(session, org_id, WrittenAnswer.document_id.in_(document_ids))
    return {written.document_id: public for written, public, _ in rows}


async def checked_kb(session, tenant, kb_id, *, lock=False):
    kb = await ProjectRepository(session, tenant.org_id).get(kb_id, lock=lock)
    if kb is None:
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    return kb


async def get_document_storage(settings=Depends(get_settings)):
    try:
        return await run_in_threadpool(document_storage, settings)
    except Exception:
        raise HTTPException(status_code=503, detail="Storage unavailable") from None


class VersionUpload:
    """Saves checked source bytes as a new document or, given `document_id`, as its next version."""

    def __init__(self, tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session),
                 settings=Depends(get_settings), storage=Depends(get_document_storage), credentials=Depends(bearer)):
        self.tenant, self.session, self.settings = tenant, session, settings
        self.storage, self.credentials = storage, credentials

    async def save(self, kb_id, validated, roles, *, document_id=None, link=None, chunking=None):
        """`link(document, version)` adds rows to the same transaction and returns extra fields for the result."""
        tenant, session, settings, storage = self.tenant, self.session, self.settings, self.storage
        key = f"{tenant.org_id.hex}/{kb_id.hex}/{uuid4().hex}{validated.extension}"
        try:
            try:
                await run_in_threadpool(storage.put, key, validated.source, size=validated.size,
                                        mime=validated.mime, checksum=validated.checksum)
            except Exception:
                logger.error("Upload storage outcome requires reconciliation key=%s", key)
                raise HTTPException(status_code=503, detail="Storage unavailable") from None
            commit_started = False
            try:
                # Verify the current session and membership again after the upload.
                await authenticate(session, self.credentials.credentials)
                refreshed = await MembershipRepository(session).tenant(tenant.user_id, tenant.org_id)
                if refreshed is None:
                    raise HTTPException(status_code=404, detail="Organization not found")
                refreshed.require(*roles)
                await bind_tenant(session, refreshed)
                await checked_kb(session, refreshed, kb_id, lock=True)
                repository = DocumentRepository(session,refreshed.org_id,kb_id)
                options = chunking or dict(chunk_size=getattr(settings,"INGESTION_CHUNK_SIZE",800),
                                           chunk_overlap=getattr(settings,"INGESTION_CHUNK_OVERLAP",100))
                if document_id is None:
                    document, version = await repository.create(
                        name=validated.name,mime=validated.mime,checksum=validated.checksum,
                        storage_key=key,state="QUEUED",**options)
                else:
                    document = await repository.writable(document_id)
                    version = await repository.add_version(document,storage_key=key,checksum=validated.checksum,
                                                            name=validated.name,**options)
                job = await create_ingestion(session, document, version)
                result = {**serialize(document, version), **job_status(job),
                          **(await link(document, version) if link else {})}
                commit_started = True
                await session.commit()
            except BaseException:
                await session.rollback()
                if commit_started:
                    # A transport error during COMMIT has an unknown outcome. Preserve
                    # the immutable source until a reconciliation can query PostgreSQL.
                    logger.error("Upload commit outcome requires storage reconciliation key=%s", key)
                else:
                    try:
                        await run_in_threadpool(storage.delete, key)
                    except Exception:
                        logger.error("Upload cleanup failed; reconcile unreferenced storage object key=%s", key)
                raise
        finally:
            validated.source.close()
        return result


@router.post("/knowledge-bases/{kb_id}/documents", status_code=202,
             dependencies=[Depends(require_writable)])
async def upload_document(kb_id: UUID, file: UploadFile, response: Response, upload: VersionUpload = Depends(),
                          document_id: Optional[UUID] = Form(None)):
    session, tenant = upload.session, upload.tenant.require(*WRITERS)
    await bind_tenant(session, tenant)
    await checked_kb(session, tenant, kb_id)
    if document_id is not None:
        await DocumentRepository(session,tenant.org_id,kb_id).writable(document_id)
        if await session.get(WrittenAnswer, document_id) is not None:
            raise HTTPException(status_code=409, detail="Edit the written answer instead")
    # Close the authorization transaction before file validation or object storage I/O.
    await session.rollback()
    validated = await run_in_threadpool(prepare_upload, file, upload.settings)
    result = await upload.save(kb_id, validated, WRITERS, document_id=document_id)
    response.headers["Location"] = f"/api/v1/organizations/{tenant.org_id}/documents/{result['document_id']}"
    return result


@router.get("/knowledge-bases/{kb_id}/documents")
async def list_documents(kb_id: UUID, page: int = Query(1, ge=1, le=100000),
                         page_size: int = Query(20, ge=1, le=100),
                         tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    await bind_tenant(session, tenant)
    await checked_kb(session, tenant, kb_id)
    rows, pages = await DocumentRepository(session, tenant.org_id, kb_id).page(page, page_size)
    jobs = await job_fields(session, tenant.org_id, [version.id for _, version in rows])
    written = await answers_of(session, tenant.org_id, [doc.id for doc, _ in rows])
    return {"items": [{**serialize(doc, version, written.get(doc.id)), **jobs.get(version.id, job_status(None))}
                      for doc, version in rows],
            "page": page, "page_size": page_size, "total_pages": pages}


@router.get("/documents/{document_id}")
async def document_status(document_id: UUID, tenant=Depends(tenant_context),
                           session: AsyncSession = Depends(get_session)):
    await bind_tenant(session, tenant)
    row = await DocumentRepository.status(session, tenant.org_id, document_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Document not found")
    jobs = await job_fields(session, tenant.org_id, [row[1].id])
    written = await answers_of(session, tenant.org_id, [document_id])
    return {**serialize(*row, written.get(document_id)), **jobs.get(row[1].id, job_status(None))}


@router.post("/documents/{document_id}/retry",status_code=202,dependencies=[Depends(require_writable)])
async def retry_document(document_id: UUID, body: RetryDocument, tenant=Depends(tenant_context),
                         session: AsyncSession=Depends(get_session)):
    from repositories.document_lifecycle import DocumentLifecycle
    tenant.require(Role.OWNER,Role.ADMIN,Role.EDITOR)
    await bind_tenant(session,tenant)
    result = await DocumentLifecycle(session,tenant).retry(document_id,body.chunk_size,body.chunk_overlap)
    await session.commit()
    return result


@router.delete("/documents/{document_id}",status_code=202,dependencies=[Depends(require_writable)])
async def delete_document(document_id: UUID, tenant=Depends(tenant_context),
                          session: AsyncSession=Depends(get_session)):
    from repositories.document_lifecycle import DocumentLifecycle
    tenant.require(Role.OWNER,Role.ADMIN)
    await bind_tenant(session,tenant)
    result = await DocumentLifecycle(session,tenant).delete(document_id)
    await session.commit()
    return result
