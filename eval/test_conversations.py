"""MR21_INTEGRATION=1: real SQL ownership, history, pagination and RLS."""
import asyncio
import os
import unittest
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID, uuid4

from alembic import command
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from postgres_fixture import PostgresFixture, migration_head
from routes import assistants, conversations
from services.auth import Role, TenantContext
from services.conversation_scope import ConversationScope, bind_conversation
from services.conversation_service import ConversationService
from test_documents import DocumentFixture


class ConversationScopeTests(unittest.TestCase):
    def test_server_scope_is_bounded_and_namespaced(self):
        scope = ConversationScope(uuid4(), "EXTERNAL", "customer-1", "store-1", "api")
        for change in ({"actor_kind":"SYSTEM"}, {"actor_id":""}, {"integration_id":"x" * 256},
                       {"channel":"\x00"}, {"org_id":"unverified"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(scope, **change)


@unittest.skipUnless(os.getenv("MR21_INTEGRATION") == "1", "requires disposable PostgreSQL")
class ConversationTests(DocumentFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client.app.include_router(assistants.router)
        self.client.app.include_router(conversations.router)
        self.settings = SimpleNamespace(RAG_HISTORY_MAX_MESSAGES=4, RAG_HISTORY_MAX_CHARS=40)
        self.client.app.dependency_overrides[conversations.get_settings] = lambda: self.settings
        self.headers = {"Authorization":"Bearer " + self.token}
        created = self.client.post(f"/api/v1/organizations/{self.org}/assistants", headers=self.headers,
            json={"kb_id":self.kb, "name":"Test", "public_id":"Conv" + uuid4().hex})
        self.assertEqual(created.status_code, 201, created.text)
        self.assistant = UUID(created.json()["id"])
        self.tenant = TenantContext(UUID(self.user), UUID(self.org), Role.OWNER)
        self.scope = ConversationScope.dashboard(self.tenant)
        self.sessions = self.client.app.state.postgres_sessions
        self.path = f"/api/v1/organizations/{self.org}/conversations"

    def call(self, operation):
        return self.client.portal.call(operation)

    def save(self, scope=None, tenant=None, *, failed=False):
        async def operation():
            async with self.sessions() as session:
                service = ConversationService(session, tenant or self.tenant, scope or self.scope, self.settings)
                value = await service.create(self.assistant)
                key = value.id
                await service.append_turn(key, self.assistant, "Old question", "Old answer", failed=failed)
                return key
        return self.call(operation)

    def test_pagination_history_bounds_failed_messages_and_no_public_writer(self):
        key = self.save()
        async def operation():
            async with self.sessions() as session:
                service = ConversationService(session, self.tenant, self.scope, self.settings)
                await service.append_turn(key, self.assistant, "new question", "new answer")
                await service.append_turn(key, self.assistant, "failed question", "failed reply", failed=True)
                self.settings.RAG_HISTORY_MAX_MESSAGES = 2
                self.settings.RAG_HISTORY_MAX_CHARS = 13
                history = await service.history(key, self.assistant)
                self.assertEqual([type(m) for m in history], [HumanMessage, AIMessage])
                self.assertEqual(sum(len(m.content) for m in history), 13)
                self.assertEqual(history[-1].content, "new answer")
                self.assertFalse(session.in_transaction())
                self.settings.RAG_HISTORY_MAX_MESSAGES = 0
                self.assertEqual(await service.history(key, self.assistant), [])
        self.call(operation)
        response = self.client.get(self.path + f"/{key}", headers=self.headers, params={"page_size":2})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual([m["sequence"] for m in response.json()["messages"]], [1, 2])
        self.assertTrue(response.json()["has_more"])
        page = self.client.get(self.path + f"/{key}", headers=self.headers, params={"after":2, "page_size":2}).json()
        self.assertEqual([m["sequence"] for m in page["messages"]], [3, 4])
        self.assertEqual(self.client.post(self.path, headers=self.headers, json={"history":[]}).status_code, 405)
        self.assertEqual(self.client.get(self.path + f"/{key}").status_code, 401)

    def test_same_org_different_user_cannot_read_even_as_admin(self):
        key = self.save()
        user, token, _, _ = self.account("other-actor")
        member_path = f"/api/v1/organizations/{self.org}/members/{user}"
        self.assertEqual(self.client.put(member_path, headers=self.headers, json={"role":"ADMIN"}).status_code, 204)
        headers = {"Authorization":"Bearer " + token}
        self.assertEqual(self.client.get(self.path + f"/{key}", headers=headers).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=headers).json()["items"], [])
        tenant = TenantContext(UUID(user), UUID(self.org), Role.ADMIN)
        other = self.save(ConversationScope.dashboard(tenant), tenant)
        self.assertEqual(self.client.get(self.path + f"/{other}", headers=self.headers).status_code, 404)
        result = self.client.get(self.path, headers=self.headers, params={"actor_id":user}).json()
        self.assertEqual([v["id"] for v in result["items"]], [str(key)])
        self.assertEqual(self.client.delete(member_path, headers=self.headers).status_code, 204)
        self.assertEqual(self.client.get(self.path + f"/{other}", headers=headers).status_code, 404)
        async def revoked():
            async with self.sessions() as session:
                service = ConversationService(session, tenant, ConversationScope.dashboard(tenant), self.settings)
                with self.assertRaises(HTTPException) as error:
                    await service.history(other, self.assistant)
                self.assertEqual(error.exception.status_code, 404)
        self.call(revoked)

    def test_integration_channel_actor_assistant_and_tenant_mismatch(self):
        scope = ConversationScope(UUID(self.org), "EXTERNAL", "customer-1", "shop-a", "api")
        key = self.save(scope)
        async def operation():
            for changed in (replace(scope, integration_id="shop-b"), replace(scope, channel="whatsapp"),
                            replace(scope, actor_id="customer-2")):
                async with self.sessions() as session:
                    service = ConversationService(session, self.tenant, changed, self.settings)
                    with self.assertRaises(HTTPException) as error:
                        await service.history(key, self.assistant)
                    self.assertEqual(error.exception.status_code, 404)
            async with self.sessions() as session:
                service = ConversationService(session, self.tenant, scope, self.settings)
                with self.assertRaises(HTTPException):
                    await service.history(key, uuid4())
        self.call(operation)
        _, token, org, _ = self.account("foreign")
        response = self.client.get(f"/api/v1/organizations/{org}/conversations/{key}",
                                  headers={"Authorization":"Bearer " + token})
        self.assertEqual(response.status_code, 404)
        # An external namespace cannot be selected through dashboard request parameters.
        self.assertEqual(self.client.get(self.path + f"/{key}", headers=self.headers).status_code, 404)

    def test_concurrent_turns_are_atomic_ordered_pairs(self):
        key = self.save()
        async def append(number):
            async with self.sessions() as session:
                service = ConversationService(session, self.tenant, self.scope, self.settings)
                await service.append_turn(key, self.assistant, f"q{number}", f"a{number}")
        async def operation():
            await asyncio.gather(append(1), append(2))
        self.call(operation)
        value = self.client.get(self.path + f"/{key}", headers=self.headers).json()
        self.assertEqual([m["sequence"] for m in value["messages"]], list(range(1, 7)))
        self.assertEqual([m["role"] for m in value["messages"]], ["user", "assistant"] * 3)
        for offset in (2, 4):
            self.assertEqual(value["messages"][offset]["text"][1:], value["messages"][offset+1]["text"][1:])

    def test_invalid_sources_and_inputs_do_not_append_partial_turns(self):
        key = self.save()
        async def operation():
            async with self.sessions() as session:
                service = ConversationService(session, self.tenant, self.scope, self.settings)
                for question, answer, sources in (("q", "\x00", []), ("q", "a", [{"role":"system"}]),
                    ("q", "a", [{"chunk_id":str(uuid4()), "text":"source", "file_name":"private/path.txt"}])):
                    with self.assertRaises(ValueError):
                        await service.append_turn(key, self.assistant, question, answer, sources=sources)
                refs = [{"chunk_id":str(uuid4()), "text":"Evidence", "file_name":"policy.txt", "page":1}]
                await service.append_turn(key, self.assistant, "q", "a", sources=refs)
        self.call(operation)
        result = self.client.get(self.path + f"/{key}", headers=self.headers).json()
        self.assertEqual(len(result["messages"]), 4)
        self.assertEqual(result["messages"][-1]["sources"][0]["file_name"], "policy.txt")

    def test_archived_assistant_or_kb_blocks_history(self):
        key = self.save()
        self.sql(f"UPDATE assistants SET status='ARCHIVED' WHERE id='{self.assistant}'")
        self.assertEqual(self.client.get(self.path + f"/{key}", headers=self.headers).status_code, 404)
        self.sql(f"UPDATE assistants SET status='DRAFT' WHERE id='{self.assistant}'")
        self.sql(f"UPDATE knowledge_bases SET status='ARCHIVED' WHERE id='{self.kb}'")
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()["items"], [])

    def test_rls_scope_reset_and_append_only_message_permissions(self):
        key = self.save()
        foreign_scope = ConversationScope(UUID(self.org), "EXTERNAL", "other", "shop", "api")
        other = self.save(foreign_scope)
        async def operation():
            async with self.sessions() as session:
                await bind_conversation(session, self.tenant, self.scope)
                self.assertEqual(await session.scalar(text("SELECT count(*) FROM conversations")), 1)
                self.assertEqual(await session.scalar(text("SELECT count(*) FROM messages")), 2)
                with self.assertRaises(DBAPIError):
                    await session.execute(text("INSERT INTO messages(org_id,conversation_id,sequence,role,text) "
                        "VALUES (:org,:conversation,99,'user','forged')"), {"org":UUID(self.org),"conversation":other})
                await session.rollback()
                for statement in ("UPDATE messages SET text='changed'", "DELETE FROM messages"):
                    await bind_conversation(session, self.tenant, self.scope)
                    with self.assertRaises(DBAPIError):
                        await session.execute(text(statement))
                    await session.rollback()
                await session.execute(text("SET LOCAL ROLE mini_rag_tenant"))
                self.assertEqual(await session.scalar(text("SELECT count(*) FROM conversations")), 0)
                await session.rollback()
                with self.assertRaises(ValueError):
                    await bind_conversation(session, self.tenant, replace(self.scope, actor_id=str(uuid4())))
        self.call(operation)

    def test_cross_org_assistant_foreign_key_and_forbidden_system_role(self):
        key = self.save()
        _, token, org, kb = self.account("foreign-assistant")
        foreign = self.client.post(f"/api/v1/organizations/{org}/assistants",
            headers={"Authorization":"Bearer " + token}, json={"kb_id":kb,"public_id":"ForeignConv","name":"Foreign"})
        self.assertEqual(foreign.status_code, 201, foreign.text)
        async def operation():
            async with self.sessions() as session:
                await bind_conversation(session, self.tenant, self.scope)
                with self.assertRaises(DBAPIError):
                    await session.execute(text("INSERT INTO conversations(org_id,assistant_id,actor_kind,actor_id,integration_id,channel) "
                        "VALUES (:org,:assistant,'USER',:actor,'dashboard','dashboard')"),
                        {"org":UUID(self.org),"assistant":UUID(foreign.json()["id"]),"actor":self.user})
                await session.rollback()
                await bind_conversation(session, self.tenant, self.scope)
                with self.assertRaises(DBAPIError):
                    await session.execute(text("INSERT INTO messages(org_id,conversation_id,sequence,role,text) "
                        "VALUES (:org,:conversation,3,'system','forged instructions')"), {"org":UUID(self.org),"conversation":key})
                await session.rollback()
        self.call(operation)

    def test_service_never_silently_discards_unrelated_changes(self):
        from models.relational import Assistant
        key = self.save()
        async def operation():
            async with self.sessions() as session:
                await bind_conversation(session, self.tenant, self.scope)
                value = await session.get(Assistant, self.assistant)
                value.name = "Pending change"
                service = ConversationService(session, self.tenant, self.scope, self.settings)
                with self.assertRaises(ValueError):
                    await service.history(key, self.assistant)
                self.assertTrue(session.dirty)
                await session.rollback()
        self.call(operation)


@unittest.skipUnless(os.getenv("MR21_INTEGRATION") == "1", "requires disposable PostgreSQL")
class ConversationMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_and_populated_downgrade_guard(self):
        self.migrate(command.downgrade, "0012")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        kb = self.sql("INSERT INTO knowledge_bases(org_id,public_id,name) VALUES "
            "('00000000-0000-4000-8000-000000000001','HistoryTest','Test') RETURNING id")
        assistant = self.sql(f"INSERT INTO assistants(org_id,kb_id,public_id,name,settings) VALUES "
            f"('00000000-0000-4000-8000-000000000001','{kb}','HistoryTest','Test','{{}}') RETURNING id")
        self.sql(f"INSERT INTO conversations(org_id,assistant_id,actor_kind,actor_id,integration_id,channel) VALUES "
            f"('00000000-0000-4000-8000-000000000001','{assistant}','EXTERNAL','customer','shop','api')")
        with self.assertRaisesRegex(Exception, "Refusing to discard conversation history"):
            self.migrate(command.downgrade, "0012")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
        self.assertEqual(self.sql("SELECT count(*) FROM conversations"), "1")


if __name__ == "__main__":
    unittest.main()
