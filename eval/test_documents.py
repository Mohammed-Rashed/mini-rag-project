"""MR13_INTEGRATION=1 tests uploads with real scoped PostgreSQL transactions."""
import hashlib
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db.session import postgres_lifespan
from postgres_fixture import PostgresFixture
from routes import auth, documents, knowledge_bases
from services.document_storage import LocalDocumentStorage


class DocumentFixture(PostgresFixture):
    def setUp(self):
        self.sql("TRUNCATE auth_sessions, memberships, users, knowledge_bases CASCADE")
        self.sql("DELETE FROM organizations WHERE slug != 'legacy'")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.storage = LocalDocumentStorage(self.root)
        self.settings = SimpleNamespace(File_ALLOWED_TYPES=["text/plain","application/pdf"], File_MAX_SIZE=1)

        @asynccontextmanager
        async def lifespan(app):
            async with postgres_lifespan(app, SecretStr(self.app_url)):
                yield

        app = FastAPI(lifespan=lifespan)
        app.state.registration_open = True  # EXT-03.H: closed on a real server
        for router in (auth.router, knowledge_bases.router, documents.router):
            app.include_router(router)
        app.dependency_overrides[documents.get_document_storage] = lambda: self.storage
        app.dependency_overrides[documents.get_settings] = lambda: self.settings
        self.client = TestClient(app).__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.user, self.token, self.org, self.kb = self.account("alpha")
        self.path = f"/api/v1/organizations/{self.org}/knowledge-bases/{self.kb}/documents"

    def account(self, label):
        credentials = {"email": label+"@example.test", "password":"fixture-password-123"}
        user = self.client.post("/api/v1/auth/register",json=credentials).json()["id"]
        token = self.client.post("/api/v1/auth/login",json=credentials).json()["access_token"]
        headers = {"Authorization":"Bearer "+token}
        org = self.client.post("/api/v1/organizations",headers=headers,
                               json={"name":label,"slug":label}).json()["id"]
        kb = self.client.post(f"/api/v1/organizations/{org}/knowledge-bases",headers=headers,
                              json={"name":label,"public_id":"Shared"}).json()["id"]
        return user,token,org,kb

    def upload(self, data=b"Library opens Friday.", name="hours.txt", mime="text/plain", token=None, path=None):
        return self.client.post(path or self.path, headers={"Authorization":"Bearer "+(token or self.token)},
                                files={"file":(name,data,mime)})

