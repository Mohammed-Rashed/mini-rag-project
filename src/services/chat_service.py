"""Published-assistant chat using existing RAG and owned conversation services."""
from dataclasses import dataclass
from types import SimpleNamespace
from datetime import datetime, timezone
from uuid import UUID
from fastapi import HTTPException
from sqlalchemy import select, text, update
from models.relational import ApiKey, Assistant, KnowledgeBase, AuthSession, User, Membership, Organization
from db.tenant import bind_tenant
from repositories.assistant_repository import AssistantRepository
from repositories.rag_repository import RAGRepository
from services.api_key_service import authenticate_key, require_assistant_grant
from services.assistant_settings import AssistantSettings
from services.conversation_scope import ConversationScope, bind_conversation
from services.conversation_service import GREETING, ConversationService, HandoffActive
from services.greetings import GreetingResult, greeting_reply
from services.handoff import (UNANSWERED_LIMIT, WITH_STAFF, HandoffResult, asks_for_human, notice as handoff_notice,
    topic_reason, transition as handoff_transition)
from services.rag_service import RAGService
from services.usage_meter import UsageMeter
from services.quota_service import QuotaError
from services.chat_contract import chat_reply
from services.auth import authenticate, digest, Role
from repositories.membership_repository import MembershipRepository
from services.widget_service import WidgetError, resolve_session, widget_reply
from services.answer_cache import AnswerCacheScope, eligible


@dataclass(frozen=True)
class PublishedAssistant:
    id: UUID
    kb_id: UUID
    revision: int
    settings: dict


async def resolve_assistant(session, secret, assistant_id, *, lock=False):
    # A persist guard may enter from a tenant-bound conversation transaction.
    await session.execute(text("RESET ROLE"))
    principal = await authenticate_key(session, secret, lock=lock)
    await require_assistant_grant(session, principal, assistant_id)
    await bind_tenant(session, principal.tenant)
    query = AssistantRepository(session, principal.tenant.org_id).visible().where(Assistant.id == assistant_id)
    if lock:
        query = query.with_for_update(read=True, of=[Assistant, KnowledgeBase])
    assistant = await session.scalar(query)
    if assistant is None or assistant.status != "PUBLISHED":
        raise HTTPException(404, "Assistant not found")
    config = AssistantSettings.model_validate(assistant.settings)
    return principal, PublishedAssistant(assistant.id, assistant.kb_id, assistant.revision, config.model_dump())


class AssistantAccess(RAGRepository):
    def __init__(self, sessions, principal, assistant, secret, scope, stamp=None):
        super().__init__(sessions, principal.tenant, assistant.kb_id, secret)
        self.principal, self.assistant, self.scope = principal, assistant, scope
        self.knowledge = None
        self.stamp=stamp

    async def check(self, session, *, lock=False):
        principal, assistant = await resolve_assistant(session, self.token, self.assistant.id, lock=lock)
        if principal.key_id != self.principal.key_id or assistant != self.assistant:
            raise HTTPException(409, "Assistant configuration changed")
        return principal.tenant

    async def authorized_tenant(self, session):
        return await self.check(session)

    async def tool_scope(self, session):
        """EXT-02.B: Chat API tool context, bound to this conversation's scope for proof checks."""
        principal, assistant = await resolve_assistant(session, self.token, self.assistant.id)
        if principal.key_id != self.principal.key_id or assistant != self.assistant:
            raise HTTPException(409, "Assistant configuration changed")
        await bind_conversation(session, principal.tenant, self.scope)
        return principal.tenant, assistant, (self.scope, getattr(self, "conversation_id", None))

    async def snapshot(self):
        value = await super().snapshot()
        if self.stamp is not None and (self.stamp["kb_epoch"]!=value.epoch or
            self.stamp["config_id"]!=(str(value.config_id) if value.config_id else None) or self.stamp["config_hash"]!=value.config_hash):
            raise QuotaError(409,"replay_context_changed")
        if self.knowledge is None:
            self.knowledge = value
        return value

    async def persist_guard(self, session):
        tenant = await self.check(session, lock=True)
        kb = await session.get(KnowledgeBase, self.kb_id, populate_existing=True)
        if (self.knowledge is None or kb.content_epoch != self.knowledge.epoch
                or kb.active_embedding_config_id != self.knowledge.config_id):
            raise HTTPException(409, "Knowledge base changed")
        await session.execute(text("RESET ROLE"))
        await self.mark_used(session,tenant)
        # Membership and assistant/KB locks remain held until turn commit.
        await bind_conversation(session, tenant, self.scope)

    async def mark_used(self,session,tenant):
        await session.execute(update(ApiKey).where(ApiKey.id == self.principal.key_id,
            ApiKey.org_id == tenant.org_id).values(last_used_at=datetime.now(timezone.utc)))


