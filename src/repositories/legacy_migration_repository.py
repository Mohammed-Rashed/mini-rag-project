"""Insert-only import of a verified batch and its checkpoint in one transaction."""
from collections import Counter

from sqlalchemy import and_, func, or_, select, tuple_

from models.relational import (
    LEGACY_ORG_ID, Chunk, ChunkEmbedding, Document, DocumentVersion, EmbeddingConfig,
    KnowledgeBase, LegacyIdMap, Organization,
)


MODELS = {"project": KnowledgeBase, "asset": Document, "version": DocumentVersion, "chunk": Chunk}


def natural_key(entity, fields):
    if entity == "project":
        return fields["public_id"]
    if entity == "version":
        return fields["document_id"], fields["version_no"]
    if entity == "chunk":
        return fields["version_id"], fields["chunk_order"]
    return fields["id"]


class LegacyMigrationRepository:
    def __init__(self, sessions, source):
        self.sessions = sessions
        self.source = source

    async def inventory(self):
        async with self.sessions() as session:
            org = await session.get(Organization, LEGACY_ORG_ID)
            if org is None or org.slug != "legacy" or org.status != "ACTIVE":
                raise ValueError("legacy_organization_unavailable")
            keys = await session.execute(select(
                LegacyIdMap.source_entity, LegacyIdMap.legacy_id
            ).where(LegacyIdMap.source_system == self.source))
            return {(entity, key) for entity, key in keys}

    async def _states(self, session, entity, rows):
        model = MODELS[entity]
        maps = await session.scalars(select(LegacyIdMap).filter_by(
            source_system=self.source, source_entity=entity,
        ).where(LegacyIdMap.legacy_id.in_([r.legacy_id for r in rows])))
        mapped = {entry.legacy_id: entry for entry in maps}

        # Reject an independently created KB or an occupied version/order slot.
        # A matching public name or ordinal is never permission to adopt a row.
        keys = [natural_key(entity, r.values) for r in rows]
        lookup = model.id.in_([r.target_id for r in rows])
        if entity == "project":
            lookup = or_(lookup, model.public_id.in_(keys))
        elif entity == "version":
            lookup = or_(lookup, tuple_(model.document_id, model.version_no).in_(keys))
        elif entity == "chunk":
            lookup = or_(lookup, tuple_(model.version_id, model.chunk_order).in_(keys))
        targets = await session.scalars(select(model).where(model.org_id == LEGACY_ORG_ID, lookup))
        actual = {obj.id: obj for obj in targets}
        occupied = {natural_key(entity, vars(obj)) for obj in actual.values()}

        states = {}
        for row, key in zip(rows, keys):
            entry = mapped.get(row.legacy_id)
            target = actual.get(row.target_id)
            if entry is None:
                status = "target_conflict" if target or key in occupied else "planned"
            elif entry.target_uuid != row.target_id:
                status = "mapping_conflict"
            elif entry.checksum != row.checksum:
                status = "source_changed"
            elif target is None:
                status = "missing_target"
            elif any(getattr(target, k) != value for k, value in row.values.items()):
                status = "target_changed"
            else:
                status = "matched"
            states[(entity, row.legacy_id)] = status
        return states

    async def reconcile(self, groups, *, write=False):
        """A document and its first version are indivisible, even at batch size one."""
        async with self.sessions.begin() as session:
            states = {}
            for rows in zip(*groups):
                states.update(await self._states(session, rows[0].entity, rows))
            outcomes = []
            pending = []
            for group in groups:
                values = [states[(r.entity, r.legacy_id)] for r in group]
                if len(set(values)) != 1:
                    outcomes.append(next((s for s in values if s not in ("planned", "matched")), "partial_mapping"))
                elif write and values[0] == "planned":
                    pending.append(group)
                    outcomes.append("inserted")
                else:
                    outcomes.append(values[0])

            # Flush parents before their versions. A failure rolls back the whole batch.
            for rows in zip(*pending):
                session.add_all(MODELS[r.entity](**r.values) for r in rows)
                await session.flush()
                session.add_all(LegacyIdMap(
                    source_system=self.source, source_entity=r.entity, legacy_id=r.legacy_id,
                    target_uuid=r.target_id, checksum=r.checksum,
                ) for r in rows)
            return outcomes

    async def has_active_config(self, kb_ids):
        async with self.sessions() as session:
            active = select(KnowledgeBase.id).where(
                KnowledgeBase.org_id == LEGACY_ORG_ID, KnowledgeBase.id.in_(kb_ids),
                KnowledgeBase.active_embedding_config_id.is_not(None),
            )
            return await session.scalar(select(active.exists()))

    async def embedding_config(self, config_id):
        async with self.sessions() as session:
            return await session.get(EmbeddingConfig, config_id)

    async def vector_inventory(self, config_id, kb_ids):
        # Start from the vectors so an unexpected row cannot disappear in an inner join.
        # Compute validity in PostgreSQL without loading 1024 floats per chunk.
        query = (
            select(Chunk.version_id, ChunkEmbedding.chunk_id, func.vector_norm(ChunkEmbedding.embedding) > 0)
            .select_from(ChunkEmbedding)
            .outerjoin(Chunk, and_(
                Chunk.org_id == ChunkEmbedding.org_id, Chunk.kb_id == ChunkEmbedding.kb_id,
                Chunk.id == ChunkEmbedding.chunk_id,
            ))
            .where(ChunkEmbedding.org_id == LEGACY_ORG_ID, ChunkEmbedding.kb_id.in_(kb_ids),
                   ChunkEmbedding.embedding_config_id == config_id)
        )
        async with self.sessions() as session:
            return (await session.execute(query)).all()

    async def chunk_texts(self, kb_id, version_id, chunk_ids):
        async with self.sessions() as session:
            rows = await session.execute(select(Chunk.id, Chunk.text).where(
                Chunk.org_id == LEGACY_ORG_ID, Chunk.kb_id == kb_id,
                Chunk.version_id == version_id, Chunk.id.in_(chunk_ids),
            ))
            return dict(rows.all())

    async def target_counts(self, kb_ids):
        counts = Counter()
        async with self.sessions() as session:
            for entity, model in MODELS.items():
                scope = model.id if entity == "project" else model.kb_id
                counts[entity] = await session.scalar(
                    select(func.count()).select_from(model)
                    .where(model.org_id == LEGACY_ORG_ID, scope.in_(kb_ids))
                )
        return counts
