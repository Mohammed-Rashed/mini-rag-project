import logging
import os
from contextlib import contextmanager, nullcontext
from itertools import count
from pathlib import PureWindowsPath
from time import perf_counter

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from controller.NLPController import NLPController
from models import ResponseSignal
from .projects import get_catalog, get_project as _get_project, project_not_found, require_legacy_rehearsal, require_writable
from .schemes.nlp import AnswerRequest, AnswerResponse, AnswerSource, PushRequest, SearchRequest

logger = logging.getLogger("uvicorn.error")
answer_requests = count(1)

nlp_router = APIRouter(
    prefix="/api/v1/nlp",
    tags=["nlp"],
    dependencies=[Depends(require_legacy_rehearsal)],
)


def _get_nlp_controller(request: Request) -> NLPController:
    return NLPController(
        vectordb_client=getattr(request.app, "vectordb_client", None),
        generation_client=request.app.generation_client,
        embedding_client=request.app.embedding_client,
    )


@nlp_router.post("/index/push/{project_id}", dependencies=[Depends(require_writable)])
async def index_project(request: Request, project_id: str, push_request: PushRequest):
    project = await _get_project(request, project_id)
    if project is None:
        return project_not_found()

    nlp_controller = _get_nlp_controller(request)
    catalog = get_catalog(request)

    # Reset once up front, so a reset happens even if the first page fails to embed.
    if push_request.do_reset == 1:
        await run_in_threadpool(nlp_controller.reset_vector_db_collection, project=project)

    page_no = 1
    total_chunks = 0
    inserted_items_count = 0

    while True:
        page_chunks = await catalog.get_chunks(project, page_no)
        if not page_chunks:
            break
        page_no += 1
        total_chunks += len(page_chunks)

        inserted = await run_in_threadpool(
            nlp_controller.index_into_vector_db,
            project=project,
            chunks=page_chunks,
        )
        if inserted != len(page_chunks):
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"signal": ResponseSignal.INSERT_INTO_VECTORDB_ERROR.value},
            )
        inserted_items_count += inserted

    if total_chunks == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"signal": ResponseSignal.NO_CHUNKS_ERROR.value},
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
    if project is None:
        return project_not_found()
    index = getattr(request.app.state, "staging_index", None)
    if index is not None:
        collection_info = await index.info(project)
    else:
        nlp_controller = _get_nlp_controller(request)
        collection_info = await run_in_threadpool(nlp_controller.get_vector_db_collection_info, project=project)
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


async def _search(request, controller, project, text, limit, measure=nullcontext):
    index = getattr(request.app.state, "staging_index", None)
    if index is not None:
        return await index.search(project, controller.embedding_client, text, limit or 5)
    return await run_in_threadpool(
        controller.search_vector_db_collection, project=project, text=text, limit=limit, measure=measure,
    )


@nlp_router.post("/index/search/{project_id}")
async def search_project_index(request: Request, project_id: str, search_request: SearchRequest):
    project = await _get_project(request, project_id)
    if project is None:
        return project_not_found()
    nlp_controller = _get_nlp_controller(request)

    results = await _search(request, nlp_controller, project, search_request.text, search_request.limit)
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


@nlp_router.post("/answer/{project_id}", response_model=AnswerResponse)
async def answer_project_question(
    request: Request, response: Response, project_id: str, answer_request: AnswerRequest
):
    started = perf_counter()
    tag = f"answer pid={os.getpid()} request={next(answer_requests)}"

    @contextmanager
    def measure(stage):
        logger.info("%s stage=%s start", tag, stage)
        start = perf_counter()
        try:
            yield
        finally:
            logger.info("%s stage=%s duration_ms=%.1f", tag, stage, (perf_counter() - start) * 1000)

    outcome = "exception"
    try:
        result = await _answer(request, response, project_id, answer_request, measure, tag)
        outcome = result.status_code if isinstance(result, JSONResponse) else result.signal
        return result
    finally:
        logger.info("%s outcome=%s total_ms=%.1f", tag, outcome, (perf_counter() - started) * 1000)