class WidgetAccess(AssistantAccess):
    """Revalidates the guest session around retrieval and again under lock before persisting."""
    async def tool_scope(self, session):
        """EXT-09.C: only identified widgets run (private) catalog tools, bound to this visitor's conversation."""
        principal, assistant = await resolve_session(session, self.token, admitted=self.principal.session_id)
        if principal.verification_issuer_id is None:
            raise QuotaError(403, "tool_call_denied")  # anonymous widgets never run catalog tools
        if (principal.session_id, principal.widget_revision) != (self.principal.session_id, self.principal.widget_revision):
            raise WidgetError(409, "widget_changed")
        await bind_conversation(session, principal.tenant, principal.scope)
        return principal.tenant, assistant, (principal.scope, principal.conversation_id)

    def __init__(self, sessions, principal, assistant, token, stamp):
        RAGRepository.__init__(self, sessions, principal.tenant, assistant.kb_id, token)
        self.principal, self.assistant, self.scope, self.stamp, self.knowledge = principal, assistant, principal.scope, stamp, None

    async def check(self, session, *, lock=False):
        # EXT-09.D: the visitor may already be on the next page, which replaced the token this request came with.
        principal, assistant = await resolve_session(session, self.token, lock=lock, admitted=self.principal.session_id)
        if (principal.session_id, principal.widget_revision, principal.citations, principal.verification_issuer_id) != (
                self.principal.session_id, self.principal.widget_revision, self.principal.citations,
                self.principal.verification_issuer_id) or assistant != self.assistant:
            raise WidgetError(409, "widget_changed")
        return principal.tenant

    async def mark_used(self, session, tenant):
        pass  # Guest sessions expire by time; no per-use write is needed.


async def resolve_member(session, tenant, token, *, lock=False):
    """Revalidate the dashboard session and membership, then bind the tenant (shared with EXT-01.3)."""
    await session.execute(text("RESET ROLE"))
    user = await authenticate(session,token)
    if user.id != tenant.user_id:
        raise HTTPException(401,"Invalid session")
    current = await MembershipRepository(session).tenant(user.id,tenant.org_id)
    if current is None:
        raise HTTPException(404,"Organization not found")
    current.require(Role.OWNER,Role.ADMIN,Role.EDITOR)
    if lock:
        now=datetime.now(timezone.utc)
        locked=await session.scalar(select(AuthSession.id).join(User,User.id==AuthSession.user_id)
            .join(Membership,Membership.user_id==User.id).join(Organization,Organization.id==Membership.org_id)
            .where(AuthSession.access_digest==digest(token),AuthSession.revoked_at.is_(None),
                AuthSession.access_expires_at>now,AuthSession.refresh_expires_at>now,User.status=="ACTIVE",
                Membership.org_id==current.org_id,Membership.role.in_(["OWNER","ADMIN","EDITOR"]),Organization.status=="ACTIVE")
            .with_for_update(read=True,of=[AuthSession,Membership]))
        if locked is None:
            raise HTTPException(409,"Access changed")
    await bind_tenant(session,current)
    return current


async def resolve_dashboard(session, tenant, token, assistant_id, *, lock=False):
    current = await resolve_member(session, tenant, token, lock=lock)
    query=AssistantRepository(session,current.org_id).visible().where(Assistant.id==assistant_id)
    if lock:
        query=query.with_for_update(read=True,of=[Assistant,KnowledgeBase])
    assistant=await session.scalar(query)
    if assistant is None:
        raise HTTPException(404,"Assistant not found")
    config=AssistantSettings.model_validate(assistant.settings)
    return current,PublishedAssistant(assistant.id,assistant.kb_id,assistant.revision,config.model_dump())


