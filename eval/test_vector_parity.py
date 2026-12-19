"""MR09_INTEGRATION=1 compares temporary Qdrant and scoped, disposable pgvector."""
import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import fitz
from langchain_core.messages import AIMessage
from pydantic import SecretStr

from controller.NLPController import NLPController
from db.session import postgres_pool
from models.relational import LEGACY_ORG_ID
from routes.nlp import _build_citations, _resolve_sources
from services.catalog import ProjectRef, StoredChunk
from stores.vectordb.providers import QdrantDBProvider
from stores.vectordb.providers.PgVectorProvider import PgVectorProvider
from stores.vectordb.schemes import VectorScope
from test_vector_backfill import VectorMigrationFixture


PROJECT = ProjectRef("fixture", "Library", "Library")
# Original filename, zero-based PDF page, question, and verbatim supporting sentence.
FACTS = (
    ("Opening hours.pdf", 0, "When does the library open?", "The library opens at 8 am."),
    ("الاشتراكات.pdf", 3, "كم سعر الاشتراك؟", "سعر الاشتراك خمسون ريالًا."),
)


def embed(text):
    return ([1.0, 0.0] if "library" in text else [0.0, 1.0]) + [0.0] * 1022


def chat(messages, *, json_schema):
    # Refuse if retrieval did not supply the supporting excerpt for this question.
    prompt = messages[-1].content
    answer = next((fact for _, _, q, fact in FACTS if q in prompt and fact in prompt), None)
    return AIMessage(content=json.dumps({"answer": answer, "source_numbers": [1] if answer else []}))


@unittest.skipUnless(os.getenv("MR09_INTEGRATION") == "1", "requires local Docker images")
class VectorParityTests(VectorMigrationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        legacy = QdrantDBProvider(db_path=str(self.root / "qdrant"))
        legacy.connect()
        self.addCleanup(legacy.disconnect)
        settings = SimpleNamespace(EMBEDDING_MODEL_SIZE=1024, PRIMARY_LANG="en", DEFAULT_LANG="en",
                                   GENERATION_STRUCTURED_OUTPUT=True, RAG_EXCERPT_MAX_CHARS=4000)
        embeddings = Mock(embed_query=embed, embed_documents=lambda texts: list(map(embed, texts)))
        with patch("controller.BaseController.get_settings", return_value=settings):
            self.controller = NLPController(legacy, Mock(invoke=chat), embeddings)

        # Populate both legacy stores from the same two source documents.
        self.db.projects.insert_one({"_id": PROJECT.id, "project_id": PROJECT.project_id})
        folder = self.source / PROJECT.project_id
        folder.mkdir()
        files, chunks = {}, []
        for i, (name, page, _, text) in enumerate(FACTS, 1):
            key = f"{i:032x}.pdf"
            files[key] = SimpleNamespace(original_name=name)
            with fitz.open() as pdf:
                for _ in range(page + 1):
                    last = pdf.new_page()
                last.insert_htmlbox(last.rect, text)
                pdf.save(str(folder / key))
            self.db.assets.insert_one({
                "asset_project_id": PROJECT.id, "asset_type": "file", "asset_name": key,
                "asset_original_name": name,
            })
            metadata = {"source": f"assets/files/projects/Library/{key}", "page": page}
            chunk = StoredChunk(f"{i:024x}", text, metadata)
            chunks.append(chunk)
            self.db.chunks.insert_one({
                "_id": chunk.id, "chunk_project_id": PROJECT.id, "chunk_order": 1,
                "chunk_text": text, "chunk_metadata": metadata,
            })

        self.request = Mock()
        self.request.app.state.catalog.files = AsyncMock(side_effect=lambda _, key: [files[key]])
        self.assertEqual(self.controller.index_into_vector_db(PROJECT, chunks), len(FACTS))
        self.create.side_effect = lambda **kw: SimpleNamespace(data=[
            SimpleNamespace(index=i, embedding=embed(text)) for i, text in enumerate(kw["input"])
        ])
        self.stage()
        self.assertEqual(self.reembed()["vectors"]["inserted"], len(FACTS))
        report = self.invoke("--validate", *self.pin)
        self.id_map = {m["legacy_id"]: m["target_uuid"] for m in report["mappings"]
                       if m["source_entity"] == "chunk"}
        self.kb = UUID(next(iter(report["projects"])))
        # Publish only the validated disposable fixture so search can see it.
        self.sql(f"""
            UPDATE knowledge_bases SET active_embedding_config_id='{self.config_id}' WHERE id='{self.kb}';
            UPDATE document_versions SET state='READY' WHERE kb_id='{self.kb}';
            UPDATE documents d SET active_version_id=v.id, status='READY'
            FROM document_versions v WHERE d.kb_id='{self.kb}' AND d.id=v.document_id;
        """)

    def answer(self, question, hits):
        self.assertEqual(len(hits), 1)
        templates = self.controller.templates_for_question(question)
        answer, sources = self.controller.generate_grounded_answer(question, hits, templates=templates)
        return answer or templates.get("rag", "not_found"), [s.model_dump() for s in _build_citations(sources)]

    def test_bilingual_answers_citations_and_fallback(self):
        asyncio.run(self.compare_answers())

    async def compare_answers(self):
        async with postgres_pool(SecretStr(self.app_url)) as sessions:
            store = PgVectorProvider(sessions, VectorScope(LEGACY_ORG_ID, self.kb, UUID(self.config_id)),
                                     provider="OPENAI", model="fixture", preprocessing_version="v1")
            await self.check_cases(store)

    async def check_cases(self, store):
        cases = [
            (question, fact, [{"chunk_id": f"{i:024x}", "file_name": name, "page": page + 1, "text": fact}])
            for i, (name, page, question, fact) in enumerate(FACTS, 1)
        ]
        cases.extend([
            ("Where is the library?", "The information was not found in the documents.", []),
            ("أين تقع المكتبة؟", "المعلومة مش موجودة في المستندات", []),
        ])
        for question, expected, citations in cases:
            with self.subTest(question=question):
                legacy = self.controller.search_vector_db_collection(PROJECT, question, limit=1)
                legacy = await _resolve_sources(self.request, PROJECT, legacy)
                current = await store.search_by_vector(embed(question), limit=1)
                old_answer, old_sources = self.answer(question, legacy)
                self.assertEqual((old_answer, old_sources), (expected, citations))
                for source in old_sources:
                    source["chunk_id"] = self.id_map[source["chunk_id"]]
                self.assertEqual(self.answer(question, current), (old_answer, old_sources))
