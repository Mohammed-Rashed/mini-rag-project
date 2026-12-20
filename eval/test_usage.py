"""MR23_INTEGRATION=1: real control Redis + PostgreSQL; no paid provider calls."""
import asyncio
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4
from unittest.mock import AsyncMock, patch
from pydantic import SecretStr
from redis import Redis
from sqlalchemy.exc import SQLAlchemyError
from langchain_core.messages import AIMessage

from routes import chat, usage, answers
from services.quota_service import QuotaService, UsageTicket, now
from services.usage_policy import UsageLimits
from stores.cache.QuotaRedis import QuotaRedis
from test_embedding_cache import MemoryCache
from services.cache_service import CacheService
import test_chat as chat_fixture
import test_embedding_cache_redis as redis_fixture

PRICING={"version":"test-v1","generation_provider":"OPENAI","generation_model":"fixture-generation",
    "embedding_provider":"OPENAI","embedding_model":"fixture","input_per_million_micro":1000000,
    "output_per_million_micro":2000000,"embedding_per_million_micro":100000}


class UsagePolicyTests(unittest.TestCase):
    def test_budgeted_schema_rejection_does_not_make_hidden_retry(self):
        import httpx
        from openai import BadRequestError
        from cohere.core.api_error import ApiError
        from stores.llm import LLMProviderFactory
        from stores.llm.langchain_adapters import ProviderError
        from langchain_core.messages import HumanMessage
        from services.provider_budget import budgeted_call
        import test_langchain_providers as provider_fixture
        from unittest.mock import Mock
        cases=[("OPENAI",provider_fixture.OPENAI,"chat.completions.create",
            BadRequestError("unsupported",response=httpx.Response(400,request=httpx.Request("POST","https://provider.test")),body={})),
            ("COHERE",provider_fixture.COHERE,"chat",ApiError(status_code=400,body={}))]
        for provider,path,method,error in cases:
            with self.subTest(provider=provider),patch(path) as client:
                call=client.return_value
                for name in method.split("."):
                    call=getattr(call,name)
                call.side_effect=error
                model=LLMProviderFactory(provider_fixture.settings(),max_retries=0).create(provider,for_generation=True)
                token=budgeted_call.set(True)
                try:
                    with self.assertRaises(ProviderError):
                        asyncio.run(model.ainvoke([HumanMessage(content="question")],json_schema={"name":"Answer","schema":{"type":"object"}}))
                finally:
                    budgeted_call.reset(token)
                    model.close()
                self.assertEqual(call.call_count,1)
    def test_local_migration_setting_is_not_an_application_credential(self):
        from helpers.config import Settings
        value=Settings(_env_file=None,App_name="test",App_version="1",OPENAI_API_KEY="unused",
            File_ALLOWED_TYPES=["text/plain"],File_MAX_SIZE=1,File_DEFAULT_CHUNK_SIZE=100,
            MONGO_URL="mongodb://localhost",MONGO_DB_NAME="test",MIGRATION_DATABASE_URL="private-migration-credential")
        self.assertNotIn("private-migration-credential",repr(value))
        self.assertNotIn("MIGRATION_DATABASE_URL",value.model_dump_json())
    def test_limits_require_reviewed_pricing_and_reservations_fit(self):
        self.assertFalse(UsageLimits().enabled)
        for values in ({"enabled":True},{"max_request_tokens":1000001},{"concurrency_limit":0},
                       {"token_limit":True}):
            with self.subTest(values=values),self.assertRaises(ValueError):
                UsageLimits(**values)


