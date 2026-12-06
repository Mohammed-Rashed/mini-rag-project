from pymongo import ReturnDocument

from .BaseDataModel import BaseDataModel
from .db_schemes import Project
from .enums.DataBaseEnum import DataBaseEnum

class ProjectModel(BaseDataModel):
    def __init__(self,db_client:object):
        super().__init__(db_client=db_client)
        self.collection = self.db_client[DataBaseEnum.COLLECTION_PROJECT_NAME.value]

    @classmethod
    async def create_instance(cls,db_client:object):
        instance=cls(db_client=db_client)
        await instance.init_collection()
        return instance
    async def init_collection(self):
        all_collections= await self.db_client.list_collection_names()
        if(DataBaseEnum.COLLECTION_PROJECT_NAME.value not in all_collections):
            self.collection = self.db_client[DataBaseEnum.COLLECTION_PROJECT_NAME.value]
            indexes = Project.get_indexes()
            for index in indexes:
                await self.collection.create_index(
                    keys=index["fields"],
                    unique=index["unique"],
                    name=index["name"],
                )
    async def create_project(self,project:Project):
        result=await self.collection.insert_one(project.dick(by_alias=True, exclude_none=True))
        return result

    async def get_project_by_id(self,project_id:str):
        project = Project(project_id=project_id)
        result = await self.collection.find_one_and_update(
            {"project_id": project.project_id},
            {"$setOnInsert": project.model_dump(by_alias=True, exclude_none=True)},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return Project.model_validate(result)


    async def get_all_projects(self,page:int=1,page_size:int=10,):
        total_docs=await self.collection.count_documents({})
        total_pages=math.ceil(total_docs/page_size)
        projects=[]
        all_projects =self.collection.find().skip((page-1)*page_size).limit(total_pages)
        async for project in all_projects:
            projects.append(Project(**project))
        return projects,total_pages
