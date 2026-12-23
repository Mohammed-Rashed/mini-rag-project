"""EXT-09.D: the bubble continues its conversation after a page change. The schema tests run anywhere; the rest needs
MR22/MR23/MR29/EXT01_INTEGRATION=1 (disposable PostgreSQL + Redis). Models are doubles; no provider is called."""
import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

from alembic import command
from langchain_core.messages import AIMessage
from postgres_fixture import PostgresFixture
from pydantic import SecretStr, ValidationError

from helpers.widget_config import WidgetOptions
from routes import widget
from services.widget_service import RESUME_KEY, TOKEN, guest_sources, new_resume_key, new_token

INTEGRATION = os.getenv("MR29_INTEGRATION") == "1" and os.getenv("EXT01_INTEGRATION") == "1"
if INTEGRATION:
    import test_staff_inbox as inbox_fixture
    import test_widget_identity as identity_fixture
    from test_handoff import NOT_FOUND
    from test_private_tools import ORDERS_UPSTREAM, decision, final
    Base, Identity = inbox_fixture.StaffInboxTests, identity_fixture.WidgetIdentityTests
else:
    Base = Identity = unittest.TestCase


class ResumeSchemaTests(unittest.TestCase):
    def test_key_is_its_own_credential_and_lasts_one_day(self):
        key = new_resume_key()
        self.assertTrue(RESUME_KEY.fullmatch(key))
        self.assertNotEqual(key, new_resume_key())
        self.assertIsNone(TOKEN.fullmatch(key))
        self.assertIsNone(RESUME_KEY.fullmatch(new_token()))
        self.assertEqual(WidgetOptions().WIDGET_SESSION_MAX_AGE_SECONDS, 86400)

    def test_the_page_cannot_choose_a_conversation(self):
        page = {"widget_id": "w_shop01", "parent_origin": "https://a.com"}
        self.assertIsNone(widget.ResumeRequest(**page).assertion)
        self.assertNotIn("signed.by.shop", repr(widget.ResumeRequest(**page, assertion="signed.by.shop")))
        for extra in ({"conversation_id": "x"}, {"resume_key": new_resume_key()}, {"visitor_id": "v"}, {"assertion": ""}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                widget.ResumeRequest(**page, **extra)

    def test_sources_follow_the_widget_setting(self):
        pairs = [("hours.pdf", 2), ("hours.pdf", 2), ("hours.pdf", None), (None, 1)]
        self.assertEqual(guest_sources(pairs, "none"), [])
        self.assertEqual(guest_sources(pairs, "title"), [{"document_name": "hours.pdf"}])
        self.assertEqual(guest_sources(pairs, "page"), [{"document_name": "hours.pdf", "page": 2}, {"document_name": "hours.pdf", "page": None}])


def bearer(value):
    return {"Authorization": "Bearer " + value}


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class ResumeTests(Base):
    def resume(self, key, origin=None, widget_id=None, **body):
        return self.client.post("/api/v1/widget/session/resume", headers=bearer(key), json={
            "widget_id": widget_id or self.config["public_id"], "parent_origin": origin or self.ORIGIN, **body})

    def resumed(self, key):
        response = self.resume(key)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def refused(self, response, status=401, code="invalid_session"):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code), response.text)

    def handoff_visitor(self):
        """A visitor of a new assistant that hands off to staff."""
        self.assistant = self.create_assistant(settings={"handoff": True})
        self.widget_path = f"{self.assistants_path}/{self.assistant['id']}/widget"
        self.config = self.configure(expected_revision=0, enabled=True, allowed_origins=[self.ORIGIN], citations="page")
        return self.session()

    def test_the_next_page_shows_the_same_chat_and_continues_it(self):
        opened = self.session()
        key, first = opened["resume_key"], self.ask(opened["session_token"]).json()
        rated = self.client.post("/api/v1/widget/feedback", headers=bearer(opened["session_token"]),
                                 json={"message_id": first["message_id"], "rating": "up"})
        self.assertEqual(rated.status_code, 200, rated.text)
        page = self.resume(key)
        self.assertEqual((page.status_code, page.headers["cache-control"]), (200, "no-store"), page.text)
        value = page.json()
        self.assertEqual({k: value[k] for k in ("conversation_id", "expires_in", "handoff", "verified_for", "config")},
                         {"conversation_id": opened["conversation_id"], "expires_in": 900, "handoff": "bot", "verified_for": None,
                          "config": opened["config"]})
        question, answer = value["messages"]
        self.assertEqual({k: question[k] for k in ("sequence", "role", "text")},
                         {"sequence": 1, "role": "user", "text": "When does the library open?"})
        self.assertEqual(answer, {"id": first["message_id"], "sequence": 2, "role": "assistant", "text": "Friday", "status": "answered",
                                  "sources": [{"document_name": "hours.pdf"}], "rateable": True, "rating": "up"})
        self.assertNotIn("chunk", page.text)
        # The earlier page's token stops; the new page keeps chatting in the same conversation.
        self.assertEqual(self.ask(opened["session_token"], "m2").status_code, 401)
        again = self.ask(value["session_token"], "m2")
        self.assertEqual((again.status_code, again.json()["conversation_id"]), (200, opened["conversation_id"]), again.text)
        # A lost response or a quick second page change: the key still works, and it is stored only as a digest.
        self.assertEqual([m["sequence"] for m in self.resumed(key)["messages"]], [1, 2, 3, 4])
        self.assertNotIn(key, self.sql("SELECT resume_digest || token_digest FROM widget_sessions"))
        self.config = self.configure(expected_revision=self.config["revision"], citations="none")
        self.assertEqual(self.resumed(key)["messages"][1]["sources"], [])  # today's setting also hides older sources
        self.assertEqual(self.sql("SELECT count(*) FROM widget_sessions"), "1")

    def test_a_key_opens_only_its_own_chat_on_its_own_website(self):
        first, second = self.session(), self.session()
        self.ask(first["session_token"])
        self.config = self.configure(expected_revision=self.config["revision"], allowed_origins=[self.ORIGIN, "https://b.example.com"])
        self.assertEqual(self.resumed(second["resume_key"])["messages"], [])
        for name, response in (
                ("another allowed website", self.resume(first["resume_key"], origin="https://b.example.com")),
                ("website that is not allowed", self.resume(first["resume_key"], origin="https://evil.example.com")),
                ("invalid website", self.resume(first["resume_key"], origin="null")),
                ("another widget", self.resume(first["resume_key"], widget_id="w_" + "x" * 22)),
                ("unknown key", self.resume(new_resume_key())),
                ("session token instead of the key", self.resume(first["session_token"])),
                ("key instead of a session token", self.ask(first["resume_key"])),
                ("no key", self.client.post("/api/v1/widget/session/resume", json={"widget_id": self.config["public_id"],
                                                                                   "parent_origin": self.ORIGIN}))):
            with self.subTest(name):
                self.refused(response)
        self.assertEqual(self.ask(first["session_token"], "m2").status_code, 200)  # refused attempts changed nothing

    def test_every_way_of_ending_a_chat_also_ends_its_key(self):
        def key():
            return self.session()["resume_key"]
        ended = self.session()
        self.assertEqual(self.client.post("/api/v1/widget/session/end", headers=bearer(ended["resume_key"])).json(), {"ended": True})
        self.refused(self.resume(ended["resume_key"]))
        self.refused(self.ask(ended["session_token"]))  # "new conversation" ends the open page too
        self.refused(self.client.post("/api/v1/widget/session/end", headers=bearer(ended["session_token"])))
        revoked = key()
        self.client.post(self.widget_path + "/sessions/revoke", headers=self.headers)
        self.refused(self.resume(revoked))
        for change in ({"enabled": False}, {"allowed_origins": ["https://other.example.com"]}):
            with self.subTest(change=change):
                value = key()
                self.config = self.configure(expected_revision=self.config["revision"], **change)
                self.refused(self.resume(value))
                self.config = self.configure(expected_revision=self.config["revision"], enabled=True, allowed_origins=[self.ORIGIN])
        # A sleeping phone: the 15-minute token is gone, the chat is not. After the last deadline it is.
        value = key()
        self.sql("UPDATE widget_sessions SET expires_at = now() - interval '1 hour'")
        self.assertEqual(self.resume(value).status_code, 200)
        self.sql("UPDATE widget_sessions SET expires_at = now() - interval '1 hour', renew_until = now() - interval '1 second'")
        self.refused(self.resume(value), code="session_expired")
        self.factory.create.assert_not_called()

    def test_an_answer_written_during_a_page_change_is_kept_and_charged_once(self):
        opened = self.session()
        seen = {}
        async def next_page(*args, **kwargs):
            seen["page"] = await asyncio.to_thread(self.resume, opened["resume_key"])
            seen["waiting"] = await asyncio.to_thread(self.ask, seen["page"].json()["session_token"])
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect = next_page
        first = self.ask(opened["session_token"])
        self.assertEqual((first.status_code, first.json().get("answer")), (200, "Friday"), first.text)
        self.assertEqual(seen["page"].json()["messages"], [])  # the next page opened before the answer was ready
        self.refused(seen["waiting"], 409, "request_pending")
        # The next page asks again with the same message id and gets the stored answer: no second model call.
        same = self.ask(seen["page"].json()["session_token"])
        self.assertEqual((same.status_code, same.json()), (200, first.json()))
        self.assertEqual((self.model.ainvoke.await_count, self.sql("SELECT count(*) FROM messages")), (1, "2"))
        self.assertEqual([m["id"] for m in self.resumed(opened["resume_key"])["messages"]][1], first.json()["message_id"])

    def test_a_renewal_during_an_answer_keeps_it_but_ending_the_chat_does_not(self):
        opened = self.session()
        async def renew(*args, **kwargs):
            await asyncio.to_thread(self.client.post, "/api/v1/widget/session/refresh", headers=bearer(opened["session_token"]))
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect = renew
        self.assertEqual(self.ask(opened["session_token"]).status_code, 200)
        ended = self.session()
        async def end(*args, **kwargs):
            await asyncio.to_thread(self.client.post, "/api/v1/widget/session/end", headers=bearer(ended["resume_key"]))
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect = end
        dropped = self.ask(ended["session_token"])
        self.refused(dropped)
        self.assertNotIn("Friday", dropped.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "2")

    def test_a_staff_reply_reaches_the_visitor_on_the_next_page(self):
        opened = self.handoff_visitor()
        token, key = opened["session_token"], opened["resume_key"]
        self.assertEqual(self.ask(token, "m1").json()["sources"], [{"document_name": "hours.pdf", "page": 1}])
        notice = self.ask(token, "m2", "I want to talk to a human").json()
        self.assertIn(notice["status"], ("handed_off", "away"))
        page = self.resumed(key)
        self.assertEqual(page["handoff"], "waiting_for_staff")
        self.assertEqual([(m["role"], m.get("status"), m.get("rateable")) for m in page["messages"]],
                         [("user", None, None), ("assistant", "answered", True), ("user", None, None), ("assistant", "handed_off", False)])
        self.assertEqual(page["messages"][1]["sources"], [{"document_name": "hours.pdf", "page": 1}])
        self.assertIn(self.ask(page["session_token"], "m3", "order 55 please").json()["status"], ("with_staff", "away"))
        conversation = opened["conversation_id"]
        revision = int(self.sql(f"SELECT handoff_revision FROM conversations WHERE id = '{conversation}'"))
        claimed = self.act(conversation, "claim", expected_revision=revision)
        self.assertEqual(claimed.status_code, 200, claimed.text)
        sent = self.act(conversation, "reply", expected_revision=revision + 1, text="أهلاً، طلبك في الطريق")
        self.assertEqual(sent.status_code, 200, sent.text)
        page = self.resume(key)
        value = page.json()
        self.assertEqual((value["handoff"], [m["role"] for m in value["messages"]][-2:]), ("staff", ["user", "staff"]))
        self.assertEqual(value["messages"][-1], {"id": sent.json()["message_id"], "sequence": 6, "role": "staff", "text": "أهلاً، طلبك في الطريق"})
        self.assertNotIn("agent", page.text)  # nothing says who on the team answered
        self.assertEqual(self.poll(value["session_token"], after=6), {"handoff": "staff", "messages": []})

    def test_greetings_and_unanswered_questions_look_as_before(self):
        opened = self.handoff_visitor()
        self.ask(opened["session_token"], "m1", "Hello")
        self.model.ainvoke.return_value = NOT_FOUND
        self.assertEqual(self.ask(opened["session_token"], "m2", "Do you ship to Mars?").json()["status"], "answer_not_found")
        answers = [m for m in self.resumed(opened["resume_key"])["messages"] if m["role"] == "assistant"]
        self.assertEqual([(m["status"], m["rateable"], m["sources"]) for m in answers],
                         [("answered", False, []), ("answer_not_found", True, [])])
        with patch("services.widget_resume.HISTORY_LIMIT", 3):  # long chats return their newest messages only
            self.assertEqual([m["sequence"] for m in self.resumed(opened["resume_key"])["messages"]], [2, 3, 4])

    def test_page_changes_have_their_own_limit_and_fail_closed(self):
        opened = self.session()
        self.settings.WIDGET_RESUME_RATE_PER_IP = 2
        self.resumed(opened["resume_key"])
        self.resumed(opened["resume_key"])
        limited = self.resume(opened["resume_key"])
        self.refused(limited, 429, "rate_limited")
        self.assertEqual(limited.headers["Retry-After"], "60")
        self.assertEqual(self.open().status_code, 201)  # other visitors behind the same address can still start a chat
        self.settings.WIDGET_RESUME_RATE_PER_IP = 100
        self.settings.WIDGET_EMBED_ORIGINS = ["https://embed.example.com"]
        self.refused(self.resume(opened["resume_key"]), 403, "embed_origin_not_allowed")
        self.settings.WIDGET_EMBED_ORIGINS = []
        self.settings.USAGE_ENFORCEMENT_ENABLED = False
        self.refused(self.resume(opened["resume_key"]), 503, "unavailable")

    def test_a_checked_visitor_is_not_checked_again_on_every_page(self):
        self.settings.WIDGET_BOT_CHECK_SITE_KEY = "0x4AAAAAAA"
        self.settings.WIDGET_BOT_CHECK_SECRET = SecretStr("synthetic-secret")
        self.config = self.configure(expected_revision=self.config["revision"], bot_check=True)
        body = {"widget_id": self.config["public_id"], "parent_origin": self.ORIGIN, "bot_token": "proof-1"}
        with patch("services.bot_check.verify_bot_token", AsyncMock(return_value=True)) as verify:
            first = self.client.post("/api/v1/widget/session", json=body).json()
            retried = self.client.post("/api/v1/widget/session", json=body).json()  # its first response was lost
            self.assertEqual(retried["conversation_id"], first["conversation_id"])
            self.refused(self.resume(first["resume_key"]))
            self.assertEqual(self.resumed(retried["resume_key"])["conversation_id"], first["conversation_id"])
            verify.assert_awaited_once()


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class ResumeIdentityTests(Identity):
    def resume(self, key, assertion=None):
        return self.client.post("/api/v1/widget/session/resume", headers=bearer(key), json={"widget_id": self.widget["public_id"],
            "parent_origin": self.ORIGIN, **({"assertion": assertion} if assertion else {})})

    def outcome(self, response):
        return response.status_code, response.json()["error"]["code"]

    def test_a_signed_in_chat_reopens_only_for_the_same_signed_in_customer(self):
        opened = self.guest()
        key = opened["resume_key"]
        self.assertEqual(self.resume(key).status_code, 200)  # nobody signed in yet
        token = self.resume(key).json()["session_token"]
        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        self.assertEqual(self.chat(token).json()["answer"], "Your order A-100 has shipped.")
        anonymous = self.resume(key)
        self.assertEqual(self.outcome(anonymous), (403, "customer_verification_required"))
        self.assertNotIn("A-100", anonymous.text)
        self.assertEqual(self.outcome(self.resume(key, self.assertion(subject="cust-2002"))), (409, "customer_changed"))
        self.assertEqual(self.outcome(self.resume(key, self.assertion(widget_id="w_someone-elses-widget"))), (401, "verification_failed"))
        # The proof has ended (its 30 minutes are over): still not open to whoever uses the browser next.
        self.sql("UPDATE customer_verifications SET expires_at = created_at + interval '1 second'")
        self.assertEqual(self.outcome(self.resume(key)), (403, "customer_verification_required"))
        assertion = self.assertion()
        page = self.resume(key, assertion)
        self.assertEqual(page.status_code, 200, page.text)
        value = page.json()
        self.assertGreater(value["verified_for"], 60)
        self.assertEqual([m["text"] for m in value["messages"]], ["Where is my order A-100?", "Your order A-100 has shipped."])
        self.assertNotIn("cust-1001", page.text)
        self.assertNotIn("tool_results", page.text)
        self.assertEqual(self.resume(key, assertion).status_code, 200)  # a lost response may be retried with the same assertion
        # The same sign-in also covers private questions on this page, without another exchange.
        self.model.ainvoke_tools.reset_mock()
        self.model.ainvoke_tools.side_effect = [decision(), final()]
        self.reader.side_effect = None
        self.reader.return_value = dict(ORDERS_UPSTREAM)
        reply = self.chat(self.resume(key, self.assertion()).json()["session_token"], "m2")
        self.assertEqual((reply.status_code, reply.json().get("answer")), (200, "Your order A-100 has shipped."), reply.text)
        self.assertEqual(self.sql("SELECT string_agg(DISTINCT subject, ',') FROM customer_verifications"), "cust-1001")

    def test_a_private_answer_written_during_a_page_change_is_kept(self):
        opened = self.guest()
        token, key = opened["session_token"], opened["resume_key"]
        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        seen = {}
        async def next_page(*args, **kwargs):  # while the shop's system is being asked, the next page proves the login again
            seen["page"] = await asyncio.to_thread(self.resume, key, self.assertion())
            seen["waiting"] = await asyncio.to_thread(self.chat, seen["page"].json()["session_token"])
            return dict(ORDERS_UPSTREAM)
        self.reader.side_effect = next_page
        first = self.chat(token)
        self.assertEqual((first.status_code, first.json().get("answer")), (200, "Your order A-100 has shipped."), first.text)
        self.assertEqual(self.outcome(seen["waiting"]), (409, "request_pending"))
        same = self.chat(seen["page"].json()["session_token"])
        self.assertEqual((same.status_code, same.json()), (200, first.json()))
        self.assertEqual((self.reader.call_count, self.sql("SELECT count(*) FROM customer_verifications")), (1, "2"))

    def test_signing_out_ends_the_key_and_another_customer_gets_a_new_chat(self):
        opened = self.guest()
        token, key = opened["session_token"], opened["resume_key"]
        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        other = self.assertion(subject="cust-2002")
        self.assertEqual(self.outcome(self.identify(token, other)), (409, "customer_changed"))
        self.assertEqual(self.sql("SELECT count(*) FROM customer_verifications"), "1")
        self.assertEqual(self.identify(self.guest()["session_token"], other).status_code, 201)  # unused, so valid in the new chat
        signed_out = self.client.post("/api/v1/widget/verification/revoke", headers=bearer(token))
        self.assertEqual(signed_out.json(), {"verified": False})
        for assertion in (None, self.assertion()):
            self.assertEqual(self.outcome(self.resume(key, assertion)), (401, "invalid_session"))
        self.assertEqual(self.chat(token, "still-open").status_code, 200)  # the page the customer is looking at keeps working


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL")
class ResumeMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_keeps_sessions_and_only_forgets_the_keys(self):
        self.migrate(command.check)
        self.sql("""INSERT INTO organizations(id, name, slug) VALUES ('00000000-0000-4000-8000-0000000000d1', 'R', 'r-resume');
            INSERT INTO users(id, email, password_hash) VALUES ('00000000-0000-4000-8000-0000000000d2', 'r@example.test', 'x');
            INSERT INTO knowledge_bases(id, org_id, public_id, name) VALUES ('00000000-0000-4000-8000-0000000000d3',
                '00000000-0000-4000-8000-0000000000d1', 'rresume', 'KB');
            INSERT INTO assistants(id, org_id, kb_id, public_id, name, settings) VALUES ('00000000-0000-4000-8000-0000000000d4',
                '00000000-0000-4000-8000-0000000000d1', '00000000-0000-4000-8000-0000000000d3', 'RResume', 'A', '{}');
            INSERT INTO widget_configs(id, org_id, assistant_id, issuer_id, public_id, theme) VALUES ('00000000-0000-4000-8000-0000000000d5',
                '00000000-0000-4000-8000-0000000000d1', '00000000-0000-4000-8000-0000000000d4', '00000000-0000-4000-8000-0000000000d2', 'w_resume', '{}');
            INSERT INTO conversations(id, org_id, assistant_id, actor_kind, actor_id, integration_id, channel) VALUES
                ('00000000-0000-4000-8000-0000000000d6', '00000000-0000-4000-8000-0000000000d1',
                '00000000-0000-4000-8000-0000000000d4', 'VISITOR', 'v', 'i', 'widget')""")
        row = ("INSERT INTO widget_sessions(org_id, widget_id, conversation_id, visitor_id, parent_origin, token_digest, resume_digest, "
               "expires_at, renew_until) VALUES ('00000000-0000-4000-8000-0000000000d1', '00000000-0000-4000-8000-0000000000d5', "
               "'00000000-0000-4000-8000-0000000000d6', 'v', 'https://a.com', '{}', {}, now(), now())")
        self.sql(row.format("t1", "'k1'"))
        self.sql(row.format("t2", "NULL"))
        self.sql(row.format("t3", "NULL"))
        with self.assertRaises(Exception):
            self.sql(row.format("t4", "'k1'"))  # one key, one session
        self.migrate(command.downgrade, "0035")
        self.assertEqual(self.sql("SELECT count(*) FROM widget_sessions"), "3")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.assertEqual(self.sql("SELECT count(*) || '/' || count(resume_digest) FROM widget_sessions"), "3/0")


def load_tests(loader, tests, pattern):
    suite = loader.loadTestsFromTestCase(ResumeSchemaTests)
    if INTEGRATION:
        for case in (ResumeTests, ResumeIdentityTests, ResumeMigrationTests):
            suite.addTests(case(name) for name in sorted(vars(case)) if name.startswith("test_"))
    return suite


if __name__ == "__main__":
    unittest.main()
