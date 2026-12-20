"""Optional static-answer cache (MR-32): off by default, first turns of public channels only.

The key binds the organization, channel and integration (one API key or one widget),
assistant ID and revision, KB content epoch and embedding config, prompt/model/generation
settings and an HMAC of the normalized question. The value holds only the answer text and
chunk IDs/scores; excerpts are reloaded from PostgreSQL and the entry is ignored if any
chunk is no longer active. Not-found and failed answers are never stored.
"""
import hashlib
import hmac
import json
import unicodedata
from dataclasses import dataclass
from math import isfinite
from pathlib import PureWindowsPath
from uuid import UUID

from stores.vectordb.schemes import RetrievedDocument

PUBLIC_CHANNELS = ("api", "widget")


@dataclass(frozen=True)
class AnswerCacheScope:
    """Server-derived; never built from request bodies."""
    channel: str
    integration_id: str
    assistant_id: UUID
    assistant_revision: int

    def __post_init__(self):
        if (self.channel not in PUBLIC_CHANNELS or not isinstance(self.integration_id, str)
                or not 1 <= len(self.integration_id) <= 255 or not isinstance(self.assistant_id, UUID)
                or type(self.assistant_revision) is not int or self.assistant_revision < 1):
            raise ValueError("Answer cache is limited to public API/widget integrations")


def normalize_question(question):
    # Exact match after Unicode NFC and whitespace collapse; case and wording still matter.
    return " ".join(unicodedata.normalize("NFC", question).split())


def eligible(settings, cache, assistant_settings, scope, history):
    """True only when every opt-in holds and the turn has no conversation state."""
    return bool(getattr(settings, "CACHE_ANSWER_ENABLED", False) and cache is not None and cache.enabled
                and getattr(assistant_settings, "answer_cache", False) and not history
                and scope.channel in PUBLIC_CHANNELS)


class AnswerCache:
    SCHEMA = "answer-v1"
    MAX_SOURCES = 100

    def __init__(self, cache, secret, ttl_seconds=120):
        if secret is None or len(secret.get_secret_value()) < 32 or not 1 <= ttl_seconds <= 300:
            raise ValueError("Invalid answer cache configuration")
        self.cache, self.secret, self.ttl = cache, secret, ttl_seconds

    def key(self, question, *, snapshot, scope, prompt_version, settings, top_k, threshold):
        question = normalize_question(question) if isinstance(question, str) else ""
        if not question or not isinstance(scope, AnswerCacheScope):
            raise ValueError("Invalid answer cache request")
        assistant_id, assistant_revision = scope.assistant_id, scope.assistant_revision
        context = {"channel": scope.channel, "integration": scope.integration_id, "assistant": str(assistant_id),
            "revision": assistant_revision, "kb": str(snapshot.kb_id), "epoch": snapshot.epoch,
            "config_id": str(snapshot.config_id), "config_hash": snapshot.config_hash, "prompt": prompt_version,
            "backend": settings.GENERATION_BACKEND, "model": settings.GENERATION_MODEL_ID,
            "max_tokens": getattr(settings, "GENERATION_DEFAULT_MAX_TOKENS", None),
            "temperature": getattr(settings, "GENERATION_DEFAULT_TEMPERATURE", None),
            "top_k": top_k, "threshold": threshold, "schema": self.SCHEMA}
        digest = hashlib.sha256(json.dumps(context, sort_keys=True, default=str).encode()).hexdigest()
        question_hmac = hmac.new(self.secret.get_secret_value().encode(), question.encode(), "sha256").hexdigest()
        return (f"mr:v1:answer:{snapshot.org_id}:{assistant_id}:{snapshot.epoch}:{assistant_revision}:"
                f"{digest}:{question_hmac}")

    def encode(self, answer, sources):
        payload = json.dumps({"schema": self.SCHEMA, "answer": answer,
            "sources": [{"id": str(s.id), "score": s.score} for s in sources]},
            allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()
        return payload if self.decode(payload) is not None else None

    def decode(self, value):
        try:
            if not isinstance(value, bytes) or len(value) > self.cache.MAX_VALUE_BYTES:
                raise ValueError
            payload = json.loads(value)
            if not isinstance(payload, dict) or set(payload) != {"schema", "answer", "sources"} or payload["schema"] != self.SCHEMA:
                raise ValueError
            answer, sources = payload["answer"], payload["sources"]
            if (not isinstance(answer, str) or not answer.strip() or len(answer) > 200000 or "\x00" in answer
                    or not isinstance(sources, list) or not 1 <= len(sources) <= self.MAX_SOURCES):
                raise ValueError
            records = []
            for source in sources:
                if not isinstance(source, dict) or set(source) != {"id", "score"}:
                    raise ValueError
                key, score = source["id"], source["score"]
                if (not isinstance(key, str) or str(UUID(key)) != key or type(score) not in (int, float)
                        or not isfinite(score) or not -1 <= score <= 1):
                    raise ValueError
                records.append((key, score))
            if len({key for key, _ in records}) != len(records):
                raise ValueError
            return answer, records
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            self.cache.record("answer_invalid_values")
            return None

    async def lookup(self, key, store):
        value = await self.cache.get(key)
        if value is None:
            return None
        decoded = self.decode(value)
        if decoded is None:
            return None
        answer, records = decoded
        hits = await store.load_active(records)
        if hits is None:
            # A cited chunk was deleted or replaced: never serve the old answer.
            self.cache.record("answer_stale_entries")
            return None
        sources = []
        for hit, (_, score) in zip(hits, records):
            name = hit.metadata.get("file_name")
            metadata = {**hit.metadata, "chunk_id": hit.id, "score": score,
                        "file_name": PureWindowsPath(name).name if isinstance(name, str) else None}
            sources.append(RetrievedDocument(id=str(hit.id), text=hit.text, score=score, metadata=metadata))
        return answer, sources

    async def store(self, key, answer, sources):
        if not sources:
            return
        payload = self.encode(answer, sources)
        if payload is not None:
            await self.cache.set(key, payload, self.ttl)
