"""Configuration and validation checks that require no database or model provider."""
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from langchain_core.embeddings import Embeddings

from services.scoped_retriever import ScopedRetriever
from stores.llm.langchain_adapters import ProviderEmbeddings
from stores.vectordb import ScopedVectorDBInterface, VectorDBProviderFactory, VectorRecord, VectorScope


class PgVectorContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = SimpleNamespace(
            VECTOR_DB_DISTANCE_METHOD="cosine", EMBEDDING_BACKEND="OPENAI",
            EMBEDDING_MODEL_ID="test-model", EMBEDDING_MODEL_SIZE=None,
        )
        self.factory = VectorDBProviderFactory(self.settings)
        self.sessions = Mock()
        self.scope = VectorScope(uuid4(), uuid4(), uuid4())
        self.params = dict(sessions=self.sessions, scope=self.scope, preprocessing_version="v1")
        self.store = self.factory.create("PGVECTOR", **self.params)

    def test_requires_server_scope_and_matching_vector_settings(self):
        self.assertIsInstance(self.store, ScopedVectorDBInterface)
        self.assertEqual(self.store.dimensions, 1024)
        self.assertEqual(self.store.scope, self.scope)
        with self.assertRaises(FrozenInstanceError):
            self.store.scope = VectorScope(uuid4(), uuid4(), uuid4())
        with self.assertRaises(ValueError):
            VectorScope(None, uuid4(), uuid4())
        for name in self.params:
            with self.subTest(missing=name), self.assertRaises(ValueError):
                self.factory.create("PGVECTOR", **{**self.params, name: None})
        with self.assertRaises(ValueError):
            self.factory.create("QDRANT", **self.params)
        for dimension, distance in ((1536, "cosine"), (1024, "dot"), (1024, "euclidean")):
            self.settings.EMBEDDING_MODEL_SIZE = dimension
            self.settings.VECTOR_DB_DISTANCE_METHOD = distance
            with self.assertRaises(ValueError):
                self.factory.create("PGVECTOR", **self.params)
        self.sessions.assert_not_called()

    def test_retriever_rejects_incompatible_models_and_scope_overrides(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            ScopedRetriever(store=self.store, embeddings=Mock(spec=Embeddings))
        for backend, model, size in [
            ("COHERE", "test-model", None), ("OPENAI", "other", 1024), ("OPENAI", "test-model", 1536)
        ]:
            embeddings = ProviderEmbeddings(backend, model, size, Mock())
            with self.assertRaisesRegex(ValueError, "does not match"):
                ScopedRetriever(store=self.store, embeddings=embeddings)
        embeddings = ProviderEmbeddings("OPENAI", "test-model", None, Mock())
        retriever = ScopedRetriever(store=self.store, embeddings=embeddings)
        with self.assertRaises(TypeError):
            retriever.limit = 20
        for override in ({"org_id": uuid4()}, {"filter": {}}, {"limit": True}, {"limit": 101}):
            with self.assertRaises(ValueError):
                ScopedRetriever(store=self.store, embeddings=embeddings, **override)

    async def test_invalid_inputs_never_open_a_session(self):
        for vector in (
            [], [1] * 1023, [1] * 1025, [0.0] * 1024, [1e-60] * 1024, [1e60] * 1024,
            [float("inf")] * 1024, [float("nan")] * 1024,
        ):
            with self.assertRaises(ValueError):
                await self.store.search_by_vector(vector)
            with self.assertRaises(ValueError):
                await self.store.insert_many([VectorRecord(id=str(uuid4()), vector=vector, text="test")])
        for limit in (0, -1, True, "5", 101):
            with self.assertRaises(ValueError):
                await self.store.search_by_vector([1.0] * 1024, limit=limit)
        self.assertEqual(await self.store.insert_many([]), 0)
        embeddings = ProviderEmbeddings("OPENAI", "test-model", None, Mock())
        retriever = ScopedRetriever(store=self.store, embeddings=embeddings)
        with self.assertRaises(ValueError):
            await retriever.ainvoke("  ")
        self.sessions.assert_not_called()
