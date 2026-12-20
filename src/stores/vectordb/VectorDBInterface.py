from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

from .schemes import VectorRecord, RetrievedDocument, CollectionInfo, VectorScope


class ScopedVectorDBInterface(ABC):
    """Async vector operations bound to one verified scope, without global collections."""

    scope: VectorScope
    provider: str
    model: str
    dimensions: int

    async def load_active(self, records: List[Tuple[str, float]]) -> Optional[List[RetrievedDocument]]:
        """Rehydrate every ID in current scope/order; None means a cache miss/unsupported."""
        return None

    @abstractmethod
    async def is_active(self) -> bool:
        """Check the configured KB and generation before an embedding call."""

    @abstractmethod
    async def insert_many(self, records: List[VectorRecord]) -> int:
        """Return how many new chunk embeddings were stored."""

    @abstractmethod
    async def search_by_vector(self, vector: List[float], limit: int = 5) -> List[RetrievedDocument]:
        """Search only visible document versions in the bound scope."""


class VectorDBInterface(ABC):

    @abstractmethod
    def connect(self):
        pass

    @abstractmethod
    def disconnect(self):
        pass

    @abstractmethod
    def is_collection_existed(self, collection_name: str) -> bool:
        pass

    @abstractmethod
    def list_all_collections(self) -> List[str]:
        pass

    @abstractmethod
    def get_collection_info(self, collection_name: str) -> Optional[CollectionInfo]:
        pass

    @abstractmethod
    def create_collection(self, collection_name: str, embedding_size: int,
                          do_reset: bool = False) -> bool:
        pass

    @abstractmethod
    def delete_collection(self, collection_name: str) -> bool:
        pass

    @abstractmethod
    def insert_many(self, collection_name: str, records: List[VectorRecord],
                    batch_size: int = 50) -> int:
        """Insert or update records; returns how many were written."""
        pass

    @abstractmethod
    def delete_by_metadata(self, collection_name: str, key: str, value) -> bool:
        pass

    @abstractmethod
    def search_by_vector(self, collection_name: str, vector: List[float],
                         limit: int = 5) -> Optional[List[RetrievedDocument]]:
        pass
