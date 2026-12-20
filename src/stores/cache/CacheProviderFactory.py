from .NoOpCacheProvider import NoOpCacheProvider


class CacheProviderFactory:
    def __init__(self, settings):
        self.settings = settings

    def create(self):
        backend = getattr(self.settings, "CACHE_BACKEND", "NOOP")
        if backend == "NOOP":
            return NoOpCacheProvider()
        if backend == "REDIS":
            from .RedisCacheProvider import RedisCacheProvider
            return RedisCacheProvider(self.settings)
        raise ValueError("Unknown cache backend")
