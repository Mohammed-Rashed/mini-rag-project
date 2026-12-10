from .LLMEnums import LLMEnums
from .providers import OpenAIProvider, CoHereProvider
import logging

class LLMProviderFactory:
    def __init__(self, config):
        self.config = config
        self.logger = logging.getLogger(__name__)

    def create(self, provider: str):
        if provider == LLMEnums.OPENAI.value:
            return OpenAIProvider(
                api_key=self.config.OPENAI_API_KEY,
                # An empty OPENAI_API_URL in .env must fall back to the default endpoint.
                api_url=self.config.OPENAI_API_URL or None,
                default_input_max_characters=self.config.INPUT_DEFAULT_MAX_CHARACTERS,
                default_generation_max_output_tokens=self.config.GENERATION_DEFAULT_MAX_TOKENS,
                default_generation_temperature=self.config.GENERATION_DEFAULT_TEMPERATURE,
            )

        if provider == LLMEnums.COHERE.value:
            if not self.config.COHERE_API_KEY:
                self.logger.error("COHERE_API_KEY is not set")
                return None

            return CoHereProvider(
                api_key=self.config.COHERE_API_KEY,
                default_input_max_characters=self.config.INPUT_DEFAULT_MAX_CHARACTERS,
                default_generation_max_output_tokens=self.config.GENERATION_DEFAULT_MAX_TOKENS,
                default_generation_temperature=self.config.GENERATION_DEFAULT_TEMPERATURE,
            )

        self.logger.error(f"Unknown LLM provider: {provider}")
        return None
