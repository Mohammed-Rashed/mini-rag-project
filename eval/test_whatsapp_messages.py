"""EXT-04.B inbound/outbound WhatsApp processing. Unit tests run anywhere; integration needs MR22/MR23/EXT04_INTEGRATION=1
(disposable PostgreSQL + control Redis). Evolution is a mock (MockTransport or AsyncMock); models are doubles."""
import base64
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from helpers.whatsapp_config import WhatsAppOptions
from services.evolution_client import EvolutionClient, SendNotDelivered, SendUnknown, webhook_config
from services.whatsapp_inbound import parse_message

NAME = "sanad_" + "a" * 32
JID = "201000000001@s.whatsapp.net"
SETTINGS = SimpleNamespace(WHATSAPP_MAX_MESSAGE_AGE_SECONDS=300)


def message(text="Where is my order?", *, jid=JID, mid=None, from_me=False, ts=None, raw=None):
    return {"key": {"remoteJid": jid, "fromMe": from_me, "id": mid or uuid4().hex.upper()},
            "messageTimestamp": int(time.time()) if ts is None else ts,
            "message": raw if raw is not None else {"conversation": text}}


class ParseTests(unittest.TestCase):
    def test_only_fresh_direct_text_or_media_is_answered(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(parse_message(message("  hi  ", mid="M1"), now, SETTINGS)[1:], ("M1", False, "text", "hi"))
        extended = message(raw={"extendedTextMessage": {"text": "long"}})
        self.assertEqual(parse_message(extended, now, SETTINGS)[3:], ("text", "long"))
        self.assertEqual(parse_message(message(raw={"audioMessage": {}}), now, SETTINGS)[3:], ("media", None))
        self.assertEqual(parse_message(message(jid="123@lid"), now, SETTINGS)[3], "text")
        for ignored in (message(jid="120363@g.us"), message(jid="status@broadcast"), message(jid="1@newsletter"),
                        message(ts=int(time.time()) - 3600), message(raw={"reactionMessage": {"text": "👍"}}),
                        message(raw={}), {"key": {"remoteJid": JID}}, message(mid="bad id!"), None, []):
            self.assertIsNone(parse_message(ignored, now, SETTINGS))


class EvolutionSendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = Path(temporary.name) / "key"
        key.write_text("synthetic-global-key-12345")
        self.client = EvolutionClient(SimpleNamespace(EVOLUTION_API_URL="http://evolution:8080", EVOLUTION_API_KEY_FILE=key))

    async def send_with(self, handler):
        original = httpx.AsyncClient
        with patch("services.evolution_client.httpx.AsyncClient",
                   side_effect=lambda **kw: original(**kw, transport=httpx.MockTransport(handler))):
            return await self.client.send_text(NAME, JID, "Friday", 1200)

    async def test_send_shape_and_outcome_classification(self):
        seen = []
        def ok(request):
            seen.append(request)
            return httpx.Response(201, json={"key": {"id": "BOT1", "remoteJid": JID}})
        self.assertEqual(await self.send_with(ok), "BOT1")
        self.assertEqual(seen[0].url.path, f"/message/sendText/{NAME}")
        self.assertEqual(json.loads(seen[0].content), {"number": JID, "text": "Friday", "delay": 1200})
        def refused(request):
            raise httpx.ConnectError("refused", request=request)
        with self.assertRaises(SendNotDelivered):
            await self.send_with(refused)
        with self.assertRaises(SendNotDelivered):
            await self.send_with(lambda request: httpx.Response(400, json={"error": "not on whatsapp"}))
        def lost(request):
            raise httpx.ReadTimeout("lost", request=request)
        for handler in (lost, lambda request: httpx.Response(500)):
            with self.assertRaises(SendUnknown):
                await self.send_with(handler)
        with self.assertRaises(SendNotDelivered):
            await self.client.send_text(NAME, "120363@g.us", "x", 0)

    def test_webhook_targets_only_the_private_api_with_used_events(self):
        options = WhatsAppOptions(WHATSAPP_WEBHOOK_URL="http://api:5000")
        value = webhook_config(options, "n-1")
        self.assertEqual(value["url"], "http://api:5000/api/v1/whatsapp/webhook/n-1")
        self.assertEqual(value["events"], ["MESSAGES_UPSERT", "CONNECTION_UPDATE"])
        with self.assertRaises(ValueError):
            WhatsAppOptions(WHATSAPP_WEBHOOK_URL="https://sanad.example.com")


if os.getenv("EXT04_INTEGRATION") == "1" and os.getenv("MR23_INTEGRATION") == "1":
    import test_usage as usage_fixture
    Base = usage_fixture.UsageTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(os.getenv("EXT04_INTEGRATION") == "1" and os.getenv("MR23_INTEGRATION") == "1",
                     "requires disposable PostgreSQL and Redis")
class WhatsAppMessageTests(Base):
    __unittest_skip__ = False

    def setUp(self):
        self.sql("TRUNCATE whatsapp_numbers CASCADE")
        super().setUp()
        from routes import whatsapp
        from services.evolution_client import EvolutionClient as Client
        self.client.app.include_router(whatsapp.router)
        self.client.app.include_router(whatsapp.webhook_router)
        for name, value in WhatsAppOptions().model_dump().items():
            setattr(self.settings, name, value)
        self.settings.WHATSAPP_ENABLED = True
        self.settings.WHATSAPP_DEBOUNCE_SECONDS = 0
        key = self.root / "credential-keys.json"
        key.write_text(json.dumps({"active": "test", "keys": {"test": base64.b64encode(b"k" * 32).decode()}}))
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = key
        self.provider = AsyncMock(spec=Client)
        self.provider.ensure.return_value = "connected"
        for target in ("services.whatsapp_numbers.EvolutionClient", "routes.whatsapp.EvolutionClient"):
            mocked = patch(target, return_value=self.provider)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.sent = AsyncMock(return_value="BOTMSG1")
        self.number = self.add_number(self.assistant["id"])

    def add_number(self, assistant_id):
        response = self.client.post(f"/api/v1/organizations/{self.org}/whatsapp-numbers", headers=self.headers,
            json={"request_id": str(uuid4()), "display_name": "Support", "assistant_id": assistant_id,
                  "accept_unofficial_risk": True})
        self.assertEqual(response.status_code, 201, response.text)
        value = response.json()
        value["token"] = self.provider.ensure.call_args.args[1]
        value["instance"] = self.provider.ensure.call_args.args[0]
        self.assertEqual(self.provider.ensure.call_args.args[2]["url"], f"http://api:5000/api/v1/whatsapp/webhook/{value['id']}")
        return value

    def hook(self, *items, number=None, event="messages.upsert", **override):
        number = number or self.number
        body = {"event": event, "instance": number["instance"], "apikey": number["token"],
                "data": items[0] if len(items) == 1 else list(items), **override}
        return self.client.post(f"/api/v1/whatsapp/webhook/{number['id']}", json=body)

    def drain(self):
        from services.chat_service import ChatService
        from services.whatsapp_turns import TurnProcessor
        from sqlalchemy import text
        async def run():
            async with self.sessions() as session:
                ids = (await session.execute(text("SELECT id FROM whatsapp_turns WHERE state IN "
                    "('PENDING','PROCESSING','REPLY_READY') ORDER BY created_at"))).scalars().all()
            processor = TurnProcessor(self.sessions, self.settings,
                chat_factory=lambda: ChatService(self.settings, self.sessions, factory=self.factory),
                client_factory=lambda settings: SimpleNamespace(send_text=self.sent))
            return [await processor.run(turn_id) for turn_id in ids]
        return self.client.portal.call(run)

    def states(self):
        return self.sql("SELECT string_agg(state || ':' || coalesce(error_code, ''), ',' ORDER BY created_at) FROM whatsapp_turns")

    def test_forged_unknown_or_disabled_webhooks_store_nothing(self):
        for response in (self.hook(message(), apikey="forged-token"), self.hook(message(), instance=NAME),
                         self.client.post(f"/api/v1/whatsapp/webhook/{uuid4()}", json={"event": "messages.upsert"}),
                         self.client.post(f"/api/v1/whatsapp/webhook/{self.number['id']}", content=b"not json")):
            self.assertEqual(response.status_code, 401, response.text)
            self.assertEqual(response.json()["error"]["code"], "whatsapp_webhook_rejected")
        huge = self.client.post(f"/api/v1/whatsapp/webhook/{self.number['id']}", content=b"x" * (300 * 1024))
        self.assertEqual(huge.status_code, 413)
        self.settings.WHATSAPP_ENABLED = False
        self.assertEqual(self.hook(message()).status_code, 401)
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_messages"), "0")

    def test_text_is_answered_once_in_one_conversation_and_duplicates_are_ignored(self):
        first = message("When do you open?", mid="CUST1")
        self.assertEqual(self.hook(first).json(), {"received": 1})
        self.assertEqual(self.hook(first).status_code, 200)  # provider redelivery
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_messages"), "1")
        self.assertEqual(self.drain(), ["sent"])
        self.sent.assert_awaited_once_with(self.number["instance"], JID, "Friday", self.settings.WHATSAPP_REPLY_DELAY_MS)
        self.assertEqual(self.drain(), [])  # nothing left; no second send
        self.hook(message("And on Friday?", mid="CUST2"))
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual(self.sql("SELECT count(DISTINCT conversation_id) FROM messages"), "1")
        self.assertEqual(self.sql("SELECT channel || '|' || integration_id || '|' || actor_id FROM conversations"),
                         f"whatsapp|{self.number['id']}|{JID}")
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "4")
        self.assertEqual(self.states(), "SENT:,SENT:")

    def test_groups_status_stale_and_bot_echo_are_ignored_but_staff_reply_pauses_the_bot(self):
        self.hook(message(jid="120363@g.us"), message(jid="status@broadcast"), message(ts=int(time.time()) - 3600))
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_turns"), "0")
        self.hook(message(mid="C1"))
        self.drain()
        self.hook(message("Friday", mid="BOTMSG1", from_me=True))  # the bot's own reply echoed back
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_contacts WHERE bot_paused_until IS NOT NULL"), "0")
        self.hook(message("I'll handle this one", mid="STAFF1", from_me=True))
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_contacts WHERE bot_paused_until > now()"), "1")
        calls = self.model.ainvoke.await_count
        self.hook(message("Thanks!", mid="C2"))
        self.assertEqual(self.drain(), ["suppressed"])
        self.assertEqual((self.sent.await_count, self.model.ainvoke.await_count), (1, calls))

    def test_staff_owned_conversation_keeps_the_message_and_sends_nothing(self):
        # EXT-03.A: once staff own the chat the bot stays silent, even without the assistant's handoff triggers.
        self.hook(message("When do you open?", mid="H1"))
        self.assertEqual(self.drain(), ["sent"])
        self.sql("UPDATE conversations SET handoff_state = 'staff', handoff_revision = 2")
        calls = self.model.ainvoke.await_count
        self.hook(message("Order 55 is late", mid="H2"))
        self.assertEqual(self.drain(), ["suppressed"])
        self.assertEqual((self.sent.await_count, self.model.ainvoke.await_count), (1, calls))
        self.assertEqual(self.states(), "SENT:,SUPPRESSED:with_staff")
        self.assertEqual(self.sql("SELECT string_agg(role, ',' ORDER BY sequence) FROM messages"), "user,assistant,user")
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_contacts WHERE conversation_id IS NOT NULL"), "1")

    def test_staff_inbox_reply_is_sent_on_the_same_number(self):
        # EXT-03.B: a staff reply goes out through the fenced send path, even while the bot is paused.
        from routes import inbox
        self.client.app.include_router(inbox.router)
        self.hook(message("When do you open?", mid="S1"))
        self.drain()
        conversation = self.sql("SELECT id FROM conversations")
        self.sql(f"UPDATE conversations SET handoff_state = 'staff', handoff_revision = 2, assigned_user_id = '{self.user}'")
        self.sql("UPDATE whatsapp_contacts SET bot_paused_until = now() + interval '1 hour'")
        reply = self.client.post(f"/api/v1/organizations/{self.org}/inbox/conversations/{conversation}/reply",
                                 headers=self.headers, json={"expected_revision": 2, "text": "Hi, this is Mona from support"})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(self.drain(), ["sent"])
        self.sent.assert_awaited_with(self.number["instance"], JID, "Hi, this is Mona from support",
                                      self.settings.WHATSAPP_REPLY_DELAY_MS)
        self.sql("UPDATE whatsapp_numbers SET status = 'paused'")
        refused = self.client.post(f"/api/v1/organizations/{self.org}/inbox/conversations/{conversation}/reply",
                                   headers=self.headers, json={"expected_revision": 3, "text": "again"})
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(self.sql("SELECT count(*) FROM messages WHERE role = 'staff'"), "1")

    def test_burst_is_debounced_into_one_answer(self):
        self.settings.WHATSAPP_DEBOUNCE_SECONDS = 2
        self.hook(message("Hello", mid="B1"))
        self.hook(message("my order", mid="B2"), message("is late", mid="B3"))
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_turns"), "1")
        self.assertEqual(self.drain(), ["not_claimed"])  # still collecting
        self.sql("UPDATE whatsapp_turns SET due_at = now() - interval '1 second'")
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual(self.model.ainvoke.await_count, 1)
        prompt = str(self.model.ainvoke.await_args)
        for part in ("Hello", "my order", "is late"):
            self.assertIn(part, prompt)

    def test_media_gets_a_text_only_reply_without_model_or_usage(self):
        self.hook(message(raw={"audioMessage": {"seconds": 4}}, mid="V1"))
        self.assertEqual(self.drain(), ["sent"])
        self.assertIn("text messages", self.sent.await_args.args[2])
        self.model.ainvoke.assert_not_awaited()
        self.assertEqual(self.sql("SELECT count(*) FROM idempotency_records WHERE route = 'whatsapp-chat'"), "0")

    def test_send_retries_only_when_not_delivered_and_never_repeats_an_unknown_send(self):
        self.sent.side_effect = [SendNotDelivered(), "BOT2"]
        self.hook(message(mid="R1"))
        self.assertEqual(self.drain(), ["send_retry"])
        self.sql("UPDATE whatsapp_turns SET due_at = now() - interval '1 second'")
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual(self.model.ainvoke.await_count, 1)  # the stored reply is resent, not regenerated
        self.sent.side_effect = SendUnknown()
        self.hook(message(mid="R2"))
        self.assertEqual(self.drain(), ["failed"])
        self.assertEqual(self.drain(), [])
        self.assertEqual(self.sent.await_count, 3)
        # A worker that died during a send leaves an unknown outcome: failed, never sent again.
        self.sent.side_effect = None
        self.hook(message(mid="R3"))
        self.sql("UPDATE whatsapp_turns SET state='REPLY_READY', reply_text='Friday', send_attempts=1, "
                 "lease_token=gen_random_uuid(), lease_until=now() - interval '1 second', due_at=now() "
                 "WHERE state='PENDING'")
        self.assertEqual(self.drain(), ["failed"])
        self.assertEqual(self.sent.await_count, 3)
        self.assertEqual(self.states(), "SENT:,FAILED:send_unknown,FAILED:send_unknown")

    def test_redelivered_turn_replays_the_ledger_answer(self):
        self.hook(message(mid="L1"))
        self.drain()
        self.sql("UPDATE whatsapp_turns SET state='PROCESSING', reply_text=NULL, lease_token=gen_random_uuid(), "
                 "lease_until=now() - interval '1 second'")
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual(self.model.ainvoke.await_count, 1)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "2")

    def test_paused_number_quota_and_removed_admin_send_nothing(self):
        self.sql(f"UPDATE whatsapp_numbers SET status='paused' WHERE id='{self.number['id']}'")
        self.hook(message(mid="P1"))
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_turns"), "0")
        self.sql(f"UPDATE whatsapp_numbers SET status='connected' WHERE id='{self.number['id']}'")
        self.set_policy(enabled=False)
        self.hook(message(mid="Q1"))
        self.assertEqual(self.drain(), ["failed"])
        self.assertEqual(self.states(), "FAILED:quota_disabled")
        self.model.ainvoke.assert_not_awaited()
        self.set_policy(enabled=True)
        self.sql(f"UPDATE whatsapp_numbers SET issuer_id = NULL WHERE id='{self.number['id']}'")
        self.assertEqual(self.hook(message(mid="Q2")).json(), {"received": 0})
        self.sent.assert_not_awaited()

    def test_two_numbers_answer_with_their_own_assistant_and_sender_limit(self):
        other = self.create_assistant()
        second = self.add_number(other["id"])
        self.hook(message(mid="N1"), number=second)
        self.assertEqual(self.drain(), ["sent"])
        self.assertEqual(self.sql("SELECT assistant_id FROM conversations"), other["id"])
        self.assertEqual(self.sent.await_args.args[0], second["instance"])
        self.settings.WHATSAPP_SENDER_MESSAGES_PER_HOUR = 1
        self.hook(message(mid="N2"), number=second)
        self.assertEqual(self.sql("SELECT kind FROM whatsapp_messages ORDER BY created_at DESC LIMIT 1"), "limited")
        self.assertEqual(self.drain(), [])


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for case in (ParseTests, EvolutionSendTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    if os.getenv("EXT04_INTEGRATION") == "1" and os.getenv("MR23_INTEGRATION") == "1":
        names = sorted(name for name in vars(WhatsAppMessageTests) if name.startswith("test_"))
        suite.addTests(WhatsAppMessageTests(name) for name in names)
    return suite
