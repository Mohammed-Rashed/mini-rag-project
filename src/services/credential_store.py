"""EXT-01.3.D: org-scoped, write-only tool credentials.

Secrets are sealed with AES-256-GCM (the `cryptography` library). Keys live in an operator-managed
file outside the database (TOOL_CREDENTIAL_KEYS_FILE), so a database copy alone cannot reveal them:

    {"active": "k2026a", "keys": {"k2026a": "<base64 of 32 random bytes>", "k2025b": "..."}}

New writes use the active key; older key ids stay listed until every row is rotated. The
additional authenticated data binds each ciphertext to its org, row, name, origin, version and
key id, so a ciphertext copied to another row or organization fails to decrypt. Plaintext is
only ever produced for the outbound request; no API returns it, and it is never logged.

MVP fallback: when TOOL_CREDENTIAL_KEYS_FILE is not set, secrets are stored UNENCRYPTED with
key_id 'plain' (anyone with database or backup access can read them). They are still write-only
through the API. Once a key file is configured, new writes and "Replace secret" are encrypted.
A key file that is set but unreadable still fails closed; it never falls back to plain storage.
"""
import base64
import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from sqlalchemy import func, select

from models.relational import OrgCredential
from services.quota_service import QuotaError
from services.read_tool_http import Credential, credential as file_credential

NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ORIGIN = re.compile(r"^https://[a-z0-9.-]{1,253}$")
TOKEN = re.compile(r"^[\x21-\x7e]{1,2048}$")
KEY_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MAX_PER_ORG = 50
AAD_PREFIX = "mini-rag/org-credential/v1"
PLAIN = "plain"


def unavailable():
    # One code for missing key, tamper, wrong origin and revocation: never reveal which.
    return QuotaError(503, "tool_credentials_unavailable")


class KeyRing:
    def __init__(self, active, keys):
        self.active, self.keys = active, keys

    @classmethod
    def load(cls, settings, *, optional=False):
        if optional and settings.TOOL_CREDENTIAL_KEYS_FILE is None:
            return None  # MVP: no key file configured, store without encryption
        try:
            path = settings.TOOL_CREDENTIAL_KEYS_FILE
            if path is None or not path.is_file() or path.stat().st_size > 65536:
                raise ValueError()
            with path.open("rb") as source:
                data = json.loads(source.read(65537).decode("utf-8"))
            keys = {}
            for key_id, encoded in data["keys"].items():
                key = base64.b64decode(encoded, validate=True)
                if not KEY_ID.fullmatch(key_id) or key_id == PLAIN or len(key) != 32:
                    raise ValueError()
                keys[key_id] = key
            if data["active"] not in keys:
                raise ValueError()
            return cls(data["active"], keys)
        except Exception:
            raise QuotaError(503, "credential_encryption_unavailable") from None


def aad(org_id, credential_id, name, origin, version, key_id):
    return "|".join((AAD_PREFIX, str(org_id), str(credential_id), name, origin, str(version), key_id)).encode()


def seal_value(ring, value, bound):
    """(key_id, nonce, ciphertext) for an ASCII secret; ring None stores it plain (MVP, see module doc)."""
    if ring is None:
        return PLAIN, None, value.encode("ascii")
    nonce = os.urandom(12)
    return ring.active, nonce, AESGCM(ring.keys[ring.active]).encrypt(nonce, value.encode("ascii"), bound(ring.active))


def open_value(ring, key_id, nonce, ciphertext, bound):
    try:
        if key_id == PLAIN:
            value = ciphertext.decode("ascii")
        else:
            value = AESGCM(ring.keys[key_id]).decrypt(nonce, ciphertext, bound(key_id)).decode("ascii")
    except (AttributeError, KeyError, InvalidTag, TypeError, ValueError, UnicodeDecodeError):
        raise unavailable() from None
    if not TOKEN.fullmatch(value):
        raise unavailable()
    return value


def ring_for(settings, key_id):
    """The key ring needed to open a stored value: none for plain rows."""
    return None if key_id == PLAIN else KeyRing.load(settings)


