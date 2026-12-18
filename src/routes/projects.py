from typing import Optional

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse

from models import ResponseSignal
from models.ProjectModel import ProjectModel
from models.db_schemes import Project


def validate_project_id(project_id: str) -> None:
    if not project_id.isalnum():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Project ID must be alphanumeric",
        )


async def get_project(request: Request, project_id: str) -> Optional[Project]:
    validate_project_id(project_id)
    # A lookup on a fresh database must not create the collection or its indexes.
    model = await ProjectModel.create_instance(db_client=request.app.db_client, initialize=False)
    return await model.get_project_by_id(project_id=project_id)


def project_not_found() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"signal": ResponseSignal.PROJECT_NOT_FOUND_ERROR.value},
    )
