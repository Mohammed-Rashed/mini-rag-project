"""Tenant-scoped, bounded retrieval and grounded LangChain answer generation."""
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from math import isfinite
from time import perf_counter
import logging

from fastapi.concurrency import run_in_threadpool
from fastapi import HTTPException
from langsmith.run_helpers import tracing_context
from sqlalchemy.exc import SQLAlchemyError

from services.grounded_answer import GroundedGenerator
from services.scoped_retriever import ScopedRetriever
from services.cache_service import CacheService
from services.retrieval_cache import RetrievalCache
from services.answer_cache import AnswerCache
from contextlib import nullcontext
from services.assistant_templates import AssistantTemplates
from services.usage_meter import MeteredEmbeddings, MeteredChat
from stores.cache import NoOpCacheProvider
from stores.llm import LLMProviderFactory
from stores.llm.cached_embeddings import CachedQueryEmbeddings, EmbeddingCacheScope
from stores.llm.templates import TemplateParser, detect_language
from stores.vectordb import VectorDBProviderFactory
from stores.vectordb.schemes import RetrievedDocument, VectorScope


class RAGError(Exception):
    def __init__(self, stage, usage=None):
        self.stage, self.usage = stage, usage or {}
        super().__init__(stage)


@dataclass(frozen=True)
class RAGResult:
    answer: str
    found: bool
    sources: list
    prompt_version: str
    top_k: int
    threshold: object
    retrieved: int = 0
    used: int = 0
    retrieval_ms: float = 0
    generation_ms: float = 0
    usage: dict = field(default_factory=dict)
    tool_results: list = field(default_factory=list)


