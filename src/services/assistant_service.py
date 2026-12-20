from fastapi import HTTPException
from repositories.project_repository import ProjectRepository
from services.assistant_settings import AssistantSettings
from services.auth import Role


class AssistantService:
    def __init__(self, repo, tenant):
        self.repo, self.tenant = repo, tenant

    async def checked_kb(self, kb_id):
        kb = await ProjectRepository(self.repo.session, self.tenant.org_id).get(kb_id, lock=True)
        if kb is None:
            raise HTTPException(404, "Knowledge base not found")

    async def get(self, assistant_id, *, lock=False):
        value = await self.repo.get(assistant_id, lock=lock)
        if value is None:
            raise HTTPException(404, "Assistant not found")
        return value

    async def create(self, body):
        self.tenant.require(Role.OWNER, Role.ADMIN, Role.EDITOR)
        await self.checked_kb(body.kb_id)
        value = await self.repo.create(body)
        if value is None:
            raise HTTPException(409, "Assistant public ID unavailable")
        await self.repo.session.commit()
        return value

    async def update(self, assistant_id, body):
        self.tenant.require(Role.OWNER, Role.ADMIN, Role.EDITOR)
        # Publishing or explicitly unpublishing is an administrative operation.
        if body.status is not None:
            self.tenant.require(Role.OWNER, Role.ADMIN)
        value = await self.get(assistant_id, lock=True)
        if value.revision != body.expected_revision:
            raise HTTPException(409, "Assistant revision changed; reload before updating")
        await self.checked_kb(body.kb_id or value.kb_id)
        settings = dict(value.settings)
        if body.settings is not None:
            settings.update(body.settings.model_dump(exclude_unset=True))
            settings = AssistantSettings.model_validate(settings).model_dump()
        changed = (settings != value.settings or (body.name is not None and body.name != value.name)
                   or (body.kb_id is not None and body.kb_id != value.kb_id))
        status = body.status or ("DRAFT" if changed else value.status)
        if changed or status != value.status:
            value.name, value.kb_id = body.name or value.name, body.kb_id or value.kb_id
            value.settings, value.status = settings, status
            value.revision += 1
        await self.repo.session.commit()
        return value

    async def archive(self, assistant_id, expected_revision):
        self.tenant.require(Role.OWNER, Role.ADMIN)
        value = await self.get(assistant_id, lock=True)
        if value.revision != expected_revision:
            raise HTTPException(409, "Assistant revision changed; reload before deleting")
        value.status, value.revision = "ARCHIVED", value.revision + 1
        await self.repo.session.commit()
