from typing import Dict, List

from pydantic import BaseModel, Field

# Backend-neutral types: providers convert to and from these, so nothing above
# stores/vectordb/providers/ ever sees a vendor type.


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
