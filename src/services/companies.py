"""EXT-03.H: the companies on this platform, and the one-time links that start a new one.

Only the owner of the platform's own company comes here. A new company is made when its owner joins, so a link that
nobody used leaves nothing behind, and no link gives away a company that already exists.
"""
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from db.tenant import bind_tenant
from models.relational import MemberInvitation, Membership, Organization, UsagePolicy, User
from services import auth, invitations

LISTED = 500  # the newest ones
WAITING = MemberInvitation.company_slug.is_not(None), MemberInvitation.accepted_at.is_(None)


async def starting_limits(session, tenant):
    """What a new company may use: the limits and prices of the platform's own, which were reviewed on the server."""
    await bind_tenant(session, tenant)
    limits = await session.scalar(select(UsagePolicy.limits).where(UsagePolicy.org_id == tenant.org_id))
    await session.rollback()  # leaves the tenant role, which cannot reach accounts
    if not limits or not limits["enabled"]:  # without limits no assistant of the new company would ever answer
        raise HTTPException(status_code=409, detail="limits_not_set")
    return limits


async def invite(session, tenant, name, slug, email):
    """(invitation, token). A new link for the same company and email replaces the earlier one, which stops working."""
    limits = await starting_limits(session, tenant)
    row, (token, link) = None, invitations.new_link(tenant.user_id)
    link.update(company_name=name, limits=limits)
    if not await session.scalar(select(Organization.id).where(Organization.slug == slug)):
        row = await session.scalar(insert(MemberInvitation).values(company_slug=slug, email=email, role=auth.Role.OWNER.value, **link)
            .on_conflict_do_update(index_elements=["company_slug"], index_where=MemberInvitation.accepted_at.is_(None), set_=link,
                                   where=MemberInvitation.email == email)  # not when the name is promised to somebody else
            .returning(MemberInvitation))
    if row is None:
        raise HTTPException(status_code=409, detail="Company address already taken")
    await session.commit()
    return row, token


async def listing(session):
    """(companies with the email of their owner, links whose owner has not joined yet)."""
    companies = await session.execute(select(Organization, User.email).join(Membership, Membership.org_id == Organization.id)
        .join(User, User.id == Membership.user_id).where(Membership.role == auth.Role.OWNER.value, Organization.status == "ACTIVE")
        .order_by(Organization.created_at.desc(), Organization.id).limit(LISTED))
    waiting = await session.scalars(select(MemberInvitation).where(*WAITING)
        .order_by(MemberInvitation.created_at.desc(), MemberInvitation.id).limit(LISTED))
    return companies.all(), waiting.all()


async def cancel(session, invitation_id):
    result = await session.execute(delete(MemberInvitation).where(*WAITING, MemberInvitation.id == invitation_id))
    await session.commit()
    return result.rowcount == 1
