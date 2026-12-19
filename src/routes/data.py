from fastapi import APIRouter, Depends, Request, UploadFile, status
from fastapi.responses import JSONResponse

from controller import DataController, ProcessController, ProjectController
from models import ResponseSignal
from .projects import get_catalog, get_project, project_not_found, require_legacy_rehearsal, require_writable, validate_project_id
from .schemes.data import ProcessRequest

data_router = APIRouter(prefix="/api/v1/data", tags=["data"], dependencies=[Depends(require_legacy_rehearsal), Depends(require_writable)])


@data_router.post("/upload/{project_id}")
async def upload_file(request: Request, project_id: str, file: UploadFile):
    validate_project_id(project_id)
    is_valid, signal = DataController().is_allowed_file(file=file)
    if not is_valid:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"signal": signal})

    catalog = get_catalog(request)
    file_path, checksum = await ProjectController().save_project_file(
        file=file, project_id=catalog.directory(project_id)
    )
    try:
        project, asset = await catalog.register_upload(
            project_id, file_id=file_path.name, original_name=file.filename or file_path.name,
            mime=file.content_type, size=file_path.stat().st_size, checksum=checksum,
        )
    except Exception:
        file_path.unlink(missing_ok=True)
        raise

    return JSONResponse(content={
        "signal": ResponseSignal.FILE_UPLOAD_SUCCESS.value,
        "message": f"File '{file.filename}' with id: {file_path.name} uploaded successfully to project '{project_id}'.",
        "file_id": file_path.name,
        "asset_id": asset.id,
        "project_id": project.id,
    })


@data_router.post("/process/{project_id}")
async def process_file(request: Request, project_id: str, process_request: ProcessRequest):
    project = await get_project(request, project_id)
    if project is None:
        return project_not_found()

    catalog = get_catalog(request)
    file_id = process_request.file_id
    files = await catalog.files(project, file_id or None)
    if not files:
        signal = ResponseSignal.FILE_ID_ERROR if file_id else ResponseSignal.NO_FILES_ERROR
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"signal": signal.value})

    processor = ProcessController(project_id=catalog.directory(project_id))
    failed_files = []

    def parsed_files():
        for asset in files:
            content = processor.get_file_content(file_id=asset.file_id)
            chunks = content and processor.process_file_content(
                file_content=content,
                file_id=asset.file_id,
                chunk_size=process_request.chunk_size,
                chunk_overlap=process_request.chunk_overlap,
            )
            if not chunks:
                failed_files.append(asset.file_id)
                continue
            yield asset, [(chunk.page_content, chunk.metadata) for chunk in chunks]

    inserted = await catalog.save_chunks(project, parsed_files(), reset=process_request.do_reset == 1)
    if not inserted:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseSignal.PROCESSING_FAILED.value,
                "failed_files": failed_files,
            }
        )

    return JSONResponse(content={
        "signal": ResponseSignal.PROCESSING_SUCCESS.value,
        "inserted_chunks": inserted,
        "processed_files": len(files) - len(failed_files),
        "failed_files": failed_files,
    })

