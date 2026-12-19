"""Offline checks at the LangChain and provider SDK boundaries."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cohere
import httpx
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from openai import APITimeoutError, OpenAI
from pydantic import SecretStr

from controller.NLPController import ANSWER_JSON_SCHEMA, NLPController
from services.catalog import ProjectRef, StoredChunk
from stores.llm import LLMProviderFactory
from stores.llm.langchain_adapters import ProviderError
from stores.llm.templates import TemplateParser
from stores.vectordb.schemes import RetrievedDocument

OPENAI = "stores.llm.providers.OpenAiProvider.OpenAI"
COHERE = "stores.llm.providers.CoHereProvider.cohere.ClientV2"


def settings():
    return SimpleNamespace(
        OPENAI_API_KEY="private-openai", OPENAI_API_URL="http://local.test/v1",
        OPENAI_GENERATION_REASONING_EFFORT="none", COHERE_API_KEY="private-cohere",
        XAI_API_KEY=SecretStr("private-xai"), LLM_TIMEOUT_SECONDS=12,
        GENERATION_MODEL_ID="chat-model", EMBEDDING_MODEL_ID="local-model",
        INPUT_DEFAULT_MAX_CHARACTERS=3, GENERATION_DEFAULT_MAX_TOKENS=100,
        GENERATION_DEFAULT_TEMPERATURE=0.1, EMBEDDING_MODEL_SIZE=None,
    )


def openai_chat(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10),
    )


def embeddings(*vectors):
    return SimpleNamespace(
        data=[SimpleNamespace(index=i, embedding=v) for i, v in enumerate(vectors)],
        usage=SimpleNamespace(prompt_tokens=5, total_tokens=5),
    )


class LangChainProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = settings()
        self.factory = LLMProviderFactory(self.config)

    @patch(OPENAI)
    @patch(COHERE)
    async def test_backfill_can_disable_sdk_retries_without_changing_defaults(self, cohere_sdk, openai_sdk):
        self.factory.create("OPENAI")
        self.assertNotIn("max_retries", openai_sdk.call_args.kwargs)
        factory = LLMProviderFactory(self.config, max_retries=0)
        factory.create("OPENAI")
        self.assertEqual(openai_sdk.call_args.kwargs["max_retries"], 0)

        self.config.EMBEDDING_MODEL_ID = "embed-v4.0"
        self.config.EMBEDDING_MODEL_SIZE = 2
        embed = cohere_sdk.return_value.embed
        embed.return_value.embeddings.float_ = [[0.5, 0.5]]
        await factory.create("COHERE").aembed_documents(["document"])
        self.assertEqual(embed.call_args.kwargs["request_options"], {
            "additional_body_parameters": {"output_dimension": 2}, "max_retries": 0,
        })

    @patch(OPENAI)
    async def test_chat_messages_token_usage_and_model_binding(self, sdk):
        chat = self.factory.create("OPENAI", for_generation=True)
        self.assertIsInstance(chat, BaseChatModel)
        self.assertNotIn("private", repr(chat))
        self.assertEqual(sdk.call_args.kwargs["base_url"], self.config.OPENAI_API_URL)
        self.assertEqual(sdk.call_args.kwargs["timeout"], 12)
        self.config.GENERATION_MODEL_ID = "changed"
        with self.assertRaises(TypeError):
            chat.model_name = "changed"
        create = sdk.return_value.chat.completions.create
        create.return_value = openai_chat("answer")
        messages = [
            SystemMessage(content="system"), HumanMessage(content="previous"),
            AIMessage(content="response"), HumanMessage(content="full question"),
        ]
        answer = await chat.ainvoke(messages, json_schema=ANSWER_JSON_SCHEMA, temperature=0, stop=["end"])
        self.assertIsInstance(answer, AIMessage)
        self.assertEqual(answer.content, "answer")
        self.assertEqual(answer.response_metadata["token_usage"], {
            "prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10,
        })
        self.assertTrue(answer.response_metadata["structured_output"])
        request = create.call_args.kwargs
        self.assertEqual(request["messages"], [
            {"role": "system", "content": "system"}, {"role": "user", "content": "previous"},
            {"role": "assistant", "content": "response"}, {"role": "user", "content": "full question"},
        ])
        self.assertEqual(request["model"], "chat-model")
        self.assertEqual(request["temperature"], 0)
        self.assertEqual(request["stop"], ["end"])
        self.assertEqual(request["extra_body"], {"reasoning_effort": "none"})
        self.assertTrue(request["response_format"]["json_schema"]["strict"])

    @patch(COHERE)
    def test_cohere_thinking_is_excluded_and_usage_is_local(self, sdk):
        chat = self.factory.create("COHERE", for_generation=True)
        self.assertEqual(sdk.call_args.kwargs["timeout"], 12)
        response = SimpleNamespace(
            message=SimpleNamespace(content=[
                SimpleNamespace(type="thinking", text="internal"),
                SimpleNamespace(type="text", text="answer"),
            ]),
            usage=SimpleNamespace(tokens=SimpleNamespace(input_tokens=6.0, output_tokens=2.0)),
        )
        sdk.return_value.chat.return_value = response
        first = chat.invoke("question")
        self.assertEqual(first.content, "answer")
        self.assertEqual(first.response_metadata["token_usage"], {
            "prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8,
        })
        response.usage = None
        self.assertEqual(chat.invoke("next").response_metadata["token_usage"], {})
        self.assertEqual(first.response_metadata["token_usage"]["total_tokens"], 8)

    @patch(OPENAI)
    def test_billed_refusal_keeps_usage_for_the_error_response(self, sdk):
        response = openai_chat(None)
        response.choices[0].message.refusal = "declined"
        sdk.return_value.chat.completions.create.return_value = response
        controller = NLPController.__new__(NLPController)
        controller.app_settings = SimpleNamespace(RAG_EXCERPT_MAX_CHARS=1000, GENERATION_STRUCTURED_OUTPUT=True)
        controller.generation_client = self.factory.create("OPENAI", for_generation=True)
        usage = {}
        result = controller.generate_grounded_answer(
            "Question?", [RetrievedDocument(id="1", text="Excerpt", score=1.0)],
            usage=usage, templates=TemplateParser("en"),
        )
        self.assertIsNone(result)
        self.assertEqual(usage, {
            "prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10, "structured_output": True,
        })

    @patch(OPENAI)
    def test_grok_generation_only_and_missing_keys(self, sdk):
        self.assertIsNone(self.factory.create("GROK"))
        sdk.assert_not_called()
        chat = self.factory.create("GROK", for_generation=True)
        self.assertIsInstance(chat, BaseChatModel)
        self.assertEqual(sdk.call_args.kwargs["api_key"], "private-xai")
        self.assertEqual(sdk.call_args.kwargs["base_url"], "https://api.x.ai/v1")
        self.config.XAI_API_KEY = None
        self.config.COHERE_API_KEY = None
        self.assertIsNone(self.factory.create("GROK", for_generation=True))
        self.assertIsNone(self.factory.create("COHERE"))

    @patch(OPENAI)
    async def test_raw_text_batch_order_query_and_usage(self, sdk):
        model = self.factory.create("OPENAI")
        self.assertIsInstance(model, Embeddings)
        self.assertNotIn("private", repr(model))
        response = embeddings([1.0, 0.0], [0.0, 1.0])
        response.data.reverse()
        create = sdk.return_value.embeddings.create
        create.return_value = response
        usage = {}
        texts = ["أهلا", "Raw input {x}"]
        self.assertEqual(model.embed_documents(texts, usage=usage), [[1, 0], [0, 1]])
        create.assert_called_once_with(model="local-model", input=texts)
        self.assertEqual(usage, {"prompt_tokens": 5, "total_tokens": 5})
        create.return_value = embeddings([1.0] * 1024)
        self.assertEqual(len(await model.aembed_query("سؤال")), 1024)
        self.assertEqual(create.call_args.kwargs["input"], ["سؤال"])
        self.assertEqual(await model.aembed_documents([]), [])
        self.assertEqual(create.call_count, 2)

    def test_backfill_sdk_does_not_retry_rate_limits(self):
        factory = LLMProviderFactory(self.config, max_retries=0)
        cohere_client = cohere.ClientV2
        for backend, sdk in (("OPENAI", OPENAI), ("COHERE", COHERE)):
            respond = Mock(side_effect=lambda _: httpx.Response(429, json={"message": "limited"}))
            with self.subTest(backend=backend), httpx.Client(transport=httpx.MockTransport(respond)) as client:
                def create_client(**kwargs):
                    if backend == "OPENAI":
                        return OpenAI(http_client=client, **kwargs)
                    return cohere_client(httpx_client=client, **kwargs)

                with patch(sdk, side_effect=create_client), self.assertLogs(level="ERROR"):
                    with self.assertRaises(ProviderError):
                        factory.create(backend).embed_documents(["document"])
                self.assertEqual(respond.call_count, 1)

    def test_cohere_sdk_query_document_types_and_output_dimension(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={
                "id": "1", "texts": ["test"], "embeddings": {"float": [[1.0, 2.0]]},
                "meta": {"billed_units": {"input_tokens": 5}},
            })

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            sdk = cohere.ClientV2(api_key="fake", httpx_client=client)
            with patch(COHERE, return_value=sdk):
                self.config.EMBEDDING_MODEL_SIZE = 2
                self.config.EMBEDDING_MODEL_ID = "embed-v4.0"
                model = self.factory.create("COHERE")
                usage = {}
                self.assertEqual(model.embed_query("test", usage=usage), [1, 2])
                self.assertEqual(usage, {"prompt_tokens": 5, "total_tokens": 5})
                self.config.EMBEDDING_MODEL_ID = "embed-multilingual-v3.0"
                self.factory.create("COHERE").embed_documents(["test"])
        self.assertEqual(requests[0]["input_type"], "search_query")
        self.assertEqual(requests[0]["output_dimension"], 2)
        self.assertEqual(requests[1]["input_type"], "search_document")
        self.assertNotIn("output_dimension", requests[1])

    @patch(OPENAI)
    def test_invalid_batch_responses_fail_without_misaligning_chunks(self, sdk):
        model = self.factory.create("OPENAI")
        create = sdk.return_value.embeddings.create
        duplicate = embeddings([1], [2])
        duplicate.data[1].index = 0
        for result in (duplicate, embeddings([1]), embeddings([], []), embeddings([1], [1, 2]),
                       embeddings([1], [float("nan")]), embeddings([1], [float("inf")])):
            create.return_value = result
            with self.assertRaises(ProviderError):
                model.embed_documents(["one", "two"])
        self.config.EMBEDDING_MODEL_SIZE = 1024
        create.return_value = embeddings([1.0, 2.0])
        with self.assertRaises(ProviderError):
            self.factory.create("OPENAI").embed_query("short")
        self.assertEqual(create.call_args.kwargs["dimensions"], 1024)

    def test_openai_sdk_batch_and_inferred_collection_dimensions(self):
        requests = []

        def respond(request):
            inputs = json.loads(request.content)["input"]
            requests.append(inputs)
            return httpx.Response(200, json={
                "object": "list", "model": "local-model",
                "data": [{"object": "embedding", "index": i, "embedding": [float(i + 1)] * 1024}
                         for i in reversed(range(len(inputs)))],
                "usage": {"prompt_tokens": 6, "total_tokens": 6},
            })

        controller = NLPController.__new__(NLPController)
        controller.app_settings = self.config
        store = controller.vectordb_client = Mock()
        store.get_collection_info.return_value = None
        store.insert_many.return_value = 2
        project = ProjectRef("1", "Demo", "Demo")
        chunks = [StoredChunk("A", "first", {"page": 1}), StoredChunk("B", "second", {"page": 2})]
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            sdk = OpenAI(api_key="fake", base_url=self.config.OPENAI_API_URL, http_client=client)
            with patch(OPENAI, return_value=sdk):
                controller.embedding_client = self.factory.create("OPENAI")
            self.assertEqual(controller.index_into_vector_db(project, chunks), 2)
            self.assertEqual(store.create_collection.call_args.kwargs["embedding_size"], 1024)
            records = store.insert_many.call_args.kwargs["records"]
            self.assertEqual([(r.id, r.vector[0], r.metadata["page"]) for r in records],
                             [("A", 1.0, 1), ("B", 2.0, 2)])

            store.get_collection_info.return_value = SimpleNamespace(vector_size=1536)
            self.assertEqual(controller.index_into_vector_db(project, chunks), 0)
            self.assertIsNone(controller.search_vector_db_collection(project, "query"))
            store.search_by_vector.assert_not_called()
            store.insert_many.assert_called_once()
        self.assertEqual(requests, [["first", "second"], ["first", "second"], ["query"]])

    @patch(OPENAI)
    def test_timeout_does_not_expose_content(self, sdk):
        error = APITimeoutError(request=httpx.Request("POST", "http://local.test/private"))
        sdk.return_value.chat.completions.create.side_effect = error
        sdk.return_value.embeddings.create.side_effect = error
        with self.assertLogs(level="ERROR") as logs:
            with self.assertRaises(ProviderError):
                self.factory.create("OPENAI", for_generation=True).invoke("private text")
            with self.assertRaises(ProviderError):
                self.factory.create("OPENAI").embed_query("private text")
        self.assertNotIn("private", str(logs.output))
