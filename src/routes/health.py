import asyncio
from contextlib import asynccontextmanager

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pymongo.errors import PyMongoError
from sqlalchemy.exc import SQLAlchemyError

from db.session import READY_TIMEOUT_SECONDS, get_session, postgres_ready

health_router = APIRouter(prefix="/health", tags=["health"])
_request_session = asynccontextmanager(get_session)


@health_router.get("/live")
async def live():
    return {"status": "ok"}


async def _legacy_ready(app):
    # Verify a readable project with a matching populated legacy index. The
    # transitional SQL catalog also uses Qdrant, with separate collection names.
    client = app.vectordb_client
    prefix = "collection_"
    for name in await run_in_threadpool(client.list_all_collections):
        project_id = name[len(prefix):]
        if not name.startswith(prefix) or not project_id.isalnum():
            continue
        if await app.state.catalog.get_project(project_id) is None:
            continue
        info = await run_in_threadpool(client.get_collection_info, collection_name=name)
        if info and info.points_count:
            return True
    return False


@health_router.get("/ready")
async def ready(request: Request):
    if getattr(request.app.state, "legacy_rollback", False):
        try:
            healthy = await asyncio.wait_for(_legacy_ready(request.app), READY_TIMEOUT_SECONDS)
        except (asyncio.TimeoutError, PyMongoError, OSError, ValueError):
            healthy = False
    else:
        async with _request_session(request) as session:
            healthy = await postgres_ready(session)
            index = getattr(request.app.state, "staging_index", None)
            if healthy and index is not None:
                try:
                    healthy = await asyncio.wait_for(index.ready(session), READY_TIMEOUT_SECONDS)
                except (asyncio.TimeoutError, SQLAlchemyError, OSError):
                    healthy = False
    settings=getattr(request.app.state,"usage_settings",None)
    if healthy and getattr(settings,"USAGE_ENFORCEMENT_ENABLED",False):
        service=None
        try:
            from services.quota_service import QuotaService
            service=QuotaService(request.app.state.postgres_sessions,settings)
            await service.control.touch()
        except Exception:
            raise HTTPException(status_code=503,detail="Quota control unavailable") from None
        finally:
            if service is not None:
                await service.close()
    if not healthy:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status": "ready"}
