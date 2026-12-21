"""Real pinned Cohere SDK + mock HTTP: native tool selection and synthesis, no live calls."""
import json
import unittest
from unittest.mock import patch

import cohere
import httpx
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from stores.llm import LLMProviderFactory
from stores.llm.langchain_adapters import ProviderError
from services.tool_messages import SERVICE_INFO_TOOL
from test_langchain_providers import settings, COHERE


def response(*, text=None, calls=None, finish="TOOL_CALL", usage=True):
    value = {"id": "synthetic-response", "finish_reason": finish,
             "message": {"role": "assistant", "content": [{"type": "text", "text": text}] if text is not None else None,
                         "tool_calls": calls}}
    if usage:
        value["usage"] = {"billed_units": {"input_tokens": 5, "output_tokens": 3},
                          "tokens": {"input_tokens": 7, "output_tokens": 3}}
    return value


def call(arguments="{}", name="service_info", id="call_1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}


class CohereToolTests(unittest.IsolatedAsyncioTestCase):
    def model(self, handler):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        sdk = cohere.ClientV2(api_key="synthetic-test-key", httpx_client=client)
        self.addCleanup(sdk.__exit__, None, None, None)
        config = settings()
        config.GENERATION_MODEL_ID = "command-a-03-2025"
        with patch(COHERE, return_value=sdk):
            return LLMProviderFactory(config, max_retries=0).create("COHERE", for_generation=True)

    async def test_pinned_sdk_round_trip_preserves_arguments_result_and_usage(self):
        requests = []
        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json=response(calls=[call()]) if len(requests) == 1 else
                                  response(text="الخدمة تعمل", finish="COMPLETE"))
        model = self.model(handler)
        messages = [SystemMessage(content="Route safely"), HumanMessage(content="حالة الخدمة؟")]
        decision = await model.ainvoke_tools(messages, tools=[SERVICE_INFO_TOOL], max_tokens=100)
        self.assertEqual(decision.tool_calls, [{"id": "call_1", "name": "service_info", "args": {}}])
        result = await model.ainvoke_tools([*messages, decision, ToolMessage(content='{"status":"operational"}', tool_call_id="call_1")],
            tools=[SERVICE_INFO_TOOL], tool_choice="none", max_tokens=80)
        self.assertEqual(result.content, "الخدمة تعمل")
        self.assertEqual(result.response_metadata["token_usage"], {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10})
        self.assertEqual(requests[0]["model"], "command-a-03-2025")
        self.assertNotIn("tool_choice", requests[0])  # Cohere defaults to automatic selection.
        self.assertEqual(requests[1]["tool_choice"], "NONE")
        self.assertEqual(requests[1]["max_tokens"], 80)
        self.assertIsNone(requests[1]["messages"][-2].get("content"))
        self.assertEqual(requests[1]["messages"][-2]["tool_calls"][0]["function"]["arguments"], "{}")
        self.assertEqual(requests[1]["messages"][-1], {"role": "tool", "tool_call_id": "call_1",
            "content": [{"type": "document", "document": {"data": '{"status":"operational"}'}}]})
        self.assertNotIn("response_format", requests[1])

    async def test_no_tool_decision_and_unknown_usage(self):
        model = self.model(lambda _: httpx.Response(200, json=response(text="RAG", finish="COMPLETE", usage=False)))
        value = await model.ainvoke_tools([HumanMessage(content="document question")], tools=[SERVICE_INFO_TOOL], max_tokens=50)
        self.assertFalse(value.tool_calls)
        self.assertEqual(value.response_metadata["token_usage"], {})

    async def test_parallel_bad_arguments_and_unfinished_results_fail_with_usage(self):
        values = [response(calls=[call(), call(id="call_2")]), response(calls=[call(arguments="not-json")]),
                  response(calls=[call(arguments="[]")]), response(calls=[call(id="bad\nheader")]),
                  response(text="truncated", finish="MAX_TOKENS"), response(text="", finish="COMPLETE"),
                  response(calls=[call()], finish="COMPLETE")]
        for value in values:
            with self.subTest(value=value["finish_reason"]):
                model = self.model(lambda _, value=value: httpx.Response(200, json=value))
                with self.assertRaises(ProviderError) as caught:
                    await model.ainvoke_tools([HumanMessage(content="q")], tools=[SERVICE_INFO_TOOL], max_tokens=100)
                self.assertEqual(caught.exception.usage["total_tokens"], 10)

    async def test_final_step_cannot_request_another_tool(self):
        model = self.model(lambda _: httpx.Response(200, json=response(calls=[call()])))
        with self.assertRaises(ProviderError):
            await model.ainvoke_tools([ToolMessage(content="result", tool_call_id="call_1")],
                tools=[SERVICE_INFO_TOOL], tool_choice="none", max_tokens=80)

    async def test_provider_rejection_never_retries_or_strips_tools(self):
        for status in (400, 422, 429, 500):
            requests = []
            def handler(request):
                requests.append(json.loads(request.content))
                return httpx.Response(status, json={"message": "private diagnostic"})
            model = self.model(handler)
            with self.subTest(status=status), self.assertRaises(ProviderError) as caught:
                await model.ainvoke_tools([HumanMessage(content="q")], tools=[SERVICE_INFO_TOOL], max_tokens=100)
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]["tools"], [SERVICE_INFO_TOOL])
            self.assertNotIn("private diagnostic", str(caught.exception))
