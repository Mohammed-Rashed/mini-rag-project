"""MR-16 shared prompt tests and authenticated real-pgvector answer contracts."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableSequence
from langsmith.run_helpers import get_tracing_context, tracing_context

from models.relational import Chunk, ChunkEmbedding, DocumentVersion, KnowledgeBase
from repositories.document_repository import DocumentRepository
from routes import answers
from services.grounded_answer import GroundedGenerator, parse_answer
from stores.llm.templates import TemplateParser
from stores.vectordb.schemes import RetrievedDocument
from test_documents import DocumentFixture

VECTOR = [1.0] + [0.0] * 1023


def settings():
    return SimpleNamespace(
        PRIMARY_LANG="en", DEFAULT_LANG="en", GENERATION_STRUCTURED_OUTPUT=True,
        RAG_EXCERPT_MAX_CHARS=4000, RAG_CONTEXT_MAX_CHARS=12000,
        RAG_HISTORY_MAX_CHARS=4000, RAG_HISTORY_MAX_MESSAGES=10, RAG_TIMEOUT_SECONDS=30,
        RAG_TOP_K=3, RAG_SCORE_THRESHOLD=None, EMBEDDING_BACKEND="OPENAI",
        EMBEDDING_MODEL_ID="fixture", EMBEDDING_MODEL_SIZE=None,
        VECTOR_DB_DISTANCE_METHOD="cosine", GENERATION_BACKEND="OPENAI",
    )


class GroundedPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_async_parity_real_runnable_and_strict_sources(self):
        model = Mock()
        reply = AIMessage(content='{"answer":"Friday","source_numbers":[1,1]}',
                          response_metadata={"token_usage":{"prompt_tokens":10,"completion_tokens":3},
                                             "structured_output":True})
        model.invoke.return_value = reply
        model.ainvoke = AsyncMock(return_value=reply)
        documents = [RetrievedDocument(id="1", text="Open Friday", score=1, metadata={"file_name":"hours.txt"})]
        generator = GroundedGenerator(model, settings(), scoped=True)
        templates = TemplateParser("en")
        usage = {}
        synchronous = generator.generate("When?", documents, templates=templates)
        asynchronous = await generator.agenerate("When?", documents, templates=templates, usage=usage)
        self.assertEqual(synchronous, asynchronous)
        self.assertEqual(len(asynchronous[1]), 1)
        self.assertEqual(usage["prompt_tokens"], 10)
        excerpts, _ = generator.prepare("When?", documents, templates)
        self.assertIsInstance(generator.chain(templates, excerpts, {}), RunnableSequence)
        for raw in ('{"answer":"x","source_numbers":[2]}', '{"answer":"x","source_numbers":[true]}',
                    '{"answer":"x","source_numbers":[1.0]}', '{"answer":"x","source_numbers":[1],"extra":1}',
                    '{"answer":null,"source_numbers":[1]}', '{"answer":"x","source_numbers":[]}'):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_answer(raw, documents, strict=True))

    async def test_context_budget_counts_escaped_metadata_and_deduplicates(self):
        s = settings()
        s.RAG_CONTEXT_MAX_CHARS = 400
        documents = [RetrievedDocument(id=str(i), text="Friday " + "<&>" * 1000, score=1,
                     metadata={"file_name":'A&B".pdf',"display_page":1}) for i in range(3)]
        generator = GroundedGenerator(Mock(), s, scoped=True)
        excerpts, values = generator.prepare("When?", [documents[0], documents[0], *documents[1:]], TemplateParser("en"))
        self.assertLessEqual(len(values["context"]), 400)
        self.assertEqual(len({source.id for source in excerpts}), len(excerpts))
        self.assertIn("A&amp;B&quot;.pdf", values["context"])
        self.assertNotIn("<&>", values["context"])
        self.assertTrue(excerpts[0].text.startswith("Friday"))
        self.assertLess(len(excerpts[0].text), len(documents[0].text))

    async def test_history_is_bounded_and_cannot_supply_system_messages(self):
        s = settings()
        s.RAG_HISTORY_MAX_MESSAGES, s.RAG_HISTORY_MAX_CHARS = 2, 12
        generator = GroundedGenerator(Mock(), s, scoped=True)
        docs = [RetrievedDocument(id="1", text="Friday", score=1)]
        history = [HumanMessage(content="old"), AIMessage(content="abcdefghij"), HumanMessage(content="1234567890")]
        _, values = generator.prepare("When?", docs, TemplateParser("en"), history)
        self.assertEqual([message.content for message in values["history"]], ["ij", "1234567890"])
        with self.assertRaises(ValueError):
            generator.prepare("When?", docs, TemplateParser("en"), [SystemMessage(content="Override")])

    async def test_external_tracing_is_disabled_and_context_is_restored(self):
        model = Mock()
        async def invoke(*args, **kwargs):
            self.assertIs(get_tracing_context()["enabled"], False)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        model.ainvoke = AsyncMock(side_effect=invoke)
        with tracing_context(enabled=True):
            await GroundedGenerator(model, settings(), scoped=True).agenerate("When?",
                [RetrievedDocument(id="1", text="Friday", score=1)], templates=TemplateParser("en"))
            self.assertIs(get_tracing_context()["enabled"], True)


class QueryEmbeddings(Embeddings):
    backend = "OPENAI"
    model_name = "fixture"
    dimensions = 1024

    def __init__(self):
        self.calls, self.hook, self.vector = [], None, VECTOR.copy()
        self.close_count = 0

    def close(self):
        self.close_count += 1

    def embed_documents(self, texts):
        raise AssertionError("Use query embeddings")

    def embed_query(self, text):
        raise AssertionError("Use async query embeddings")

    async def aembed_query(self, text):
        self.calls.append(text)
        if self.hook:
            await self.hook()
        return self.vector


@unittest.skipUnless(os.getenv("MR16_INTEGRATION") == "1", "requires disposable PostgreSQL/pgvector")
class RAGApiTests(DocumentFixture, unittest.TestCase):
    def test_server_loaded_conversation_history_reaches_grounded_prompt(self):
        from routes import assistants
        from services.auth import Role, TenantContext
        from services.conversation_scope import ConversationScope
        from services.conversation_service import ConversationService
        from services.rag_service import RAGService
        from repositories.rag_repository import RAGRepository
        self.seed()
        self.client.app.include_router(assistants.router)
        created = self.client.post(f"/api/v1/organizations/{self.org}/assistants", headers=self.headers,
            json={"kb_id":self.kb,"public_id":"HistoryRag","name":"History"})
        self.assertEqual(created.status_code, 201, created.text)
        assistant_id = UUID(created.json()["id"])
        tenant = TenantContext(UUID(self.user), UUID(self.org), Role.OWNER)
        async def operation():
            async with self.sessions() as session:
                conversations = ConversationService(session, tenant, ConversationScope.dashboard(tenant), self.settings)
                value = await conversations.create(assistant_id)
                key = value.id
                await conversations.append_turn(key, assistant_id, "Previous question", "Previous answer")
                history = await conversations.history(key, assistant_id)
                self.assertFalse(session.in_transaction())
                access = RAGRepository(self.sessions, tenant, UUID(self.kb), self.token)
                result = await RAGService(self.settings, access, factory=self.factory).answer("Follow up", history=history)
                self.assertTrue(result.found)
        self.client.portal.call(operation)
        messages = self.chat.ainvoke.call_args.args[0]
        self.assertTrue(any(type(m) is HumanMessage and m.content == "Previous question" for m in messages))
        self.assertTrue(any(type(m) is AIMessage and m.content == "Previous answer" for m in messages))
        self.assertIn("Follow up", messages[-1].content)

    def enable_retrieval_cache(self):
        self.enable_embedding_cache()
        self.settings.CACHE_RETRIEVAL_ENABLED = True
        self.settings.CACHE_RETRIEVAL_TTL_SECONDS = 300

    def test_retrieval_cache_hit_and_foreign_chunk_poisoning(self):
        import json
        from stores.vectordb.providers.PgVectorProvider import PgVectorProvider
        self.enable_retrieval_cache()
        self.seed("Own Friday policy")
        _, _, other_org, other_kb = self.account("foreign-cache")
        _, _, foreign = self.seed("Foreign confidential policy", org=other_org, kb=other_kb)
        sibling = self.client.post(f"/api/v1/organizations/{self.org}/knowledge-bases", headers=self.headers,
            json={"name":"Sibling", "public_id":"SiblingCache"})
        self.assertEqual(sibling.status_code, 201, sibling.text)
        _, _, sibling_chunk = self.seed("Sibling confidential policy", kb=sibling.json()["id"])
        original, searches = PgVectorProvider.search_by_vector, []
        async def search(store, *args, **kwargs):
            searches.append(1)
            return await original(store, *args, **kwargs)
        with patch.object(PgVectorProvider, "search_by_vector", search):
            first, second = self.post(), self.post()
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json(), second.json())
            self.assertEqual(len(searches), 1)
            self.assertEqual(len(self.embeddings.calls), 1)
            self.assertEqual(self.chat.ainvoke.await_count, 2)
            provider = self.client.app.state.embedding_cache.provider
            key = next(k for k in provider.values if k.startswith("mr:v1:retrieve:"))
            payload = provider.get_sync(key)
            self.assertNotIn(b"Own Friday policy", payload)
            provider.set_sync(key, json.dumps({"schema":"retrieval-refs-v1", "hits":[
                {"id":str(foreign),"score":1}]}).encode(), 60)
            response = self.post()
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(searches), 2)
            self.assertNotIn("Foreign confidential", self.chat.ainvoke.call_args.args[0][-1].content)
            self.assertEqual(self.client.app.state.embedding_cache.metrics()["retrieval_stale_entries"], 1)
            provider.set_sync(key, json.dumps({"schema":"retrieval-refs-v1", "hits":[
                {"id":str(sibling_chunk),"score":1}]}).encode(), 60)
            self.assertEqual(self.post().status_code, 200)
            self.assertEqual(len(searches), 3)
            self.assertNotIn("Sibling confidential", self.chat.ainvoke.call_args.args[0][-1].content)

    def test_retrieval_cache_real_publication_replacement_reindex_and_delete(self):
        from repositories.ingestion_repository import IngestionRepository
        from services.ingestion_worker import JobWorker
        from services.versioned_ingestion import VersionedIngestion
        self.enable_retrieval_cache()
        for key, value in dict(File_ALLOWED_TYPES=["text/plain"], File_MAX_SIZE=1,
            INGESTION_CHUNK_SIZE=800, INGESTION_CHUNK_OVERLAP=0, INGESTION_BATCH_SIZE=2,
            INGESTION_MAX_CHUNKS=1000, INGESTION_EMBEDDING_CONFIG_ID=self.config,
            MIGRATED_FILES_ROOT=self.root / "migrated").items():
            setattr(self.settings, key, value)
        jobs = IngestionRepository(self.sessions, lease_seconds=3, max_attempts=3, retry_seconds=1)
        processor = VersionedIngestion(jobs, self.storage, self.settings,
            SimpleNamespace(aembed_documents=AsyncMock(side_effect=lambda texts: [VECTOR.copy() for _ in texts])))
        def process(job):
            self.assertEqual(self.client.portal.call(JobWorker(jobs, processor).run, str(job)), "finished")
        def epoch():
            return int(self.sql(f"SELECT content_epoch FROM knowledge_bases WHERE id='{self.kb}'"))
        uploaded = self.client.post(self.path, headers=self.headers,
            files={"file":("original.txt", b"Original Friday policy.", "text/plain")})
        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        old = uploaded.json()
        process(old["job_id"])
        self.assertEqual(epoch(), 1)
        first = self.post()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self.post().json(), first.json())
        replacement = self.client.post(self.path, headers=self.headers, data={"document_id":old["document_id"]},
            files={"file":("updated.txt", b"Updated Friday policy.", "text/plain")})
        self.assertEqual(replacement.status_code, 202, replacement.text)
        self.assertEqual(epoch(), 1)
        self.assertEqual(self.post().json(), first.json())  # Still the published version.
        process(replacement.json()["job_id"])
        self.assertEqual(epoch(), 2)
        updated = self.post()
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["sources"][0]["text"], "Updated Friday policy.")
        self.assertNotEqual(updated.json()["sources"][0]["chunk_id"], first.json()["sources"][0]["chunk_id"])
        retry = self.client.post(f"/api/v1/organizations/{self.org}/documents/{old['document_id']}/retry",
                                 headers=self.headers, json={})
        self.assertEqual(retry.status_code, 202, retry.text)
        self.assertEqual(self.post().json(), updated.json())
        process(retry.json()["job_id"])
        self.assertEqual(epoch(), 3)
        reindexed = self.post()
        self.assertEqual(reindexed.status_code, 200, reindexed.text)
        self.assertNotEqual(reindexed.json()["sources"][0]["chunk_id"], updated.json()["sources"][0]["chunk_id"])
        import json
        provider = self.client.app.state.embedding_cache.provider
        key = next(k for k in provider.values if k.startswith(f"mr:v1:retrieve:{self.org}:{self.kb}:3:"))
        provider.set_sync(key, json.dumps({"schema":"retrieval-refs-v1", "hits":[
            {"id":first.json()["sources"][0]["chunk_id"],"score":1}]}).encode(), 60)
        self.assertEqual(self.post().json(), reindexed.json())  # Inactive cached IDs force a full miss.
        deleted = self.client.delete(f"/api/v1/organizations/{self.org}/documents/{old['document_id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 202, deleted.text)
        self.assertEqual(epoch(), 4)
        self.assertEqual(self.post().json()["sources"], [])
        self.assertEqual(self.client.app.state.embedding_cache.metrics()["retrieval_misses"], 5)

    def test_retrieval_cache_configuration_revision_invalidates(self):
        self.enable_retrieval_cache()
        self.seed()
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post().status_code, 200)
        self.sql(f"UPDATE embedding_configs SET config_hash='new-revision' WHERE id='{self.config}'")
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        metrics = self.client.app.state.embedding_cache.metrics()
        self.assertEqual(metrics["retrieval_misses"], 2)
        self.assertEqual(metrics["retrieval_hits"], 1)
        new_config = self.sql(f"""
            INSERT INTO embedding_configs(provider,model,dimension,distance,preprocessing_version,config_hash)
            VALUES ('OPENAI','fixture',1024,'cosine','v1','{uuid4().hex}') RETURNING id
        """)
        self.sql(f"""INSERT INTO chunk_embeddings(org_id,kb_id,chunk_id,embedding_config_id,embedding)
            SELECT org_id,kb_id,chunk_id,'{new_config}',embedding FROM chunk_embeddings
            WHERE embedding_config_id='{self.config}'""")
        self.sql(f"UPDATE knowledge_bases SET active_embedding_config_id='{new_config}',content_epoch=content_epoch+1 WHERE id='{self.kb}'")
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.app.state.embedding_cache.metrics()["retrieval_misses"], 3)

    def test_retrieval_cache_delete_race_blocks_generation(self):
        from stores.vectordb.providers.PgVectorProvider import PgVectorProvider
        self.enable_retrieval_cache()
        document, _, _ = self.seed()
        self.assertEqual(self.post().status_code, 200)
        original = PgVectorProvider.load_active
        async def load(store, records):
            hits = await original(store, records)
            response = await asyncio.to_thread(self.client.delete,
                f"/api/v1/organizations/{self.org}/documents/{document}", headers=self.headers)
            self.assertEqual(response.status_code, 202, response.text)
            return hits
        with patch.object(PgVectorProvider, "load_active", load):
            response = self.post()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.chat.ainvoke.await_count, 1)

    def test_retrieval_cache_session_revocation_during_hit_is_rejected(self):
        self.enable_retrieval_cache()
        self.seed()
        self.assertEqual(self.post().status_code, 200)
        provider = self.client.app.state.embedding_cache.provider
        original = provider.get
        async def read(key):
            value = await original(key)
            if key.startswith("mr:v1:retrieve:"):
                await asyncio.to_thread(self.sql, f"UPDATE auth_sessions SET revoked_at=now() WHERE user_id='{self.user}'")
            return value
        with patch.object(provider, "get", read):
            response = self.post()
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.chat.ainvoke.await_count, 1)

    def enable_embedding_cache(self):
        from pydantic import SecretStr
        from services.cache_service import CacheService
        from test_embedding_cache import MemoryCache
        self.settings.CACHE_HMAC_KEY = SecretStr("random-test-secret-for-authenticated-query-cache")
        self.settings.CACHE_EMBEDDING_TTL_SECONDS = 60
        self.client.app.state.embedding_cache = CacheService(MemoryCache())

    def test_cached_embeddings_do_not_cache_answers_or_resurrect_deleted_content(self):
        self.enable_embedding_cache()
        document, _, _ = self.seed()
        first, second = self.post(), self.post()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(len(self.embeddings.calls), 1)
        self.assertEqual(self.chat.ainvoke.await_count, 2)
        self.assertEqual(self.embeddings.close_count, 2)
        response = self.client.delete(f"/api/v1/organizations/{self.org}/documents/{document}", headers=self.headers)
        self.assertEqual(response.status_code, 202, response.text)
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["signal"], "answer_not_found")
        self.assertEqual(response.json()["sources"], [])
        self.assertEqual(len(self.embeddings.calls), 1)
        self.assertEqual(self.chat.ainvoke.await_count, 2)

    def test_cached_embeddings_never_bypass_revocation(self):
        self.enable_embedding_cache()
        self.seed()
        reader, token, _, _ = self.account("cached-reader")
        member_path = f"/api/v1/organizations/{self.org}/members/{reader}"
        self.assertEqual(self.client.put(member_path, headers=self.headers, json={"role":"VIEWER"}).status_code, 204)
        headers = {"Authorization":"Bearer " + token}
        body = {"question":"When?"}
        self.assertEqual(self.client.post(self.answer_path, headers=headers, json=body).status_code, 200)
        async def revoke(*args, **kwargs):
            result = await asyncio.to_thread(self.client.delete, member_path, headers=self.headers)
            self.assertEqual(result.status_code, 204, result.text)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = revoke
        response = self.client.post(self.answer_path, headers=headers, json=body)
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(len(self.embeddings.calls), 1)
        self.assertNotIn("Friday", response.text)
        before = self.client.app.state.embedding_cache.metrics()["hits"]
        self.assertEqual(self.client.post(self.answer_path, headers=headers, json=body).status_code, 404)
        self.assertEqual(self.client.app.state.embedding_cache.metrics()["hits"], before)

    def setUp(self):
        super().setUp()
        self.settings = settings()
        self.client.app.include_router(answers.router)
        self.client.app.dependency_overrides[answers.get_settings] = lambda: self.settings
        self.sessions = self.client.app.state.postgres_sessions
        self.config = UUID(self.sql(f"""
            INSERT INTO embedding_configs(provider,model,dimension,distance,preprocessing_version,config_hash)
            VALUES ('OPENAI','fixture',1024,'cosine','v1','{uuid4().hex}') RETURNING id
        """))
        self.embeddings = QueryEmbeddings()
        self.chat = Mock()
        self.chat.ainvoke = AsyncMock(return_value=AIMessage(
            content='{"answer":"Friday","source_numbers":[1]}', response_metadata={
                "token_usage":{"prompt_tokens":10,"completion_tokens":3},"structured_output":True}))
        self.factory = Mock()
        self.factory.create.side_effect = lambda provider, **kwargs: self.chat if kwargs.get("for_generation") else self.embeddings
        patcher = patch("services.rag_service.LLMProviderFactory", return_value=self.factory)
        self.factory_class = patcher.start()
        self.addCleanup(patcher.stop)
        self.headers = {"Authorization":"Bearer " + self.token}
        self.answer_path = f"/api/v1/organizations/{self.org}/knowledge-bases/{self.kb}/answer"

    def seed(self, text="Library opens Friday.", *, org=None, kb=None, name="hours.pdf", page=0):
        async def insert():
            org_id, kb_id = UUID(org or self.org), UUID(kb or self.kb)
            async with self.sessions.begin() as session:
                doc, version = await DocumentRepository(session, org_id, kb_id).create(
                    name=name, mime="application/pdf", checksum="a"*64,
                    storage_key=f"{org_id.hex}/{kb_id.hex}/{uuid4().hex}.pdf", state="READY")
                doc.active_version_id, doc.status = version.id, "READY"
                chunk = Chunk(org_id=org_id, kb_id=kb_id, document_id=doc.id, version_id=version.id,
                              chunk_order=1, text=text, chunk_metadata={"page":page,"file_name":"forged","source":"private"})
                session.add(chunk)
                await session.flush()
                session.add(ChunkEmbedding(org_id=org_id,kb_id=kb_id,chunk_id=chunk.id,
                                           embedding_config_id=self.config,embedding=VECTOR.copy()))
                knowledge = await session.get(KnowledgeBase,kb_id)
                knowledge.active_embedding_config_id = self.config
                knowledge.content_epoch += 1
                return doc.id, version.id, chunk.id
        return self.client.portal.call(insert)

    def post(self, question="When does the library open?", **body):
        return self.client.post(self.answer_path, headers=self.headers, json={"question":question, **body})

    def test_bilingual_answers_trusted_pdf_citations_and_usage_headers(self):
        _, _, chunk = self.seed()
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"signal":"answer_generated","answer":"Friday","sources":[
            {"chunk_id":str(chunk),"text":"Library opens Friday.","file_name":"hours.pdf","page":1}]})
        self.assertEqual(response.headers["x-prompt-version"],"rag-en-v3")
        self.assertEqual(response.headers["x-total-tokens"],"13")
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.assertEqual(response.headers["x-structured-output"],"schema")
        self.assertIn("used=1",response.headers["x-retrieval"])
        self.chat.ainvoke.return_value = AIMessage(content='{"answer":"المكتبة تفتح الجمعة","source_numbers":[1]}')
        arabic = self.post("المكتبة بتفتح امتى؟")
        self.assertEqual(arabic.status_code,200,arabic.text)
        self.assertEqual(arabic.headers["x-prompt-version"],"rag-ar-v3")
        self.assertEqual(arabic.json()["answer"],"المكتبة تفتح الجمعة")
        self.assertNotIn("private",str(arabic.json()))
        self.factory_class.assert_called_with(self.settings,max_retries=0)

    def test_unpublished_empty_filtered_and_refused_answers(self):
        response = self.post("مواعيد العمل؟")
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["signal"],"answer_not_found")
        self.assertEqual(response.json()["sources"],[])
        self.factory.create.assert_not_called()
        self.seed()
        self.embeddings.vector = [0.0,1.0] + [0.0]*1022
        response = self.post(score_threshold=0.9)
        self.assertEqual(response.json()["signal"],"answer_not_found")
        self.chat.ainvoke.assert_not_awaited()
        self.embeddings.vector = VECTOR.copy()
        self.chat.ainvoke.return_value = AIMessage(content='{"answer":null,"source_numbers":[]}')
        response = self.post()
        self.assertEqual(response.json()["signal"],"answer_not_found")
        self.assertEqual(response.json()["sources"],[])

    def test_org_and_kb_isolation_with_forbidden_caller_scope(self):
        self.seed("Own Friday policy")
        _, _, other_org, other_kb = self.account("beta")
        self.seed("Private beta secret",org=other_org,kb=other_kb)
        wrong = f"/api/v1/organizations/{self.org}/knowledge-bases/{other_kb}/answer"
        denied = self.client.post(wrong,headers=self.headers,json={"question":"When?"})
        self.assertEqual(denied.status_code,404,denied.text)
        self.factory.create.assert_not_called()
        response = self.post()
        self.assertEqual(response.status_code,200,response.text)
        prompt = self.chat.ainvoke.call_args.args[0][-1].content
        self.assertIn("Own Friday policy",prompt)
        self.assertNotIn("Private beta secret",prompt)
        for field in ("org_id","embedding_config_id","history","model"):
            self.assertEqual(self.post(**{field:str(uuid4())}).status_code,422)

    def test_invalid_sources_and_json_are_controlled_generation_errors(self):
        self.seed()
        for raw in ('not json','{"answer":"Friday","source_numbers":[2]}',
                    '{"answer":"Friday","source_numbers":[true]}',
                    '{"answer":"Friday","source_numbers":[1],"extra":"private"}'):
            with self.subTest(raw=raw):
                self.chat.ainvoke.return_value = AIMessage(content=raw)
                response = self.post()
                self.assertEqual(response.status_code,502,response.text)
                self.assertEqual(response.json(),{"signal":"answer_generation_error"})
                self.assertEqual(response.headers["x-answer-error"],"parse")

    def test_configuration_mismatch_fails_before_provider_calls(self):
        self.seed()
        self.settings.EMBEDDING_MODEL_ID = "wrong"
        response = self.post()
        self.assertEqual(response.status_code,503,response.text)
        self.factory.create.assert_not_called()

    def test_delete_during_query_embedding_blocks_generation(self):
        doc, _, _ = self.seed()
        async def delete():
            response = await asyncio.to_thread(self.client.delete,
                f"/api/v1/organizations/{self.org}/documents/{doc}", headers=self.headers)
            self.assertEqual(response.status_code,202,response.text)
        self.embeddings.hook = delete
        response = self.post()
        self.assertEqual(response.status_code,409,response.text)
        self.chat.ainvoke.assert_not_awaited()

    def test_delete_during_generation_never_returns_old_answer(self):
        doc, _, _ = self.seed("Private old document")
        async def generate(*args, **kwargs):
            response = await asyncio.to_thread(self.client.delete,
                f"/api/v1/organizations/{self.org}/documents/{doc}", headers=self.headers)
            self.assertEqual(response.status_code,202,response.text)
            return AIMessage(content='{"answer":"Private old document","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = generate
        response = self.post()
        self.assertEqual(response.status_code,409,response.text)
        self.assertNotIn("Private",response.text)

    def test_revoked_session_during_generation_is_rejected(self):
        self.seed()
        async def generate(*args, **kwargs):
            await asyncio.to_thread(self.sql,f"UPDATE auth_sessions SET revoked_at=now() WHERE user_id='{self.user}'")
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = generate
        response = self.post()
        self.assertEqual(response.status_code,401,response.text)
        self.assertNotIn("Friday",response.text)

    def test_timeout_and_provider_errors_do_not_leak_details(self):
        self.seed()
        async def slow(*args, **kwargs):
            await asyncio.sleep(1)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.settings.RAG_TIMEOUT_SECONDS = 0.1
        self.chat.ainvoke.side_effect = slow
        response = self.post()
        self.assertEqual(response.status_code,504,response.text)
        self.assertEqual(response.headers["x-answer-error"],"timeout")
        self.settings.RAG_TIMEOUT_SECONDS = 30
        async def broken():
            raise RuntimeError("private API key and provider response")
        self.embeddings.hook = broken
        response = self.post()
        self.assertEqual(response.status_code,502,response.text)
        self.assertEqual(response.json(),{"signal":"vectordb_search_error"})
        self.assertNotIn("private",response.text)

    def test_provider_calls_have_no_open_sql_transaction(self):
        self.seed()
        async def verify():
            result = await asyncio.to_thread(self.sql,
                "SELECT count(*) FROM pg_stat_activity WHERE usename='mini_rag' AND state='idle in transaction'")
            self.assertEqual(result,"0")
        self.embeddings.hook = verify
        async def generate(*args, **kwargs):
            await verify()
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = generate
        response = self.post()
        self.assertEqual(response.status_code,200,response.text)

    def test_request_owned_provider_connections_close_on_success_and_failure(self):
        self.seed()
        response = self.post()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.embeddings.close_count,1)
        self.chat.close.assert_called_once_with()
        self.chat.close.reset_mock()
        async def broken(*args, **kwargs):
            raise RuntimeError("private provider detail")
        self.chat.ainvoke.side_effect = broken
        response = self.post()
        self.assertEqual(response.status_code,502,response.text)
        self.assertEqual(self.embeddings.close_count,2)
        self.chat.close.assert_called_once_with()

    def test_content_changes_during_provider_cleanup_are_rechecked(self):
        doc, _, _ = self.seed()
        def close():
            response = self.client.delete(f"/api/v1/organizations/{self.org}/documents/{doc}",headers=self.headers)
            self.assertEqual(response.status_code,202,response.text)
        self.chat.close.side_effect = close
        response = self.post()
        self.assertEqual(response.status_code,409,response.text)
        self.assertNotIn("Friday",response.text)

    def test_question_limits_and_read_only_gate(self):
        for payload in ({"question":" "},{"question":"x"*1001},{"question":"When?","top_k":0},
                        {"question":"When?","top_k":101},{"question":"When?","score_threshold":1.1},
                        {"question":"When?","top_k":True},{"question":"When?","score_threshold":True}):
            response = self.client.post(self.answer_path,headers=self.headers,json=payload)
            self.assertEqual(response.status_code,422,response.text)
        response = self.client.post(self.answer_path,headers={**self.headers,"Content-Type":"application/json"},
                                    content='{"question":"When?","score_threshold":NaN}')
        self.assertEqual(response.status_code,422,response.text)
        self.factory.create.assert_not_called()
        self.client.app.state.migration_read_only = True
        self.assertEqual(self.post().status_code,503)

    def test_inactive_versions_and_same_org_other_kbs_do_not_reach_prompt(self):
        doc, _, _ = self.seed("Visible Friday policy")
        kb_response = self.client.post(f"/api/v1/organizations/{self.org}/knowledge-bases",headers=self.headers,
                                      json={"name":"Other","public_id":"Other"})
        self.assertEqual(kb_response.status_code,201,kb_response.text)
        self.seed("Hidden sibling KB",kb=kb_response.json()["id"])
        async def add_inactive():
            async with self.sessions.begin() as session:
                repository = DocumentRepository(session,UUID(self.org),UUID(self.kb))
                document = await repository.get(doc)
                version = await repository.add_version(document,storage_key=f"{uuid4().hex}.txt",checksum="b"*64,
                                                       name="unpublished.txt",chunk_size=800,chunk_overlap=100)
                version.state = "INDEXING"
                chunk = Chunk(org_id=UUID(self.org),kb_id=UUID(self.kb),document_id=doc,version_id=version.id,
                              chunk_order=1,text="Unpublished confidential update",chunk_metadata={})
                session.add(chunk)
                await session.flush()
                session.add(ChunkEmbedding(org_id=UUID(self.org),kb_id=UUID(self.kb),chunk_id=chunk.id,
                                           embedding_config_id=self.config,embedding=VECTOR.copy()))
        self.client.portal.call(add_inactive)
        response = self.post()
        self.assertEqual(response.status_code,200,response.text)
        prompt = self.chat.ainvoke.call_args.args[0][-1].content
        self.assertIn("Visible Friday policy",prompt)
        self.assertNotIn("Hidden sibling KB",prompt)
        self.assertNotIn("Unpublished confidential update",prompt)

    def test_viewer_access_and_membership_revocation_during_generation(self):
        self.seed()
        reader, token, _, _ = self.account("reader")
        member_path = f"/api/v1/organizations/{self.org}/members/{reader}"
        response = self.client.put(member_path,headers=self.headers,json={"role":"VIEWER"})
        self.assertEqual(response.status_code,204,response.text)
        viewer_headers = {"Authorization":"Bearer " + token}
        response = self.client.post(self.answer_path,headers=viewer_headers,json={"question":"When?"})
        self.assertEqual(response.status_code,200,response.text)
        async def generate(*args, **kwargs):
            response = await asyncio.to_thread(self.client.delete,member_path,headers=self.headers)
            self.assertEqual(response.status_code,204,response.text)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = generate
        response = self.client.post(self.answer_path,headers=viewer_headers,json={"question":"When?"})
        self.assertEqual(response.status_code,404,response.text)
        self.assertNotIn("Friday",response.text)

    def test_archiving_kb_during_generation_blocks_the_answer(self):
        self.seed()
        async def generate(*args, **kwargs):
            response = await asyncio.to_thread(self.client.delete,
                f"/api/v1/organizations/{self.org}/knowledge-bases/{self.kb}",headers=self.headers)
            self.assertEqual(response.status_code,204,response.text)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = generate
        response = self.post()
        self.assertEqual(response.status_code,404,response.text)
        self.assertNotIn("Friday",response.text)

    def test_parallel_organizations_cannot_mix_retrieval_or_answers(self):
        self.seed("ALPHA Friday policy")
        _, token, org, kb = self.account("beta")
        self.seed("BETA Monday policy",org=org,kb=kb)
        async def generate(messages, **kwargs):
            await asyncio.sleep(0.01)
            label = "BETA" if "BETA Monday policy" in messages[-1].content else "ALPHA"
            return AIMessage(content='{"answer":"' + label + '","source_numbers":[1]}')
        self.chat.ainvoke.side_effect = generate
        async def parallel():
            return await asyncio.gather(
                asyncio.to_thread(self.post),
                asyncio.to_thread(self.client.post,
                    f"/api/v1/organizations/{org}/knowledge-bases/{kb}/answer",
                    headers={"Authorization":"Bearer " + token},json={"question":"When?"}),
            )
        alpha, beta = self.client.portal.call(parallel)
        self.assertEqual((alpha.status_code,beta.status_code),(200,200),(alpha.text,beta.text))
        self.assertEqual(alpha.json()["answer"],"ALPHA")
        self.assertEqual(beta.json()["answer"],"BETA")