@unittest.skipUnless(os.getenv("MR23_INTEGRATION")=="1","requires disposable Redis and PostgreSQL")
class UsageTests(chat_fixture.ChatTests):
    __unittest_skip__=False  # The inherited MR-22 fixture flag must not skip MR-23 cases.
    def setUp(self):
        self.sql("TRUNCATE usage_events, idempotency_records, usage_buckets, usage_policies CASCADE")
        super().setUp()
        redis_case=redis_fixture.RedisEmbeddingCacheTests("test_real_redis_sync_async_hit_ttl_and_delete")
        redis_case.eviction_policy="noeviction"
        redis_case.setUp()
        self.addCleanup(redis_case.doCleanups)
        self.redis_case=redis_case
        self.settings.USAGE_ENFORCEMENT_ENABLED=True
        self.settings.USAGE_HMAC_KEY=SecretStr("quota-test-independent-secret-"*2)
        self.settings.USAGE_LEASE_SECONDS=600
        self.settings.USAGE_REPLAY_SECONDS=86400
        self.settings.REDIS_CONTROL_URL=redis_case.options.CACHE_REDIS_URL
        self.settings.GENERATION_MODEL_ID="fixture-generation"
        self.settings.GENERATION_DEFAULT_MAX_TOKENS=1000
        self.client.app.include_router(usage.router)
        self.client.app.include_router(answers.router)
        self.client.app.dependency_overrides[answers.get_settings]=lambda:self.settings
        original=self.embeddings.aembed_query
        async def embed(text,*,usage=None):
            result=await original(text)
            if usage is not None:
                usage.update(prompt_tokens=5,total_tokens=5)
            return result
        self.embeddings.aembed_query=embed
        self.policy_revision=0
        self.limits={**UsageLimits().model_dump(),"enabled":True,"token_limit":10000000,
                     "rate_limit":100,"actor_rate_limit":100,"pricing":PRICING}
        self.policy_path=f"/api/v1/organizations/{self.org}/usage"
        self.set_policy()

    def set_policy(self,**changes):
        self.limits={**self.limits,**changes}
        from services.usage_admin import configure_policy
        async def write():
            async with self.sessions.begin() as session:
                return await configure_policy(session,UUID(self.org),UsageLimits.model_validate(self.limits),self.policy_revision)
        self.policy_revision=self.client.portal.call(write)

    def test_tenant_cannot_raise_platform_limits_or_change_prices(self):
        for changed in ({"request_limit":self.limits["request_limit"]+1},
                        {"pricing":{**PRICING,"input_per_million_micro":0}}):
            response=self.client.put(self.policy_path+"/policy",headers=self.headers,
                json={"expected_revision":self.policy_revision,"limits":{**self.limits,**changed}})
            self.assertEqual(response.status_code,403,response.text)
        response=self.client.put(self.policy_path+"/policy",headers=self.headers,
            json={"expected_revision":self.policy_revision,"limits":{**self.limits,"enabled":False}})
        self.assertEqual(response.status_code,200,response.text)
        _,token,org,_=self.account("foreign-usage")
        self.assertEqual(self.client.get(self.policy_path,headers={"Authorization":"Bearer "+token}).status_code,404)

    def test_hmac_rotation_and_replay_expiry_do_not_reexecute(self):
        self.assertEqual(self.send().status_code,200)
        original=self.settings.USAGE_HMAC_KEY
        self.settings.USAGE_HMAC_KEY=SecretStr("rotated-key-needs-reviewed-migration-"*2)
        response=self.send()
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(response.json()["error"]["code"],"usage_key_changed")
        self.settings.USAGE_HMAC_KEY=original
        self.sql("UPDATE idempotency_records SET expires_at=now()-interval '1 second'")
        response=self.send()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.sql("SELECT response IS NULL FROM idempotency_records"),"t")
        self.assertEqual(self.model.ainvoke.await_count,1)

    def test_readiness_fails_when_required_control_is_unavailable(self):
        from routes.health import health_router
        self.client.app.include_router(health_router)
        self.client.app.state.usage_settings=self.settings
        self.assertEqual(self.client.get("/health/ready").status_code,200)
        with patch.object(QuotaRedis,"touch",side_effect=ConnectionError()):
            self.assertEqual(self.client.get("/health/ready").status_code,503)

    def test_actual_redis_stop_and_invalid_eviction_policy_fail_closed(self):
        client=Redis.from_url(self.settings.REDIS_CONTROL_URL.get_secret_value())
        try:
            client.config_set("maxmemory-policy","allkeys-lru")
            self.assertEqual(self.send().status_code,503)
            self.factory.create.assert_not_called()
            client.config_set("maxmemory-policy","noeviction")
        finally:
            client.close()
        first=self.send()
        self.assertEqual(first.status_code,200,first.text)
        import subprocess
        subprocess.check_output(["docker","stop",self.redis_case.container],text=True)
        self.assertEqual(self.send().json(),first.json())
        self.assertEqual(self.send("new").status_code,503)
        self.assertEqual(self.model.ainvoke.await_count,1)

    def test_timeout_is_charged_conservatively_and_never_reexecuted(self):
        started=threading.Event()
        async def wait(*args,**kwargs):
            started.set()
            await asyncio.sleep(30)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect=wait
        async def timeout_after_call(awaitable,timeout):
            # Inject cancellation after the call starts; SQL startup speed is not
            # what this recovery test is intended to measure.
            task=asyncio.create_task(awaitable)
            try:
                self.assertTrue(await asyncio.to_thread(started.wait,30))
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                raise asyncio.TimeoutError
            finally:
                if not task.done():
                    task.cancel()
        with patch.object(chat,"asyncio",SimpleNamespace(wait_for=timeout_after_call,TimeoutError=asyncio.TimeoutError)):
            response=self.send()
        self.assertEqual(response.status_code,504,response.text)
        self.assertEqual(self.send().json(),response.json())
        self.assertEqual(self.model.ainvoke.await_count,1)
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events WHERE status='UNKNOWN'"),"1")

    def test_abnormal_provider_usage_pauses_org_and_is_not_undercharged(self):
        self.model.ainvoke.return_value=AIMessage(content='{"answer":"Friday","source_numbers":[1]}',
            response_metadata={"token_usage":{"prompt_tokens":200000,"completion_tokens":3,"total_tokens":1}})
        response=self.send()
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(response.json()["error"]["code"],"provider_usage_exceeded_reservation")
        self.assertEqual(self.sql("SELECT accounted_tokens FROM usage_events WHERE kind='generation'"),"200003")
        self.assertEqual(self.sql("SELECT limits->>'enabled' FROM usage_policies"),"false")
        self.assertEqual(self.send().json(),response.json())
        self.assertEqual(self.send("new").status_code,429)
        self.assertEqual(self.model.ainvoke.await_count,1)


    def test_cost_token_concurrency_limits_and_unknown_usage(self):
        self.set_policy(token_limit=131072,max_request_tokens=131072)
        self.assertEqual(self.send().status_code,200)
        self.assertEqual(self.send("next").status_code,429)
        self.set_policy(token_limit=10000000,cost_limit_micro=1000000,max_request_cost_micro=1000000)
        self.assertEqual(self.send("cost").status_code,429)
        self.set_policy(cost_limit_micro=10000000,concurrency_limit=1)
        started,release=threading.Event(),threading.Event()
        async def slow(*args,**kwargs):
            started.set()
            await asyncio.to_thread(release.wait,5)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect=slow
        with ThreadPoolExecutor(max_workers=1) as pool:
            first=pool.submit(self.send,"running")
            self.assertTrue(started.wait(5))
            try:
                response=self.send("parallel")
                self.assertEqual(response.status_code,429,response.text)
                self.assertEqual(response.json()["error"]["code"],"concurrency_limited")
            finally:
                release.set()
            self.assertEqual(first.result(timeout=10).status_code,200)
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events WHERE kind='generation' AND total_tokens IS NULL"),"1")

    def test_real_worker_batch_is_metered_and_atomic_with_vectors(self):
        from repositories.ingestion_repository import IngestionRepository
        from services.versioned_ingestion import VersionedIngestion
        from services.ingestion_worker import JobWorker
        for key,value in {"File_ALLOWED_TYPES":["text/plain"],"File_MAX_SIZE":1,"INGESTION_CHUNK_SIZE":800,
            "INGESTION_CHUNK_OVERLAP":0,"INGESTION_BATCH_SIZE":2,"INGESTION_MAX_CHUNKS":1000,
            "INGESTION_EMBEDDING_CONFIG_ID":self.config,"MIGRATED_FILES_ROOT":self.root/"migrated"}.items():
            setattr(self.settings,key,value)
        uploaded=self.client.post(self.path,headers=self.headers,files={"file":("worker.txt",b"Worker policy","text/plain")})
        self.assertEqual(uploaded.status_code,202,uploaded.text)
        jobs=IngestionRepository(self.sessions,lease_seconds=3,max_attempts=3,retry_seconds=1)
        async def embed(texts,*,usage=None):
            if usage is not None:
                usage.update(prompt_tokens=7,total_tokens=7)
            return [[1.]+[0.]*1023 for _ in texts]
        embeddings=SimpleNamespace(aembed_documents=embed)
        processor=VersionedIngestion(jobs,self.storage,self.settings,embeddings)
        result=self.client.portal.call(JobWorker(jobs,processor).run,uploaded.json()["job_id"])
        self.assertEqual(result,"finished")
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events WHERE kind='document_embedding'"),"1")
        self.assertEqual(self.sql("SELECT state FROM idempotency_records"),"COMPLETED")
        self.assertEqual(self.sql("SELECT tokens FROM usage_buckets"),"7")

    def send(self,key="request-one",**changes):
        return self.client.post("/api/v1/chat",headers={"Authorization":"Bearer "+self.key["api_key"],
            "Idempotency-Key":key},json={"assistant_id":self.assistant["id"],"external_user_id":"customer-a",
                "message":"When does the library open?",**changes})

    def test_success_replay_payload_conflict_and_usage(self):
        first=self.send()
        self.assertEqual(first.status_code,200,first.text)
        replay=self.send()
        self.assertEqual(replay.status_code,200,replay.text)
        self.assertEqual(first.json(),replay.json())
        self.assertEqual(len(self.embeddings.calls),1)
        self.assertEqual(self.model.ainvoke.await_count,1)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"2")
        self.assertEqual(self.sql("SELECT requests||':'||tokens FROM usage_buckets"),"1:18")
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"2")
        changed=self.send(message="Different question")
        self.assertEqual(changed.status_code,409,changed.text)
        self.assertEqual(changed.json()["error"]["code"],"idempotency_conflict")
        report=self.client.get(self.policy_path,headers=self.headers)
        self.assertEqual(report.status_code,200,report.text)
        self.assertEqual(report.json()["total_pages"],1)
        self.assertNotIn("Friday",report.text)

    def test_concurrent_same_key_generates_once(self):
        async def slow(*args,**kwargs):
            await asyncio.sleep(.2)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}',
                response_metadata={"token_usage":{"prompt_tokens":10,"completion_tokens":3}})
        self.model.ainvoke.side_effect=slow
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(lambda _:self.send("duplicate"),range(2)))
        self.assertEqual(sorted(r.status_code for r in replies),[200,409])
        self.assertEqual(self.model.ainvoke.await_count,1)
        self.assertEqual(self.send("duplicate").status_code,200)

    def test_request_budget_rate_and_disabled_policy_fail_before_provider(self):
        self.set_policy(max_request_tokens=1000)
        response=self.send()
        self.assertEqual(response.status_code,429,response.text)
        self.assertEqual(len(self.embeddings.calls),0)
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"0")
        self.set_policy(max_request_tokens=131072,actor_rate_limit=1)
        # The failed admitted operation still counts towards request/rate limits.
        response=self.send("other",external_user_id="other-customer")
        self.assertEqual(response.status_code,429,response.text)
        self.assertEqual(response.json()["error"]["code"],"rate_limited")
        self.set_policy(enabled=False)
        response=self.send("disabled")
        self.assertEqual(response.status_code,429,response.text)
        self.assertEqual(self.model.ainvoke.await_count,0)

    def test_period_budget_survives_redis_loss(self):
        self.set_policy(request_limit=1)
        self.assertEqual(self.send().status_code,200)
        client=Redis.from_url(self.settings.REDIS_CONTROL_URL.get_secret_value())
        try:
            client.flushdb()  # This test owns an isolated disposable Redis container.
        finally:
            client.close()
        response=self.send("new")
        self.assertEqual(response.status_code,429,response.text)
        self.assertEqual(self.model.ainvoke.await_count,1)
        self.assertEqual(self.send().status_code,200)

    def test_redis_outage_fails_closed_but_safe_replay_needs_no_provider(self):
        with patch.object(QuotaRedis,"reserve",side_effect=ConnectionError("private URL")):
            response=self.send()
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM idempotency_records"),"0")
        self.factory.create.assert_not_called()
        first=self.send()
        self.assertEqual(first.status_code,200,first.text)
        with patch.object(QuotaRedis,"reserve",side_effect=ConnectionError()):
            self.assertEqual(self.send().json(),first.json())
            self.assertEqual(self.send("new").status_code,503)

    def test_outage_before_generation_records_embedding_only_and_replays_error(self):
        calls=0
        original=QuotaRedis.touch
        async def touch(control):
            nonlocal calls
            calls+=1
            if calls==2:
                raise ConnectionError()
            return await original(control)
        with patch.object(QuotaRedis,"touch",touch):
            response=self.send()
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(len(self.embeddings.calls),1)
        self.assertEqual(self.model.ainvoke.await_count,0)
        self.assertEqual(self.send().json(),response.json())
        self.assertEqual(self.sql("SELECT tokens FROM usage_buckets"),"5")

    def test_cache_hits_account_only_actual_calls(self):
        self.client.app.state.embedding_cache=CacheService(MemoryCache())
        self.settings.CACHE_HMAC_KEY=SecretStr("cache-test-secret-independent-"*2)
        self.settings.CACHE_EMBEDDING_TTL_SECONDS=60
        self.settings.CACHE_RETRIEVAL_ENABLED=True
        self.settings.CACHE_RETRIEVAL_TTL_SECONDS=60
        self.assertEqual(self.send("one").status_code,200)
        self.assertEqual(self.send("two").status_code,200)
        self.assertEqual(len(self.embeddings.calls),1)
        self.assertEqual(self.model.ainvoke.await_count,2)
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"3")
        self.assertEqual(self.sql("SELECT requests||':'||tokens FROM usage_buckets"),"2:31")

    def test_settlement_and_messages_are_atomic_and_lost_reply_replays(self):
        original=UsageTicket.finish
        async def failure(ticket,reply,**kwargs):
            if reply["status"]<400:
                raise SQLAlchemyError("Simulated commit-path failure")
            return await original(ticket,reply,**kwargs)
        with patch.object(UsageTicket,"finish",failure):
            response=self.send()
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")
        self.assertEqual(self.send().json(),response.json())
        from services.chat_service import ChatService
        answer=ChatService.answer
        async def lost(service,*args,**kwargs):
            await answer(service,*args,**kwargs)
            raise SQLAlchemyError("Lost acknowledgement")
        before=self.model.ainvoke.await_count
        with patch.object(ChatService,"answer",lost):
            self.assertEqual(self.send("committed").status_code,503)
        self.assertEqual(self.send("committed").status_code,200)
        self.assertEqual(self.model.ainvoke.await_count,before+1)

    def test_expired_pending_request_is_reconciled_without_reexecution(self):
        from services.chat_admission import authorize_chat
        from pydantic import SecretStr
        from models.relational import UsageEvent
        from services.quota_service import scoped
        body=chat.ChatRequest(assistant_id=self.assistant["id"],message="When does the library open?",external_user_id="customer-a")
        async def prepare():
            principal,_,stamp=await authorize_chat(self.sessions,self.settings,SecretStr(self.key["api_key"]),body)
            service=QuotaService(self.sessions,self.settings)
            try:
                ticket=await service.reserve(principal.tenant.org_id,{"integration":str(principal.key_id),"actor":"customer-a"},
                    "/api/v1/chat","interrupted",body.model_dump(mode="json"),stamp,rate_scope={"key":str(principal.key_id)})
                async with self.sessions.begin() as session:
                    await scoped(session,UUID(self.org))
                    session.add(UsageEvent(org_id=UUID(self.org),request_id=ticket.id,provider_call_id=uuid4(),provider="OPENAI",
                        model="fixture",kind="query_embedding",accounted_tokens=123,estimated_cost_micro=7))
                return ticket.id
            finally:
                await service.close()
        request_id=self.client.portal.call(prepare)
        self.sql(f"UPDATE idempotency_records SET lease_until=now()-interval '1 second' WHERE id='{request_id}'")
        response=self.send("interrupted")
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(response.json()["error"]["code"],"request_interrupted")
        self.assertEqual(self.sql("SELECT tokens||':'||cost_micro FROM usage_buckets"),"123:7")
        self.assertEqual(self.sql("SELECT status FROM usage_events"),"UNKNOWN")
        self.factory.create.assert_not_called()

    def test_replay_rechecks_revocation_and_changed_content(self):
        self.assertEqual(self.send().status_code,200)
        self.sql(f"UPDATE knowledge_bases SET content_epoch=content_epoch+1 WHERE id='{self.kb}'")
        response=self.send()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(response.json()["error"]["code"],"replay_context_changed")
        self.client.delete(self.keys_path+"/"+self.key["id"],headers=self.headers)
        self.assertEqual(self.send().status_code,401)
        self.assertEqual(self.model.ainvoke.await_count,1)

    def test_dashboard_answer_uses_same_limits_and_replay(self):
        path=f"/api/v1/organizations/{self.org}/knowledge-bases/{self.kb}/answer"
        headers={**self.headers,"Idempotency-Key":"dashboard"}
        first=self.client.post(path,headers=headers,json={"question":"When?"})
        self.assertEqual(first.status_code,200,first.text)
        replay=self.client.post(path,headers=headers,json={"question":"When?"})
        self.assertEqual(replay.json(),first.json())
        self.assertEqual(self.model.ainvoke.await_count,1)


