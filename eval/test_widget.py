"""MR-29 widget guest sessions. MR29_INTEGRATION=1 uses disposable PostgreSQL/control Redis
and deterministic models (same fixture as MR-23/MR-27); the schema tests run anywhere."""
import os
import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch
from langchain_core.messages import AIMessage
from pydantic import ValidationError
from helpers.origins import normalize_origin
from helpers.widget_config import WidgetOptions
from routes import widget, widgets
from services.widget_service import TOKEN, WIDGET_ID, new_public_id, new_token, widget_reply
from stores.cache.QuotaRedis import QuotaRedis
from alembic import command
from postgres_fixture import PostgresFixture, migration_head


class WidgetSchemaTests(unittest.TestCase):
    def test_origin_allowlist_is_exact_and_https_except_loopback(self):
        self.assertEqual(normalize_origin("https://Shop.Example.com:443/"), "https://shop.example.com")
        self.assertEqual(normalize_origin("http://localhost:5173"), "http://localhost:5173")
        self.assertEqual(normalize_origin("https://مثال.example"), "https://xn--mgbh0fb.example")
        for bad in ("http://shop.example.com", "https://shop.example.com/path", "https://u:p@shop.example.com",
                    "https://*.example.com", "null", "file:///etc/passwd", "javascript:alert(1)", " https://a.com",
                    "https://a.com?x", "https://a.com#x", "https://a.com:99999", "https://a..com", ""):
            self.assertIsNone(normalize_origin(bad), bad)

    def test_guest_cannot_choose_scope_or_identity(self):
        for extra in ({"conversation_id": str(uuid4())}, {"assistant_id": str(uuid4())}, {"org_id": str(uuid4())},
                      {"external_user_id": "x"}, {"history": []}):
            with self.assertRaises(ValidationError):
                widget.WidgetChatRequest(message="hi", client_message_id="m1", **extra)
        with self.assertRaises(ValidationError):
            widget.WidgetChatRequest(message="hi", client_message_id="bad id/")
        with self.assertRaises(ValidationError):
            widget.SessionRequest(widget_id="not-a-widget", parent_origin="https://a.com")

    def test_admin_config_validation(self):
        body = widgets.UpdateWidget(expected_revision=0, allowed_origins=["https://A.com", "https://a.com/"])
        self.assertEqual(body.allowed_origins, ["https://a.com"])
        for bad in ({"allowed_origins": ["http://shop.com"]}, {"citations": "excerpts"}, {"expected_revision": -1},
                    {"theme": {"name": "x", "primary_color": "red"}}, {"theme": {"name": "x", "html": "<b>"}},
                    {"allowed_origins": [f"https://a{i}.com" for i in range(21)]}, {"public_id": "w_mine"}):
            with self.assertRaises(ValidationError):
                widgets.UpdateWidget(**{"expected_revision": 1, **bad})

    def test_tokens_ids_and_lifetime_settings(self):
        self.assertTrue(TOKEN.fullmatch(new_token()))
        self.assertTrue(WIDGET_ID.fullmatch(new_public_id()))
        self.assertNotEqual(new_token(), new_token())
        with self.assertRaises(ValidationError):
            WidgetOptions(WIDGET_SESSION_TTL_SECONDS=3600, WIDGET_SESSION_MAX_AGE_SECONDS=600)
        with self.assertRaises(ValidationError):
            WidgetOptions(WIDGET_EMBED_ORIGINS=["https://embed.example.com/path"])
        self.assertEqual(WidgetOptions(WIDGET_EMBED_ORIGINS=["https://Embed.example.com"]).WIDGET_EMBED_ORIGINS,
                         ["https://embed.example.com"])

    def test_guest_reply_hides_excerpts_usage_and_respects_citation_mode(self):
        sources = [SimpleNamespace(id=uuid4(), text="private excerpt", metadata={"file_name": "hours.txt", "display_page": 2}),
                   SimpleNamespace(id=uuid4(), text="other", metadata={"file_name": "hours.txt", "display_page": 2})]
        answer = SimpleNamespace(found=True, answer="Friday", sources=sources, usage={"total_tokens": 9})
        for mode, expected in (("none", []), ("title", [{"document_name": "hours.txt"}]),
                               ("page", [{"document_name": "hours.txt", "page": 2}])):
            body = widget_reply("r", "c", "m", answer, citations=mode)["body"]
            self.assertEqual(body["sources"], expected)
            self.assertNotIn("usage", body)
            self.assertNotIn("private excerpt", str(body))


