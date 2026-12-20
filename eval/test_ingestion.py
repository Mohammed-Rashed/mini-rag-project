"""MR14_INTEGRATION=1 tests durable queue behavior on disposable PostgreSQL and Redis."""
import asyncio
import os
import secrets
import base64
import json
import socket
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from celery.contrib.testing.worker import start_worker
from celery.exceptions import Retry
from services.ingestion_task import IngestionTaskError
from pydantic import SecretStr, ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.asyncio import Redis
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from db.tenant import bind_tenant
from models.relational import Document, DocumentVersion, IngestionJob, KnowledgeBase, Organization, OutboxEvent
from postgres_fixture import ROOT, PostgresFixture, docker
from repositories.document_repository import DocumentRepository
from repositories.ingestion_repository import IngestionRepository, create_ingestion
from services.auth import Role, TenantContext
from services.ingestion_queue import (
    QUEUE_NAME, TASK_NAME, QueueSettings, control_queue, create_celery,
)
from services.ingestion_worker import JobWorker, OutboxDispatcher, process_ingestion


class QueueContractTests(unittest.TestCase):
    def test_settings_redact_secrets_and_require_control_password(self):
        base=dict(_env_file=None,DATABASE_URL="postgresql+asyncpg://localhost/test")
        for url in ("redis://localhost", "http://user:private@localhost", "redis://:private@localhost?x=y"):
            with self.subTest(url=url), self.assertRaises(ValidationError) as error:
                QueueSettings(**base,REDIS_CONTROL_URL=url)
            self.assertNotIn("private",str(error.exception))
        settings=QueueSettings(**base,REDIS_CONTROL_URL="redis://:private@localhost/0")
        self.assertNotIn("private",repr(settings))
        app=create_celery(settings)
        self.addCleanup(app.close)
        self.assertEqual(app.conf.accept_content,["json"])
        self.assertTrue(app.conf.task_acks_late)
        self.assertTrue(app.conf.task_track_started)
        self.assertTrue(app.conf.worker_send_task_events)
        self.assertEqual(app.conf.task_default_queue,QUEUE_NAME)
        self.assertNotEqual(QUEUE_NAME,"mini-rag:ingestion")

    def test_celery_reports_sql_retry_and_failure_without_an_extra_retry_chain(self):
        settings=QueueSettings(_env_file=None,DATABASE_URL="postgresql+asyncpg://localhost/test",
                               REDIS_CONTROL_URL="redis://:private@localhost/0")
        app=create_celery(settings)
        self.addCleanup(app.close)
        task=app.tasks[TASK_NAME]
        task.runner=lambda job: {"outcome":"retry_scheduled","error_code":"source_missing"}
        with self.assertRaises(Retry) as error:
            task.run(str(uuid4()))
        self.assertEqual(str(error.exception.exc),"source_missing")
        task.runner=lambda job: {"outcome":"failed","error_code":"invalid_embedding"}
        with self.assertRaisesRegex(IngestionTaskError,"invalid_embedding"):
            task.run(str(uuid4()))
        def broken(job):
            raise RuntimeError("private provider response")
        task.runner=broken
        with self.assertRaisesRegex(IngestionTaskError,"worker_unavailable") as error:
            task.run(str(uuid4()))
        self.assertNotIn("private",str(error.exception))


