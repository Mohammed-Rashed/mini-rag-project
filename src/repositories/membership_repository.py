"""Organization access always starts from the authenticated user and membership."""
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from models.relational import Membership, Organization, User
from services.auth import Role, TenantContext


class MembershipRepository:
    def __init__(self, session):
        self.session = session

    async def tenant(self, user_id, org_id):
        role = await self.session.scalar(select(Membership.role).join(
            Organization, Organization.id == Membership.org_id
        ).where(Membership.user_id == user_id, Membership.org_id == org_id,
                Organization.status == "ACTIVE"))
        return TenantContext(user_id, org_id, Role(role)) if role else None

    async def organizations(self, user_id):
        rows = await self.session.execute(select(Organization, Membership.role).join(
            Membership, Membership.org_id == Organization.id
        ).where(Membership.user_id == user_id, Organization.status == "ACTIVE")
            .order_by(Organization.slug))
        return rows.all()

    async def create(self, user_id, name, slug):
        org = await self.session.scalar(insert(Organization).values(name=name, slug=slug)
            .on_conflict_do_nothing(index_elements=["slug"]).returning(Organization))
        if org is not None:
            self.session.add(Membership(org_id=org.id, user_id=user_id, role=Role.OWNER.value))
        return org

    async def members(self, tenant):
        rows = await self.session.execute(select(User.id, User.email, Membership.role).join(
            Membership, Membership.user_id == User.id
        ).where(Membership.org_id == tenant.org_id).order_by(User.email))
        return rows.all()

    async def set_member(self, tenant, user_id, role):
        user = await self.session.scalar(select(User.id).where(User.id == user_id, User.status == "ACTIVE"))
        if user is None:
            return False
        stmt = insert(Membership).values(org_id=tenant.org_id, user_id=user_id, role=role.value)
        result = await self.session.execute(stmt.on_conflict_do_update(
            index_elements=["org_id", "user_id"], set_={"role": role.value},
            where=Membership.role != Role.OWNER.value,
        ))
        return result.rowcount == 1

    async def add_member(self, tenant, email, role):
        """EXT-03.B: add an existing active account by email. None: no such account; False: already a member."""
        user = await self.session.scalar(select(User.id).where(User.email == email, User.status == "ACTIVE"))
        if user is None:
            return None
        stmt = insert(Membership).values(org_id=tenant.org_id, user_id=user, role=role.value)
        result = await self.session.execute(stmt.on_conflict_do_nothing(index_elements=["org_id", "user_id"]))
        return user if result.rowcount == 1 else False

    async def remove_member(self, tenant, user_id):
        result = await self.session.execute(delete(Membership).where(
            Membership.org_id == tenant.org_id, Membership.user_id == user_id,
            Membership.role != Role.OWNER.value,
        ))
        return result.rowcount == 1