if os.getenv("MR29_INTEGRATION") == "1":
    import test_usage as usage_fixture
    Base = usage_fixture.UsageTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(os.getenv("MR29_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class WidgetTests(Base):
    __unittest_skip__ = os.getenv("MR29_INTEGRATION") != "1"
    ORIGIN = "https://shop.example.com"

    def setUp(self):
        super().setUp()
        for router in (widget.router, widgets.router):
            self.client.app.include_router(router)
        for name, value in WidgetOptions().model_dump().items():
            setattr(self.settings, name, value)
        self.widget_path = f"{self.assistants_path}/{self.assistant['id']}/widget"
        self.config = self.configure(expected_revision=0, enabled=True, allowed_origins=[self.ORIGIN], citations="title")

    def configure(self, headers=None, **body):
        response = self.client.patch(self.widget_path, headers=headers or self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def open(self, origin=None, widget_id=None):
        return self.client.post("/api/v1/widget/session", json={"widget_id": widget_id or self.config["public_id"],
                                                                "parent_origin": origin or self.ORIGIN})

    def ask(self, token, message_id="m1", message="When does the library open?"):
        return self.client.post("/api/v1/widget/chat", headers={"Authorization": "Bearer " + token},
                                json={"message": message, "client_message_id": message_id})

    def session(self):
        response = self.open()
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_allowed_origin_chats_with_title_citations_and_replays_by_message_id(self):
        opened = self.session()
        self.assertEqual(opened["expires_in"], 900)
        self.assertEqual(opened["config"]["citations"], "title")
        self.assertTrue(TOKEN.fullmatch(opened["session_token"]))
        reply = self.ask(opened["session_token"])
        self.assertEqual(reply.status_code, 200, reply.text)
        body = reply.json()
        self.assertEqual(body["conversation_id"], opened["conversation_id"])
        self.assertEqual(body["sources"], [{"document_name": "hours.pdf"}])
        self.assertNotIn("usage", body)
        self.assertEqual(self.ask(opened["session_token"]).json(), body)  # same client_message_id
        self.assertEqual(self.ask(opened["session_token"], message="changed").status_code, 409)
        self.assertEqual(self.model.ainvoke.await_count, 1)
        self.assertEqual(self.sql("SELECT actor_kind||'/'||channel FROM conversations WHERE id='" + body["conversation_id"] + "'"),
                         "VISITOR/widget")
        self.assertNotIn(opened["session_token"], self.sql("SELECT string_agg(token_digest,',') FROM widget_sessions"))

    def test_denied_disabled_unknown_and_unpublished(self):
        self.assertEqual(self.open("https://evil.example.com").status_code, 403)
        self.assertEqual(self.open("http://shop.example.com").status_code, 403)
        self.assertEqual(self.open(widget_id="w_" + "x" * 22).status_code, 404)
        self.configure(expected_revision=1, enabled=False)
        self.assertEqual(self.open().status_code, 404)
        self.factory.create.assert_not_called()

    def test_disable_origin_removal_revoke_and_demotion_end_existing_sessions(self):
        for change in ({"enabled": False}, {"allowed_origins": ["https://other.example.com"]}):
            self.config = self.configure(expected_revision=self.config["revision"], enabled=True, allowed_origins=[self.ORIGIN])
            token = self.session()["session_token"]
            self.configure(expected_revision=self.config["revision"], **change)
            self.config = self.client.get(self.widget_path, headers=self.headers).json()
            self.assertEqual(self.ask(token).status_code, 401)
        self.config = self.configure(expected_revision=self.config["revision"], enabled=True, allowed_origins=[self.ORIGIN])
        token = self.session()["session_token"]
        revoked = self.client.post(self.widget_path + "/sessions/revoke", headers=self.headers)
        self.assertGreaterEqual(revoked.json()["revoked"], 1)
        self.assertEqual(self.ask(token).status_code, 401)
        token = self.session()["session_token"]
        self.sql(f"UPDATE memberships SET role='EDITOR' WHERE user_id='{self.user}' AND org_id='{self.org}'")
        self.assertEqual(self.ask(token).status_code, 401)
        self.assertEqual(self.open().status_code, 404)
        self.factory.create.assert_not_called()

    def test_expiry_and_bounded_rotating_renewal(self):
        opened = self.session()
        token = opened["session_token"]
        renewed = self.client.post("/api/v1/widget/session/refresh", headers={"Authorization": "Bearer " + token})
        self.assertEqual(renewed.status_code, 200, renewed.text)
        self.assertEqual(renewed.json()["conversation_id"], opened["conversation_id"])
        self.assertEqual(self.ask(token).status_code, 401)  # rotated away
        fresh = renewed.json()["session_token"]
        self.sql("UPDATE widget_sessions SET renew_until=now()+interval '10 seconds', expires_at=now()+interval '5 seconds'")
        self.assertEqual(self.client.post("/api/v1/widget/session/refresh",
                                          headers={"Authorization": "Bearer " + fresh}).status_code, 401)
        self.sql("UPDATE widget_sessions SET expires_at=now()-interval '1 second'")
        self.assertEqual(self.ask(fresh).status_code, 401)
        self.factory.create.assert_not_called()

    def test_guest_sessions_cannot_reach_other_conversations_or_tenants(self):
        first, second = self.session(), self.session()
        self.assertNotEqual(first["conversation_id"], second["conversation_id"])
        self.assertEqual(self.ask(first["session_token"]).status_code, 200)
        # Same client_message_id in another session is a different request, never a replay.
        self.assertEqual(self.ask(second["session_token"]).json()["conversation_id"], second["conversation_id"])
        _, token, org, _ = self.account("foreign-widget")
        foreign = self.client.get(self.widget_path.replace(self.org, org), headers={"Authorization": "Bearer " + token})
        self.assertEqual(foreign.status_code, 404)
        self.assertEqual(self.client.patch(self.widget_path, headers={"Authorization": "Bearer " + token},
                                           json={"expected_revision": 1, "enabled": False}).status_code, 404)

    def test_rate_limits_turn_cap_and_fail_closed_controls(self):
        self.settings.WIDGET_SESSION_RATE_PER_IP = 2
        self.assertEqual(self.open().status_code, 201)
        self.assertEqual(self.open().status_code, 201)
        limited = self.open()
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers["Retry-After"], "60")
        self.settings.WIDGET_SESSION_RATE_PER_IP = 100
        token = self.session()["session_token"]
        self.settings.WIDGET_MAX_TURNS_PER_SESSION = 1
        self.assertEqual(self.ask(token, "a").status_code, 200)
        self.assertEqual(self.ask(token, "b").status_code, 429)
        with patch.object(QuotaRedis, "hit", side_effect=ConnectionError("private redis password")):
            failed = self.open()
        self.assertEqual(failed.status_code, 503)
        self.assertNotIn("private redis", failed.text)
        self.settings.USAGE_ENFORCEMENT_ENABLED = False
        self.assertEqual(self.open().status_code, 503)
        self.assertEqual(self.ask(token, "c").status_code, 503)

    def test_embed_origin_and_admin_roles(self):
        self.settings.WIDGET_EMBED_ORIGINS = ["https://embed.example.com"]
        self.assertEqual(self.open().status_code, 403)
        ok = self.client.post("/api/v1/widget/session", headers={"Origin": "https://embed.example.com"},
                              json={"widget_id": self.config["public_id"], "parent_origin": self.ORIGIN})
        self.assertEqual(ok.status_code, 201, ok.text)
        self.settings.WIDGET_EMBED_ORIGINS = []
        user, token, _, _ = self.account("widget-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        self.assertEqual(self.client.get(self.widget_path, headers={"Authorization": "Bearer " + token}).status_code, 403)
        stale = self.client.patch(self.widget_path, headers=self.headers, json={"expected_revision": 99, "enabled": False})
        self.assertEqual(stale.status_code, 409)
        draft = self.create_assistant(published=False)
        enable = self.client.patch(f"{self.assistants_path}/{draft['id']}/widget", headers=self.headers,
                                   json={"expected_revision": 0, "enabled": True, "allowed_origins": [self.ORIGIN]})
        self.assertEqual(enable.status_code, 422)

    def test_config_change_during_generation_is_not_persisted(self):
        token = self.session()["session_token"]
        async def changed(*args, **kwargs):
            self.sql("UPDATE widget_configs SET revision=revision+1")
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect = changed
        response = self.ask(token)
        self.assertIn(response.status_code, (401, 409), response.text)
        self.assertNotIn("Friday", response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")


@unittest.skipUnless(os.getenv("MR29_INTEGRATION") == "1", "requires disposable PostgreSQL")
class WidgetMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_models_and_widget_data_guard(self):
        self.migrate(command.downgrade, "0015")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)  # models match the migration exactly
        self.assertEqual(self.sql("SELECT relrowsecurity FROM pg_class WHERE relname='widget_sessions'"), "t")
        self.sql("INSERT INTO organizations(id,name,slug) VALUES ('00000000-0000-4000-8000-0000000000a1','W','w-guard')")
        self.sql("INSERT INTO users(id,email,password_hash) VALUES ('00000000-0000-4000-8000-0000000000a2','w@example.test','x')")
        self.sql("INSERT INTO knowledge_bases(id,org_id,public_id,name) VALUES ('00000000-0000-4000-8000-0000000000a3',"
                 "'00000000-0000-4000-8000-0000000000a1','wguard','KB')")
        self.sql("INSERT INTO assistants(id,org_id,kb_id,public_id,name,settings) VALUES ('00000000-0000-4000-8000-0000000000a4',"
                 "'00000000-0000-4000-8000-0000000000a1','00000000-0000-4000-8000-0000000000a3','WGuard','A','{}')")
        self.sql("INSERT INTO widget_configs(org_id,assistant_id,issuer_id,public_id,theme) VALUES ('00000000-0000-4000-8000-0000000000a1',"
                 "'00000000-0000-4000-8000-0000000000a4','00000000-0000-4000-8000-0000000000a2','w_guard','{}')")
        with self.assertRaisesRegex(Exception, "Refusing to discard widget"):
            self.migrate(command.downgrade, "0015")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(WidgetSchemaTests))
    suite.addTests(loader.loadTestsFromTestCase(WidgetMigrationTests))
    if os.getenv("MR29_INTEGRATION") == "1":
        suite.addTests(WidgetTests(name) for name, value in WidgetTests.__dict__.items()
                       if name.startswith("test_") and callable(value))
    return suite


if __name__ == "__main__":
    unittest.main()
