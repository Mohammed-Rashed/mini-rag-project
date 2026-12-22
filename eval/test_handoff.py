"""EXT-03.A: durable bot/staff conversation state. Unit tests run anywhere; integration needs MR22_INTEGRATION=1
(disposable PostgreSQL). Models are doubles; no provider is called."""
import os
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from langchain_core.messages import AIMessage

from services.handoff import ALLOWED, asks_for_human, normalize, topic_reason

NOT_FOUND = AIMessage(content='{"answer":null,"source_numbers":[]}',
    response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3}, "structured_output": True})


class DetectionTests(unittest.TestCase):
    def test_explicit_requests_for_a_person_in_arabic_and_english(self):
        for message in ("عايز أكلم موظف", "عاوز اتكلم مع حد من خدمة العملاء", "ممكن أتواصل مع الدعم؟", "حوّلني لموظف",
                        "موظف", "كلمني موظف لو سمحت", "أريد التحدث مع شخص", "I want to talk to a human",
                        "Can I speak with an agent?", "transfer me to a representative", "agent", "live agent please"):
            with self.subTest(message=message):
                self.assertTrue(asks_for_human(message))

    def test_ordinary_questions_do_not_hand_off(self):
        for message in ("الطلب وصل لحد فين؟", "ما رقم خدمة العملاء؟", "هل الموظفين بيشتغلوا يوم الجمعة؟",
                        "When does the library open?", "Who is the agent for shipping in Cairo?", "human resources policy",
                        "", "x" * 5000):
            with self.subTest(message=message[:40]):
                self.assertFalse(asks_for_human(message))

    def test_normalization_and_allowed_moves(self):
        self.assertEqual(normalize("حَوِّلْنِي إلى  مُوَظَّفَة"), "حولني الي موظفه")
        self.assertNotIn("closed", ALLOWED["bot"])
        self.assertEqual(ALLOWED["closed"], {"bot"})


if os.getenv("MR22_INTEGRATION") == "1":
    import test_chat as chat_fixture
    Base = chat_fixture.ChatTests
else:
    Base = unittest.TestCase


