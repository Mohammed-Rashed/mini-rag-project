"""MR-31 org-wide conversation history and usage summary.

MR31_INTEGRATION=1 (with MR29_INTEGRATION=1 for the shared widget fixture) uses
disposable PostgreSQL/control Redis and deterministic models; schema tests run anywhere.
"""
import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from alembic import command
from fastapi import HTTPException
from sqlalchemy import text

from postgres_fixture import PostgresFixture
from services.history_service import HistoryService, public_sources

INTEGRATION = os.getenv("MR31_INTEGRATION") == "1" and os.getenv("MR29_INTEGRATION") == "1"


class HistorySchemaTests(unittest.TestCase):
    def test_sources_drop_excerpts_and_deduplicate(self):
        sources = [{"chunk_id": str(uuid4()), "text": "private excerpt", "file_name": "faq.pdf", "page": 2},
                   {"chunk_id": str(uuid4()), "text": "another", "file_name": "faq.pdf", "page": 2},
                   {"text": "x", "file_name": "hours.txt", "page": None}, {"text": "no name"}, "junk"]
        self.assertEqual(public_sources(sources), [{"file_name": "faq.pdf", "page": 2},
                                                   {"file_name": "hours.txt", "page": None}])
        self.assertEqual(public_sources(None), [])

    def test_filters_are_validated_before_any_query(self):
        tenant = SimpleNamespace(org_id=uuid4(), require=lambda *roles: None)
        service = HistoryService(None, tenant)  # a query would fail on the None session
        now = datetime.now(timezone.utc)
        for kwargs in ({"since": now, "until": now - timedelta(days=1)}, {"channel": "email"}):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(service.page(1, 20, **kwargs))
            self.assertEqual(caught.exception.status_code, 422)


