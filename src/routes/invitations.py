"""EXT-03.G: invite somebody to the team with a link, and join with it."""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from helpers.config import get_settings
from routes.auth import (TOKEN, MemberChange, PrivateValidationRoute, browser_tokens, checked_password, cookie_mode, no_cache,
                         normalized_email, tenant_context)
from routes.projects import require_writable
from services import auth, invitations

router = APIRouter(prefix="/api/v1", tags=["authentication"], route_class=PrivateValidationRoute)


class NewInvitation(MemberChange):
    email: str = Field(max_length=254)


class InvitationLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: SecretStr

    def value(self):
        value = self.token.get_secret_value()
        if not TOKEN.fullmatch(value):
            raise HTTPException(status_code=404, detail="Invitation unavailable")
        return value


class Acceptance(InvitationLink):
    password: SecretStr


def owner(tenant=Depends(tenant_context)):
    return tenant.require(auth.Role.OWNER)


def serialize(row):
    return {"id": row.id, "email": row.email, "role": row.role, "expires_at": row.expires_at,
            "expired": row.expires_at <= datetime.now(timezone.utc)}


@router.get("/organizations/{org_id}/invitations")
async def invited(tenant=Depends(owner), session: AsyncSession = Depends(get_session)):
    """Invitations nobody accepted yet, also those whose link has expired. A link itself is never shown again."""
    return [serialize(row) for row in await invitations.listing(session, tenant)]


@router.post("/organizations/{org_id}/invitations", status_code=201, dependencies=[Depends(require_writable)])
async def invite(body: NewInvitation, response: Response, tenant=Depends(owner), session: AsyncSession = Depends(get_session)):
    """The owner sends `token` to this person, who can join once within 7 days. An earlier link for the email stops working."""
    no_cache(response)
    if body.role == auth.Role.OWNER:
        raise HTTPException(status_code=403, detail="Owner role cannot be assigned")
    row, token = await invitations.create(session, tenant, normalized_email(body.email), body.role)
    return {**serialize(row), "token": token}


@router.delete("/organizations/{org_id}/invitations/{invitation_id}", status_code=204, dependencies=[Depends(require_writable)])
async def cancel(invitation_id: UUID, tenant=Depends(owner), session: AsyncSession = Depends(get_session)):
    if not await invitations.cancel(session, tenant, invitation_id):
        raise HTTPException(status_code=404, detail="Invitation unavailable")
    return Response(status_code=204)


# The token travels in the body: addresses are kept in logs and browser histories.
@router.post("/auth/invitations/preview")
async def preview(body: InvitationLink, response: Response, session: AsyncSession = Depends(get_session)):
    """Who invites, and for which email. Looking does not use the link up."""
    no_cache(response)
    row, organization, has_account = await invitations.preview(session, body.value())
    return {"organization": {"name": organization.name, "slug": organization.slug}, "email": row.email, "role": row.role,
            "has_account": has_account}


@router.post("/auth/invitations/accept", dependencies=[Depends(require_writable)])
async def accept(body: Acceptance, request: Request, response: Response,
                 session: AsyncSession = Depends(get_session), settings=Depends(get_settings)):
    """Join with a new password, or with the password of the account that has this email. Signs in like `/auth/login`."""
    no_cache(response)
    browser = cookie_mode(request)
    tokens = await invitations.accept(session, body.value(), checked_password(body.password))
    return browser_tokens(response, tokens, settings) if browser else tokens
