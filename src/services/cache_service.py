"""Fail-open optional cache; bounded per-process single-flight and content-free metrics."""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from threading import Lock
from time import perf_counter

from stores.cache import CacheInterface


class CacheService:
    MAX_VALUE_BYTES = 65536
    MAX_FLIGHTS = 512

    def __init__(self, provider: CacheInterface, *, wait_seconds=1):
        self.provider = provider
        self.wait_seconds = wait_seconds
        self._metrics, self._guard = Counter(), Lock()
        self._async_flights, self._sync_flights = {}, {}

    @property
    def enabled(self):
        return self.provider.enabled

    def record(self, event, amount=1):
        with self._guard:
            self._metrics[event] += amount

    def metrics(self):
        with self._guard:
            return dict(self._metrics)

    async def _call(self, operation, *args):
        start = perf_counter()
        try:
            return await getattr(self.provider, operation)(*args)
        except Exception:
            self.record("errors")
            self.record("fallbacks")
            return None
        finally:
            self.record("operation_ms", (perf_counter() - start) * 1000)

    def _call_sync(self, operation, *args):
        start = perf_counter()
        try:
            return getattr(self.provider, operation + "_sync")(*args)
        except Exception:
            self.record("errors")
            self.record("fallbacks")
            return None
        finally:
            self.record("operation_ms", (perf_counter() - start) * 1000)

    async def get(self, key):
        return await self._call("get", key)

    async def set(self, key, value, ttl_seconds):
        if len(value) <= self.MAX_VALUE_BYTES:
            await self._call("set", key, value, ttl_seconds)

    async def delete(self, key):
        await self._call("delete", key)

    def get_sync(self, key):
        return self._call_sync("get", key)

    def set_sync(self, key, value, ttl_seconds):
        if len(value) <= self.MAX_VALUE_BYTES:
            self._call_sync("set", key, value, ttl_seconds)

    def delete_sync(self, key):
        self._call_sync("delete", key)

    def _retain(self, flights, key, factory):
        with self._guard:
            if key not in flights:
                if len(flights) >= self.MAX_FLIGHTS:
                    return None
                flights[key] = [factory(), 0]
            entry = flights[key]
            entry[1] += 1
            return entry

    def _release(self, flights, key, entry):
        with self._guard:
            entry[1] -= 1
            if entry[1] == 0:
                del flights[key]

    @asynccontextmanager
    async def flight(self, key):
        entry = self._retain(self._async_flights, key, asyncio.Lock)
        acquired = False
        try:
            if entry:
                try:
                    await asyncio.wait_for(entry[0].acquire(), self.wait_seconds)
                    acquired = True
                except asyncio.TimeoutError:
                    self.record("flight_timeouts")
            yield
        finally:
            if acquired:
                entry[0].release()
            if entry:
                self._release(self._async_flights, key, entry)

    @contextmanager
    def flight_sync(self, key):
        entry = self._retain(self._sync_flights, key, Lock)
        acquired = False
        try:
            if entry:
                acquired = entry[0].acquire(timeout=self.wait_seconds)
                if not acquired:
                    self.record("flight_timeouts")
            yield
        finally:
            if acquired:
                entry[0].release()
            if entry:
                self._release(self._sync_flights, key, entry)

    async def close(self):
        await self.provider.close()
