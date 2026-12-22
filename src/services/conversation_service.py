import json
from datetime import datetime, timezone
from pathlib import PureWindowsPath
from uuid import UUID
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, ConfigDict, Field

from models.relational import Conversation, Message
from repositories.assistant_repository import AssistantRepository
from repositories.conversation_repository import ConversationRepository
from repositories.membership_repository import MembershipRepository
from services.conversation_scope import bind_conversation
from services.tool_messages import EVIDENCE

# EXT-07.B: `not_found` means the assistant looked and had no answer, whatever text the customer then saw;
# `handoff` means the question went to staff before the assistant tried to answer it.
OUTCOMES = ("answered", "tool", "not_found", "handoff")
GREETING = "greeting"  # AQ-02: the message asked nothing, so its reply is not rated and not in the questions report


class HandoffActive(Exception):
    """EXT-03.A: staff took the conversation while the bot was generating; its reply must not be stored or sent."""


class StoredSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_id: UUID
    text: str = Field(min_length=1, max_length=200000)
    file_name: str = Field(min_length=1, max_length=255)
    page: int | None = Field(default=None, ge=1, strict=True)


class ConversationService:
    def __init__(self, session, tenant, scope, settings):
        self.session, self.tenant, self.scope, self.settings = session, tenant, scope, settings
        self.repo = ConversationRepository(session, scope)
        self.handoff = ("bot", 1, 0)  # (state, revision, unanswered streak) as read with the history

    async def bind(self):
        # Rebind after commit/rollback, and recheck current membership for internal callers.
        if self.session.new or self.session.dirty or self.session.deleted:
            raise ValueError("Conversation service requires a clean session")
        await self.session.rollback()
        tenant = await MembershipRepository(self.session).tenant(self.tenant.user_id, self.tenant.org_id)
        if tenant is None:
            raise HTTPException(404, "Organization not found")
        await bind_conversation(self.session, tenant, self.scope)

    async def checked(self, conversation_id, assistant_id=None, *, lock=False):
        value = await self.repo.get(conversation_id, assistant_id, lock=lock)
        if value is None:
            raise HTTPException(404, "Conversation not found")
        return value

    async def create(self, assistant_id):
        await self.bind()
        if await AssistantRepository(self.session, self.scope.org_id).get(assistant_id) is None:
            raise HTTPException(404, "Assistant not found")
        value = Conversation(org_id=self.scope.org_id, assistant_id=assistant_id,
            **{key: getattr(self.scope, key) for key in ("actor_kind", "actor_id", "integration_id", "channel")})
        self.session.add(value)
        await self.session.commit()
        return value

    async def append_turn(self, conversation_id, assistant_id, question, answer, *, sources=(), failed=False,
                          tool_results=(), expected_sequence=None, authorize=None, finalize=None,
                          require_bot=False, on_locked=None, outcome=None):
        if outcome is not None and outcome not in (*OUTCOMES, GREETING):
            raise ValueError("Invalid answer outcome")
        for value, limit in ((question, 1000), (answer, 200000)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
                raise ValueError("Invalid conversation text")
        if len(sources) > 100:
            raise ValueError("Too many sources")
        serialized = [StoredSource.model_validate(source).model_dump(mode="json") for source in sources]
        if len(tool_results)>1:
            raise ValueError("Too many tool results")
        tools=[EVIDENCE.validate_python(value).model_dump(mode="json") for value in tool_results]
        # Projected catalog output is capped at 16 KiB; this leaves room for arguments and provenance.
        if len(json.dumps(tools).encode())>32768:
            raise ValueError("Tool evidence too large")
        if any(PureWindowsPath(s["file_name"]).name != s["file_name"] or
               not s["file_name"].strip() or not s["text"].strip() or
               "\x00" in s["text"] or "\x00" in s["file_name"] for s in serialized):
            raise ValueError("Invalid conversation source")
        if len(json.dumps(serialized).encode()) > 262144:
            raise ValueError("Conversation sources too large")
        await self.bind()
        if authorize is not None:
            await authorize(self.session)
        value = await self.checked(conversation_id, assistant_id, lock=True)
        if require_bot and value.handoff_state in ("waiting_for_staff", "staff"):
            raise HandoffActive()  # rechecked under the row lock: a late bot reply is never persisted
        if expected_sequence is not None and value.next_sequence != expected_sequence:
            raise HTTPException(409, "Conversation changed; reload before retrying")
        if on_locked is not None:
            on_locked(self.session, value)
        sequence = value.next_sequence
        status = "FAILED" if failed else "COMPLETED"
        for offset, role, content, refs in ((0, "user", question, []), (1, "assistant", answer, serialized)):
            message = Message(org_id=self.scope.org_id, conversation_id=value.id,
                sequence=sequence + offset, role=role, text=content, sources=refs, status=status,
                tool_results=tools if role=="assistant" else [],
                outcome=outcome if role == "assistant" else None)
            self.session.add(message)
        value.next_sequence += 2
        value.updated_at = datetime.now(timezone.utc)
        if finalize is not None:
            await self.session.flush()
            await finalize(self.session,message.id)
        await self.session.commit()
        return message.id

    async def append_user(self, conversation_id, assistant_id, question, *, authorize=None, finalize=None,
                          on_locked=None):
        """EXT-03.A: store a customer message while staff own the conversation; no bot reply is added."""
        if not isinstance(question, str) or not question.strip() or len(question) > 1000 or "\x00" in question:
            raise ValueError("Invalid conversation text")
        await self.bind()
        if authorize is not None:
            await authorize(self.session)
        value = await self.checked(conversation_id, assistant_id, lock=True)
        if on_locked is not None:
            on_locked(self.session, value)
        message = Message(org_id=self.scope.org_id, conversation_id=value.id, sequence=value.next_sequence,
            role="user", text=question, sources=[], status="COMPLETED", tool_results=[])
        self.session.add(message)
        value.next_sequence += 1
        value.updated_at = datetime.now(timezone.utc)
        if finalize is not None:
            await self.session.flush()
            await finalize(self.session, message.id)
        await self.session.commit()
        return message.id

    async def history(self, conversation_id, assistant_id, *, with_sequence=False):
        await self.bind()
        value = await self.checked(conversation_id, assistant_id)
        sequence = value.next_sequence
        self.handoff = (value.handoff_state, value.handoff_revision, value.unanswered_streak)
        count = self.settings.RAG_HISTORY_MAX_MESSAGES
        budget = self.settings.RAG_HISTORY_MAX_CHARS
        if type(count) is not int or type(budget) is not int or not 0 <= count <= 50 or not 0 <= budget <= 20000:
            raise ValueError("Invalid history bounds")
        rows = await self.repo.history(conversation_id, count, budget) if count and budget else []
        result = []
        for role, content in rows:
            if budget <= 0:
                break
            if role not in ("user", "assistant", "staff"):
                raise ValueError("Invalid stored history role")
            # EXT-03.B: after a resume the bot sees what staff told the customer as its own side of the chat.
            content = content[-budget:]
            result.append((HumanMessage if role == "user" else AIMessage)(content=content))
            budget -= len(content)
        # No database transaction remains open while a future caller invokes a provider.
        await self.session.rollback()
        history = list(reversed(result))
        return (history, sequence) if with_sequence else history

    async def page(self, page, size, assistant_id=None):
        await self.bind()
        return await self.repo.page(page, size, assistant_id)

    async def detail(self, conversation_id, after, size):
        await self.bind()
        value = await self.checked(conversation_id)
        messages, more = await self.repo.messages(conversation_id, after, size)
        return value, messages, more
