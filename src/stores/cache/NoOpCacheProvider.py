class NoOpCacheProvider:
    enabled = False

    async def get(self, key):
        return None

    async def set(self, key, value, ttl_seconds):
        pass

    async def delete(self, key):
        pass

    def get_sync(self, key):
        return None

    def set_sync(self, key, value, ttl_seconds):
        pass

    def delete_sync(self, key):
        pass

    async def close(self):
        pass
