from string import Template

from .locales.ar import rag as ar
from .locales.en import rag as en


LOCALES = {"en": {"rag": en}, "ar": {"rag": ar}}


class TemplateParser:
    def __init__(self, language="en", default_language="en"):
        self.language = language
        self.default_language = default_language

    def get(self, group, key, vars=None):
        for language in (self.language, self.default_language):
            module = LOCALES.get(language, {}).get(group)
            if module and not key.startswith("_") and hasattr(module, key):
                return Template(getattr(module, key)).substitute(vars or {})
        raise KeyError(f"Unknown template: {group}.{key}")
