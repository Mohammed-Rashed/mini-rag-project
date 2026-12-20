"""Revalidate authenticated access and immutable KB state around provider calls."""
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from fastapi import HTTPException

from db.tenant import bind_tenant
from models.relational import EmbeddingConfig
from repositories.membership_repository import MembershipRepository
from repositories.project_repository import ProjectRepository
from services.auth import authenticate


@dataclass(frozen=True)
class KnowledgeSnapshot:
    org_id: UUID
    kb_id: UUID
    epoch: int
    config_id: Optional[UUID]
    provider: Optional[str] = None
    model: Optional[str] = None
    dimension: Optional[int] = None
    distance: Optional[str] = None
    preprocessing_version: Optional[str] = None
    config_hash: Optional[str] = None


class RAGRepository:
    def __init__(self, sessions, tenant, kb_id, token):
        self.sessions, self.tenant, self.kb_id, self.token = sessions, tenant, kb_id, token

    async def authorized_tenant(self, session):
        user = await authenticate(session, self.token)
        if user.id != self.tenant.user_id:
            raise HTTPException(status_code=401, detail="Invalid session")
        tenant = await MembershipRepository(session).tenant(user.id, self.tenant.org_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="Organization not found")
        return tenant

    async def snapshot(self):
        async with self.sessions() as session:
            tenant = await self.authorized_tenant(session)
            await bind_tenant(session, tenant)
            kb = await ProjectRepository(session, tenant.org_id).get(self.kb_id)
            if kb is None:
                raise HTTPException(status_code=404, detail="Knowledge base not found")
            epoch, config_id = kb.content_epoch, kb.active_embedding_config_id
            # The tenant role cannot read the global config catalog. Reset the
            # transaction-local role before reading the server-resolved config ID.
            await session.rollback()
            if config_id is None:
                return KnowledgeSnapshot(tenant.org_id, self.kb_id, epoch, None)
            config = await session.get(EmbeddingConfig, config_id)
            if config is None:
                raise HTTPException(status_code=503, detail="Answer configuration unavailable")
            return KnowledgeSnapshot(tenant.org_id, self.kb_id, epoch, config_id,
                                     config.provider, config.model, config.dimension, config.distance,
                                     config.preprocessing_version, config.config_hash)

    async def validate(self, expected):
        if await self.snapshot() != expected:
            raise HTTPException(status_code=409, detail="Knowledge base changed; retry the question")
