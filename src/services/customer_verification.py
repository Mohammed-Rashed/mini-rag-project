"""EXT-02.A: trusted customer verification context.

An organization registers a verification issuer in the dashboard and receives its HS256 secret once.
The customer's own authenticated backend signs a short-lived assertion (a JWT, checked by PyJWT):

    {"iss": "<issuer public id>", "aud": "sanad", "sub": "<customer id in their system>",
     "external_user_id": "<same value sent to /api/v1/chat>", "scope": ["orders.read"],
     "iat": now, "exp": now + <= 5 min, "jti": "<unique nonce>"}

and exchanges it once through the server-side Chat API. EXT-09.C: for an identified widget visitor the
assertion carries "widget_id": "<public widget id>" instead of external_user_id (the page cannot know the
visitor's random id), and only the issuer the widget is configured with is accepted. The result is a server-side proof bound to
org, issuer (and its secret version), customer subject, integration, channel, conversation and the
allowed operations. An order number, external_user_id or phone number is never proof on its own.
Every failure returns the same neutral error, so callers learn nothing about which check failed.
"""
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from models.relational import Conversation, CustomerVerification, VerificationIssuer
from services.credential_store import KeyRing, open_value, ring_for, seal_value
from services.quota_service import QuotaError, database_now

AUDIENCE = "sanad"
AAD_PREFIX = "mini-rag/verification-issuer/v1"
NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PUBLIC_ID = re.compile(r"^vi_[A-Za-z0-9_-]{16,36}$")
OPERATION = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
JTI = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
MAX_ISSUERS = 10
MAX_OPERATIONS = 10
LEEWAY = 30


def failed():
    return QuotaError(401, "verification_failed")


def new_public_id():
    return "vi_" + secrets.token_urlsafe(18)


def aad(row, key_id):
    return "|".join((AAD_PREFIX, str(row.org_id), str(row.id), row.public_id, str(row.version), key_id)).encode()


def store_secret(row, settings):
    secret = secrets.token_urlsafe(32)
    row.key_id, row.nonce, row.ciphertext = seal_value(KeyRing.load(settings, optional=True), secret,
                                                        lambda key_id: aad(row, key_id))
    return secret


def serialize(row, secret=None):
    value = {"id": str(row.id), "name": row.name, "issuer": row.public_id, "audience": AUDIENCE, "version": row.version,
             "status": "revoked" if row.revoked_at else "active", "created_at": row.created_at.isoformat(),
             "updated_at": row.updated_at.isoformat(), "revoked_at": row.revoked_at and row.revoked_at.isoformat()}
    if secret is not None:
        value["secret"] = secret  # shown once, on create/rotate only
    return value


async def load_issuer(session, org_id, issuer_id, *, lock=False):
    query = select(VerificationIssuer).where(VerificationIssuer.org_id == org_id, VerificationIssuer.id == issuer_id)
    row = await session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise QuotaError(404, "issuer_not_found")
    return row


async def listing(session, current):
    rows = await session.scalars(select(VerificationIssuer).where(VerificationIssuer.org_id == current.org_id)
                                 .order_by(VerificationIssuer.name))
    return {"items": [serialize(row) for row in rows]}


async def create_issuer(session, current, settings, name):
    if not NAME.fullmatch(name):
        raise QuotaError(422, "issuer_invalid")
    count = await session.scalar(select(func.count()).select_from(VerificationIssuer)
                                 .where(VerificationIssuer.org_id == current.org_id))
    if count >= MAX_ISSUERS:
        raise QuotaError(409, "issuer_limit_reached")
    if await session.scalar(select(VerificationIssuer.id).where(VerificationIssuer.org_id == current.org_id,
                                                                VerificationIssuer.name == name)):
        raise QuotaError(409, "issuer_name_taken")
    now = datetime.now(timezone.utc)
    row = VerificationIssuer(id=uuid4(), created_at=now, updated_at=now, org_id=current.org_id, public_id=new_public_id(),
                             name=name, version=1, created_by=current.user_id, updated_by=current.user_id)
    secret = store_secret(row, settings)
    session.add(row)
    return row, secret