@unittest.skipUnless(os.getenv("MR13_INTEGRATION") == "1", "requires disposable PostgreSQL")
class DocumentTests(DocumentFixture, unittest.TestCase):
    def test_upload_status_listing_and_inactive_version(self):
        content = "مكتبة الشركة تفتح الجمعة".encode()
        result = self.upload(content, "../../hours.txt")
        self.assertEqual(result.status_code,202,result.text)
        payload = result.json()
        self.assertEqual(payload["name"],"hours.txt")
        self.assertEqual(payload["status"],"QUEUED")
        self.assertIsNotNone(payload["job_id"])
        self.assertEqual(payload["job_status"],"QUEUED")
        self.assertEqual(payload["checksum"],hashlib.sha256(content).hexdigest())
        self.assertNotIn("storage_key",payload)
        headers = {"Authorization":"Bearer "+self.token}
        status = self.client.get(result.headers["Location"],headers=headers)
        self.assertEqual(status.status_code,200,status.text)
        self.assertEqual(status.json()["document_id"],payload["document_id"])
        listed = self.client.get(self.path+"?page=1&page_size=1",headers=headers)
        self.assertEqual(listed.json()["items"],[status.json()])
        objects = list(self.root.rglob("*.txt"))
        self.assertEqual(len(objects),1)
        self.assertEqual(objects[0].read_bytes(),content)
        self.assertTrue(str(objects[0].relative_to(self.root)).startswith(self.org.replace("-","")))
        self.assertEqual(self.sql("SELECT count(active_version_id) FROM documents"),"0")
        self.assertEqual(self.sql("SELECT count(*) FROM chunks"),"0")
        self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"),"0")
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72,72),"PDF opening hours")
            result = self.upload(pdf.tobytes(),"hours.pdf","application/pdf")
            self.assertEqual(result.status_code,202,result.text)
        self.assertEqual(self.client.get(self.path+"?page_size=1",headers=headers).json()["total_pages"],2)

    def test_invalid_uploads_create_neither_objects_nor_rows(self):
        for data,name,mime,code in (
            (b"", "a.txt","text/plain",422), (b"%PDF-fake","a.pdf","application/pdf",422),
            (b"\xff","a.txt","text/plain",422), (b"x"*1048577,"large.txt","text/plain",413),
            (b"hello","a.exe","application/octet-stream",415),
            (b"hello","a.txt","application/pdf",415),
        ):
            with self.subTest(name=name):
                result = self.upload(data,name,mime)
                self.assertEqual(result.status_code,code,result.text)
                self.assertEqual(list(self.root.rglob("*")),[])
                self.assertEqual(self.sql("SELECT count(*) FROM documents"),"0")

    def test_authorization_archive_and_read_only(self):
        member,member_token,other_org,other_kb = self.account("beta")
        self.assertEqual(self.upload(token=member_token).status_code,404)
        headers={"Authorization":"Bearer "+self.token}
        grant=f"/api/v1/organizations/{self.org}/members/{member}"
        self.assertEqual(self.client.put(grant,headers=headers,json={"role":"VIEWER"}).status_code,204)
        self.assertEqual(self.upload(token=member_token).status_code,403)
        self.assertEqual(self.client.put(grant,headers=headers,json={"role":"EDITOR"}).status_code,204)
        result=self.upload(token=member_token)
        self.assertEqual(result.status_code,202,result.text)
        # Same org membership cannot read another organization's document.
        location=result.headers["Location"].replace(self.org,other_org)
        self.assertEqual(self.client.get(location,headers={"Authorization":"Bearer "+member_token}).status_code,404)
        self.assertEqual(self.client.get(self.path,headers={"Authorization":"Bearer "+member_token}).status_code,200)
        self.client.app.state.migration_read_only=True
        self.assertEqual(self.upload().status_code,503)
        self.client.app.state.migration_read_only=False
        self.assertEqual(self.client.delete(
            f"/api/v1/organizations/{self.org}/knowledge-bases/{self.kb}",headers=headers).status_code,204)
        self.assertEqual(self.upload().status_code,404)
        self.assertEqual(self.client.get(result.headers["Location"],headers=headers).status_code,404)

    def test_storage_and_transaction_failures_preserve_consistency(self):
        with patch.object(self.storage,"put",side_effect=OSError("private path")):
            result=self.upload()
            self.assertEqual(result.status_code,503)
            self.assertNotIn("private",result.text)
        self.assertEqual(self.sql("SELECT count(*) FROM documents"),"0")
        with patch.object(documents.DocumentRepository,"create",side_effect=RuntimeError("abort")):
            with self.assertRaisesRegex(RuntimeError,"abort"):
                self.upload()
        self.assertEqual(list(self.root.rglob("*.txt")),[])
        self.assertEqual(self.sql("SELECT count(*) FROM documents"),"0")

    def test_real_application_lifespan_upload(self):
        import main
        from helpers.config import Settings
        env = {
            "APP_NAME":"documents-test","APP_VERSION":"1","OPENAI_API_KEY":"synthetic",
            "FILE_ALLOWED_TYPES":'["text/plain","application/pdf"]',
            "FILE_MAX_SIZE":"1","FILE_DEFAULT_CHUNK_SIZE":"65536",
            "DB_BACKEND":"POSTGRES","DATABASE_URL":self.app_url,"VECTOR_DB_BACKEND":"QDRANT",
            "STORAGE_LOCAL_ROOT":str(self.root),
        }
        with patch.dict(os.environ,env,clear=True), patch.dict(Settings.model_config,env_file=None), \
             patch.object(main,"configure_llm_clients"), patch.object(main,"VectorDBProviderFactory"), \
             TestClient(main.app) as client:
            result=client.post(self.path,headers={"Authorization":"Bearer "+self.token},
                               files={"file":("normal.txt",b"Normal entry point","text/plain")})
            self.assertEqual(result.status_code,202,result.text)
            status=client.get(result.headers["Location"],headers={"Authorization":"Bearer "+self.token})
            self.assertEqual(status.status_code,200)
            self.assertEqual(status.json()["name"],"normal.txt")

    def test_access_revoked_during_storage_removes_uncommitted_source(self):
        original=self.storage.put
        def revoke(*args,**kwargs):
            original(*args,**kwargs)
            self.sql("UPDATE auth_sessions SET revoked_at=now()")
        with patch.object(self.storage,"put",side_effect=revoke):
            self.assertEqual(self.upload().status_code,401)
        self.assertEqual(self.sql("SELECT count(*) FROM documents"),"0")
        self.assertEqual(list(self.root.rglob("*.txt")),[])

    def test_outbox_failure_rolls_back_upload_job_and_metadata(self):
        original=documents.create_ingestion
        async def fail_after_insert(*args,**kwargs):
            await original(*args,**kwargs)
            raise RuntimeError("outbox transaction interrupted")
        with patch.object(documents,"create_ingestion",side_effect=fail_after_insert):
            with self.assertRaises(RuntimeError):
                self.upload()
        for table in ("documents","document_versions","ingestion_jobs","outbox_events"):
            self.assertEqual(self.sql(f"SELECT count(*) FROM {table}"),"0")
        self.assertEqual(list(self.root.rglob("*.txt")),[])

    def test_ambiguous_commit_preserves_source_for_reconciliation(self):
        with patch("sqlalchemy.ext.asyncio.AsyncSession.commit",side_effect=ConnectionError("lost connection")), \
             self.assertLogs("routes.documents",level="ERROR") as logs:
            with self.assertRaises(ConnectionError):
                self.upload()
        self.assertEqual(self.sql("SELECT count(*) FROM documents"),"0")
        self.assertEqual(len(list(self.root.rglob("*.txt"))),1)
        self.assertIn("reconciliation",str(logs.output))

    def test_recheck_archive_and_role_before_metadata_commit(self):
        original=self.storage.put

        def archive_during_upload(*args,**kwargs):
            self.assertEqual(self.sql(
                "SELECT count(*) FROM pg_stat_activity WHERE usename='mini_rag' AND state='idle in transaction'"),"0")
            original(*args,**kwargs)
            self.sql("UPDATE knowledge_bases SET status='ARCHIVED'")

        with patch.object(self.storage,"put",side_effect=archive_during_upload):
            self.assertEqual(self.upload().status_code,404)
        self.assertEqual(self.sql("SELECT count(*) FROM documents"),"0")
        self.assertEqual(list(self.root.rglob("*.txt")),[])
