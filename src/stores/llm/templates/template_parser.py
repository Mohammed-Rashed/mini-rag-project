from string import Template
from unicodedata import name

from .locales.ar import rag as ar
from .locales.en import rag as en


LOCALES = {"en": {"rag": en}, "ar": {"rag": ar}}


def detect_language(question, primary_language="en", default_language="en"):
    """Count letters only so numbers, punctuation and accents do not bias the result."""
    arabic = latin = other = 0
    for char in question:
        if not char.isalpha():
            continue
        label = name(char, "")
        if label.startswith("ARABIC"):
            arabic += 1
        elif label.startswith("LATIN"):
            latin += 1
        else:
            other += 1
    if other > max(arabic, latin):
        return default_language
    if arabic == latin:
        return primary_language
    return "ar" if arabic > latin else "en"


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