def seal(ring, row, token):
    row.key_id, row.nonce, row.ciphertext = seal_value(
        ring, token, lambda key_id: aad(row.org_id, row.id, row.name, row.origin, row.version, key_id))


def unseal(ring, row):
    return open_value(ring, row.key_id, row.nonce, row.ciphertext,
                      lambda key_id: aad(row.org_id, row.id, row.name, row.origin, row.version, key_id))


def check_token(token):
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise QuotaError(422, "credential_invalid")
    return token


def serialize(row):
    return {"id": str(row.id), "name": row.name, "origin": row.origin, "version": row.version,
            "status": "revoked" if row.revoked_at else "active", "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(), "revoked_at": row.revoked_at and row.revoked_at.isoformat()}


async def load(session, org_id, credential_id, *, lock=False):
    query = select(OrgCredential).where(OrgCredential.org_id == org_id, OrgCredential.id == credential_id)
    if lock:
        query = query.with_for_update()
    row = await session.scalar(query)
    if row is None:
        raise QuotaError(404, "credential_not_found")
    return row


async def listing(session, current):
    rows = await session.scalars(select(OrgCredential).where(OrgCredential.org_id == current.org_id).order_by(OrgCredential.name))
    return {"items": [serialize(row) for row in rows]}


async def create(session, current, settings, body):
    if not NAME.fullmatch(body.name) or not ORIGIN.fullmatch(body.origin):
        raise QuotaError(422, "credential_invalid")
    token = check_token(body.token.get_secret_value())
    ring = KeyRing.load(settings, optional=True)
    count = await session.scalar(select(func.count()).select_from(OrgCredential).where(OrgCredential.org_id == current.org_id))
    if count >= MAX_PER_ORG:
        raise QuotaError(409, "credential_limit_reached")
    if await session.scalar(select(OrgCredential.id).where(OrgCredential.org_id == current.org_id, OrgCredential.name == body.name)):
        raise QuotaError(409, "credential_name_taken")
    row = OrgCredential(id=uuid4(), org_id=current.org_id, name=body.name, origin=body.origin, version=1,
                        created_by=current.user_id, updated_by=current.user_id)
    seal(ring, row, token)
    session.add(row)
    return row


async def rotate(session, current, settings, credential_id, body):
    token = check_token(body.token.get_secret_value())
    ring = KeyRing.load(settings, optional=True)
    row = await load(session, current.org_id, credential_id, lock=True)
    if row.revoked_at is not None:
        raise QuotaError(409, "credential_revoked")
    if row.version != body.expected_version:
        raise QuotaError(409, "credential_version_changed")
    # A new version changes every stamp that used the old one, so stored replies are not reused.
    row.version += 1
    row.updated_at, row.updated_by = datetime.now(timezone.utc), current.user_id
    seal(ring, row, token)
    return row


async def revoke(session, current, credential_id, expected_version):
    row = await load(session, current.org_id, credential_id, lock=True)
    if row.revoked_at is not None:
        return row  # idempotent
    if row.version != expected_version:
        raise QuotaError(409, "credential_version_changed")
    now = datetime.now(timezone.utc)
    row.version += 1
    row.revoked_at, row.updated_at, row.updated_by = now, now, current.user_id
    row.key_id = row.nonce = row.ciphertext = None  # the sealed value is erased, not just flagged
    return row


async def resolve(session, settings, org_id, definition, *, lock=False):
    """The secret for a tool definition. Dashboard records take the name; otherwise the legacy file."""
    ref = definition.credential_ref
    if ref is None:
        return Credential("anonymous-v1")
    query = select(OrgCredential).where(OrgCredential.org_id == org_id, OrgCredential.name == ref)
    if lock:
        query = query.with_for_update(read=True)
    row = await session.scalar(query)
    if row is None:
        return file_credential(definition, settings, org_id)
    if row.revoked_at is not None or row.origin != "https://" + (urlsplit(definition.url).hostname or ""):
        raise unavailable()  # origin-bound: a credential is only ever sent to its own host
    try:
        ring = None if row.key_id == PLAIN else KeyRing.load(settings)
    except QuotaError:
        raise unavailable() from None
    return Credential(f"db:{row.id}:v{row.version}", SecretStr(unseal(ring, row)))
