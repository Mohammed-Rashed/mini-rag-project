"""Native tool-message SDK boundary; no provider/network calls."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from openai import BadRequestError
import httpx
from stores.llm import LLMProviderFactory
from stores.llm.langchain_adapters import ProviderError
from services.tool_messages import SERVICE_INFO_TOOL, combine_usage
from test_langchain_providers import settings, OPENAI, COHERE


def native(content="",calls=None,finish="tool_calls"):
    return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=7,completion_tokens=3,total_tokens=10),
        choices=[SimpleNamespace(finish_reason=finish,message=SimpleNamespace(content=content,refusal=None,tool_calls=calls or []))])


def call(name="service_info",arguments="{}",id="call_1"):
    return SimpleNamespace(id=id,function=SimpleNamespace(name=name,arguments=arguments))


class NativeReadToolTests(unittest.IsolatedAsyncioTestCase):
    @patch(OPENAI)
    async def test_native_request_preserves_calls_and_matched_tool_result(self,sdk):
        model=LLMProviderFactory(settings(),max_retries=0).create("OPENAI",for_generation=True)
        sdk.return_value.chat.completions.create.return_value=native(calls=[call()])
        messages=[SystemMessage(content="Route safely"),HumanMessage(content="Current service status?")]
        decision=await model.ainvoke_tools(messages,tools=[SERVICE_INFO_TOOL],max_tokens=100)
        self.assertEqual(decision.tool_calls,[{"id":"call_1","name":"service_info","args":{}}])
        kwargs=sdk.return_value.chat.completions.create.call_args.kwargs
        self.assertFalse(kwargs["parallel_tool_calls"])
        self.assertEqual(kwargs["tool_choice"],"auto")
        sdk.return_value.chat.completions.create.return_value=native(content="Operational",finish="stop")
        result=await model.ainvoke_tools([*messages,decision,ToolMessage(content='{"status":"operational"}',tool_call_id="call_1")],
            tools=[SERVICE_INFO_TOOL],tool_choice="none",max_tokens=100)
        wire=sdk.return_value.chat.completions.create.call_args.kwargs["messages"]
        self.assertEqual(wire[-1],{"role":"tool","content":'{"status":"operational"}',"tool_call_id":"call_1"})
        self.assertEqual(wire[-2]["tool_calls"][0]["function"]["arguments"],"{}")
        self.assertEqual(result.content,"Operational")
        self.assertEqual(result.response_metadata["token_usage"]["total_tokens"],10)
        self.assertEqual(sdk.call_args.kwargs["max_retries"],0)
        model.close()

    @patch(OPENAI)
    async def test_parallel_malformed_and_unfinished_calls_fail_with_reported_usage(self,sdk):
        model=LLMProviderFactory(settings(),max_retries=0).create("OPENAI",for_generation=True)
        for value in (native(calls=[call(),call(id="call_2")]),native(calls=[call(arguments="not json")]),
                      native(calls=[call(arguments="[]")]),native(calls=[call(id="bad\nheader")]),native(content="truncated",finish="length")):
            sdk.return_value.chat.completions.create.return_value=value
            with self.assertRaises(ProviderError) as error:
                await model.ainvoke_tools([HumanMessage(content="q")],tools=[SERVICE_INFO_TOOL],max_tokens=100)
            self.assertEqual(error.exception.usage["total_tokens"],10)
        model.close()

    @patch(OPENAI)
    async def test_second_step_cannot_request_another_tool(self,sdk):
        model=LLMProviderFactory(settings(),max_retries=0).create("OPENAI",for_generation=True)
        sdk.return_value.chat.completions.create.return_value=native(calls=[call()])
        with self.assertRaises(ProviderError):
            await model.ainvoke_tools([ToolMessage(content="untrusted result",tool_call_id="call_1")],tools=[SERVICE_INFO_TOOL],tool_choice="none",max_tokens=100)
        model.close()

    @patch(OPENAI)
    async def test_unsupported_endpoint_rejection_has_no_hidden_fallback_or_retry(self,sdk):
        model=LLMProviderFactory(settings(),max_retries=0).create("OPENAI",for_generation=True)
        sdk.return_value.chat.completions.create.side_effect=BadRequestError("private provider diagnostic",
            response=httpx.Response(400,request=httpx.Request("POST","https://provider.test")),body={})
        with self.assertRaises(ProviderError) as error:
            await model.ainvoke_tools([HumanMessage(content="q")],tools=[SERVICE_INFO_TOOL],max_tokens=100)
        self.assertNotIn("private provider",str(error.exception))
        self.assertEqual(sdk.return_value.chat.completions.create.call_count,1)
        model.close()

    def test_unknown_usage_stays_unknown_when_combining_decision_and_answer(self):
        self.assertEqual(combine_usage({"total_tokens":10},{"total_tokens":5})["total_tokens"],15)
        self.assertIsNone(combine_usage({"total_tokens":10},{})["total_tokens"])

    @patch(COHERE)
    async def test_unsupported_provider_is_rejected_before_any_native_sdk_call(self,sdk):
        model=LLMProviderFactory(settings(),max_retries=0).create("COHERE",for_generation=True)
        with self.assertRaises(ProviderError):
            await model.ainvoke_tools([HumanMessage(content="q")],tools=[SERVICE_INFO_TOOL],max_tokens=100)
        sdk.return_value.chat.assert_not_called()
        model.close()
