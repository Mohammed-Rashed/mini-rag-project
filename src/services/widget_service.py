"""Guest widget sessions: public widget ID + exact parent origin -> short-lived scoped token.

A guest never chooses its organization, assistant, conversation or identity. Each token is
stored only as a digest and resolves, on every use, to its widget, origin, visitor and
conversation; widget disable, origin removal, issuer demotion, unpublish or revocation
invalidates it immediately.
"""
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID
from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from db.tenant import bind_tenant
from models.relational import (Assistant, Conversation, KnowledgeBase, Membership, Organization, User,
                               WidgetConfig, WidgetSession)
from repositories.assistant_repository import AssistantRepository
from repositories.conversation_repository import ConversationRepository
from services.assistant_settings import AssistantSettings
from services.auth import Role, TenantContext
from services.conversation_scope import ConversationScope, bind_conversation

WIDGET_ID = re.compile(r"w_[A-Za-z0-9_-]{2,80}")
TOKEN = re.compile(r"mr_ws_[A-Za-z0-9_-]{43}")
RESUME_KEY = re.compile(r"mr_wr_[A-Za-z0-9_-]{43}")  # EXT-09.D: reopens the same chat on the next page
CHANNEL = "widget"


class WidgetError(HTTPException):
    """HTTP error with a stable public code (rendered by the chat error envelope)."""
    def __init__(self, status, code, headers=None):
        if status == 401:
            headers = {"WWW-Authenticate": "Bearer", **(headers or {})}
        super().__init__(status, code, headers=headers)
        self.code = code


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def new_public_id():
    return "w_" + secrets.token_urlsafe(16)


def new_token():
    return "mr_ws_" + secrets.token_urlsafe(32)


def new_resume_key():
    return "mr_wr_" + secrets.token_urlsafe(32)


async def clock(session):
    return await session.scalar(select(func.clock_timestamp()))


@dataclass(frozen=True)
class WidgetPrincipal:
    session_id: UUID
    widget_id: UUID
    widget_revision: int
    tenant: TenantContext
    scope: ConversationScope
    conversation_id: UUID
    citations: str
    renew_until: object
    public_id: str = ""
    verification_issuer_id: UUID | None = None  # EXT-09.C: identified visitors enabled with this issuer
    parent_origin: str = ""


@dataclass(frozen=True)
class WidgetAssistant:
    id: UUID
    kb_id: UUID
    revision: int
    settings: dict


async def issuer_tenant(session, widget, *, lock=False):
    """The widget acts with its last configuring owner/admin; demotion or removal disables it."""
    query = (select(Membership.role).join(Organization, Organization.id == Membership.org_id)
        .join(User, User.id == Membership.user_id).where(Membership.org_id == widget.org_id,
            Membership.user_id == widget.issuer_id, Organization.status == "ACTIVE", User.status == "ACTIVE"))
    if lock:
        query = query.with_for_update(read=True, of=[Membership])
    role = await session.scalar(query)
    if role not in ("OWNER", "ADMIN"):
        return None
    return TenantContext(widget.issuer_id, widget.org_id, Role(role))


async def published_assistant(session, org_id, assistant_id, *, lock=False):
    query = AssistantRepository(session, org_id).visible().where(Assistant.id == assistant_id)
    if lock:
        query = query.with_for_update(read=True, of=[Assistant, KnowledgeBase])
    value = await session.scalar(query)
    if value is None or value.status != "PUBLISHED":
        return None
    config = AssistantSettings.model_validate(value.settings)
    return WidgetAssistant(value.id, value.kb_id, value.revision, config.model_dump())


def usable(widget, origin):
    return widget is not None and widget.enabled and origin in (widget.allowed_origins or [])


def public_config(widget, assistant):
    theme = widget.theme or {}
    return {"name": theme.get("name"), "welcome_message": theme.get("welcome_message", ""),
            "primary_color": theme.get("primary_color"), "position": theme.get("position", "right"),
            "language": assistant.settings.get("language"), "citations": widget.citations,
            "customer_verification": widget.verification_issuer_id is not None}


def bot_check_required(settings):
    from helpers.widget_config import bot_check_available
    if not bot_check_available(settings):
        return WidgetError(503, "bot_check_unavailable")
    # The public site key travels in a header so the iframe can render the challenge and retry.
    return WidgetError(403, "bot_check_required", headers={"X-Bot-Check-Site-Key": settings.WIDGET_BOT_CHECK_SITE_KEY})


