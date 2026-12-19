"""Insert-only legacy import and explicit, transactional staging activation."""
from collections import Counter
from hashlib import sha256

from sqlalchemy import and_, func, or_, select, tuple_

from models.relational import (
    LEGACY_ORG_ID, Chunk, ChunkEmbedding, Document, DocumentVersion, EmbeddingConfig,
    KnowledgeBase, LegacyIdMap, Organization,
)


MODELS = {"project": KnowledgeBase, "asset": Document, "version": DocumentVersion, "chunk": Chunk}


class StagingConflict(Exception):
    """The target no longer matches the verified, unpublished import."""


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

    async def stage_cutover(self, config_id, kb_ids, versions, chunks):
        """Only publish complete version-one copies. Conflicts abort the whole selection."""
        if not kb_ids or {row["kb_id"] for row in versions.values()} != kb_ids:
            raise StagingConflict
        async with self.sessions.begin() as session:
            # Lock parents first. Concurrent inserts must also satisfy the scoped FKs.
            async def locked(model, scope):
                query = select(model).where(
                    model.org_id == LEGACY_ORG_ID, scope.in_(kb_ids)
                ).order_by(model.id).with_for_update()
                return {row.id: row for row in await session.scalars(query)}

            projects = await locked(KnowledgeBase, KnowledgeBase.id)
            documents = await locked(Document, Document.kb_id)
            stored = await locked(DocumentVersion, DocumentVersion.kb_id)
            if (projects.keys() != kb_ids or any(kb.status != "ACTIVE" for kb in projects.values())
                    or stored.keys() != versions.keys()
                    or documents.keys() != {row["document_id"] for row in versions.values()}):
                raise StagingConflict

            # Check the exact chunk identities and text again inside the publication transaction.
            query = (
                select(Chunk.version_id, Chunk.id, Chunk.text, ChunkEmbedding.chunk_id)
                .outerjoin(ChunkEmbedding, and_(
                    ChunkEmbedding.org_id == Chunk.org_id, ChunkEmbedding.kb_id == Chunk.kb_id,
                    ChunkEmbedding.chunk_id == Chunk.id, ChunkEmbedding.embedding_config_id == config_id,
                    func.vector_norm(ChunkEmbedding.embedding) > 0,
                ))
                .where(Chunk.org_id == LEGACY_ORG_ID, Chunk.kb_id.in_(kb_ids))
                .with_for_update(read=True, of=Chunk)
            )
            count = 0
            async for version_id, key, text, embedded in await session.stream(query):
                if embedded is None or chunks.get(version_id, {}).get(key) != sha256(text.encode()).digest():
                    raise StagingConflict
                count += 1
            if count != sum(len(batch) for batch in chunks.values()):
                raise StagingConflict

            for key, version in stored.items():
                document = documents[version.document_id]
                if (any(getattr(version, field) != value for field, value in versions[key].items())
                        or document.checksum != version.checksum or not chunks.get(key)):
                    raise StagingConflict
                state = (document.active_version_id, document.status, version.state)
                current = projects[version.kb_id].active_embedding_config_id
                if current == config_id and state == (key, "READY", "READY"):
                    continue
                if current is not None or state != (None, "UPLOADED", "UPLOADED"):
                    raise StagingConflict
                document.active_version_id = key
                document.status = version.state = "READY"

            activated = 0
            for kb in projects.values():
                if kb.active_embedding_config_id is None:
                    kb.active_embedding_config_id = config_id
                    kb.content_epoch += 1
                    activated += 1
            return activated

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
