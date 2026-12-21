from ..LLMInterface import LLMInterface, token_usage
from services.provider_budget import budgeted_call
from ..LLMEnums import CoHereEnums, DocumentTypeEnum
import cohere
import httpx
from cohere.core.api_error import ApiError
import logging

class CoHereProvider(LLMInterface):
    def close(self):
        self.client.__exit__(None, None, None)

    def __init__(self,
                 api_key: str,
                 default_input_max_characters: int = 1000,
                 default_generation_max_output_tokens: int = 1000,
                 default_generation_temperature: float = 0.1,
                 timeout: float = 60,
                 max_retries: int = None,
                 ):
        self.api_key = api_key
        self.max_retries = max_retries

        self.default_input_max_characters = default_input_max_characters
        self.default_generation_max_output_tokens = default_generation_max_output_tokens
        self.default_generation_temperature = default_generation_temperature
        # Turned off after the API rejects response_format, so later calls skip the failed attempt.
        self.structured_output_supported = True

        self.generation_model_id = None
        self.embedding_model_id = None
        self.embedding_size = None

        self.client = cohere.ClientV2(api_key=self.api_key, timeout=timeout)

        self.logger = logging.getLogger(__name__)

    def set_generation_model(self, modal_id: str):
        self.generation_model_id = modal_id

    def set_embedding_model(self, modal_id: str, embedding_size: int):
        self.embedding_model_id = modal_id
        self.embedding_size = embedding_size

    def process_text(self, text: str):
        return text[:self.default_input_max_characters].strip()

    def generate_text(self,
                      prompt: str,
                      chat_history: list = None,
                      max_output_token: int = None,
                      temperature: float = None,
                      *,
                      truncate_input: bool = True,
                      usage: dict = None,
                      json_schema: dict = None, stop=None):
        if not self.client:
            self.logger.error("CoHere client was not set")
            return None

        if not self.generation_model_id:
            self.logger.error("Generation model for CoHere was not set")
            return None

        if not prompt or not prompt.strip():
            self.logger.warning("Empty prompt passed to generate_text")
            return None

        max_output_token = max_output_token or self.default_generation_max_output_tokens
        temperature = temperature if temperature is not None else self.default_generation_temperature

        # Copy so the caller's history list is not modified.
        messages = list(chat_history) if chat_history else []
        user_role = CoHereEnums.USER.value
        user_message = (
            self.construct_prompt(prompt=prompt, role=user_role)
            if truncate_input else {"role": user_role, "content": prompt}
        )
        messages.append(user_message)

        request = {
            "model": self.generation_model_id,
            "messages": messages,
            "max_tokens": max_output_token,
            "temperature": temperature,
        }
        if stop:
            request["stop_sequences"] = stop
        if json_schema and self.structured_output_supported:
            # Cohere v2 has no schema name; the schema itself constrains the JSON object.
            request["response_format"] = {"type": "json_object", "json_schema": json_schema["schema"]}

        try:
            response = self.client.chat(**request)
        except (ApiError, httpx.HTTPError) as e:
            if budgeted_call.get() or "response_format" not in request or getattr(e, "status_code", None) not in (400, 422):
                self.logger.error("Cohere chat request failed")
                return None
            # Retry once without the schema; only a successful retry proves it was the cause.
            del request["response_format"]
            try:
                response = self.client.chat(**request)
            except (ApiError, httpx.HTTPError):
                self.logger.error("Cohere chat retry failed")
                return None
            self.structured_output_supported = False
            self.logger.warning("Cohere rejected structured output. Using plain requests for this model.")

        if usage is not None:
            usage["structured_output"] = "response_format" in request
            counts = getattr(getattr(response, "usage", None), "tokens", None)
            usage.update(token_usage(
                getattr(counts, "input_tokens", None), getattr(counts, "output_tokens", None)
            ))

        if not response or not response.message or not response.message.content:
            self.logger.error("Empty generation response from CoHere")
            return None

        # Reasoning models may put a "thinking" item first; take the first text item.
        text = next(
            (item.text for item in response.message.content
             if getattr(item, "type", None) == "text" and getattr(item, "text", None)),
            None,
        )
        if not text:
            self.logger.error("CoHere returned a message with no text")
            return None

        return text

    def construct_prompt(self, prompt: str, role: str):
        return {
            "role": role,
            "content": self.process_text(prompt),
        }

    def generate_tool_message(self, messages, tools, tool_choice, *, max_output_token, temperature, usage):
        """One Cohere v2 tool request, normalized to the shared native-message contract.

        cohere 5.13.2 accepts tool_choice through additional_body_parameters. Never
        retry without tools or relax NONE after a provider rejection.
        """
        wire = []
        for message in messages:
            item = dict(message)
            if item["role"] == "tool":
                item["content"] = [{"type": "document", "document": {"data": item["content"]}}]
            elif item["role"] == "assistant" and item.get("tool_calls") and not item["content"]:
                item["content"] = None
            wire.append(item)
        options = {"max_retries": 0}
        if tool_choice == "none":
            options["additional_body_parameters"] = {"tool_choice": "NONE"}
        try:
            response = self.client.chat(model=self.generation_model_id, messages=wire, tools=tools,
                max_tokens=max_output_token, temperature=temperature, request_options=options)
        except (ApiError, httpx.HTTPError):
            self.logger.error("Cohere tool request failed")
            return None
        counts = getattr(getattr(response, "usage", None), "tokens", None)
        usage.update(token_usage(getattr(counts, "input_tokens", None), getattr(counts, "output_tokens", None)))
        reason = getattr(response, "finish_reason", "")
        reason = reason.lower() if isinstance(reason, str) else ""
        message = getattr(response, "message", None)
        if message is None or reason not in {"complete", "tool_call"}:
            return None
        content = "".join(item.text for item in (getattr(message, "content", None) or [])
                          if getattr(item, "type", None) == "text" and isinstance(getattr(item, "text", None), str))
        try:
            calls = [{"id": call.id, "name": call.function.name, "arguments": call.function.arguments}
                     for call in (getattr(message, "tool_calls", None) or [])]
        except AttributeError:
            return None
        return {"content": content, "tool_calls": calls,
                "finish_reason": "tool_calls" if reason == "tool_call" else "stop"}

    def embed_batch(self, texts, document_type, *, usage=None):
        if not self.embedding_model_id or not texts:
            return None

        query = document_type == DocumentTypeEnum.QUERY.value
        request = {
            "model": self.embedding_model_id,
            "texts": texts,
            "input_type": CoHereEnums.QUERY.value if query else CoHereEnums.DOCUMENT.value,
            "embedding_types": ["float"],
        }
        if self.embedding_size and self.embedding_model_id.startswith("embed-v4"):
            # The pinned v2 client accepts additional fields through request_options.
            request["request_options"] = {
                "additional_body_parameters": {"output_dimension": self.embedding_size}
            }
        if self.max_retries is not None:
            request.setdefault("request_options", {})["max_retries"] = self.max_retries
        try:
            response = self.client.embed(**request)
        except (ApiError, httpx.HTTPError):
            self.logger.error("Cohere embedding request failed")
            return None

        if not response or not response.embeddings or not response.embeddings.float_:
            return None
        if usage is not None:
            units = getattr(getattr(response, "meta", None), "billed_units", None)
            tokens = getattr(units, "input_tokens", None)
            usage.update(token_usage(tokens, total=tokens))
        return response.embeddings.float_
