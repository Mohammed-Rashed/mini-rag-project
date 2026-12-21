"""EXT01_INTEGRATION=1: scoped SQL/control Redis, no external HTTP or model calls."""
import asyncio
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4
from unittest.mock import AsyncMock, patch
from alembic import command
from sqlalchemy import select
from models.relational import AssistantReadTool
from db.tenant import bind_tenant
from services.auth import TenantContext, Role
from services.quota_service import QuotaError
from services.quota_service import QuotaService
from services.usage_meter import UsageMeter
from services.read_tool_http import ServiceInfo, ServiceInfoReader
from routes import assistant_tools
from postgres_fixture import PostgresFixture, migration_head
import test_usage as usage_fixture

PUBLIC=ServiceInfo(service_name="Parcel support",status="operational",message="Support is available")


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION")=="1","requires disposable PostgreSQL and Redis")
class ReadToolTests(usage_fixture.UsageTests):
    __unittest_skip__=False
    def setUp(self):
        super().setUp()
        self.settings.READ_TOOL_ENABLED=True
        self.settings.READ_TOOL_ALLOWED_HOSTS=["service.example.test"]
        self.settings.READ_TOOL_CREDENTIALS_FILE=None
        self.settings.READ_TOOL_COST_MICRO=17
        self.client.app.include_router(assistant_tools.router)
        self.client.app.dependency_overrides[assistant_tools.get_settings]=lambda:self.settings
        self.tool_path=self.assistants_path+"/"+self.assistant["id"]+"/tools/service-info"
        self.config={"expected_revision":0,"enabled":True,"url":"https://service.example.test/info"}
        response=self.client.put(self.tool_path,headers=self.headers,json=self.config)
        self.assertEqual(response.status_code,200,response.text)
        self.reader=AsyncMock(return_value=PUBLIC)
        mocked=patch.object(ServiceInfoReader,"read",self.reader)
        mocked.start()
        self.addCleanup(mocked.stop)

    def run_tool(self,key="tool-request",token=None,body=None):
        return self.client.post(self.tool_path+"/run",headers={"Authorization":"Bearer "+(token or self.token),"Idempotency-Key":key},json={} if body is None else body)

    def test_success_replay_one_attempt_shared_usage_and_no_model(self):
        response=self.run_tool()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["result"],PUBLIC.model_dump())
        self.assertEqual(self.run_tool().json(),response.json())
        self.reader.assert_awaited_once()
        self.factory.create.assert_not_called()
        self.assertEqual(self.sql("SELECT kind||':'||status||':'||accounted_tokens||':'||estimated_cost_micro FROM usage_events"),"tool:SUCCEEDED:0:17")
        self.assertEqual(self.sql("SELECT requests||':'||tokens||':'||cost_micro FROM usage_buckets"),"1:0:17")
        self.assertEqual(response.headers["Cache-Control"],"no-store")

    def test_flags_pause_unapproved_destination_and_request_cost_fail_closed(self):
        self.settings.READ_TOOL_ENABLED=False
        self.assertEqual(self.run_tool().status_code,503)
        self.settings.READ_TOOL_ENABLED=True
        self.settings.USAGE_ENFORCEMENT_ENABLED=False
        self.assertEqual(self.run_tool().status_code,503)
        self.settings.USAGE_ENFORCEMENT_ENABLED=True
        self.settings.READ_TOOL_ALLOWED_HOSTS=[]
        self.assertEqual(self.run_tool().status_code,403)
        self.settings.READ_TOOL_ALLOWED_HOSTS=["service.example.test"]
        self.set_policy(enabled=False)
        self.assertEqual(self.run_tool().status_code,429)
        self.set_policy(enabled=True,max_request_cost_micro=1)
        self.assertEqual(self.run_tool().status_code,429)
        self.reader.assert_not_called()
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"0")

    def test_org_assistant_role_input_and_credential_boundaries(self):
        user,token,_,_=self.account("tool-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        self.assertEqual(self.client.put(self.tool_path,headers={"Authorization":"Bearer "+token},json={**self.config,"expected_revision":1}).status_code,403)
        self.assertEqual(self.run_tool("editor",token).status_code,200)
        self.sql(f"UPDATE memberships SET role='VIEWER' WHERE org_id='{self.org}' AND user_id='{user}'")
        self.assertEqual(self.run_tool("viewer",token).status_code,403)
        _,foreign,_,_=self.account("tool-foreign")
        self.assertEqual(self.run_tool("foreign",foreign).status_code,404)
        self.assertEqual(self.run_tool("args",body={"url":"http://127.0.0.1","customer_id":"someone"}).status_code,422)
        self.assertEqual(self.client.put(self.tool_path,headers=self.headers,json={**self.config,"expected_revision":1,"credential_ref":"other_company"}).status_code,503)
        self.reader.assert_awaited_once()

    def test_revision_disable_and_revoke_protect_replay(self):
        self.assertEqual(self.run_tool().status_code,200)
        conflict=self.client.put(self.tool_path,headers=self.headers,json=self.config)
        self.assertEqual(conflict.status_code,409)
        changed=self.client.put(self.tool_path,headers=self.headers,json={**self.config,"expected_revision":1,"url":"https://service.example.test/new"})
        self.assertEqual(changed.status_code,200,changed.text)
        self.assertEqual(self.run_tool().status_code,409)
        disabled=self.client.put(self.tool_path,headers=self.headers,json={**self.config,"expected_revision":2,"enabled":False})
        self.assertEqual(disabled.status_code,200,disabled.text)
        self.assertEqual(self.run_tool("disabled").status_code,503)
        self.reader.assert_awaited_once()

    def test_mid_request_admin_downgrade_cannot_change_approvals(self):
        from services.assistant_read_tool import resolve_dashboard
        async def downgraded(*args,**kwargs):
            self.sql(f"UPDATE memberships SET role='EDITOR' WHERE org_id='{self.org}' AND role='OWNER'")
            return await resolve_dashboard(*args,**kwargs)
        with patch("services.assistant_read_tool.resolve_dashboard",downgraded):
            response=self.client.put(self.tool_path,headers=self.headers,json={**self.config,"expected_revision":1,"enabled":False})
        self.assertEqual(response.status_code,403,response.text)
        self.assertEqual(self.sql("SELECT revision FROM assistant_read_tools"),"1")

    def test_concurrent_first_approvals_have_one_winner(self):
        self.sql("DELETE FROM assistant_read_tools")
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(lambda _:self.client.put(self.tool_path,headers=self.headers,json=self.config),range(2)))
        self.assertEqual(sorted(r.status_code for r in replies),[200,409])
        self.assertEqual(self.sql("SELECT count(*) FROM assistant_read_tools"),"1")

    def test_concurrent_same_request_records_before_http_and_invokes_once(self):
        async def slow(*args):
            self.assertEqual(self.sql("SELECT count(*) FROM usage_events WHERE kind='tool' AND status='STARTED'"),"1")
            self.assertEqual(self.sql("SELECT count(*) FROM pg_stat_activity WHERE usename='mini_rag' AND state LIKE 'idle in transaction%'"),"0")
            await asyncio.sleep(.2)
            return PUBLIC
        self.reader.side_effect=slow
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _:self.run_tool(),range(2)))
        self.assertEqual(sorted(r.status_code for r in responses),[200,409])
        self.reader.assert_awaited_once()

    def test_failure_is_audited_charged_conservatively_and_not_retried(self):
        self.reader.side_effect=QuotaError(504,"tool_timeout")
        response=self.run_tool()
        self.assertEqual(response.status_code,504,response.text)
        self.assertEqual(self.run_tool().json(),response.json())
        self.reader.assert_awaited_once()
        self.assertEqual(self.sql("SELECT status||':'||estimated_cost_micro FROM usage_events"),"FAILED:17")
        self.assertEqual(self.sql("SELECT state FROM idempotency_records"),"FAILED")

    def test_config_change_during_http_hides_result_but_keeps_audit(self):
        async def changed(*args):
            self.sql("UPDATE assistant_read_tools SET revision=revision+1")
            return PUBLIC
        self.reader.side_effect=changed
        response=self.run_tool()
        self.assertEqual(response.status_code,409,response.text)
        self.assertNotIn(PUBLIC.message,response.text)
        self.assertEqual(self.sql("SELECT status FROM usage_events"),"SUCCEEDED")
        self.assertEqual(self.sql("SELECT response->'body'->>'result' IS NULL FROM idempotency_records"),"t")

    def test_session_revocation_during_http_never_returns_tool_data(self):
        async def revoked(*args):
            self.sql("UPDATE auth_sessions SET revoked_at=now()")
            return PUBLIC
        self.reader.side_effect=revoked
        response=self.run_tool()
        self.assertEqual(response.status_code,401,response.text)
        self.assertNotIn(PUBLIC.message,response.text)

    def test_cancelled_attempt_is_charged_and_reconciled_without_reexecution(self):
        async def check():
            quota=QuotaService(self.sessions,self.settings)
            async def reserve():
                return await quota.reserve(UUID(self.org),{"cancel_test":True},"cancel-tool","same-request",{}, {"test":"cancel"})
            try:
                ticket=await reserve()
                started=asyncio.Event()
                async def blocked(usage):
                    started.set()
                    await asyncio.Event().wait()
                task=asyncio.create_task(UsageMeter(ticket).invoke("tool","HTTPS","service_info:test",0,0,blocked,fixed_cost_micro=17))
                await started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(self.sql("SELECT status||':'||accounted_tokens||':'||estimated_cost_micro FROM usage_events"),"UNKNOWN:0:17")
                self.sql("UPDATE idempotency_records SET lease_until=now()-interval '1 second'")
                replay=await reserve()
                self.assertEqual(replay.replay["status"],503)
                self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"1")
                self.assertEqual(self.sql("SELECT cost_micro FROM usage_buckets"),"17")
            finally:
                await quota.close()
        self.client.portal.call(check)

    def test_rls_and_populated_downgrade_guard(self):
        user,_,org,_=self.account("tool-rls")
        async def check():
            async with self.sessions() as session:
                await bind_tenant(session,TenantContext(UUID(user),UUID(org),Role.OWNER))
                return list(await session.scalars(select(AssistantReadTool)))
        self.assertEqual(self.client.portal.call(check),[])
        with self.assertRaises(Exception):
            self.migrate(command.downgrade,"0017")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"),migration_head())


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION")=="1","requires disposable PostgreSQL")
class ReadToolMigrationTests(PostgresFixture,unittest.TestCase):
    def test_empty_round_trip_and_metadata(self):
        self.migrate(command.downgrade,"0017")
        self.migrate(command.upgrade,"head")
        self.migrate(command.check)


def load_tests(loader,tests,pattern):
    suite=unittest.TestSuite(loader.loadTestsFromTestCase(ReadToolMigrationTests))
    for name in ReadToolTests.__dict__:
        if name.startswith("test_"):
            suite.addTest(ReadToolTests(name))
    return suite
