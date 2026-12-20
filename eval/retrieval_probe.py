"""Optional authorized, read-only retrieval measurement using existing adapters."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
from time import perf_counter
from uuid import UUID

from langsmith.run_helpers import tracing_context
from pydantic import SecretStr

from db.session import postgres_pool
from repositories.membership_repository import MembershipRepository
from repositories.rag_repository import RAGRepository
from services.auth import authenticate
from services.scoped_retriever import ScopedRetriever
from stores.llm import LLMProviderFactory
from stores.vectordb import VectorDBProviderFactory, VectorScope


class RetrievalProbe:
    def __init__(self, access, snapshot, retriever, model):
        self.access, self.snapshot, self.retriever, self.model = access, snapshot, retriever, model

    async def retrieve(self, question, threshold=None):
        await self.access.validate(self.snapshot)
        start = perf_counter()
        with tracing_context(enabled=False):
            documents = await self.retriever.ainvoke(question)
        duration = (perf_counter() - start) * 1000
        await self.access.validate(self.snapshot)
        def public(document):
            metadata = document.metadata
            return {"chunk_id":metadata["chunk_id"],"text":document.page_content,
                    "file_name":metadata["file_name"],"page":metadata.get("display_page")}
        return {"raw": [public(d) for d in documents],
                "filtered": [public(d) for d in documents if threshold is None or d.metadata["score"] >= threshold],
                "latency_ms":duration}

    @property
    def provenance(self):
        return {key: str(value) if isinstance(value, UUID) else value for key, value in asdict(self.snapshot).items()}


@asynccontextmanager
async def open_probe(database_url, token, state, settings, top_k):
    model = None
    async with postgres_pool(SecretStr(database_url)) as sessions:
        async with sessions() as session:
            user = await authenticate(session, token)
            tenant = await MembershipRepository(session).tenant(user.id, UUID(state["org_id"]))
            if tenant is None:
                raise ValueError("Evaluation organization is not accessible")
        access = RAGRepository(sessions, tenant, UUID(state["kb_id"]), token)
        snapshot = await access.snapshot()
        if (snapshot.config_id is None or snapshot.dimension != 1024 or snapshot.distance != "cosine"
                or snapshot.preprocessing_version != "v1" or not snapshot.config_hash):
            raise ValueError("Evaluation KB has no compatible published configuration")
        try:
            model = LLMProviderFactory(settings, max_retries=0).create(snapshot.provider)
            store = VectorDBProviderFactory(settings).create("PGVECTOR", sessions=sessions,
                scope=VectorScope(snapshot.org_id,snapshot.kb_id,snapshot.config_id), preprocessing_version="v1")
            retriever = ScopedRetriever(store=store,embeddings=model,limit=top_k)
            yield RetrievalProbe(access,snapshot,retriever,model)
        finally:
            close = getattr(model,"close",None)
            if callable(close):
                await asyncio.to_thread(close)
