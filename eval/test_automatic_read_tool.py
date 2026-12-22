"""EXT01_AUTO_INTEGRATION=1: native decision doubles + real tenant SQL/control Redis."""
import os
import asyncio
import unittest
from postgres_fixture import migration_head
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from alembic import command
from sqlalchemy.exc import SQLAlchemyError
from services.quota_service import UsageTicket
from langchain_core.messages import AIMessage, ToolMessage
from routes import playground, conversations
from services.quota_service import QuotaError
from test_assistant_read_tool import ReadToolTests, PUBLIC


def decision(name="service_info",args=None):
    return AIMessage(content="",tool_calls=[{"id":"call_1","name":name,"args":{} if args is None else args}],
        response_metadata={"token_usage":{"prompt_tokens":7,"completion_tokens":3,"total_tokens":10}})


def final():
    return AIMessage(content="The public service is operational.",response_metadata={"token_usage":{"prompt_tokens":10,"completion_tokens":3,"total_tokens":13}})


@unittest.skipUnless(os.getenv("EXT01_AUTO_INTEGRATION")=="1","requires disposable PostgreSQL and Redis")
class AutomaticReadToolTests(ReadToolTests):
    __unittest_skip__=False
    def setUp(self):
        super().setUp()
        self.settings.READ_TOOL_AUTOMATIC_ENABLED=True
        response=self.client.put(self.tool_path,headers=self.headers,json={**self.config,"expected_revision":1,"automatic":True})
        self.assertEqual(response.status_code,200,response.text)
        self.client.app.include_router(playground.router)
        self.client.app.include_router(conversations.router)
        self.client.app.dependency_overrides[playground.get_settings]=lambda:self.settings
        self.model.ainvoke_tools=AsyncMock(side_effect=[decision(),final()])
        mocked=patch("services.automatic_read_tool.LLMProviderFactory",return_value=self.factory)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.play_path=f"/api/v1/organizations/{self.org}/playground/chat"

    def ask(self,key="auto-tool-1",**changes):
        return self.client.post(self.play_path,headers={**self.headers,"Idempotency-Key":key},json={
            "assistant_id":self.assistant["id"],"message":"Is the service operational now?",**changes})

    def test_native_selection_executes_once_synthesizes_and_persists_distinct_provenance(self):
        response=self.ask()
        self.assertEqual(response.status_code,200,response.text)
        value=response.json()
        self.assertEqual(value["status"],"answered")
        self.assertEqual(value["sources"],[])
        self.assertEqual(value["tool_results"][0]["result"],PUBLIC.model_dump())
        self.assertEqual(value["usage"]["total_tokens"],23)
        self.reader.assert_awaited_once()
        self.assertEqual(self.model.ainvoke_tools.await_count,2)
        self.model.ainvoke.assert_not_called()
        calls=self.model.ainvoke_tools.await_args_list
        self.assertIsInstance(calls[1].args[0][-1],ToolMessage)
        self.assertEqual(calls[1].args[0][-1].tool_call_id,"call_1")
        self.assertEqual(calls[1].kwargs["tool_choice"],"none")
        self.assertNotIn("service.example.test",str(calls[0].args))
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"3")
        self.assertEqual(self.sql("SELECT sum(accounted_tokens)||':'||sum(estimated_cost_micro) FROM usage_events"),"23:46")
        self.assertEqual(self.ask().json(),value)
        self.assertEqual(self.model.ainvoke_tools.await_count,2)
        history=self.client.get(f"/api/v1/organizations/{self.org}/conversations/{value['conversation_id']}",headers=self.headers).json()
        self.assertEqual(history["messages"][0]["tool_results"],[])
        self.assertEqual(history["messages"][1]["tool_results"],value["tool_results"])
        self.assertEqual(history["messages"][1]["sources"],[])
        self.assertEqual(self.sql("SELECT outcome FROM messages WHERE role='assistant'"),"tool")  # EXT-07.B

    def test_no_tool_decision_discards_ungrounded_text_and_uses_existing_rag(self):
        self.model.ainvoke_tools.side_effect=None
        self.model.ainvoke_tools.return_value=AIMessage(content="UNSUPPORTED MADE UP ANSWER",response_metadata={"token_usage":{"prompt_tokens":7,"completion_tokens":3,"total_tokens":10}})
        response=self.ask()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["answer"],"Friday")
        self.assertNotIn("tool_results",response.json())
        self.assertNotIn("MADE UP",response.text)
        self.assertTrue(response.json()["sources"])
        self.assertEqual(response.json()["usage"]["total_tokens"],23)
        self.reader.assert_not_called()
        self.model.ainvoke.assert_awaited_once()

    def test_operator_or_assistant_opt_out_preserves_no_planner_baseline(self):
        self.settings.READ_TOOL_AUTOMATIC_ENABLED=False
        self.assertEqual(self.ask().status_code,200)
        self.settings.READ_TOOL_AUTOMATIC_ENABLED=True
        edit=self.client.put(self.tool_path,headers=self.headers,json={**self.config,"expected_revision":2,"automatic":False})
        self.assertEqual(edit.status_code,200,edit.text)
        self.assertEqual(self.ask("assistant-opt-out").status_code,200)
        self.model.ainvoke_tools.assert_not_called()
        self.reader.assert_not_called()

    def test_model_cannot_choose_url_unknown_tool_arguments_or_multiple_calls(self):
        choices=[decision(name="delete_orders"),decision(args={"url":"http://127.0.0.1","customer_id":"private"}),
            AIMessage(content="",tool_calls=[{"id":"call_1","name":"service_info","args":{}},{"id":"call_2","name":"service_info","args":{}}])]
        self.model.ainvoke_tools.side_effect=choices
        for index in range(len(choices)):
            response=self.ask(f"denied-{index}")
            self.assertEqual(response.status_code,502,response.text)
        self.reader.assert_not_called()
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")

    def test_tool_failure_stops_before_final_model_and_replays_without_work(self):
        self.reader.side_effect=QuotaError(504,"tool_timeout")
        response=self.ask()
        self.assertEqual(response.status_code,504,response.text)
        self.assertEqual(self.ask().json(),response.json())
        self.assertEqual(self.model.ainvoke_tools.await_count,1)
        self.reader.assert_awaited_once()
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")

    def test_final_model_cannot_loop_or_request_another_tool(self):
        self.model.ainvoke_tools.side_effect=[decision(),decision()]
        response=self.ask()
        self.assertEqual(response.status_code,502,response.text)
        self.reader.assert_awaited_once()
        self.assertEqual(self.model.ainvoke_tools.await_count,2)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")

    def test_permission_change_during_selection_prevents_http(self):
        async def revoked(*args,**kwargs):
            self.sql("UPDATE auth_sessions SET revoked_at=now()")
            return decision()
        self.model.ainvoke_tools.side_effect=revoked
        response=self.ask()
        self.assertEqual(response.status_code,401,response.text)
        self.reader.assert_not_called()

    def test_approval_change_during_http_prevents_synthesis_and_replay(self):
        async def changed(*args):
            self.sql("UPDATE assistant_read_tools SET revision=revision+1")
            return PUBLIC
        self.reader.side_effect=changed
        response=self.ask()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.model.ainvoke_tools.await_count,1)
        self.assertEqual(self.ask().status_code,409)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")

    def test_concurrent_duplicate_key_has_one_model_tool_workflow(self):
        async def slow(*args):
            self.assertEqual(self.sql("SELECT count(*) FROM pg_stat_activity WHERE usename='mini_rag' AND state LIKE 'idle in transaction%'"),"0")
            await asyncio.sleep(.2)
            return PUBLIC
        self.reader.side_effect=slow
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(lambda _:self.ask(),range(2)))
        self.assertEqual(sorted(r.status_code for r in replies),[200,409])
        self.reader.assert_awaited_once()
        self.assertEqual(self.model.ainvoke_tools.await_count,2)

    def test_tool_cost_cap_and_unsupported_provider_fail_before_http(self):
        self.settings.READ_TOOL_COST_MICRO=1000000
        self.set_policy(max_request_cost_micro=500000)
        response=self.ask()
        self.assertEqual(response.status_code,429,response.text)
        self.reader.assert_not_called()
        self.assertEqual(self.model.ainvoke_tools.await_count,1)
        self.settings.GENERATION_BACKEND="UNSUPPORTED"
        response=self.ask("unsupported")
        self.assertEqual(response.status_code,503,response.text)
        self.assertEqual(self.model.ainvoke_tools.await_count,1)

    def test_timeout_during_selection_never_runs_http_and_keeps_unknown_usage(self):
        started=asyncio.Event()
        async def wait_model(*args,**kwargs):
            started.set()
            await asyncio.Event().wait()
        self.model.ainvoke_tools.side_effect=wait_model
        async def timed(awaitable,timeout):
            task=asyncio.create_task(awaitable)
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            raise asyncio.TimeoutError()
        with patch("routes.playground.asyncio",SimpleNamespace(wait_for=timed)):
            response=self.ask()
        self.assertEqual(response.status_code,504,response.text)
        self.assertEqual(self.ask().json(),response.json())
        self.reader.assert_not_called()
        self.assertEqual(self.sql("SELECT status FROM usage_events"),"UNKNOWN")
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")

    def test_message_provenance_and_idempotent_reply_settle_atomically(self):
        original=UsageTicket.finish
        async def failed_commit(ticket,reply,*,session=None):
            if session is not None:
                raise SQLAlchemyError("private database diagnostic")
            return await original(ticket,reply)
        with patch.object(UsageTicket,"finish",failed_commit):
            response=self.ask()
        self.assertEqual(response.status_code,503,response.text)
        self.assertNotIn("private database",response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")
        self.assertEqual(self.ask().json(),response.json())
        self.reader.assert_awaited_once()
        self.assertEqual(self.model.ainvoke_tools.await_count,2)

    def test_populated_tool_evidence_downgrade_is_guarded(self):
        self.assertEqual(self.ask().status_code,200)
        with self.assertRaisesRegex(Exception,"Refusing to discard message tool evidence"):
            self.migrate(command.downgrade,"0018")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"),migration_head())  # refused downgrade rolls back to head
        self.assertEqual(self.sql("SELECT count(*) FROM messages WHERE tool_results <> '[]'::jsonb"),"1")


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(AutomaticReadToolTests(name) for name in AutomaticReadToolTests.__dict__ if name.startswith("test_"))