@unittest.skipUnless(os.getenv("MR14_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class IngestionTests(PostgresFixture, unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image=docker("compose","-f",str(ROOT/"docker/docker-compose.yml"),"--profile","queue",
                     "config","--images","redis-control")
        password=secrets.token_hex(24)
        cls.redis_container=docker("run","--rm","-d","--pull=never","--tmpfs","/data",
            "-p","127.0.0.1::6379","-e","TEST_REDIS_PASSWORD",image,
            "sh","-ec",'exec redis-server --save "" --appendonly no --requirepass "$TEST_REDIS_PASSWORD"',
            env=dict(os.environ,TEST_REDIS_PASSWORD=password))
        cls.addClassCleanup(docker,"stop",cls.redis_container)
        address=docker("port",cls.redis_container,"6379")
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Expected a disposable loopback Redis")
        cls.redis_url="redis://:"+password+"@"+address+"/0"

    async def asyncSetUp(self):
        self.sql("TRUNCATE knowledge_bases CASCADE")
        self.engine=create_async_engine(self.app_url)
        self.addAsyncCleanup(self.engine.dispose)
        self.sessions=async_sessionmaker(self.engine,expire_on_commit=False)
        self.repo=IngestionRepository(self.sessions,lease_seconds=3,max_attempts=2,retry_seconds=1)
        settings=QueueSettings(_env_file=None,DATABASE_URL=self.app_url,REDIS_CONTROL_URL=self.redis_url)
        for _ in range(30):
            try:
                self.queue=await control_queue(settings)
                await self.queue.redis.ping()
                break
            except (OSError,RedisConnectionError):
                await asyncio.sleep(0.1)
        else:
            self.fail("Disposable Redis did not start")
        self.addAsyncCleanup(self.queue.aclose)
        await self.queue.redis.flushdb()
        async with self.sessions.begin() as session:
            org=Organization(name="Fixture",slug=uuid4().hex)
            session.add(org)
            await session.flush()
            kb=KnowledgeBase(org_id=org.id,public_id="Fixture",name="Fixture")
            session.add(kb)
            await session.flush()
            self.doc,self.version=await DocumentRepository(session,org.id,kb.id).create(
                name="fixture.txt",mime="text/plain",checksum="a"*64,
                storage_key=f"{org.id.hex}/{kb.id.hex}/{uuid4().hex}.txt",state="QUEUED")
            self.job=await create_ingestion(session,self.doc,self.version)
            self.org_id,self.kb_id=org.id,kb.id
        self.dispatcher=OutboxDispatcher(self.repo,self.queue,replay_seconds=1)

    async def force_due(self):
        async with self.sessions.begin() as session:
            await session.execute(text("UPDATE outbox_events SET available_at=now()-interval '1 second'"))
            await session.execute(text("UPDATE ingestion_jobs SET next_attempt_at=now()-interval '1 second'"))

    async def row(self,model):
        async with self.sessions() as session:
            return (await session.scalars(select(model))).one()

    async def publish(self,lease):
        # A deterministic stand-in for the MR-15 processor. Publication must be
        # fenced in the same transaction as its output writes.
        async with self.sessions.begin() as session:
            self.assertIsNotNone(await self.repo.locked_lease(session,lease))
            document=await session.get(Document,lease.document_id)
            version=await session.get(DocumentVersion,lease.version_id)
            version.state="READY"
            document.status="READY"
            document.active_version_id=version.id

    async def burst(self,processor):
        loop=asyncio.get_running_loop()
        event=await self.row(OutboxEvent)
        result=self.queue.app.AsyncResult(f"ingest:{event.id}:{event.attempts}")
        def runner(job_id):
            outcome=asyncio.run_coroutine_threadsafe(JobWorker(self.repo,processor).run(job_id),loop).result(10)
            return {"job_id":job_id,"outcome":outcome}
        self.queue.app.tasks[TASK_NAME].runner=runner
        manager=start_worker(self.queue.app,perform_ping_check=False,pool="solo",concurrency=1,
                             shutdown_timeout=10,loglevel="CRITICAL",queues=[QUEUE_NAME])
        await asyncio.to_thread(manager.__enter__)
        try:
            for _ in range(100):
                # Observe the transport result without opening observer SQL
                # transactions during the processor's no-idle-transaction check.
                state=await asyncio.to_thread(lambda:result.state)
                if state in ("SUCCESS","FAILURE","RETRY") and not await self.queue.redis.llen(QUEUE_NAME):
                    await asyncio.sleep(0.1)
                    break
                await asyncio.sleep(0.1)
            else:
                self.fail("Celery did not consume the durable job")
        finally:
            await asyncio.to_thread(manager.__exit__,None,None,None)
            self.queue.app.tasks[TASK_NAME].runner=None

    async def test_transactional_idempotent_job_and_tenant_visibility(self):
        async with self.sessions.begin() as session:
            doc=await session.get(Document,self.doc.id)
            version=await session.get(DocumentVersion,self.version.id)
            repeated=await create_ingestion(session,doc,version)
            self.assertEqual(repeated.id,self.job.id)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(IngestionJob)),1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(OutboxEvent)),1)
            await bind_tenant(session,TenantContext(uuid4(),uuid4(),Role.OWNER))
            self.assertEqual(await session.scalar(select(func.count()).select_from(IngestionJob)),0)
            self.assertEqual(await session.scalar(select(func.count()).select_from(OutboxEvent)),0)
        with self.assertRaises(RuntimeError):
            async with self.sessions.begin() as session:
                doc,version=await DocumentRepository(session,self.org_id,self.kb_id).create(
                    name="rollback",mime="text/plain",checksum="b"*64,storage_key="fixture",state="QUEUED")
                await create_ingestion(session,doc,version)
                raise RuntimeError("rollback")
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(Document)),1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(IngestionJob)),1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(OutboxEvent)),1)

    async def test_job_and_outbox_composite_foreign_keys(self):
        async with self.sessions.begin() as session:
            other=Organization(name="Other",slug=uuid4().hex)
            session.add(other)
            await session.flush()
            kb=KnowledgeBase(org_id=other.id,public_id="Other",name="Other")
            session.add(kb)
            await session.flush()
            doc,version=await DocumentRepository(session,other.id,kb.id).create(
                name="other.txt",mime="text/plain",checksum="x",storage_key="fixture")
            with self.assertRaises(DBAPIError) as error:
                async with session.begin_nested():
                    session.add(IngestionJob(org_id=self.org_id,kb_id=kb.id,document_id=doc.id,
                                             version_id=version.id,idempotency_key="forged"))
                    await session.flush()
            self.assertEqual(error.exception.orig.sqlstate,"23503")
            correct=IngestionJob(org_id=other.id,kb_id=kb.id,document_id=doc.id,
                                 version_id=version.id,idempotency_key="correct")
            session.add(correct)
            await session.flush()
            with self.assertRaises(DBAPIError) as error:
                async with session.begin_nested():
                    session.add(OutboxEvent(org_id=self.org_id,job_id=correct.id))
                    await session.flush()
            self.assertEqual(error.exception.orig.sqlstate,"23503")

    async def test_real_celery_delivery_completion_and_duplicate_replay(self):
        self.assertEqual(await self.dispatcher.tick(),1)
        calls=0
        async def processor(lease):
            nonlocal calls
            calls+=1
            self.assertEqual(lease.org_id,self.org_id)
            async with self.sessions() as session:
                idle=await session.scalar(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename='mini_rag' AND state='idle in transaction'"))
                self.assertEqual(idle,0)
            await self.publish(lease)
        await self.burst(processor)
        job=await self.row(IngestionJob)
        self.assertEqual((job.state,job.attempts),("COMPLETED",1))
        self.assertEqual(await JobWorker(self.repo,processor).run(str(job.id)),"not_claimed")
        await self.force_due()
        self.assertEqual(await self.dispatcher.tick(),0)
        self.assertEqual(calls,1)

    async def test_celery_backend_exposes_retry_and_terminal_failure(self):
        async def fail(lease):
            raise RuntimeError("private source and provider credentials")
        self.assertEqual(await self.dispatcher.tick(),1)
        first=(await self.row(OutboxEvent)).id
        await self.burst(fail)
        self.assertEqual((await self.row(IngestionJob)).state,"RETRY_WAIT")
        first_result=self.queue.app.AsyncResult(f"ingest:{first}:1")
        state=await asyncio.to_thread(lambda:first_result.state)
        self.assertEqual(state,"RETRY")
        self.assertNotIn("private",str(await asyncio.to_thread(lambda:first_result.result)))
        await self.force_due()
        self.assertEqual(await self.dispatcher.tick(),1)
        event=await self.row(OutboxEvent)
        await self.burst(fail)
        self.assertEqual((await self.row(IngestionJob)).state,"FAILED")
        result=self.queue.app.AsyncResult(f"ingest:{event.id}:{event.attempts}")
        self.assertEqual(await asyncio.to_thread(lambda:result.state),"FAILURE")
        self.assertNotIn("private",str(await asyncio.to_thread(lambda:result.result)))

    async def test_queue_shutdown_releases_redis_producer_and_result_connections(self):
        observer=Redis.from_url(self.redis_url)
        self.addAsyncCleanup(observer.aclose)
        baseline=len(await observer.client_list())
        self.assertEqual(await self.dispatcher.tick(),1)
        await self.queue.aclose()
        for _ in range(30):
            clients=await observer.client_list()
            if len(clients)==baseline-1:
                break
            await asyncio.sleep(0.1)
        self.assertEqual(len(clients),baseline-1,
                         "Adapter connections must close; pre-existing worker pools are independent")

    async def test_flower_ui_authentication_and_task_details(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        auth="operator:"+secrets.token_hex(16)
        headers={"Authorization":"Basic "+base64.b64encode(auth.encode()).decode()}
        def fetch(path,authenticated=True):
            request=Request(f"http://127.0.0.1:{port}"+path,headers=headers if authenticated else {})
            with urlopen(request,timeout=2) as response:
                return response.status,response.read()
        with tempfile.TemporaryDirectory(prefix="mini-rag-flower-") as folder:
            env=dict(os.environ,PYTHONPATH=str(ROOT/"src"),DATABASE_URL=self.app_url,
                     REDIS_CONTROL_URL=self.redis_url,FLOWER_BASIC_AUTH=auth,FLOWER_PORT=str(port))
            process=subprocess.Popen([sys.executable,"-m","scripts.monitor_ingestion"],cwd=folder,
                                     env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        self.fail("Flower exited before serving authenticated requests")
                    try:
                        status,_=await asyncio.to_thread(fetch,"/")
                        if status==200:
                            break
                    except (URLError,OSError):
                        await asyncio.sleep(0.1)
                else:
                    self.fail("Flower did not start")
                with self.assertRaises(HTTPError) as error:
                    await asyncio.to_thread(fetch,"/",False)
                self.assertEqual(error.exception.code,401)
                # Let Flower's event receiver subscribe before publishing.
                await asyncio.sleep(1)
                self.assertEqual(await self.dispatcher.tick(),1)
                await self.burst(self.publish)
                for _ in range(100):
                    _,data=await asyncio.to_thread(fetch,"/api/tasks")
                    tasks=json.loads(data)
                    found=[task for task in tasks.values() if str(self.job.id) in str(task.get("args"))]
                    if any(task["state"]=="SUCCESS" for task in found):
                        break
                    await asyncio.sleep(0.1)
                else:
                    self.fail("Flower did not expose the completed task and durable job UUID")
            finally:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait,timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait,timeout=5)

    async def test_command_prefork_worker_updates_real_sql_job(self):
        # No embedding config is supplied, so the production processor must fail
        # safely before any provider call and persist a controlled SQL retry.
        with tempfile.TemporaryDirectory(prefix="mini-rag-celery-command-") as folder:
            env=dict(os.environ,PYTHONPATH=str(ROOT/"src"),DATABASE_URL=self.app_url,
                     REDIS_CONTROL_URL=self.redis_url,DB_BACKEND="POSTGRES",
                     VECTOR_DB_BACKEND="QDRANT",MIGRATION_READ_ONLY="false",
                     App_name="Fixture",App_version="test",OPENAI_API_KEY="fixture-not-a-key",
                     File_ALLOWED_TYPES='["text/plain","application/pdf"]',
                     File_MAX_SIZE="1",File_DEFAULT_CHUNK_SIZE="100")
            env.pop("INGESTION_EMBEDDING_CONFIG_ID",None)
            env.pop("MIGRATION_EMBEDDING_CONFIG_ID",None)
            process=subprocess.Popen([sys.executable,"-m","scripts.ingestion_worker"],cwd=folder,
                                     env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                self.assertEqual(await self.dispatcher.tick(),1)
                for _ in range(150):
                    if process.poll() is not None:
                        self.fail("Celery worker command exited before processing")
                    job=await self.row(IngestionJob)
                    if job.state=="RETRY_WAIT":
                        break
                    await asyncio.sleep(0.1)
                else:
                    self.fail("Production prefork worker did not claim the SQL job")
                self.assertEqual(job.attempts,1)
                self.assertEqual(job.error_code,"embedding_configuration")
            finally:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait,timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait,timeout=5)

    async def test_outage_replay_and_redis_loss_recovery(self):
        broken=AsyncMock()
        broken.enqueue_job.side_effect=RedisConnectionError("private queue credentials")
        self.assertEqual(await OutboxDispatcher(self.repo,broken).tick(),0)
        event=await self.row(OutboxEvent)
        self.assertIsNone(event.dispatched_at)
        self.assertEqual(event.error_code,"queue_unavailable")
        self.assertEqual((await self.row(IngestionJob)).state,"QUEUED")
        await self.force_due()
        self.assertEqual(await self.dispatcher.tick(),1)
        await self.queue.redis.flushdb()  # Simulate total loss of this disposable queue.
        await self.force_due()
        self.assertEqual(await self.dispatcher.tick(),1)
        await self.burst(self.publish)
        self.assertEqual((await self.row(IngestionJob)).state,"COMPLETED")

    async def test_queue_restart_replays_from_postgres(self):
        await self.dispatcher.tick()
        await asyncio.to_thread(docker,"restart",self.redis_container)
        # Docker can assign a new ephemeral host port when this test container restarts.
        address=await asyncio.to_thread(docker,"port",self.redis_container,"6379")
        type(self).redis_url=self.redis_url.rsplit("@",1)[0]+"@"+address+"/0"
        await self.queue.aclose()
        settings=QueueSettings(_env_file=None,DATABASE_URL=self.app_url,REDIS_CONTROL_URL=self.redis_url)
        self.queue=await control_queue(settings)
        self.addAsyncCleanup(self.queue.aclose)
        self.dispatcher=OutboxDispatcher(self.repo,self.queue,replay_seconds=1)
        for _ in range(30):
            try:
                await self.queue.redis.ping()
                break
            except (OSError,RedisConnectionError):
                await asyncio.sleep(0.1)
        else:
            self.fail("Disposable Redis restart failed")
        self.assertEqual((await self.row(IngestionJob)).state,"QUEUED")
        await self.force_due()
        self.assertEqual(await self.dispatcher.tick(),1)
        await self.burst(self.publish)
        self.assertEqual((await self.row(IngestionJob)).state,"COMPLETED")

    async def test_concurrent_delivery_lease_expiry_and_stale_fencing(self):
        entered=asyncio.Event()
        release=asyncio.Event()
        calls=0
        async def processor(lease):
            nonlocal calls
            calls+=1
            entered.set()
            await release.wait()
            await self.publish(lease)
        task=asyncio.create_task(JobWorker(self.repo,processor).run(str(self.job.id)))
        await entered.wait()
        self.assertEqual(await JobWorker(self.repo,processor).run(str(self.job.id)),"not_claimed")
        await asyncio.sleep(1.2)  # Heartbeat extends the original three-second lease.
        current=await self.row(IngestionJob)
        self.assertEqual(current.attempts,1)
        release.set()
        self.assertEqual(await task,"finished")
        self.assertEqual(calls,1)

        # A separate job is reclaimed after a killed consumer's lease expires.
        async with self.sessions.begin() as session:
            await session.execute(text(
                "UPDATE ingestion_jobs SET state='QUEUED',attempts=0,lease_token=NULL,lease_until=NULL"))
            await session.execute(text("UPDATE documents SET active_version_id=NULL,status='QUEUED'"))
            await session.execute(text("UPDATE document_versions SET state='QUEUED'"))
        old=await self.repo.claim(self.job.id)
        async with self.sessions.begin() as session:
            await session.execute(text("UPDATE ingestion_jobs SET lease_until=now()-interval '1 second'"))
        new=await self.repo.claim(self.job.id)
        self.assertNotEqual(old.token,new.token)
        self.assertFalse(await self.repo.heartbeat(old))
        self.assertFalse(await self.repo.finish(old,error_code="processing_failed"))
        async with self.sessions.begin() as session:
            self.assertIsNone(await self.repo.locked_lease(session,old))
        await self.publish(new)
        self.assertTrue(await self.repo.finish(new))

    async def test_bounded_retries_and_unconfigured_processor(self):
        self.assertEqual(await JobWorker(self.repo).run(str(self.job.id)),"awaiting_processor")
        self.assertEqual((await self.row(IngestionJob)).attempts,0)
        bad=AsyncMock(side_effect=RuntimeError("private source text"))
        worker=JobWorker(self.repo,bad)
        self.assertEqual(await worker.run(str(self.job.id)),"retry_scheduled")
        job=await self.row(IngestionJob)
        self.assertEqual((job.state,job.attempts,job.error_code),("RETRY_WAIT",1,"processing_failed"))
        self.assertEqual(await worker.run(str(self.job.id)),"not_claimed")
        await self.force_due()
        await worker.run(str(self.job.id))
        job=await self.row(IngestionJob)
        self.assertEqual((job.state,job.attempts),("FAILED",2))
        await self.force_due()
        self.assertEqual(await self.dispatcher.tick(),0)
        self.assertEqual(bad.await_count,2)
        self.assertEqual(await worker.run("not-a-uuid"),"invalid_job")

    async def test_incomplete_publication_is_a_retry(self):
        result=await JobWorker(self.repo,AsyncMock()).run(str(self.job.id))
        self.assertEqual(result,"retry_scheduled")
        job=await self.row(IngestionJob)
        self.assertEqual(job.error_code,"publication_incomplete")
        self.assertEqual(job.state,"RETRY_WAIT")

    async def test_dispatcher_concurrency_and_lost_ack_replay(self):
        reserved=await self.repo.reserve_deliveries(1)
        self.assertEqual(len(reserved),1)
        delivery=reserved[0]
        # Simulate enqueue succeeding, then the dispatcher dying before SQL acknowledgement.
        await self.queue.enqueue_job("process_ingestion",str(delivery.job_id),
                                     _job_id="before-dispatcher-crash",_queue_name=QUEUE_NAME)
        async with self.sessions.begin() as session:
            await session.execute(text("UPDATE outbox_events SET lease_until=now()-interval '1 second'"))
        self.assertEqual(sum(await asyncio.gather(
            self.dispatcher.tick(),OutboxDispatcher(self.repo,self.queue,replay_seconds=1).tick())),1)
        self.assertFalse(await self.repo.delivered(delivery,success=True))
        calls=0
        async def processor(lease):
            nonlocal calls
            calls+=1
            await self.publish(lease)
        await self.burst(processor)
        self.assertEqual(calls,1)
        self.assertEqual((await self.row(IngestionJob)).state,"COMPLETED")

    async def test_cancelled_worker_reclaimed_after_lease_expiry(self):
        entered=asyncio.Event()
        async def processor(lease):
            entered.set()
            await asyncio.Event().wait()
        task=asyncio.create_task(JobWorker(self.repo,processor).run(str(self.job.id)))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await self.row(IngestionJob)).state,"PROCESSING")
        async with self.sessions.begin() as session:
            await session.execute(text("UPDATE ingestion_jobs SET lease_until=now()-interval '1 second'"))
        self.assertEqual(await JobWorker(self.repo,self.publish).run(str(self.job.id)),"finished")
        self.assertEqual((await self.row(IngestionJob)).attempts,2)

    async def test_lease_expiry_rechecked_after_waiting_for_lock(self):
        delivery=(await self.repo.reserve_deliveries(1))[0]
        lease=await self.repo.claim(self.job.id)
        async with self.sessions.begin() as held:
            await held.execute(select(IngestionJob).where(IngestionJob.id==lease.job_id).with_for_update())
            await held.execute(select(OutboxEvent).where(OutboxEvent.id==delivery.event_id).with_for_update())
            heartbeat=asyncio.create_task(self.repo.heartbeat(lease))
            acknowledge=asyncio.create_task(self.repo.delivered(delivery,success=True))
            await asyncio.sleep(3.2)
        self.assertFalse(await heartbeat)
        self.assertFalse(await acknowledge)

    async def test_processor_error_after_committed_publication_is_complete(self):
        async def processor(lease):
            await self.publish(lease)
            raise ConnectionError("lost publication acknowledgement")
        self.assertEqual(await JobWorker(self.repo,processor).run(str(self.job.id)),"finished")
        self.assertEqual((await self.row(IngestionJob)).state,"COMPLETED")
        self.assertEqual((await self.row(DocumentVersion)).state,"READY")

    async def test_lost_ack_and_archived_scope(self):
        lease=await self.repo.claim(self.job.id)
        await self.publish(lease)
        async with self.sessions.begin() as session:
            await session.execute(text("UPDATE ingestion_jobs SET lease_until=now()-interval '1 second'"))
        self.assertIsNone(await self.repo.claim(self.job.id))
        self.assertEqual((await self.row(IngestionJob)).state,"COMPLETED")
        async with self.sessions.begin() as session:
            await session.execute(text("UPDATE ingestion_jobs SET state='QUEUED'"))
            await session.execute(text("UPDATE knowledge_bases SET status='ARCHIVED'"))
        self.assertIsNone(await self.repo.claim(self.job.id))
        self.assertEqual((await self.row(IngestionJob)).state,"CANCELLED")
