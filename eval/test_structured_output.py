"""Offline checks for native JSON-schema output. Run from src (see README.md)."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
from cohere.core.api_error import ApiError
from openai import BadRequestError

from controller.NLPController import ANSWER_JSON_SCHEMA, NLPController
from stores.llm.providers import CoHereProvider, OpenAIProvider
from stores.llm.templates import TemplateParser
from stores.vectordb.schemes import RetrievedDocument

ANSWER = '{"answer": "Friday", "source_numbers": [1]}'


def openai_response(content=ANSWER, refusal=None):
    message = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


def bad_request():
    response = httpx.Response(400, request=httpx.Request("POST", "http://test/chat/completions"))
    return BadRequestError("response_format not supported", response=response, body=None)


def openai_provider():
    provider = OpenAIProvider(api_key="test")
    provider.set_generation_model("model")
    provider.client = Mock()
    return provider


class OpenAIStructuredOutputTests(unittest.TestCase):
    def test_sends_strict_schema(self):
        provider = openai_provider()
        provider.client.chat.completions.create.return_value = openai_response()
        usage = {}
        self.assertEqual(provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA, usage=usage), ANSWER)
        response_format = provider.client.chat.completions.create.call_args.kwargs["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        self.assertEqual(response_format["json_schema"]["schema"], ANSWER_JSON_SCHEMA["schema"])
        self.assertTrue(usage["structured_output"])

    def test_plain_request_without_schema(self):
        provider = openai_provider()
        provider.client.chat.completions.create.return_value = openai_response()
        usage = {}
        provider.generate_text("q", usage=usage)
        self.assertNotIn("response_format", provider.client.chat.completions.create.call_args.kwargs)
        self.assertFalse(usage["structured_output"])

    def test_rejected_schema_falls_back_and_is_remembered(self):
        provider = openai_provider()
        create = provider.client.chat.completions.create
        create.side_effect = [bad_request(), openai_response(), openai_response()]
        usage = {}
        self.assertEqual(provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA, usage=usage), ANSWER)
        self.assertNotIn("response_format", create.call_args_list[1].kwargs)
        self.assertFalse(provider.structured_output_supported)
        self.assertFalse(usage["structured_output"])
        provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA)
        self.assertEqual(create.call_count, 3)
        self.assertNotIn("response_format", create.call_args_list[2].kwargs)

    def test_unrelated_bad_request_keeps_schema_enabled(self):
        provider = openai_provider()
        provider.client.chat.completions.create.side_effect = [bad_request(), bad_request()]
        self.assertIsNone(provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA))
        self.assertTrue(provider.structured_output_supported)

    def test_refusal(self):
        provider = openai_provider()
        provider.client.chat.completions.create.return_value = openai_response(None, "no")
        self.assertIsNone(provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA))


def cohere_response(text=ANSWER):
    item = SimpleNamespace(type="text", text=text)
    return SimpleNamespace(message=SimpleNamespace(content=[item]), usage=None)


class CohereStructuredOutputTests(unittest.TestCase):
    def setUp(self):
        self.provider = CoHereProvider(api_key="test")
        self.provider.set_generation_model("model")
        self.provider.client = Mock()

    def test_sends_json_object_schema(self):
        self.provider.client.chat.return_value = cohere_response()
        usage = {}
        self.assertEqual(self.provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA, usage=usage), ANSWER)
        self.assertEqual(self.provider.client.chat.call_args.kwargs["response_format"], {
            "type": "json_object", "json_schema": ANSWER_JSON_SCHEMA["schema"],
        })
        self.assertTrue(usage["structured_output"])

    def test_rejected_schema_falls_back(self):
        chat = self.provider.client.chat
        chat.side_effect = [ApiError(status_code=400, body="bad schema"), cohere_response()]
        self.assertEqual(self.provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA), ANSWER)
        self.assertNotIn("response_format", chat.call_args.kwargs)
        self.assertFalse(self.provider.structured_output_supported)

    def test_server_error_is_not_retried(self):
        self.provider.client.chat.side_effect = ApiError(status_code=500, body="down")
        self.assertIsNone(self.provider.generate_text("q", json_schema=ANSWER_JSON_SCHEMA))
        self.assertEqual(self.provider.client.chat.call_count, 1)
        self.assertTrue(self.provider.structured_output_supported)


class ControllerSchemaTests(unittest.TestCase):
    def answer(self, enabled):
        from langchain_core.messages import AIMessage

        controller = NLPController.__new__(NLPController)
        controller.app_settings = SimpleNamespace(
            GENERATION_STRUCTURED_OUTPUT=enabled, RAG_EXCERPT_MAX_CHARS=4000
        )
        controller.generation_client = Mock()
        controller.generation_client.invoke.return_value = AIMessage(content=ANSWER)
        document = RetrievedDocument(id="1", text="Open Friday", score=1.0)
        result = controller.generate_grounded_answer("When?", [document], templates=TemplateParser("en"))
        self.assertEqual(result[0], "Friday")
        kwargs = controller.generation_client.invoke.call_args.kwargs
        self.assertNotIn("usage", kwargs)
        return kwargs["json_schema"]

    def test_schema_passed_when_enabled(self):
        self.assertIs(self.answer(True), ANSWER_JSON_SCHEMA)

    def test_schema_omitted_when_disabled(self):
        self.assertIsNone(self.answer(False))


if __name__ == "__main__":
    unittest.main()
