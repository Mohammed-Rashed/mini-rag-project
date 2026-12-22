"""EXT-09.B widget bot check. Unit tests use httpx.MockTransport (no network); integration needs MR22/MR23/MR29."""
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import SecretStr

from services.bot_check import BotCheckUnavailable, verify_bot_token

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def options(**changes):
    values = dict(WIDGET_BOT_CHECK_SITE_KEY="0x4AAAAAAA", WIDGET_BOT_CHECK_SECRET=SecretStr("synthetic-secret"),
                  WIDGET_BOT_CHECK_VERIFY_URL="https://verify.example.test/siteverify", WIDGET_BOT_CHECK_TIMEOUT_SECONDS=5)
    values.update(changes)
    values["bot_check_available"] = bool(values["WIDGET_BOT_CHECK_SITE_KEY"] and values["WIDGET_BOT_CHECK_SECRET"])
    return SimpleNamespace(**values)


class VerifyTests(unittest.IsolatedAsyncioTestCase):
    async def check(self, body, status=200, **kwargs):
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(status, json=body) if isinstance(body, dict) else httpx.Response(status, text=body)
        result = await verify_bot_token(options(**kwargs.pop("settings", {})), kwargs.pop("token", "tok.en-1"),
            "203.0.113.5", "w_shop01", transport=httpx.MockTransport(handler), now=NOW)
        return result, seen

    async def test_fresh_matching_proof_passes_and_sends_secret_only_to_the_verify_url(self):
        ok = {"success": True, "challenge_ts": "2026-12-21T11:58:00Z", "action": "widget_session", "cdata": "w_shop01"}
        result, seen = await self.check(ok)
        self.assertTrue(result)
        form = dict(httpx.QueryParams(seen[0].content.decode()))
        self.assertEqual((str(seen[0].url), form["secret"], form["response"], form["remoteip"]),
                         ("https://verify.example.test/siteverify", "synthetic-secret", "tok.en-1", "203.0.113.5"))
        self.assertTrue(form["idempotency_key"])

    async def test_wrong_widget_action_age_or_failure_is_rejected(self):
        base = {"success": True, "challenge_ts": "2026-12-21T11:58:00Z", "action": "widget_session", "cdata": "w_shop01"}
        for change in ({"cdata": "w_other"}, {"action": "login"}, {"challenge_ts": "2026-12-21T11:50:00Z"},
                       {"challenge_ts": "not-a-time"}, {"success": False, "error-codes": ["timeout-or-duplicate"]}):
            with self.subTest(change=change):
                self.assertFalse((await self.check({**base, **change}))[0])
        self.assertFalse((await self.check(base, token="has space"))[0])

    async def test_provider_or_operator_faults_fail_closed(self):
        for body, status in (({}, 500), ("<html>", 200), ({"success": False, "error-codes": ["invalid-input-secret"]}, 200)):
            with self.subTest(body=body, status=status), self.assertRaises(BotCheckUnavailable):
                await self.check(body, status)
        with self.assertRaises(BotCheckUnavailable):
            await self.check({"success": True}, settings={"WIDGET_BOT_CHECK_SECRET": None})
        def down(request):
            raise httpx.ConnectTimeout("down")
        with self.assertRaises(BotCheckUnavailable):
            await verify_bot_token(options(), "tok", None, "w_shop01", transport=httpx.MockTransport(down), now=NOW)

    def test_settings_require_https_and_keep_the_secret_out_of_repr(self):
        from helpers.widget_config import WidgetOptions
        value = WidgetOptions(WIDGET_BOT_CHECK_SITE_KEY="0x4AAA", WIDGET_BOT_CHECK_SECRET="synthetic-secret")
        self.assertTrue(value.bot_check_available)
        self.assertNotIn("synthetic-secret", repr(value))
        self.assertFalse(WidgetOptions().bot_check_available)
        with self.assertRaises(ValueError):
            WidgetOptions(WIDGET_BOT_CHECK_VERIFY_URL="http://verify.example.test")


