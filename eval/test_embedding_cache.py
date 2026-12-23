"""MR-18 deterministic checks; in-memory storage exists only in these tests."""
import asyncio
import json
import time
import unittest
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.embeddings import Embeddings
from pydantic import SecretStr

from helpers.cache_config import CacheOptions
from helpers.config import Settings
from services.cache_service import CacheService
from stores.cache import CacheProviderFactory, NoOpCacheProvider
from stores.cache.RedisCacheProvider import RedisCacheProvider
from stores.llm.cached_embeddings import CachedQueryEmbeddings, EmbeddingCacheScope

SECRET = SecretStr("independent-random-test-secret-value-123456789")


class MemoryCache(NoOpCacheProvider):
    enabled = True

    def __init__(self):
        self.values = {}

    def get_sync(self, key):
        value, expiry = self.values.get(key, (None, 0))
        return value if expiry > time.monotonic() else None

    def set_sync(self, key, value, ttl_seconds):
        self.values[key] = value, time.monotonic() + ttl_seconds

    def delete_sync(self, key):
        self.values.pop(key, None)

    async def get(self, key):
        return self.get_sync(key)

    async def set(self, key, value, ttl_seconds):
        self.set_sync(key, value, ttl_seconds)

    async def delete(self, key):
        self.delete_sync(key)


