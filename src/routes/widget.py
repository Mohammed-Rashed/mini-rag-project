"""Public guest widget API: session bootstrap, renewal, continuation and bounded chat (MR-29, EXT-09.D)."""
import asyncio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from helpers.client_address import client_address as forwarded_client, trusted_networks
from helpers.config import get_settings
from helpers.origins import normalize_origin
from routes.auth import bearer
from routes.chat import ChatRoute
from routes.projects import require_writable
from services.chat_service import ChatService
from services.message_feedback import FeedbackBody, rate_message
from services.quota_service import QuotaError, QuotaService
from services.widget_resume import end_session, resume_session
from services.widget_service import (RESUME_KEY, TOKEN, WidgetError, authorize_chat, digest, open_session,
                                     refresh_session, sign_out_visitor, verify_visitor)

router = APIRouter(prefix="/api/v1/widget", tags=["widget"], route_class=ChatRoute)
WINDOW = 60


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    widget_id: str = Field(pattern=r"^w_[A-Za-z0-9_-]{2,80}$")
    parent_origin: str = Field(min_length=1, max_length=300)
    # EXT-09.B: Turnstile proof, required only when the widget enables the bot check.
    bot_token: str | None = Field(default=None, min_length=1, max_length=2048)


class ResumeRequest(BaseModel):
    # EXT-09.D: the resume key travels in the Authorization header; the page and widget must match its session.
    model_config = ConfigDict(extra="forbid")
    widget_id: str = Field(pattern=r"^w_[A-Za-z0-9_-]{2,80}$")
    parent_origin: str = Field(min_length=1, max_length=300)
    # Needed only when a customer was signed in during this conversation (EXT-09.C).
    assertion: SecretStr | None = Field(default=None, min_length=1, max_length=4096)


class WidgetChatRequest(BaseModel):
    # Organization, assistant, conversation and identity come only from the session token.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=1000, pattern=r"^[^\x00]+$")
    client_message_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")


class VisitorAssertion(BaseModel):
    # EXT-09.C: signed by the customer's server for its logged-in shopper; handed over by the page.
    model_config = ConfigDict(extra="forbid")
    assertion: SecretStr = Field(min_length=1, max_length=4096)


def no_store(status, body):
    return JSONResponse(status_code=status, headers={"Cache-Control": "no-store"}, content=body)


def require_embed_origin(request: Request, settings=Depends(get_settings)):
    """When configured, only the hosted embed origin may call the guest API (defense in depth)."""
    allowed = settings.WIDGET_EMBED_ORIGINS
    if allowed and normalize_origin(request.headers.get("origin") or "") not in allowed:
        raise WidgetError(403, "embed_origin_not_allowed")


def require_enforcement(settings):
    # Guests are anonymous: without SQL budgets and control Redis they are never admitted.
    if not getattr(settings, "USAGE_ENFORCEMENT_ENABLED", False):
        raise WidgetError(503, "unavailable")


async def guest_token(credentials=Depends(bearer)):
    if credentials is None or not TOKEN.fullmatch(credentials.credentials):
        raise WidgetError(401, "invalid_session")
    return SecretStr(credentials.credentials)


async def resume_key(credentials=Depends(bearer)):
    if credentials is None or not RESUME_KEY.fullmatch(credentials.credentials):
        raise WidgetError(401, "invalid_session")
    return SecretStr(credentials.credentials)


def client_address(request, settings):
    # X-Forwarded-For counts only when the peer is a configured trusted proxy (MR-33).
    return forwarded_client(request, trusted_networks(getattr(settings, "WIDGET_TRUSTED_PROXIES", [])))


async def throttle(quota, buckets):
    for name, subject, limit in buckets:
        try:
            count = await quota.control.hit(f"mr:v1:widget:{name}:{quota.fingerprint(subject)}", WINDOW)
        except Exception:
            raise QuotaError(503, "quota_unavailable") from None
        if type(count) is not int or count > limit:
            raise WidgetError(429, "rate_limited", headers={"Retry-After": str(WINDOW)})


GUARDS = [Depends(require_writable), Depends(require_embed_origin)]


@router.post("/session", dependencies=GUARDS)
async def create_session(body: SessionRequest, request: Request, settings=Depends(get_settings)):
    origin = normalize_origin(body.parent_origin)
    if origin is None:
        raise WidgetError(403, "origin_not_allowed")
    require_enforcement(settings)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        await throttle(quota, (("ip", client_address(request, settings), settings.WIDGET_SESSION_RATE_PER_IP),
                               ("widget", body.widget_id, settings.WIDGET_SESSION_RATE_PER_WIDGET)))
        result = await open_session(quota.sessions, settings, body.widget_id, origin, bot_token=body.bot_token,
                                    client_ip=client_address(request, settings))
    finally:
        await quota.close()
    return no_store(201, result)


