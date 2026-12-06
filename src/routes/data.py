from fastapi import APIRouter,FastAPI,Depends,HTTPException,UploadFile,File,status,Request
from fastapi.responses import JSONResponse
import os
from helpers.config import get_settings,Settings
from controller import DataController,ProjectController,ProcessController
from .schemes.data import ProcessRequest
from models.ProjectModel import ProjectModel
from models.ChunkModel import ChunkModel
from models.db_schemes import DataChunk
from models.db_schemes import Project
from models import ResponseSignal, AssetTypeEnum
from models.AssetModel import AssetModel
from models.db_schemes import Asset

project_controller = ProjectController()
data_router = APIRouter(
    prefix="/api/v1/data",
    tags=["data"]
)

@data_router.post("/upload/{project_id}")
async def upload_file(
    request:Request,
    project_id:str,
    file:UploadFile
    ):

    if not project_id.isalnum():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Project ID must be alphanumeric",
        )

    is_valid, signal = DataController().is_allowed_file(file=file)
    if not is_valid:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": signal,
            }
        )
    else:
        project_model = await ProjectModel.create_instance(db_client=request.app.db_client)
        project = await project_model.get_project_by_id(project_id=project_id)
        # Save the file to the specified project directory
        # file_path= ProjectController().save_project_file(file,project_id)
        file_path = await ProjectController().save_project_file(
            file=file,
            project_id=project_id
        )

        asset_model = await AssetModel.create_instance(db_client=request.app.db_client)
        asset = await asset_model.create_asset(
            asset=Asset(
                asset_project_id=project.id,
                asset_type=AssetTypeEnum.FILE.value,
                asset_name=file_path.name,
                asset_original_name=file.filename,
                asset_size=os.path.getsize(file_path),
            )
        )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "signal": ResponseSignal.FILE_UPLOAD_SUCCESS.value,
                "message": f"File '{file.filename}' with id: {file_path.name} uploaded successfully to project '{project_id}'.",
                "file_id": file_path.name,
                "asset_id": str(asset.id),
                "project_id": str(project.id),
            }
        )



@data_router.post("/process/{project_id}")
async def process_file(
    request:Request,
    project_id:str,
    process_request: ProcessRequest,
    ):
    file_id=process_request.file_id
    chunk_size=process_request.chunk_size
    chunk_overlap=process_request.chunk_overlap
    do_reset=process_request.do_reset

    project_model = await ProjectModel.create_instance(
        db_client=request.app.db_client
    )

    project = await project_model.get_project_by_id(
        project_id=project_id
    )

    asset_model = await AssetModel.create_instance(db_client=request.app.db_client)
    asset_record = await asset_model.get_asset_record(
        asset_project_id=project.id,
        asset_name=file_id,
    )
    if asset_record is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseSignal.FILE_ID_ERROR.value,
            }
        )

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
    file_chunks_records=[
        DataChunk(
            chunk_text=chunk.page_content,
            chunk_metadata=chunk.metadata,
            chunk_order=i+1,
            chunk_project_id=project.id
        )
        for i,chunk in enumerate(file_chunks)
    ]
    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)
    if do_reset == 1:
      _=  await chunk_model.delete_chunk_by_project_id(project_id=project.id)

    records= await chunk_model.insert_many_chunks(chunks=file_chunks_records)
    return JSONResponse(
        content={
            "signal": ResponseSignal.PROCESSING_SUCCESS.value,
            "inserted_chunks": records,
        }
    )

