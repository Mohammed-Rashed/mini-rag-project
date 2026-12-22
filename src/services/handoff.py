"""EXT-03.A: who answers a conversation (bot or staff) and the rules for moving between them.

States: bot -> waiting_for_staff -> staff -> closed (and back to bot). Only public channels (Chat API, widget,
WhatsApp) hand off; the dashboard playground never does. Triggers apply only when the assistant enables
`handoff`, so an organization without staff never silences its customers by accident.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone

from fastapi import HTTPException

from models.relational import ConversationHandoffEvent

STATES = ("bot", "waiting_for_staff", "staff", "closed")
WITH_STAFF = ("waiting_for_staff", "staff")
UNANSWERED_LIMIT = 2
# Staff/admin moves. Automatic moves (customer request, unanswered, customer returning after close) are separate.
ALLOWED = {
    "bot": {"waiting_for_staff", "staff"},
    "waiting_for_staff": {"staff", "bot", "closed"},
    "staff": {"bot", "closed", "waiting_for_staff"},
    "closed": {"bot"},
}
NOTICE = {
    "en": {"handed_off": "I'm passing your conversation to our team. A staff member will reply here as soon as possible.",
           "with_staff": "Your conversation is with our team. A staff member will reply here as soon as possible."},
    "ar": {"handed_off": "حوّلت محادثتك لفريق خدمة العملاء، وهيرد عليك موظف هنا في أقرب وقت.",
           "with_staff": "محادثتك دلوقتي مع فريق خدمة العملاء، وهيرد عليك موظف هنا في أقرب وقت."},
}

_MARKS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"})
_AR_WANT = r"(عايز|عاوز|عاوزه|عايزه|اريد|ابغي|ابي|محتاج|محتاجه|بدي|ممكن|لو سمحت|عايزين|نريد)"
_AR_TALK = r"(اكلم|اتكلم|اتواصل|التواصل|اتحدث|التحدث|كلم|اكلمك)"
_AR_HUMAN = r"(موظف|موظفه|حد|شخص|انسان|بني ادم|بنی ادم|مندوب|خدمه العملاء|الدعم|ممثل)"
PATTERNS = [
    re.compile(rf"{_AR_WANT}\s+{_AR_TALK}\s+(مع\s+)?{_AR_HUMAN}"),
    # Imperatives only: "وصل لحد فين" (how far did it get) must not hand off.
    re.compile(rf"(حولني|حولوني|وصلني|وصلوني)\s*(ل|الي|علي|مع)?\s*{_AR_HUMAN}"),
    re.compile(r"^\s*(كلمني|كلموني|عايز|عاوز|اريد)?\s*(موظف|موظفه|خدمه العملاء|مندوب)\s*(لو سمحت|من فضلك|بسرعه)?\s*[؟?!.]*\s*$"),
    re.compile(r"\b(talk|speak|chat)\s+(to|with)\s+(a\s+|an\s+|the\s+)?(human|person|agent|representative|someone|real person|staff|support team)\b"),
    re.compile(r"\b(human|live|real)\s+(agent|person|support)\b"),
    re.compile(r"\b(transfer|connect)\s+me\s+to\s+(a\s+|an\s+)?(human|agent|person|representative|staff)\b"),
    re.compile(r"^\s*(agent|human|representative|operator)\s*[.!?]*\s*$"),
]


# EXT-03.E topics. A refund needs an intent ("I want to return this", "رجعولي فلوسي"): asking about the
# return policy is answered by the assistant from the documents.
_AR_OBJECT = r"(المنتج|الطلب|الاوردر|اوردر|الحاجه|الحاجات|القطعه|الجهاز|الشحنه|المبلغ|فلوسي|الفلوس|الموبايل|ده|دي|دا)"
# "ممكن ارجع المنتج بعد 14 يوم؟" asks about the policy; "عايز ارجع المنتج بعد ما جربته" is an intent.
_AR_POLICY = r"(?!.*(سياسه|شروط|اعرف))(?!.*ممكن.*(بعد|خلال|كام))"
TOPICS = {
    "complaint": [
        re.compile(r"(شكوي|شكاوي|اشتكي|بشتكي|هشتكي|اشتكيت|عايز اشتكي|اقدم شكوي|تقديم شكوي)"),
        re.compile(r"\b(complaint|complain|complaining)\b"),
    ],
    "refund": [
        re.compile(rf"^{_AR_POLICY}.*{_AR_WANT}\s+(ا)?(استرجع|استرد|ارجع|ارجّع|ابدل|استبدل|ترجيع|استرجاع|استرداد|ارجاع|استبدال)\s+{_AR_OBJECT}"),
        re.compile(r"(رجعولي|رجعلي|رجعوا لي|ترجعولي|ترجعوا لي|رجعو لي)\s+(فلوسي|الفلوس|المبلغ)"),
        re.compile(rf"{_AR_WANT}\s+(فلوسي|استرداد فلوسي|استرجاع فلوسي)"),
        re.compile(r"\b(i want|i'd like|i would like|i need|can i get|can i have|give me)\s+(a\s+)?refund\b"),
        re.compile(r"\brefund\s+(me|my)\b"),
        re.compile(r"\b(i want|i'd like|i would like|i need)\s+to\s+(return|exchange)\s+(it|this|my|the)\b"),
        re.compile(r"\bmy money back\b"),
    ],
}


def normalize(value):
    value = unicodedata.normalize("NFKC", value or "").lower()
    return " ".join(_MARKS.sub("", value).translate(_ALEF).split())


def asks_for_human(message):
    text = normalize(message)[:1000]
    return any(pattern.search(text) for pattern in PATTERNS)


def topic_reason(message, topics=(), phrases=()):
    """EXT-03.E: `topic:complaint`, `topic:refund` or `topic:custom` when the message matches, else None."""
    text = normalize(message)[:1000]
    for topic in ("complaint", "refund"):
        if topic in topics and any(pattern.search(text) for pattern in TOPICS[topic]):
            return "topic:" + topic
    padded = f" {text} "
    for phrase in phrases:
        wanted = normalize(phrase)
        if wanted and f" {wanted} " in padded:
            return "topic:custom"
    return None


def notice(settings, kind):
    language = settings.get("language") if isinstance(settings, dict) else getattr(settings, "language", "en")
    return NOTICE.get(language, NOTICE["en"])[kind]


@dataclass(frozen=True)
class HandoffResult:
    """Shaped like RAGResult so the existing renderers and ledger finish it; no model call, no sources."""
    answer: str
    # "handed_off": this turn moved the chat to staff; "with_staff": the bot stays silent;
    # "away" (EXT-03.D): still waiting and nobody can reply now, so the away message is sent (WhatsApp too).
    handoff: str
    found: bool = True
    sources: list = field(default_factory=list)
    prompt_version: str = "handoff-v1"
    retrieval_ms: float = 0
    generation_ms: float = 0
    usage: dict = field(default_factory=dict)
    tool_results: list = field(default_factory=list)


def reply_status(answer):
    return getattr(answer, "handoff", None) or ("answered" if answer.found else "answer_not_found")


KEEP = object()


def transition(session, conversation, to_state, reason, *, actor_user_id=None, now=None, assigned=KEEP):
    """Apply one state and/or assignment change to a locked conversation row and append its audit event.
    Returning to the bot or closing always clears the assignment."""
    if to_state not in STATES:
        raise ValueError("Invalid handoff state")
    previous, holder = conversation.handoff_state, conversation.assigned_user_id
    target = holder if assigned is KEEP else assigned
    if to_state in ("bot", "closed"):
        target = None
    if previous == to_state and target == holder:
        return False
    now = now or datetime.now(timezone.utc)
    if previous == to_state:
        reason = "assigned" if target else "unassigned"
    else:
        conversation.handoff_state, conversation.handoff_reason, conversation.handoff_at = to_state, reason[:32], now
    conversation.assigned_user_id = target
    conversation.handoff_revision += 1
    if to_state == "bot":
        conversation.unanswered_streak = 0
    session.add(ConversationHandoffEvent(org_id=conversation.org_id, conversation_id=conversation.id,
        from_state=previous, to_state=to_state, reason=reason[:32], revision=conversation.handoff_revision,
        actor_user_id=actor_user_id, assigned_user_id=target))
    return True


def staff_transition(session, conversation, to_state, expected_revision, actor_user_id):
    if conversation.handoff_revision != expected_revision:
        raise HTTPException(409, "Conversation handoff changed; reload before retrying")
    if to_state not in ALLOWED.get(conversation.handoff_state, ()):
        raise HTTPException(409, "This handoff change is not allowed from the current state")
    transition(session, conversation, to_state, "staff" if to_state != "bot" else "resumed", actor_user_id=actor_user_id)
