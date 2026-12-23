"""MR18_INTEGRATION=1: a fresh password-protected, disposable Redis container."""
import asyncio
import json
import os
import secrets
import subprocess
import time
import unittest
from pathlib import Path

from helpers.cache_config import CacheOptions
from services.cache_service import CacheService
from stores.cache.RedisCacheProvider import RedisCacheProvider
from test_embedding_cache import SECRET, Model, wrapper

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv("MR18_INTEGRATION") == "1", "requires disposable Redis/Docker")
class RedisEmbeddingCacheTests(unittest.TestCase):
    def test_retrieval_references_expire_and_outage_retrieves_fresh(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from uuid import uuid4
        from langchain_core.documents import Document
        from repositories.rag_repository import KnowledgeSnapshot
        from services.retrieval_cache import RetrievalCache
        from stores.vectordb.schemes import RetrievedDocument
        async def exercise():
            cache = CacheService(RedisCacheProvider(self.options))
            subject = RetrievalCache(cache, SECRET, 1)
            snapshot = KnowledgeSnapshot(uuid4(), uuid4(), 1, uuid4(), "OPENAI", "test", 1024, "cosine", "v1", "config")
            key = str(uuid4())
            doc = Document(page_content="Synthetic SQL text", metadata={"chunk_id": key, "score": .8})
            retriever = SimpleNamespace(ainvoke=AsyncMock(return_value=[doc]))
            access = SimpleNamespace(validate=AsyncMock())
            store = SimpleNamespace(load_active=AsyncMock(return_value=[
                RetrievedDocument(id=key, text=doc.page_content, score=.8, metadata={})]))
            async def retrieve():
                return await subject.retrieve("Synthetic query", snapshot=snapshot, access=access,
                                              store=store, retriever=retriever, top_k=5)
            try:
                first, second = await retrieve(), await retrieve()
                self.assertEqual(first[0].page_content, second[0].page_content)
                self.assertEqual(retriever.ainvoke.await_count, 1)
                redis_key = subject.key("Synthetic query", snapshot, 5, None)
                self.assertGreater(cache.provider.sync_client.pttl(redis_key), 0)
                self.assertNotIn(b"Synthetic SQL text", cache.provider.sync_client.get(redis_key))
                await asyncio.sleep(1.1)
                await retrieve()
                self.assertEqual(retriever.ainvoke.await_count, 2)
                subprocess.check_output(["docker", "stop", self.container], text=True)
                start = time.monotonic()
                await retrieve()
                self.assertLess(time.monotonic() - start, 2)
                self.assertEqual(retriever.ainvoke.await_count, 3)
                self.assertGreaterEqual(cache.metrics()["fallbacks"], 2)
            finally:
                await cache.close()
        asyncio.run(exercise())

    def setUp(self):
        super().setUp()
        cls = self
        image = subprocess.check_output(["docker", "compose", "-f", str(ROOT / "docker/docker-compose.yml"),
            "--profile", "queue", "config", "--images", "redis-cache"], text=True).strip()
        password = secrets.token_hex(32)
        policy=getattr(cls,"eviction_policy","allkeys-lru")
        if policy not in ("allkeys-lru","noeviction"):
            raise ValueError("Invalid fixture eviction policy")
        cls.container = subprocess.check_output(["docker", "run", "--rm", "-d", "-p", "127.0.0.1::6379",
            "-e", "CACHE_TEST_PASSWORD", image, "sh", "-ec",
            'exec redis-server --save "" --appendonly no --maxmemory 16mb --maxmemory-policy ' + policy + ' --requirepass "$CACHE_TEST_PASSWORD"'],
            env=dict(os.environ, CACHE_TEST_PASSWORD=password), text=True).strip()
        cls.addCleanup(subprocess.run, ["docker", "rm", "-fv", cls.container], capture_output=True)  # -v: its unnamed volume too
        port = json.loads(subprocess.check_output(["docker", "inspect", cls.container], text=True))[0][
            "NetworkSettings"]["Ports"]["6379/tcp"][0]["HostPort"]
        cls.options = CacheOptions(CACHE_BACKEND="REDIS", CACHE_REDIS_URL=f"redis://:{password}@127.0.0.1:{port}/0",
                                  CACHE_HMAC_KEY=SECRET, CACHE_OPERATION_TIMEOUT_SECONDS=.2,
                                  CACHE_CONNECT_TIMEOUT_SECONDS=.2)
        provider = RedisCacheProvider(cls.options)
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    provider.sync_client.ping()
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Disposable Redis did not become ready") from None
                    time.sleep(.1)
        finally:
            asyncio.run(provider.close())

    def test_real_redis_sync_async_hit_ttl_and_delete(self):
        async def exercise():
            provider = RedisCacheProvider(self.options)
            service = CacheService(provider)
            embeddings = wrapper(cache=service)
            try:
                first = await embeddings.aembed_query("synthetic question")
                self.assertEqual(embeddings.embed_query("synthetic question"), first)
                self.assertEqual(embeddings.delegate.calls, 1)
                key = embeddings.key("synthetic question")
                self.assertGreater(provider.sync_client.ttl(key), 0)
                await service.delete(key)
                await embeddings.aembed_query("synthetic question")
                self.assertEqual(embeddings.delegate.calls, 2)
                payload = provider.sync_client.get(key)
                provider.set_sync(key, payload, 1)
                await asyncio.sleep(1.1)
                await embeddings.aembed_query("synthetic question")
                self.assertEqual(embeddings.delegate.calls, 3)
                keys = provider.sync_client.keys("mr:v1:embed:*")
                self.assertTrue(keys)
                self.assertNotIn(b"synthetic question", b"".join(keys) + payload)
            finally:
                await service.close()
        asyncio.run(exercise())

    def test_real_redis_outage_is_bounded_and_bypasses_cache(self):
        async def exercise():
            service = CacheService(RedisCacheProvider(self.options))
            embeddings = wrapper(Model(), service)
            try:
                first = await embeddings.aembed_query("outage question")
                subprocess.check_output(["docker", "stop", self.container], text=True)
                start = time.monotonic()
                self.assertEqual(await embeddings.aembed_query("outage question"), first)
                self.assertLess(time.monotonic() - start, 2)
                self.assertEqual(embeddings.delegate.calls, 2)
                self.assertGreaterEqual(service.metrics()["fallbacks"], 1)
            finally:
                await service.close()
        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
