"""EXT01_INTEGRATION=1: EXT-01.3.C native routing from catalog grants on disposable PostgreSQL and Redis.

Model decisions are native-message doubles and the pinned JSON reader is replaced at its boundary,
so there are no provider or external HTTP calls.
"""
import os
import unittest
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, ToolMessage

from routes import conversations, playground
from services.quota_service import QuotaError
from test_tool_catalog import ToolCatalogTests


def decision(name="branch_hours", args=None):
    return AIMessage(content="", tool_calls=[{"id": "call_1", "name": name, "args": {"branch_code": 12} if args is None else args}],
                     response_metadata={"token_usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})


def final(text="The North branch is open now."):
    return AIMessage(content=text, response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}})


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class CatalogRoutingTests(ToolCatalogTests):
    __unittest_skip__ = False

    def setUp(self):
        super().setUp()
        self.settings.READ_TOOL_AUTOMATIC_ENABLED = True
        self.client.app.include_router(playground.router)
        self.client.app.include_router(conversations.router)
        self.client.app.dependency_overrides[playground.get_settings] = lambda: self.settings
        self.assertEqual(self.grant(self.assistant["id"], self.hours["id"]).status_code, 201)
        self.model.ainvoke_tools = AsyncMock(side_effect=[decision(), final()])
        mocked = patch("services.automatic_read_tool.LLMProviderFactory", return_value=self.factory)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.play_path = f"{self.base}/playground/chat"

    def ask(self, key="catalog-route-1"):
        return self.client.post(self.play_path, headers={**self.auth(), "Idempotency-Key": key},
                                json={"assistant_id": self.assistant["id"], "message": "Is branch 12 open now?"})

    def offered(self, call=0):
        return [tool["function"]["name"] for tool in self.model.ainvoke_tools.await_args_list[call].kwargs["tools"]]

    def test_granted_tool_runs_once_with_validated_arguments_and_keeps_catalog_provenance(self):
        response = self.ask()
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["answer"], "The North branch is open now.")
        self.assertEqual(value["sources"], [])
        evidence = value["tool_results"][0]
        self.assertEqual({k: evidence[k] for k in ("tool", "tool_id", "tool_name", "revision", "arguments", "truncated")},
                         {"tool": "catalog", "tool_id": self.hours["id"], "tool_name": "branch_hours", "revision": 1,
                          "arguments": {"branch_code": 12}, "truncated": []})
        self.assertEqual(evidence["result"], {"branch": "North", "open_now": True, "days": ["Sat"], "note": None})
        self.assertEqual(value["usage"]["total_tokens"], 23)
        # Generated definition from the stored declaration; no URL or ids reach the model.
        planner = self.model.ainvoke_tools.await_args_list[0]
        tool = planner.kwargs["tools"][0]["function"]
        self.assertEqual(tool["parameters"]["required"], ["branch_code"])
        self.assertNotIn("branches.example.test", str(planner))
        self.assertNotIn(self.hours["id"], str(planner))
        last = self.model.ainvoke_tools.await_args_list[1]
        self.assertIsInstance(last.args[0][-1], ToolMessage)
        self.assertEqual(last.kwargs["tool_choice"], "none")
        self.assertEqual(self.reader.call_count, 1)
        self.assertEqual(self.reader.call_args.args[4], [("branch", "12")])
        self.model.ainvoke.assert_not_called()
        # Replay returns the stored reply without another model or HTTP call.
        self.assertEqual(self.ask().json(), value)
        self.assertEqual((self.model.ainvoke_tools.await_count, self.reader.call_count), (2, 1))
        history = self.client.get(f"{self.base}/conversations/{value['conversation_id']}", headers=self.auth()).json()
        self.assertEqual(history["messages"][1]["tool_results"], value["tool_results"])

    def test_only_granted_enabled_approved_tools_are_offered(self):
        self.assertEqual(self.grant(self.assistant["id"], self.catalog["id"]).status_code, 201)
        self.assertEqual(self.ask("both").status_code, 200)
        self.assertEqual(sorted(self.offered()), ["branch_hours", "catalog_lookup"])
        disabled = self.client.patch(f"{self.base}/tools/{self.catalog['id']}", headers=self.auth(),
                                     json={"expected_revision": 1, "enabled": False})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.model.ainvoke_tools.side_effect = [decision(), final()]
        self.assertEqual(self.ask("one").status_code, 200)
        self.assertEqual(self.offered(2), ["branch_hours"])
        # Unapproved destination: nothing executable, so the normal RAG path runs with no planner call.
        self.settings.READ_TOOL_ALLOWED_HOSTS = ["catalog.example.test"]
        calls = self.model.ainvoke_tools.await_count
        response = self.ask("none")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("tool_results", response.json())
        self.assertEqual(self.model.ainvoke_tools.await_count, calls)

    def test_no_grant_or_operator_opt_out_keeps_rag_without_planner(self):
        self.settings.READ_TOOL_AUTOMATIC_ENABLED = False
        self.assertEqual(self.ask("off").status_code, 200)
        self.settings.READ_TOOL_AUTOMATIC_ENABLED = True
        revoke = self.client.delete(f"{self.base}/assistants/{self.assistant['id']}/tool-grants/{self.hours['id']}", headers=self.auth())
        self.assertEqual(revoke.status_code, 204, revoke.text)
        self.assertEqual(self.ask("revoked").status_code, 200)
        self.model.ainvoke_tools.assert_not_called()
        self.reader.assert_not_called()

    def test_no_tool_decision_uses_existing_rag(self):
        self.model.ainvoke_tools.side_effect = None
        self.model.ainvoke_tools.return_value = final("UNSUPPORTED MADE UP ANSWER")
        response = self.ask()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("MADE UP", response.text)
        self.assertNotIn("tool_results", response.json())
        self.reader.assert_not_called()
        self.model.ainvoke.assert_awaited_once()

    def test_foreign_unknown_or_invalid_calls_never_execute(self):
        choices = [decision("catalog_lookup", {"search": "lamp"}),  # exists in the org but is not granted
                   decision("service_info", {}), decision("delete_orders", {}),
                   decision(args={"branch_code": "12"}), decision(args={}), decision(args={"branch_code": 0}),
                   decision(args={"branch_code": 12, "url": "http://127.0.0.1"}),
                   AIMessage(content="", tool_calls=[{"id": "a", "name": "branch_hours", "args": {"branch_code": 1}},
                                                     {"id": "b", "name": "branch_hours", "args": {"branch_code": 2}}])]
        self.model.ainvoke_tools.side_effect = choices
        for index in range(len(choices)):
            response = self.ask(f"denied-{index}")
            self.assertEqual(response.status_code, 502, response.text)
            self.assertEqual(response.json()["error"]["code"], "tool_call_denied")
        self.reader.assert_not_called()
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")

    def test_revocation_or_edit_during_selection_prevents_http(self):
        for key, change in (("revoked", "DELETE FROM assistant_tool_grants"),
                            ("edited", "UPDATE org_tools SET revision = revision + 1")):
            self.setUp_grant()

            async def changed(*args, change=change, **kwargs):
                self.sql(change)
                return decision()
            self.model.ainvoke_tools.side_effect = changed
            response = self.ask(key)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["error"]["code"], "replay_context_changed")
        self.reader.assert_not_called()

    def setUp_grant(self):
        self.grant(self.assistant["id"], self.hours["id"])

    def test_change_during_http_prevents_answer_and_persistence(self):
        async def edited(reader, definition, settings, secret, query=()):
            self.sql("UPDATE org_tools SET revision = revision + 1")
            return {"branch": {"label": "North"}, "status": {"open": True}}
        self.reader.side_effect = edited
        response = self.ask()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.model.ainvoke_tools.await_count, 1)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")

    def test_tool_failure_stops_before_final_model_and_replays_without_work(self):
        self.reader.side_effect = QuotaError(502, "tool_schema_mismatch")
        response = self.ask()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(response.json()["error"]["code"], "tool_schema_mismatch")
        self.assertEqual(self.ask().json(), response.json())
        self.assertEqual((self.model.ainvoke_tools.await_count, self.reader.call_count), (1, 1))

    def test_final_model_cannot_request_another_tool(self):
        self.model.ainvoke_tools.side_effect = [decision(), decision()]
        self.assertEqual(self.ask().status_code, 502)
        self.assertEqual(self.reader.call_count, 1)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")

    def test_unsupported_provider_fails_before_http(self):
        self.settings.GENERATION_BACKEND = "UNSUPPORTED"
        response = self.ask()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["error"]["code"], "tool_provider_unsupported")
        self.reader.assert_not_called()

    def test_cohere_sdk_playground_round_trip_is_metered_and_replayed(self):
        import json
        import cohere
        import httpx
        from stores.llm import LLMProviderFactory
        from test_cohere_tools import response, call
        from test_langchain_providers import COHERE, settings as provider_settings

        requests = []
        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json=response(calls=[call(name="branch_hours", arguments='{"branch_code":12}')])
                if len(requests) == 1 else response(text="The North branch is open now.", finish="COMPLETE"))
        self.settings.GENERATION_BACKEND = "COHERE"
        self.settings.GENERATION_MODEL_ID = "command-a-03-2025"
        self.settings.COHERE_API_KEY = "synthetic-test-key"
        self.set_policy(pricing={**self.limits["pricing"], "version": "cohere-native-test-v1", "generation_provider": "COHERE",
                                 "generation_model": "command-a-03-2025"})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            sdk = cohere.ClientV2(api_key="synthetic-test-key", httpx_client=client)
            with patch(COHERE, return_value=sdk):
                config = provider_settings()
                config.GENERATION_MODEL_ID = self.settings.GENERATION_MODEL_ID
                model = LLMProviderFactory(config, max_retries=0).create("COHERE", for_generation=True)
            self.factory.create.side_effect = lambda provider, **kwargs: model if kwargs.get("for_generation") else self.embeddings
            result = self.ask("cohere-native")
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["answer"], "The North branch is open now.")
            self.assertEqual(result.json()["tool_results"][0]["tool_name"], "branch_hours")
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[-1]["tool_choice"], "NONE")
            self.assertEqual(self.reader.call_count, 1)
            self.assertEqual(self.sql("SELECT count(*) FROM usage_events WHERE kind='generation'"), "2")
            self.assertEqual(self.ask("cohere-native").json(), result.json())
            self.assertEqual(len(requests), 2)
            self.assertEqual(self.reader.call_count, 1)


def load_tests(loader, tests, pattern):
    # Only this slice's tests; the inherited catalog/usage suites run in their own modules.
    names = sorted(name for name in vars(CatalogRoutingTests) if name.startswith("test_"))
    return unittest.TestSuite(CatalogRoutingTests(name) for name in names)
