from pydantic import BaseModel, Field,Validator
from typing import Optional
from bson.objectId import ObjectId

class Project(BaseModel):
    _id: str = Optional(ObjectId)
    project_id:str = Field(...,min_length=1)

    @validator('project_id')
    def validate_project_id(cls, v):
        if not v.isalnum():
            raise ValidationError('Project ID must be alphanumeric')
        return v

    class Config:
        arbitrary_types_allowed = True


project = Project