class Model(Embeddings):
    backend, model_name, dimensions = "OPENAI", "test", 2

    def __init__(self):
        self.calls, self.delay, self.error = 0, 0, None
        self.vector = [1., .5]

    def embed_query(self, text, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.vector.copy()

    async def aembed_query(self, text, **kwargs):
        await asyncio.sleep(self.delay)
        return self.embed_query(text, **kwargs)

    def embed_documents(self, texts, **kwargs):
        return [self.embed_query(text) for text in texts]


def wrapper(model=None, cache=None, scope=None, secret=SECRET):
    return CachedQueryEmbeddings(model or Model(), cache or CacheService(MemoryCache()),
        scope or EmbeddingCacheScope(uuid4(), "config-a", "OPENAI", "test", 2, "v1"), secret, 20)


class CacheConfigurationTests(unittest.TestCase):
    def test_sync_concurrency_and_failure_bypass(self):
        embeddings = wrapper()
        original = embeddings.delegate.embed_query
        def slow(text, **kwargs):
            time.sleep(.02)
            return original(text, **kwargs)
        with patch.object(embeddings.delegate, "embed_query", side_effect=slow), ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(embeddings.embed_query, ["same"] * 6))
        self.assertEqual(embeddings.delegate.calls, 1)
        self.assertTrue(all(r == [1, .5] for r in results))
        self.assertFalse(embeddings.cache._sync_flights)
        with patch.object(embeddings.cache.provider, "get_sync", side_effect=ConnectionError), \
             patch.object(embeddings.cache.provider, "set_sync", side_effect=ConnectionError):
            self.assertEqual(embeddings.embed_query("other"), [1, .5])
        self.assertEqual(embeddings.cache.metrics()["fallbacks"], 2)

    def test_default_noop_and_required_secret_validation(self):
        self.assertIsInstance(CacheProviderFactory(SimpleNamespace()).create(), NoOpCacheProvider)
        for values in ({"CACHE_BACKEND": "REDIS"}, {"CACHE_BACKEND": "bad"},
                       {"CACHE_OPERATION_TIMEOUT_SECONDS": float("inf")}, {"CACHE_MAX_CONNECTIONS": 0},
                       {"CACHE_EMBEDDING_TTL_SECONDS": 0}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                CacheOptions(**values)
        for url in ("redis://localhost/0", "https://:private@localhost/0", "redis://:private@localhost/0?socket_timeout=99"):
            with self.assertRaises(ValueError) as error:
                CacheOptions(CACHE_REDIS_URL=url)
            self.assertNotIn("private", str(error.exception))

    def test_settings_accept_cache_and_redact_secrets(self):
        settings = Settings(_env_file=None, App_name="test", App_version="1", OPENAI_API_KEY="unused",
            File_ALLOWED_TYPES=["text/plain"], File_MAX_SIZE=1, File_DEFAULT_CHUNK_SIZE=800,
            MONGO_URL="mongodb://localhost", MONGO_DB_NAME="test", CACHE_BACKEND="REDIS",
            CACHE_REDIS_URL="redis://:private-password@localhost/0", CACHE_HMAC_KEY=SECRET)
        self.assertNotIn("private-password", repr(settings))
        self.assertNotIn(SECRET.get_secret_value(), settings.model_dump_json())

    def test_sync_hit_and_document_bypass(self):
        embeddings = wrapper()
        first = embeddings.embed_query("private question")
        first[0] = 9
        self.assertEqual(embeddings.embed_query("private question"), [1, .5])
        self.assertEqual(embeddings.delegate.calls, 1)
        embeddings.embed_documents(["document", "document"])
        self.assertEqual(embeddings.delegate.calls, 3)
        self.assertNotIn("private question", embeddings.key("private question"))
        self.assertNotIn("private question", repr(embeddings.cache.metrics()))
        self.assertNotIn(SECRET.get_secret_value(), repr(embeddings))


class EmbeddingCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_cache_closes_on_shutdown_and_startup_failure(self):
        from fastapi import FastAPI
        from unittest.mock import MagicMock
        import main
        settings = SimpleNamespace(MIGRATION_READ_ONLY=False, DB_BACKEND="MONGODB", DATABASE_URL=None,
            MIGRATION_LEGACY_ROUTES=False, MONGO_URL="mongodb://localhost", MONGO_DB_NAME="test",
            VECTOR_DB_BACKEND="QDRANT", REGISTRATION_OPEN=False, PLATFORM_COMPANY=None)
        for failure in (False, True):
            app, backend = FastAPI(), NoOpCacheProvider()
            backend.close = AsyncMock()
            with patch.object(main, "get_settings", return_value=settings), \
                 patch.object(main, "AsyncIOMotorClient", return_value=MagicMock()), \
                 patch.object(main, "CacheProviderFactory") as factory, \
                 patch.object(main, "VectorDBProviderFactory"), \
                 patch.object(main, "configure_llm_clients", side_effect=RuntimeError("startup") if failure else None):
                factory.return_value.create.return_value = backend
                try:
                    async with main.lifespan(app):
                        self.assertIs(app.state.embedding_cache.provider, backend)
                except RuntimeError:
                    self.assertTrue(failure)
                backend.close.assert_awaited_once()
                self.assertFalse(hasattr(app.state, "embedding_cache"))

    async def test_async_and_sync_share_serialized_values(self):
        embeddings = wrapper()
        self.assertEqual(await embeddings.aembed_query("same"), embeddings.embed_query("same"))
        self.assertEqual(embeddings.delegate.calls, 1)
        self.assertEqual(embeddings.cache.metrics()["hits"], 1)
        self.assertEqual(embeddings.cache.metrics()["misses"], 1)

    async def test_tenant_model_dimension_revision_and_secret_are_separate(self):
        first = wrapper()
        await first.aembed_query("same")
        variants = [replace(first.scope, **change) for change in (
            {"org_id": uuid4()}, {"config_hash": "new"}, {"provider": "COHERE"}, {"model": "other"},
            {"dimension": 3}, {"preprocessing_version": "v2"}, {"normalization_version": "exact-v2"})]
        for scope in variants:
            model = Model()
            model.backend, model.model_name, model.dimensions = scope.provider, scope.model, scope.dimension
            model.vector = [1.] * scope.dimension
            other = wrapper(model, first.cache, scope)
            await other.aembed_query("same")
            self.assertNotEqual(first.key("same"), other.key("same"))
            self.assertEqual(model.calls, 1)
        other = wrapper(first.delegate, first.cache, first.scope, SecretStr("rotated-test-secret" * 3))
        await other.aembed_query("same")
        self.assertEqual(first.delegate.calls, 2)
        await first.aembed_query("same ")
        self.assertEqual(first.delegate.calls, 3)

    async def test_expiration_and_delete_are_misses(self):
        embeddings = wrapper()
        await embeddings.aembed_query("same")
        key = embeddings.key("same")
        value, _ = embeddings.cache.provider.values[key]
        embeddings.cache.provider.values[key] = value, 0
        await embeddings.aembed_query("same")
        await embeddings.cache.delete(key)
        await embeddings.aembed_query("same")
        self.assertEqual(embeddings.delegate.calls, 3)

    async def test_corrupt_cached_vectors_are_replaced(self):
        embeddings = wrapper()
        for value in (b"bad JSON", b"null", b"{}", b"x" * 65537,
                      json.dumps({"schema": "wrong", "dimension": 2, "vector": [1, .5]}).encode(),
                      json.dumps({"schema": "query-embedding-v1", "dimension": 2, "vector": [False, 1]}).encode(),
                      json.dumps({"schema": "query-embedding-v1", "dimension": 2, "vector": [0, 0]}).encode()):
            embeddings.cache.provider.set_sync(embeddings.key("same"), value, 20)
            self.assertEqual(await embeddings.aembed_query("same"), [1, .5])
        self.assertEqual(embeddings.delegate.calls, 7)
        self.assertEqual(embeddings.cache.metrics()["invalid_values"], 7)

    async def test_errors_invalid_vectors_and_cancellation_never_cached(self):
        embeddings = wrapper()
        for invalid in ([1], [0, 0], [True, 1], [float("nan"), 1], [float("inf"), 1], [1e40, 1], [1e-50, 0]):
            embeddings.delegate.vector = invalid
            with self.assertRaises(ValueError):
                await embeddings.aembed_query("same")
        embeddings.delegate.error = RuntimeError("provider failed")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await embeddings.aembed_query("same")
        embeddings.delegate.error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await embeddings.aembed_query("same")
        self.assertEqual(embeddings.cache.provider.values, {})
        self.assertEqual(embeddings.cache._async_flights, {})

    async def test_singleflight_and_bounded_wait_cleanup(self):
        embeddings = wrapper()
        embeddings.delegate.delay = .02
        results = await asyncio.gather(*(embeddings.aembed_query("same") for _ in range(10)))
        self.assertTrue(all(r == [1, .5] for r in results))
        self.assertEqual(embeddings.delegate.calls, 1)
        self.assertEqual(embeddings.cache.metrics()["hits"], 9)
        self.assertFalse(embeddings.cache._async_flights)
        embeddings.cache.wait_seconds = .01
        async with embeddings.cache.flight("busy"):
            async with embeddings.cache.flight("busy"):
                pass
        self.assertEqual(embeddings.cache.metrics()["flight_timeouts"], 1)
        self.assertFalse(embeddings.cache._async_flights)

    async def test_noop_and_failed_cache_continue_with_provider(self):
        embeddings = wrapper(cache=CacheService(NoOpCacheProvider()))
        await embeddings.aembed_query("same")
        await embeddings.aembed_query("same")
        self.assertEqual(embeddings.delegate.calls, 2)
        broken = NoOpCacheProvider()
        broken.enabled = True
        broken.get = AsyncMock(side_effect=ConnectionError("private-url"))
        broken.set = AsyncMock(side_effect=ConnectionError("private-url"))
        embeddings = wrapper(cache=CacheService(broken))
        self.assertEqual(await embeddings.aembed_query("same"), [1, .5])
        self.assertEqual(embeddings.cache.metrics()["fallbacks"], 2)
        self.assertNotIn("private", repr(embeddings.cache.metrics()))

    async def test_redis_timeouts_and_pool_bounds(self):
        options = CacheOptions(CACHE_BACKEND="REDIS", CACHE_REDIS_URL="redis://:private@localhost/0",
                               CACHE_HMAC_KEY=SECRET, CACHE_OPERATION_TIMEOUT_SECONDS=.01, CACHE_MAX_CONNECTIONS=2)
        provider = RedisCacheProvider(options)
        self.assertEqual(provider.client.connection_pool.max_connections, 2)
        self.assertEqual(provider.sync_client.connection_pool.max_connections, 2)
        async def stall(*args, **kwargs):
            await asyncio.sleep(10)
        with patch.object(provider.client, "get", side_effect=stall):
            start = time.monotonic()
            self.assertIsNone(await CacheService(provider).get("key"))
            self.assertLess(time.monotonic() - start, .5)
        await provider.close()


if __name__ == "__main__":
    unittest.main()