async def rotate_issuer(session, current, settings, issuer_id, expected_version):
    row = await load_issuer(session, current.org_id, issuer_id, lock=True)
    if row.revoked_at is not None:
        raise QuotaError(409, "issuer_revoked")
    if row.version != expected_version:
        raise QuotaError(409, "issuer_version_changed")
    # A new version invalidates every proof minted with the old secret (bound by issuer_version).
    row.version += 1
    row.updated_at, row.updated_by = datetime.now(timezone.utc), current.user_id
    return row, store_secret(row, settings)


async def revoke_issuer(session, current, issuer_id, expected_version):
    row = await load_issuer(session, current.org_id, issuer_id, lock=True)
    if row.revoked_at is not None:
        return row
    if row.version != expected_version:
        raise QuotaError(409, "issuer_version_changed")
    now = datetime.now(timezone.utc)
    row.version += 1
    row.revoked_at, row.updated_at, row.updated_by = now, now, current.user_id
    row.key_id = row.nonce = row.ciphertext = None
    return row


def operations_of(claims):
    values = claims.get("scope")
    if (not isinstance(values, list) or not 1 <= len(values) <= MAX_OPERATIONS
            or not all(isinstance(v, str) and OPERATION.fullmatch(v) for v in values) or len(set(values)) != len(values)):
        raise failed()
    return sorted(values)


async def decode(session, settings, org_id, assertion, binding, issuer_id=None):
    """Verified claims and issuer row; one neutral error for every failure.

    binding maps claim -> required value (who the assertion was issued for); issuer_id restricts the issuer."""
    if not isinstance(assertion, str) or len(assertion) > 4096:
        raise failed()
    try:
        header = jwt.get_unverified_header(assertion)
        issuer = jwt.decode(assertion, options={"verify_signature": False}).get("iss")
    except jwt.PyJWTError:
        raise failed() from None
    if header.get("alg") != "HS256" or not isinstance(issuer, str) or not PUBLIC_ID.fullmatch(issuer):
        raise failed()
    row = await session.scalar(select(VerificationIssuer).where(VerificationIssuer.org_id == org_id,
        VerificationIssuer.public_id == issuer).with_for_update(read=True))
    if row is None or row.revoked_at is not None or (issuer_id is not None and row.id != issuer_id):
        raise failed()
    try:
        secret = open_value(ring_for(settings, row.key_id), row.key_id, row.nonce, row.ciphertext,
                            lambda key_id: aad(row, key_id))
        claims = jwt.decode(assertion, secret, algorithms=["HS256"], audience=AUDIENCE, issuer=row.public_id,
                            leeway=LEEWAY, options={"require": ["iss", "aud", "sub", "iat", "exp", "jti"]})
    except (QuotaError, jwt.PyJWTError):
        raise failed() from None
    now = (await database_now(session)).timestamp()
    limit = settings.VERIFICATION_ASSERTION_MAX_SECONDS
    subject, jti = claims["sub"], claims["jti"]
    if (not isinstance(claims["iat"], (int, float)) or not isinstance(claims["exp"], (int, float))
            or claims["exp"] - claims["iat"] > limit or claims["iat"] > now + LEEWAY
            or not isinstance(subject, str) or not 1 <= len(subject) <= 255 or "\x00" in subject
            or not isinstance(jti, str) or not JTI.fullmatch(jti)
            # Binds the assertion to the actor (Chat API) or widget it was issued for; no reuse elsewhere.
            or any(claims.get(name) != value for name, value in binding.items())):
        raise failed()
    return row, claims, operations_of(claims)


