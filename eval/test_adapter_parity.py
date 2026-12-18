"""Exercise the same HTTP contract on a disposable PostgreSQL with MR05_INTEGRATION=1."""
import hashlib
import os
import unittest
from unittest.mock import patch

from sqlalchemy import text

from postgres_fixture import PostgresFixture
from test_baseline import DocumentApiMixin


@unittest.skipUnless(os.getenv("MR05_INTEGRATION") == "1", "requires Docker with pgvector")
class PostgresAdapterTests(PostgresFixture, DocumentApiMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_org = cls.sql("""
            INSERT INTO organizations (name, slug) VALUES ('Other', 'other') RETURNING id
        """)

    def setUp(self):
        with patch("main.AsyncIOMotorClient") as mongo:
            self.open_api(DB_BACKEND="POSTGRES", DATABASE_URL=self.app_url)
            mongo.assert_not_called()

    def query_one(self, statement):
        async def read():
            async with self.client.app.state.postgres_sessions() as session:
                return tuple((await session.execute(text(statement))).one())

        return self.client.portal.call(read)

    def assert_no_lookup_writes(self):
        self.assertEqual(self.query_one("""
            SELECT count(*) FROM knowledge_bases WHERE public_id IN ('Missing', 'bad-id')
        """), (0,))

    def test_upload_always_uses_legacy_organization(self):
        content = b"Open on Friday."
        upload = self.post(
            "data/upload", project="Scoped", files={"file": ("hours.txt", content, "text/plain")},
            params={"org_id": self.other_org}, headers={"X-Org-ID": self.other_org},
        )
        checksum = hashlib.sha256(content).hexdigest()
        self.assertEqual(self.query_one("""
            SELECT o.slug, k.id::text, d.id::text, d.name, d.checksum, v.checksum
            FROM knowledge_bases k
            JOIN organizations o ON o.id = k.org_id
            JOIN documents d ON d.kb_id = k.id
            JOIN document_versions v ON v.document_id = d.id
            WHERE k.public_id = 'Scoped'
        """), ("legacy", upload["project_id"], upload["asset_id"], "hours.txt", checksum, checksum))

    def test_sql_index_reset_leaves_legacy_collection_intact(self):
        vectors = self.client.app.vectordb_client
        name = "collection_Shared"
        self.assertTrue(vectors.create_collection(name, embedding_size=7))
        before = vectors.get_collection_info(name)
        upload = self.post("data/upload", project="Shared", files={"file": ("a.txt", "Alpha", "text/plain")})
        self.assertFalse(os.path.exists(f"assets/files/projects/Shared/{upload['file_id']}"))
        self.post("data/process", project="Shared", json={})
        self.post("nlp/index/push", project="Shared", json={"do_reset": 1})
        result, = self.post("nlp/index/search", project="Shared", json={"text": "Which?"})["results"]
        self.assertEqual(result["text"], "Alpha")
        self.assertEqual(vectors.get_collection_info(name), before)
