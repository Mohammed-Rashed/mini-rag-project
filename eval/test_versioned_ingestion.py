"""MR15_INTEGRATION=1 proves publication and deletion using disposable PostgreSQL."""
import asyncio
import hashlib
import os
import unittest
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import fitz
from sqlalchemy import select,text
from celery.contrib.testing.worker import start_worker
from postgres_fixture import ROOT, docker

from models.relational import LEGACY_ORG_ID, Chunk, DocumentVersion, IngestionJob, KnowledgeBase, LegacyIdMap
from repositories.ingestion_repository import IngestionRepository, create_ingestion
from repositories.document_repository import DocumentRepository
from services.ingestion_worker import JobWorker
from services.versioned_ingestion import VersionedIngestion
from stores.vectordb.providers.PgVectorProvider import PgVectorProvider
from stores.vectordb.schemes import VectorScope
from test_documents import DocumentFixture

VECTOR=[1.0]+[0.0]*1023


@unittest.skipUnless(os.getenv("MR15_INTEGRATION")=="1","requires disposable PostgreSQL")
class VersionedTests(DocumentFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.config_id=self.sql(f"""
            INSERT INTO embedding_configs(provider,model,dimension,distance,preprocessing_version,config_hash)
            VALUES ('OPENAI','fixture',1024,'cosine','v1','{uuid4().hex}') RETURNING id
        """)
        self.settings=SimpleNamespace(
            File_ALLOWED_TYPES=["text/plain","application/pdf"],File_MAX_SIZE=1,
            INGESTION_CHUNK_SIZE=30,INGESTION_CHUNK_OVERLAP=2,INGESTION_BATCH_SIZE=2,INGESTION_MAX_CHUNKS=1000,
            INGESTION_EMBEDDING_CONFIG_ID=UUID(self.config_id),EMBEDDING_BACKEND="OPENAI",
            EMBEDDING_MODEL_ID="fixture",EMBEDDING_MODEL_SIZE=1024,VECTOR_DB_DISTANCE_METHOD="cosine",
            MIGRATED_FILES_ROOT=self.root/"migrated",
        )
        self.client.app.dependency_overrides[
            __import__("routes.documents",fromlist=["get_settings"]).get_settings]=lambda:self.settings
        self.embeddings=SimpleNamespace(aembed_documents=AsyncMock(
            side_effect=lambda texts:[VECTOR.copy() for _ in texts]))
        self.jobs=IngestionRepository(self.client.app.state.postgres_sessions,lease_seconds=3,max_attempts=3,
                                       retry_seconds=1)
        self.processor=VersionedIngestion(self.jobs,self.storage,self.settings,self.embeddings)
        self.headers={"Authorization":"Bearer "+self.token}

    def process(self,job):
        return self.client.portal.call(JobWorker(self.jobs,self.processor).run,str(job))

    def query(self,sql):
        async def run():
            async with self.jobs.sessions() as session:
                return (await session.execute(text(sql))).all()
        return self.client.portal.call(run)

    def status(self,document):
        response=self.client.get(f"/api/v1/organizations/{self.org}/documents/{document}",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def due(self):
        self.sql("UPDATE ingestion_jobs SET next_attempt_at=now()-interval '1 second'")

    def search(self):
        async def run():
            store=PgVectorProvider(self.jobs.sessions,
                VectorScope(UUID(self.org),UUID(self.kb),UUID(self.config_id)),
                provider="OPENAI",model="fixture",preprocessing_version="v1")
            return await store.search_by_vector(VECTOR,100)
        return self.client.portal.call(run)

    def replacement(self,document,text):
        response=self.client.post(self.path,headers=self.headers,data={"document_id":str(document)},
                                  files={"file":("updated.txt",text.encode(),"text/plain")})
        self.assertEqual(response.status_code,202,response.text)
        return response.json()

    def ready(self,text="Original library hours."):
        response=self.upload(text.encode())
        self.assertEqual(response.status_code,202,response.text)
        result=response.json()
        self.assertEqual(self.process(result["job_id"]),"finished")
        return result

    def test_initial_publication_bilingual_pdf_and_duplicate_delivery(self):
        with fitz.open() as pdf:
            pdf.new_page()
            pdf.new_page().insert_text((72,72),"The library opens Friday.")
            pdf.new_page().insert_htmlbox(fitz.Rect(0,0,400,400),'<p dir="rtl">المكتبة تفتح الجمعة</p>')
            response=self.upload(pdf.tobytes(),"Library.pdf","application/pdf")
        self.assertEqual(response.status_code,202,response.text)
        result=response.json()
        self.assertEqual(self.search(),[])
        self.assertEqual(self.process(result["job_id"]),"finished")
        status=self.status(result["document_id"])
        self.assertEqual((status["status"],status["version_status"],status["job_status"]),
                         ("READY","READY","COMPLETED"))
        self.assertEqual(status["active_version_id"],result["version_id"])
        hits=self.search()
        self.assertTrue(hits)
        self.assertEqual({hit.metadata["page"] for hit in hits},{1,2})
        self.assertEqual({hit.metadata["file_name"] for hit in hits},{"Library.pdf"})
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"1")
        calls=self.embeddings.aembed_documents.await_count
        self.assertEqual(self.process(result["job_id"]),"not_claimed")
        self.assertEqual(self.embeddings.aembed_documents.await_count,calls)
        self.assertEqual(self.sql("SELECT count(*) FROM chunks"),self.sql("SELECT count(*) FROM chunk_embeddings"))

    def test_failed_update_preserves_old_index_and_resume_skips_committed_batches(self):
        old=self.ready()
        text="Updated Arabic library hours. " * 9
        new=self.replacement(old["document_id"],text)
        calls=0
        async def fail_second(texts):
            nonlocal calls
            calls+=1
            if calls==2:
                raise TimeoutError("private provider content")
            return [VECTOR.copy() for _ in texts]
        self.embeddings.aembed_documents.side_effect=fail_second
        self.assertEqual(self.process(new["job_id"]),"retry_scheduled")
        failed=self.status(old["document_id"])
        self.assertEqual(failed["active_version_id"],old["version_id"])
        self.assertEqual(failed["status"],"READY")
        self.assertEqual(failed["version_status"],"RETRY_WAIT")
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"1")
        self.assertEqual({hit.metadata["version_id"] for hit in self.search()},{old["version_id"]})
        committed=int(self.sql(f"SELECT count(*) FROM chunk_embeddings e JOIN chunks c ON c.id=e.chunk_id "
                               f"WHERE c.version_id='{new['version_id']}'"))
        self.assertEqual(committed,2)
        self.embeddings.aembed_documents.reset_mock()
        self.embeddings.aembed_documents.side_effect=lambda texts:[VECTOR.copy() for _ in texts]
        self.due()
        self.assertEqual(self.process(new["job_id"]),"finished")
        count=int(self.sql(f"SELECT count(*) FROM chunks WHERE version_id='{new['version_id']}'"))
        attempted=sum(len(call.args[0]) for call in self.embeddings.aembed_documents.call_args_list)
        self.assertEqual(attempted,count-committed)
        self.assertEqual({hit.metadata["version_id"] for hit in self.search()},{new["version_id"]})
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"2")
        self.assertEqual(self.status(old["document_id"])["version_no"],2)

    def test_retry_reindexes_same_immutable_source_and_validates_settings(self):
        old=self.ready()
        retry=f"/api/v1/organizations/{self.org}/documents/{old['document_id']}/retry"
        invalid=self.client.post(retry,headers=self.headers,json={"chunk_size":2,"chunk_overlap":3})
        self.assertEqual(invalid.status_code,422)
        response=self.client.post(retry,headers=self.headers,json={"chunk_size":12,"chunk_overlap":1})
        self.assertEqual(response.status_code,202,response.text)
        result=response.json()
        self.assertEqual(result["status"],"READY")
        self.assertEqual(self.client.post(retry,headers=self.headers,json={}).status_code,409)
        self.assertEqual(self.process(result["job_id"]),"finished")
        self.assertEqual(len(list(self.root.rglob("*.txt"))),1)
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"2")
        self.assertEqual({hit.metadata["version_id"] for hit in self.search()},{result["version_id"]})

    def test_delete_excludes_immediately_and_cleanup_retries_partial_file_deletion(self):
        old=self.ready()
        newer=self.replacement(old["document_id"],"New contents.")
        self.process(newer["job_id"])
        path=f"/api/v1/organizations/{self.org}/documents/{old['document_id']}"
        response=self.client.delete(path,headers=self.headers)
        self.assertEqual(response.status_code,202,response.text)
        job=response.json()["job_id"]
        self.assertEqual(self.search(),[])
        self.assertEqual(self.status(old["document_id"])["status"],"DELETING")
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"3")
        again=self.client.delete(path,headers=self.headers)
        self.assertEqual(again.json()["job_id"],job)
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"3")
        original=self.storage.delete
        calls=0
        def partial(key):
            nonlocal calls
            calls+=1
            if calls==2:
                raise OSError("storage outage")
            original(key)
        with patch.object(self.storage,"delete",side_effect=partial):
            self.assertEqual(self.process(job),"retry_scheduled")
        self.assertEqual(self.status(old["document_id"])["status"],"DELETING")
        self.due()
        self.assertEqual(self.process(job),"finished")
        self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"),"0")
        self.assertEqual(self.sql("SELECT count(*) FROM chunks"),"0")
        self.assertEqual(list(self.root.rglob("*.txt")),[])
        self.assertEqual(self.status(old["document_id"])["status"],"DELETED")
        self.assertEqual(self.sql("SELECT count(*) FROM document_versions"),"2")
        self.assertEqual(self.process(job),"not_claimed")

    def test_validation_and_source_checksum_fail_before_provider_calls(self):
        response=self.upload(b"Synthetic content")
        result=response.json()
        path=next(self.root.rglob("*.txt"))
        path.write_bytes(b"Tampered contents")
        self.assertEqual(self.process(result["job_id"]),"retry_scheduled")
        self.assertEqual(self.status(result["document_id"])["error_code"],"source_changed")
        self.embeddings.aembed_documents.assert_not_awaited()
        self.assertEqual(self.search(),[])
        path.write_bytes(b"Synthetic content")
        self.due()
        self.embeddings.aembed_documents.side_effect=lambda texts:[[0.0]*1024 for _ in texts]
        self.assertEqual(self.process(result["job_id"]),"retry_scheduled")
        self.assertEqual(self.status(result["document_id"])["error_code"],"invalid_embedding")
        self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"),"0")
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"0")

    def test_publication_failure_keeps_previous_version_then_reuses_vectors(self):
        old=self.ready()
        new=self.replacement(old["document_id"],"Replacement text for publication test.")
        with patch.object(self.processor.outputs,"publish",side_effect=RuntimeError("transaction failed")):
            self.assertEqual(self.process(new["job_id"]),"retry_scheduled")
        self.assertEqual(self.status(old["document_id"])["active_version_id"],old["version_id"])
        self.assertEqual({hit.metadata["version_id"] for hit in self.search()},{old["version_id"]})
        self.embeddings.aembed_documents.reset_mock()
        self.due()
        self.assertEqual(self.process(new["job_id"]),"finished")
        self.embeddings.aembed_documents.assert_not_awaited()
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"2")

    def test_failed_cleanup_can_be_retried_without_restoring_search_visibility(self):
        old=self.ready()
        path=f"/api/v1/organizations/{self.org}/documents/{old['document_id']}"
        cleanup=self.client.delete(path,headers=self.headers).json()
        self.jobs.max_attempts=1
        with patch.object(self.storage,"delete",side_effect=OSError("temporary storage failure")):
            self.assertEqual(self.process(cleanup["job_id"]),"failed")
        state=self.status(old["document_id"])
        self.assertEqual((state["status"],state["job_status"]),("DELETING","FAILED"))
        response=self.client.post(path+"/retry",headers=self.headers,json={})
        self.assertEqual(response.status_code,202,response.text)
        self.assertEqual(response.json()["job_id"],cleanup["job_id"])
        self.assertEqual(self.search(),[])
        self.assertEqual(self.process(cleanup["job_id"]),"finished")
        self.assertEqual(self.status(old["document_id"])["status"],"DELETED")

    def test_document_lifecycle_authorization(self):
        old=self.ready()
        member,token,other_org,_=self.account("beta")
        member_headers={"Authorization":"Bearer "+token}
        path=f"/api/v1/organizations/{self.org}/documents/{old['document_id']}"
        self.assertEqual(self.client.delete(path,headers=member_headers).status_code,404)
        self.assertEqual(self.client.post(path+"/retry",headers=member_headers,json={}).status_code,404)
        grant=f"/api/v1/organizations/{self.org}/members/{member}"
        self.client.put(grant,headers=self.headers,json={"role":"VIEWER"})
        self.assertEqual(self.client.delete(path,headers=member_headers).status_code,403)
        self.assertEqual(self.client.post(path+"/retry",headers=member_headers,json={}).status_code,403)
        self.client.put(grant,headers=self.headers,json={"role":"EDITOR"})
        self.assertEqual(self.client.delete(path,headers=member_headers).status_code,403)
        response=self.client.post(path+"/retry",headers=member_headers,json={})
        self.assertEqual(response.status_code,202,response.text)
        self.process(response.json()["job_id"])
        self.client.app.state.migration_read_only=True
        self.assertEqual(self.client.delete(path,headers=self.headers).status_code,503)
        self.assertEqual(self.client.post(path+"/retry",headers=self.headers,json={}).status_code,503)

    def test_configuration_change_cannot_mix_embedding_spaces(self):
        result=self.upload(b"Configured library").json()
        self.settings.EMBEDDING_MODEL_ID="different-model"
        self.assertEqual(self.process(result["job_id"]),"retry_scheduled")
        self.assertEqual(self.status(result["document_id"])["error_code"],"embedding_configuration")
        self.embeddings.aembed_documents.assert_not_awaited()
        self.settings.EMBEDDING_MODEL_ID="fixture"
        self.due()
        self.assertEqual(self.process(result["job_id"]),"finished")

    def test_chunk_budget_rejects_before_embedding(self):
        result=self.upload(b"Large extracted text " * 10).json()
        self.settings.INGESTION_MAX_CHUNKS=1
        self.assertEqual(self.process(result["job_id"]),"retry_scheduled")
        self.assertEqual(self.status(result["document_id"])["error_code"],"invalid_source")
        self.embeddings.aembed_documents.assert_not_awaited()

    def test_default_processor_processes_real_celery_message(self):
        from services.ingestion_task import execute_ingestion
        from services.ingestion_queue import QUEUE_NAME,TASK_NAME,QueueSettings,control_queue
        from services.ingestion_worker import OutboxDispatcher
        from redis.exceptions import ConnectionError as RedisConnectionError
        image=docker("compose","-f",str(ROOT/"docker/docker-compose.yml"),"--profile","queue",
                     "config","--images","redis-control")
        password=secrets.token_hex(24)
        container=docker("run","--rm","-d","--pull=never","--tmpfs","/data",
            "-p","127.0.0.1::6379","-e","TEST_REDIS_PASSWORD",image,"sh","-ec",
            'exec redis-server --save "" --requirepass "$TEST_REDIS_PASSWORD"',
            env=dict(os.environ,TEST_REDIS_PASSWORD=password))
        self.addCleanup(docker,"stop",container)
        address=docker("port",container,"6379")
        self.assertTrue(address.startswith("127.0.0.1:"))
        queue_settings=QueueSettings(_env_file=None,DATABASE_URL=self.app_url,
            REDIS_CONTROL_URL="redis://:"+password+"@"+address+"/0",INGESTION_LEASE_SECONDS=3)
        result=self.upload(b"Actual worker command content").json()
        self.settings.STORAGE_BACKEND="LOCAL"
        self.settings.STORAGE_LOCAL_ROOT=self.root
        async def run():
            queue=await control_queue(queue_settings)
            loop=asyncio.get_running_loop()
            def runner(job_id):
                return asyncio.run_coroutine_threadsafe(execute_ingestion(
                    job_id,settings=queue_settings,application=self.settings),loop).result(20)
            queue.app.tasks[TASK_NAME].runner=runner
            manager=start_worker(queue.app,perform_ping_check=False,pool="solo",concurrency=1,
                                 shutdown_timeout=10,loglevel="CRITICAL",queues=[QUEUE_NAME])
            try:
                for _ in range(30):
                    try:
                        await queue.redis.ping()
                        break
                    except RedisConnectionError:
                        await asyncio.sleep(0.1)
                self.assertEqual(await OutboxDispatcher(self.jobs,queue).tick(),1)
                with patch("services.versioned_ingestion.LLMProviderFactory") as factory:
                    factory.return_value.create.return_value=self.embeddings
                    await asyncio.to_thread(manager.__enter__)
                    try:
                        for _ in range(100):
                            async with self.jobs.sessions() as session:
                                job=await session.get(IngestionJob,UUID(result["job_id"]))
                                if job.state=="COMPLETED":
                                    break
                            await asyncio.sleep(0.1)
                        else:
                            self.fail("Celery did not publish the document")
                    finally:
                        await asyncio.to_thread(manager.__exit__,None,None,None)
                    self.assertEqual(factory.call_args.kwargs["max_retries"],0)
            finally:
                queue.app.tasks[TASK_NAME].runner=None
                await queue.aclose()
        self.client.portal.call(run)
        self.assertEqual(self.status(result["document_id"])["status"],"READY")

    def test_migrated_local_copy_can_be_reprocessed_and_deleted(self):
        from hashlib import sha256
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{LEGACY_ORG_ID}','{self.user}','OWNER')")
        org=str(LEGACY_ORG_ID)
        response=self.client.post(f"/api/v1/organizations/{org}/knowledge-bases",headers=self.headers,
                                  json={"public_id":"Legacy","name":"Legacy"})
        kb=response.json()["id"]
        key=uuid4().hex+".txt"
        content=b"Migrated library hours."
        path=self.settings.MIGRATED_FILES_ROOT/"Legacy"/key
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        original=self.root/"original.txt"
        original.write_bytes(content)
        async def seed():
            async with self.jobs.sessions.begin() as session:
                doc,version=await DocumentRepository(session,LEGACY_ORG_ID,UUID(kb)).create(
                    name="Original.txt",mime="text/plain",checksum=sha256(content).hexdigest(),storage_key=key,
                    state="QUEUED",chunk_size=30,chunk_overlap=2)
                session.add(LegacyIdMap(source_system="fixture",source_entity="asset",legacy_id=uuid4().hex,
                                       target_uuid=doc.id,checksum="a"*64))
                job=await create_ingestion(session,doc,version)
                return str(doc.id),str(job.id)
        doc,job=self.client.portal.call(seed)
        self.assertEqual(self.process(job),"finished")
        route=f"/api/v1/organizations/{org}/documents/{doc}"
        retry=self.client.post(route+"/retry",headers=self.headers,json={})
        self.assertEqual(retry.status_code,202,retry.text)
        self.assertEqual(self.process(retry.json()["job_id"]),"finished")
        delete=self.client.delete(route,headers=self.headers)
        self.assertEqual(delete.status_code,202,delete.text)
        self.assertEqual(self.process(delete.json()["job_id"]),"finished")
        self.assertFalse(path.exists())
        self.assertEqual(original.read_bytes(),content)

    def test_delete_during_provider_call_fences_late_outputs(self):
        result=self.upload(b"Delete while embedding").json()
        async def race():
            entered,release=asyncio.Event(),asyncio.Event()
            async def embed(texts):
                entered.set()
                await release.wait()
                return [VECTOR.copy() for _ in texts]
            self.embeddings.aembed_documents.side_effect=embed
            task=asyncio.create_task(JobWorker(self.jobs,self.processor).run(result["job_id"]))
            await entered.wait()
            response=await asyncio.to_thread(self.client.delete,
                f"/api/v1/organizations/{self.org}/documents/{result['document_id']}",headers=self.headers)
            self.assertEqual(response.status_code,202,response.text)
            release.set()
            self.assertEqual(await task,"lease_lost")
            return response.json()["job_id"]
        cleanup=self.client.portal.call(race)
        self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"),"0")
        self.assertEqual(self.sql("SELECT content_epoch FROM knowledge_bases"),"1")
        self.assertEqual(self.process(cleanup),"finished")
        self.assertEqual(self.status(result["document_id"])["status"],"DELETED")
