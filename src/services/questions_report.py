"""EXT-07.B: what customers asked and how it went, for owners and admins.

Read-only over the existing history: there is no second ledger and no stored copy, so a deleted conversation leaves
the report too. Reads use the same history_reader transaction as the conversation history. Playground tests are not
customer questions and are left out. Questions, answers and comments are returned to the caller only; they are never
logged or metered. EXT-07.D adds the answer that staff wrote for a question (see written_answers.py)."""
import hashlib
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, text as sql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased

from models.relational import Assistant, Conversation, ConversationHandoffEvent, Message, MessageFeedback, WrittenAnswer
from services.conversation_service import GREETING, OUTCOMES
from services.handoff import normalize
from services.history_service import CHANNELS, bind_reader, utc
from services.message_feedback import is_notice
from services.written_answers import written_answers

CUSTOMER_CHANNELS = tuple(channel for channel in CHANNELS if channel != "dashboard")
DEFAULT_DAYS = 30
MAX_DAYS = 92  # one calendar quarter
MAX_GROUPED = 2000  # the newest unanswered questions read into memory for grouping
ANSWER_CHARS = 500
TIMEOUT_MS = 5_000  # per query: the report shares the connection pool with customer chats


@dataclass(frozen=True)
class ReportFilter:
    since: datetime
    until: datetime
    assistant_id: UUID | None = None


ANY_TIME = ReportFilter(datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(9999, 1, 1, tzinfo=timezone.utc))


def report_filter(since=None, until=None, assistant_id=None):
    """A bounded period in UTC; a time without an offset is read as UTC, like the history filters."""
    try:
        until = (utc(until) or datetime.now(timezone.utc)).astimezone(timezone.utc)
        since = utc(since).astimezone(timezone.utc) if since else until - timedelta(days=DEFAULT_DAYS)
    except OverflowError:
        raise HTTPException(422, "Unsupported date") from None
    if since >= until:
        raise HTTPException(422, "since must be before until")
    if until - since > timedelta(days=MAX_DAYS):
        raise HTTPException(422, f"The period can be at most {MAX_DAYS} days")
    return ReportFilter(since, until, assistant_id)


def rate(part, whole):
    """A share between 0 and 1, or None when there is nothing to measure: "no data" is never reported as 0 %."""
    return part / whole if whole else None


def question_key(text):
    """Repeated questions differ in case, spelling variants, spacing and punctuation, not in words."""
    text = normalize(text)
    return " ".join(re.findall(r"\w+", text)) or text


def question_digest(text):
    return hashlib.sha256(question_key(text).encode()).hexdigest()


def group_questions(rows):
    """Newest-first rows to groups by (knowledge base, question digest). Assistants with the same knowledge base
    share a group, because one written answer serves them all."""
    groups = {}
    for row in rows:
        group = groups.setdefault((row.kb_id, question_digest(row.question)), {"message_id": row.id, "question": row.question,
            "times": 0, "last_asked_at": row.created_at, "conversation_id": row.conversation_id, "channel": row.channel,
            "assistant_name": row.assistant_name})
        group["times"] += 1
    return groups


def with_answers(groups, answers):
    """Add the written answers, {group key: (public answer, searchable since)}. Questions that still need somebody
    come first, then the most repeated; equal ones stay newest first."""
    for key, group in groups.items():
        answer, since = answers.get(key, (None, None))
        ready = answer is not None and answer["state"] == "ready"
        # Asked again although the answer was already searchable, and still not found.
        group.update(answer=answer, asked_again=ready and group["last_asked_at"] > since)
    return sorted(groups.values(), key=lambda group: (group["answer"] is not None and group["answer"]["state"] != "failed"
                                                      and not group["asked_again"], -group["times"]))


