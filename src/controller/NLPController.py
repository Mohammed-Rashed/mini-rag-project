from html import escape
import re
from contextlib import nullcontext
from typing import List, Optional, Tuple

from pydantic import BaseModel, StrictInt, ValidationError

from .BaseController import BaseController
from services.catalog import ProjectRef, StoredChunk
from stores.llm.templates import TemplateParser, detect_language
from stores.llm.LLMEnums import DocumentTypeEnum
# Import submodules directly (not the package) to avoid a circular import.
from stores.vectordb.schemes import VectorRecord, RetrievedDocument, CollectionInfo


class GeneratedAnswer(BaseModel):
    answer: Optional[str]
    source_numbers: List[StrictInt]


# Same shape as GeneratedAnswer, written out because strict structured output
# needs every key required and additionalProperties false.
ANSWER_JSON_SCHEMA = {
    "name": "grounded_answer",
    "schema": {
        "type": "object",
        "properties": {
            "answer": {"type": ["string", "null"]},
            "source_numbers": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["answer", "source_numbers"],
        "additionalProperties": False,
    },
}


class NLPController(BaseController):
    """Embeds chunks and talks to the vector DB. Depends only on the generic
    VectorDBInterface / LLMInterface, never on a specific backend."""

    def __init__(self, vectordb_client, generation_client, embedding_client):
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
        """Embed chunks and write them to the project's collection.
        Returns how many were written; chunks whose embedding fails are skipped."""
        collection_name = self.create_collection_name(project.index_key)

        records = []
        for chunk in chunks:
            vector = self.embedding_client.embed_text(
                text=chunk.chunk_text,
                document_type=DocumentTypeEnum.DOCUMENT.value,
            )
            if not vector:
                continue
            chunk_id = str(chunk.id)
            records.append(
                VectorRecord(
                    id=chunk_id,
                    vector=vector,
                    text=chunk.chunk_text,
                    metadata={**(chunk.chunk_metadata or {}), "chunk_id": chunk_id},
                )
            )

        if not records:
            return 0

        # EMBEDDING_MODEL_SIZE is optional (Cohere v3 has no size setting),
        # so fall back to the length of the vectors we actually got.
        embedding_size = self.app_settings.EMBEDDING_MODEL_SIZE or len(records[0].vector)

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
            if not self.vectordb_client.is_collection_existed(collection_name=collection_name):
                return None

        with measure("embedding"):
            vector = self.embedding_client.embed_text(
                text=text,
                document_type=DocumentTypeEnum.QUERY.value,
            )
        if not vector:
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
        # Cap each excerpt while preserving the question and excerpt boundaries.
        max_chars = self.app_settings.RAG_EXCERPT_MAX_CHARS
        excerpts = [
            document.model_copy(update={"text": document.text[:max_chars]})
            for document in documents
        ]
        templates = templates or self.templates_for_question(question)
        instructions = templates.get("rag", "system_prompt")
        parts = [
            templates.get("rag", "document_prompt", {
                "doc_num": number,
                "file_name": escape(document.metadata.get("file_name") or ""),
                "page": document.metadata.get("display_page") or "",
                "doc_text": escape(document.text, quote=False),
            })
            for number, document in enumerate(excerpts, start=1)
        ]
        parts.append(templates.get("rag", "footer_prompt", {"question": question}))
        with measure("llm"):
            generated = self.generation_client.generate_text(
                prompt="\n\n".join(parts),
                chat_history=[{"role": "system", "content": instructions}],
                truncate_input=False,
                usage=usage,
                json_schema=(
                    ANSWER_JSON_SCHEMA if self.app_settings.GENERATION_STRUCTURED_OUTPUT else None
                ),
            )
        if not generated:
            return None

        result = self._parse_answer(generated, excerpts)
        if result is None and usage is not None:
            usage["parse_failed"] = True
        return result

    @staticmethod
    def _parse_answer(generated, excerpts):
        output = generated.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", output, re.DOTALL | re.IGNORECASE)
        try:
            result = GeneratedAnswer.model_validate_json(fenced.group(1) if fenced else output)
        except ValidationError:
            return None

        if result.answer is None and not result.source_numbers:
            return None, []
        if not result.answer or not result.answer.strip() or not result.source_numbers:
            return None
        if any(number < 1 or number > len(excerpts) for number in result.source_numbers):
            return None

        sources = [excerpts[number - 1] for number in dict.fromkeys(result.source_numbers)]
        return result.answer.strip(), sources
