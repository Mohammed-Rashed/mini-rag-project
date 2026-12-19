import logging
from typing import Optional

from .VectorDBEnums import DistanceMethodEnums, VectorDBEnums
from .schemes import VectorScope


class VectorDBProviderFactory:
    def __init__(self, config):
        self.config = config
        self.logger = logging.getLogger(__name__)

    def create(self, provider: str, *, sessions=None, scope: Optional[VectorScope] = None,
               preprocessing_version: Optional[str] = None):
        if provider == VectorDBEnums.PGVECTOR.value:
            # A global collection client would let callers bypass KB scoping.
            if sessions is None or not isinstance(scope, VectorScope) or not preprocessing_version:
                raise ValueError("PGVECTOR requires PostgreSQL sessions, a VectorScope and preprocessing version")
            from .providers.PgVectorProvider import PgVectorProvider

            if self.config.VECTOR_DB_DISTANCE_METHOD.lower() != DistanceMethodEnums.COSINE.value:
                raise ValueError("PGVECTOR requires cosine distance")
            if self.config.EMBEDDING_MODEL_SIZE not in (None, PgVectorProvider.dimensions):
                raise ValueError(f"PGVECTOR requires {PgVectorProvider.dimensions}-dimensional embeddings")
            return PgVectorProvider(
                sessions, scope, provider=self.config.EMBEDDING_BACKEND,
                model=self.config.EMBEDDING_MODEL_ID, preprocessing_version=preprocessing_version,
            )

        if scope is not None:
            raise ValueError("Only PGVECTOR supports scoped vector operations")

        if provider == VectorDBEnums.QDRANT.value:
            # Imported here so other backends don't need qdrant-client installed.
            from .providers import QdrantDBProvider

            db_path = None
            if not self.config.VECTOR_DB_URL:
                # Imported here to avoid a circular import (controller -> stores.vectordb).
                from controller.BaseController import BaseController
                db_path = BaseController().get_database_path(
                    db_name=self.config.VECTOR_DB_PATH, create=not getattr(self.config, "MIGRATION_READ_ONLY", False),
                )

            return QdrantDBProvider(
                db_path=db_path,
                url=self.config.VECTOR_DB_URL or None,
                api_key=self.config.VECTOR_DB_API_KEY or None,
                distance_method=self.config.VECTOR_DB_DISTANCE_METHOD,
            )

        self.logger.error(f"Unknown vector DB provider: {provider}")
        return None
