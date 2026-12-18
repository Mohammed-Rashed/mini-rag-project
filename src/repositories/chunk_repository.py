from typing import List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.relational import Chunk


class ChunkRepository:
    def __init__(self, session: AsyncSession, org_id: UUID, kb_id: UUID):
        self.session = session
        self.scope = dict(org_id=org_id, kb_id=kb_id)

    async def get(self, chunk_id: UUID) -> Optional[Chunk]:
        return await self.session.scalar(select(Chunk).filter_by(**self.scope, id=chunk_id))

    async def append(self, document_id: UUID, version_id: UUID,
                     chunks: Sequence[Tuple[str, dict]]) -> int:
        """The caller locks the KB for the whole append or reset operation."""
        if not chunks:
            return 0
        version = dict(**self.scope, document_id=document_id, version_id=version_id)
        last = await self.session.scalar(select(func.max(Chunk.chunk_order)).filter_by(**version))
        await self.session.execute(insert(Chunk), [
            {**version, "chunk_order": order, "text": text, "chunk_metadata": metadata}
            for order, (text, metadata) in enumerate(chunks, start=(last or 0) + 1)
        ])
        return len(chunks)

    async def page(self, page_no: int = 1, page_size: int = 50) -> List[Chunk]:
        if any(type(value) is not int or value < 1 for value in (page_no, page_size)):
            raise ValueError("page_no and page_size must be positive integers")
        rows = await self.session.scalars(
            select(Chunk).filter_by(**self.scope)
            .order_by(Chunk.created_at, Chunk.version_id, Chunk.chunk_order)
            .offset((page_no - 1) * page_size).limit(page_size)
        )
        return list(rows)

    async def reset(self) -> int:
        result = await self.session.execute(delete(Chunk).filter_by(**self.scope))
        return result.rowcount
