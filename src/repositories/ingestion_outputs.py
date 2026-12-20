"""Fenced staging, publication and cleanup for a leased document version."""
from dataclasses import dataclass
from uuid import uuid5

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from models.relational import (
    LEGACY_ORG_ID, Chunk, ChunkEmbedding, Document, DocumentVersion, EmbeddingConfig,
    KnowledgeBase, LegacyIdMap, Organization,
)
from repositories.embedding_repository import EmbeddingRepository
from services.ingestion_worker import IngestionFailure
from stores.vectordb.schemes import VectorScope


@dataclass(frozen=True)
class Source:
    key: str
    checksum: str
    name: str
    public_id: str
    legacy: bool


class IngestionOutputs:
    def __init__(self, jobs):
        self.jobs, self.sessions = jobs, jobs.sessions

    async def scope(self, session, lease):
        job = await self.jobs.locked_lease(session, lease)
        if job is None:
            return None
        kb = await session.scalar(select(KnowledgeBase).where(
            KnowledgeBase.org_id == lease.org_id, KnowledgeBase.id == lease.kb_id).with_for_update())
        doc = await session.scalar(select(Document).where(
            Document.org_id == lease.org_id, Document.kb_id == lease.kb_id,
            Document.id == lease.document_id).with_for_update())
        version = await session.scalar(select(DocumentVersion).where(
            DocumentVersion.org_id == lease.org_id, DocumentVersion.kb_id == lease.kb_id,
            DocumentVersion.document_id == lease.document_id, DocumentVersion.id == lease.version_id,
        ).with_for_update())
        org = await session.get(Organization, lease.org_id)
        latest = await session.scalar(select(func.max(DocumentVersion.version_no)).where(
            DocumentVersion.org_id == lease.org_id, DocumentVersion.document_id == lease.document_id))
        allowed = kb and doc and version and org
        if lease.job_type == "DELETE":
            allowed = allowed and doc.status in ("DELETING", "DELETED")
        else:
            allowed = (allowed and kb.status == "ACTIVE" and org.status == "ACTIVE"
                       and doc.status not in ("DELETING", "DELETED") and version.version_no == latest)
        if not allowed:
            job.state, job.error_code = "CANCELLED", "scope_unavailable"
            job.lease_token = job.lease_until = None
            return None
        return job, kb, doc, version

    async def source(self, session, kb, doc, version):
        mapped = False
        if doc.org_id == LEGACY_ORG_ID:
            mapped = await session.scalar(select(LegacyIdMap.target_uuid).where(
                or_(and_(LegacyIdMap.source_entity=="version",LegacyIdMap.target_uuid==version.id),
                    and_(LegacyIdMap.source_entity=="asset",LegacyIdMap.target_uuid==doc.id)))) is not None
        return Source(version.storage_key, version.checksum, version.source_name or doc.name, kb.public_id, mapped)

    async def prepare(self, lease, settings):
        async with self.sessions.begin() as session:
            scope = await self.scope(session, lease)
            if scope is None:
                return None
            _, kb, doc, version = scope
            config_id = version.embedding_config_id or settings.INGESTION_EMBEDDING_CONFIG_ID
            config = await session.get(EmbeddingConfig, config_id) if config_id else None
            if (config is None or config_id != settings.INGESTION_EMBEDDING_CONFIG_ID
                    or config.provider != settings.EMBEDDING_BACKEND or config.model != settings.EMBEDDING_MODEL_ID
                    or config.dimension != 1024 or settings.EMBEDDING_MODEL_SIZE not in (None,1024)
                    or config.distance != "cosine" or settings.VECTOR_DB_DISTANCE_METHOD.lower() != "cosine"
                    or config.preprocessing_version != "v1"
                    or not config.config_hash or (kb.active_embedding_config_id not in (None, config.id))):
                raise IngestionFailure("embedding_configuration")
            version.embedding_config_id = config.id
            source = await self.source(session,kb,doc,version)
            return source, config, version.chunk_size, version.chunk_overlap

    async def stage(self, lease, chunks):
        async with self.sessions.begin() as session:
            scope = await self.scope(session, lease)
            if scope is None:
                return False
            rows = [dict(id=uuid5(lease.version_id,str(order)), org_id=lease.org_id,kb_id=lease.kb_id,
                         document_id=lease.document_id,version_id=lease.version_id,
                         chunk_order=order,text=text,chunk_metadata=metadata)
                    for order,text,metadata in chunks]
            await session.execute(insert(Chunk).values(rows).on_conflict_do_nothing(
                index_elements=["version_id","chunk_order"]))
            stored = (await session.scalars(select(Chunk).where(
                Chunk.org_id == lease.org_id, Chunk.kb_id == lease.kb_id, Chunk.version_id == lease.version_id,
                Chunk.chunk_order.in_([row["chunk_order"] for row in rows]),
            ))).all()
            actual = {row.chunk_order: row for row in stored}
            for expected in rows:
                row = actual.get(expected["chunk_order"])
                if row is None or any(getattr(row,key) != value for key,value in expected.items()):
                    raise IngestionFailure("chunk_conflict")
            scope[3].state = "INDEXING"
            return True

    async def existing(self, lease, config_id, ids):
        async with self.sessions() as session:
            result = await session.execute(select(ChunkEmbedding.chunk_id,
                                                  func.vector_norm(ChunkEmbedding.embedding)).where(
                ChunkEmbedding.org_id == lease.org_id, ChunkEmbedding.kb_id == lease.kb_id,
                ChunkEmbedding.embedding_config_id == config_id, ChunkEmbedding.chunk_id.in_(ids)))
            rows = result.all()
            if any(not norm for _,norm in rows):
                raise IngestionFailure("invalid_embedding")
            return {key for key,_ in rows}

    async def vectors(self, lease, config, records, *, finalize=None):
        async with self.sessions.begin() as session:
            scope = await self.scope(session, lease)
            if scope is None:
                return False
            if scope[3].embedding_config_id != config.id:
                raise IngestionFailure("embedding_configuration")
            repository = EmbeddingRepository(VectorScope(lease.org_id,lease.kb_id,config.id),
                                              config.provider,config.model,config.preprocessing_version)
            await repository.insert_many(session, records)
            if finalize is not None:
                await finalize(session)
            return True

    async def publish(self, lease, config, expected):
        async with self.sessions.begin() as session:
            scope = await self.scope(session, lease)
            if scope is None:
                return False
            job,kb,doc,version = scope
            if version.embedding_config_id != config.id or kb.active_embedding_config_id not in (None,config.id):
                raise IngestionFailure("embedding_configuration")
            chunk_ids = select(Chunk.id).where(
                Chunk.org_id == lease.org_id, Chunk.kb_id == lease.kb_id, Chunk.version_id == lease.version_id)
            count = await session.scalar(select(func.count()).select_from(chunk_ids.subquery()))
            covered = await session.scalar(select(func.count()).select_from(ChunkEmbedding).where(
                ChunkEmbedding.org_id == lease.org_id, ChunkEmbedding.kb_id == lease.kb_id,
                ChunkEmbedding.embedding_config_id == config.id, ChunkEmbedding.chunk_id.in_(chunk_ids),
                func.vector_norm(ChunkEmbedding.embedding) > 0))
            if expected <= 0 or count != expected or covered != expected:
                raise IngestionFailure("incomplete_embeddings")
            kb.active_embedding_config_id = config.id
            kb.content_epoch += 1
            doc.active_version_id = version.id
            doc.status,version.state = "READY","READY"
            doc.name = version.source_name or doc.name
            doc.mime = "application/pdf" if version.storage_key.lower().endswith(".pdf") else "text/plain"
            doc.checksum = version.checksum
            job.state,job.error_code = "COMPLETED",None
            job.lease_token = job.lease_until = None
            return True

    async def cleanup_sources(self, lease):
        async with self.sessions.begin() as session:
            scope = await self.scope(session, lease)
            if scope is None:
                return None
            _,kb,doc,_ = scope
            versions = (await session.scalars(select(DocumentVersion).where(
                DocumentVersion.org_id == lease.org_id, DocumentVersion.kb_id == lease.kb_id,
                DocumentVersion.document_id == lease.document_id))).all()
            return [await self.source(session,kb,doc,version) for version in versions]

    async def cleanup_rows(self, lease):
        async with self.sessions.begin() as session:
            scope = await self.scope(session, lease)
            if scope is None:
                return False
            job,_,doc,_ = scope
            ids = select(Chunk.id).where(Chunk.org_id == lease.org_id,Chunk.kb_id == lease.kb_id,
                                         Chunk.document_id == lease.document_id)
            await session.execute(delete(ChunkEmbedding).where(
                ChunkEmbedding.org_id == lease.org_id,ChunkEmbedding.kb_id == lease.kb_id,
                ChunkEmbedding.chunk_id.in_(ids)))
            await session.execute(delete(Chunk).where(
                Chunk.org_id == lease.org_id,Chunk.kb_id == lease.kb_id,Chunk.document_id == lease.document_id))
            versions = await session.scalars(select(DocumentVersion).where(
                DocumentVersion.org_id == lease.org_id,DocumentVersion.kb_id == lease.kb_id,
                DocumentVersion.document_id == lease.document_id))
            for version in versions:
                version.state = "DELETED"
            doc.status,doc.active_version_id = "DELETED",None
            job.state,job.error_code = "COMPLETED",None
            job.lease_token = job.lease_until = None
            return True
