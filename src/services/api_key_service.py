"""High-entropy integration keys; raw credentials are returned once, never stored."""
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from uuid import UUID
from fastapi import HTTPException
from sqlalchemy import select
from models.relational import ApiKey, ApiKeyAssistant, Membership, Organization, User
from services.auth import Role, TenantContext

TOKEN = re.compile(r"mr_live_([a-f0-9]{12})_[A-Za-z0-9_-]{43}")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def issue_secret():
    prefix = secrets.token_hex(6)
    return prefix, f"mr_live_{prefix}_{secrets.token_urlsafe(32)}"


@dataclass(frozen=True)
class KeyPrincipal:
    key_id: UUID
    tenant: TenantContext
    scopes: tuple


async def authenticate_key(session, secret, *, lock=False):
    value = secret.get_secret_value()
    match = TOKEN.fullmatch(value)
    statement = select(ApiKey).where(ApiKey.prefix == (match[1] if match else ""))
    if lock:
        statement = statement.with_for_update()
    key = await session.scalar(statement)
    if (not hmac.compare_digest(digest(value), key.key_digest if key else "0" * 64)
            or not match or key is None or key.revoked_at is not None):
        raise HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate":"Bearer"})
    query = (select(Membership.role).join(Organization, Organization.id == Membership.org_id)
        .join(User, User.id == Membership.user_id).where(Membership.org_id == key.org_id,
            Membership.user_id == key.issuer_id, Organization.status == "ACTIVE", User.status == "ACTIVE"))
    if lock:
        query = query.with_for_update(read=True, of=[Membership])
    role = await session.scalar(query)
    if role not in ("OWNER", "ADMIN"):
        raise HTTPException(401, "Invalid credentials")
    return KeyPrincipal(key.id, TenantContext(key.issuer_id, key.org_id, Role(role)), tuple(key.scopes))


async def require_assistant_grant(session, principal, assistant_id):
    if "chat:write" not in principal.scopes:
        raise HTTPException(403, "Insufficient scope")
    allowed = await session.scalar(select(ApiKeyAssistant.assistant_id).where(
        ApiKeyAssistant.org_id == principal.tenant.org_id, ApiKeyAssistant.key_id == principal.key_id,
        ApiKeyAssistant.assistant_id == assistant_id))
    if allowed is None:
        raise HTTPException(404, "Assistant not found")