@router.post("/session/refresh", dependencies=GUARDS)
async def renew_session(request: Request, token=Depends(guest_token), settings=Depends(get_settings)):
    require_enforcement(settings)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        await throttle(quota, (("ip", client_address(request, settings), settings.WIDGET_SESSION_RATE_PER_IP),
            ("refresh", digest(token.get_secret_value()), settings.WIDGET_REFRESH_RATE_PER_SESSION)))
        result = await refresh_session(quota.sessions, settings, token)
    finally:
        await quota.close()
    return no_store(200, result)


async def resume_throttle(request, settings):
    require_enforcement(settings)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        # Its own bucket: people browsing from one shared address do not use up its new-session budget.
        await throttle(quota, (("resume", client_address(request, settings), settings.WIDGET_RESUME_RATE_PER_IP),))
    finally:
        await quota.close()


@router.post("/session/resume", dependencies=GUARDS)
async def resume(body: ResumeRequest, request: Request, key=Depends(resume_key), settings=Depends(get_settings)):
    """EXT-09.D: the same browser tab opened another page; continue its conversation."""
    await resume_throttle(request, settings)
    return no_store(200, await resume_session(request.app.state.postgres_sessions, settings, body.widget_id,
        normalize_origin(body.parent_origin), key,
        assertion=body.assertion.get_secret_value() if body.assertion else None))


@router.post("/session/end", dependencies=GUARDS)
async def end(request: Request, key=Depends(resume_key), settings=Depends(get_settings)):
    """EXT-09.D: the visitor chose a new conversation; this one can no longer be reopened."""
    await resume_throttle(request, settings)
    return no_store(200, await end_session(request.app.state.postgres_sessions, key))


@router.post("/verification", dependencies=GUARDS)
async def verify(body: VisitorAssertion, request: Request, token=Depends(guest_token), settings=Depends(get_settings)):
    require_enforcement(settings)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        await throttle(quota, (("ip", client_address(request, settings), settings.WIDGET_SESSION_RATE_PER_IP),
            ("verify", digest(token.get_secret_value()), settings.WIDGET_REFRESH_RATE_PER_SESSION)))
    finally:
        await quota.close()
    return no_store(201, await verify_visitor(request.app.state.postgres_sessions, settings, token,
                                              body.assertion.get_secret_value()))


@router.post("/verification/revoke", dependencies=GUARDS)
async def sign_out(request: Request, token=Depends(guest_token), settings=Depends(get_settings)):
    require_enforcement(settings)
    return no_store(200, await sign_out_visitor(request.app.state.postgres_sessions, token))


async def admission(body: WidgetChatRequest, request: Request, token=Depends(guest_token), settings=Depends(get_settings)):
    require_enforcement(settings)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        principal, _, stamp = await authorize_chat(quota.sessions, settings, token)
        actor = {"widget_session": str(principal.session_id)}
        # client_message_id is the idempotency key: a resent message replays, never re-runs.
        # EXT-09.A: the widget's UTC-day caps are enforced in the same admission transaction.
        ticket = await quota.reserve(principal.tenant.org_id, actor, "widget-chat", body.client_message_id,
                                     body.model_dump(mode="json"), stamp, rate_scope=actor, widget_id=principal.widget_id)
        request.state.request_id = str(ticket.id)
        request.state.usage_ticket = ticket
        request.state.widget_session = principal.session_id
        yield ticket
    finally:
        await quota.close()


@router.get("/messages", dependencies=[Depends(require_embed_origin)])
async def staff_messages(request: Request, after: int = Query(0, ge=0, le=2**62), token=Depends(guest_token),
                         settings=Depends(get_settings)):
    """EXT-03.B: staff replies in this visitor's conversation; polled only while the chat is with staff."""
    require_enforcement(settings)
    from services.staff_inbox import widget_staff_messages
    return no_store(200, await widget_staff_messages(request.app.state.postgres_sessions, token, after))


@router.post("/feedback", dependencies=GUARDS)
async def feedback(body: FeedbackBody, request: Request, token=Depends(guest_token), settings=Depends(get_settings)):
    """EXT-07.A: rate one answer of this visitor's own conversation. No model call and no usage charge."""
    require_enforcement(settings)
    quota = QuotaService(request.app.state.postgres_sessions, settings)
    try:
        await throttle(quota, (("feedback", digest(token.get_secret_value()), settings.WIDGET_FEEDBACK_RATE_PER_SESSION),))
    finally:
        await quota.close()
    return no_store(200, await rate_message(request.app.state.postgres_sessions, token, body))


@router.post("/chat", dependencies=GUARDS)
async def chat(body: WidgetChatRequest, request: Request, ticket=Depends(admission), token=Depends(guest_token),
               settings=Depends(get_settings)):
    if ticket.replay:
        return JSONResponse(status_code=ticket.replay["status"], headers=ticket.replay["headers"], content=ticket.replay["body"])
    reply = await asyncio.wait_for(ChatService(settings, request.app.state.postgres_sessions,
        cache=getattr(request.app.state, "embedding_cache", None)).answer_widget(token, body.message, usage_ticket=ticket,
                                                                       session_id=request.state.widget_session),
        settings.RAG_TIMEOUT_SECONDS)
    return JSONResponse(status_code=reply["status"], headers=reply["headers"], content=reply["body"])