from postgres_fixture import PostgresFixture, migration_head
from alembic import command


@unittest.skipUnless(os.getenv("MR23_INTEGRATION")=="1","requires disposable PostgreSQL")
class UsageMigrationTests(PostgresFixture,unittest.TestCase):
    def test_round_trip_and_usage_data_guard(self):
        self.migrate(command.downgrade,"0014")
        self.migrate(command.upgrade,"head")
        self.migrate(command.check)
        self.sql("INSERT INTO usage_policies(org_id,limits) VALUES ('00000000-0000-4000-8000-000000000001','{}')")
        with self.assertRaisesRegex(Exception,"Refusing to discard usage or idempotency records"):
            self.migrate(command.downgrade,"0014")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
        self.assertEqual(self.sql("SELECT count(*) FROM usage_policies"),"1")


def load_tests(loader,tests,pattern):
    # Reuse the MR-22 fixture/helpers without rerunning its historical admission tests
    # under a deliberately different (enforced) deployment configuration.
    suite=unittest.TestSuite(loader.loadTestsFromTestCase(UsagePolicyTests))
    suite.addTests(loader.loadTestsFromTestCase(UsageMigrationTests))
    suite.addTests(UsageTests(name) for name,value in UsageTests.__dict__.items() if name.startswith("test_") and callable(value))
    return suite


if __name__=="__main__":
    unittest.main()
