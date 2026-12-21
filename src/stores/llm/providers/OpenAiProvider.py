from ..LLMInterface import LLMInterface, token_usage
from services.provider_budget import budgeted_call
from ..LLMEnums import OpenAIEnums
from openai import BadRequestError, OpenAI, OpenAIError
import logging

class OpenAIProvider(LLMInterface):
    def __init__(self,
                 api_key: str,api_url:str = None,
                 default_input_max_characters:int = 1000,
                 default_generation_max_output_tokens:int = 1000,
                 default_generation_temperature:float = 0.1,
                 reasoning_effort: str = None,
                 timeout: float = 60,
                 max_retries: int = None,
                 ):
        self.api_key = api_key
        self.api_url = api_url

        self.default_input_max_characters = default_input_max_characters
        self.default_generation_max_output_tokens = default_generation_max_output_tokens
        self.default_generation_temperature = default_generation_temperature
        self.reasoning_effort = reasoning_effort
        # Turned off after a backend rejects response_format, so later calls skip the failed attempt.
        self.structured_output_supported = True


        self.generation_model_id= None
        self.embedding_model_id= None
        self.embedding_size= None

        self.client = OpenAI(
            api_key=self.api_key,
            base_url=self.api_url,
            timeout=timeout,
            **({"max_retries": max_retries} if max_retries is not None else {}),
        )

        self.logger = logging.getLogger(__name__)



    def set_generation_model(self, modal_id: str):
        self.generation_model_id = modal_id

    def set_embedding_model(self, modal_id: str,embedding_size: int):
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
            self.logger.error("OpenAI client was not set")
            return None

        if not self.generation_model_id:
            self.logger.error("Generation model for OpenAI was not set")
            return None

        if not prompt or not prompt.strip():
            self.logger.warning("Empty prompt passed to generate_text")
            return None

        max_output_token = max_output_token or self.default_generation_max_output_tokens
        temperature = temperature if temperature is not None else self.default_generation_temperature

        # Copy so the caller's history list is not modified.
        messages = list(chat_history) if chat_history else []
        user_role = OpenAIEnums.USER.value
        user_message = (
            self.construct_prompt(prompt=prompt, role=user_role)
            if truncate_input else {"role": user_role, "content": prompt}
        )
        messages.append(user_message)

        extra_body = {"reasoning_effort": self.reasoning_effort} if self.reasoning_effort else None
        request = {
            "model": self.generation_model_id,
            "messages": messages,
            "max_tokens": max_output_token,
            "temperature": temperature,
            "extra_body": extra_body,
        }
        if stop:
            request["stop"] = stop
        if json_schema and self.structured_output_supported:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": json_schema["name"],
                    "schema": json_schema["schema"],
                    "strict": True,
                },
            }

        try:
            response = self.client.chat.completions.create(**request)
        except BadRequestError:
            if "response_format" not in request or budgeted_call.get():
                self.logger.error("OpenAI rejected the chat request")
                return None
            # Some OpenAI-compatible servers and older models reject json_schema.
            # Retry once without it; only a successful retry proves it was the cause.
            del request["response_format"]
            try:
                response = self.client.chat.completions.create(**request)
            except OpenAIError:
                self.logger.error("OpenAI chat retry failed")
                return None
            self.structured_output_supported = False
            self.logger.warning("OpenAI rejected structured output. Using plain requests for this model.")
        except OpenAIError:
            self.logger.error("OpenAI chat request failed")
            return None

        if usage is not None:
            usage["structured_output"] = "response_format" in request
            counts = getattr(response, "usage", None)
            usage.update(token_usage(
                getattr(counts, "prompt_tokens", None), getattr(counts, "completion_tokens", None),
                getattr(counts, "total_tokens", None),
            ))

        if not response or not response.choices or not response.choices[0].message:
            self.logger.error("Empty generation response from OpenAI")
            return None

        message = response.choices[0].message
        refusal = getattr(message, "refusal", None)
        if refusal:
            self.logger.error("OpenAI refused the request")
            return None

        content = message.content
        if not content:
            self.logger.error("OpenAI returned a message with no content")
            return None

        return content

    def construct_prompt(self, prompt: str, role: str):
        return {
            "role": role,
            "content": self.process_text(prompt),
        }

    def generate_tool_message(self,messages,tools,tool_choice,*,max_output_token,temperature,usage):
        """One native Chat Completions request. Never strip tools or retry rejection."""
        try:
            response=self.client.chat.completions.create(model=self.generation_model_id,messages=messages,
                tools=tools,tool_choice=tool_choice,parallel_tool_calls=False,max_tokens=max_output_token,
                temperature=temperature,extra_body={"reasoning_effort":self.reasoning_effort} if self.reasoning_effort else None)
        except OpenAIError:
            return None
        counts=getattr(response,"usage",None)
        usage.update(token_usage(getattr(counts,"prompt_tokens",None),getattr(counts,"completion_tokens",None),getattr(counts,"total_tokens",None)))
        if not response.choices:
            return None
        choice=response.choices[0]
        message=choice.message
        if message is None or getattr(message,"refusal",None) or choice.finish_reason not in ("stop","tool_calls"):
            return None
        return {"content":message.content or "", "tool_calls":[{"id":call.id,"name":call.function.name,
            "arguments":call.function.arguments} for call in (getattr(message,"tool_calls",None) or [])],"finish_reason":choice.finish_reason}

    def close(self):
        self.client.close()

    def embed_batch(self, texts, document_type, *, usage=None):
        if not self.embedding_model_id or not texts:
            return None

        # Send strings unchanged, including to local OpenAI-compatible endpoints.
        request = {"model": self.embedding_model_id, "input": texts}
        if self.embedding_size:
            request["dimensions"] = self.embedding_size
        try:
            response = self.client.embeddings.create(**request)
        except OpenAIError:
            self.logger.error("OpenAI embedding request failed")
            return None

        if not response or not response.data or len(response.data) != len(texts):
            return None
        if usage is not None:
            counts = getattr(response, "usage", None)
            usage.update(token_usage(
                getattr(counts, "prompt_tokens", None), total=getattr(counts, "total_tokens", None)
            ))

        # OpenAI indexes each item. Some compatible servers omit all indexes.
        indices = [getattr(item, "index", None) for item in response.data]
        if all(index is None for index in indices):
            return [item.embedding for item in response.data]
        if any(type(index) is not int for index in indices) or sorted(indices) != list(range(len(texts))):
            return None
        return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]
