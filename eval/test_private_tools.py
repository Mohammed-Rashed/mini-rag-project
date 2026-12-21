"""EXT-02.B private read tools on the Chat API. Needs MR22/MR23/EXT01_INTEGRATION=1 (disposable PostgreSQL and
Redis). Model decisions are message doubles, the pinned JSON reader is replaced at its boundary, and customer
assertions are signed locally with synthetic secrets: no provider, network or customer calls."""
import os
import time
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import jwt
from langchain_core.messages import AIMessage

from routes import verification
from services.tool_contract import ToolDefinition
from test_tool_catalog import ToolCatalogTests

ORDERS = {
    "url": "https://branches.example.test/private/orders",
    "parameters": [{"name": "order_number", "type": "string", "required": True, "max_length": 20,
                    "description": "The order number the customer mentioned"}],
    "output": {"fields": [{"name": "status", "path": ["order", "status"], "type": "string", "required": True}]},
    "customer": {"operation": "orders.read", "query_name": "customer_id"},
}
ORDERS_UPSTREAM = {"order": {"status": "shipped", "internal_note": "must-not-leak"}}


def decision(args=None):
    return AIMessage(content="", tool_calls=[{"id": "call_1", "name": "order_status",
                                              "args": {"order_number": "A-100"} if args is None else args}],
                     response_metadata={"token_usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})


def final(text="Your order A-100 has shipped."):
    return AIMessage(content=text, response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}})