class TopicTests(unittest.TestCase):
    """EXT-03.E: complaints, refund/return intents and custom phrases; policy questions stay with the bot."""
    BOTH = ("complaint", "refund")

    def test_complaints_and_refund_intents_hand_off(self):
        for message, reason in (("عايز أعمل شكوى", "complaint"), ("عندي شكوي على المندوب", "complaint"),
                                ("هشتكي منكم", "complaint"), ("I want to file a complaint", "complaint"),
                                ("عايز أرجّع المنتج", "refund"), ("عاوز استرجع الطلب", "refund"),
                                ("ممكن ابدل القطعة دي", "refund"), ("رجعولي فلوسي", "refund"), ("عايز فلوسي", "refund"),
                                ("محتاج استرداد المبلغ", "refund"), ("I want a refund", "refund"),
                                ("I'd like to return this", "refund"), ("refund my order please", "refund"),
                                ("give me my money back", "refund"), ("ممكن أرجع المنتج لو سمحت", "refund"),
                                ("عايز أرجع المنتج بعد ما جربته", "refund")):
            with self.subTest(message=message):
                self.assertEqual(topic_reason(message, self.BOTH), "topic:" + reason)

    def test_policy_questions_and_ordinary_requests_do_not(self):
        for message in ("سياسة الاسترجاع إيه؟", "ازاي ارجع للصفحة الرئيسية", "عايز ارجع للصفحة الرئيسية",
                        "What is your return policy?", "Can I return items after 14 days?", "عايز اعرف مواعيد الشحن",
                        "how do refunds work?", "الشكل حلو", "ممكن أرجع المنتج بعد 14 يوم؟",
                        "ممكن ارجع الطلب خلال كام يوم؟", "عايز اعرف ممكن ارجع المنتج ولا لأ"):
            with self.subTest(message=message):
                self.assertIsNone(topic_reason(message, self.BOTH))

    def test_only_enabled_topics_and_whole_custom_phrases(self):
        self.assertIsNone(topic_reason("عايز أعمل شكوى", ("refund",)))
        self.assertEqual(topic_reason("عايز أعمل شكوى", ("complaint",)), "topic:complaint")
        self.assertEqual(topic_reason("عايز اعرف حالة الضمان", (), ["حالة  الضمان"]), "topic:custom")
        self.assertEqual(topic_reason("Cancel My Subscription now", (), ["cancel my subscription"]), "topic:custom")
        self.assertIsNone(topic_reason("الضمانات", (), ["ضمان"]))  # whole words only
        self.assertIsNone(topic_reason("anything", (), []))

    def test_settings_bound_topics_and_phrases(self):
        from pydantic import ValidationError
        from services.assistant_settings import AssistantSettings
        value = AssistantSettings(handoff_topics=["refund", "refund"], handoff_phrases=[" Cancel  plan ", "cancel plan"])
        self.assertEqual((value.handoff_topics, value.handoff_phrases), (["refund"], ["Cancel plan"]))
        for bad in ({"handoff_topics": ["billing"]}, {"handoff_phrases": ["x"]}, {"handoff_phrases": ["a" * 81]},
                    {"handoff_phrases": [f"phrase {i}" for i in range(21)]}, {"handoff_phrases": ["bad\x01text"]}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                AssistantSettings(**bad)


@unittest.skipUnless(os.getenv("MR22_INTEGRATION") == "1", "requires disposable PostgreSQL")
class HandoffTests(Base):
    __unittest_skip__ = False

    def setUp(self):
        super().setUp()
        from routes import history
        self.client.app.include_router(history.router)
        self.enable_test_admission()
        self.assistant = self.create_assistant(settings={"handoff": True, "language": "ar"})
        self.key = self.issue()
        # EXT-03.D: a staff member has the dashboard open, so handoffs use the regular notice.
        self.sql(f"INSERT INTO staff_presence (org_id, user_id, seen_at) VALUES ('{self.org}', '{self.user}', "
                 "now() + interval '1 day')")

    def ask(self, message, conversation=None, **changes):
        response = self.post(message=message, conversation_id=conversation, **changes)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def move(self, conversation, state, revision, headers=None):
        return self.client.post(f"/api/v1/organizations/{self.org}/history/conversations/{conversation}/handoff",
                                headers=headers or self.headers, json={"state": state, "expected_revision": revision})

    def state(self, conversation):
        return self.sql(f"SELECT handoff_state || ':' || handoff_revision || ':' || coalesce(handoff_reason, '') "
                        f"FROM conversations WHERE id = '{conversation}'")

    def roles(self, conversation):
        return self.sql(f"SELECT string_agg(role, ',' ORDER BY sequence) FROM messages WHERE conversation_id = '{conversation}'")

    def test_customer_request_hands_off_without_a_model_call_and_staff_ownership_silences_the_bot(self):
        first = self.ask("When does the library open?")
        conversation = first["conversation_id"]
        handed = self.ask("عايز أكلم موظف", conversation)
        self.assertEqual(handed["status"], "handed_off")
        self.assertIn("موظف", handed["answer"])
        self.assertEqual(handed["sources"], [])
        self.assertEqual(self.model.ainvoke.await_count, 1)
        self.assertEqual(self.state(conversation), "waiting_for_staff:2:customer_request")
        held = self.ask("الطلب رقم 55 اتأخر", conversation)
        self.assertEqual((held["status"], self.model.ainvoke.await_count), ("with_staff", 1))
        # The customer's message is kept for staff; the bot added nothing to it.
        self.assertEqual(self.roles(conversation), "user,assistant,user,assistant,user")
        self.assertEqual(self.sql(f"SELECT text FROM messages WHERE id = '{held['message_id']}'"), "الطلب رقم 55 اتأخر")
        self.assertEqual(self.sql("SELECT string_agg(from_state || '>' || to_state || ':' || reason, ',' ORDER BY revision) "
                                  "FROM conversation_handoff_events"), "bot>waiting_for_staff:customer_request")

    def test_two_unanswered_turns_in_a_row_hand_off_and_an_answer_resets_the_count(self):
        self.model.ainvoke.return_value = NOT_FOUND
        conversation = self.ask("q1")["conversation_id"]
        self.model.ainvoke.return_value = AIMessage(content='{"answer":"Friday","source_numbers":[1]}',
            response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3}, "structured_output": True})
        self.assertEqual(self.ask("q2", conversation)["status"], "answered")
        self.model.ainvoke.return_value = NOT_FOUND
        self.assertEqual(self.ask("q3", conversation)["status"], "answer_not_found")
        handed = self.ask("q4", conversation)
        self.assertEqual(handed["status"], "handed_off")
        self.assertEqual(self.model.ainvoke.await_count, 4)  # the model ran; only its fallback was replaced
        self.assertEqual(self.state(conversation), "waiting_for_staff:2:unanswered")

    def test_complaint_refund_and_custom_phrases_hand_off_before_the_model(self):
        topical = self.create_assistant(settings={"handoff": True, "language": "ar", "handoff_topics": ["complaint", "refund"],
                                                  "handoff_phrases": ["إلغاء الاشتراك"]})
        key = self.issue(assistant_ids=[topical["id"]])
        def say(message, user):
            response = self.post(key=key, assistant_id=topical["id"], message=message, external_user_id=user)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()
        calls = self.model.ainvoke.await_count
        for message, user, reason in (("عايز أعمل شكوى على المندوب", "c1", "topic:complaint"),
                                      ("رجعولي فلوسي لو سمحت", "c2", "topic:refund"),
                                      ("عايز إلغاء الاشتراك", "c3", "topic:custom")):
            with self.subTest(message=message):
                reply = say(message, user)
                self.assertEqual(reply["status"], "handed_off")
                self.assertEqual(self.state(reply["conversation_id"]), f"waiting_for_staff:2:{reason}")
        self.assertEqual(self.model.ainvoke.await_count, calls)  # no model call for any of them
        # A question about the policy is answered by the assistant.
        self.assertEqual(say("سياسة الاسترجاع إيه؟", "c4")["status"], "answered")
        # Topics need handoff itself to be on.
        quiet = self.create_assistant(settings={"handoff": False, "handoff_topics": ["complaint"]})
        quiet_key = self.issue(assistant_ids=[quiet["id"]])
        reply = self.post(key=quiet_key, assistant_id=quiet["id"], message="عايز أعمل شكوى").json()
        self.assertEqual(reply["status"], "answered")

    def test_disabled_assistant_and_other_customers_are_unaffected(self):
        plain = self.create_assistant()
        key = self.issue(assistant_ids=[plain["id"]])
        reply = self.post(key=key, assistant_id=plain["id"], message="عايز أكلم موظف").json()
        self.assertEqual(reply["status"], "answered")
        conversation = self.ask("I want to talk to a human")["conversation_id"]
        other = self.ask("When does the library open?", external_user_id="customer-b")
        self.assertEqual(other["status"], "answered")
        self.assertNotEqual(other["conversation_id"], conversation)

    def test_admin_resumes_takes_over_and_closes_with_revisions(self):
        conversation = self.ask("I want to talk to a human")["conversation_id"]
        self.assertEqual(self.move(conversation, "bot", 1).status_code, 409)  # stale revision
        self.assertEqual(self.move(conversation, "closed", 2).status_code, 200)
        self.assertEqual(self.move(conversation, "staff", 3).status_code, 409)  # closed may only reopen to bot
        # A customer writing after close gets the bot again.
        self.assertEqual(self.ask("When does the library open?", conversation)["status"], "answered")
        self.assertEqual(self.state(conversation), "bot:4:customer_returned")
        taken = self.move(conversation, "staff", 4)
        self.assertEqual(taken.json()["handoff"]["state"], "staff", taken.text)
        self.assertEqual(self.ask("hello?", conversation)["status"], "with_staff")
        self.assertEqual(self.move(conversation, "bot", 5).json()["handoff"]["revision"], 6)
        self.assertEqual(self.ask("When does the library open?", conversation)["status"], "answered")
        self.assertEqual(self.sql("SELECT count(*) FROM conversation_handoff_events WHERE actor_user_id IS NOT NULL"), "3")
        listed = self.client.get(f"/api/v1/organizations/{self.org}/history/conversations?handoff=bot", headers=self.headers)
        self.assertEqual([item["handoff"]["revision"] for item in listed.json()["items"]], [6])

    def test_only_owners_and_admins_change_state_and_never_for_the_playground(self):
        conversation = self.ask("I want to talk to a human")["conversation_id"]
        editor, token, _, _ = self.account("editor")
        self.client.put(f"/api/v1/organizations/{self.org}/members/{editor}", headers=self.headers, json={"role": "EDITOR"})
        self.assertEqual(self.move(conversation, "staff", 2, {"Authorization": "Bearer " + token}).status_code, 403)
        self.assertEqual(self.move(uuid4(), "staff", 1).status_code, 404)
        playground = self.sql(f"INSERT INTO conversations(org_id, assistant_id, actor_kind, actor_id, integration_id, channel) "
            f"VALUES ('{self.org}', '{self.assistant['id']}', 'USER', '{self.user}', 'dashboard', 'dashboard') RETURNING id")
        self.assertEqual(self.move(playground, "staff", 1).status_code, 409)
        self.assertEqual(self.state(conversation), "waiting_for_staff:2:customer_request")

    def test_takeover_during_generation_drops_the_late_reply_but_keeps_the_message(self):
        conversation = self.ask("When does the library open?")["conversation_id"]
        async def slow(*args, **kwargs):
            self.sql(f"UPDATE conversations SET handoff_state = 'staff', handoff_revision = 2 WHERE id = '{conversation}'")
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}',
                response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3}, "structured_output": True})
        self.model.ainvoke = AsyncMock(side_effect=slow)
        late = self.ask("And on Saturday?", conversation)
        self.assertEqual(late["status"], "with_staff")
        self.assertEqual(self.roles(conversation), "user,assistant,user")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(DetectionTests))
    suite.addTests(loader.loadTestsFromTestCase(TopicTests))
    if os.getenv("MR22_INTEGRATION") == "1":
        suite.addTests(HandoffTests(name) for name in sorted(vars(HandoffTests)) if name.startswith("test_"))
    return suite