if os.getenv("MR29_INTEGRATION") == "1":
    import test_widget as widget_fixture
    Base = widget_fixture.WidgetTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(os.getenv("MR29_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class BotCheckTests(Base):
    __unittest_skip__ = False

    def setUp(self):
        super().setUp()
        self.verify = AsyncMock(return_value=True)
        mocked = patch("services.bot_check.verify_bot_token", self.verify)
        mocked.start()
        self.addCleanup(mocked.stop)

    def enable(self):
        self.settings.WIDGET_BOT_CHECK_SITE_KEY = "0x4AAAAAAA"
        self.settings.WIDGET_BOT_CHECK_SECRET = SecretStr("synthetic-secret")
        self.config = self.configure(expected_revision=self.config["revision"], bot_check=True)
        self.assertTrue(self.config["bot_check"])

    def start(self, token=None, origin=None):
        body = {"widget_id": self.config["public_id"], "parent_origin": origin or self.ORIGIN}
        if token is not None:
            body["bot_token"] = token
        return self.client.post("/api/v1/widget/session", json=body)

    def test_enabling_needs_operator_keys(self):
        response = self.client.patch(self.widget_path, headers=self.headers,
                                     json={"expected_revision": self.config["revision"], "bot_check": True})
        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.client.get(self.widget_path, headers=self.headers).json()["bot_check_available"])
        self.enable()
        self.assertTrue(self.config["bot_check_available"])

    def test_missing_or_rejected_proof_opens_nothing(self):
        self.enable()
        before = self.sql("SELECT count(*) FROM widget_sessions")
        missing = self.start()
        self.assertEqual((missing.status_code, missing.json()["error"]["code"]), (403, "bot_check_required"))
        self.assertEqual(missing.headers["x-bot-check-site-key"], "0x4AAAAAAA")
        self.verify.return_value = False
        rejected = self.start("bad-token")
        self.assertEqual((rejected.status_code, rejected.json()["error"]["code"]), (403, "bot_check_failed"))
        self.assertNotIn("bad-token", rejected.text)
        self.assertEqual(self.sql("SELECT count(*) FROM widget_sessions"), before)
        self.verify.side_effect = __import__("services.bot_check", fromlist=["x"]).BotCheckUnavailable()
        self.assertEqual(self.start("any").json()["error"]["code"], "bot_check_unavailable")

    def test_verified_proof_opens_one_session_and_a_retry_reissues_it(self):
        self.enable()
        first = self.start("proof-1")
        self.assertEqual(first.status_code, 201, first.text)
        args = self.verify.await_args.args
        self.assertEqual((args[1], args[3]), ("proof-1", self.config["public_id"]))
        retry = self.start("proof-1")  # the first response was lost
        self.assertEqual(retry.status_code, 201, retry.text)
        self.assertEqual(retry.json()["conversation_id"], first.json()["conversation_id"])
        self.assertNotEqual(retry.json()["session_token"], first.json()["session_token"])
        self.assertEqual(self.verify.await_count, 1)  # the single-use proof is never sent to the provider twice
        self.assertEqual(self.ask(first.json()["session_token"]).status_code, 401)  # rotated away
        self.assertEqual(self.ask(retry.json()["session_token"]).status_code, 200)
        self.assertEqual(self.sql("SELECT count(*) FROM widget_sessions WHERE proof_digest IS NOT NULL"), "1")
        self.assertNotIn("proof-1", self.sql("SELECT string_agg(proof_digest, ',') FROM widget_sessions"))
        # The proof is bound to its widget, origin and a short retry window.
        other_origin = "https://other.example.com"
        self.config = self.configure(expected_revision=self.config["revision"], allowed_origins=[self.ORIGIN, other_origin])
        self.assertEqual(self.start("proof-1", other_origin).json()["error"]["code"], "bot_check_failed")
        self.sql("UPDATE widget_sessions SET created_at = now() - interval '10 minutes'")
        self.assertEqual(self.start("proof-1").json()["error"]["code"], "bot_check_failed")

    def test_widget_without_the_check_ignores_proofs_and_operator_loss_fails_closed(self):
        response = self.start("ignored")
        self.assertEqual(response.status_code, 201, response.text)
        self.verify.assert_not_awaited()
        self.enable()
        self.settings.WIDGET_BOT_CHECK_SECRET = None
        self.assertEqual(self.start().json()["error"]["code"], "bot_check_unavailable")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(VerifyTests))
    if os.getenv("MR29_INTEGRATION") == "1":
        suite.addTests(BotCheckTests(name) for name in sorted(vars(BotCheckTests)) if name.startswith("test_"))
    return suite
