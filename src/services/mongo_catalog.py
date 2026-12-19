from typing import Iterable, List, Optional, Tuple

from bson import ObjectId

from models import AssetTypeEnum
from models.AssetModel import AssetModel
from models.ChunkModel import ChunkModel
from models.ProjectModel import ProjectModel
from models.db_schemes import Asset, DataChunk, Project
from .catalog import ChunkBatch, FileRef, ProjectRef, StoredChunk


def _project(project: Project) -> ProjectRef:
    return ProjectRef(str(project.id), project.project_id, project.project_id)


def _file(asset: Asset) -> FileRef:
    return FileRef(str(asset.id), asset.asset_name, asset.asset_original_name)


class MongoCatalog:
    """Keep the existing MongoDB models, file paths and Qdrant collection names."""

    def __init__(self, db_client):
        self.db_client = db_client
        self.chunks = ChunkModel(db_client)

    def directory(self, project_id: str) -> str:
        return project_id

    async def get_project(self, project_id: str) -> Optional[ProjectRef]:
        # Missing lookups must not initialize collections or indexes.
        projects = await ProjectModel.create_instance(self.db_client, initialize=False)
        project = await projects.get_project_by_id(project_id)
        return _project(project) if project else None

    async def register_upload(self, project_id: str, *, file_id: str, original_name: str,
                              mime: str, size: int, checksum: str) -> Tuple[ProjectRef, FileRef]:
        projects = await ProjectModel.create_instance(self.db_client)
        project = await projects.get_or_create_project(project_id)
        assets = await AssetModel.create_instance(self.db_client)
        asset = await assets.create_asset(Asset(
            asset_project_id=project.id,
            asset_type=AssetTypeEnum.FILE.value,
            asset_name=file_id,
            asset_original_name=original_name,
            asset_size=size,
        ))
        return _project(project), _file(asset)

    async def files(self, project: ProjectRef, file_id: Optional[str] = None) -> List[FileRef]:
        # A citation lookup must not create indexes, including during rollback.
        assets = AssetModel(self.db_client)
        project_id = ObjectId(project.id)
        if file_id:
            asset = await assets.get_asset_record(project_id, file_id)
            return [_file(asset)] if asset else []
        rows = await assets.get_all_project_assets(project_id, AssetTypeEnum.FILE.value)
        return [_file(asset) for asset in rows]

    async def save_chunks(self, project: ProjectRef, batches: Iterable[ChunkBatch], *, reset: bool) -> int:
        project_id = ObjectId(project.id)
        inserted = 0
        for index, (_, items) in enumerate(batches):
            if index == 0:
                await self.chunks.init_collection()
                if reset:
                    await self.chunks.delete_chunk_by_project_id(project_id)
            inserted += await self.chunks.insert_many_chunks([
                DataChunk(chunk_project_id=project_id, chunk_order=order,
                          chunk_text=text, chunk_metadata=metadata)
                for order, (text, metadata) in enumerate(items, start=1)
            ])
        return inserted

    async def get_chunks(self, project: ProjectRef, page_no: int, page_size: int = 50) -> List[StoredChunk]:
        rows = await self.chunks.get_project_chunks(ObjectId(project.id), page_no, page_size)
        return [StoredChunk(str(row.id), row.chunk_text, row.chunk_metadata) for row in rows]