class RAGService:
    def __init__(self, settings, access, *, factory=None, cache=None, assistant_settings=None, usage_meter=None):
        self.settings, self.access = settings, access
        self.factory = factory if factory is not None else LLMProviderFactory(settings, max_retries=0)
        self.owns_models = factory is None
        self.cache = cache if cache is not None else CacheService(NoOpCacheProvider())
        self.assistant_settings = assistant_settings
        self.usage_meter = usage_meter

    async def answer(self, question, *, top_k=None, score_threshold=None, history=(), answer_scope=None):
        owned = []
        try:
            result, snapshot = await self._answer(question, top_k=top_k, score_threshold=score_threshold,
                                                  history=history, owned=owned, answer_scope=answer_scope)
        finally:
            if self.owns_models:
                for model in reversed(owned):
                    close = getattr(model, "close", None)
                    if callable(close):
                        try:
                            await run_in_threadpool(close)
                        except Exception:
                            logging.getLogger(__name__).warning("RAG provider cleanup failed")
        # Close provider resources before the final authorization/content check.
        # Cleanup can take time; no response is released against the earlier scope.
        await self.access.validate(snapshot)
        return result

    async def _answer(self, question, *, top_k, score_threshold, history, owned, answer_scope=None):
        settings = self.settings
        templates = TemplateParser(detect_language(question, settings.PRIMARY_LANG, settings.DEFAULT_LANG),
                                   settings.DEFAULT_LANG)
        if self.assistant_settings is not None:
            templates = AssistantTemplates(self.assistant_settings)
            top_k = self.assistant_settings.top_k
            score_threshold = self.assistant_settings.score_threshold
        snapshot = await self.access.snapshot()
        top_k = settings.RAG_TOP_K if top_k is None else top_k
        threshold = (self.assistant_settings.score_threshold if self.assistant_settings is not None
                     else settings.RAG_SCORE_THRESHOLD if score_threshold is None else score_threshold)
        if threshold is not None and (not isfinite(threshold) or not -1 <= threshold <= 1):
            raise RAGError("configuration")
        version = templates.get("rag", "SERVICE_PROMPT_VERSION")
        if snapshot.config_id is None:
            return RAGResult(templates.get("rag", "not_found"), False, [], version, top_k, threshold), snapshot
        if (snapshot.provider != settings.EMBEDDING_BACKEND or snapshot.model != settings.EMBEDDING_MODEL_ID
                or snapshot.dimension != 1024 or settings.EMBEDDING_MODEL_SIZE not in (None, 1024)
                or snapshot.distance != "cosine" or settings.VECTOR_DB_DISTANCE_METHOD.lower() != "cosine"
                or snapshot.preprocessing_version != "v1" or not snapshot.config_hash):
            raise RAGError("configuration")
        try:
            embeddings = self.factory.create(snapshot.provider)
            owned.append(embeddings)
            if self.usage_meter is not None:
                embeddings = MeteredEmbeddings(embeddings,self.usage_meter,snapshot.provider,snapshot.model,snapshot.dimension)
            if self.cache.enabled:
                embeddings = CachedQueryEmbeddings(
                    embeddings, self.cache,
                    EmbeddingCacheScope(snapshot.org_id, snapshot.config_hash, snapshot.provider,
                                        snapshot.model, snapshot.dimension, snapshot.preprocessing_version),
                    settings.CACHE_HMAC_KEY, settings.CACHE_EMBEDDING_TTL_SECONDS,
                )
            store = VectorDBProviderFactory(settings).create(
                "PGVECTOR", sessions=self.access.sessions,
                scope=VectorScope(snapshot.org_id, snapshot.kb_id, snapshot.config_id),
                preprocessing_version=snapshot.preprocessing_version,
            )
            retriever = ScopedRetriever(store=store, embeddings=embeddings, limit=top_k)
        except Exception:
            raise RAGError("configuration") from None
        # Answer cache only when the caller passed a server-derived public scope (MR-32).
        key, answers = None, None
        if answer_scope is not None and self.cache.enabled and getattr(settings, "CACHE_ANSWER_ENABLED", False):
            answers = AnswerCache(self.cache, settings.CACHE_HMAC_KEY, settings.CACHE_ANSWER_TTL_SECONDS)
            key = answers.key(question, snapshot=snapshot, scope=answer_scope, prompt_version=version,
                              settings=settings, top_k=top_k, threshold=threshold)
        async with (self.cache.flight(key) if key else nullcontext()):
            if key:
                # Reauthorize after a possible single-flight wait and before any cache access.
                await self.access.validate(snapshot)
                hit = await answers.lookup(key, store)
                if hit is not None:
                    await self.access.validate(snapshot)
                    self.cache.record("answer_hits")
                    answer, sources = hit
                    return RAGResult(answer, True, sources, version, top_k, threshold, len(sources), len(sources)), snapshot
                self.cache.record("answer_misses")
            result = await self._generate(question, snapshot=snapshot, retriever=retriever, store=store,
                templates=templates, top_k=top_k, threshold=threshold, history=history, owned=owned, version=version)
            if key and result.found:
                await self.access.validate(snapshot)
                await answers.store(key, result.answer, result.sources)
            return result, snapshot

    async def _generate(self, question, *, snapshot, retriever, store, templates, top_k, threshold, history,
                        owned, version):
        settings = self.settings
        start = perf_counter()
        try:
            with tracing_context(enabled=False):
                if self.cache.enabled and getattr(settings, "CACHE_RETRIEVAL_ENABLED", False):
                    documents = await RetrievalCache(self.cache, settings.CACHE_HMAC_KEY,
                        settings.CACHE_RETRIEVAL_TTL_SECONDS).retrieve(question, snapshot=snapshot,
                            access=self.access, store=store, retriever=retriever, top_k=top_k, threshold=threshold)
                else:
                    documents = await retriever.ainvoke(question)
        except (SQLAlchemyError, HTTPException):
            raise
        except Exception:
            raise RAGError("retrieval") from None
        retrieval_ms = (perf_counter() - start) * 1000
        await self.access.validate(snapshot)
        selected = []
        for document in documents:
            metadata = document.metadata
            if threshold is not None and metadata["score"] < threshold:
                continue
            name = metadata.get("file_name")
            metadata = {**metadata, "file_name": PureWindowsPath(name).name if isinstance(name, str) else None}
            selected.append(RetrievedDocument(id=str(metadata["chunk_id"]), text=document.page_content,
                                              score=metadata["score"], metadata=metadata))
        generated, usage, generation_ms = (None, []), {}, 0
        if selected:
            start = perf_counter()
            try:
                model = self.factory.create(settings.GENERATION_BACKEND, for_generation=True)
                owned.append(model)
                if model is None:
                    raise RAGError("configuration")
                if self.usage_meter is not None:
                    model = MeteredChat(model,self.usage_meter,settings)
                generated = await GroundedGenerator(model, settings, scoped=True).agenerate(
                    question, selected, templates=templates, usage=usage, history=history,
                )
            except (RAGError, HTTPException):
                raise
            except Exception:
                raise RAGError("generation", usage) from None
            generation_ms = (perf_counter() - start) * 1000
        if generated is None:
            await self.access.validate(snapshot)
            raise RAGError("generation", usage)
        answer, sources = generated
        return RAGResult(answer or templates.get("rag", "not_found"), answer is not None, sources,
                         version, top_k, threshold, len(documents), usage.pop("context_excerpts", 0),
                         retrieval_ms, generation_ms, usage)
