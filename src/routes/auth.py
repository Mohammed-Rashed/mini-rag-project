"""Account and organization endpoints for the PostgreSQL dashboard API."""
import re
from typing import Optional
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from helpers.config import get_settings
from repositories.membership_repository import MembershipRepository
from routes.projects import require_writable
from services import auth

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Browser dashboard sessions keep the refresh token in this HttpOnly cookie, scoped to
# the auth endpoints only. JSON-body refresh tokens remain supported for API clients.
REFRESH_COOKIE = "mr_refresh"
COOKIE_PATH = "/api/v1/auth"
COOKIE_MODE_HEADER = "X-Auth-Mode"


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


class NewMember(MemberChange):
    email: str = Field(max_length=254)

    def normalized(self):
        email = self.email.strip().lower()
        if not email.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in email) or not EMAIL.fullmatch(email):
            raise HTTPException(status_code=422, detail="Invalid email")
        return email


def identity(user):
    return {"id": user.id, "email": user.email}


def organization(org, role):
    return {"id": org.id, "name": org.name, "slug": org.slug, "role": role}


def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def cookie_mode(request: Request) -> bool:
    """Opt-in for the browser cookie flow, with CSRF defenses.

    The custom header cannot be sent cross-site without a CORS preflight, which this
    API never grants. SameSite=Strict, Origin/Host matching and Fetch Metadata are
    additional layers; the cookie is never accepted without this header.
    """
    if request.headers.get(COOKIE_MODE_HEADER) != "cookie":
        return False
    origin = request.headers.get("Origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("Host"):
        raise HTTPException(status_code=403, detail="Cross-origin request")
    if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
        raise HTTPException(status_code=403, detail="Cross-origin request")
    return True


def set_refresh_cookie(response, token, settings):
    response.set_cookie(REFRESH_COOKIE, token, max_age=int(auth.REFRESH_TTL.total_seconds()), path=COOKIE_PATH,
                        secure=settings.AUTH_COOKIE_SECURE, httponly=True, samesite="strict")


def clear_refresh_cookie(response, settings):
    response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH, secure=settings.AUTH_COOKIE_SECURE,
                           httponly=True, samesite="strict")


def browser_tokens(response, tokens, settings):
    set_refresh_cookie(response, tokens["refresh_token"], settings)
    return {key: value for key, value in tokens.items() if key != "refresh_token"}


def cookie_unauthorized(settings):
    cleared = Response()
    clear_refresh_cookie(cleared, settings)
    error = auth.unauthorized()
    error.headers = {**(error.headers or {}), "Set-Cookie": cleared.headers["set-cookie"]}
    return error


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
    if tenant.role == auth.Role.AGENT:
        # EXT-03.B: support agents reach only the inbox (staff_context), never settings, keys or documents.
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    return tenant


async def staff_context(org_id: UUID, user=Depends(current_user), session: AsyncSession = Depends(get_session)):
    """EXT-03.B: owners, admins and support agents may work the customer inbox."""
    tenant = await MembershipRepository(session).tenant(user.id, org_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    return tenant.require(auth.Role.OWNER, auth.Role.ADMIN, auth.Role.AGENT)


@router.post("/auth/register", status_code=201, dependencies=[Depends(require_writable)])
async def register(body: Credentials, response: Response, session: AsyncSession = Depends(get_session)):
    no_cache(response)
    return identity(await auth.register(session, *body.normalized(registered=True)))


@router.post("/auth/login", dependencies=[Depends(require_writable)])
async def login(body: Credentials, request: Request, response: Response,
                session: AsyncSession = Depends(get_session), settings=Depends(get_settings)):
    no_cache(response)
    browser = cookie_mode(request)
    tokens = await auth.login(session, *body.normalized())
    return browser_tokens(response, tokens, settings) if browser else tokens


@router.post("/auth/refresh", dependencies=[Depends(require_writable)])
async def refresh(request: Request, response: Response, body: Optional[RefreshRequest] = None,
                  refresh_cookie: Optional[str] = Cookie(None, alias=REFRESH_COOKIE),
                  session: AsyncSession = Depends(get_session), settings=Depends(get_settings)):
    no_cache(response)
    if body is not None:
        return await auth.refresh(session, body.token())
    if not cookie_mode(request):
        raise auth.unauthorized()
    if refresh_cookie is None or not TOKEN.fullmatch(refresh_cookie):
        raise cookie_unauthorized(settings)
    try:
        tokens = await auth.refresh(session, refresh_cookie)
    except HTTPException as error:
        if error.status_code == 401:
            raise cookie_unauthorized(settings) from None
        raise
    return browser_tokens(response, tokens, settings)


@router.post("/auth/logout", status_code=204, dependencies=[Depends(require_writable)])
async def logout(request: Request, body: Optional[RefreshRequest] = None,
                 refresh_cookie: Optional[str] = Cookie(None, alias=REFRESH_COOKIE),
                 session: AsyncSession = Depends(get_session), settings=Depends(get_settings)):
    result = Response(status_code=204, headers={"Cache-Control": "no-store"})
    if body is not None:
        await auth.logout(session, body.token())
        return result
    if not cookie_mode(request):
        raise auth.unauthorized()
    if refresh_cookie is not None and TOKEN.fullmatch(refresh_cookie):
        await auth.logout(session, refresh_cookie)
    clear_refresh_cookie(result, settings)
    return result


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


@router.post("/organizations/{org_id}/members", status_code=201, dependencies=[Depends(require_writable)])
async def add_member(body: NewMember, response: Response, tenant=Depends(tenant_context),
                     session: AsyncSession = Depends(get_session)):
    """EXT-03.B: the owner adds someone who already has an account (for example a support agent) by email."""
    no_cache(response)
    tenant.require(auth.Role.OWNER)
    if body.role == auth.Role.OWNER:
        raise HTTPException(status_code=403, detail="Owner role cannot be assigned")
    email = body.normalized()
    user = await MembershipRepository(session).add_member(tenant, email, body.role)
    if user is None:
        raise HTTPException(status_code=404, detail="No active account uses this email; ask them to register first")
    if user is False:
        raise HTTPException(status_code=409, detail="Already a member; change the role instead")
    await session.commit()
    return {"id": user, "email": email, "role": body.role.value}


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