if INTEGRATION:
    import test_widget
    Base = test_widget.WidgetTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class HistoryTests(Base):
    __unittest_skip__ = not INTEGRATION

    def setUp(self):
        super().setUp()
        from routes import history, playground
        self.client.app.include_router(playground.router)
        self.client.app.include_router(history.router)
        self.client.app.dependency_overrides[playground.get_settings] = lambda: self.settings
        self.history = f"/api/v1/organizations/{self.org}/history/conversations"

    def chats(self):
        widget = self.ask(self.session()["session_token"])
        self.assertEqual(widget.status_code, 200, widget.text)
        api = self.post()
        self.assertEqual(api.status_code, 200, api.text)
        play = self.client.post(f"/api/v1/organizations/{self.org}/playground/chat",
            headers={**self.headers, "Idempotency-Key": "history-1"},
            json={"assistant_id": self.assistant["id"], "message": "Dashboard question?"})
        self.assertEqual(play.status_code, 200, play.text)
        return widget.json(), api.json(), play.json()

    def get(self, path="", headers=None, **params):
        return self.client.get(self.history + path, headers=headers or self.headers, params=params)

    def test_owner_sees_every_channel_with_filters_and_no_excerpts(self):
        widget, api, play = self.chats()
        listed = self.get()
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.headers["cache-control"], "no-store")
        body = listed.json()
        self.assertEqual(body["total"], 3)
        items = {item["channel"]: item for item in body["items"]}
        self.assertEqual(set(items), {"dashboard", "api", "widget"})
        self.assertEqual(items["widget"]["source"], self.ORIGIN)
        self.assertEqual(items["widget"]["actor_kind"], "VISITOR")
        self.assertEqual(items["api"]["source"], self.key["name"])
        self.assertEqual(items["api"]["actor_kind"], "EXTERNAL")
        self.assertEqual(items["dashboard"]["actor_id"], str(self.user))
        self.assertEqual(items["dashboard"]["preview"], "Dashboard question?")
        self.assertEqual({i["message_count"] for i in body["items"]}, {2})
        self.assertEqual(items["widget"]["assistant_name"], self.assistant["name"])
        self.assertEqual(self.get(channel="widget").json()["total"], 1)
        self.assertEqual(self.get(assistant_id=str(uuid4())).json()["total"], 0)
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        self.assertEqual(self.get(since=future).json()["total"], 0)
        self.assertEqual(self.get(until=future).json()["total"], 3)
        self.assertEqual(self.get(channel="email").status_code, 422)
        self.assertEqual(self.get(since=future, until=datetime.now(timezone.utc).isoformat()).status_code, 422)
        detail = self.get("/" + widget["conversation_id"])
        self.assertEqual(detail.status_code, 200, detail.text)
        messages = detail.json()["messages"]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertTrue(messages[1]["sources"])
        for source in messages[1]["sources"]:
            self.assertEqual(set(source), {"file_name", "page"})
        stored = self.sql("SELECT sources::text FROM messages WHERE role='assistant' AND conversation_id='"
                          + widget["conversation_id"] + "'")
        self.assertIn('"text"', stored)  # excerpts exist in storage but never leave this API
        page = self.get("/" + widget["conversation_id"], page_size=1).json()
        self.assertTrue(page["has_more"])
        self.assertEqual(page["next_after"], 1)

    def test_roles_tenants_and_database_policy(self):
        widget, _, _ = self.chats()
        user, token, _, _ = self.account("history-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        editor = {"Authorization": "Bearer " + token}
        self.assertEqual(self.get(headers=editor).status_code, 403)
        self.assertEqual(self.get("/" + widget["conversation_id"], headers=editor).status_code, 403)
        self.assertEqual(self.get("/" + str(uuid4())).status_code, 404)
        other = self.client.post("/api/v1/organizations", headers=self.headers,
                                 json={"name": "Other", "slug": "other-" + uuid4().hex[:8]})
        self.assertEqual(other.status_code, 201, other.text)
        foreign = f"/api/v1/organizations/{other.json()['id']}/history/conversations"
        self.assertEqual(self.client.get(foreign, headers=self.headers).json()["total"], 0)
        self.assertEqual(self.client.get(foreign + "/" + widget["conversation_id"], headers=self.headers).status_code, 404)

        async def as_tenant(org, reader, statement):
            async with self.sessions.begin() as session:
                await session.execute(text("SET LOCAL ROLE mini_rag_tenant"))
                await session.execute(text("SELECT set_config('mini_rag.org_id', :o, true)"), {"o": org})
                if reader:
                    await session.execute(text("SELECT set_config('mini_rag.history_reader', 'on', true)"))
                result = await session.execute(text(statement))
                return result.scalar() if result.returns_rows else result.rowcount
        count = "SELECT count(*) FROM conversations"
        self.assertEqual(self.client.portal.call(as_tenant, self.org, False, count), 0)
        self.assertEqual(self.client.portal.call(as_tenant, self.org, True, count), 3)
        self.assertEqual(self.client.portal.call(as_tenant, self.org, True, "SELECT count(*) FROM messages"), 6)
        self.assertEqual(self.client.portal.call(as_tenant, other.json()["id"], True, count), 0)
        # The reader policy is SELECT-only: it never widens updates.
        self.assertEqual(self.client.portal.call(as_tenant, self.org, True, "UPDATE conversations SET channel='x'"), 0)
        self.assertEqual(self.sql("SELECT count(*) FROM conversations WHERE channel='x'"), "0")

    def test_usage_summary_separates_reported_tokens_and_estimates(self):
        self.chats()
        path = f"/api/v1/organizations/{self.org}/usage/summary"
        response = self.client.get(path, headers=self.headers, params={"days": 7})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        self.assertTrue(body["cost_is_estimate"])
        self.assertTrue(body["policy"]["enabled"])
        self.assertEqual(body["policy"]["pricing_version"], self.limits["pricing"]["version"])
        self.assertGreaterEqual(body["current_period"]["admitted_operations"], 3)
        self.assertEqual(len(body["daily"]), 7)
        today = body["daily"][-1]
        self.assertEqual(today["date"], datetime.now(timezone.utc).date().isoformat())
        self.assertGreaterEqual(today["operations"], 3)
        self.assertGreater(today["reported_tokens"], 0)
        self.assertGreaterEqual(today["accounted_tokens"], today["reported_tokens"])
        self.assertGreater(today["estimated_cost_micro"], 0)
        sources = {s["source"]: s for s in body["sources"]}
        self.assertTrue({"widget-chat", "api-chat", "playground-chat"} <= set(sources), sources)
        self.assertEqual(sum(s["operations"] for s in body["sources"]), sum(d["operations"] for d in body["daily"]))
        self.assertEqual(self.client.get(path, headers=self.headers, params={"days": 0}).status_code, 422)
        self.assertEqual(self.client.get(path, headers=self.headers, params={"days": 91}).status_code, 422)
        user, token, _, _ = self.account("usage-viewer")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','VIEWER')")
        self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer " + token}).status_code, 403)


@unittest.skipUnless(os.getenv("MR31_INTEGRATION") == "1", "requires disposable PostgreSQL")
class HistoryMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_and_policy(self):
        self.migrate(command.downgrade, "0016")
        self.assertEqual(self.sql("SELECT count(*) FROM pg_policies WHERE policyname='history_reader'"), "0")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.assertEqual(self.sql("SELECT cmd FROM pg_policies WHERE tablename='conversations' AND policyname='history_reader'"),
                         "SELECT")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(HistorySchemaTests))
    suite.addTests(loader.loadTestsFromTestCase(HistoryMigrationTests))
    if INTEGRATION:
        suite.addTests(HistoryTests(name) for name, value in HistoryTests.__dict__.items()
                       if name.startswith("test_") and callable(value))
    return suite


if __name__ == "__main__":
    unittest.main()