class DashboardAssistantAccess(AssistantAccess):
    def __init__(self,sessions,tenant,assistant,token,scope,stamp=None,settings=None):
        RAGRepository.__init__(self,sessions,tenant,assistant.kb_id,token)
        self.assistant,self.scope,self.stamp,self.knowledge=assistant,scope,stamp,None
        self.settings=settings

    async def check(self,session,*,lock=False):
        tenant,assistant=await resolve_dashboard(session,self.tenant,self.token,self.assistant.id,lock=lock)
        if assistant!=self.assistant:
            raise HTTPException(409,"Assistant configuration changed")
        if self.settings is not None and self.stamp is not None:
            from services.assistant_read_tool import automatic_context
            current=await automatic_context(session,tenant,assistant,self.settings,lock=lock)
            if current!=self.stamp.get("read_tool"):
                raise QuotaError(409,"replay_context_changed")
            from services.catalog_routing import catalog_context
            if await catalog_context(session,tenant,assistant,self.settings,lock=lock)!=self.stamp.get("tool_catalog"):
                raise QuotaError(409,"replay_context_changed")
        return tenant

    async def mark_used(self,session,tenant):
        pass  # Dashboard uses an account session, never a customer integration key.

    async def tool_scope(self,session):
        tenant,assistant=await resolve_dashboard(session,self.tenant,self.token,self.assistant.id)
        return tenant,assistant,None  # no customer verification on the dashboard: public tools only