async def exchange(session, settings, scope, conversation_id, assertion, *, binding=None, issuer_id=None,
                   single_customer=False):
    """Mint (or, for an identical retry, return) the proof for one conversation. Session is conversation-bound.

    single_customer (EXT-09.D): the bubble's conversation outlives a page, so it never passes from one signed-in
    customer to another; a different one is refused before anything is stored and starts a new conversation."""
    conversation = await session.scalar(select(Conversation.id).where(Conversation.org_id == scope.org_id,
        Conversation.id == conversation_id, Conversation.actor_kind == scope.actor_kind, Conversation.actor_id == scope.actor_id,
        Conversation.integration_id == scope.integration_id, Conversation.channel == scope.channel))
    if conversation is None:
        raise failed()
    binding = {"external_user_id": scope.actor_id} if binding is None else binding
    row, claims, operations = await decode(session, settings, scope.org_id, assertion, binding, issuer_id)
    if single_customer and await session.scalar(select(CustomerVerification.id).where(
            CustomerVerification.org_id == scope.org_id, CustomerVerification.conversation_id == conversation_id,
            or_(CustomerVerification.issuer_id != row.id, CustomerVerification.subject != claims["sub"])).limit(1)):
        raise QuotaError(409, "customer_changed")
    digest = hashlib.sha256(f"{row.id}|{claims['jti']}".encode()).hexdigest()
    now = await database_now(session)
    existing = await session.scalar(select(CustomerVerification).where(CustomerVerification.org_id == scope.org_id,
        CustomerVerification.issuer_id == row.id, CustomerVerification.jti_digest == digest))
    if existing is None:
        proof = CustomerVerification(id=uuid4(), created_at=now, org_id=scope.org_id, issuer_id=row.id,
            issuer_version=row.version, subject=claims["sub"], conversation_id=conversation_id,
            integration_id=scope.integration_id, channel=scope.channel, operations=operations, jti_digest=digest,
            expires_at=now + timedelta(seconds=settings.VERIFICATION_PROOF_SECONDS))
        session.add(proof)
        try:
            await session.flush()
        except IntegrityError:
            raise failed() from None  # a concurrent exchange of the same assertion won
        return proof
    # A lost response may be retried with the same assertion; any other reuse is a replay.
    if (existing.conversation_id != conversation_id or existing.subject != claims["sub"]
            or existing.operations != operations or existing.integration_id != scope.integration_id
            or existing.channel != scope.channel or existing.revoked_at is not None or existing.expires_at <= now):
        raise failed()
    return existing


@dataclass(frozen=True)
class VerifiedCustomer:
    proof_id: UUID
    subject: str
    expires_at: datetime


async def active_proof(session, scope, conversation_id, operation):
    """The verified customer for one operation in this conversation, or None. Checked on every use (EXT-02.B).

    The customer proven last counts, through the oldest of their proofs that is still valid: the bubble proves the same
    customer again on every page (EXT-09.D), and that must not throw away the answer the previous page asked for."""
    now = await database_now(session)
    valid = (select(CustomerVerification).join(VerificationIssuer,
            (VerificationIssuer.org_id == CustomerVerification.org_id) & (VerificationIssuer.id == CustomerVerification.issuer_id))
        .join(Conversation, (Conversation.org_id == CustomerVerification.org_id) & (Conversation.id == CustomerVerification.conversation_id))
        .where(CustomerVerification.org_id == scope.org_id, CustomerVerification.conversation_id == conversation_id,
               CustomerVerification.integration_id == scope.integration_id, CustomerVerification.channel == scope.channel,
               Conversation.actor_kind == scope.actor_kind, Conversation.actor_id == scope.actor_id,
               CustomerVerification.revoked_at.is_(None), CustomerVerification.expires_at > now,
               VerificationIssuer.revoked_at.is_(None), VerificationIssuer.version == CustomerVerification.issuer_version,
               CustomerVerification.operations.contains([operation])))
    last = await session.scalar(valid.order_by(CustomerVerification.created_at.desc()).limit(1))
    if last is None:
        return None
    proof = await session.scalar(valid.where(CustomerVerification.issuer_id == last.issuer_id,
        CustomerVerification.subject == last.subject).order_by(CustomerVerification.created_at).limit(1))
    return None if proof is None else VerifiedCustomer(proof.id, proof.subject, proof.expires_at)


async def was_verified(session, scope, conversation_id):
    """EXT-09.D: a customer was signed in at some point in this conversation (even if that proof ended)."""
    return await session.scalar(select(CustomerVerification.id).where(CustomerVerification.org_id == scope.org_id,
        CustomerVerification.conversation_id == conversation_id).limit(1)) is not None


async def revoke_conversation(session, scope, conversation_id):
    """Customer signed out: end every proof of this conversation for this integration/channel."""
    result = await session.execute(update(CustomerVerification).where(CustomerVerification.org_id == scope.org_id,
        CustomerVerification.conversation_id == conversation_id, CustomerVerification.integration_id == scope.integration_id,
        CustomerVerification.channel == scope.channel, CustomerVerification.revoked_at.is_(None))
        .values(revoked_at=func.now()))
    return result.rowcount
