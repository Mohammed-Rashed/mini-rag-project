"""Separate bounded sync/async pools; no connection at construction and no retry."""
import asyncio

from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.retry import Retry


class RedisCacheProvider:
    enabled = True

    def __init__(self, settings):
        self.timeout = settings.CACHE_OPERATION_TIMEOUT_SECONDS
        options = dict(socket_connect_timeout=settings.CACHE_CONNECT_TIMEOUT_SECONDS,
                       socket_timeout=self.timeout, max_connections=settings.CACHE_MAX_CONNECTIONS,
                       decode_responses=False, retry_on_timeout=False)
        url = settings.CACHE_REDIS_URL.get_secret_value()
        self.client = AsyncRedis.from_url(url, retry=AsyncRetry(NoBackoff(), 0), **options)
        self.sync_client = Redis.from_url(url, retry=Retry(NoBackoff(), 0), **options)

    async def get(self, key):
        return await asyncio.wait_for(self.client.get(key), self.timeout)

    async def set(self, key, value, ttl_seconds):
        await asyncio.wait_for(self.client.set(key, value, ex=ttl_seconds), self.timeout)

    async def delete(self, key):
        await asyncio.wait_for(self.client.delete(key), self.timeout)

    def get_sync(self, key):
        return self.sync_client.get(key)

    def set_sync(self, key, value, ttl_seconds):
        self.sync_client.set(key, value, ex=ttl_seconds)

    def delete_sync(self, key):
        self.sync_client.delete(key)

    async def close(self):
        try:
            await self.client.aclose()
        finally:
            await asyncio.to_thread(self.sync_client.close)
