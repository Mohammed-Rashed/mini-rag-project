from abc import ABC, abstractmethod
from typing import List, Optional


def token_usage(prompt=None, completion=None, total=None) -> dict:
    """Report only provider-supplied counts or totals derived from known counts."""
    counts = {}
    for name, value in (("prompt_tokens", prompt), ("completion_tokens", completion), ("total_tokens", total)):
        if isinstance(value, (int, float)) and value >= 0 and value < float("inf"):
            counts[name] = int(value)
    if "prompt_tokens" in counts and "completion_tokens" in counts:
        counts.setdefault("total_tokens", counts["prompt_tokens"] + counts["completion_tokens"])
    return counts

class LLMInterface(ABC):


    @abstractmethod
    def set_generation_model(self, modal_id:str):
        pass

    @abstractmethod
    def set_embedding_model(self, modal_id: str, embedding_size:int):
        pass

    @abstractmethod
    def generate_text(self, prompt: str, chat_history: list = None,
                      max_output_token: int = None, temperature: float = None,
                      *, truncate_input: bool = True, usage: dict = None,
                      json_schema: dict = None, stop: List[str] = None):
        """Optionally populate a caller-owned dictionary with generation token counts.

        json_schema, as {"name": str, "schema": <JSON Schema object>}, asks the
        backend to constrain its output to that schema. Providers whose backend
        rejects it retry once without it; usage["structured_output"] records
        whether the returned text was generated under the schema."""
        pass

    @abstractmethod
    def embed_batch(self, texts: List[str], document_type: str, *,
                    usage: Optional[dict] = None) -> Optional[List[List[float]]]:
        """One provider request, returning vectors in input order."""

    def embed_text(self, text: str, document_type: str = None):
        """Compatibility for existing single-input provider callers."""
        if not text or not text.strip():
            return None
        vectors = self.embed_batch([text], document_type)
        return vectors[0] if vectors else None

    @abstractmethod
    def construct_prompt(self, prompt: str, role:str):
        pass

    def close(self):
        """Release owned network resources; stateless/custom providers may do nothing."""
