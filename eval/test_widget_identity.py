"""EXT-09.C identified widget visitors. Needs MR22/MR23/EXT01_INTEGRATION=1 (disposable PostgreSQL and Redis).
Assertions are signed locally with synthetic issuer secrets; models and the tool reader are doubles."""
import os
import time
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt

from helpers.widget_config import WidgetOptions
from routes import widget, widgets
from test_private_tools import ORDERS_UPSTREAM, PrivateToolTests, decision, final


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class WidgetIdentityTests(PrivateToolTests):
    __unittest_skip__ = False
    ORIGIN = "https://shop.example.com"

    def setUp(self):
        super().setUp()
        for router in (widget.router, widgets.router):
            self.client.app.include_router(router)
        for name, value in WidgetOptions().model_dump().items():
            setattr(self.settings, name, value)
        self.widget_path = f"{self.base}/assistants/{self.assistant['id']}/widget"
        self.widget = self.configure(expected_revision=0, enabled=True, allowed_origins=[self.ORIGIN],
                                     verification_issuer_id=self.issuer["id"])
        self.model.ainvoke_tools = AsyncMock(side_effect=[decision(), final()])

    def configure(self, status=200, **body):
        response = self.client.patch(self.widget_path, headers=self.auth(), json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def guest(self):
        response = self.client.post("/api/v1/widget/session", json={"widget_id": self.widget["public_id"],
                                                                     "parent_origin": self.ORIGIN})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def assertion(self, issuer=None, subject="cust-1001", scope=("orders.read",), **claims):
        issuer = issuer or self.issuer
        now = int(time.time())
        payload = {"iss": issuer["issuer"], "aud": "sanad", "sub": subject, "widget_id": self.widget["public_id"],
                   "scope": list(scope), "iat": now, "exp": now + 120, "jti": uuid4().hex, **claims}
        return jwt.encode({k: v for k, v in payload.items() if v is not None}, issuer["secret"], algorithm="HS256")

    def identify(self, token, assertion):
        return self.client.post("/api/v1/widget/verification", headers={"Authorization": "Bearer " + token},
                                json={"assertion": assertion})

    def chat(self, token, message_id="m1"):
        return self.client.post("/api/v1/widget/chat", headers={"Authorization": "Bearer " + token},
                                json={"message": "Where is my order A-100?", "client_message_id": message_id})

    def denied(self, response):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (401, "verification_failed"))

    def test_identified_visitor_runs_private_tool_with_server_injected_identity(self):
        opened = self.guest()
        self.assertTrue(opened["config"]["customer_verification"])
        token = opened["session_token"]
        self.assertEqual(self.chat(token, "anonymous").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()  # not identified yet: the private tool is not offered
        verified = self.identify(token, self.assertion())
        self.assertEqual(verified.status_code, 201, verified.text)
        self.assertEqual(set(verified.json()), {"verified", "expires_in"})
        self.assertNotIn("cust-1001", verified.text)  # the customer ID never reaches the browser
        reply = self.chat(token, "identified")
        self.assertEqual(reply.status_code, 200, reply.text)
        body = reply.json()
        self.assertEqual(body["answer"], "Your order A-100 has shipped.")
        self.assertNotIn("tool_results", body)
        self.assertNotIn("cust-1001", reply.text)
        self.assertEqual(self.reader.call_args.args[4], [("order_number", "A-100"), ("customer_id", "cust-1001")])
        self.assertNotIn("cust-1001", str(self.model.ainvoke_tools.await_args_list[0]))

    def test_assertion_must_match_widget_issuer_and_be_fresh(self):
        token = self.guest()["session_token"]
        other = self.client.post(f"{self.base}/verification-issuers", headers=self.auth(), json={"name": "other"}).json()
        self.denied(self.identify(token, self.assertion(widget_id=None, external_user_id="customer-a")))
        self.denied(self.identify(token, self.assertion(widget_id="w_someone-elses-widget")))
        self.denied(self.identify(token, self.assertion(issuer=other)))  # valid signature, but not this widget's issuer
        self.denied(self.identify(token, self.assertion(exp=int(time.time()) - 120)))
        used = self.assertion()
        self.assertEqual(self.identify(token, used).status_code, 201)
        self.assertEqual(self.identify(token, used).status_code, 201)  # lost-response retry in the same session
        self.denied(self.identify(self.guest()["session_token"], used))  # replay into another visitor's session
        self.configure(expected_revision=self.widget["revision"], verification_issuer_id=None)
        anonymous = self.guest()
        self.assertFalse(anonymous["config"]["customer_verification"])
        self.denied(self.identify(anonymous["session_token"], self.assertion()))
        self.reader.assert_not_called()

    def test_sign_out_issuer_change_and_other_visitors_stop_private_tools(self):
        token = self.guest()["session_token"]
        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        stranger = self.guest()["session_token"]
        self.assertEqual(self.chat(stranger, "stranger").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()  # another visitor's session never inherits the proof
        signed_out = self.client.post("/api/v1/widget/verification/revoke", headers={"Authorization": "Bearer " + token})
        self.assertEqual(signed_out.json(), {"verified": False})
        self.assertEqual(self.chat(token, "signed-out").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()
        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        other = self.client.post(f"{self.base}/verification-issuers", headers=self.auth(), json={"name": "next"}).json()
        self.widget = self.configure(expected_revision=self.widget["revision"], verification_issuer_id=other["id"])
        self.assertEqual(self.sql("SELECT count(*) FROM customer_verifications WHERE revoked_at IS NULL"), "0")
        self.assertEqual(self.chat(token, "issuer-changed").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()
        self.configure(422, expected_revision=self.widget["revision"], verification_issuer_id=str(uuid4()))
        self.reader.assert_not_called()

    def test_revocation_during_http_and_replay_after_sign_out_keep_private_data_back(self):
        token = self.guest()["session_token"]
        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        first = self.chat(token, "kept")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self.chat(token, "kept").json(), first.json())  # same proof: safe retry, no new work
        self.client.post("/api/v1/widget/verification/revoke", headers={"Authorization": "Bearer " + token})
        replay = self.chat(token, "kept")
        self.assertEqual((replay.status_code, replay.json()["error"]["code"]), (409, "replay_context_changed"))
        self.assertEqual(self.reader.call_count, 1)

        self.assertEqual(self.identify(token, self.assertion()).status_code, 201)
        self.model.ainvoke_tools.reset_mock()
        self.model.ainvoke_tools.side_effect = [decision(), final()]

        async def revoked_mid_call(reader, definition, settings, secret, query=()):
            self.sql("UPDATE customer_verifications SET revoked_at = now()")
            return dict(ORDERS_UPSTREAM)
        self.reader.side_effect = revoked_mid_call
        response = self.chat(token, "mid-call")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "customer_verification_required"))
        self.assertEqual(self.model.ainvoke_tools.await_count, 1)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    if os.getenv("EXT01_INTEGRATION") == "1":
        names = sorted(name for name in vars(WidgetIdentityTests) if name.startswith("test_"))
        suite.addTests(WidgetIdentityTests(name) for name in names)
    return suite
