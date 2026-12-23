"""EXT-03.G: one-time links that let somebody join an organization's team.

Registration does not prove who owns an email address, so an email alone never gives access: whoever joins holds the
link the owner sent. The link's token is shown once and only its digest is stored.
"""
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from models.relational import MemberInvitation, Membership, Organization, User
from services import auth

TTL = timedelta(days=7)
MAX_OPEN = 50  # per organization, besides the one being made


def open_ones(tenant):
    return MemberInvitation.org_id == tenant.org_id, MemberInvitation.accepted_at.is_(None)


async def create(session, tenant, email, role):
    """(invitation, token). A new link for the same email replaces the earlier one, which stops working."""
    if await session.scalar(select(User.id).join(Membership, Membership.user_id == User.id)
                            .where(Membership.org_id == tenant.org_id, User.email == email)):
        raise HTTPException(status_code=409, detail="Already a member; change the role instead")
    if await session.scalar(select(func.count()).select_from(MemberInvitation)
                            .where(*open_ones(tenant), MemberInvitation.email != email)) >= MAX_OPEN:
        raise HTTPException(status_code=429, detail="Too many open invitations; cancel some first")
    now, token = datetime.now(timezone.utc), secrets.token_urlsafe(32)
    link = dict(role=role.value, token_digest=auth.digest(token), created_by=tenant.user_id, created_at=now, expires_at=now + TTL)
    row = await session.scalar(insert(MemberInvitation).values(org_id=tenant.org_id, email=email, **link)
        .on_conflict_do_update(index_elements=["org_id", "email"], index_where=MemberInvitation.accepted_at.is_(None), set_=link)
        .returning(MemberInvitation))
    await session.commit()
    return row, token


async def listing(session, tenant):
    return (await session.scalars(select(MemberInvitation).where(*open_ones(tenant))
                                  .order_by(MemberInvitation.created_at.desc(), MemberInvitation.id))).all()


async def cancel(session, tenant, invitation_id):
    result = await session.execute(delete(MemberInvitation).where(*open_ones(tenant), MemberInvitation.id == invitation_id))
    await session.commit()
    return result.rowcount == 1


async def find(session, token, *, lock=False):
    """(invitation, organization) of a link that still works. 410: it was used. 404: any other reason, not told apart."""
    query = select(MemberInvitation, Organization).join(Organization, Organization.id == MemberInvitation.org_id).where(
        MemberInvitation.token_digest == auth.digest(token), Organization.status == "ACTIVE")
    found = (await session.execute(query.with_for_update(of=MemberInvitation) if lock else query)).first()
    if found and found[0].accepted_at is not None:
        raise HTTPException(status_code=410, detail="Invitation already used")
    if not found or found[0].expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=404, detail="Invitation unavailable")
    return found


async def preview(session, token):
    """What the person sees before joining, and whether they have an account whose password is asked."""
    invitation, organization = await find(session, token)
    known = await session.scalar(select(User.id).where(User.email == invitation.email))
    return invitation, organization, known is not None


async def accept(session, token, password):
    """Join and sign in. A new person chooses the password; somebody with an account proves it is theirs."""
    invitation, _ = await find(session, token)
    user = await session.scalar(select(User).where(User.email == invitation.email))
    account = (user.id, user.password_hash) if user else None
    await session.rollback()
    # Hashing is slow on purpose, so it runs outside the transaction, and only for somebody who holds a working link.
    if account:
        if not await run_in_threadpool(auth.verify_password, password, account[1]):
            raise auth.unauthorized()
    elif len(password) < auth.MIN_PASSWORD:
        raise HTTPException(status_code=422, detail="Password too short")
    else:
        password_hash = await run_in_threadpool(auth.hash_password, password)
    async with session.begin():
        invitation, _ = await find(session, token, lock=True)  # cancelled, replaced or used meanwhile
        if account:
            user_id = await session.scalar(select(User.id).where(
                User.id == account[0], User.password_hash == account[1], User.status == "ACTIVE"))
        else:
            user_id = await session.scalar(insert(User).values(email=invitation.email, password_hash=password_hash)
                                           .on_conflict_do_nothing(index_elements=["email"]).returning(User.id))
        if user_id is None:  # disabled, or registered a moment ago by somebody else: this password proves nothing there
            raise auth.unauthorized()
        await session.execute(insert(Membership).values(org_id=invitation.org_id, user_id=user_id, role=invitation.role)
                              .on_conflict_do_nothing(index_elements=["org_id", "user_id"]))
        invitation.accepted_at, invitation.accepted_by = datetime.now(timezone.utc), user_id
        return auth.start_session(session, user_id)
