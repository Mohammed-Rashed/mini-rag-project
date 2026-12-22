from stores.llm.templates import TemplateParser


class AssistantTemplates(TemplateParser):
    """Fixed, versioned style instructions; customer fallback is never a system prompt."""
    TONES = {"professional":"Use a professional tone.", "friendly":"Use a friendly tone.",
             "concise":"Use a concise tone."}
    REVISION = "v2"  # v2: personal-request and third-party privacy rules

    def __init__(self, config):
        super().__init__(config.language, config.language)
        self.config = config

    def get(self, group, key, vars=None):
        if group == "rag" and key == "SERVICE_PROMPT_VERSION":
            return f"assistant-rag-{self.language}-{self.REVISION}"
        if group == "rag" and key == "not_found":
            return self.config.fallback
        value = super().get(group, key, vars)
        if group == "rag" and key == "service_system_prompt":
            value += "\n" + self.TONES[self.config.tone]
            value += "\nRespond in " + ("Arabic." if self.language == "ar" else "English.")
        return value
