"""Asynchronous pgvector adapter using the application's existing PostgreSQL pool."""
from array import array
from dataclasses import dataclass
from math import isfinite
from typing import ClassVar, List
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from repositories.embedding_repository import DIMENSION, EmbeddingRepository
from ..VectorDBInterface import ScopedVectorDBInterface
from ..schemes import RetrievedDocument, VectorRecord, VectorScope


def _validate_vector(vector: List[float]) -> None:
    if len(vector) != DIMENSION:
        raise ValueError(f"Expected {DIMENSION} embedding dimensions")
    if any(type(value) not in (int, float) for value in vector):
        raise ValueError("Expected numeric embedding values")
    # PostgreSQL vector stores float32. Check for overflow and zero after conversion.
    values = array("f", vector)
    if not all(map(isfinite, values)) or not any(values):
        raise ValueError("Cosine search requires a finite, nonzero vector")


@dataclass(frozen=True)
class PgVectorProvider(ScopedVectorDBInterface):
    dimensions: ClassVar[int] = DIMENSION
    sessions: async_sessionmaker[AsyncSession]
    scope: VectorScope
    provider: str
    model: str
    preprocessing_version: str

    @property
    def repository(self) -> EmbeddingRepository:
        return EmbeddingRepository(self.scope, self.provider, self.model, self.preprocessing_version)

    async def is_active(self) -> bool:
        async with self.sessions() as session:
            return await self.repository.is_active(session)

    async def insert_many(self, records: List[VectorRecord], *, require_unpublished: bool = False) -> int:
        if not records:
            return 0
        batch = {}
        for record in records:
            chunk_id = UUID(record.id)
            if chunk_id in batch:
                raise ValueError("Duplicate chunk ID in embedding batch")
            _validate_vector(record.vector)
            batch[chunk_id] = (record.text, record.vector)
        async with self.sessions.begin() as session:
            return await self.repository.insert_many(session, batch, require_unpublished=require_unpublished)

    async def search_by_vector(self, vector: List[float], limit: int = 5) -> List[RetrievedDocument]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        _validate_vector(vector)
        async with self.sessions() as session:
            rows = await self.repository.nearest(session, vector, limit)

        return self._results(rows)

    async def load_active(self, records):
        if not records:
            return []
        if len(records) > 100:
            raise ValueError("Too many cached chunk references")
        ids = [UUID(key) for key, _ in records]
        if len(set(ids)) != len(ids) or any(type(score) not in (int, float) or not isfinite(score)
                                          or not -1 <= score <= 1 for _, score in records):
            raise ValueError("Invalid cached chunk references")
        async with self.sessions() as session:
            rows = await self.repository.active_by_ids(session, ids)
        by_id = {chunk.id: (chunk, name, storage) for chunk, name, storage in rows}
        if set(by_id) != set(ids):
            return None
        return self._results([(*by_id[key], 1 - score) for key, (_, score) in zip(ids, records)])

    def _results(self, rows):
        results = []
        for chunk, file_name, storage_key, distance in rows:
            # Only the parser's zero-based page number comes from JSON metadata.
            metadata = {
                "org_id": str(chunk.org_id),
                "kb_id": str(chunk.kb_id),
                "embedding_config_id": str(self.scope.embedding_config_id),
                "document_id": str(chunk.document_id),
                "version_id": str(chunk.version_id),
                "chunk_id": str(chunk.id),
                "chunk_order": chunk.chunk_order,
                "source": storage_key,
                "file_name": file_name,
            }
            page = chunk.chunk_metadata.get("page")
            if type(page) is int and page >= 0:
                metadata["page"] = page
                metadata["display_page"] = page + 1
            results.append(RetrievedDocument(
                id=str(chunk.id), text=chunk.text, score=1.0 - distance, metadata=metadata,
            ))
        return results
