from enum import Enum

class VectorDBEnums(Enum):

    QDRANT = "QDRANT"
    # Add new backends here (e.g. CHROMA, PGVECTOR) and a branch in VectorDBProviderFactory.


class DistanceMethodEnums(Enum):

    COSINE = "cosine"
    DOT = "dot"
    EUCLIDEAN = "euclidean"


class QdrantDistanceEnums(Enum):
    # Member names match DistanceMethodEnums; values are Qdrant's own distance names
    # (qdrant_client.models.Distance), kept as plain strings so this file has no vendor import.

    COSINE = "Cosine"
    DOT = "Dot"
    EUCLIDEAN = "Euclid"
