from ..LLMInterface import LLMInterface
from ..LLMEnums import OpenAIEnums
from openai import OpenAI, OpenAIError
import logging

class OpenAIProvider(LLMInterface):
    def __init__(self,
                 api_key: str,api_url:str = None,
                 default_input_max_characters:int = 1000,
                 default_generation_max_output_tokens:int = 1000,
                 default_generation_temperature:float = 0.1,
                 reasoning_effort: str = None,
                 ):
        self.api_key = api_key
        self.api_url = api_url

        self.default_input_max_characters = default_input_max_characters
        self.default_generation_max_output_tokens = default_generation_max_output_tokens
        self.default_generation_temperature = default_generation_temperature
        self.reasoning_effort = reasoning_effort


        self.generation_model_id= None
        self.embedding_model_id= None
        self.embedding_size= None

        self.client = OpenAI(
            api_key=self.api_key,
            base_url= self.api_url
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
                      usage: dict = None):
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
        try:
            response = self.client.chat.completions.create(
                model=self.generation_model_id,
                messages=messages,
                max_tokens=max_output_token,
                temperature=temperature,
                extra_body=extra_body,
            )
        except OpenAIError as e:
            self.logger.error(f"Error while generating text with OpenAI: {e}")
            return None

        if usage is not None:
            counts = getattr(response, "usage", None)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = getattr(counts, key, None)
                if isinstance(value, int):
                    usage[key] = value

        if not response or not response.choices or not response.choices[0].message:
            self.logger.error("Empty generation response from OpenAI")
            return None

        content = response.choices[0].message.content
        if not content:
            self.logger.error("OpenAI returned a message with no content")
            return None

        return content

    def construct_prompt(self, prompt: str, role: str):
        return {
            "role": role,
            "content": self.process_text(prompt),
        }

    def embed_text(self, text: str, document_type: str = None):
        # document_type is unused by OpenAI; kept for the interface (Cohere needs it).
        if not self.client:
            self.logger.error("OpenAI client was not set")
            return None

        if not self.embedding_model_id:
            self.logger.error("Embedding model for OpenAI was not set")
            return None

        if not text or not text.strip():
            self.logger.warning("Empty text passed to embed_text")
            return None

        request_args = {
            "model": self.embedding_model_id,
            "input": text,
        }
        # Only text-embedding-3-* accept `dimensions`; skip it when no size is set.
        if self.embedding_size:
            request_args["dimensions"] = self.embedding_size

        try:
            response = self.client.embeddings.create(**request_args)
        except OpenAIError as e:
            self.logger.error(f"Error while embedding text with OpenAI: {e}")
            return None

        if not response or not response.data or not response.data[0].embedding:
            self.logger.error("Empty embedding response from OpenAI")
            return None

        return response.data[0].embedding
