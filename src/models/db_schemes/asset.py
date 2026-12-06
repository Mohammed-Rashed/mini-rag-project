from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field
from bson.objectid import ObjectId


class Asset(BaseModel):
    id: Optional[ObjectId] = Field(default=None, alias="_id")
    asset_project_id: ObjectId
    asset_type: str = Field(..., min_length=1)
    asset_name: str = Field(..., min_length=1)
    asset_original_name: Optional[str] = None
    asset_size: Optional[int] = Field(default=None, ge=0)
    asset_pushed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    class Config:
        arbitrary_types_allowed = True

    @classmethod
    def get_indexes(cls):
        return [
            {
                "keys": [("asset_project_id", 1)],
                "name": "asset_project_id_index",
                "unique": False,
            },
            {
                "keys": [("asset_project_id", 1), ("asset_name", 1)],
                "name": "asset_project_id_name_index",
                "unique": True,
            },
        ]