async def open_session(sessions, settings, public_id, origin, *, bot_token=None, client_ip=None):
    """Create a visitor, its conversation and a guest token in one transaction.

    EXT-09.B: a widget with `bot_check` needs a verified Turnstile proof first. The proof is single-use and
    bound to the session it opened; retrying with the same proof (a lost response) re-issues that session's
    token for a short while instead of opening another one. The client cannot skip the check: it is decided
    from the locked widget row, not from the request."""
    from services.bot_check import TOKEN as PROOF, BotCheckUnavailable, verify_bot_token
    proof = None
    if bot_token is not None:
        if not PROOF.fullmatch(bot_token):
            raise WidgetError(403, "bot_check_failed")
        proof = digest("bot-proof:" + bot_token)
    async with sessions() as session:  # short read: no lock is held during the provider call
        await session.execute(text("RESET ROLE"))
        widget = await session.scalar(select(WidgetConfig).where(WidgetConfig.public_id == public_id))
        if widget is None or not widget.enabled:
            raise WidgetError(404, "widget_not_found")
        if not usable(widget, origin):
            raise WidgetError(403, "origin_not_allowed")
        needed = widget.bot_check
        seen = proof is not None and await session.scalar(
            select(WidgetSession.id).where(WidgetSession.proof_digest == proof)) is not None
        await session.rollback()
    verified = False
    if needed and not seen:
        if proof is None:
            raise bot_check_required(settings)
        try:
            verified = await verify_bot_token(settings, bot_token, client_ip, public_id)
        except BotCheckUnavailable:
            raise WidgetError(503, "bot_check_unavailable") from None
        if not verified:
            raise WidgetError(403, "bot_check_failed")
    from sqlalchemy.exc import IntegrityError
    try:
        return await create_session(sessions, settings, public_id, origin, proof=proof, verified=verified, seen=seen)
    except IntegrityError:
        # The same proof opened a session concurrently: answer as a retry of that session.
        return await create_session(sessions, settings, public_id, origin, proof=proof, verified=False, seen=True)


async def create_session(sessions, settings, public_id, origin, *, proof, verified, seen):
    async with sessions() as session:
        await session.execute(text("RESET ROLE"))
        widget = await session.scalar(select(WidgetConfig).where(WidgetConfig.public_id == public_id))
        if widget is None or not widget.enabled:
            raise WidgetError(404, "widget_not_found")
        if not usable(widget, origin):
            raise WidgetError(403, "origin_not_allowed")
        tenant = await issuer_tenant(session, widget, lock=True)
        if tenant is None:
            raise WidgetError(404, "widget_not_found")
        await bind_tenant(session, tenant)
        locked = await session.scalar(select(WidgetConfig).where(WidgetConfig.org_id == widget.org_id,
            WidgetConfig.id == widget.id).with_for_update(read=True).execution_options(populate_existing=True))
        if not usable(locked, origin) or locked.revision != widget.revision:
            raise WidgetError(409, "widget_changed")
        assistant = await published_assistant(session, tenant.org_id, locked.assistant_id, lock=True)
        if assistant is None:
            raise WidgetError(404, "widget_not_found")
        token, now = new_token(), await clock(session)
        if locked.bot_check and seen:
            return await reissue(session, settings, locked, assistant, origin, proof, token, now)
        if locked.bot_check and not verified:
            raise bot_check_required(settings) if proof is None else WidgetError(403, "bot_check_failed")
        scope = ConversationScope(tenant.org_id, "VISITOR", "v_" + secrets.token_hex(16), str(locked.id), CHANNEL)
        await bind_conversation(session, tenant, scope)
        conversation = Conversation(org_id=tenant.org_id, assistant_id=assistant.id,
            **{key: getattr(scope, key) for key in ("actor_kind", "actor_id", "integration_id", "channel")})
        session.add(conversation)
        await session.flush()
        renew_until = now + timedelta(seconds=settings.WIDGET_SESSION_MAX_AGE_SECONDS)
        resume_key = new_resume_key()
        session.add(WidgetSession(org_id=tenant.org_id, widget_id=locked.id, conversation_id=conversation.id,
            visitor_id=scope.actor_id, parent_origin=origin, token_digest=digest(token),
            proof_digest=proof if verified else None, resume_digest=digest(resume_key),
            expires_at=min(now + timedelta(seconds=settings.WIDGET_SESSION_TTL_SECONDS), renew_until),
            renew_until=renew_until))
        config = public_config(locked, assistant)
        await session.commit()
    return {"session_token": token, "expires_in": settings.WIDGET_SESSION_TTL_SECONDS, "resume_key": resume_key,
            "conversation_id": str(conversation.id), "config": config}


