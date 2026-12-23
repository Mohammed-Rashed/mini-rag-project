"""MR20_INTEGRATION=1 tests assistant routes, row locks and actual PostgreSQL RLS."""
import asyncio
import os
import unittest
from uuid import UUID, uuid4
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from db.tenant import bind_tenant
from postgres_fixture import PostgresFixture, migration_head
from routes import assistants
from routes.schemes.assistants import CreateAssistant, UpdateAssistant
from services.assistant_settings import AssistantSettings
from services.auth import Role, TenantContext
from test_documents import DocumentFixture


class AssistantSchemaTests(unittest.TestCase):
    def test_defaults_and_bounded_private_configuration(self):
        self.assertEqual(AssistantSettings().top_k, 3)
        for settings in ({"top_k": True}, {"top_k": 101}, {"score_threshold": float("nan")},
                         {"fallback": " "}, {"fallback": "x" * 501}, {"language": "other"},
                         {"system_prompt": "unexpected"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                AssistantSettings(**settings)

    def test_update_requires_revision_and_explicit_non_null_changes(self):
        for value in ({}, {"name": "new"}, {"expected_revision": True, "name": "new"},
                      {"expected_revision": 1}, {"expected_revision": 1, "kb_id": None},
                      {"expected_revision": 1, "settings": {"tone": None}},
                      {"expected_revision": 1, "public_id": "immutable"}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                UpdateAssistant(**value)
        patch = UpdateAssistant(expected_revision=1, settings={"score_threshold": None})
        self.assertEqual(patch.settings.model_dump(exclude_unset=True), {"score_threshold": None})
        with self.assertRaises(ValueError):
            CreateAssistant(kb_id=uuid4(), public_id="bad/id", name="test")

    def test_update_accepts_every_setting_a_read_returns(self):
        # The dashboard sends all of an assistant's settings back when it saves.
        full = AssistantSettings(handoff=True, handoff_topics=["refund"], handoff_phrases=["cancel plan"]).model_dump()
        self.assertEqual(UpdateAssistant(expected_revision=1, settings=full).settings.model_dump(exclude_unset=True), full)
        for settings in ({"handoff": None}, {"handoff": "yes"}, {"handoff_topics": ["billing"]}, {"handoff_phrases": ["x"]},
                         {"answer_cache": None}, {"system_prompt": "unexpected"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                UpdateAssistant(expected_revision=1, settings=settings)


@unittest.skipUnless(os.getenv("MR20_INTEGRATION") == "1", "requires disposable PostgreSQL")
class AssistantApiTests(DocumentFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client.app.include_router(assistants.router)
        self.headers = {"Authorization": "Bearer " + self.token}
        self.path = f"/api/v1/organizations/{self.org}/assistants"

    def create(self, **changes):
        payload = {"public_id": "Support" + uuid4().hex, "name": "Support", "kb_id": self.kb}
        payload.update(changes)
        response = self.client.post(self.path, headers=self.headers, json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def patch(self, value, **changes):
        return self.client.patch(self.path + "/" + value["id"], headers=self.headers,
            json={"expected_revision": value["revision"], **changes})

    def test_saving_all_settings_and_turning_on_handoff_later(self):
        value = self.create()
        same = self.patch(value, settings=value["settings"])
        self.assertEqual((same.status_code, same.json().get("revision")), (200, value["revision"]), same.text)
        wanted = {**value["settings"], "handoff": True, "handoff_topics": ["complaint"], "handoff_phrases": [" cancel  plan "]}
        saved = self.patch(value, settings=wanted)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["settings"], {**wanted, "handoff_phrases": ["cancel plan"]})
        partial = self.patch(saved.json(), settings={"tone": "friendly"}).json()["settings"]
        self.assertEqual(partial, {**saved.json()["settings"], "tone": "friendly"})

    def test_crud_publish_revision_partial_settings_and_archive(self):
        value = self.create(settings={"language": "ar", "top_k": 7, "score_threshold": .5})
        self.assertEqual((value["status"], value["revision"]), ("DRAFT", 1))
        path = self.path + "/" + value["id"]
        result = self.patch(value, settings={"tone": "friendly", "score_threshold": None})
        self.assertEqual(result.status_code, 200, result.text)
        value = result.json()
        self.assertEqual(value["settings"]["language"], "ar")
        self.assertEqual(value["settings"]["top_k"], 7)
        self.assertIsNone(value["settings"]["score_threshold"])
        value = self.patch(value, status="PUBLISHED").json()
        self.assertEqual((value["revision"], value["status"]), (3, "PUBLISHED"))
        self.assertEqual(self.patch(value, status="PUBLISHED").json()["revision"], 3)
        value = self.patch(value, name="Edited").json()
        self.assertEqual((value["revision"], value["status"]), (4, "DRAFT"))
        stale = self.client.patch(path, headers=self.headers, json={"expected_revision": 3, "name": "stale"})
        self.assertEqual(stale.status_code, 409, stale.text)
        listed = self.client.get(self.path, headers=self.headers, params={"status":"DRAFT", "kb_id":self.kb}).json()
        self.assertEqual(listed["items"], [value])
        self.assertEqual(self.client.delete(path, headers=self.headers, params={"expected_revision":3}).status_code, 409)
        self.assertEqual(self.client.delete(path, headers=self.headers, params={"expected_revision":4}).status_code, 204)
        self.assertEqual(self.client.get(path, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()["items"], [])
        self.assertEqual(self.sql(f"SELECT status||':'||revision FROM assistants WHERE id='{value['id']}'"), "ARCHIVED:5")

    def test_cross_tenant_kb_scope_and_global_public_id_conflict(self):
        value = self.create(public_id="GloballyUnique")
        _, token, other_org, other_kb = self.account("other")
        other_path = f"/api/v1/organizations/{other_org}/assistants"
        headers = {"Authorization":"Bearer " + token}
        self.assertEqual(self.client.get(self.path, headers=headers).status_code, 404)
        self.assertEqual(self.client.get(other_path + "/" + value["id"], headers=headers).status_code, 404)
        for kb in (str(uuid4()), other_kb):
            result = self.client.post(self.path, headers=self.headers,
                json={"public_id":"Other", "name":"Other", "kb_id":kb})
            self.assertEqual(result.status_code, 404, result.text)
            self.assertEqual(self.patch(value, kb_id=kb).status_code, 404)
        duplicate = self.client.post(other_path, headers=headers,
            json={"public_id":"GloballyUnique", "name":"Other", "kb_id":other_kb})
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        self.assertNotIn(self.org, duplicate.text)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()["items"], [value])

    def test_roles_revocation_and_authentication(self):
        value = self.create()
        reader, token, _, _ = self.account("reader")
        member_path = f"/api/v1/organizations/{self.org}/members/{reader}"
        path = self.path + "/" + value["id"]
        self.assertEqual(self.client.get(path).status_code, 401)
        for role in ("VIEWER", "EDITOR", "ADMIN"):
            self.assertEqual(self.client.put(member_path, headers=self.headers, json={"role":role}).status_code, 204)
            headers = {"Authorization":"Bearer " + token}
            self.assertEqual(self.client.get(path, headers=headers).status_code, 200)
            result = self.client.patch(path, headers=headers, json={"expected_revision":1, "status":"PUBLISHED"})
            self.assertEqual(result.status_code, 200 if role == "ADMIN" else 403, result.text)
            if role == "VIEWER":
                self.assertEqual(self.client.patch(path, headers=headers, json={"expected_revision":1, "name":"No"}).status_code, 403)
            if role == "EDITOR":
                self.assertEqual(self.client.delete(path, headers=headers, params={"expected_revision":1}).status_code, 403)
                created = self.client.post(self.path, headers=headers,
                    json={"public_id":"EditorSupport", "name":"Editor", "kb_id":self.kb})
                self.assertEqual(created.status_code, 201, created.text)
                edited = self.client.patch(self.path + "/" + created.json()["id"], headers=headers,
                    json={"expected_revision":1, "name":"Editor changed"})
                self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.client.delete(member_path, headers=self.headers).status_code, 204)
        self.assertEqual(self.client.get(path, headers=headers).status_code, 404)

    def test_archived_kb_and_read_only_gate(self):
        value = self.create()
        self.client.app.state.migration_read_only = True
        self.assertEqual(self.patch(value, name="Paused").status_code, 503)
        self.assertEqual(self.client.get(self.path, headers=self.headers).status_code, 200)
        self.client.app.state.migration_read_only = False
        result = self.client.delete(f"/api/v1/organizations/{self.org}/knowledge-bases/{self.kb}", headers=self.headers)
        self.assertEqual(result.status_code, 204, result.text)
        self.assertEqual(self.client.get(self.path + "/" + value["id"], headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()["items"], [])
        self.assertEqual(self.patch(value, status="PUBLISHED").status_code, 404)

    def test_concurrent_revision_updates_have_one_winner(self):
        value = self.create()
        async def concurrent():
            return await asyncio.gather(*(asyncio.to_thread(self.patch, value, name=name) for name in ("One", "Two")))
        results = asyncio.run(concurrent())
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        stored = self.client.get(self.path + "/" + value["id"], headers=self.headers).json()
        self.assertEqual(stored["revision"], 2)

    def test_rebind_pagination_and_invalid_payloads(self):
        first = self.create()
        self.create()
        page = self.client.get(self.path, headers=self.headers, params={"page_size":1}).json()
        self.assertEqual(page["total_pages"], 2)
        self.assertEqual(len(page["items"]), 1)
        sibling = self.client.post(f"/api/v1/organizations/{self.org}/knowledge-bases", headers=self.headers,
            json={"public_id":"Sibling", "name":"Sibling"})
        self.assertEqual(sibling.status_code, 201, sibling.text)
        rebound = self.patch(first, kb_id=sibling.json()["id"])
        self.assertEqual(rebound.status_code, 200, rebound.text)
        self.assertEqual(rebound.json()["kb_id"], sibling.json()["id"])
        for body in ({"expected_revision":2, "org_id":str(uuid4())},
                     {"expected_revision":2, "status":"ARCHIVED"},
                     {"expected_revision":2, "settings":{"top_k":False}},
                     {"expected_revision":2, "settings":{"fallback":"\u0000"}}):
            response = self.client.patch(self.path + "/" + first["id"], headers=self.headers, json=body)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json(), {"detail":"Invalid request"})

    def test_rls_and_composite_foreign_key_under_restricted_role(self):
        self.create()
        _, _, other_org, other_kb = self.account("rls-other")
        async def check():
            sessions = self.client.app.state.postgres_sessions
            tenant = TenantContext(UUID(self.user), UUID(self.org), Role.OWNER)
            async with sessions() as session:
                await bind_tenant(session, tenant)
                count = await session.scalar(text("SELECT count(*) FROM assistants WHERE org_id=:other"), {"other":UUID(other_org)})
                self.assertEqual(count, 0)
            for org, kb in ((other_org, other_kb), (self.org, other_kb)):
                async with sessions() as session:
                    await bind_tenant(session, tenant)
                    with self.assertRaises(DBAPIError):
                        await session.execute(text("INSERT INTO assistants(org_id,kb_id,public_id,name,settings) "
                            "VALUES (:org,:kb,:public,'Bad','{}')"), {"org":UUID(org), "kb":UUID(kb), "public":uuid4().hex})
                    await session.rollback()
            async with sessions() as session:
                with self.assertRaises(DBAPIError):
                    await session.execute(text("SELECT * FROM assistants"))
        self.client.portal.call(check)


@unittest.skipUnless(os.getenv("MR20_INTEGRATION") == "1", "requires disposable PostgreSQL")
class AssistantMigrationTests(PostgresFixture, unittest.TestCase):
    def test_empty_round_trip_and_nonempty_downgrade_guard(self):
        self.migrate(command.downgrade, "0011")
        self.migrate(command.upgrade, "head")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
        kb = self.sql("INSERT INTO knowledge_bases(org_id,public_id,name) "
            "VALUES ('00000000-0000-4000-8000-000000000001','AssistantMigration','Test') RETURNING id")
        self.sql(f"INSERT INTO assistants(org_id,kb_id,public_id,name,settings) VALUES "
                 f"('00000000-0000-4000-8000-000000000001','{kb}','MigrationAssistant','Test','{{}}')")
        with self.assertRaises(Exception):
            self.migrate(command.downgrade, "0011")
        self.assertEqual(self.sql("SELECT count(*) FROM assistants"), "1")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())


if __name__ == "__main__":
    unittest.main()
