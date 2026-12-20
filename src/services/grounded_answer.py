"""Shared LangChain prompt/model/parser pipeline for legacy and scoped RAG."""
import re
from html import escape
from typing import List, Optional

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.runnables import RunnableLambda
from langsmith.run_helpers import tracing_context
from pydantic import BaseModel, ConfigDict, StrictInt, ValidationError

from stores.llm.langchain_adapters import ProviderError


class GeneratedAnswer(BaseModel):
    answer: Optional[str]
    source_numbers: List[StrictInt]


class StrictGeneratedAnswer(GeneratedAnswer):
    model_config = ConfigDict(extra="forbid")


ANSWER_JSON_SCHEMA = {
    "name": "grounded_answer",
    "schema": {
        "type": "object",
        "properties": {
            "answer": {"type": ["string", "null"]},
            "source_numbers": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["answer", "source_numbers"],
        "additionalProperties": False,
    },
}


def parse_answer(generated, excerpts, *, strict=False):
    if not isinstance(generated, str) or (strict and len(generated) > 65536):
        return None
    output = generated.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", output, re.DOTALL | re.IGNORECASE)
    try:
        schema = StrictGeneratedAnswer if strict else GeneratedAnswer
        result = schema.model_validate_json(fenced.group(1) if fenced else output)
    except ValidationError:
        return None
    if result.answer is None and not result.source_numbers:
        return None, []
    if not result.answer or not result.answer.strip() or not result.source_numbers:
        return None
    if any(number < 1 or number > len(excerpts) for number in result.source_numbers):
        return None
    return result.answer.strip(), [excerpts[number - 1] for number in dict.fromkeys(result.source_numbers)]


def render_excerpt(document, number, templates):
    return templates.get("rag", "document_prompt", {
        "doc_num": number,
        "file_name": escape(document.metadata.get("file_name") or ""),
        "page": document.metadata.get("display_page") or "",
        "doc_text": escape(document.text, quote=False),
    })


class GroundedGenerator:
    def __init__(self, model, settings, *, scoped=False):
        self.model, self.settings, self.scoped = model, settings, scoped

    def prepare(self, question, documents, templates, history=()):
        excerpts, parts, seen = [], [], set()
        remaining = self.settings.RAG_CONTEXT_MAX_CHARS if self.scoped else None
        for document in documents:
            if self.scoped and document.id in seen:
                continue
            seen.add(document.id)
            cap = min(len(document.text), self.settings.RAG_EXCERPT_MAX_CHARS)
            if not document.text[:cap].strip():
                continue
            if remaining is not None:
                # Bound rendered (escaped) context, including metadata and separators.
                low, high = 0, cap
                while low < high:
                    middle = (low + high + 1) // 2
                    candidate = document.model_copy(update={"text": document.text[:middle]})
                    cost = len(render_excerpt(candidate, len(excerpts) + 1, templates)) + (2 if parts else 0)
                    if cost <= remaining:
                        low = middle
                    else:
                        high = middle - 1
                cap = low
            if cap <= 0 or not document.text[:cap].strip():
                continue
            excerpt = document.model_copy(update={"text": document.text[:cap]})
            rendered = render_excerpt(excerpt, len(excerpts) + 1, templates)
            if remaining is not None:
                remaining -= len(rendered) + (2 if parts else 0)
            excerpts.append(excerpt)
            parts.append(rendered)
        bounded_history = []
        if history:
            if not self.scoped:
                raise ValueError("Legacy generation does not accept conversation history")
            if any(type(message) not in (HumanMessage, AIMessage) or not isinstance(message.content, str)
                   for message in history):
                raise ValueError("History must contain trusted text-only user/assistant messages")
            budget = self.settings.RAG_HISTORY_MAX_CHARS
            count = self.settings.RAG_HISTORY_MAX_MESSAGES
            for message in reversed(list(history)[-count:] if count else []):
                if budget <= 0:
                    break
                content = message.content[-budget:]
                bounded_history.append(type(message)(content=content))
                budget -= len(content)
            bounded_history.reverse()
        return excerpts, {
            "context": "\n\n".join(parts), "history": bounded_history,
            "footer": templates.get("rag", "footer_prompt", {"question": question}),
        }

    def chain(self, templates, excerpts, usage):
        key = "service_system_prompt" if self.scoped else "system_prompt"
        prompt = ChatPromptTemplate.from_messages([
            SystemMessage(content=templates.get("rag", key)),
            MessagesPlaceholder("history"), ("human", "{context}\n\n{footer}"),
        ])
        schema = ANSWER_JSON_SCHEMA if self.settings.GENERATION_STRUCTURED_OUTPUT else None

        def invoke(value):
            return self.model.invoke(value.to_messages(), json_schema=schema)

        async def ainvoke(value):
            return await self.model.ainvoke(value.to_messages(), json_schema=schema)

        def parse(reply):
            metadata = reply.response_metadata
            usage.update(metadata.get("token_usage", {}))
            if "structured_output" in metadata:
                usage["structured_output"] = metadata["structured_output"]
            if not isinstance(reply.content, str) or not reply.content:
                return None
            result = parse_answer(reply.content, excerpts, strict=self.scoped)
            if result is None:
                usage["parse_failed"] = True
            return result

        return prompt | RunnableLambda(invoke, afunc=ainvoke) | RunnableLambda(parse)

    def generate(self, question, documents, *, templates, usage=None):
        usage = usage if usage is not None else {}
        excerpts, values = self.prepare(question, documents, templates)
        if not excerpts:
            return None, []
        try:
            with tracing_context(enabled=False):
                return self.chain(templates, excerpts, usage).invoke(values)
        except ProviderError as error:
            usage.update(error.usage)
            return None

    async def agenerate(self, question, documents, *, templates, usage=None, history=()):
        usage = usage if usage is not None else {}
        excerpts, values = self.prepare(question, documents, templates, history)
        if self.scoped:
            usage["context_excerpts"] = len(excerpts)
        if not excerpts:
            return None, []
        try:
            with tracing_context(enabled=False):
                return await self.chain(templates, excerpts, usage).ainvoke(values)
        except ProviderError as error:
            usage.update(error.usage)
            return None
