from typing import List, Optional, Tuple

from pymongo import ReturnDocument

from .BaseDataModel import BaseDataModel
from .db_schemes import Project
from .enums.DataBaseEnum import DataBaseEnum


class ProjectModel(BaseDataModel):
    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.collection = self.db_client[DataBaseEnum.COLLECTION_PROJECT_NAME.value]

    @classmethod
    async def create_instance(cls, db_client: object, *, initialize: bool = True):
        instance = cls(db_client=db_client)
        if initialize:
            await instance.init_collection()
        return instance

    async def init_collection(self):
        collections = await self.db_client.list_collection_names()
        if DataBaseEnum.COLLECTION_PROJECT_NAME.value not in collections:
            for index in Project.get_indexes():
                await self.collection.create_index(
                    keys=index["keys"],
                    unique=index["unique"],
                    name=index["name"],
                )

    async def create_project(self, project: Project):
        return await self.collection.insert_one(
            project.model_dump(by_alias=True, exclude_none=True)
        )

    async def get_project_by_id(self, project_id: str) -> Optional[Project]:
        project = Project(project_id=project_id)
        result = await self.collection.find_one({"project_id": project.project_id})
        return Project.model_validate(result) if result is not None else None

    async def get_or_create_project(self, project_id: str) -> Project:
        """Atomically reuse or create the project for a validated upload."""
        project = Project(project_id=project_id)
        result = await self.collection.find_one_and_update(
            {"project_id": project.project_id},
            {"$setOnInsert": project.model_dump(by_alias=True, exclude_none=True)},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return Project.model_validate(result)

    async def get_all_projects(
        self, page: int = 1, page_size: int = 10, *, project_ids: Optional[List[str]] = None
    ) -> Tuple[List[Project], int]:
        """List projects in stable order. None includes all IDs, an empty list includes none."""
        if any(type(value) is not int or value < 1 for value in (page, page_size)):
            raise ValueError("page and page_size must be positive integers")

        query = {} if project_ids is None else {"project_id": {"$in": project_ids}}
        total_docs = await self.collection.count_documents(query)
        total_pages = (total_docs + page_size - 1) // page_size
        cursor = (
            self.collection.find(query)
            .sort("_id", 1)
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        return [Project.model_validate(record) async for record in cursor], total_pages