async def reissue(session, settings, widget, assistant, origin, proof, token, now):
    """A retried session request with an already used proof: rotate that session's token, open nothing new."""
    existing = await session.scalar(select(WidgetSession).where(WidgetSession.org_id == widget.org_id,
        WidgetSession.proof_digest == proof).with_for_update())
    if (existing is None or existing.widget_id != widget.id or existing.parent_origin != origin
            or existing.revoked_at is not None
            or existing.created_at < now - timedelta(seconds=settings.WIDGET_BOT_CHECK_RETRY_SECONDS)):
        raise WidgetError(403, "bot_check_failed")
    expires = min(now + timedelta(seconds=settings.WIDGET_SESSION_TTL_SECONDS), existing.renew_until)
    resume_key = new_resume_key()
    existing.token_digest, existing.expires_at, existing.resume_digest = digest(token), expires, digest(resume_key)
    config = public_config(widget, assistant)
    await session.commit()
    return {"session_token": token, "expires_in": int((expires - now).total_seconds()), "resume_key": resume_key,
            "conversation_id": str(existing.conversation_id), "config": config}


async def resolve_session(session, credential, *, lock=False, resume=False, admitted=None):
    """Re-authorize a guest credential. lock=True holds session/widget/membership/assistant rows.

    resume=True takes the conversation's resume key (EXT-09.D) instead of the short-lived session token.
    `admitted` is the session of a request whose token was already accepted: a renewal or a page change replaces
    the token meanwhile, and must not throw away the answer being written. Every other check still applies."""
    await session.execute(text("RESET ROLE"))
    value = credential.get_secret_value()
    if not (RESUME_KEY if resume else TOKEN).fullmatch(value):
        raise WidgetError(401, "invalid_session")
    hashed = digest(value)
    stored, deadline = (("resume_digest", "renew_until") if resume else ("token_digest", "expires_at"))
    row = (await session.execute(select(WidgetSession, WidgetConfig).join(WidgetConfig,
        (WidgetConfig.org_id == WidgetSession.org_id) & (WidgetConfig.id == WidgetSession.widget_id))
        .where(WidgetSession.id == admitted if admitted is not None else getattr(WidgetSession, stored) == hashed))).first()
    if row is None:
        raise WidgetError(401, "invalid_session")
    guest, widget = row
    now = await clock(session)
    if guest.revoked_at is not None or not usable(widget, guest.parent_origin):
        raise WidgetError(401, "invalid_session")
    if getattr(guest, deadline) <= now:
        raise WidgetError(401, "session_expired")
    tenant = await issuer_tenant(session, widget, lock=lock)
    if tenant is None:
        raise WidgetError(401, "invalid_session")
    await bind_tenant(session, tenant)
    if lock:
        current = await session.scalar(select(WidgetSession).where(WidgetSession.org_id == tenant.org_id,
            WidgetSession.id == guest.id).with_for_update().execution_options(populate_existing=True))
        config = await session.scalar(select(WidgetConfig).where(WidgetConfig.org_id == tenant.org_id,
            WidgetConfig.id == widget.id).with_for_update(read=True).execution_options(populate_existing=True))
        if (current is None or (admitted is None and getattr(current, stored) != hashed) or current.revoked_at is not None
                or getattr(current, deadline) <= await clock(session) or not usable(config, current.parent_origin)
                or config.revision != widget.revision or config.verification_issuer_id != widget.verification_issuer_id):
            raise WidgetError(401, "invalid_session")
    assistant = await published_assistant(session, tenant.org_id, widget.assistant_id, lock=lock)
    if assistant is None:
        raise WidgetError(401, "invalid_session")
    scope = ConversationScope(tenant.org_id, "VISITOR", guest.visitor_id, str(widget.id), CHANNEL)
    principal = WidgetPrincipal(guest.id, widget.id, widget.revision, tenant, scope, guest.conversation_id,
                                widget.citations, guest.renew_until, widget.public_id, widget.verification_issuer_id,
                                guest.parent_origin)
    return principal, assistant


async def rotate(session, settings, principal):
    """New token for a session whose row the caller holds locked; expiry never passes its fixed deadline."""
    now = await clock(session)
    expires = min(now + timedelta(seconds=settings.WIDGET_SESSION_TTL_SECONDS), principal.renew_until)
    if expires <= now + timedelta(seconds=30):
        raise WidgetError(401, "session_expired")
    value = new_token()
    result = await session.execute(update(WidgetSession).where(WidgetSession.org_id == principal.tenant.org_id,
        WidgetSession.id == principal.session_id, WidgetSession.revoked_at.is_(None))
        .values(token_digest=digest(value), expires_at=expires))
    if result.rowcount != 1:
        raise WidgetError(401, "invalid_session")
    return {"session_token": value, "expires_in": int((expires - now).total_seconds()),
            "conversation_id": str(principal.conversation_id)}


