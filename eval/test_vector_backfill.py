"""Exercise the MR-09 CLI with disposable databases and a fake embedding SDK."""
import json
import os
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from helpers.config import Settings
from test_legacy_migration_integration import MigrationFixture


class VectorMigrationFixture(MigrationFixture):
    def setUp(self):
        super().setUp()
        self.config_id = self.config()
        self.pin = ["--embedding-config-id", self.config_id]
        self.env.update({
            "APP_NAME": "fixture", "APP_VERSION": "1", "FILE_ALLOWED_TYPES": '["text/plain"]',
            "FILE_MAX_SIZE": "1", "FILE_DEFAULT_CHUNK_SIZE": "50", "OPENAI_API_KEY": "synthetic",
            "OPENAI_API_URL": "http://localhost.invalid/v1", "EMBEDDING_MODEL_ID": "fixture",
        })
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch.dict(Settings.model_config, env_file=None))
        self.sdk = mocks.enter_context(patch("stores.llm.providers.OpenAiProvider.OpenAI"))
        self.create = self.sdk.return_value.embeddings.create
        self.create.side_effect = self.response

    def config(self, *, prep="v1", model="fixture"):
        return self.sql(f"""
            INSERT INTO embedding_configs
                (provider, model, dimension, distance, preprocessing_version, config_hash)
            VALUES ('OPENAI', '{model}', 1024, 'cosine', '{prep}', '{uuid4().hex}') RETURNING id
        """)

    @staticmethod
    def response(**kwargs):
        return SimpleNamespace(data=[
            SimpleNamespace(index=i, embedding=[1.0] + [0.0] * 1023)
            for i, _ in enumerate(kwargs["input"])
        ])

    def stage(self):
        self.invoke("--import-metadata", "--confirm-import")
        self.invoke("--import-files", "--confirm-import")

    def reembed(self, *options, cap=10, expected=0):
        return self.invoke("--reembed", "--confirm-import", *self.pin, "--max-chunks", str(cap),
                           *options, expected=expected)


