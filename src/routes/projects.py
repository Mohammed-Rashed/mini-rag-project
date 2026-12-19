from typing import Optional

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse

from models import ResponseSignal
from services.catalog import Catalog, ProjectRef


def require_legacy_rehearsal(request: Request) -> None:
    if not (getattr(request.app.state, "migration_legacy_routes", False)
            and getattr(request.app.state, "migration_read_only", False)):
        raise HTTPException(status_code=404, detail="Legacy route unavailable")


def require_writable(request: Request) -> None:
    if getattr(request.app.state, "migration_read_only", False):
        raise HTTPException(status_code=503, detail="Writes paused for migration")


def validate_project_id(project_id: str) -> None:
    if not project_id.isalnum():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Project ID must be alphanumeric",
        )


def get_catalog(request: Request) -> Catalog:
    return request.app.state.catalog


async def get_project(request: Request, project_id: str) -> Optional[ProjectRef]:
    validate_project_id(project_id)
    return await get_catalog(request).get_project(project_id)


def project_not_found() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"signal": ResponseSignal.PROJECT_NOT_FOUND_ERROR.value},
    )