async def refresh_session(sessions, settings, token):
    """Rotate the token; expiry never passes the session's fixed renewal deadline."""
    async with sessions() as session:
        principal, _ = await resolve_session(session, token, lock=True)
        renewed = await rotate(session, settings, principal)
        await session.commit()
    return renewed


async def authorize_chat(sessions, settings, token):
    """Resolve the guest and the usage replay stamp before any expensive work."""
    from services.chat_admission import knowledge_stamp
    async with sessions() as session:
        principal, assistant = await resolve_session(session, token)
        await bind_conversation(session, principal.tenant, principal.scope)
        conversation = await ConversationRepository(session, principal.scope).get(principal.conversation_id, assistant.id)
        if conversation is None:
            raise WidgetError(401, "invalid_session")
        if (conversation.next_sequence - 1) // 2 >= settings.WIDGET_MAX_TURNS_PER_SESSION:
            raise WidgetError(429, "session_limit_reached")
        if principal.verification_issuer_id is not None:
            # EXT-09.C: an identified visitor gets the same private-tool offer as the Chat API (EXT-02.B);
            # the proof id is stamped, so sign-out or expiry changes the replay context.
            from services.catalog_routing import catalog_context
            tools = await catalog_context(session, principal.tenant, assistant, settings,
                                          verification=(principal.scope, principal.conversation_id))
        else:
            tools = None
        stamp = await knowledge_stamp(session, settings, assistant)
    stamp["widget_revision"] = principal.widget_revision
    if tools:
        stamp["tool_catalog"] = tools
    return principal, assistant, stamp


async def prove_customer(session, settings, principal, assertion):
    """EXT-09.C: exchange the page's signed assertion for a proof bound to this visitor's (bound, locked) conversation.
    Returns its remaining seconds."""
    from services.customer_verification import exchange, failed
    if principal.verification_issuer_id is None:
        raise failed()
    proof = await exchange(session, settings, principal.scope, principal.conversation_id, assertion,
                           binding={"widget_id": principal.public_id}, issuer_id=principal.verification_issuer_id,
                           single_customer=True)
    return max(1, int((proof.expires_at - await clock(session)).total_seconds()))


async def verify_visitor(sessions, settings, token, assertion):
    """EXT-09.C: the page says which customer is signed in."""
    async with sessions() as session:
        principal, _ = await resolve_session(session, token, lock=True)
        await bind_conversation(session, principal.tenant, principal.scope)
        expires_in = await prove_customer(session, settings, principal, assertion)
        await session.commit()
    # The visitor's customer ID stays server-side; the iframe learns only how long the proof lasts.
    return {"verified": True, "expires_in": expires_in}


async def sign_out_visitor(sessions, token):
    from services.customer_verification import revoke_conversation
    async with sessions() as session:
        principal, _ = await resolve_session(session, token, lock=True)
        await bind_conversation(session, principal.tenant, principal.scope)
        await revoke_conversation(session, principal.scope, principal.conversation_id)
        # EXT-09.D: what the customer saw stays on this page only; the next page starts a new conversation.
        await session.execute(update(WidgetSession).where(WidgetSession.org_id == principal.tenant.org_id,
            WidgetSession.id == principal.session_id).values(resume_digest=None))
        await session.commit()
    return {"verified": False}


def guest_sources(pairs, citations):
    """(file name, page) pairs as the widget shows them: names, names and pages, or nothing; each once."""
    seen, sources = set(), []
    if citations != "none":
        for name, page in pairs:
            item = {"document_name": name} if citations == "title" else {"document_name": name, "page": page}
            key = tuple(item.values())
            if name and key not in seen:
                seen.add(key)
                sources.append(item)
    return sources


def widget_reply(request_id, conversation_id, message_id, answer, *, citations):
    """Guest-safe reply: no excerpts, usage or timing; sources only as the widget allows."""
    from services.handoff import reply_status
    sources = guest_sources(((s.metadata.get("file_name"), s.metadata.get("display_page")) for s in answer.sources), citations)
    body = {"request_id": str(request_id), "conversation_id": str(conversation_id), "message_id": str(message_id),
            "status": reply_status(answer), "answer": answer.answer, "sources": sources}
    if getattr(answer, "greeting", False):
        body["rateable"] = False  # AQ-02: the bubble shows no 👍/👎 under a greeting
    return {"status": 200, "headers": {"Cache-Control": "no-store"}, "body": body}