class ChatService:
    def __init__(self, settings, sessions, *, cache=None, factory=None):
        self.settings, self.sessions, self.cache, self.factory = settings, sessions, cache, factory

    async def run_read_tool(self,tenant,token,assistant_id,*,usage_ticket):
        # Explicit first-stage execution; no prompt parsing or second agent engine.
        from services.assistant_read_tool import execute
        return await execute(self,tenant,token,assistant_id,usage_ticket)

    async def preview_tool(self,tenant,token,tool_id,body,*,usage_ticket):
        # EXT-01.3.A explicit catalog preview; same egress, ledger and replay guards as chat.
        from services.tool_catalog import preview
        return await preview(self,tenant,token,tool_id,body,usage_ticket)

    async def answer(self, secret, body, *, usage_ticket=None):
        async with self.sessions() as session:
            principal, assistant = await resolve_assistant(session, secret, body.assistant_id)
        stamp=usage_ticket.context["stamp"] if usage_ticket else None
        if stamp and (stamp["assistant_revision"]!=assistant.revision or stamp["kb_id"]!=str(assistant.kb_id)):
            raise QuotaError(409,"replay_context_changed")
        scope = ConversationScope(principal.tenant.org_id, "EXTERNAL", body.external_user_id,
                                  str(principal.key_id), "api")
        access = AssistantAccess(self.sessions, principal, assistant, secret, scope,stamp)
        access.conversation_id = body.conversation_id  # EXT-02.B: proofs are bound to an existing conversation
        return await self._answer(principal.tenant,assistant,scope,access,body,usage_ticket,public=True)

    async def answer_dashboard(self,tenant,token,body,*,usage_ticket):
        async with self.sessions() as session:
            tenant,assistant=await resolve_dashboard(session,tenant,token,body.assistant_id)
        stamp=usage_ticket.context["stamp"]
        if stamp["assistant_revision"]!=assistant.revision or stamp["kb_id"]!=str(assistant.kb_id):
            raise QuotaError(409,"replay_context_changed")
        scope=ConversationScope.dashboard(tenant)
        access=DashboardAssistantAccess(self.sessions,tenant,assistant,token,scope,stamp,self.settings)
        return await self._answer(tenant,assistant,scope,access,body,usage_ticket,playground=True)

    async def answer_widget(self,token,message,*,usage_ticket,session_id=None):
        async with self.sessions() as session:
            principal,assistant=await resolve_session(session,token,admitted=session_id)
        stamp=usage_ticket.context["stamp"]
        if (stamp["assistant_revision"]!=assistant.revision or stamp["kb_id"]!=str(assistant.kb_id)
                or stamp.get("widget_revision")!=principal.widget_revision):
            raise QuotaError(409,"replay_context_changed")
        access=WidgetAccess(self.sessions,principal,assistant,token,stamp)
        body=SimpleNamespace(conversation_id=principal.conversation_id,message=message)
        render=lambda request_id,conversation_id,message_id,answer:widget_reply(
            request_id,conversation_id,message_id,answer,citations=principal.citations)
        conversation_id,message_id,answer=await self._answer(principal.tenant,assistant,principal.scope,access,body,
            usage_ticket,render=render,public=True)
        return render(usage_ticket.id,conversation_id,message_id,answer)

    def _reply(self,usage_ticket,conversation_id,result,render,playground):
        async def finalize(current, reply_id):
            reply=(render(usage_ticket.id,conversation_id,reply_id,result) if render else
                   chat_reply(usage_ticket.id,conversation_id,reply_id,result,include_excerpts=playground))
            await usage_ticket.finish(reply,session=current)
        return finalize if usage_ticket else None

    @staticmethod
    async def _pin_knowledge(access):
        # A turn without retrieval still pins the knowledge snapshot that persist_guard rechecks under lock.
        if getattr(access,"knowledge",False) is None and hasattr(access,"snapshot"):
            await access.snapshot()

    async def _staff_owned(self,tenant,assistant,scope,access,body,usage_ticket,conversation_id,config,render):
        """EXT-03.A: keep the customer's message for staff; the bot adds nothing and calls no model.

        EXT-03.D: while still waiting and the team is closed or absent, repeat the away message at most once
        per AWAY_REPEAT (decided under the conversation lock, so concurrent messages send it once)."""
        from services.support_hours import away_message, reminder_due, utcnow
        away=await away_message(self.sessions,tenant,config.language)
        chosen={"result":HandoffResult(handoff_notice(config,"with_staff"),"with_staff")}
        def on_locked(current,conversation):
            now=utcnow()
            if away and conversation.handoff_state=="waiting_for_staff" and reminder_due(conversation,now):
                conversation.away_notified_at=now
                chosen["result"]=HandoffResult(away,"away")
        async def finalize(current,reply_id):
            done=self._reply(usage_ticket,conversation_id,chosen["result"],render,False)
            if done:
                await done(current,reply_id)
        await self._pin_knowledge(access)
        async with self.sessions() as session:
            conversations=ConversationService(session,tenant,scope,self.settings)
            message_id=await conversations.append_user(conversation_id,assistant.id,body.message,
                authorize=access.persist_guard,finalize=finalize,on_locked=on_locked)
        if usage_ticket:
            usage_ticket.completed=True
        return conversation_id,message_id,chosen["result"]

    async def _handoff_notice(self,tenant,config):
        """EXT-03.D: the away message replaces "a staff member will reply soon" when nobody can reply now."""
        from services.support_hours import away_message
        away=await away_message(self.sessions,tenant,config.language)
        return away or handoff_notice(config,"handed_off"), away is not None

    async def _answer(self,tenant,assistant,scope,access,body,usage_ticket,*,playground=False,render=None,public=False):
        async with self.sessions() as session:
            conversations = ConversationService(session, tenant, scope, self.settings)
            conversation_id = body.conversation_id
            if conversation_id is None:
                value = await conversations.create(assistant.id)
                conversation_id = value.id
            history, sequence = await conversations.history(conversation_id, assistant.id, with_sequence=True)
            state, _, streak = conversations.handoff
        config = AssistantSettings.model_validate(assistant.settings)
        # EXT-03.A: public channels only. Staff ownership silences the bot even when triggers are disabled.
        if not playground and state in WITH_STAFF:
            return await self._staff_owned(tenant,assistant,scope,access,body,usage_ticket,conversation_id,config,render)
        handoff_reason=None
        if not playground and config.handoff and asks_for_human(body.message):
            handoff_reason="customer_request"  # no model call: the customer asked for a person
        elif not playground and config.handoff:
            # EXT-03.E: complaints, refunds and the org's own phrases also go to staff before any model call.
            handoff_reason=topic_reason(body.message,config.handoff_topics,config.handoff_phrases)
        # Only public first turns may share an answer, and only within one API key or widget.
        answer_scope = (AnswerCacheScope(scope.channel, scope.integration_id, assistant.id, assistant.revision)
            if public and not playground and eligible(self.settings, self.cache, config, scope, history) else None)
        result=None
        away=False
        if handoff_reason:
            notice_text,away=await self._handoff_notice(tenant,config)
            result=HandoffResult(notice_text,"handed_off")
            await self._pin_knowledge(access)
        # AQ-02: only a greeting, thanks or a goodbye. The Playground replies the same way, so owners can test it.
        greeting=greeting_reply(body.message,config.language) if result is None else None
        if greeting:
            result=GreetingResult(greeting)
            await self._pin_knowledge(access)
        planner_usage=None
        stamp=usage_ticket.context["stamp"] if usage_ticket else {}
        # Dashboard: legacy/public catalog tools. Chat API and identified widgets: only private tools stamped at
        # admission (EXT-02.B, EXT-09.C).
        if result is None and (stamp.get("tool_catalog") or (playground and stamp.get("read_tool"))):
            from services.automatic_read_tool import answer_with_tool
            result,planner_usage=await answer_with_tool(self,tenant,assistant,access,body.message,history,usage_ticket)
        if result is None:
            result = await RAGService(self.settings, access, factory=self.factory, cache=self.cache,
                assistant_settings=config,
                usage_meter=UsageMeter(usage_ticket) if usage_ticket else None).answer(body.message, history=history,
                    answer_scope=answer_scope)
            if planner_usage is not None:
                from dataclasses import replace
                from services.tool_messages import combine_usage
                result=replace(result,usage=combine_usage(planner_usage,result.usage),
                    generation_ms=result.generation_ms+planner_usage.get("_generation_ms",0))
        found=result.found
        # EXT-07.B: recorded for the questions report. A fallback that the handoff notice replaces below is still
        # a question the assistant could not answer.
        outcome=("handoff" if handoff_reason else GREETING if greeting else "tool" if result.tool_results
                 else "answered" if found else "not_found")
        if (handoff_reason is None and not playground and config.handoff and not found
                and streak+1>=UNANSWERED_LIMIT):
            # Second unanswered turn in a row: the model's usage is kept, its fallback is replaced by the notice.
            handoff_reason="unanswered"
            notice_text,away=await self._handoff_notice(tenant,config)
            result=HandoffResult(notice_text,"handed_off",usage=result.usage,
                retrieval_ms=result.retrieval_ms,generation_ms=result.generation_ms)
        def on_locked(current,conversation):
            if playground:
                return
            if conversation.handoff_state=="closed":
                handoff_transition(current,conversation,"bot","customer_returned")
            if handoff_reason:
                handoff_transition(current,conversation,"waiting_for_staff",handoff_reason)
                if away:
                    from services.support_hours import utcnow
                    conversation.away_notified_at=utcnow()
            elif not greeting:  # "thanks" between two unanswered questions neither adds to the count nor clears it
                conversation.unanswered_streak=0 if found else conversation.unanswered_streak+1
        refs = [{"chunk_id":s.id, "text":s.text, "file_name":s.metadata["file_name"],
                 "page":s.metadata.get("display_page")} for s in result.sources]
        try:
            async with self.sessions() as session:
                conversations = ConversationService(session, tenant, scope, self.settings)
                message_id = await conversations.append_turn(conversation_id, assistant.id, body.message, result.answer,
                    sources=refs,tool_results=result.tool_results, expected_sequence=sequence,
                    authorize=access.persist_guard,finalize=self._reply(usage_ticket,conversation_id,result,render,playground),
                    require_bot=not playground,on_locked=on_locked,outcome=outcome)
        except HandoffActive:
            # Staff took over during generation: drop the late reply, keep the message and the incurred usage.
            return await self._staff_owned(tenant,assistant,scope,access,body,usage_ticket,conversation_id,config,render)
        if usage_ticket:
            usage_ticket.completed=True
        return conversation_id, message_id, result
