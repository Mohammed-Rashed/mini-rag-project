from datetime import datetime, timezone
from sqlalchemy import func, select, update
from models.relational import ApiKey, ApiKeyAssistant, Assistant, KnowledgeBase
from repositories.assistant_repository import AssistantRepository
from services.api_key_service import digest, issue_secret


class ApiKeyRepository:
    def __init__(self, session, tenant):
        self.session, self.tenant = session, tenant

    async def create(self, body):
        query = AssistantRepository(self.session, self.tenant.org_id).visible().where(
            Assistant.id.in_(body.assistant_ids)).with_for_update(read=True, of=[Assistant, KnowledgeBase])
        values = list(await self.session.scalars(query))
        if {v.id for v in values} != set(body.assistant_ids):
            return None
        prefix, secret = issue_secret()
        value = ApiKey(org_id=self.tenant.org_id, issuer_id=self.tenant.user_id, name=body.name,
                       prefix=prefix, key_digest=digest(secret), scopes=body.scopes)
        self.session.add(value)
        await self.session.flush()
        self.session.add_all([ApiKeyAssistant(org_id=self.tenant.org_id, key_id=value.id, assistant_id=key)
                              for key in body.assistant_ids])
        await self.session.commit()
        return value, secret

    async def page(self, page, size):
        query = select(ApiKey).where(ApiKey.org_id == self.tenant.org_id)
        count = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        values = list(await self.session.scalars(query.order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
                                               .offset((page - 1) * size).limit(size)))
        refs = (await self.session.execute(select(ApiKeyAssistant.key_id, ApiKeyAssistant.assistant_id).where(
            ApiKeyAssistant.org_id == self.tenant.org_id, ApiKeyAssistant.key_id.in_([v.id for v in values])))).all()
        return values, refs, (count + size - 1) // size

    async def revoke(self, key_id):
        result = await self.session.execute(update(ApiKey).where(ApiKey.org_id == self.tenant.org_id,
            ApiKey.id == key_id).values(revoked_at=func.coalesce(ApiKey.revoked_at, datetime.now(timezone.utc))))
        await self.session.commit()
        return result.rowcount == 1
