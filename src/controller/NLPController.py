from contextlib import nullcontext
from typing import List, Optional, Tuple

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel

from .BaseController import BaseController
from services.catalog import ProjectRef, StoredChunk
from services.grounded_answer import ANSWER_JSON_SCHEMA, GeneratedAnswer, GroundedGenerator, parse_answer
from stores.llm.langchain_adapters import ProviderError
from stores.llm.templates import TemplateParser, detect_language
# Import submodules directly (not the package) to avoid a circular import.
from stores.vectordb.schemes import VectorRecord, RetrievedDocument, CollectionInfo


class NLPController(BaseController):
    """Use LangChain models with the existing vector store and citation contract."""

    def __init__(self, vectordb_client, generation_client: BaseChatModel, embedding_client: Embeddings):
        super().__init__()
        self.vectordb_client = vectordb_client
        self.generation_client = generation_client
        self.embedding_client = embedding_client

    def templates_for_question(self, question: str) -> TemplateParser:
        settings = self.app_settings
        language = detect_language(question, settings.PRIMARY_LANG, settings.DEFAULT_LANG)
        return TemplateParser(language, settings.DEFAULT_LANG)

    def create_collection_name(self, project_id: str) -> str:
        return f"collection_{project_id}".strip()

    def reset_vector_db_collection(self, project: ProjectRef) -> bool:
        collection_name = self.create_collection_name(project.index_key)
        return self.vectordb_client.delete_collection(collection_name=collection_name)

    def get_vector_db_collection_info(self, project: ProjectRef) -> Optional[CollectionInfo]:
        collection_name = self.create_collection_name(project.index_key)
        info = self.vectordb_client.get_collection_info(collection_name=collection_name)
        if info is None:
            return None
        # Preserve the public API name even when the backing collection uses a KB UUID.
        return info.model_copy(update={"name": self.create_collection_name(project.project_id)})

    def index_into_vector_db(self, project: ProjectRef, chunks: List[StoredChunk],
                             do_reset: bool = False) -> int:
        """Embed a single catalog page, keeping vectors aligned with their chunk IDs."""
        if not chunks:
            return 0
        collection_name = self.create_collection_name(project.index_key)
        try:
            vectors = self.embedding_client.embed_documents([chunk.chunk_text for chunk in chunks])
        except ProviderError:
            return 0
        if len(vectors) != len(chunks):
            return 0
        embedding_size = self.app_settings.EMBEDDING_MODEL_SIZE or len(vectors[0])
        if not embedding_size or any(len(vector) != embedding_size for vector in vectors):
            return 0
        if not do_reset:
            current = self.vectordb_client.get_collection_info(collection_name=collection_name)
            if current is not None and current.vector_size != embedding_size:
                return 0
        records = []
        for chunk, vector in zip(chunks, vectors):
            chunk_id = str(chunk.id)
            records.append(
                VectorRecord(
                    id=chunk_id,
                    vector=vector,
                    text=chunk.chunk_text,
                    metadata={**(chunk.chunk_metadata or {}), "chunk_id": chunk_id},
                )
            )

        if not self.vectordb_client.create_collection(
            collection_name=collection_name,
            embedding_size=embedding_size,
            do_reset=do_reset,
        ):
            return 0

        return self.vectordb_client.insert_many(collection_name=collection_name, records=records)

    def search_vector_db_collection(self, project: ProjectRef, text: str,
                                    limit: int = 5, *, measure=nullcontext) -> Optional[List[RetrievedDocument]]:
        collection_name = self.create_collection_name(project.index_key)
        with measure("collection_check"):
            info = self.vectordb_client.get_collection_info(collection_name=collection_name)
            if info is None:
                return None

        with measure("embedding"):
            try:
                vector = self.embedding_client.embed_query(text)
            except ProviderError:
                return None
        if not vector or len(vector) != info.vector_size:
            return None

        with measure("vector_search"):
            return self.vectordb_client.search_by_vector(
                collection_name=collection_name,
                vector=vector,
                limit=limit,
            )

    def filter_by_score(self, documents: List[RetrievedDocument],
                        threshold: Optional[float]) -> List[RetrievedDocument]:
        """Keep excerpts at least as relevant as the threshold. Qdrant reports
        similarity for cosine/dot (higher is better) but distance for euclidean."""
        if threshold is None:
            return list(documents)
        if self.app_settings.VECTOR_DB_DISTANCE_METHOD.lower() == "euclidean":
            return [document for document in documents if document.score <= threshold]
        return [document for document in documents if document.score >= threshold]

    def generate_grounded_answer(
        self, question: str, documents: List[RetrievedDocument], *, measure=nullcontext,
        usage=None, templates: Optional[TemplateParser] = None
    ) -> Optional[Tuple[Optional[str], List[RetrievedDocument]]]:
        templates = templates or self.templates_for_question(question)
        with measure("llm"):
            return GroundedGenerator(self.generation_client, self.app_settings).generate(
                question, documents, templates=templates, usage=usage,
            )

    _parse_answer = staticmethod(parse_answer)
