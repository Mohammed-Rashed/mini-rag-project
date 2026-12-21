"""LangChain interfaces backed by the existing OpenAI-compatible and Cohere clients."""
from dataclasses import dataclass, field
from math import isfinite
from typing import List, Optional
import asyncio
import json
import re

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.pydantic_v1 import PrivateAttr

from .LLMEnums import DocumentTypeEnum
from .LLMInterface import LLMInterface


class ProviderError(RuntimeError):
    """A provider failed or returned unusable output."""

    def __init__(self, message: str, *, usage: Optional[dict] = None):
        super().__init__(message)
        self.usage = usage or {}


class ProviderChatModel(BaseChatModel):
    backend: str
    model_name: str
    _provider: LLMInterface = PrivateAttr()

    class Config:
        allow_mutation = False

    def __init__(self, provider: LLMInterface, backend: str, model_name: str):
        super().__init__(backend=backend, model_name=model_name, cache=False)
        provider.set_generation_model(model_name)
        self._provider = provider

    @property
    def _llm_type(self) -> str:
        return self.backend.lower()

    @property
    def _identifying_params(self) -> dict:
        return {"model_name": self.model_name}

    def close(self):
        self._provider.close()

    async def ainvoke_tools(self,messages,*,tools,tool_choice="auto",max_tokens=None,temperature=0):
        if self.backend not in ("OPENAI","GROK","COHERE") or tool_choice not in ("auto","none"):
            raise ProviderError("Native tool calling is unavailable")
        return await asyncio.to_thread(self._tool_message,messages,tools,tool_choice,max_tokens,temperature)

    def _tool_message(self,messages,tools,choice,maximum,temperature):
        if type(maximum) is not int or not 1<=maximum<=1000000:
            raise ValueError("Expected an explicit bounded output budget")
        roles={SystemMessage:"system",HumanMessage:"user",AIMessage:"assistant",ToolMessage:"tool"}
        if not messages or type(messages[-1]) not in (HumanMessage,ToolMessage):
            raise ValueError("Expected a question or a matched tool result")
        wire=[]
        for message in messages:
            if type(message) not in roles or not isinstance(message.content,str):
                raise ValueError("Expected text-only native tool messages")
            item={"role":roles[type(message)],"content":message.content}
            if type(message) is AIMessage and message.tool_calls:
                item["tool_calls"]=[{"id":call["id"],"type":"function","function":{"name":call["name"],
                    "arguments":json.dumps(call["args"],separators=(",",":"))}} for call in message.tool_calls]
            if type(message) is ToolMessage:
                item["tool_call_id"]=message.tool_call_id
            wire.append(item)
        usage={}
        result=self._provider.generate_tool_message(wire,tools,choice,max_output_token=maximum,temperature=temperature,usage=usage)
        try:
            if result is None or not isinstance(result["content"],str) or len(result["content"])>200000:
                raise ValueError()
            calls=result["tool_calls"]
            if not isinstance(calls,list) or len(calls)>1 or (choice=="none" and calls):
                raise ValueError()
            parsed=[]
            for call in calls:
                if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",call["id"]) or
                    not re.fullmatch(r"[A-Za-z0-9_]{1,64}",call["name"]) or not isinstance(call["arguments"],str) or len(call["arguments"])>4096):
                    raise ValueError()
                args=json.loads(call["arguments"])
                if not isinstance(args,dict):
                    raise ValueError()
                parsed.append({"id":call["id"],"name":call["name"],"args":args})
            if bool(parsed)!=(result["finish_reason"]=="tool_calls") or (not parsed and not result["content"].strip()):
                raise ValueError()
            return AIMessage(content=result["content"],tool_calls=parsed,response_metadata={"token_usage":usage})
        except (ValueError,TypeError,KeyError):
            raise ProviderError("Native tool response is unusable",usage=usage) from None

    def _generate(
        self, messages: List[BaseMessage], stop=None, run_manager=None, *,
        json_schema=None, temperature=None, max_tokens=None,
    ) -> ChatResult:
        if not messages or not isinstance(messages[-1], HumanMessage):
            raise ValueError("The last message must be a user question")
        roles = {SystemMessage: "system", HumanMessage: "user", AIMessage: "assistant"}
        history = []
        for message in messages:
            if type(message) not in roles or not isinstance(message.content, str):
                raise ValueError("Expected text-only system, user or assistant messages")
            history.append({"role": roles[type(message)], "content": message.content})

        prompt = history.pop()["content"]
        usage = {}
        content = self._provider.generate_text(
            prompt=prompt, chat_history=history, truncate_input=False, usage=usage,
            json_schema=json_schema, temperature=temperature, max_output_token=max_tokens, stop=stop,
        )
        if not isinstance(content, str) or not content.strip():
            # A refusal can still have billed tokens. Keep only normalized usage.
            raise ProviderError("Chat generation failed", usage=usage)

        metadata = {
            "provider": self.backend,
            "model_name": self.model_name,
            "structured_output": usage.pop("structured_output", False),
            "token_usage": usage,
        }
        message = AIMessage(content=content, response_metadata=metadata)
        return ChatResult(generations=[ChatGeneration(message=message)])


@dataclass(frozen=True)
class ProviderEmbeddings(Embeddings):
    backend: str
    model_name: str
    dimensions: Optional[int]
    _provider: LLMInterface = field(repr=False)

    def __post_init__(self):
        self._provider.set_embedding_model(self.model_name, self.dimensions)

    def close(self):
        self._provider.close()

    def embed_documents(self, texts: List[str], *, usage: Optional[dict] = None) -> List[List[float]]:
        return self._embed(texts, DocumentTypeEnum.DOCUMENT, usage)

    def embed_query(self, text: str, *, usage: Optional[dict] = None) -> List[float]:
        return self._embed([text], DocumentTypeEnum.QUERY, usage)[0]

    async def aembed_query(self, text: str, *, usage: Optional[dict] = None) -> List[float]:
        return await asyncio.to_thread(self.embed_query,text,usage=usage)

    async def aembed_documents(self, texts: List[str], *, usage: Optional[dict] = None) -> List[List[float]]:
        return await asyncio.to_thread(self.embed_documents,texts,usage=usage)

    def _embed(self, texts: List[str], kind: DocumentTypeEnum, usage: Optional[dict]) -> List[List[float]]:
        if not texts:
            return []
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ProviderError("Expected nonempty embedding inputs")
        vectors = self._provider.embed_batch(texts, kind.value, usage=usage)
        if not vectors or len(vectors) != len(texts):
            raise ProviderError("Embedding response does not match the input batch")

        dimension = self.dimensions
        for vector in vectors:
            if not isinstance(vector, list) or not vector:
                raise ProviderError("Empty embedding")
            if dimension is None:
                dimension = len(vector)
            if len(vector) != dimension:
                raise ProviderError("Embedding dimension mismatch")
            if any(type(value) not in (int, float) or not isfinite(value) for value in vector):
                raise ProviderError("Invalid embedding value")
        return vectors
