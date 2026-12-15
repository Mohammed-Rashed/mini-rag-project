from abc import ABC, abstractmethod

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
                      *, truncate_input: bool = True, usage: dict = None):
        """Optionally populate a caller-owned dictionary with generation token counts."""
        pass

    @abstractmethod
    def embed_text(self, text: str, document_type:str = None):
        pass



    @abstractmethod
    def construct_prompt(self, prompt: str, role:str):
        pass