@unittest.skipUnless(os.getenv("MR09_INTEGRATION") == "1", "requires local Docker images")
class VectorBackfillTests(VectorMigrationFixture, unittest.TestCase):
    def test_cap_scoped_resume_and_staging_without_publication(self):
        self.seed("Alpha")
        self.seed("Beta")
        self.stage()
        snapshot = self.source_snapshot()
        first = self.reembed(cap=1, expected=1)
        stats = first["vectors"]
        self.assertEqual((stats["attempted"], stats["calls"], stats["inserted"]), (1, 1, 1))
        self.assertEqual((stats["actual"], stats["missing"]), (1, 1))
        self.assertIn("budget_exhausted", [e["code"] for e in first["errors"]])
        self.assertEqual(self.sdk.call_args.kwargs["max_retries"], 0)
        self.assertFalse(stats["complete"])
        self.assertEqual(self.reembed(expected=1)["errors"][0]["code"], "resume_required")
        resumed = self.reembed("--resume", cap=1)
        self.assertEqual(resumed["vectors"]["inserted"], 1)
        self.assertEqual(resumed["vectors"]["actual"], 2)
        self.assertTrue(resumed["vectors"]["complete"])
        self.assertEqual(self.reembed("--resume")["vectors"]["attempted"], 0)
        self.assertTrue(self.invoke("--validate", *self.pin)["vectors"]["complete"])
        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(self.counts(), "2|2|2|2|8|2")
        self.assertEqual(self.source_snapshot(), snapshot)
        self.assertEqual(self.sql("""
            SELECT (SELECT count(active_embedding_config_id) FROM knowledge_bases),
                   (SELECT count(active_version_id) FROM documents),
                   (SELECT count(*) FROM document_versions WHERE state != 'UPLOADED')
        """), "0|0|0")

    def test_failed_batch_is_charged_then_only_missing_inputs_are_retried(self):
        self.seed("Alpha")
        first = self.db.chunks.find_one({}, {"_id": 0})
        for order in range(2, 6):
            self.db.chunks.insert_one(dict(first, chunk_order=order, chunk_text=f"Part {order}"))
        self.seed("Beta")
        self.stage()

        def fail_second_call(**kwargs):
            self.assertEqual(self.sql("""
                SELECT count(*) FROM pg_stat_activity
                WHERE usename='mini_rag' AND state='idle in transaction'
            """), "0")
            if self.create.call_count == 2:
                raise TimeoutError("private provider details")
            return self.response(**kwargs)

        self.create.side_effect = fail_second_call
        scoped = ["--project-id", "Alpha", "--batch-size", "2"]
        result = self.reembed(*scoped, cap=4, expected=1)
        stats = result["vectors"]
        self.assertEqual((stats["attempted"], stats["calls"], stats["inserted"]), (4, 2, 2))
        self.assertEqual((stats["expected"], stats["actual"], stats["missing"]), (5, 2, 3))
        self.assertEqual(stats["versions"][0]["error"], "embedding_failed")
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("Hours for Alpha", json.dumps(result))

        self.create.side_effect = self.response
        capped = self.reembed(*scoped, "--resume", cap=1, expected=1)
        self.assertEqual(capped["vectors"]["actual"], 3)
        self.assertEqual(self.create.call_args.kwargs["input"], ["Part 3"])
        self.assertEqual(self.reembed(*scoped, "--resume")["vectors"]["actual"], 5)
        self.assertEqual(self.create.call_args.kwargs["input"], ["Part 4", "Part 5"])
        self.assertEqual(self.create.call_count, 4)
        self.assertEqual(self.invoke("--validate", *self.pin, expected=1)["vectors"]["missing"], 1)

    def test_invalid_output_or_insert_failure_never_marks_complete(self):
        self.seed("Alpha")
        self.stage()
        for vectors in ([], [[1.0]], [[0.0] * 1024], [[float("nan")] * 1024]):
            with self.subTest(size=len(vectors)):
                self.create.side_effect = None
                self.create.return_value = SimpleNamespace(data=[
                    SimpleNamespace(index=i, embedding=v) for i, v in enumerate(vectors)
                ])
                result = self.reembed(expected=1)
                self.assertEqual(result["vectors"]["attempted"], 1)
                self.assertEqual(result["vectors"]["missing"], 1)
                self.assertFalse(result["vectors"]["complete"])
        self.create.side_effect = self.response
        insert = "stores.vectordb.providers.PgVectorProvider.PgVectorProvider.insert_many"
        with patch(insert, side_effect=SQLAlchemyError("private parameters")):
            result = self.reembed(expected=1)
        self.assertEqual(result["vectors"]["versions"][0]["error"], "embedding_write_failed")
        self.assertNotIn("private", json.dumps(result))
        with patch(insert, return_value=1):
            result = self.reembed(expected=1)
        self.assertEqual(result["vectors"]["actual"], 0)
        self.assertFalse(result["vectors"]["complete"])

    def test_no_spend_before_verifying_configuration_files_and_source(self):
        path = self.seed("Alpha")
        self.invoke("--import-metadata", "--confirm-import")
        missing = self.reembed(expected=1)
        self.assertEqual(missing["errors"][0]["code"], "missing_target_file")
        self.invoke("--import-files", "--confirm-import")
        for field, value in (("EMBEDDING_BACKEND", "COHERE"), ("EMBEDDING_MODEL_ID", "wrong"),
                             ("EMBEDDING_MODEL_SIZE", 512), ("VECTOR_DB_DISTANCE_METHOD", "dot")):
            with self.subTest(field=field), patch.dict(self.env, {field: str(value)}):
                result = self.reembed(expected=1)
                self.assertEqual(result["errors"][0]["code"], "embedding_config_mismatch")
        self.db.chunks.update_one({}, {"$set": {"chunk_text": "edited"}})
        self.assertIn("source_changed", [e["code"] for e in self.reembed(expected=1)["errors"]])
        path.unlink()
        self.reembed(expected=1)
        self.sdk.assert_not_called()

    def test_digest_rechecked_before_sending_each_batch(self):
        self.seed("Alpha")
        self.stage()
        read = "repositories.legacy_migration_repository.LegacyMigrationRepository.chunk_texts"

        async def changed_text(kb, version, batch):
            return {key: "changed after the metadata scan" for key in batch}

        with patch(read, side_effect=changed_text):
            result = self.reembed(expected=1)
        self.assertEqual(result["vectors"]["versions"][0]["error"], "chunk_changed")
        self.create.assert_not_called()

    def test_provider_batch_limit_is_independent_of_database_batch_size(self):
        self.seed("Alpha")
        first = self.db.chunks.find_one({}, {"_id": 0})
        self.db.chunks.insert_many([dict(first, chunk_order=i) for i in range(2, 52)])
        self.stage()
        stats = self.reembed("--batch-size", "10000", cap=51)["vectors"]
        self.assertEqual(stats["actual"], 51)
        self.assertEqual([len(call.kwargs["input"]) for call in self.create.call_args_list], [50, 1])

    def test_rejects_publication_before_or_during_a_batch(self):
        self.seed("Alpha")
        self.stage()

        def activate(**kwargs):
            self.sql(f"UPDATE knowledge_bases SET active_embedding_config_id = '{self.config_id}'")
            return self.response(**kwargs)

        self.create.side_effect = activate
        self.assertEqual(self.reembed(expected=1)["vectors"]["actual"], 0)
        self.assertEqual(self.reembed(expected=1)["errors"][0]["code"], "active_knowledge_base")
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(self.counts(), "1|1|1|1|4|0")

    def test_empty_version_blocks_spending_on_other_versions(self):
        self.seed("Empty")
        self.db.chunks.delete_many({})
        self.seed("Valid")
        self.stage()
        result = self.reembed(expected=1)
        self.assertIn("empty_version", [e["code"] for e in result["errors"]])
        self.sdk.assert_not_called()

    def test_vector_preview_and_read_only_validation(self):
        self.seed("Alpha")
        self.seed("Beta", pdf=True)
        self.stage()
        preview = self.invoke("--dry-run", *self.pin)
        self.assertEqual(preview["mode"], "dry-run")
        vectors = preview["vectors"]
        self.assertEqual((vectors["expected"], vectors["actual"], vectors["missing"]), (2, 0, 2))
        self.assertFalse(vectors["complete"])
        self.assertEqual(len(vectors["versions"]), 2)
        check = self.invoke("--validate", *self.pin, "--project-id", "Alpha", expected=1)
        self.assertEqual(check["vectors"]["expected"], 1)
        self.assertIn("missing_embeddings", [e["code"] for e in check["errors"]])
        self.assertEqual(self.counts(), "2|2|2|2|8|0")
        self.sdk.assert_not_called()

    def test_wrong_generation_and_zero_vector_cannot_pass(self):
        self.seed("Alpha")
        self.stage()
        self.sql(f"""
            INSERT INTO chunk_embeddings (org_id, kb_id, chunk_id, embedding_config_id, embedding)
            SELECT org_id, kb_id, id, '{self.config()}', array_fill(1.0, ARRAY[1024])::vector FROM chunks
        """)
        result = self.invoke("--validate", *self.pin, expected=1)
        self.assertEqual(result["vectors"]["missing"], 1)
        self.sql(f"""
            INSERT INTO chunk_embeddings (org_id, kb_id, chunk_id, embedding_config_id, embedding)
            SELECT org_id, kb_id, id, '{self.config_id}', array_fill(0.0, ARRAY[1024])::vector FROM chunks
        """)
        result = self.invoke("--validate", *self.pin, expected=1)
        self.assertEqual(result["vectors"]["invalid"], 1)
        self.assertFalse(result["vectors"]["complete"])
        for config_id in (str(uuid4()), self.config(prep="unknown")):
            error = self.invoke("--validate", "--embedding-config-id", config_id, expected=1)
            self.assertEqual(error["errors"][0]["code"], "invalid_embedding_config")
        self.sdk.assert_not_called()
