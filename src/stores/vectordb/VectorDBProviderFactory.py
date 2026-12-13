import logging

from .VectorDBEnums import VectorDBEnums


class VectorDBProviderFactory:
    def __init__(self, config):
        self.config = config
        self.logger = logging.getLogger(__name__)

    def create(self, provider: str):
        if provider == VectorDBEnums.QDRANT.value:
            # Imported here so other backends don't need qdrant-client installed.
            from .providers import QdrantDBProvider

            db_path = None
            if not self.config.VECTOR_DB_URL:
                # Imported here to avoid a circular import (controller -> stores.vectordb).
                from controller.BaseController import BaseController
                db_path = BaseController().get_database_path(db_name=self.config.VECTOR_DB_PATH)

            return QdrantDBProvider(
                db_path=db_path,
                url=self.config.VECTOR_DB_URL or None,
                api_key=self.config.VECTOR_DB_API_KEY or None,
                distance_method=self.config.VECTOR_DB_DISTANCE_METHOD,
            )

        self.logger.error(f"Unknown vector DB provider: {provider}")
        return None
