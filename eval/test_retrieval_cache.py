"""MR-19 cache protocol checks, without provider calls or infrastructure."""
import asyncio
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import HTTPException
from langchain_core.documents import Document
from sqlalchemy.exc import SQLAlchemyError

from repositories.rag_repository import KnowledgeSnapshot
from services.cache_service import CacheService
from services.retrieval_cache import RetrievalCache
from stores.cache import NoOpCacheProvider
from stores.vectordb.schemes import RetrievedDocument
from test_embedding_cache import MemoryCache, SECRET


class RetrievalCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = CacheService(MemoryCache())
        self.subject = RetrievalCache(self.cache, SECRET, 30)
        self.snapshot = KnowledgeSnapshot(uuid4(), uuid4(), 1, uuid4(), "OPENAI", "test", 1024,
                                          "cosine", "v1", "config")
        self.chunk_id = str(uuid4())
        self.document = Document(page_content="Original private text", metadata={
            "chunk_id": self.chunk_id, "score": .8, "file_name": "old.txt"})
        self.access = SimpleNamespace(validate=AsyncMock())
        self.retriever = SimpleNamespace(ainvoke=AsyncMock(return_value=[self.document]))
        self.store = SimpleNamespace(load_active=AsyncMock(return_value=[RetrievedDocument(
            id=self.chunk_id, text="Current SQL text", score=.8, metadata={"file_name": "current.txt"})]))

    async def retrieve(self, **changes):
        options = dict(snapshot=self.snapshot, access=self.access, store=self.store,
                       retriever=self.retriever, top_k=5, threshold=None)
        options.update(changes)
        return await self.subject.retrieve("private question", **options)

    async def test_hit_reloads_text_and_only_stores_references(self):
        await self.retrieve()
        result = await self.retrieve()
        self.assertEqual(result[0].page_content, "Current SQL text")
        self.assertEqual(result[0].metadata["file_name"], "current.txt")
        self.assertEqual(self.retriever.ainvoke.await_count, 1)
        key = self.subject.key("private question", self.snapshot, 5, None)
        payload = self.cache.provider.get_sync(key)
        self.assertEqual(json.loads(payload)["hits"], [{"id": self.chunk_id, "score": .8}])
        self.assertNotIn("private", key + payload.decode())
        self.assertEqual(self.cache.metrics()["retrieval_hits"], 1)

    async def test_all_scope_and_policy_inputs_change_key(self):
        original = self.subject.key("same", self.snapshot, 5, None)
        for change in ({"org_id": uuid4()}, {"kb_id": uuid4()}, {"epoch": 2}, {"config_id": uuid4()},
                       {"config_hash": "new"}, {"model": "other"}, {"dimension": 12},
                       {"provider": "COHERE"}, {"preprocessing_version": "v2"}, {"distance": "other"}):
            self.assertNotEqual(original, self.subject.key("same", replace(self.snapshot, **change), 5, None))
        self.assertNotEqual(original, self.subject.key("same", self.snapshot, 6, None))
        self.assertNotEqual(original, self.subject.key("same", self.snapshot, 5, .7))
        self.assertNotEqual(original, self.subject.key("same ", self.snapshot, 5, None))
        await self.retrieve()
        await self.retrieve(snapshot=replace(self.snapshot, epoch=2))
        self.assertEqual(self.retriever.ainvoke.await_count, 2)

    async def test_missing_or_inactive_chunk_retrieves_fresh(self):
        await self.retrieve()
        self.store.load_active.return_value = None
        result = await self.retrieve()
        self.assertEqual(result[0].page_content, self.document.page_content)
        self.assertEqual(self.retriever.ainvoke.await_count, 2)
        self.assertEqual(self.cache.metrics()["retrieval_stale_entries"], 1)

    async def test_invalid_payloads_are_misses(self):
        key = self.subject.key("private question", self.snapshot, 5, None)
        malformed = [b"bad", b"[]", b"x" * 65537,
                     json.dumps({"schema": self.subject.SCHEMA, "hits": [{"id": self.chunk_id, "score": True}]}).encode(),
                     json.dumps({"schema": self.subject.SCHEMA, "hits": [{"id": self.chunk_id, "score": float("nan")}]}).encode(),
                     json.dumps({"schema": self.subject.SCHEMA, "hits": [{"id": "bad", "score": 1}]}).encode(),
                     json.dumps({"schema": self.subject.SCHEMA, "hits": [{"id": self.chunk_id, "score": 1}] * 2}).encode(),
                     json.dumps({"schema": self.subject.SCHEMA, "hits": [], "text": "forged"}).encode()]
        for value in malformed:
            self.cache.provider.set_sync(key, value, 30)
            await self.retrieve()
        self.assertEqual(self.retriever.ainvoke.await_count, len(malformed))
        self.store.load_active.assert_not_awaited()

    async def test_authentication_and_race_fail_closed(self):
        self.access.validate.side_effect = HTTPException(404)
        with self.assertRaises(HTTPException):
            await self.retrieve()
        self.assertEqual(self.cache.provider.values, {})
        self.access.validate.side_effect = None
        await self.retrieve()
        self.access.validate.side_effect = [None, HTTPException(409)]
        with self.assertRaises(HTTPException) as error:
            await self.retrieve()
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.retriever.ainvoke.await_count, 1)

    async def test_search_errors_and_database_errors_not_cached_or_swallowed(self):
        self.retriever.ainvoke.side_effect = RuntimeError("search failed")
        with self.assertRaises(RuntimeError):
            await self.retrieve()
        self.assertFalse(self.cache.provider.values)
        self.retriever.ainvoke.side_effect = None
        await self.retrieve()
        self.store.load_active.side_effect = SQLAlchemyError("database unavailable")
        with self.assertRaises(SQLAlchemyError):
            await self.retrieve()

    async def test_concurrent_requests_and_expiry(self):
        await asyncio.gather(*(self.retrieve() for _ in range(8)))
        self.assertEqual(self.retriever.ainvoke.await_count, 1)
        self.assertEqual(self.cache.metrics()["retrieval_hits"], 7)
        key = self.subject.key("private question", self.snapshot, 5, None)
        value, _ = self.cache.provider.values[key]
        self.cache.provider.values[key] = value, 0
        await self.retrieve()
        self.assertEqual(self.retriever.ainvoke.await_count, 2)

    async def test_noop_outage_and_negative_results(self):
        self.cache.provider = NoOpCacheProvider()
        await self.retrieve()
        await self.retrieve()
        self.assertEqual(self.retriever.ainvoke.await_count, 2)
        provider = NoOpCacheProvider()
        provider.enabled = True
        provider.get = AsyncMock(side_effect=ConnectionError())
        provider.set = AsyncMock(side_effect=ConnectionError())
        self.cache.provider = provider
        await self.retrieve()
        self.assertEqual(self.cache.metrics()["fallbacks"], 2)
        self.cache.provider = MemoryCache()
        self.retriever.ainvoke.return_value = []
        self.store.load_active.return_value = []
        self.assertEqual(await self.retrieve(), [])
        before = self.retriever.ainvoke.await_count
        self.assertEqual(await self.retrieve(), [])
        self.assertEqual(self.retriever.ainvoke.await_count, before)


if __name__ == "__main__":
    unittest.main()
