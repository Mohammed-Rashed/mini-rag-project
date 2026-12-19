"""Account and organization endpoints for the PostgreSQL dashboard API."""
import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from repositories.membership_repository import MembershipRepository
from routes.projects import require_writable
from services import auth

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class PrivateValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private_handler(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Validation exceptions can contain the submitted password/token.
                raise HTTPException(status_code=422, detail="Invalid request") from None
        return private_handler


router = APIRouter(prefix="/api/v1", tags=["authentication"], route_class=PrivateValidationRoute)
bearer = HTTPBearer(auto_error=False)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: SecretStr

    def normalized(self, *, registered=False):
        email, password = self.email.strip().lower(), self.password.get_secret_value()
        if (not email.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in email)
                or not EMAIL.fullmatch(email)
                or len(password.encode("utf-8")) > 1024 or not password
                or (registered and len(password) < 12)):
            raise HTTPException(status_code=422, detail="Invalid email or password")
        return email, password


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh_token: SecretStr

    def token(self):
        value = self.refresh_token.get_secret_value()
        if not TOKEN.fullmatch(value):
            raise auth.unauthorized()
        return value


class OrganizationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=63, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class MemberChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: auth.Role


def identity(user):
    return {"id": user.id, "email": user.email}


def organization(org, role):
    return {"id": org.id, "name": org.name, "slug": org.slug, "role": role}


def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


async def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer),
                       session: AsyncSession = Depends(get_session)):
    if credentials is None or not TOKEN.fullmatch(credentials.credentials):
        raise auth.unauthorized()
    return await auth.authenticate(session, credentials.credentials)


async def tenant_context(org_id: UUID, user=Depends(current_user),
                         session: AsyncSession = Depends(get_session)):
    tenant = await MembershipRepository(session).tenant(user.id, org_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    return tenant


@router.post("/auth/register", status_code=201, dependencies=[Depends(require_writable)])
async def register(body: Credentials, response: Response, session: AsyncSession = Depends(get_session)):
    no_cache(response)
    return identity(await auth.register(session, *body.normalized(registered=True)))


@router.post("/auth/login", dependencies=[Depends(require_writable)])
async def login(body: Credentials, response: Response, session: AsyncSession = Depends(get_session)):
    no_cache(response)
    return await auth.login(session, *body.normalized())


@router.post("/auth/refresh", dependencies=[Depends(require_writable)])
async def refresh(body: RefreshRequest, response: Response, session: AsyncSession = Depends(get_session)):
    no_cache(response)
    return await auth.refresh(session, body.token())


@router.post("/auth/logout", status_code=204, dependencies=[Depends(require_writable)])
async def logout(body: RefreshRequest, session: AsyncSession = Depends(get_session)):
    await auth.logout(session, body.token())
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/me")
async def me(user=Depends(current_user), session: AsyncSession = Depends(get_session)):
    rows = await MembershipRepository(session).organizations(user.id)
    return {**identity(user), "memberships": [organization(org, role) for org, role in rows]}


@router.get("/organizations")
async def organizations(user=Depends(current_user), session: AsyncSession = Depends(get_session)):
    return [organization(org, role) for org, role in await MembershipRepository(session).organizations(user.id)]


@router.post("/organizations", status_code=201, dependencies=[Depends(require_writable)])
async def create_organization(body: OrganizationCreate, user=Depends(current_user),
                              session: AsyncSession = Depends(get_session)):
    org = await MembershipRepository(session).create(user.id, body.name, body.slug)
    if org is None:
        raise HTTPException(status_code=409, detail="Organization slug already exists")
    await session.commit()
    return organization(org, auth.Role.OWNER)


@router.get("/organizations/{org_id}/members")
async def members(tenant=Depends(tenant_context), session: AsyncSession = Depends(get_session)):
    tenant.require(auth.Role.OWNER, auth.Role.ADMIN)
    return [{"id": user, "email": email, "role": role}
            for user, email, role in await MembershipRepository(session).members(tenant)]


@router.put("/organizations/{org_id}/members/{user_id}", status_code=204,
            dependencies=[Depends(require_writable)])
async def set_member(user_id: UUID, body: MemberChange, tenant=Depends(tenant_context),
                     session: AsyncSession = Depends(get_session)):
    tenant.require(auth.Role.OWNER)
    if body.role == auth.Role.OWNER:
        raise HTTPException(status_code=403, detail="Owner role cannot be assigned")
    if not await MembershipRepository(session).set_member(tenant, user_id, body.role):
        raise HTTPException(status_code=404, detail="Member unavailable")
    await session.commit()
    return Response(status_code=204)


@router.delete("/organizations/{org_id}/members/{user_id}", status_code=204,
               dependencies=[Depends(require_writable)])
async def remove_member(user_id: UUID, tenant=Depends(tenant_context),
                         session: AsyncSession = Depends(get_session)):
    tenant.require(auth.Role.OWNER)
    if not await MembershipRepository(session).remove_member(tenant, user_id):
        raise HTTPException(status_code=404, detail="Member unavailable")
    await session.commit()
    return Response(status_code=204)
