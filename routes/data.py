from fastapi import APIRouter,FastAPI,Depends,UploadFile,File,status
from fastapi.responses import JSONResponse
import os
from helpers.config import get_settings,Settings
from controller import DataController,ProjectController,ProcessController
from .schemes import ProccessRequest
from models import ResponseSignal


project_controller = ProjectController()
data_router = APIRouter(
    prefix="/api/v1/data",
    tags=["data"]
)

@data_router.post("/upload/{project_id}")
async def upload_file(
    project_id:str,
    file:UploadFile,
    app_settings:Settings=Depends(get_settings)
    ):
    is_valid = DataController().is_allowed_file(file=file)
    if not is_valid:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": "file_type_not_supported",
                "message": f"File type '{file.content_type}' is not supported. Allowed types: {app_settings.File_ALLOWED_TYPES}"
            }
        )
    else:
        # Save the file to the specified project directory
        # file_path= ProjectController().save_project_file(file,project_id)
        file_path = await ProjectController().save_project_file(
            file=file,
            project_id=project_id
        )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "signal": "file_upload_success",
                "message": f"File '{file.filename}'with id: {file_path} uploaded successfully to project '{project_id}'."
            }
        )



@data_router.post("/process/{project_id}")
async def process_file(
    project_id:str,
    request:ProccessRequest,
    app_settings:Settings=Depends(get_settings)
    ):
    file_id=request.file_id
    chunk_size=request.chunk_size
    chunk_overlap=request.chunk_overlap
    process_controller=ProcessController(project_id=project_id)
    file_content=process_controller.get_file_content(file_id=file_id)
    file_chunks=process_controller.process_file_content(file_content=file_content,file_id=file_id,chunk_size=chunk_size,chunk_overlap=chunk_overlap)
    if file_chunks is None or len(file_chunks)==0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseSignal.PROCESSING_FAILED.value,
            }
        )
    return file_chunks