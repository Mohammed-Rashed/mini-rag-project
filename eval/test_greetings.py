"""AQ-02 greetings. The rule tests run anywhere; the rest needs MR22/MR23/MR29/EXT04_INTEGRATION=1
(disposable PostgreSQL + Redis). Models are doubles; no provider is called."""
import os
import unittest

from alembic import command
from postgres_fixture import PostgresFixture
from services.greetings import PHRASES, REPLIES, greeting_kind, greeting_reply

INTEGRATION = os.getenv("MR29_INTEGRATION") == "1" and os.getenv("EXT04_INTEGRATION") == "1"
if INTEGRATION:
    import test_staff_inbox as inbox_fixture
    import test_whatsapp_messages as whatsapp_fixture
    from test_handoff import NOT_FOUND
    Base, WhatsApp = inbox_fixture.StaffInboxTests, whatsapp_fixture.WhatsAppMessageTests
else:
    Base = WhatsApp = unittest.TestCase


class GreetingRuleTests(unittest.TestCase):
    def test_messages_that_only_greet_thank_or_say_goodbye(self):
        for kind, messages in {
            "salam": ("السلام عليكم", "السَّلامُ عَلَيْكُم", "سلام عليكم", "السلامو عليكو", "السلام عليكم ورحمة الله وبركاته 🌹",
                      "السلام عليكم و رحمة الله و بركاته", "السلام عليكم، صباح الخير يا فندم", "Assalamu alaikum", "salam 3alekom"),
            "morning": ("صباح الخير", "صباح النور يا جماعة", "صباح الخير عليكم", "Good morning!", "hi, good morning", "sabah el kheir"),
            "evening": ("مساء الخير", "مسا النور", "مساء الخير يا أستاذ أحمد", "Good evening", "masa2 el 5eir"),
            "bye": ("مع السلامة", "باي باي", "تصبح على خير", "شكرًا، مع السلامة", "Bye!", "thanks and bye", "Have a nice day", "good night"),
            "thanks": ("شكرا", "شكرًا جزيلاً", "شكراااا ❤️", "متشكر جدًا", "تسلم ايدك", "لا شكرًا", "تمام، وشكرا يا باشا", "شكرا ليكم على المساعدة",
                       "شكرا على سرعة الرد", "جزاك الله خيرًا", "ربنا يخليك", "شكرا سلام", "Thanks!", "thank you so much", "ok thx",
                       "Thank you for your help", "No, thanks.", "shokran"),
            "hello": ("أهلًا", "أهلاً وسهلاً", "أهلا بحضرتك", "مرحبا", "هاي", "هاااي", "الو؟", "إزيك", "ازيك عامل ايه", "أخبارك إيه؟", "وعليكم السلام",
                      "سلام", "Hi", "hiiii", "Hello there", "hey", "How are you?", "What's up?", "Hi, how are you doing today?"),
        }.items():
            for message in messages:
                with self.subTest(message=message):
                    self.assertEqual(greeting_kind(message), kind)

    def test_any_other_word_makes_it_a_question(self):
        for message in ("السلام عليكم، بكام الشحن؟", "صباح الخير عايز أعرف المواعيد", "شكرا بس الأوردر لسه موصلش", "شكرا يا دكتور فين طلبي",
                        "الأوردر عامل ايه؟", "تسلم امتى؟", "ايه الأخبار؟", "ازاي أطلب؟", "السلامة العامة", "رقم الموظف سلام؟",
                        "hello, how much is shipping?", "thanks but where is my order", "thanks for nothing", "hi 4512", "what's up with my order?",
                        "goodbye policy", "good morning shift hours", "help"):
            with self.subTest(message=message):
                self.assertIsNone(greeting_kind(message))

    def test_short_answers_and_empty_text_are_not_greetings(self):
        # "ok", "تمام" or "morning" may reply to something the assistant said, so they keep the normal path.
        for message in ("تمام", "ماشي", "لا", "أيوه شكرا", "يا موظف", "ok", "great", "yes please", "good", "morning", "", "  ", "؟؟", "👋", "شكرا " * 100):
            with self.subTest(message=message[:20]):
                self.assertIsNone(greeting_kind(message))

    def test_reply_is_in_the_assistants_language(self):
        self.assertEqual(greeting_reply("السلام عليكم", "ar"), "وعليكم السلام ورحمة الله وبركاته! أقدر أساعدك في إيه؟")
        self.assertEqual(greeting_reply("السلام عليكم", "en"), "Wa alaikum assalam! How can I help you?")
        self.assertIsNone(greeting_reply("hi, where is my order?", "en"))
        for replies in REPLIES.values():
            self.assertEqual(set(replies), set(PHRASES) - {"filler"})


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class GreetingTests(Base):
    def setUp(self):
        super().setUp()
        from routes import reports
        self.client.app.include_router(reports.router)

    def visitor(self, **settings):
        """A website visitor of a new Arabic assistant that hands off to staff."""
        self.assistant = self.create_assistant(settings={"handoff": True, "language": "ar", **settings})
        self.widget_path = f"{self.assistants_path}/{self.assistant['id']}/widget"
        self.config = self.configure(expected_revision=0, enabled=True, allowed_origins=[self.ORIGIN])
        return self.session()["session_token"]

    def test_fixed_reply_without_a_model_search_or_handoff(self):
        token = self.visitor()
        first = self.ask(token, "m1", "السلام عليكم").json()
        second = self.ask(token, "m2", "ازيك").json()
        self.assertEqual([(reply["status"], reply["answer"], reply["sources"], reply["rateable"]) for reply in (first, second)],
                         [("answered", REPLIES["ar"][kind], [], False) for kind in ("salam", "hello")])
        self.assertEqual(self.ask(token, "m1", "السلام عليكم").json(), first)  # a retry replays the stored reply
        self.model.ainvoke.assert_not_awaited()
        self.assertEqual((self.embeddings.calls, self.sql("SELECT count(*) FROM usage_events")), ([], "0"))
        self.assertEqual(self.sql("SELECT string_agg(role || ':' || coalesce(outcome, '-'), ' ' ORDER BY sequence) FROM messages"),
                         "user:- assistant:greeting user:- assistant:greeting")
        self.assertEqual(self.sql("SELECT handoff_state || unanswered_streak FROM conversations"), "bot0")
        # It is not an answer, so it cannot be rated even by calling the API directly.
        rated = self.client.post("/api/v1/widget/feedback", headers={"Authorization": "Bearer " + token},
                                 json={"message_id": first["message_id"], "rating": "down"})
        self.assertEqual((rated.status_code, rated.json()["error"]["code"]), (404, "message_not_found"))
        # A greeting with a question in the same message is still a question.
        answer = self.ask(token, "m3", "السلام عليكم، When does the library open?").json()
        self.assertEqual((answer["answer"], "rateable" in answer), ("Friday", False))
        self.model.ainvoke.assert_awaited_once()

    def test_thanks_between_two_unanswered_questions_does_not_restart_the_count(self):
        token = self.visitor()
        self.model.ainvoke.return_value = NOT_FOUND
        statuses = [self.ask(token, f"m{number}", message).json()["status"]
                    for number, message in enumerate(("بتوصلوا المنصورة؟", "شكرا", "طب أسوان؟"))]
        self.assertEqual(statuses[:2], ["answer_not_found", "answered"])
        self.assertIn(statuses[2], ("handed_off", "away"))

    def test_staff_and_the_companys_own_phrases_come_first(self):
        token = self.visitor(handoff_phrases=["الو"])
        self.assertIn(self.ask(token, "m1", "الو").json()["status"], ("handed_off", "away"))
        # Staff own the chat now: they get the thanks, and the assistant stays silent.
        self.assertIn(self.ask(token, "m2", "شكرا").json()["status"], ("with_staff", "away"))
        self.assertEqual(self.sql("SELECT role || text FROM messages ORDER BY sequence DESC LIMIT 1"), "userشكرا")

    def test_the_questions_report_leaves_greetings_out(self):
        token = self.visitor()
        report = lambda path="": self.client.get(f"/api/v1/organizations/{self.org}/reports/questions{path}", headers=self.headers).json()
        self.ask(token, "m1", "صباح الخير")
        before = report()
        self.assertEqual((before["questions"]["total"], before["questions"]["answered_rate"], before["feedback"]["rate"]), (0, None, None))
        self.model.ainvoke.return_value = NOT_FOUND
        self.ask(token, "m2", "بتوصلوا المنصورة؟")
        self.ask(token, "m3", "شكرا")
        after = report()
        self.assertEqual({key: after["questions"][key] for key in ("total", "recorded", "unknown", "not_found", "not_found_rate")},
                         {"total": 1, "recorded": 1, "unknown": 0, "not_found": 1, "not_found_rate": 1})
        self.assertNotIn("greeting", after["questions"])
        self.assertEqual(after["feedback"]["answers"], 1)
        self.assertEqual([item["question"] for item in report("/unanswered")["items"]], ["بتوصلوا المنصورة؟"])

    def test_chat_api_and_playground_replies_keep_their_shape(self):
        from routes import playground
        self.client.app.include_router(playground.router)
        self.client.app.dependency_overrides[playground.get_settings] = lambda: self.settings
        def play(key, message):
            return self.client.post(f"/api/v1/organizations/{self.org}/playground/chat", headers={**self.headers, "Idempotency-Key": key},
                                    json={"assistant_id": self.assistant["id"], "message": message})
        for send in (lambda key, message: self.send(key, message=message), play):
            greeting, answer = send("greeting", "Hi!"), send("question", "When does the library open?")
            self.assertEqual((greeting.status_code, answer.status_code), (200, 200), greeting.text + answer.text)
            self.assertEqual((greeting.json()["status"], greeting.json()["answer"]), ("answered", REPLIES["en"]["hello"]))
            self.assertEqual(set(greeting.json()), set(answer.json()))
            self.assertEqual(greeting.headers["x-prompt-version"], "greeting-v1")
        self.assertEqual(self.model.ainvoke.await_count, 2)  # the two questions only


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class WhatsAppGreetingTests(WhatsApp):
    def test_greeting_is_answered_and_a_question_sent_with_it_reaches_the_model(self):
        message = whatsapp_fixture.message
        self.hook(message("السلام عليكم", mid="G1"))
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual(self.sent.await_args.args[2], REPLIES["en"]["salam"])
        self.model.ainvoke.assert_not_awaited()
        self.hook(message("Hello", mid="G2"), message("When do you open?", mid="G3"))
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual((self.sent.await_args.args[2], self.model.ainvoke.await_count), ("Friday", 1))


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL")
class GreetingMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_keeps_messages_and_marks_greetings_not_recorded(self):
        self.migrate(command.check)
        self.sql("""INSERT INTO organizations(id, name, slug) VALUES ('00000000-0000-4000-8000-0000000000c1', 'R', 'r-greeting');
            INSERT INTO knowledge_bases(id, org_id, public_id, name) VALUES ('00000000-0000-4000-8000-0000000000c2',
                '00000000-0000-4000-8000-0000000000c1', 'rgreeting', 'KB');
            INSERT INTO assistants(id, org_id, kb_id, public_id, name, settings) VALUES ('00000000-0000-4000-8000-0000000000c3',
                '00000000-0000-4000-8000-0000000000c1', '00000000-0000-4000-8000-0000000000c2', 'RGreeting', 'A', '{}');
            INSERT INTO conversations(id, org_id, assistant_id, actor_kind, actor_id, integration_id, channel) VALUES
                ('00000000-0000-4000-8000-0000000000c4', '00000000-0000-4000-8000-0000000000c1',
                '00000000-0000-4000-8000-0000000000c3', 'EXTERNAL', 'c', 'i', 'api')""")
        row = ("INSERT INTO messages(org_id, conversation_id, sequence, role, text, outcome) VALUES "
               "('00000000-0000-4000-8000-0000000000c1', '00000000-0000-4000-8000-0000000000c4', {}, '{}', 'kept', '{}')")
        self.sql(row.format(1, "assistant", "greeting"))
        self.sql(row.format(2, "assistant", "answered"))
        with self.assertRaises(Exception):
            self.sql(row.format(3, "user", "greeting"))
        self.migrate(command.downgrade, "0034")
        self.assertEqual(self.sql("SELECT string_agg(text || ':' || coalesce(outcome, 'not recorded'), ' ' ORDER BY sequence) FROM messages"),
                         "kept:not recorded kept:answered")
        with self.assertRaises(Exception):
            self.sql(row.format(3, "assistant", "greeting"))
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.sql(row.format(3, "assistant", "greeting"))


def load_tests(loader, tests, pattern):
    suite = loader.loadTestsFromTestCase(GreetingRuleTests)
    if INTEGRATION:
        for case in (GreetingTests, WhatsAppGreetingTests, GreetingMigrationTests):
            suite.addTests(case(name) for name in sorted(vars(case)) if name.startswith("test_"))
    return suite
