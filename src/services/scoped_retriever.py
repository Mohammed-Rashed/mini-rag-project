"""Build a retriever per authorized KB. Its only runtime input is the question."""
from typing import List

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.pydantic_v1 import Field, conint, root_validator
from langchain_core.retrievers import BaseRetriever

from stores.vectordb import ScopedVectorDBInterface


class ScopedRetriever(BaseRetriever):
    store: ScopedVectorDBInterface = Field(exclude=True, repr=False)
    embeddings: Embeddings = Field(exclude=True, repr=False)
    limit: conint(strict=True, ge=1, le=100) = 5

    class Config:
        allow_mutation = False
        extra = "forbid"

    @root_validator(skip_on_failure=True)
    def validate_embedding_model(cls, values):
        store, embeddings = values["store"], values["embeddings"]
        # Require the same model identity supplied by LLMProviderFactory. A matching
        # output dimension alone cannot establish that two vector spaces are compatible.
        if (
            getattr(embeddings, "backend", None) != store.provider
            or getattr(embeddings, "model_name", None) != store.model
            or getattr(embeddings, "dimensions", None) not in (None, store.dimensions)
        ):
            raise ValueError("Query embedding model does not match the vector store")
        return values

    def _get_relevant_documents(self, query: str, *, run_manager) -> List[Document]:
        raise NotImplementedError("Use await retriever.ainvoke(query) with the async database pool")

    async def _aget_relevant_documents(self, query: str, *, run_manager) -> List[Document]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("A nonempty query is required")
        if not await self.store.is_active():
            return []

        # No SQL session is held during the network call. Search checks visibility again.
        vector = await self.embeddings.aembed_query(query)
        hits = await self.store.search_by_vector(vector, limit=self.limit)
        return [
            Document(page_content=hit.text, metadata={**hit.metadata, "chunk_id": hit.id, "score": hit.score})
            for hit in hits
        ]