class QuestionsReport:
    def __init__(self, session, tenant):
        self.session, self.tenant = session, tenant

    @asynccontextmanager
    async def _reading(self):
        await bind_reader(self.session, self.tenant)
        # The period decides the best plan; PostgreSQL's cached generic plan was ten times slower on 90 busy days.
        await self.session.execute(sql("SELECT set_config('plan_cache_mode', 'force_custom_plan', true), "
                                       "set_config('statement_timeout', :limit, true)"), {"limit": str(TIMEOUT_MS)})
        try:
            yield
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) != "57014":  # query_canceled
                raise
            raise HTTPException(503, "report_timeout") from None

    def _scoped(self, query, chosen, source):
        """`source` rows of customer conversations in the period, joined to their conversation."""
        query = (query.select_from(source)
            .join(Conversation, and_(Conversation.org_id == source.org_id, Conversation.id == source.conversation_id))
            .where(source.org_id == self.tenant.org_id, source.created_at >= chosen.since,
                   source.created_at < chosen.until, Conversation.channel.in_(CUSTOMER_CHANNELS)))
        return query if chosen.assistant_id is None else query.where(Conversation.assistant_id == chosen.assistant_id)

    def _answers(self, chosen, *columns):
        # A question and its reply are always stored together, so one assistant message is one customer question.
        # AQ-02: "hello" and "thanks" are not questions.
        return self._scoped(select(*columns), chosen, Message).where(
            Message.role == "assistant", Message.status == "COMPLETED", Message.outcome.is_distinct_from(GREETING))

    @staticmethod
    def _with_context(query):
        """Add the customer's question (the message just before the answer) and the assistant."""
        question = aliased(Message)
        return (query.add_columns(question.text.label("question"), Assistant.name.label("assistant_name"), Assistant.kb_id)
            .join(question, and_(question.org_id == Message.org_id, question.role == "user",
                  question.conversation_id == Message.conversation_id, question.sequence == Message.sequence - 1))
            .join(Assistant, and_(Assistant.org_id == Conversation.org_id, Assistant.id == Conversation.assistant_id)))

    async def summary(self, chosen):
        async with self._reading():
            outcomes = dict((await self.session.execute(
                self._answers(chosen, Message.outcome, func.count()).group_by(Message.outcome))).all())
            unknown = outcomes.pop(None, 0)
            counts = {name: outcomes.get(name, 0) for name in OUTCOMES}
            recorded = sum(counts.values())
            # Only website answers can be rated. Answers older than this report count only if somebody rated them.
            rated = self._answers(chosen, func.count(), func.count().filter(MessageFeedback.rating == "up"),
                    func.count().filter(MessageFeedback.rating == "down"))
            answers, up, down = (await self.session.execute(rated
                .outerjoin(MessageFeedback, MessageFeedback.message_id == Message.id)
                .where(Conversation.channel == "widget", ~is_notice(),
                       or_(Message.outcome.is_not(None), MessageFeedback.message_id.is_not(None))))).one()
            reasons = dict((await self.session.execute(self._answers(chosen, MessageFeedback.reason, func.count())
                .join(MessageFeedback, MessageFeedback.message_id == Message.id)
                .where(MessageFeedback.rating == "down").group_by(MessageFeedback.reason))).all())
            # Automatic moves only: an event with an actor is a staff member's own change.
            event = ConversationHandoffEvent
            handoffs = (await self.session.execute(self._scoped(select(event.reason, func.count()), chosen, event)
                .where(event.to_state == "waiting_for_staff", event.actor_user_id.is_(None))
                .group_by(event.reason).order_by(func.count().desc(), event.reason))).all()
            return {"since": chosen.since, "until": chosen.until,
                "questions": {"total": recorded + unknown, "recorded": recorded, "unknown": unknown, **counts,
                    "answered_rate": rate(counts["answered"] + counts["tool"], recorded),
                    "not_found_rate": rate(counts["not_found"], recorded),
                    "handoff_rate": rate(counts["handoff"], recorded)},
                "feedback": {"answers": answers, "up": up, "down": down, "rate": rate(up + down, answers),
                    "reasons": [{"reason": reason, "count": count} for reason, count in
                                sorted(reasons.items(), key=lambda item: (-item[1], item[0] or "~"))]},
                "handoffs": {"total": sum(count for _, count in handoffs),
                    "reasons": [{"reason": reason, "count": count} for reason, count in handoffs]}}

    async def unanswered(self, chosen, page, size):
        """Questions with no answer, grouped by wording. Returns the page, the number of groups, how many questions
        were grouped, and whether older ones were left out of the grouping."""
        async with self._reading():
            query = self._with_context(self._answers(chosen, Message.id, Message.created_at, Message.conversation_id,
                                                     Conversation.channel))
            rows = (await self.session.execute(query.where(Message.outcome == "not_found")
                .order_by(Message.created_at.desc(), Message.id.desc()).limit(MAX_GROUPED + 1))).all()
            kept = rows[:MAX_GROUPED]
            groups = group_questions(kept)
            answers = await written_answers(self.session, self.tenant.org_id,
                                            WrittenAnswer.question_digest.in_({digest for _, digest in groups}))
            items = with_answers(groups, {(row.kb_id, row.question_digest): (public, since) for row, public, since in answers})
            return items[(page - 1) * size:page * size], len(items), len(kept), len(rows) > len(kept)

    async def asked(self, message_id):
        """The knowledge base that needs an answer to this unanswered question, and the digest that finds it again."""
        async with self._reading():
            row = (await self.session.execute(self._with_context(self._answers(ANY_TIME, Message.id))
                .where(Message.id == message_id, Message.outcome == "not_found"))).one_or_none()
        if row is None:
            raise HTTPException(404, "Question not found")
        return row.kb_id, question_digest(row.question)

    async def negative(self, chosen, page, size):
        """Answers a website visitor marked 👎, newest first, with the question they reply to."""
        async with self._reading():
            down = (self._answers(chosen, Message.id, Message.created_at, Message.conversation_id,
                    func.left(Message.text, ANSWER_CHARS).label("answer"),
                    (func.length(Message.text) > ANSWER_CHARS).label("answer_cut"), MessageFeedback.reason, MessageFeedback.comment)
                .join(MessageFeedback, MessageFeedback.message_id == Message.id).where(MessageFeedback.rating == "down"))
            total = await self.session.scalar(down.with_only_columns(func.count(), maintain_column_froms=True))
            rows = (await self.session.execute(self._with_context(down).order_by(Message.created_at.desc(), Message.id.desc())
                .offset((page - 1) * size).limit(size))).all()
            return [{"message_id": row.id, "answered_at": row.created_at, "conversation_id": row.conversation_id,
                     "question": row.question, "answer": row.answer, "answer_cut": row.answer_cut, "reason": row.reason,
                     "comment": row.comment, "assistant_name": row.assistant_name} for row in rows], total
