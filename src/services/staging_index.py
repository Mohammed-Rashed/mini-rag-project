"""Read-only compatibility layer for the verified PostgreSQL staging copy."""
from uuid import UUID

from repositories.embedding_repository import DIMENSION, staged_counts
from services.scoped_retriever import ScopedRetriever
from services.vector_backfill import PREPROCESSING_VERSION
from stores.llm.langchain_adapters import ProviderError
from stores.vectordb import CollectionInfo, RetrievedDocument, VectorDBProviderFactory, VectorScope


class StagingIndex:
    def __init__(self, sessions, org_id, settings):
        self.sessions = sessions
        self.org_id = org_id
        self.settings = settings
        self.config_id = settings.MIGRATION_EMBEDDING_CONFIG_ID
        self.factory = VectorDBProviderFactory(settings)

    async def counts(self, session, kb_id=None):
        return await staged_counts(
            session, self.org_id, self.config_id, self.settings.EMBEDDING_BACKEND,
            self.settings.EMBEDDING_MODEL_ID, PREPROCESSING_VERSION, kb_id,
        )

    async def start(self):
        async with self.sessions() as session:
            self.expected = await self.counts(session)
        if not self.expected or not all(self.expected.values()):
            raise RuntimeError("No complete staging index for the configured embedding model")

    async def ready(self, session):
        return await self.counts(session) == self.expected

    async def _verified_size(self, project):
        kb_id = UUID(project.id)
        async with self.sessions() as session:
            size = (await self.counts(session, kb_id)).get(kb_id)
        return size if size == self.expected.get(kb_id) else None

    async def info(self, project):
        size = await self._verified_size(project)
        if not size:
            return None
        return CollectionInfo(name=f"collection_{project.project_id}", vector_size=DIMENSION,
                              points_count=size, distance="Cosine")

    async def search(self, project, embeddings, text, limit):
        if not await self._verified_size(project):
            return None
        store = self.factory.create(
            "PGVECTOR", sessions=self.sessions, preprocessing_version=PREPROCESSING_VERSION,
            scope=VectorScope(self.org_id, UUID(project.id), self.config_id),
        )
        try:
            retriever = ScopedRetriever(store=store, embeddings=embeddings, limit=limit)
            documents = await retriever.ainvoke(text)
        except (ProviderError, ValueError):
            return None

        # Keep the legacy HTTP shape. Internal tenant and generation IDs stay private.
        public = ("chunk_id", "source", "file_name", "page", "display_page")
        return [RetrievedDocument(
            id=doc.metadata["chunk_id"], text=doc.page_content, score=doc.metadata["score"],
            metadata={key: doc.metadata[key] for key in public if key in doc.metadata},
        ) for doc in documents]
