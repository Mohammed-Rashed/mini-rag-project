"""MR12_INTEGRATION=1 exercises authenticated KB routes and real PostgreSQL RLS."""
import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from db.session import postgres_lifespan
from db.tenant import bind_tenant
from postgres_fixture import PostgresFixture
from routes import auth, data, knowledge_bases, nlp
from services.auth import Role, TenantContext


class LegacyGateTests(unittest.TestCase):
    def test_default_gate_blocks_every_legacy_route(self):
        app = FastAPI()
        app.include_router(data.data_router)
        app.include_router(nlp.nlp_router)
        app.state.migration_read_only = False
        with TestClient(app) as client:
            for method, path, body in (
                ("POST", "/data/upload/Any", None),
                ("POST", "/data/process/Any", {}),
                ("POST", "/nlp/index/push/Any", {}),
                ("GET", "/nlp/index/info/Any", None),
                ("POST", "/nlp/index/search/Any", {"text": "question"}),
                ("POST", "/nlp/answer/Any", {"question": "question"}),
            ):
                kwargs = {"files": {"file": ("a.txt", b"test")}} if "upload" in path else {"json": body}
                self.assertEqual(client.request(method, "/api/v1" + path, **kwargs).status_code, 404)
            app.state.migration_legacy_routes = True
            self.assertEqual(client.get("/api/v1/nlp/index/info/Any").status_code, 404)


