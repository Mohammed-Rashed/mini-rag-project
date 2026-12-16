from ..LLMInterface import LLMInterface
from ..LLMEnums import CoHereEnums, DocumentTypeEnum
import cohere
from cohere.core.api_error import ApiError
import logging

class CoHereProvider(LLMInterface):
    def __init__(self,
                 api_key: str,
                 default_input_max_characters: int = 1000,
                 default_generation_max_output_tokens: int = 1000,
                 default_generation_temperature: float = 0.1
                 ):
        self.api_key = api_key

        self.default_input_max_characters = default_input_max_characters
        self.default_generation_max_output_tokens = default_generation_max_output_tokens
        self.default_generation_temperature = default_generation_temperature
        # Turned off after the API rejects response_format, so later calls skip the failed attempt.
        self.structured_output_supported = True

        self.generation_model_id = None
        self.embedding_model_id = None
        self.embedding_size = None

        self.client = cohere.ClientV2(api_key=self.api_key)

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
                      json_schema: dict = None):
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
        if json_schema and self.structured_output_supported:
            # Cohere v2 has no schema name; the schema itself constrains the JSON object.
            request["response_format"] = {"type": "json_object", "json_schema": json_schema["schema"]}

        try:
            response = self.client.chat(**request)
        except ApiError as e:
            if "response_format" not in request or getattr(e, "status_code", None) not in (400, 422):
                self.logger.error(f"Error while generating text with CoHere: {e}")
                return None
            # Retry once without the schema; only a successful retry proves it was the cause.
            del request["response_format"]
            try:
                response = self.client.chat(**request)
            except ApiError as retry_error:
                self.logger.error(f"Error while generating text with CoHere: {retry_error}")
                return None
            self.structured_output_supported = False
            self.logger.warning(
                f"Model {self.generation_model_id} rejected structured output ({e}); "
                "sending plain requests from now on"
            )

        if usage is not None:
            usage["structured_output"] = "response_format" in request
            counts = getattr(getattr(response, "usage", None), "tokens", None)
            for key, field in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
                value = getattr(counts, field, None)
                if isinstance(value, (int, float)):
                    usage[key] = int(value)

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

    def embed_text(self, text: str, document_type: str = None):
        if not self.client:
            self.logger.error("CoHere client was not set")
            return None

        if not self.embedding_model_id:
            self.logger.error("Embedding model for CoHere was not set")
            return None

        if not text or not text.strip():
            self.logger.warning("Empty text passed to embed_text")
            return None

        # Cohere embeds stored chunks and search queries differently; default to document.
        input_type = CoHereEnums.DOCUMENT.value
        if document_type == DocumentTypeEnum.QUERY.value:
            input_type = CoHereEnums.QUERY.value

        request_args = {
            "model": self.embedding_model_id,
            "texts": [text],
            "input_type": input_type,
            "embedding_types": ["float"],
        }
        # Only embed-v4.0 accepts output_dimension; leave size unset for v3 models.
        if self.embedding_size:
            request_args["output_dimension"] = self.embedding_size

        try:
            response = self.client.embed(**request_args)
        except ApiError as e:
            self.logger.error(f"Error while embedding text with CoHere: {e}")
            return None

        if not response or not response.embeddings or not response.embeddings.float_:
            self.logger.error("Empty embedding response from CoHere")
            return None

        return response.embeddings.float_[0]
