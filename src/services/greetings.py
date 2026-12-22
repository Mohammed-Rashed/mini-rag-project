"""AQ-02: a message that only greets, thanks or says goodbye gets a short fixed reply in the assistant's language.

Nothing is retrieved and no model is called. Every word must be on the lists below: "hello, how much is shipping?"
is a question, so it takes the normal path, and so does any wording that is not listed."""
import re
from dataclasses import dataclass, field

from services.handoff import normalize

MAX_LENGTH = 100  # characters after cleaning; a real greeting is far shorter
_MERCY = r"(?: (?:و ?)?رحمه الله(?: تعالي)?)?(?: (?:و ?)?بركاته)?"
_GOOD = r"(?:ال)?(?:خير|خيرات|نور|فل|ورد|ياسمين|سعيد)"
_KHEIR = r" ?[ae]l ?(?:kh|5)[aei]{1,2}y?r"
# Written as `normalize` leaves them (أ -> ا, ى -> ي, ة -> ه, lower case), punctuation removed. When a message has
# several kinds the first one here decides the reply: a salam is always returned, "thanks, bye" is a goodbye.
PHRASES = {
    "salam": [rf"ا?ل?سلامو?(?: الله)? ?عليك(?:م|وا?)?{_MERCY}",
              r"(?:[ae][sl] ?|[ae])?salaa?m[uo]? ?3?a?l[aei]{1,2}y?k[uo]m?"],
    "morning": [rf"صباح(?:ك|كم)? {_GOOD}", r"صباحو", r"يسعد(?:لي)? صباحكم?", r"good ?morning", rf"saba[h7]{_KHEIR}"],
    "evening": [rf"مسا(?:ء|ءك|ءكم|ك|كم)? ?{_GOOD}", r"يسعد(?:لي)? مساء?كم?", r"good ?evening", rf"masa2?{_KHEIR}"],
    "bye": [r"مع (?:الف )?السلامه", r"باي", r"الي اللقاء", r"في (?:امان|رعايه|حفظ) الله", r"تصبح(?:ي|وا?)? علي خير",
            r"(?:يوم|نهار|ليله|ليلت)(?:ك|كم)? سعيده?", r"(?:good ?)?bye", r"see (?:you|u|ya)(?: later| soon| tomorrow)?",
            r"good ?night", r"have a (?:good|great|nice|lovely) (?:day|evening|night|weekend|one)", r"take care"],
    "thanks": [r"(?:الف )?شكر(?:ا{1,2}|ن)?", r"متشكر(?:ه|ين)?", r"مشكور(?:ه|ين)?", r"ممنون(?:ه|ين)?",
               r"[تي]سلم(?:ي|وا?)?(?: (?:ايد|يد)ي?(?:ك|كم|كي))?", r"جزا(?:ك|كم|كي) الله (?:كل )?خيرا?",
               r"بارك الله في(?:ك|كم|كي)", r"(?:ربنا|الله) (?:يخلي|يكرم|يسعد)(?:ك|كم|كي)",
               r"ربنا يبارك(?: ?(?:في|ل)(?:ك|كم|كي))?", r"(?:الله )?يعطي(?:ك|كم|كي) (?:ال|الف )?عافيه",
               r"ك[تث]ر خير(?:ك|كم)", r"ميرسي", r"ثانكس", r"ثانك ?يو",
               r"(?:many )?thanks?(?: ?you| u)?", r"tha?n?x", r"tnx", r"ty", r"much appreciated",
               r"(?:i )?(?:really )?appreciate (?:it|that)", r"sh[ou]kran", r"mer[cs]i"],
    "hello": [r"(?:يا )?(?:اهلا|اهلين|هلا)(?: (?:و ?)?سهلا| والله)?(?: (?:ب|في)ي?كم?| بحضرتك)?", r"مرحب(?:ا|تين)", r"سلام", r"ها{1,2}ي",
              r"هالو", r"الو", r"حيا(?:ك|كم) الله", rf"عليكم السلام{_MERCY}", r"ازا?ي(?:ك|كم|كو)",
              r"ازا?ي (?:حضرتك|الحال|حالك)", r"عامل(?:ه|ين)? ايه?", r"(?:ايه )?اخبار(?:ك|كم| حضرتك)(?: ايه?)?",
              r"كيف(?:ك|كم| حالكم?| الحال)", r"شلونكم?", r"شخباركم?",
              r"hi{1,2}", r"hello", r"hey{1,2}", r"good ?(?:day|afternoon)", r"how (?:are|r) (?:you|u)(?: doing)?(?: today)?",
              r"how ?(?:s|is) it going", r"what ?s up", r"salaa?m", r"ahlan(?: wa ?sahlan)?", r"mar[h7]aba", r"ez{1,2}ay{1,2}[ae]k"],
    # Allowed around a phrase, never enough on their own: "ok" or "تمام" may be the answer to something.
    "filler": [r"يا (?:(?:استاذه?|دكتوره?|بشمهندس|باشمهندس|مستر|مس) )?\w+", r"ل(?:ك|كم|يك|يكي|يكم|يكو|حضرتك)", r"عليكم?",
               r"جدا|اوي|قوي|كتير|كثير|جزيلا|بجد|جميعا|تمام|اوكي?|ماشي|طيب|طب|حاضر|خلاص|لا|حضرتك",
               r"علي (?:سرعه )?(?:ال)?(?:مساعد|رد|اهتمام|متابع|توضيح|معلوم|وقت|ذوق)(?:ه|ات|ك|كم|تك|تكم)?(?: السريع)?",
               r"ل(?:ل|ال)?(?:مساعد|اهتمام|متابع)(?:ه|ك|كم|تك|تكم)?",
               r"there|all|everyone|guys|team|sir|madam|dear|again|so much|very much|a lot|and|then|for now",
               r"ok(?:ay)?|great|perfect|awesome|cool|good|fine|alright|no",
               r"for (?:your|the|all your) (?:quick |kind )?(?:help|support|time|assistance|reply|response|answer|info|information)"],
}
_NEXT = re.compile(r"(?:و ?)?(?:" + "|".join(f"(?P<{kind}>{'|'.join(items)})" for kind, items in PHRASES.items()) + r")(?: |$)")
REPLIES = {
    "ar": {"salam": "وعليكم السلام ورحمة الله وبركاته! أقدر أساعدك في إيه؟",
           "morning": "صباح النور! أقدر أساعدك في إيه؟",
           "evening": "مساء النور! أقدر أساعدك في إيه؟",
           "bye": "مع السلامة! لو احتجت أي حاجة، ابعت لنا هنا في أي وقت.",
           "thanks": "العفو! لو عندك أي سؤال تاني، أنا موجود.",
           "hello": "أهلًا بيك! أقدر أساعدك في إيه؟"},
    "en": {"salam": "Wa alaikum assalam! How can I help you?",
           "morning": "Good morning! How can I help you?",
           "evening": "Good evening! How can I help you?",
           "bye": "Goodbye! Message us here any time you need help.",
           "thanks": "You're welcome! If you have another question, just ask.",
           "hello": "Hello! How can I help you?"},
}


@dataclass(frozen=True)
class GreetingResult:
    """Shaped like HandoffResult: a fixed reply that the existing renderers and ledger finish."""
    answer: str
    greeting: bool = True  # tells the website bubble that this is not an answer to rate
    found: bool = True
    sources: list = field(default_factory=list)
    prompt_version: str = "greeting-v1"
    retrieval_ms: float = 0
    generation_ms: float = 0
    usage: dict = field(default_factory=dict)
    tool_results: list = field(default_factory=list)


def greeting_kind(message):
    """The key of the reply, or None as soon as one word is not part of a greeting."""
    text = " ".join(re.findall(r"\w+", normalize(message)))
    text = re.sub(r"(\w)\1{2,}", r"\1", text)  # "شكراااا", "hiiii"
    if len(text) > MAX_LENGTH:
        return None
    kinds, place = set(), 0
    while place < len(text):
        match = _NEXT.match(text, place)
        if match is None:
            return None
        kinds.add(match.lastgroup)
        place = match.end()
    return next((kind for kind in PHRASES if kind in kinds - {"filler"}), None)


def greeting_reply(message, language):
    kind = greeting_kind(message)
    return REPLIES.get(language, REPLIES["en"])[kind] if kind else None
