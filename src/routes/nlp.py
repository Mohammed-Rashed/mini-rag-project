from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse

from controller.NLPController import NLPController
from models import ResponseSignal
from models.ProjectModel import ProjectModel
from models.ChunkModel import ChunkModel
from .schemes.nlp import PushRequest, SearchRequest

nlp_router = APIRouter(
    prefix="/api/v1/nlp",
    tags=["nlp"],
)


def _get_nlp_controller(request: Request) -> NLPController:
    return NLPController(
        vectordb_client=request.app.vectordb_client,
        generation_client=request.app.generation_client,
        embedding_client=request.app.embedding_client,
    )


async def _get_project(request: Request, project_id: str):
    if not project_id.isalnum():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Project ID must be alphanumeric",
        )
    project_model = await ProjectModel.create_instance(db_client=request.app.db_client)
    return await project_model.get_project_by_id(project_id=project_id)


@nlp_router.post("/index/push/{project_id}")
async def index_project(request: Request, project_id: str, push_request: PushRequest):
    project = await _get_project(request, project_id)
    if project is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"signal": ResponseSignal.PROJECT_NOT_FOUND_ERROR.value},
        )

    nlp_controller = _get_nlp_controller(request)
    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)

    # Reset once up front, so a reset happens even if the first page fails to embed.
    if push_request.do_reset == 1:
        nlp_controller.reset_vector_db_collection(project=project)

    page_no = 1
    total_chunks = 0
    inserted_items_count = 0

    while True:
        page_chunks = await chunk_model.get_project_chunks(project_id=project.id, page_no=page_no)
        if not page_chunks:
            break
        page_no += 1
        total_chunks += len(page_chunks)

        inserted_items_count += nlp_controller.index_into_vector_db(
            project=project,
            chunks=page_chunks,
        )

    if total_chunks == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"signal": ResponseSignal.NO_CHUNKS_ERROR.value},
        )

    if inserted_items_count == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"signal": ResponseSignal.INSERT_INTO_VECTORDB_ERROR.value},
        )

    return JSONResponse(
        content={
            "signal": ResponseSignal.INSERT_INTO_VECTORDB_SUCCESS.value,
            "inserted_items_count": inserted_items_count,
            "total_chunks": total_chunks,
        }
    )


@nlp_router.get("/index/info/{project_id}")
async def get_project_index_info(request: Request, project_id: str):
    project = await _get_project(request, project_id)
    nlp_controller = _get_nlp_controller(request)

    collection_info = nlp_controller.get_vector_db_collection_info(project=project)
    if collection_info is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"signal": ResponseSignal.VECTORDB_COLLECTION_NOT_FOUND.value},
        )

    return JSONResponse(
        content={
            "signal": ResponseSignal.VECTORDB_COLLECTION_RETRIEVED.value,
            "collection_info": collection_info.model_dump(),
        }
    )


@nlp_router.post("/index/search/{project_id}")
async def search_project_index(request: Request, project_id: str, search_request: SearchRequest):
    project = await _get_project(request, project_id)
    nlp_controller = _get_nlp_controller(request)

    results = nlp_controller.search_vector_db_collection(
        project=project,
        text=search_request.text,
        limit=search_request.limit,
    )
    if results is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"signal": ResponseSignal.VECTORDB_SEARCH_ERROR.value},
        )

    return JSONResponse(
        content={
            "signal": ResponseSignal.VECTORDB_SEARCH_SUCCESS.value,
            "results": [result.model_dump() for result in results],
        }
    )
