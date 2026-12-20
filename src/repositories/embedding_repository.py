"""Scoped SQL for the fixed-dimension generation defined by migration 0003."""
from dataclasses import dataclass
from typing import Dict, List, Tuple
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models.relational import (
    Chunk, ChunkEmbedding, Document, DocumentVersion, EmbeddingConfig, KnowledgeBase, Organization,
)
from stores.vectordb.schemes import VectorScope

DIMENSION = ChunkEmbedding.embedding.type.dim


async def staged_counts(session, org_id, config_id, provider, model, preprocessing_version, kb_id=None):
    """Count only a fully covered active generation. Outer joins retain missing rows."""
    ready = and_(Document.status == "READY", DocumentVersion.state == "READY",
                 ChunkEmbedding.chunk_id.is_not(None), func.vector_norm(ChunkEmbedding.embedding) > 0)
    query = (
        select(KnowledgeBase.id, func.count(), func.count().filter(ready))
        .select_from(KnowledgeBase)
        .join(Organization, Organization.id == KnowledgeBase.org_id)
        .join(EmbeddingConfig, EmbeddingConfig.id == KnowledgeBase.active_embedding_config_id)
        .outerjoin(Document, and_(Document.org_id == KnowledgeBase.org_id,
                                  Document.kb_id == KnowledgeBase.id))
        .outerjoin(DocumentVersion, and_(DocumentVersion.org_id == Document.org_id,
                                        DocumentVersion.kb_id == Document.kb_id,
                                        DocumentVersion.document_id == Document.id,
                                        DocumentVersion.id == Document.active_version_id))
        .outerjoin(Chunk, and_(Chunk.org_id == DocumentVersion.org_id,
                               Chunk.kb_id == DocumentVersion.kb_id,
                               Chunk.version_id == DocumentVersion.id))
        .outerjoin(ChunkEmbedding, and_(ChunkEmbedding.org_id == Chunk.org_id,
                                        ChunkEmbedding.kb_id == Chunk.kb_id,
                                        ChunkEmbedding.chunk_id == Chunk.id,
                                        ChunkEmbedding.embedding_config_id == EmbeddingConfig.id))
        .where(Organization.status == "ACTIVE", KnowledgeBase.org_id == org_id, KnowledgeBase.status == "ACTIVE",
               EmbeddingConfig.id == config_id, EmbeddingConfig.provider == provider,
               EmbeddingConfig.model == model, EmbeddingConfig.dimension == DIMENSION,
               EmbeddingConfig.distance == "cosine", EmbeddingConfig.preprocessing_version == preprocessing_version)
        .group_by(KnowledgeBase.id)
    )
    if kb_id is not None:
        query = query.where(KnowledgeBase.id == kb_id)
    rows = await session.execute(query)
    return {key: valid if total == valid else 0 for key, total, valid in rows}


