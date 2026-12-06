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

    # Decide which files to process: the one given, or every file in the project
    if file_id:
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
        file_ids = [asset_record.asset_name]
    else:
        project_assets = await asset_model.get_all_project_assets(
            asset_project_id=project.id,
            asset_type=AssetTypeEnum.FILE.value,
        )
        if len(project_assets) == 0:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={
                    "signal": ResponseSignal.NO_FILES_ERROR.value,
                }
            )
        file_ids = [asset.asset_name for asset in project_assets]

    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)

    # Reset once, before processing, so files don't wipe each other's chunks
    if do_reset == 1:
        _ = await chunk_model.delete_chunk_by_project_id(project_id=project.id)

    process_controller = ProcessController(project_id=project_id)
    inserted_chunks = 0
    processed_files = 0
    failed_files = []

    for current_file_id in file_ids:
        file_content = process_controller.get_file_content(file_id=current_file_id)
        if not file_content:
            failed_files.append(current_file_id)
            continue

        file_chunks = process_controller.process_file_content(
            file_content=file_content,
            file_id=current_file_id,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        if file_chunks is None or len(file_chunks) == 0:
            failed_files.append(current_file_id)
            continue

        file_chunks_records = [
            DataChunk(
                chunk_text=chunk.page_content,
                chunk_metadata=chunk.metadata,
                chunk_order=i + 1,
                chunk_project_id=project.id,
            )
            for i, chunk in enumerate(file_chunks)
        ]
        inserted_chunks += await chunk_model.insert_many_chunks(chunks=file_chunks_records)
        processed_files += 1

    if processed_files == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseSignal.PROCESSING_FAILED.value,
                "failed_files": failed_files,
            }
        )

    return JSONResponse(
        content={
            "signal": ResponseSignal.PROCESSING_SUCCESS.value,
            "inserted_chunks": inserted_chunks,
            "processed_files": processed_files,
            "failed_files": failed_files,
        }
    )