async def _answer(request, response, project_id, answer_request, measure, tag):
    question = answer_request.question
    with measure("project_lookup"):
        project = await _get_project(request, project_id)
    if project is None:
        return project_not_found()
    with measure("controller_setup"):
        nlp_controller = _get_nlp_controller(request)
    settings = nlp_controller.app_settings
    top_k = answer_request.top_k or settings.RAG_TOP_K
    threshold = (answer_request.score_threshold if answer_request.score_threshold is not None
                 else settings.RAG_SCORE_THRESHOLD)
    retrieval_start = perf_counter()
    with measure("retrieval"):
        documents = await _search(request, nlp_controller, project, question, top_k, measure)
    timing = f"retrieval;dur={(perf_counter() - retrieval_start) * 1000:.1f}"
    templates = nlp_controller.templates_for_question(question)
    headers = {"X-Prompt-Version": templates.get("rag", "PROMPT_VERSION")}
    if documents is None:
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            headers={**headers, "Server-Timing": timing},
            content={"signal": ResponseSignal.VECTORDB_SEARCH_ERROR.value},
        )

    # Excerpts below the threshold never reach the LLM; if none remain the answer is "not found".
    retrieved = len(documents)
    documents = nlp_controller.filter_by_score(documents, threshold)
    headers["X-Retrieval"] = (
        f"top_k={top_k};threshold={'none' if threshold is None else threshold};"
        f"retrieved={retrieved};used={len(documents)}"
    )
    logger.info("%s stage=filter %s", tag, headers["X-Retrieval"])

    answer = None
    sources = []
    if documents:
        # The scoped SQL query already resolves names and pages for the active version.
        if getattr(request.app.state, "staging_index", None) is None:
            with measure("source_metadata"):
                documents = await _resolve_sources(request, project, documents)
        usage = {}
        generation_start = perf_counter()
        with measure("generation"):
            generated = await run_in_threadpool(
                nlp_controller.generate_grounded_answer, question=question, documents=documents,
                measure=measure, usage=usage, templates=templates,
            )
        timing += f", generation;dur={(perf_counter() - generation_start) * 1000:.1f}"
        if "prompt_tokens" in usage and "completion_tokens" in usage:
            usage.setdefault("total_tokens", usage["prompt_tokens"] + usage["completion_tokens"])
        logger.info(
            "%s stage=llm chunks=%d prompt_version=%s structured_output=%s "
            "prompt_tokens=%s completion_tokens=%s total_tokens=%s",
            tag, len(documents), headers["X-Prompt-Version"], usage.get("structured_output", "n/a"),
            usage.get("prompt_tokens", "n/a"), usage.get("completion_tokens", "n/a"),
            usage.get("total_tokens", "n/a"),
        )
        if usage.get("total_tokens") is not None:
            headers["X-Total-Tokens"] = str(usage["total_tokens"])
        if "structured_output" in usage:
            headers["X-Structured-Output"] = "schema" if usage["structured_output"] else "off"
        if usage.get("parse_failed"):
            headers["X-Answer-Error"] = "parse"
        if generated is None:
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                headers={**headers, "Server-Timing": timing},
                content={"signal": ResponseSignal.ANSWER_GENERATION_ERROR.value},
            )
        answer, sources = generated

    response.headers.update(headers)
    response.headers["Server-Timing"] = timing
    if answer is None:
        return AnswerResponse(
            signal=ResponseSignal.ANSWER_NOT_FOUND.value,
            answer=templates.get("rag", "not_found"),
            sources=[],
        )

    with measure("citations"):
        citations = _build_citations(sources)
    return AnswerResponse(
        signal=ResponseSignal.ANSWER_GENERATED.value,
        answer=answer,
        sources=citations,
    )


async def _resolve_sources(request, project, sources):
    resolved = []
    file_names = {}
    for document in sources:
        metadata = document.metadata
        file_path = metadata.get("source")
        file_id = PureWindowsPath(file_path).name if isinstance(file_path, str) else ""
        if file_id and file_id not in file_names:
            files = await get_catalog(request).files(project, file_id)
            file_names[file_id] = files[0].original_name if files else None

        page = metadata.get("page")
        resolved.append(document.model_copy(update={"metadata": {
            **metadata,
            "file_name": file_names.get(file_id),
            "display_page": page + 1 if type(page) is int and page >= 0 else None,
        }}))
    return resolved


def _build_citations(sources):
    return [
        AnswerSource(
            chunk_id=str(document.metadata.get("chunk_id") or document.id),
            text=document.text,
            file_name=document.metadata["file_name"],
            page=document.metadata.get("display_page"),
        )
        for document in sources
    ]