@unittest.skipUnless(os.getenv("MR12_INTEGRATION") == "1", "requires disposable PostgreSQL")
class KnowledgeBaseTests(PostgresFixture, unittest.TestCase):
    def setUp(self):
        self.sql("TRUNCATE auth_sessions, memberships, users, knowledge_bases CASCADE")
        self.sql("DELETE FROM organizations WHERE slug != 'legacy'")

        @asynccontextmanager
        async def lifespan(app):
            async with postgres_lifespan(app, SecretStr(self.app_url)):
                yield

        app = FastAPI(lifespan=lifespan)
        app.state.registration_open = True  # EXT-03.H: closed on a real server
        app.include_router(auth.router)
        app.include_router(knowledge_bases.router)
        self.client = TestClient(app).__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.app = app

    def request(self, method, path, expected=200, token=None, **kwargs):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        result = self.client.request(method, "/api/v1" + path, headers=headers, **kwargs)
        self.assertEqual(result.status_code, expected, result.text)
        return result.json() if result.content else None

    def account(self, label):
        credentials = {"email": label + "@example.test", "password": "fixture-password-123"}
        user = self.request("POST", "/auth/register", 201, json=credentials)
        token = self.request("POST", "/auth/login", json=credentials)["access_token"]
        org = self.request("POST", "/organizations", 201, token, json={"name": label, "slug": label})
        return user, token, org

    def path(self, org):
        return f"/organizations/{org['id']}/knowledge-bases"

    def test_crud_roles_cross_org_and_archive(self):
        owner, token, org = self.account("alpha")
        member, member_token, other = self.account("beta")
        path, other_path = self.path(org), self.path(other)
        self.request("GET", path, 401)
        self.request("GET", path, 404, member_token)
        self.request("POST", path, 422, token, json={"public_id": "a", "name": "Name", "org_id": other["id"]})
        kb = self.request("POST", path, 201, token, json={"public_id": "Shared", "name": "Alpha"})
        foreign = self.request("POST", other_path, 201, member_token, json={"public_id": "Shared", "name": "Beta"})
        self.request("POST", path, 409, token, json={"public_id": "Shared", "name": "Duplicate"})
        self.assertEqual(self.request("GET", path, token=token)["items"], [kb])
        for method in ("GET", "PATCH", "DELETE"):
            kwargs = {"json": {"name": "wrong"}} if method == "PATCH" else {}
            self.request(method, path + "/" + foreign["id"], 404, token, **kwargs)
        grant = f"/organizations/{org['id']}/members/{member['id']}"
        self.request("PUT", grant, 204, token, json={"role": "VIEWER"})
        self.assertEqual(self.request("GET", path, token=member_token)["items"], [kb])
        self.request("POST", path, 403, member_token, json={"public_id": "New", "name": "New"})
        self.request("PATCH", path + "/" + kb["id"], 403, member_token, json={"name": "New"})
        self.request("DELETE", path + "/" + kb["id"], 403, member_token)
        self.request("PUT", grant, 204, token, json={"role": "EDITOR"})
        self.request("PATCH", path + "/" + kb["id"], token=member_token, json={"name": "Updated"})
        self.request("POST", path, 201, member_token, json={"public_id": "New", "name": "New"})
        self.assertEqual(self.request("GET", path + "?page_size=1", token=token)["total_pages"], 2)
        self.request("DELETE", path + "/" + kb["id"], 403, member_token)
        self.request("PUT", grant, 204, token, json={"role": "ADMIN"})
        self.request("DELETE", path + "/" + kb["id"], 204, member_token)
        self.request("GET", path + "/" + kb["id"], 404, token)
        self.assertEqual(self.sql(f"SELECT status,content_epoch FROM knowledge_bases WHERE id='{kb['id']}'"),
                         "ARCHIVED|1")
        self.request("POST", path, 409, token, json={"public_id": "Shared", "name": "Reused"})
        self.request("DELETE", grant, 204, token)
        self.request("GET", path, 404, member_token)
        self.assertEqual(self.request("GET", other_path, token=member_token)["items"], [foreign])

    def test_rls_applies_to_all_tenant_tables_and_resets_on_pool_reuse(self):
        user, token, org = self.account("alpha")
        other_user, other_token, other = self.account("beta")
        for org_record, bearer in ((org, token), (other, other_token)):
            kb = self.request("POST", self.path(org_record), 201, bearer,
                              json={"public_id": "Shared", "name": "KB"})
            # Seed descendants with the fixture administrator, independently of MR-13.
            self.sql(f"""
                WITH d AS (INSERT INTO documents(org_id,kb_id,name,mime,checksum)
                    VALUES ('{org_record['id']}','{kb['id']}','a.txt','text/plain','x') RETURNING id),
                v AS (INSERT INTO document_versions(org_id,kb_id,document_id,version_no,storage_key,checksum)
                    SELECT '{org_record['id']}','{kb['id']}',id,1,'a.txt','x' FROM d RETURNING id,document_id),
                c AS (INSERT INTO chunks(org_id,kb_id,document_id,version_id,chunk_order,text)
                    SELECT '{org_record['id']}','{kb['id']}',document_id,id,1,'secret' FROM v RETURNING id),
                e AS (INSERT INTO embedding_configs(provider,model,dimension,distance,preprocessing_version,config_hash)
                    VALUES ('fixture','fixture',1024,'cosine','v1','{org_record['id']}') RETURNING id)
                INSERT INTO chunk_embeddings(org_id,kb_id,chunk_id,embedding_config_id,embedding)
                    SELECT '{org_record['id']}','{kb['id']}',c.id,e.id,array_fill(1.0,ARRAY[1024])::vector FROM c,e;
            """)

        async def verify():
            sessions = self.app.state.postgres_sessions
            tables = ("knowledge_bases", "documents", "document_versions", "chunks", "chunk_embeddings")

            async def scoped(user_id, org_id):
                async with sessions() as session:
                    await bind_tenant(session, TenantContext(UUID(user_id), UUID(org_id), Role.OWNER))
                    for table in tables:
                        rows = (await session.execute(text(f"SELECT org_id::text FROM {table}"))).scalars().all()
                        self.assertEqual(rows, [org_id])
                    wrong_org = other["id"] if org_id == org["id"] else org["id"]
                    result = await session.execute(text("UPDATE knowledge_bases SET name='Forged' WHERE org_id=:org"),
                                                   {"org": UUID(wrong_org)})
                    self.assertEqual(result.rowcount, 0)
                    with self.assertRaises(DBAPIError):
                        async with session.begin_nested():
                            await session.execute(text("INSERT INTO knowledge_bases(org_id,public_id,name) "
                                                       "VALUES (:org,'Forged','Forged')"),
                                                  {"org": UUID(wrong_org)})
                    await session.rollback()

            await asyncio.gather(scoped(user["id"], org["id"]), scoped(other_user["id"], other["id"]))
            async with sessions() as session:
                # Role and local setting are reset when the connection returns to the pool.
                self.assertEqual(await session.scalar(text("SELECT current_user")), "mini_rag")
                self.assertIn(await session.scalar(text("SELECT current_setting('mini_rag.org_id',true)")), (None, ""))
                await session.execute(text("SET LOCAL ROLE mini_rag_tenant"))
                for table in tables:
                    self.assertEqual(await session.scalar(text(f"SELECT count(*) FROM {table}")), 0)
                self.assertFalse(await session.scalar(text(
                    "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user")))
                self.assertFalse(await session.scalar(text("SELECT has_schema_privilege('public','CREATE')")))

        self.client.portal.call(verify)
        kb_id = self.request("GET", self.path(org), token=token)["items"][0]["id"]
        self.request("DELETE", self.path(org) + "/" + kb_id, 204, token)
        for table in ("documents", "document_versions", "chunks", "chunk_embeddings"):
            self.assertEqual(self.sql(f"SELECT count(*) FROM {table} WHERE kb_id='{kb_id}'"), "1")
