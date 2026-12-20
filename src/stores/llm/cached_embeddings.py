"""Exact-query LangChain wrapper. Authorization must precede construction/use."""
import hashlib
import hmac
import json
from array import array
from dataclasses import dataclass, field
from math import isfinite
from uuid import UUID

from langchain_core.embeddings import Embeddings
from pydantic import SecretStr

from services.cache_service import CacheService


@dataclass(frozen=True)
class EmbeddingCacheScope:
    org_id: UUID
    config_hash: str
    provider: str
    model: str
    dimension: int
    preprocessing_version: str
    normalization_version: str = "exact-v1"


@dataclass(frozen=True)
class CachedQueryEmbeddings(Embeddings):
    delegate: Embeddings = field(repr=False)
    cache: CacheService = field(repr=False)
    scope: EmbeddingCacheScope
    secret: SecretStr = field(repr=False)
    ttl_seconds: int = 86400

    def __post_init__(self):
        if (not isinstance(self.scope.org_id, UUID) or self.scope.dimension < 1 or self.ttl_seconds < 1
                or len(self.secret.get_secret_value()) < 32 or not self.scope.config_hash
                or not self.scope.preprocessing_version or not self.scope.normalization_version
                or getattr(self.delegate, "backend", None) != self.scope.provider
                or getattr(self.delegate, "model_name", None) != self.scope.model
                or getattr(self.delegate, "dimensions", None) not in (None, self.scope.dimension)):
            raise ValueError("Embedding cache requires a verified matching scope")

    @property
    def backend(self):
        return self.scope.provider

    @property
    def model_name(self):
        return self.scope.model

    @property
    def dimensions(self):
        return self.scope.dimension

    def key(self, question):
        if not isinstance(question, str) or not question.strip():
            raise ValueError("A nonempty query is required")
        # Identity normalization deliberately preserves the provider's exact input.
        config = {name: getattr(self.scope, name) for name in ("config_hash", "provider", "model", "dimension",
                  "preprocessing_version", "normalization_version")}
        config_hash = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        digest = hmac.new(self.secret.get_secret_value().encode(), question.encode(), "sha256").hexdigest()
        return f"mr:v1:embed:{self.scope.org_id}:{config_hash}:{digest}"

    def _validate(self, vector):
        try:
            if (not isinstance(vector, list) or len(vector) != self.dimensions
                    or any(type(v) not in (int, float) or not isfinite(v) for v in vector)):
                raise ValueError
            # Match pgvector's finite, nonzero float32 representation before caching.
            values = array("f", vector)
            if not all(map(isfinite, values)) or not any(values):
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Invalid query embedding") from None
        return vector

    def _decode(self, payload):
        if payload is None:
            return None
        try:
            if not isinstance(payload, bytes) or len(payload) > self.cache.MAX_VALUE_BYTES:
                raise ValueError
            value = json.loads(payload)
            if (value["schema"] != "query-embedding-v1" or type(value["dimension"]) is not int
                    or value["dimension"] != self.dimensions):
                raise ValueError
            return self._validate(value["vector"])
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            self.cache.record("invalid_values")
            return None

    def _encode(self, vector):
        self._validate(vector)
        return json.dumps({"schema": "query-embedding-v1", "dimension": self.dimensions,
                           "vector": vector}, allow_nan=False, separators=(",", ":")).encode()

    async def aembed_query(self, text, **kwargs):
        if not self.cache.enabled:
            return await self.delegate.aembed_query(text, **kwargs)
        key = self.key(text)
        async with self.cache.flight(key):
            vector = self._decode(await self.cache.get(key))
            if vector is not None:
                self.cache.record("hits")
                return vector
            self.cache.record("misses")
            self.cache.record("provider_calls")
            vector = await self.delegate.aembed_query(text, **kwargs)
            payload = self._encode(vector)
            await self.cache.set(key, payload, self.ttl_seconds)
            return vector

    def embed_query(self, text, **kwargs):
        if not self.cache.enabled:
            return self.delegate.embed_query(text, **kwargs)
        key = self.key(text)
        with self.cache.flight_sync(key):
            vector = self._decode(self.cache.get_sync(key))
            if vector is not None:
                self.cache.record("hits")
                return vector
            self.cache.record("misses")
            self.cache.record("provider_calls")
            vector = self.delegate.embed_query(text, **kwargs)
            payload = self._encode(vector)
            self.cache.set_sync(key, payload, self.ttl_seconds)
            return vector

    def embed_documents(self, texts, **kwargs):
        return self.delegate.embed_documents(texts, **kwargs)

    async def aembed_documents(self, texts, **kwargs):
        return await self.delegate.aembed_documents(texts, **kwargs)