@dataclass(frozen=True)
class EmbeddingRepository:
    scope: VectorScope
    provider: str
    model: str
    preprocessing_version: str

    def _scoped(self, *columns):
        return (
            select(*columns).select_from(KnowledgeBase)
            .join(Organization, Organization.id == KnowledgeBase.org_id)
            .join(EmbeddingConfig, EmbeddingConfig.id == self.scope.embedding_config_id)
            .where(
                Organization.status == "ACTIVE",
                KnowledgeBase.org_id == self.scope.org_id,
                KnowledgeBase.status == "ACTIVE",
                KnowledgeBase.id == self.scope.kb_id,
                EmbeddingConfig.provider == self.provider,
                EmbeddingConfig.model == self.model,
                EmbeddingConfig.preprocessing_version == self.preprocessing_version,
                EmbeddingConfig.dimension == DIMENSION,
                EmbeddingConfig.distance == "cosine",
            )
        )

    async def is_active(self, session: AsyncSession) -> bool:
        query = self._scoped(KnowledgeBase.id).where(
            KnowledgeBase.active_embedding_config_id == EmbeddingConfig.id
        )
        return await session.scalar(query) is not None

    async def insert_many(self, session: AsyncSession, records: Dict[UUID, Tuple[str, List[float]]],
                          *, require_unpublished: bool = False) -> int:
        # Staging a generation must not publish it. Verify chunk ownership and text
        # before inserting anything, including IDs that might already have a vector.
        query = (
            self._scoped(Chunk.id, Chunk.text)
            .join(Chunk, and_(Chunk.org_id == KnowledgeBase.org_id, Chunk.kb_id == KnowledgeBase.id))
            .where(Chunk.id.in_(records.keys()))
        )
        locked = [Chunk]
        if require_unpublished:
            # A legacy backfill must not extend a live generation. Recheck after
            # the provider call and block publication until this batch commits.
            query = query.where(KnowledgeBase.active_embedding_config_id.is_(None))
            locked.append(KnowledgeBase)
        query = query.with_for_update(read=True, of=locked)
        stored = dict((await session.execute(query)).all())
        if stored != {key: text for key, (text, _) in records.items()}:
            raise ValueError("Chunk batch does not match its scope, configuration or text")

        statement = (
            insert(ChunkEmbedding)
            .on_conflict_do_nothing(index_elements=["chunk_id", "embedding_config_id"])
            .returning(ChunkEmbedding.chunk_id)
        )
        # Acquire unique-index entries in a consistent order for overlapping retries.
        rows = [
            dict(org_id=self.scope.org_id, kb_id=self.scope.kb_id, chunk_id=key,
                 embedding_config_id=self.scope.embedding_config_id, embedding=vector)
            for key, (_, vector) in sorted(records.items())
        ]
        return len((await session.scalars(statement, rows)).all())

    def visible_statement(self, *columns):
        # Repeat the scope and active-config check here. Publication may have changed
        # while the caller was waiting for the embedding provider.
        statement = (
            self._scoped(*columns)
            .join(ChunkEmbedding, and_(
                ChunkEmbedding.org_id == KnowledgeBase.org_id,
                ChunkEmbedding.kb_id == KnowledgeBase.id,
                ChunkEmbedding.embedding_config_id == EmbeddingConfig.id,
            ))
            .join(Chunk, and_(
                Chunk.org_id == ChunkEmbedding.org_id,
                Chunk.kb_id == ChunkEmbedding.kb_id,
                Chunk.id == ChunkEmbedding.chunk_id,
            ))
            .join(Document, and_(
                Document.org_id == Chunk.org_id,
                Document.kb_id == Chunk.kb_id,
                Document.id == Chunk.document_id,
                Document.active_version_id == Chunk.version_id,
            ))
            .join(DocumentVersion, and_(
                DocumentVersion.org_id == Chunk.org_id,
                DocumentVersion.kb_id == Chunk.kb_id,
                DocumentVersion.document_id == Chunk.document_id,
                DocumentVersion.id == Chunk.version_id,
            ))
            .where(
                KnowledgeBase.active_embedding_config_id == EmbeddingConfig.id,
                Document.status.not_in(("DELETING", "DELETED")),
                DocumentVersion.state == "READY",
            )
        )
        return statement

    def nearest_statement(self, vector: List[float], limit: int):
        distance = ChunkEmbedding.embedding.cosine_distance(vector).label("distance")
        return (self.visible_statement(Chunk, Document.name, DocumentVersion.storage_key, distance)
                .where(distance.between(0.0, 2.0)).order_by(distance, Chunk.id).limit(limit))

    async def active_by_ids(self, session: AsyncSession, ids):
        query = self.visible_statement(Chunk, Document.name, DocumentVersion.storage_key).where(
            Chunk.id.in_(ids), func.vector_norm(ChunkEmbedding.embedding) > 0)
        return (await session.execute(query)).all()

    async def nearest(self, session: AsyncSession, vector: List[float], limit: int):
        return (await session.execute(self.nearest_statement(vector, limit))).all()
