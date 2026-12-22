"""EXT-07.A visitor feedback. The schema tests run anywhere; the rest needs MR22/MR23/MR29_INTEGRATION=1
(disposable PostgreSQL + Redis). Models are doubles; no provider is called."""
import os
import unittest
from uuid import uuid4

from pydantic import ValidationError
from services.message_feedback import FeedbackBody

if os.getenv("MR29_INTEGRATION") == "1":
    import test_staff_inbox as inbox_fixture
    Base = inbox_fixture.StaffInboxTests
else:
    Base = unittest.TestCase


class FeedbackSchemaTests(unittest.TestCase):
    def test_details_belong_to_a_down_rating_and_are_bounded(self):
        value = FeedbackBody(message_id=uuid4(), rating="down", reason="wrong", comment="  السعر غلط  ")
        self.assertEqual(value.comment, "السعر غلط")
        self.assertIsNone(FeedbackBody(message_id=uuid4(), rating="down", comment="   ").comment)
        FeedbackBody(message_id=uuid4(), rating="down", comment="x" * 300)
        for bad in ({"rating": "up", "reason": "wrong"}, {"rating": "up", "comment": "x"}, {"rating": "meh"},
                    {"rating": "down", "reason": "rude"}, {"rating": "down", "comment": "x" * 301},
                    {"rating": "down", "comment": "a\x00b"}, {"rating": "up", "conversation_id": str(uuid4())}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                FeedbackBody(message_id=uuid4(), **bad)


@unittest.skipUnless(os.getenv("MR29_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class MessageFeedbackTests(Base):
    def rate(self, token, message_id, rating="up", **details):
        return self.client.post("/api/v1/widget/feedback", headers={"Authorization": "Bearer " + token},
                                json={"message_id": message_id, "rating": rating, **details})

    def stored(self):
        return self.sql("SELECT string_agg(concat_ws('|', rating, reason, comment, channel), ';') FROM message_feedback")

    def test_one_changeable_rating_per_answer_shown_to_staff_only(self):
        token, conversation = self.waiting_widget_conversation()
        answer = self.sql("SELECT id FROM messages WHERE role = 'assistant'")
        calls = self.model.ainvoke.await_count
        usage = self.sql("SELECT count(*) FROM usage_events")
        self.assertEqual(self.rate(token, answer).json(), {"message_id": answer, "rating": "up"})
        self.assertEqual(self.rate(token, answer).status_code, 200)  # a repeated request is the same rating
        self.assertEqual(self.stored(), "up|widget")
        self.assertEqual(self.rate(token, answer, "down", reason="wrong", comment="المواعيد غلط").status_code, 200)
        self.assertEqual(self.stored(), "down|wrong|المواعيد غلط|widget")
        self.assertEqual((self.model.ainvoke.await_count, self.sql("SELECT count(*) FROM usage_events")), (calls, usage))
        expected = [None, {"rating": "down", "reason": "wrong", "comment": "المواعيد غلط"}]
        for path, headers in ((f"{self.inbox}/conversations/{conversation}", self.agent_headers),
                              (f"/api/v1/organizations/{self.org}/history/conversations/{conversation}", self.headers)):
            detail = self.client.get(path, headers=headers)
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual([m["feedback"] for m in detail.json()["messages"]], expected)
        self.assertEqual(self.rate(token, answer).status_code, 200)  # back to up clears the details
        self.assertEqual(self.stored(), "up|widget")

    def test_only_answers_of_the_visitors_own_conversation(self):
        token, conversation = self.waiting_widget_conversation()
        answer, question = (self.sql(f"SELECT id FROM messages WHERE role = '{role}'") for role in ("assistant", "user"))
        sent = self.act(conversation, "reply", expected_revision=2, text="أهلاً")
        self.assertEqual(sent.status_code, 200, sent.text)
        stranger = self.session()["session_token"]
        for name, who, message in (("another visitor", stranger, answer), ("own question", token, question),
                                   ("staff reply", token, sent.json()["message_id"]), ("unknown", token, str(uuid4()))):
            with self.subTest(name):
                denied = self.rate(who, message)
                self.assertEqual((denied.status_code, denied.json()["error"]["code"]), (404, "message_not_found"))
        self.assertEqual(self.rate("mr_ws_" + "x" * 43, answer).status_code, 401)
        secret = self.rate(token, answer, "down", comment="Secret order 55 " * 30)
        self.assertEqual(secret.status_code, 422)
        self.assertNotIn("Secret", secret.text)
        self.sql("UPDATE widget_sessions SET expires_at = now() - interval '1 minute'")
        self.assertEqual(self.rate(token, answer).status_code, 401)
        self.sql("UPDATE widget_sessions SET expires_at = now() + interval '5 minutes', revoked_at = now()")
        self.assertEqual(self.rate(token, answer).status_code, 401)
        self.assertEqual(self.sql("SELECT count(*) FROM message_feedback"), "0")

    def test_handoff_notices_are_not_rated_and_requests_are_limited(self):
        self.assistant = self.create_assistant(settings={"handoff": True})
        self.widget_path = f"{self.assistants_path}/{self.assistant['id']}/widget"
        self.config = self.configure(expected_revision=0, enabled=True, allowed_origins=[self.ORIGIN])
        token = self.session()["session_token"]
        answer = self.ask(token).json()
        self.assertEqual(answer["status"], "answered")
        notice = self.ask(token, "m2", "I want to talk to a human").json()
        self.assertIn(notice["status"], ("handed_off", "away"))
        self.assertEqual(self.rate(token, notice["message_id"]).status_code, 404)
        self.settings.WIDGET_FEEDBACK_RATE_PER_SESSION = 2
        self.assertEqual(self.rate(token, answer["message_id"]).status_code, 200)
        limited = self.rate(token, answer["message_id"], "down")
        self.assertEqual((limited.status_code, limited.json()["error"]["code"]), (429, "rate_limited"))
        self.assertEqual(self.stored(), "up|widget")


def load_tests(loader, tests, pattern):
    suite = loader.loadTestsFromTestCase(FeedbackSchemaTests)
    if os.getenv("MR29_INTEGRATION") == "1":
        suite.addTests(MessageFeedbackTests(name) for name in sorted(vars(MessageFeedbackTests)) if name.startswith("test_"))
    return suite
