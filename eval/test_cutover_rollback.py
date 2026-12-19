"""MR10_INTEGRATION=1 verifies rollback on disposable MongoDB and local Qdrant."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pymongo import MongoClient

from postgres_fixture import ROOT, docker
from stores.vectordb.providers import QdrantDBProvider
from stores.vectordb.schemes import VectorRecord


TEXT = "The library opens on Friday."
VECTOR = [1.0] + [0.0] * 1023


@unittest.skipUnless(os.getenv("MR10_INTEGRATION") == "1", "requires a local MongoDB image")
class CutoverRollbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        image = docker("compose", "-f", str(ROOT / "docker/docker-compose.yml"),
                       "config", "--images", "mongodb")
        container = docker("run", "--rm", "-d", "--pull=never", "--tmpfs", "/data/db",
                           "-p", "127.0.0.1::27017", image)
        cls.addClassCleanup(docker, "stop", container)
        address = docker("port", container, "27017")
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Expected loopback-only MongoDB")
        cls.url = f"mongodb://{address}"
        cls.mongo = MongoClient(cls.url, serverSelectionTimeoutMS=30000)
        cls.addClassCleanup(cls.mongo.close)
        cls.mongo.admin.command("ping")

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.callback(os.chdir, os.getcwd())
        os.chdir(temp)
        self.db = self.mongo["rollback_" + uuid4().hex]
        index = str(Path(temp) / "qdrant")
        stack.enter_context(patch.dict(os.environ, {
            "APP_NAME": "rollback", "APP_VERSION": "1", "OPENAI_API_KEY": "unused",
            "FILE_ALLOWED_TYPES": '["text/plain"]', "FILE_MAX_SIZE": "10",
            "FILE_DEFAULT_CHUNK_SIZE": "512000", "EMBEDDING_MODEL_SIZE": "1024",
            "MIGRATION_READ_ONLY": "True", "MIGRATION_LEGACY_ROUTES": "true", "DB_BACKEND": "MONGODB",
            "MONGO_URL": self.url, "MONGO_DB_NAME": self.db.name,
            "VECTOR_DB_BACKEND": "QDRANT", "VECTOR_DB_PATH": index,
        }, clear=True))
        import main

        self.app = main.app
        self.embeddings = Mock()
        self.embeddings.embed_query.return_value = VECTOR
        chat = Mock()
        chat.invoke.return_value = AIMessage(content='{"answer":"Friday","source_numbers":[1]}')

        def provider_client(provider, for_generation=False):
            return chat if for_generation else self.embeddings

        stack.enter_context(patch.object(main.LLMProviderFactory, "create", side_effect=provider_client))
        stack.enter_context(patch("db.session.create_async_engine", side_effect=AssertionError("SQL used")))

        # Seed the legacy state directly, before starting the read-only API.
        self.file = Path("assets/files/projects/Library/stored.txt")
        self.file.parent.mkdir(parents=True)
        self.file.write_text(TEXT, encoding="utf-8")
        self.project = self.db.projects.insert_one({"project_id": "Library"}).inserted_id
        self.chunk = str(self.db.chunks.insert_one({
            "chunk_project_id": self.project, "chunk_text": TEXT, "chunk_order": 1,
            "chunk_metadata": {"source": str(self.file)},
        }).inserted_id)
        store = QdrantDBProvider(db_path=index)
        store.connect()
        try:
            self.assertTrue(store.create_collection("collection_Library", len(VECTOR)))
            record = VectorRecord(id=self.chunk, vector=VECTOR, text=TEXT,
                                  metadata={"source": str(self.file), "chunk_id": self.chunk})
            self.assertEqual(store.insert_many("collection_Library", [record]), 1)
            self.points = store.client.scroll("collection_Library", with_payload=True, with_vectors=True)
        finally:
            store.disconnect()

    def snapshot(self):
        collections = {
            name: (self.db[name].index_information(), list(self.db[name].find().sort("_id", 1)))
            for name in self.db.list_collection_names()
        }
        files = {p: p.read_bytes() for p in Path("assets").rglob("*") if p.is_file()}
        return collections, files

    def check_reads(self, client, original_name):
        self.assertIsNone(self.app.state.postgres_sessions)
        with self.subTest(endpoint="readiness"):
            ready = client.get("http://testserver/health/ready")
            self.assertEqual(ready.status_code, 200, ready.text)
        info = client.get("nlp/index/info/Library")
        self.assertEqual(info.status_code, 200)
        self.assertEqual(info.json()["collection_info"]["points_count"], 1)
        question = "When does the library open?"
        search = client.post("nlp/index/search/Library", json={"text": question})
        self.assertEqual(search.status_code, 200)
        hit, = search.json()["results"]
        self.assertEqual((hit["id"], hit["text"]), (self.chunk, TEXT))
        reply = client.post("nlp/answer/Library", json={"question": question})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json(), {
            "signal": "answer_generated", "answer": "Friday",
            "sources": [{"chunk_id": self.chunk, "file_name": original_name, "page": None, "text": TEXT}],
        })
        store = self.app.vectordb_client
        self.assertEqual(store.list_all_collections(), ["collection_Library"])
        self.assertEqual(store.client.scroll("collection_Library", with_payload=True, with_vectors=True),
                         self.points)

    def test_rollback_reads_survive_restarts_and_mutations_are_blocked(self):
        self.db.assets.insert_one({
            "asset_project_id": self.project, "asset_name": self.file.name,
            "asset_original_name": "Opening hours.txt", "asset_type": "file",
        })
        before = self.snapshot()
        for _ in range(2):
            with TestClient(self.app, base_url="http://testserver/api/v1/") as client:
                self.check_reads(client, "Opening hours.txt")
                upload = client.post("data/upload/Library", files={"file": ("new.txt", "New", "text/plain")})
                self.assertEqual(upload.status_code, 503, upload.text)
                for route in ("data/process", "nlp/index/push"):
                    for reset in (0, 1):
                        response = client.post(f"{route}/Library", json={"do_reset": reset})
                        self.assertEqual(response.status_code, 503, response.text)
                self.embeddings.embed_documents.assert_not_called()
                self.check_reads(client, "Opening hours.txt")
            self.assertEqual(self.snapshot(), before)

    def test_readiness_rejects_unrelated_projects_and_missing_snapshot(self):
        self.db.projects.update_one({}, {"$set": {"project_id": "Other"}})
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/health/ready").status_code, 503)
        missing = Path.cwd() / "absent"
        with patch.dict(os.environ, VECTOR_DB_PATH=str(missing)):
            with self.assertRaises(ValueError), TestClient(self.app):
                self.fail("A missing snapshot was accepted")
        self.assertFalse(missing.exists())

    def test_citing_without_assets_does_not_initialize_indexes(self):
        before = self.snapshot()
        with TestClient(self.app, base_url="http://testserver/api/v1/") as client:
            self.check_reads(client, None)
        self.assertEqual(self.snapshot(), before)