class DefinitionUnitTests(unittest.TestCase):
    def test_identity_is_never_a_model_argument(self):
        definition = ToolDefinition.model_validate(ORDERS)
        self.assertNotIn("customer_id", definition.input_schema()["properties"])
        with self.assertRaises(Exception):
            definition.query({"order_number": "A-1", "customer_id": "someone-else"})
        self.assertEqual(definition.customer_query("cust-1"), [("customer_id", "cust-1")])
        for bad in (None, "", "x\x00", "x" * 256):
            with self.assertRaises(Exception):
                definition.customer_query(bad)
        clash = {**ORDERS, "fixed_query": {"customer_id": "1"}}
        with self.assertRaises(Exception):
            ToolDefinition.model_validate(clash)


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class PrivateToolTests(ToolCatalogTests):
    __unittest_skip__ = False

    def setUp(self):
        if getattr(self, "dsn", None):
            self.sql("TRUNCATE verification_issuers CASCADE")
        super().setUp()
        self.addCleanup(self.sql, "TRUNCATE verification_issuers CASCADE")
        for router in (verification.router, verification.chat_router):
            self.client.app.include_router(router)
        self.settings.READ_TOOL_AUTOMATIC_ENABLED = True
        self.settings.VERIFICATION_ASSERTION_MAX_SECONDS = 300
        self.settings.VERIFICATION_PROOF_SECONDS = 1800
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = None
        self.upstream["https://branches.example.test/private/orders"] = ORDERS_UPSTREAM
        self.orders = self.create("order_status", ORDERS)
        self.assertEqual(self.grant(self.assistant["id"], self.orders["id"]).status_code, 201)
        self.model.ainvoke_tools = AsyncMock(side_effect=[decision(), final()])
        mocked = patch("services.automatic_read_tool.LLMProviderFactory", return_value=self.factory)
        mocked.start()
        self.addCleanup(mocked.stop)
        issuer = self.client.post(f"{self.base}/verification-issuers", headers=self.auth(), json={"name": "store"})
        self.assertEqual(issuer.status_code, 201, issuer.text)
        self.issuer = issuer.json()
        first = self.send("start")  # a conversation exists before verification; no private tool is offered yet
        self.assertEqual(first.status_code, 200, first.text)
        self.conversation = first.json()["conversation_id"]
        self.model.ainvoke_tools.assert_not_called()
        self.reader.reset_mock()

    def ask(self, key, user="customer-a", conversation=None):
        return self.send(key, conversation_id=conversation or self.conversation, external_user_id=user,
                         message="Where is my order A-100?")

    def verify(self, scope=("orders.read",), user="customer-a", subject="cust-1001"):
        now = int(time.time())
        assertion = jwt.encode({"iss": self.issuer["issuer"], "aud": "sanad", "sub": subject, "external_user_id": user,
                                "scope": list(scope), "iat": now, "exp": now + 120, "jti": uuid4().hex},
                               self.issuer["secret"], algorithm="HS256")
        response = self.client.post("/api/v1/chat/verification", headers={"Authorization": "Bearer " + self.key["api_key"]},
            json={"assistant_id": self.assistant["id"], "conversation_id": self.conversation,
                  "external_user_id": user, "assertion": assertion})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def sign_out(self):
        return self.client.post("/api/v1/chat/verification/revoke", headers={"Authorization": "Bearer " + self.key["api_key"]},
            json={"assistant_id": self.assistant["id"], "conversation_id": self.conversation, "external_user_id": "customer-a"})

    def test_verified_conversation_runs_the_private_tool_with_server_injected_identity(self):
        self.assertEqual(self.ask("unverified").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()  # not verified: the private tool is not offered at all
        self.verify()
        response = self.ask("verified")
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["answer"], "Your order A-100 has shipped.")
        self.assertEqual(self.reader.call_args.args[4], [("order_number", "A-100"), ("customer_id", "cust-1001")])
        planner = self.model.ainvoke_tools.await_args_list[0]
        schema = planner.kwargs["tools"][0]["function"]
        self.assertEqual(schema["name"], "order_status")
        self.assertNotIn("customer_id", str(schema))
        self.assertNotIn("cust-1001", str(planner))  # the model never sees the customer's id
        tool_message = self.model.ainvoke_tools.await_args_list[1].args[0][-1].content
        self.assertIn("shipped", tool_message)
        self.assertNotIn("must-not-leak", tool_message)  # undeclared upstream fields are projected away
        # The dashboard test run cannot execute a private tool: there is no verified customer.
        preview = self.preview(self.orders["id"], "private-preview", {"order_number": "A-100"})
        self.assertEqual((preview.status_code, preview.json()["error"]["code"]), (422, "tool_requires_verified_customer"))
        self.assertEqual(self.reader.call_count, 1)

    def test_model_cannot_supply_or_replace_identity(self):
        self.verify()
        self.model.ainvoke_tools.side_effect = [decision({"order_number": "A-100", "customer_id": "cust-2002"})]
        response = self.ask("forged")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (502, "tool_call_denied"))
        self.reader.assert_not_called()

    def test_operation_actor_and_sign_out_gate_the_offer(self):
        self.verify(scope=("shipments.read",))
        self.assertEqual(self.ask("wrong-operation").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()
        self.verify()
        other = self.send("other-start", external_user_id="customer-b").json()["conversation_id"]
        self.assertEqual(self.ask("other-actor", user="customer-b", conversation=other).status_code, 200)
        self.model.ainvoke_tools.assert_not_called()  # customer-a's proof does not extend to customer-b
        self.assertEqual(self.sign_out().json()["revoked"], 2)
        self.assertEqual(self.ask("signed-out").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()
        self.verify()
        self.sql("UPDATE customer_verifications SET expires_at = now() - interval '1 second'")
        self.assertEqual(self.ask("expired").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()
        self.reader.assert_not_called()

    def test_revocation_during_selection_or_http_stops_before_the_model_sees_data(self):
        self.verify()

        async def signed_out(*args, **kwargs):
            self.sql("UPDATE customer_verifications SET revoked_at = now()")
            return decision()
        self.model.ainvoke_tools.side_effect = signed_out
        response = self.ask("during-selection")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "replay_context_changed"))
        self.reader.assert_not_called()

        self.verify()
        self.model.ainvoke_tools.reset_mock()
        self.model.ainvoke_tools.side_effect = [decision(), final()]

        async def revoked_mid_call(reader, definition, settings, secret, query=()):
            self.sql("UPDATE customer_verifications SET revoked_at = now()")
            return dict(ORDERS_UPSTREAM)
        self.reader.side_effect = revoked_mid_call
        response = self.ask("during-http")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "customer_verification_required"))
        self.assertEqual(self.model.ainvoke_tools.await_count, 1)  # the final model call never received the result
        self.assertEqual(self.sql("SELECT count(*) FROM messages WHERE text LIKE '%shipped%'"), "0")

    def test_replay_after_sign_out_does_not_return_private_answer(self):
        self.verify()
        first = self.ask("replayed")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self.ask("replayed").json(), first.json())  # same proof: safe retry
        self.sign_out()
        replay = self.ask("replayed")
        self.assertEqual((replay.status_code, replay.json()["error"]["code"]), (409, "replay_context_changed"))
        self.assertEqual(self.reader.call_count, 1)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(DefinitionUnitTests))
    if os.getenv("EXT01_INTEGRATION") == "1":
        names = sorted(name for name in vars(PrivateToolTests) if name.startswith("test_"))
        suite.addTests(PrivateToolTests(name) for name in names)
    return suite
