"""EXT-03.H: the owner of the platform's own company adds the companies that use it."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from models.relational import Organization
from routes.auth import OrganizationCreate, PrivateValidationRoute, no_cache, normalized_email, tenant_context
from routes.invitations import serialize
from routes.projects import require_writable
from services import auth, companies

router = APIRouter(prefix="/api/v1/organizations/{org_id}/companies", tags=["companies"], route_class=PrivateValidationRoute)


class NewCompany(OrganizationCreate):
    email: str = Field(max_length=254)


async def platform_owner(request: Request, tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    """The owner of the company that the PLATFORM_COMPANY setting names. In every other company this does not exist."""
    platform = getattr(request.app.state, "platform_company", None)
    if not platform or await session.scalar(select(Organization.slug).where(Organization.id == tenant.org_id)) != platform:
        raise HTTPException(status_code=404, detail="Not found")
    return tenant.require(auth.Role.OWNER)


def invited(row):
    return {**serialize(row), "name": row.company_name, "slug": row.company_slug}


@router.get("", dependencies=[Depends(platform_owner)])
async def listing(session: AsyncSession = Depends(get_session)):
    """Names and owners only: nothing here opens the data of another company. A link itself is never shown again."""
    rows, waiting = await companies.listing(session)
    return {"companies": [{"id": org.id, "name": org.name, "slug": org.slug, "owner": email, "created_at": org.created_at}
                          for org, email in rows], "invitations": [invited(row) for row in waiting]}


@router.post("", status_code=201, dependencies=[Depends(require_writable)])
async def invite(body: NewCompany, response: Response, tenant=Depends(platform_owner), session: AsyncSession = Depends(get_session)):
    """`token` goes to the person who will own the company, which starts when they join, once within 7 days."""
    no_cache(response)
    row, token = await companies.invite(session, tenant, body.name, body.slug, normalized_email(body.email))
    return {**invited(row), "token": token}


@router.delete("/invitations/{invitation_id}", status_code=204, dependencies=[Depends(require_writable), Depends(platform_owner)])
async def cancel(invitation_id: UUID, session: AsyncSession = Depends(get_session)):
    if not await companies.cancel(session, invitation_id):
        raise HTTPException(status_code=404, detail="Invitation unavailable")
    return Response(status_code=204)
