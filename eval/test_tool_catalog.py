"""EXT01_INTEGRATION=1: EXT-01.3.A catalog/grants/preview on disposable PostgreSQL and Redis.

No external HTTP or model calls: the pinned reader is replaced at its boundary; its network
protections are covered by test_tool_contract/test_read_tool_http with real HTTP parsing.
"""
import copy
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

from alembic import command

from postgres_fixture import PostgresFixture
from routes import tools
from services.quota_service import QuotaError
from services.read_tool_http import JsonReader
from test_tool_contract import CATALOG, CATALOG_UPSTREAM, HOURS
import test_usage as usage_fixture

HOURS_UPSTREAM = {"branch": {"label": "North"}, "status": {"open": True}, "schedule": {"days": ["Sat"]}}


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class ToolCatalogTests(usage_fixture.UsageTests):
    __unittest_skip__ = False

    def setUp(self):
        if getattr(self, "dsn", None):
            self.sql("TRUNCATE org_tools CASCADE")  # the shared fixture's cleanup predates org-owned tools
        super().setUp()
        self.settings.READ_TOOL_ENABLED = True
        self.settings.READ_TOOL_ALLOWED_HOSTS = ["catalog.example.test", "branches.example.test"]
        self.settings.READ_TOOL_CREDENTIALS_FILE = None
        self.settings.READ_TOOL_COST_MICRO = 17
        self.client.app.include_router(tools.router)
        self.client.app.dependency_overrides[tools.get_settings] = lambda: self.settings
        self.base = f"/api/v1/organizations/{self.org}"
        self.upstream = {"https://catalog.example.test/v2/items": CATALOG_UPSTREAM,
                         "https://branches.example.test/public/opening-hours": HOURS_UPSTREAM}

        async def fake_read(reader, definition, settings, secret, query=()):
            return copy.deepcopy(self.upstream[definition.url])
        self.reader = AsyncMock(side_effect=fake_read)
        mocked = patch.object(JsonReader, "read", autospec=True, side_effect=fake_read)
        self.reader = mocked.start()
        self.addCleanup(mocked.stop)
        self.catalog = self.create("catalog_lookup", CATALOG)
        self.hours = self.create("branch_hours", HOURS)

    def create(self, name, definition, *, token=None, enabled=True, status=201):
        response = self.client.post(self.base + "/tools", headers=self.auth(token),
                                    json={"name": name, "description": "Synthetic public " + name,
                                          "enabled": enabled, "definition": definition})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def auth(self, token=None):
        return {"Authorization": "Bearer " + (token or self.token)}

    def grant(self, assistant, tool, token=None):
        return self.client.put(f"{self.base}/assistants/{assistant}/tool-grants/{tool}", headers=self.auth(token))

    def preview(self, tool, key="preview", arguments=None, assistant=None, token=None):
        body = {"arguments": arguments if arguments is not None else {"search": "lamp"}}
        if assistant:
            body["assistant_id"] = assistant
        return self.client.post(f"{self.base}/tools/{tool}/preview", json=body,
                                headers={**self.auth(token), "Idempotency-Key": key})

    def events(self):
        return self.sql("SELECT string_agg(kind||':'||status||':'||estimated_cost_micro, ',' ORDER BY created_at) FROM usage_events")

    def test_two_contracts_multiple_grants_reuse_and_projection(self):
        self.assertEqual((self.catalog["destination"], self.catalog["revision"]), ("approved", 1))
        self.assertEqual(self.hours["input_schema"]["required"], ["branch_code"])
        second = self.create_assistant()
        for assistant, tool in ((self.assistant["id"], self.catalog), (self.assistant["id"], self.hours),
                                (second["id"], self.catalog)):
            self.assertEqual(self.grant(assistant, tool["id"]).status_code, 201)
        self.assertEqual(self.grant(second["id"], self.catalog["id"]).status_code, 200)  # idempotent re-grant
        listed = self.client.get(f"{self.base}/assistants/{self.assistant['id']}/tool-grants", headers=self.auth()).json()
        self.assertEqual([item["tool"]["name"] for item in listed["items"]], ["branch_hours", "catalog_lookup"])
        listing = self.client.get(self.base + "/tools", headers=self.auth()).json()
        self.assertEqual((listing["total"], listing["total_pages"]), (2, 1))

        response = self.preview(self.catalog["id"], "p1", assistant=self.assistant["id"])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["result"]["total"], 3)
        self.assertEqual(len(body["result"]["items"]), 2)
        self.assertEqual(body["truncated"], ["items", "items.title"])
        self.assertNotIn("debug_token", response.text)
        self.assertEqual(self.reader.call_args.args[4], [("format", "json"), ("q", "lamp"), ("limit", "5")])
        hours = self.preview(self.hours["id"], "p2", {"branch_code": 7}, assistant=self.assistant["id"])
        self.assertEqual(hours.json()["result"], {"branch": "North", "open_now": True, "days": ["Sat"], "note": None})
        self.assertEqual(self.preview(self.hours["id"], "p3", {"branch_code": 7}, assistant=second["id"]).status_code, 404)
        self.assertEqual(self.preview(self.catalog["id"], "p4", assistant=second["id"]).status_code, 200)
        self.factory.create.assert_not_called()  # previews never call a model
        self.assertEqual(self.events(), "tool:SUCCEEDED:17,tool:SUCCEEDED:17,tool:SUCCEEDED:17")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_replay_payload_conflict_and_invalid_arguments_are_not_charged(self):
        first = self.preview(self.catalog["id"], "same")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self.preview(self.catalog["id"], "same").json(), first.json())
        self.assertEqual(self.reader.call_count, 1)
        self.assertEqual(self.preview(self.catalog["id"], "same", {"search": "desk"}).status_code, 409)
        for arguments in ({}, {"search": "x"}, {"search": "lamp", "limit": 99}, {"search": "lamp", "url": "https://evil.test"},
                          {"search": "lamp", "sort": "cost"}):
            self.assertEqual(self.preview(self.catalog["id"], "bad-" + str(len(arguments)) + str(arguments.get("limit")),
                                          arguments).status_code, 422)
        self.assertEqual(self.reader.call_count, 1)
        self.assertEqual(self.events(), "tool:SUCCEEDED:17")

    def test_failures_are_metered_once_with_safe_errors(self):
        self.upstream["https://catalog.example.test/v2/items"] = {"unexpected": "shape"}
        drift = self.preview(self.catalog["id"], "drift")
        self.assertEqual((drift.status_code, drift.json()["error"]["code"]), (502, "tool_schema_mismatch"))
        self.reader.side_effect = QuotaError(504, "tool_timeout")
        timeout = self.preview(self.catalog["id"], "timeout")
        self.assertEqual((timeout.status_code, timeout.json()["error"]["code"]), (504, "tool_timeout"))
        self.assertEqual(self.preview(self.catalog["id"], "timeout").status_code, 504)  # replayed, not retried
        self.assertEqual(self.reader.call_count, 2)
        self.assertEqual(self.events(), "tool:FAILED:17,tool:FAILED:17")
        self.assertNotIn("unexpected", drift.text)

    def test_roles_tenants_flags_and_destination_approval(self):
        user, editor, _, _ = self.account("tool-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        self.create("editor_tool", HOURS, token=editor, status=403)
        self.assertEqual(self.client.get(self.base + "/tools", headers=self.auth(editor)).status_code, 403)
        self.assertEqual(self.preview(self.catalog["id"], "editor", token=editor).status_code, 403)
        self.assertEqual(self.grant(self.assistant["id"], self.catalog["id"], token=editor).status_code, 403)
        _, foreign, foreign_org, kb = self.account("tool-foreign")
        self.assertEqual(self.client.get(f"{self.base}/tools/{self.catalog['id']}", headers=self.auth(foreign)).status_code, 404)
        own = self.client.post(f"/api/v1/organizations/{foreign_org}/tools", headers=self.auth(foreign),
                               json={"name": "catalog_lookup", "description": "Same name, other org", "definition": HOURS})
        self.assertEqual(own.status_code, 201, own.text)  # names are unique per organization only
        other = f"/api/v1/organizations/{foreign_org}"
        self.assertEqual(self.client.get(f"{other}/tools/{self.catalog['id']}", headers=self.auth(foreign)).status_code, 404)
        self.assertEqual(self.client.put(f"{other}/assistants/{self.assistant['id']}/tool-grants/{own.json()['id']}",
                                         headers=self.auth(foreign)).status_code, 404)
        self.assertEqual(self.grant(self.assistant["id"], own.json()["id"]).status_code, 404)  # foreign tool id
        self.assertEqual(self.sql("SELECT count(*) FROM assistant_tool_grants"), "0")

        self.settings.READ_TOOL_ENABLED = False
        self.assertEqual(self.preview(self.catalog["id"], "off").status_code, 503)
        self.settings.READ_TOOL_ENABLED = True
        self.settings.USAGE_ENFORCEMENT_ENABLED = False
        self.assertEqual(self.preview(self.catalog["id"], "no-ledger").status_code, 503)
        self.settings.USAGE_ENFORCEMENT_ENABLED = True
        pending = self.create("new_destination", {**HOURS, "url": "https://unapproved.example.test/x"})
        self.assertEqual(pending["destination"], "pending_approval")
        self.assertEqual(self.preview(pending["id"], "pending", {"branch_code": 1}).status_code, 403)
        self.set_policy(max_request_cost_micro=1)
        self.assertEqual(self.preview(self.catalog["id"], "budget").status_code, 429)
        self.reader.assert_not_called()
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"), "0")

    def test_updates_disable_revoke_and_replay_revalidation(self):
        self.assertEqual(self.grant(self.assistant["id"], self.catalog["id"]).status_code, 201)
        self.assertEqual(self.preview(self.catalog["id"], "before", assistant=self.assistant["id"]).status_code, 200)
        path = f"{self.base}/tools/{self.catalog['id']}"
        stale = self.client.patch(path, headers=self.auth(), json={"expected_revision": 2, "description": "x"})
        self.assertEqual((stale.status_code, stale.json()["error"]["code"]), (409, "tool_revision_changed"))
        bad = self.client.patch(path, headers=self.auth(), json={"expected_revision": 1, "definition": {**CATALOG, "url": "http://x.test"}})
        self.assertEqual((bad.status_code, bad.json()["error"]["code"]), (422, "tool_definition_invalid"))
        changed = self.client.patch(path, headers=self.auth(), json={"expected_revision": 1, "description": "Updated"})
        self.assertEqual(changed.json()["revision"], 2)
        self.assertEqual(self.client.patch(path, headers=self.auth(), json={"expected_revision": 2, "description": "Updated"}).json()["revision"], 2)
        replay = self.preview(self.catalog["id"], "before", assistant=self.assistant["id"])
        self.assertEqual((replay.status_code, replay.json()["error"]["code"]), (409, "replay_context_changed"))
        renamed = self.client.patch(path, headers=self.auth(), json={"expected_revision": 2, "name": "branch_hours"})
        self.assertEqual((renamed.status_code, renamed.json()["error"]["code"]), (409, "tool_name_taken"))
        disabled = self.client.patch(path, headers=self.auth(), json={"expected_revision": 2, "enabled": False})
        self.assertEqual(disabled.json()["revision"], 3)
        self.assertEqual(self.preview(self.catalog["id"], "disabled", assistant=self.assistant["id"]).status_code, 503)
        self.client.patch(path, headers=self.auth(), json={"expected_revision": 3, "enabled": True})
        revoke = f"{self.base}/assistants/{self.assistant['id']}/tool-grants/{self.catalog['id']}"
        self.assertEqual(self.client.delete(revoke, headers=self.auth()).status_code, 204)
        self.assertEqual(self.client.delete(revoke, headers=self.auth()).status_code, 404)
        self.assertEqual(self.preview(self.catalog["id"], "revoked", assistant=self.assistant["id"]).status_code, 404)
        self.assertEqual(self.reader.call_count, 1)

    def test_revocation_or_org_removal_during_the_call_is_not_stored(self):
        self.grant(self.assistant["id"], self.catalog["id"])
        revoke = f"{self.base}/assistants/{self.assistant['id']}/tool-grants/{self.catalog['id']}"

        async def revoke_mid_call(reader, definition, settings, secret, query=()):
            self.sql(f"DELETE FROM assistant_tool_grants WHERE tool_id='{self.catalog['id']}'")
            return copy.deepcopy(CATALOG_UPSTREAM)
        self.reader.side_effect = revoke_mid_call
        late = self.preview(self.catalog["id"], "late", assistant=self.assistant["id"])
        self.assertEqual((late.status_code, late.json()["error"]["code"]), (404, "tool_not_granted"))
        self.assertNotIn("Lamp", late.text)
        self.assertEqual(self.client.delete(revoke, headers=self.auth()).status_code, 404)

        async def remove_member(reader, definition, settings, secret, query=()):
            self.sql(f"UPDATE memberships SET role='VIEWER' WHERE org_id='{self.org}' AND user_id='{self.user}'")
            return copy.deepcopy(CATALOG_UPSTREAM)
        self.reader.side_effect = remove_member
        switched = self.preview(self.catalog["id"], "switched")
        self.assertIn(switched.status_code, (403, 404), switched.text)
        self.assertNotIn("Lamp", switched.text)
        self.assertEqual(self.sql("SELECT count(*) FROM idempotency_records WHERE state='SUCCEEDED' AND route='tool-preview'"), "0")
        self.assertEqual(self.events(), "tool:SUCCEEDED:17,tool:SUCCEEDED:17")  # the attempts happened and are charged

    def test_concurrent_creates_updates_and_grants_have_one_winner(self):
        def create(_):
            return self.client.post(self.base + "/tools", headers=self.auth(), json={
                "name": "race_tool", "description": "race", "definition": HOURS}).status_code
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sorted(pool.map(create, range(4))), [201, 409, 409, 409])
        path = f"{self.base}/tools/{self.hours['id']}"

        def update(index):
            return self.client.patch(path, headers=self.auth(), json={"expected_revision": 1, "description": f"v{index}"}).status_code
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sorted(pool.map(update, range(4))), [200, 409, 409, 409])
        self.assertEqual(self.sql(f"SELECT revision FROM org_tools WHERE id='{self.hours['id']}'"), "2")
        with ThreadPoolExecutor(4) as pool:
            codes = sorted(pool.map(lambda _: self.grant(self.assistant["id"], self.hours["id"]).status_code, range(4)))
        self.assertEqual(codes, [200, 200, 200, 201])
        self.assertEqual(self.sql("SELECT count(*) FROM assistant_tool_grants"), "1")


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION") == "1", "requires disposable PostgreSQL")
class ToolCatalogMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_metadata_and_populated_downgrade_guard(self):
        self.migrate(command.downgrade, "0019")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.assertEqual(self.sql("SELECT string_agg(tablename||':'||rowsecurity::text, ',' ORDER BY tablename) FROM pg_tables "
                                  "WHERE tablename IN ('org_tools','assistant_tool_grants')"),
                         "assistant_tool_grants:true,org_tools:true")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(ToolCatalogMigrationTests))
    for name in ToolCatalogTests.__dict__:
        if name.startswith("test_"):
            suite.addTest(ToolCatalogTests(name))
    return suite
