"""MR-07 exact retrieval using the application role on disposable PostgreSQL."""
import asyncio
import json
import os
import unittest
from dataclasses import replace
from types import SimpleNamespace

import asyncpg
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from postgres_fixture import PostgresFixture
from services.scoped_retriever import ScopedRetriever
from stores.vectordb import VectorDBProviderFactory
from stores.vectordb.providers.PgVectorProvider import PgVectorProvider
from stores.vectordb.schemes import RetrievedDocument, VectorRecord, VectorScope


def vector(x=1.0, y=0.0):
    return [x, y] + [0.0] * 1022


class QueryEmbeddings(Embeddings):
    backend = "OPENAI"
    model_name = "test-model"
    dimensions = 1024

    def __init__(self, on_query=None):
        self.queries = []
        self.on_query = on_query

    def embed_documents(self, texts):
        raise AssertionError("Retrieval must only embed the query")

    def embed_query(self, text):
        raise AssertionError("Use the asynchronous embedding API")

    async def aembed_query(self, text):
        self.queries.append(text)
        if self.on_query:
            await self.on_query()
        return vector()


@unittest.skipUnless(os.getenv("MR07_INTEGRATION") == "1", "requires Docker with pgvector")
class PgVectorTests(PostgresFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(self.app_url)
        self.addAsyncCleanup(engine.dispose)
        self.pool = engine.sync_engine.pool
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.admin = await asyncpg.connect(self.dsn)
        self.addAsyncCleanup(self.admin.close)
        async with self.admin.transaction():
            org, other = await self.admin.fetch("""
                INSERT INTO organizations (name, slug)
                VALUES ('One', gen_random_uuid()::text), ('Two', gen_random_uuid()::text)
                RETURNING id
            """)
            config, alternate = await self.admin.fetch("""
                INSERT INTO embedding_configs
                    (provider, model, dimension, distance, preprocessing_version, config_hash)
                SELECT 'OPENAI', 'test-model', 1024, 'cosine', 'v1', gen_random_uuid()::text
                FROM generate_series(1, 2) RETURNING id
            """)
            self.config = config["id"]
            self.alternate = alternate["id"]
            self.local = await self.create_kb(org["id"], "Shared")
            self.remote = await self.create_kb(other["id"], "Shared")
            self.sibling = await self.create_kb(org["id"], "Sibling")

            # Every decoy has cosine similarity 1. Filtering after LIMIT loses valid results.
            self.foreign = await self.seed_chunk(self.remote, "foreign")
            await self.seed_chunk(self.sibling, "sibling")
            await self.seed_chunk(self.local, "unpublished", active=False)
            await self.seed_chunk(self.local, "deleted", status="DELETED")
            await self.seed_chunk(self.local, "deleting", status="DELETING")
            await self.seed_chunk(self.local, "alternate", config=self.alternate)
            self.best = await self.seed_chunk(self.local, "first", vector(4, 3), version=2)
            await self.seed_chunk(self.local, "stale", document=self.best[0], active=False)
            await self.seed_chunk(self.local, "second", vector(6, 8))
            await self.seed_chunk(self.local, "opposite", vector(-1, 0))

    async def create_kb(self, org, name):
        kb = await self.admin.fetchval("""
            INSERT INTO knowledge_bases (org_id, public_id, name, active_embedding_config_id)
            VALUES ($1, $2::text, $2::text, $3) RETURNING id
        """, org, name, self.config)
        return org, kb

    async def seed_chunk(self, scope, label, values=None, *, document=None, version=1,
                         active=True, status="READY", config=None, with_embedding=True):
        if document is None:
            document = await self.admin.fetchval("""
                INSERT INTO documents (org_id, kb_id, name, mime, checksum, status)
                VALUES ($1, $2, $3, 'application/pdf', 'synthetic', $4) RETURNING id
            """, *scope, label + ".pdf", status)
        version_id = await self.admin.fetchval("""
            INSERT INTO document_versions
                (org_id, kb_id, document_id, version_no, storage_key, checksum, state)
            VALUES ($1, $2, $3, $4, $5, 'synthetic', 'READY') RETURNING id
        """, *scope, document, version, "stored/" + label + ".pdf")
        if active:
            await self.admin.execute(
                "UPDATE documents SET active_version_id = $2 WHERE id = $1", document, version_id
            )
        metadata = {
            "page": 3, "org_id": "forged", "kb_id": "forged", "document_id": "forged",
            "version_id": "forged", "chunk_id": "forged", "file_name": "wrong.pdf",
            "source": "wrong.pdf", "score": 42,
        }
        chunk = await self.admin.fetchval("""
            INSERT INTO chunks (org_id, kb_id, document_id, version_id, chunk_order, text, metadata)
            VALUES ($1, $2, $3, $4, 1, $5, $6) RETURNING id
        """, *scope, document, version_id, label, json.dumps(metadata))
        if with_embedding:
            await self.admin.execute("""
                INSERT INTO chunk_embeddings (org_id, kb_id, chunk_id, embedding_config_id, embedding)
                VALUES ($1, $2, $3, $4, $5::text::vector)
            """, *scope, chunk, config or self.config, json.dumps(values or vector()))
        return document, version_id, chunk

    def provider(self, org, kb, config=None):
        scope = VectorScope(org_id=org, kb_id=kb, embedding_config_id=config or self.config)
        return PgVectorProvider(self.sessions, scope, provider="OPENAI", model="test-model",
                                preprocessing_version="v1")

    async def test_exact_cosine_filters_before_limit_and_uses_trusted_metadata(self):
        store = self.provider(*self.local)
        first, second = await store.search_by_vector(vector(), limit=2)
        self.assertIsInstance(first, RetrievedDocument)
        self.assertEqual([first.text, second.text], ["first", "second"])
        self.assertAlmostEqual(first.score, 0.8, places=6)
        self.assertAlmostEqual(second.score, 0.6, places=6)
        document, version, chunk = self.best
        self.assertEqual(first.id, str(chunk))
        expected = {
            "org_id": str(self.local[0]), "kb_id": str(self.local[1]), "document_id": str(document),
            "version_id": str(version), "chunk_id": str(chunk), "page": 3,
            "display_page": 4, "file_name": "first.pdf", "source": "stored/first.pdf",
            "embedding_config_id": str(self.config), "chunk_order": 1,
        }
        self.assertEqual({k: first.metadata[k] for k in expected}, expected)
        self.assertNotIn("score", first.metadata)
        all_hits = await store.search_by_vector(vector(), limit=10)
        self.assertEqual([hit.text for hit in all_hits], ["first", "second", "opposite"])
        self.assertAlmostEqual(all_hits[-1].score, -1.0)

    async def test_insert_is_scoped_atomic_and_idempotent(self):
        store = self.provider(*self.local)
        batch = []
        for label in ("alpha", "beta"):
            _, _, chunk_id = await self.seed_chunk(self.local, label, with_embedding=False)
            batch.append(VectorRecord(id=str(chunk_id), text=label, vector=vector()))
        foreign = VectorRecord(id=str(self.foreign[2]), text="foreign", vector=vector())
        for invalid in (foreign, batch[1].model_copy(update={"text": "wrong text"}), batch[0]):
            with self.assertRaises(ValueError):
                await store.insert_many([batch[0], invalid])
        counts = await asyncio.gather(store.insert_many(batch), store.insert_many(batch[::-1]))
        self.assertCountEqual(counts, [2, 0])
        self.assertEqual(await store.insert_many(batch), 0)
        self.assertEqual(await store.insert_many([
            batch[0].model_copy(update={"vector": vector(-1, 0)})
        ]), 0)
        hits = await store.search_by_vector(vector(), limit=2)
        self.assertEqual([hit.id for hit in hits], sorted(record.id for record in batch))
        self.assertEqual([hit.score for hit in hits], [1.0, 1.0])

    async def test_inserting_a_staged_vector_does_not_activate_it(self):
        _, _, chunk_id = await self.seed_chunk(self.local, "draft", active=False, with_embedding=False)
        record = VectorRecord(id=str(chunk_id), vector=vector(), text="draft")
        store = self.provider(*self.local)
        self.assertEqual(await store.insert_many([record]), 1)
        self.assertEqual((await store.search_by_vector(vector(), limit=1))[0].text, "first")

    async def test_concurrent_retrievers_keep_tenant_scope(self):
        embeddings = QueryEmbeddings()

        async def retrieve(scope):
            retriever = ScopedRetriever(store=self.provider(*scope), embeddings=embeddings, limit=2)
            return await retriever.ainvoke("query")

        local, remote, sibling = await asyncio.gather(*(retrieve(scope) for scope in (
            self.local, self.remote, self.sibling
        )))
        self.assertEqual([doc.page_content for doc in local], ["first", "second"])
        self.assertEqual([doc.page_content for doc in remote], ["foreign"])
        self.assertEqual([doc.page_content for doc in sibling], ["sibling"])
        self.assertEqual(embeddings.queries, ["query"] * 3)
        self.assertIsInstance(local[0], Document)
        self.assertAlmostEqual(local[0].metadata["score"], 0.8, places=6)
        self.assertEqual(local[0].metadata["chunk_id"], str(self.best[2]))

    async def test_invalid_scope_skips_embedding_and_search_returns_nothing(self):
        embeddings = QueryEmbeddings()
        local = self.provider(*self.local)
        for store in (
            self.provider(self.remote[0], self.local[1]),
            self.provider(self.local[0], self.remote[1]),
            self.provider(*self.local, self.alternate),
            replace(local, provider="COHERE"),
            replace(local, model="other-model"),
            replace(local, preprocessing_version="v2"),
        ):
            # The client and adapter agree with each other. The database must
            # independently reject a scope or model that differs from its active row.
            embeddings.backend, embeddings.model_name = store.provider, store.model
            self.assertFalse(await store.is_active())
            self.assertEqual(await store.search_by_vector(vector(), limit=2), [])
            retriever = ScopedRetriever(store=store, embeddings=embeddings, limit=2)
            self.assertEqual(await retriever.ainvoke("query"), [])
        self.assertEqual(embeddings.queries, [])

    async def test_active_configuration_is_rechecked_after_embedding(self):
        async def switch_config():
            self.assertEqual(self.pool.checkedout(), 0)
            await self.admin.execute(
                "UPDATE knowledge_bases SET active_embedding_config_id = $2 WHERE id = $1",
                self.local[1], self.alternate,
            )

        embeddings = QueryEmbeddings(switch_config)
        retriever = ScopedRetriever(store=self.provider(*self.local), embeddings=embeddings, limit=2)
        self.assertEqual(await retriever.ainvoke("query"), [])
        self.assertEqual(embeddings.queries, ["query"])

    async def test_factory_retrieval_rechecks_ready_version_and_organization(self):
        config = SimpleNamespace(
            EMBEDDING_BACKEND="OPENAI", EMBEDDING_MODEL_ID="test-model", EMBEDDING_MODEL_SIZE=1024,
            VECTOR_DB_DISTANCE_METHOD="cosine",
        )
        store = VectorDBProviderFactory(config).create(
            "PGVECTOR", sessions=self.sessions, scope=VectorScope(*self.local, self.config),
            preprocessing_version="v1",
        )

        async def mark_failed():
            await self.admin.execute(
                "UPDATE document_versions SET state='FAILED' WHERE id=$1", self.best[1]
            )

        embeddings = QueryEmbeddings(mark_failed)
        retriever = ScopedRetriever(store=store, embeddings=embeddings, limit=1)
        hits = await retriever.ainvoke("first", org_id=self.remote[0], kb_id=self.remote[1], limit=50)
        self.assertEqual([hit.page_content for hit in hits], ["second"])
        await self.admin.execute("UPDATE organizations SET status='INACTIVE' WHERE id=$1", self.local[0])
        self.assertEqual(await retriever.ainvoke("second"), [])
        self.assertEqual(embeddings.queries, ["first"])
