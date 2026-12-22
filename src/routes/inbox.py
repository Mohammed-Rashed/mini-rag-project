"""EXT-03.B: staff inbox for owners, admins and support agents."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from routes.auth import PrivateValidationRoute, staff_context
from routes.projects import require_writable
from services.staff_inbox import MAX_REPLY, StaffInbox

router = APIRouter(prefix="/api/v1/organizations/{org_id}/inbox", tags=["inbox"], route_class=PrivateValidationRoute)
WRITE = [Depends(require_writable)]


async def inbox(tenant=Depends(staff_context), session: AsyncSession = Depends(get_session)):
    return StaffInbox(session, tenant)


class Revisioned(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, le=2_000_000_000, strict=True)


class Assign(Revisioned):
    user_id: UUID | None


class Move(Revisioned):
    state: Literal["waiting_for_staff", "bot", "closed"]


class Reply(Revisioned):
    text: str = Field(min_length=1, max_length=MAX_REPLY)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    browser: bool = Field(strict=True)
    sound: bool = Field(strict=True)


@router.get("/preferences")
async def get_preferences(response: Response, service=Depends(inbox)):
    """EXT-03.F: the caller's own notification choices in this organization."""
    response.headers["Cache-Control"] = "no-store"
    return await service.preferences()


@router.put("/preferences", dependencies=WRITE)
async def save_preferences(body: Preferences, response: Response, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.save_preferences(body.browser, body.sound)


@router.get("/summary")
async def summary(response: Response, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.summary()


@router.get("/conversations")
async def list_conversations(response: Response, page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(20, ge=1, le=100),
        state: Literal["waiting_for_staff", "staff", "closed", "bot"] | None = None, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    items, total = await service.page(page, page_size, state=state)
    return {"items": items, "page": page, "page_size": page_size, "total": total,
            "total_pages": (total + page_size - 1) // page_size}


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: UUID, response: Response, after: int = Query(0, ge=0),
        page_size: int = Query(100, ge=1, le=100), service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.detail(conversation_id, after, page_size)


@router.post("/conversations/{conversation_id}/claim", dependencies=WRITE)
async def claim(conversation_id: UUID, body: Revisioned, response: Response, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.claim(conversation_id, body.expected_revision)


@router.post("/conversations/{conversation_id}/assign", dependencies=WRITE)
async def assign(conversation_id: UUID, body: Assign, response: Response, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.assign(conversation_id, body.expected_revision, body.user_id)


@router.post("/conversations/{conversation_id}/state", dependencies=WRITE)
async def move(conversation_id: UUID, body: Move, response: Response, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.move(conversation_id, body.expected_revision, body.state)


@router.post("/conversations/{conversation_id}/reply", dependencies=WRITE)
async def reply(conversation_id: UUID, body: Reply, response: Response, service=Depends(inbox)):
    response.headers["Cache-Control"] = "no-store"
    return await service.reply(conversation_id, body.expected_revision, body.text)
