"""Password verification and database-backed, rotating bearer sessions."""
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from uuid import UUID

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from models.relational import AuthSession, User

ACCESS_TTL = timedelta(minutes=15)
REFRESH_TTL = timedelta(days=7)
MIN_PASSWORD = 12  # characters, when a password is chosen


class Role(str, Enum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    EDITOR = "EDITOR"
    VIEWER = "VIEWER"
    AGENT = "AGENT"  # EXT-03.B: support inbox only


@dataclass(frozen=True)
class TenantContext:
    user_id: UUID
    org_id: UUID
    role: Role

    def require(self, *roles: Role):
        if self.role not in roles:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return self


def unauthorized():
    return HTTPException(status_code=401, detail="Invalid or expired credentials",
                         headers={"WWW-Authenticate": "Bearer"})


def _derive(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3,
                          dklen=32, maxmem=64*1024*1024)


def hash_password(password):
    salt = secrets.token_bytes(16)
    return f"scrypt$1${salt.hex()}${_derive(password, salt).hex()}"


# A missing account still takes the same password-verification path.
DUMMY_HASH = "scrypt$1$" + "00" * 16 + "$" + "00" * 32


def verify_password(password, encoded):
    try:
        algorithm, version, salt, key = encoded.split("$")
        if (algorithm, version) != ("scrypt", "1"):
            return False
        raw_salt, expected = bytes.fromhex(salt), bytes.fromhex(key)
        if len(raw_salt) != 16 or len(expected) != 32:
            return False
        return hmac.compare_digest(_derive(password, raw_salt), expected)
    except (ValueError, UnicodeError):
        return False


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def new_tokens(now, refresh_deadline=None):
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    deadline = refresh_deadline or now + REFRESH_TTL
    access_deadline = min(now + ACCESS_TTL, deadline)
    return (
        dict(access_token=access, refresh_token=refresh, token_type="bearer",
             expires_in=int((access_deadline - now).total_seconds())),
        dict(access_digest=digest(access), refresh_digest=digest(refresh),
             access_expires_at=access_deadline, refresh_expires_at=deadline),
    )


def start_session(session, user_id):
    """The tokens of a new sign-in. The caller has checked who it is, and commits."""
    response, fields = new_tokens(datetime.now(timezone.utc))
    session.add(AuthSession(user_id=user_id, **fields))
    return response


async def register(session, email, password):
    password_hash = await run_in_threadpool(hash_password, password)
    async with session.begin():
        result = await session.scalar(
            insert(User).values(email=email, password_hash=password_hash)
            .on_conflict_do_nothing(index_elements=["email"]).returning(User)
        )
        if result is None:
            raise HTTPException(status_code=409, detail="Account already exists")
    return result


async def login(session, email, password):
    user = await session.scalar(select(User).where(User.email == email))
    candidate = (user.id, user.password_hash) if user else (None, DUMMY_HASH)
    await session.rollback()
    valid = await run_in_threadpool(verify_password, password, candidate[1])
    if not valid or candidate[0] is None:
        raise unauthorized()
    async with session.begin():
        user = await session.scalar(select(User).where(
            User.id == candidate[0], User.password_hash == candidate[1], User.status == "ACTIVE",
        ))
        if user is None:
            raise unauthorized()
        return start_session(session, user.id)


async def refresh(session, token):
    async with session.begin():
        now = datetime.now(timezone.utc)
        # The row lock serializes rotation. A replay of the old digest cannot rotate again.
        current = await session.scalar(select(AuthSession).join(User, User.id == AuthSession.user_id).where(
            AuthSession.refresh_digest == digest(token), AuthSession.revoked_at.is_(None),
            AuthSession.refresh_expires_at > now, User.status == "ACTIVE",
        ).with_for_update(of=AuthSession))
        if current is None:
            raise unauthorized()
        response, fields = new_tokens(now, current.refresh_expires_at)
        for key, value in fields.items():
            setattr(current, key, value)
    return response


async def logout(session, token):
    async with session.begin():
        await session.execute(update(AuthSession).where(
            AuthSession.refresh_digest == digest(token), AuthSession.revoked_at.is_(None),
        ).values(revoked_at=datetime.now(timezone.utc)))


async def authenticate(session, token):
    now = datetime.now(timezone.utc)
    user = await session.scalar(select(User).join(AuthSession, AuthSession.user_id == User.id).where(
        AuthSession.access_digest == digest(token), AuthSession.revoked_at.is_(None),
        AuthSession.access_expires_at > now, AuthSession.refresh_expires_at > now,
        User.status == "ACTIVE",
    ))
    if user is None:
        raise unauthorized()
    return user
