"""Cache only scoped chunk IDs/scores; reload all excerpts from current PostgreSQL."""
import hashlib
import hmac
import json
from math import isfinite
from uuid import UUID

from langchain_core.documents import Document


class RetrievalCache:
    SCHEMA = "retrieval-refs-v1"
    POLICY = "pgvector-exact-cosine-chunkid-v1;rerank=none;normalization=exact-v1"

    def __init__(self, cache, secret, ttl_seconds=300):
        if len(secret.get_secret_value()) < 32 or not 1 <= ttl_seconds <= 604800:
            raise ValueError("Invalid retrieval cache configuration")
        self.cache, self.secret, self.ttl = cache, secret, ttl_seconds

    def key(self, question, snapshot, top_k, threshold):
        if (not isinstance(question, str) or not question.strip() or type(top_k) is not int
                or not 1 <= top_k <= 100 or (threshold is not None and
                    (type(threshold) not in (int, float) or not isfinite(threshold) or not -1 <= threshold <= 1))):
            raise ValueError("Invalid retrieval cache request")
        config = {name: str(getattr(snapshot, name)) for name in ("config_id", "config_hash", "provider",
                  "model", "dimension", "distance", "preprocessing_version")}
        config.update(top_k=top_k, threshold=threshold, policy=self.POLICY)
        digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        question_hmac = hmac.new(self.secret.get_secret_value().encode(), question.encode(), "sha256").hexdigest()
        return f"mr:v1:retrieve:{snapshot.org_id}:{snapshot.kb_id}:{snapshot.epoch}:{digest}:{question_hmac}"

    def _decode(self, value, limit):
        try:
            if not isinstance(value, bytes) or len(value) > self.cache.MAX_VALUE_BYTES:
                raise ValueError
            payload = json.loads(value)
            if payload["schema"] != self.SCHEMA or set(payload) != {"schema", "hits"}:
                raise ValueError
            hits = payload["hits"]
            if not isinstance(hits, list) or len(hits) > limit:
                raise ValueError
            records = []
            for hit in hits:
                if not isinstance(hit, dict) or set(hit) != {"id", "score"}:
                    raise ValueError
                key, score = hit["id"], hit["score"]
                if (not isinstance(key, str) or str(UUID(key)) != key or type(score) not in (int, float)
                        or not isfinite(score) or not -1 <= score <= 1):
                    raise ValueError
                records.append((key, score))
            if len({key for key, _ in records}) != len(records):
                raise ValueError
            return records
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            self.cache.record("retrieval_invalid_values")
            return None

    async def retrieve(self, question, *, snapshot, access, store, retriever, top_k, threshold=None):
        if not self.cache.enabled:
            return await retriever.ainvoke(question)
        key = self.key(question, snapshot, top_k, threshold)
        async with self.cache.flight(key):
            # Reauthorize after a possible single-flight wait, before any cache access.
            await access.validate(snapshot)
            value = await self.cache.get(key)
            records = self._decode(value, top_k) if value is not None else None
            if records is not None:
                hits = await store.load_active(records)
                if hits is not None:
                    await access.validate(snapshot)
                    self.cache.record("retrieval_hits")
                    return [Document(page_content=hit.text, metadata={**hit.metadata, "chunk_id": hit.id,
                                                                     "score": score})
                            for hit, (_, score) in zip(hits, records)]
                self.cache.record("retrieval_stale_entries")
            self.cache.record("retrieval_misses")
            self.cache.record("retrieval_search_calls")
            documents = await retriever.ainvoke(question)
            await access.validate(snapshot)
            payload = json.dumps({"schema": self.SCHEMA, "hits": [
                {"id": doc.metadata["chunk_id"], "score": doc.metadata["score"]} for doc in documents
            ]}, allow_nan=False, separators=(",", ":")).encode()
            # Refuse invalid provider/search output instead of persisting a broken entry.
            if self._decode(payload, top_k) is not None:
                await self.cache.set(key, payload, self.ttl)
            return documents
