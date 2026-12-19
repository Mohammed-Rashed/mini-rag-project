import logging
from typing import Optional, Union

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel

from .LLMEnums import LLMEnums
from .langchain_adapters import ProviderChatModel, ProviderEmbeddings
from .providers import OpenAIProvider, CoHereProvider


class LLMProviderFactory:
    def __init__(self, config, *, max_retries: Optional[int] = None):
        self.config = config
        self.max_retries = max_retries
        self.logger = logging.getLogger(__name__)

    def create(self, provider: str, *, for_generation: bool = False) -> Optional[Union[BaseChatModel, Embeddings]]:
        client = self._create_client(provider, for_generation=for_generation)
        if client is None:
            return None
        if for_generation:
            return ProviderChatModel(client, provider, self.config.GENERATION_MODEL_ID)
        return ProviderEmbeddings(
            backend=provider, model_name=self.config.EMBEDDING_MODEL_ID,
            dimensions=self.config.EMBEDDING_MODEL_SIZE, _provider=client,
        )

    def _create_client(self, provider: str, *, for_generation: bool):
        if provider == LLMEnums.GROK.value:
            if not for_generation:
                self.logger.error("GROK is only supported for generation")
                return None
            api_key = self.config.XAI_API_KEY
            if not api_key or not api_key.get_secret_value().strip():
                self.logger.error("XAI_API_KEY is not set")
                return None
            return self._create_openai_compatible(
                api_key=api_key.get_secret_value(), api_url="https://api.x.ai/v1"
            )

        if provider == LLMEnums.OPENAI.value:
            return self._create_openai_compatible(
                api_key=self.config.OPENAI_API_KEY,
                api_url=self.config.OPENAI_API_URL or None,
                reasoning_effort=(
                    self.config.OPENAI_GENERATION_REASONING_EFFORT if for_generation else None
                ),
            )

        if provider == LLMEnums.COHERE.value:
            if not self.config.COHERE_API_KEY:
                self.logger.error("COHERE_API_KEY is not set")
                return None

            return CoHereProvider(
                api_key=self.config.COHERE_API_KEY,
                max_retries=self.max_retries,
                timeout=self.config.LLM_TIMEOUT_SECONDS,
                default_input_max_characters=self.config.INPUT_DEFAULT_MAX_CHARACTERS,
                default_generation_max_output_tokens=self.config.GENERATION_DEFAULT_MAX_TOKENS,
                default_generation_temperature=self.config.GENERATION_DEFAULT_TEMPERATURE,
            )

        self.logger.error(f"Unknown LLM provider: {provider}")
        return None

    def _create_openai_compatible(self, api_key, api_url, reasoning_effort=None):
        return OpenAIProvider(
            api_key=api_key,
            api_url=api_url,
            max_retries=self.max_retries,
            timeout=self.config.LLM_TIMEOUT_SECONDS,
            default_input_max_characters=self.config.INPUT_DEFAULT_MAX_CHARACTERS,
            default_generation_max_output_tokens=self.config.GENERATION_DEFAULT_MAX_TOKENS,
            default_generation_temperature=self.config.GENERATION_DEFAULT_TEMPERATURE,
            reasoning_effort=reasoning_effort,
        )
