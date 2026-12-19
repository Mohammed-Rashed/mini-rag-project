"""Check and stage one pgvector generation for reconciled legacy versions."""
from hashlib import sha256
from itertools import islice

from sqlalchemy.exc import SQLAlchemyError

from helpers.config import get_settings
from models.relational import LEGACY_ORG_ID
from repositories.embedding_repository import DIMENSION
from stores.vectordb import VectorDBProviderFactory, VectorRecord, VectorScope


# Same input as the existing document indexer: unchanged, nonempty chunk text.
PREPROCESSING_VERSION = "v1"
MAX_EMBEDDING_BATCH = 50


class VectorBackfill:
    def __init__(self, migration, config_id, max_chunks=None):
        self.migration = migration
        self.repo = migration.repo
        self.config_id = config_id
        self.chunks = migration.verified_chunks
        self.kbs = {v.target_id: v.values["kb_id"] for v in migration.assets.values()}
        self.versions = {
            version: {
                "version_id": str(version), "kb_id": str(kb), "expected": len(self.chunks[version]),
                "attempted": 0, "inserted": 0,
            }
            for version, kb in self.kbs.items()
        }
        self.stats = migration.report["vectors"] = {
            "embedding_config_id": str(config_id), "versions": list(self.versions.values()),
            "max_chunks": max_chunks, "attempted": 0, "calls": 0, "inserted": 0,
            "complete": False,
        }
        self.errors = migration.report["errors"]

    def error(self, code, version=None):
        error = {"code": code}
        if version is not None:
            error["version_id"] = str(version)
            self.versions[version]["error"] = code
        self.errors.append(error)

    async def inventory(self):
        pending = {v: set(self.chunks[v]) for v in self.versions}
        for stats in self.versions.values():
            stats.update(actual=0, invalid=0)
        rows = await self.repo.vector_inventory(self.config_id, set(self.kbs.values()))
        unexpected = 0
        for version, chunk, valid in rows:
            if version not in pending or chunk not in pending[version]:
                unexpected += 1
                continue
            pending[version].remove(chunk)
            stats = self.versions[version]
            stats["actual"] += 1
            if not valid:
                stats["invalid"] += 1
        if unexpected:
            self.error("unexpected_embeddings")
        for version, stats in self.versions.items():
            stats["missing"] = len(pending[version])
            if not stats["expected"]:
                self.error("empty_version", version)
            elif stats["invalid"]:
                self.error("invalid_embeddings", version)
        self.stats.update(actual=len(rows), unexpected=unexpected)
        for key in ("expected", "missing", "invalid"):
            self.stats[key] = sum(s[key] for s in self.versions.values())
        return pending

    async def backfill(self, config, pending):
        # Other migration modes do not need model clients or app credentials.
        from stores.llm import LLMProviderFactory

        try:
            settings = get_settings()
            if (settings.EMBEDDING_BACKEND != config.provider or settings.EMBEDDING_MODEL_ID != config.model
                    or settings.EMBEDDING_MODEL_SIZE not in (None, config.dimension)
                    or settings.VECTOR_DB_DISTANCE_METHOD.lower() != config.distance):
                self.error("embedding_config_mismatch")
                return
            embeddings = LLMProviderFactory(settings, max_retries=0).create(config.provider)
        except Exception:
            # SDK setup errors may contain API keys or URLs.
            self.error("embedding_provider_unavailable")
            return
        if embeddings is None:
            self.error("embedding_provider_unavailable")
            return

        factory = VectorDBProviderFactory(settings)
        for version, missing in pending.items():
            if not missing:
                continue
            kb = self.kbs[version]
            store = factory.create(
                "PGVECTOR", sessions=self.repo.sessions, scope=VectorScope(LEGACY_ORG_ID, kb, config.id),
                preprocessing_version=PREPROCESSING_VERSION,
            )
            # Preserve the deterministic Mongo scan order across restarts.
            ids = (key for key in self.chunks[version] if key in missing)
            size = min(self.migration.batch_size, MAX_EMBEDDING_BATCH)
            remaining = len(missing)
            while remaining:
                budget = self.stats["max_chunks"] - self.stats["attempted"]
                if budget == 0:
                    self.error("budget_exhausted", version)
                    return
                batch = list(islice(ids, min(size, budget)))
                if not await self.write_batch(version, batch, store, embeddings):
                    return
                remaining -= len(batch)

    async def write_batch(self, version, batch, store, embeddings):
        stats = self.versions[version]
        try:
            texts = await self.repo.chunk_texts(self.kbs[version], version, batch)
        except (SQLAlchemyError, OSError, TimeoutError):
            self.error("chunk_read_failed", version)
            return False
        if any(key not in texts or sha256(texts[key].encode()).digest() != self.chunks[version][key]
               for key in batch):
            self.error("chunk_changed", version)
            return False

        # Charge attempts before the call, including malformed responses and timeouts.
        # The read session has closed. insert_many opens its own short transaction.
        stats["attempted"] += len(batch)
        self.stats["attempted"] += len(batch)
        self.stats["calls"] += 1
        try:
            vectors = await embeddings.aembed_documents([texts[key] for key in batch])
        except Exception:
            self.error("embedding_failed", version)
            return False
        try:
            if len(vectors) != len(batch):
                raise ValueError("Embedding count does not match the batch")
            records = [VectorRecord(id=str(key), text=texts[key], vector=vector)
                       for key, vector in zip(batch, vectors)]
            inserted = await store.insert_many(records, require_unpublished=True)
        except (ValueError, OverflowError):
            self.error("invalid_embedding_batch", version)
            return False
        except (SQLAlchemyError, OSError, TimeoutError):
            self.error("embedding_write_failed", version)
            return False
        stats["inserted"] += inserted
        self.stats["inserted"] += inserted
        return True

    async def run(self):
        # Never send a partially reconciled corpus to an embedding service.
        if self.errors:
            return
        config = await self.repo.embedding_config(self.config_id)
        if (not config or config.provider not in ("OPENAI", "COHERE") or not config.model.strip()
                or config.dimension != DIMENSION or config.distance != "cosine"
                or config.preprocessing_version != PREPROCESSING_VERSION or not config.config_hash.strip()):
            self.error("invalid_embedding_config")
            return
        self.stats.update(provider=config.provider, model=config.model, dimension=config.dimension,
                          distance=config.distance, preprocessing_version=config.preprocessing_version,
                          config_hash=config.config_hash)
        if not self.versions:
            self.error("no_versions")
            return
        pending = await self.inventory()
        if self.migration.mode == "reembed" and not self.errors:
            if await self.repo.has_active_config(set(self.kbs.values())):
                self.error("active_knowledge_base")
            elif self.stats["actual"] and not self.migration.resume:
                self.error("resume_required")
            elif self.stats["missing"]:
                await self.backfill(config, pending)
                # Count committed rows, including after a partial failure or capped run.
                await self.inventory()
        if self.stats["missing"] and self.migration.mode != "dry-run":
            self.error("missing_embeddings")
        self.stats["complete"] = not self.errors and not self.stats["missing"]
