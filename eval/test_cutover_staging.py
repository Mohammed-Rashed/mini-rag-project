"""MR10_INTEGRATION=1 rehearses the switch only in disposable databases."""
import os
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from stores.vectordb.providers import QdrantDBProvider
from stores.vectordb.schemes import VectorRecord
from test_vector_backfill import VectorMigrationFixture


@unittest.skipUnless(os.getenv("MR10_INTEGRATION") == "1", "requires local Docker images")
class StagingTests(VectorMigrationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.seed("Alpha", pdf=True)
        self.seed("Beta")
        self.stage()
        self.staging = dict(
            self.env, DB_BACKEND="POSTGRES", DATABASE_URL=self.app_url, VECTOR_DB_BACKEND="PGVECTOR",
            MIGRATION_READ_ONLY="true", MIGRATION_LEGACY_ROUTES="true", MIGRATION_EMBEDDING_CONFIG_ID=self.config_id,
        )

    def activate(self, *options, expected=0):
        with patch.dict(self.env, self.staging):
            return self.invoke("--stage-cutover", "--confirm-staging", *self.pin, *options, expected=expected)

    @contextmanager
    def api(self, **overrides):
        import main

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {**self.staging, **overrides}, clear=True))
            stack.enter_context(patch.object(main, "AsyncIOMotorClient", side_effect=AssertionError("Mongo used")))
            stack.enter_context(patch("stores.vectordb.providers.QdrantDBProvider",
                                      side_effect=AssertionError("Qdrant used")))
            yield stack.enter_context(TestClient(main.app))

    def publication(self):
        return self.sql("""
            SELECT k.public_id, k.content_epoch, k.active_embedding_config_id IS NOT NULL,
                   d.active_version_id IS NOT NULL, d.status, v.state
            FROM knowledge_bases k JOIN documents d ON d.kb_id=k.id
            JOIN document_versions v ON v.document_id=d.id ORDER BY k.public_id
        """)

    def test_staging_requires_explicit_confirmation_and_reconciliation(self):
        before = self.publication()
        self.invoke("--stage-cutover", *self.pin, expected=2)
        self.invoke("--stage-cutover", "--confirm-staging", expected=2)
        self.invoke("--stage-cutover", "--confirm-import", *self.pin, expected=2)
        self.invoke("--validate", "--confirm-staging", *self.pin, expected=2)
        self.reembed("--project-id", "Alpha")
        result = self.activate(expected=1)
        self.assertEqual(result["vectors"]["missing"], 1)
        self.assertEqual(self.publication(), before)
        self.reembed("--resume")
        for key, value in (("MIGRATION_EMBEDDING_CONFIG_ID", self.config()),
                           ("EMBEDDING_MODEL_ID", "wrong"), ("MIGRATION_READ_ONLY", "false")):
            with self.subTest(key=key), patch.dict(self.staging, {key: value}):
                rejected = self.activate(expected=1)
                self.assertEqual(rejected["errors"][0]["code"], "staging_config_mismatch")
                self.assertIn("run_id", rejected)
        self.assertEqual(self.publication(), before)
        self.db.chunks.update_one({}, {"$set": {"chunk_text": "source changed"}})
        self.activate(expected=1)
        self.assertEqual(self.publication(), before)

    def test_only_selected_verified_projects_are_staged_once(self):
        self.reembed()
        snapshot = self.source_snapshot()
        self.create.reset_mock()
        result = self.activate("--project-id", "Alpha")
        self.assertEqual(result["staging"]["activated"], 1)
        self.assertEqual(self.activate("--project-id", "Alpha")["staging"]["activated"], 0)
        self.assertEqual(self.publication().splitlines(), [
            "Alpha|1|t|t|READY|READY", "Beta|0|f|f|UPLOADED|UPLOADED",
        ])
        self.assertEqual(self.source_snapshot(), snapshot)
        self.create.assert_not_called()

    def test_staging_requires_active_compatible_complete_generation(self):
        self.reembed()
        with self.assertRaises(RuntimeError), self.api():
            self.fail("Unpublished data was accepted")
        self.activate()
        with self.assertRaises(RuntimeError), self.api(EMBEDDING_MODEL_ID="mismatch"):
            self.fail("Wrong model was accepted")
        with self.api() as client:
            self.assertEqual(client.get("/health/ready").status_code, 200)
            self.sql("DELETE FROM chunk_embeddings")
            self.assertEqual(client.get("/health/ready").status_code, 503)
            self.create.reset_mock()
            result = client.post("/api/v1/nlp/answer/Alpha", json={"question": "Hours?"})
            self.assertEqual(result.status_code, 502)
            self.create.assert_not_called()
        with self.assertRaises(RuntimeError), self.api():
            self.fail("Incomplete index was accepted")

    def test_read_only_http_contract_and_scoped_citations(self):
        self.reembed()
        self.activate("--project-id", "Alpha")
        # An incomplete index for another organization must not affect readiness or retrieval.
        other = self.sql("INSERT INTO organizations (name, slug) VALUES ('Other', 'other') RETURNING id")
        self.sql(f"""
            INSERT INTO knowledge_bases (org_id, public_id, name, active_embedding_config_id)
            VALUES ('{other}', 'Alpha', 'Private', '{self.config_id}')
        """)
        before = self.publication()
        self.create.reset_mock()
        with self.api() as client:
            base = "/api/v1/nlp"
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(client.get("/health/ready").status_code, 200)
            self.assertEqual(client.get(f"{base}/index/info/Alpha").json(), {
                "signal": "vectordb_collection_retrieved",
                "collection_info": {"name": "collection_Alpha", "vector_size": 1024,
                                    "points_count": 1, "distance": "Cosine"},
            })
            for project, status in (("Missing", 404), ("Beta", 404), ("bad-id", 422)):
                result = client.post(f"{base}/index/search/{project}", json={"text": "hours"})
                self.assertEqual(result.status_code, status)
            self.create.assert_not_called()
            response = client.post(f"{base}/index/search/Alpha?org_id={other}", headers={"X-Org-ID": other},
                                   json={"text": "hours", "limit": 2})
            self.assertEqual(response.status_code, 200)
            hit, = response.json()["results"]
            self.assertEqual(hit["text"], "Hours for Alpha")
            self.assertEqual(hit["id"], hit["metadata"]["chunk_id"])
            self.assertFalse({"org_id", "kb_id", "version_id", "document_id", "embedding_config_id"}
                             & hit["metadata"].keys())
            with patch.object(type(client.app.generation_client), "invoke", return_value=AIMessage(
                content='{"answer":"Hours for Alpha","source_numbers":[1]}'
            )) as generate:
                answer = client.post(f"{base}/answer/Alpha", json={"question": "What are the hours?"})
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(answer.json(), {
                    "signal": "answer_generated", "answer": "Hours for Alpha",
                    "sources": [{"file_name": "Alpha.pdf", "page": 2, "text": hit["text"], "chunk_id": hit["id"]}],
                })
                self.assertIn("used=1", answer.headers["X-Retrieval"])
                self.assertIn("generation;dur=", answer.headers["Server-Timing"])
                fallback = client.post(f"{base}/answer/Alpha", json={"question": "متى؟", "score_threshold": 1.5})
                self.assertEqual(fallback.json()["signal"], "answer_not_found")
                self.assertEqual(fallback.json()["sources"], [])
                self.assertIn("rag-ar", fallback.headers["X-Prompt-Version"])
                generate.assert_called_once()

            self.create.return_value = None
            self.create.side_effect = None
            failed = client.post(f"{base}/answer/Alpha", json={"question": "When?"})
            self.assertEqual(failed.status_code, 502)
            self.assertEqual(client.post("/api/v1/data/upload/Alpha",
                                         files={"file": ("bad.txt", "bad", "text/plain")}).status_code, 503)
            for path in ("/api/v1/data/process/Alpha", f"{base}/index/push/Alpha"):
                self.assertEqual(client.post(path, json={"do_reset": 1}).status_code, 503)
        self.assertEqual(self.publication(), before)
        self.assertIsNone(client.app.state.postgres_sessions)

    def test_text_citation_has_no_page_and_never_uses_another_kb(self):
        self.reembed()
        self.activate()
        with self.api() as client, patch.object(type(client.app.generation_client), "invoke",
                return_value=AIMessage(content='{"answer":"Hours for Beta","source_numbers":[1]}')):
            response = client.post("/api/v1/nlp/answer/Beta", json={"question": "When?"})
            self.assertEqual(response.status_code, 200)
            source, = response.json()["sources"]
            self.assertEqual(source["file_name"], "Beta.txt")
            self.assertEqual(source["text"], "Hours for Beta")
            self.assertIsNone(source["page"])

    def test_same_corpus_survives_switch_and_rollback_without_sql(self):
        import main

        original = self.source_snapshot()
        project = self.db.projects.find_one({"project_id": "Alpha"})
        chunk = self.db.chunks.find_one({"chunk_project_id": project["_id"]})
        key = str(chunk["_id"])
        path = str(self.root / "qdrant")
        store = QdrantDBProvider(db_path=path)
        store.connect()
        try:
            self.assertTrue(store.create_collection("collection_Alpha", embedding_size=1024))
            self.assertEqual(store.insert_many("collection_Alpha", [VectorRecord(
                id=key, vector=[1.0] + [0.0] * 1023, text=chunk["chunk_text"],
                metadata={**chunk["chunk_metadata"], "chunk_id": key},
            )]), 1)
        finally:
            store.disconnect()

        def answer(client):
            with patch.object(type(client.app.generation_client), "invoke", return_value=AIMessage(
                content='{"answer":"Hours for Alpha","source_numbers":[1]}'
            )):
                result = client.post("/api/v1/nlp/answer/Alpha", json={"question": "When?"})
            self.assertEqual(result.status_code, 200, result.text)
            return result.json()

        def legacy():
            env = dict(self.env, DB_BACKEND="MONGODB", VECTOR_DB_BACKEND="QDRANT",
                       VECTOR_DB_PATH=path, MIGRATION_READ_ONLY="true", MIGRATION_LEGACY_ROUTES="true", MONGO_URL=self.mongo_url,
                       MONGO_DB_NAME=self.db.name, DATABASE_URL="offline")
            with patch.dict(os.environ, env, clear=True), TestClient(main.app) as client:
                self.assertEqual(client.get("/health/ready").status_code, 200)
                self.assertIsNone(client.app.state.postgres_sessions)
                return answer(client)

        before = legacy()
        self.reembed()
        report = self.activate()
        with self.api() as client:
            current = answer(client)
        mappings = {m["target_uuid"]: m["legacy_id"] for m in report["mappings"]
                    if m["source_entity"] == "chunk"}
        citation, = current["sources"]
        citation["chunk_id"] = mappings[citation["chunk_id"]]
        self.assertEqual(current, before)
        published = self.publication()
        self.assertEqual(legacy(), before)
        self.assertEqual(self.publication(), published)
        self.assertEqual(self.source_snapshot(), original)

    def test_conflicting_publication_rolls_back_whole_selection(self):
        self.reembed()
        self.sql("UPDATE documents SET status='DELETING' WHERE name='Beta.txt'")
        before = self.publication()
        result = self.activate(expected=1)
        self.assertEqual(result["errors"][0]["code"], "staging_conflict")
        self.assertEqual(self.publication(), before)
