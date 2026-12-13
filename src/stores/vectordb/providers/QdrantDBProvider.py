import logging
import uuid
from typing import List, Optional

from qdrant_client import QdrantClient, models

from ..VectorDBInterface import VectorDBInterface
from ..VectorDBEnums import DistanceMethodEnums, QdrantDistanceEnums
from ..schemes import VectorRecord, RetrievedDocument, CollectionInfo

# The only module allowed to import qdrant_client.

# Fixed namespace so the same record id always maps to the same Qdrant point id.
_ID_NAMESPACE = uuid.UUID("6f1c2b5e-3d4a-4b8e-9c71-2a5d0e8f4b13")


class QdrantDBProvider(VectorDBInterface):
    def __init__(self,
                 db_path: str = None,
                 url: str = None,
                 api_key: str = None,
                 distance_method: str = DistanceMethodEnums.COSINE.value):
        self.db_path = db_path
        self.url = url
        self.api_key = api_key
        self.client = None
        self.logger = logging.getLogger(__name__)

        self.distance_method = self._to_qdrant_distance(distance_method)

    @staticmethod
    def _to_qdrant_distance(distance_method: str):
        # "cosine" -> DistanceMethodEnums.COSINE -> QdrantDistanceEnums.COSINE -> models.Distance.COSINE
        try:
            generic = DistanceMethodEnums((distance_method or "").lower())
            return models.Distance(QdrantDistanceEnums[generic.name].value)
        except (ValueError, KeyError):
            supported = ", ".join(m.value for m in DistanceMethodEnums if m.name in QdrantDistanceEnums.__members__)
            raise ValueError(
                f"Unsupported distance method for Qdrant: '{distance_method}'. Use one of: {supported}"
            )

    # ---------- connection ----------

    def connect(self):
        if self.url:
            self.client = QdrantClient(url=self.url, api_key=self.api_key)
        else:
            # Local (embedded) mode: data lives in a folder, no server needed.
            self.client = QdrantClient(path=self.db_path)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    # ---------- helpers ----------

    @staticmethod
    def _to_point_id(record_id: str) -> str:
        # Qdrant only accepts unsigned ints or UUIDs as point ids.
        return str(uuid.uuid5(_ID_NAMESPACE, str(record_id)))

    # ---------- collections ----------

    def is_collection_existed(self, collection_name: str) -> bool:
        try:
            return self.client.collection_exists(collection_name=collection_name)
        except Exception as e:
            self.logger.error(f"Error checking Qdrant collection '{collection_name}': {e}")
            return False

    def list_all_collections(self) -> List[str]:
        try:
            return [c.name for c in self.client.get_collections().collections]
        except Exception as e:
            self.logger.error(f"Error listing Qdrant collections: {e}")
            return []

    def get_collection_info(self, collection_name: str) -> Optional[CollectionInfo]:
        if not self.is_collection_existed(collection_name):
            return None
        try:
            info = self.client.get_collection(collection_name=collection_name)
        except Exception as e:
            self.logger.error(f"Error reading Qdrant collection '{collection_name}': {e}")
            return None

        vectors = info.config.params.vectors
        distance = vectors.distance
        return CollectionInfo(
            name=collection_name,
            vector_size=vectors.size,
            points_count=info.points_count or 0,
            distance=getattr(distance, "value", str(distance)),
        )

    def create_collection(self, collection_name: str, embedding_size: int,
                          do_reset: bool = False) -> bool:
        if do_reset and self.is_collection_existed(collection_name):
            if not self.delete_collection(collection_name):
                return False

        if self.is_collection_existed(collection_name):
            return True

        try:
            self.client.create_collection(
                collection_name=collection_name,
                vectors_config=models.VectorParams(
                    size=embedding_size,
                    distance=self.distance_method,
                ),
            )
        except Exception as e:
            self.logger.error(f"Error creating Qdrant collection '{collection_name}': {e}")
            return False
        return True

    def delete_collection(self, collection_name: str) -> bool:
        try:
            self.client.delete_collection(collection_name=collection_name)
        except Exception as e:
            self.logger.error(f"Error deleting Qdrant collection '{collection_name}': {e}")
            return False
        return True

    # ---------- records ----------

    def insert_many(self, collection_name: str, records: List[VectorRecord],
                    batch_size: int = 50) -> int:
        inserted = 0
        for i in range(0, len(records), batch_size):
            batch = records[i:i + batch_size]
            points = [
                models.PointStruct(
                    id=self._to_point_id(record.id),
                    vector=record.vector,
                    payload={
                        "record_id": record.id,
                        "text": record.text,
                        "metadata": record.metadata,
                    },
                )
                for record in batch
            ]
            try:
                self.client.upsert(collection_name=collection_name, points=points)
            except Exception as e:
                self.logger.error(f"Error inserting batch into Qdrant '{collection_name}': {e}")
                return inserted
            inserted += len(batch)
        return inserted

    def delete_by_metadata(self, collection_name: str, key: str, value) -> bool:
        try:
            self.client.delete(
                collection_name=collection_name,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key=f"metadata.{key}",
                                match=models.MatchValue(value=value),
                            )
                        ]
                    )
                ),
            )
        except Exception as e:
            self.logger.error(f"Error deleting from Qdrant '{collection_name}' by {key}: {e}")
            return False
        return True

    def search_by_vector(self, collection_name: str, vector: List[float],
                         limit: int = 5) -> Optional[List[RetrievedDocument]]:
        try:
            response = self.client.query_points(
                collection_name=collection_name,
                query=vector,
                limit=limit,
                with_payload=True,
            )
        except Exception as e:
            self.logger.error(f"Error searching Qdrant '{collection_name}': {e}")
            return None

        results = []
        for point in response.points:
            payload = point.payload or {}
            results.append(
                RetrievedDocument(
                    id=str(payload.get("record_id", point.id)),
                    text=payload.get("text", ""),
                    score=point.score,
                    metadata=payload.get("metadata") or {},
                )
            )
        return results
