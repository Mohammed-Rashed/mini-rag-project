from dataclasses import dataclass
from typing import Dict, List
from uuid import UUID

from pydantic import BaseModel, Field

# Backend-neutral types: providers convert to and from these, so nothing above
# stores/vectordb/providers/ ever sees a vendor type.


@dataclass(frozen=True)
class VectorScope:
    """Server-authorized IDs for one knowledge base and embedding generation."""

    org_id: UUID
    kb_id: UUID
    embedding_config_id: UUID

    def __post_init__(self):
        if not all(isinstance(key, UUID) for key in (self.org_id, self.kb_id, self.embedding_config_id)):
            raise ValueError("Vector scope requires organization, KB and configuration UUIDs")


class VectorRecord(BaseModel):
    id: str
    vector: List[float]
    text: str
    metadata: Dict = Field(default_factory=dict)


class RetrievedDocument(BaseModel):
    id: str
    text: str
    score: float
    metadata: Dict = Field(default_factory=dict)


class CollectionInfo(BaseModel):
    name: str
    vector_size: int
    points_count: int
    distance: str
