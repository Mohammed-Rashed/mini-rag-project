from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session, postgres_ready

health_router = APIRouter(prefix="/health", tags=["health"])


@health_router.get("/live")
async def live():
    return {"status": "ok"}


@health_router.get("/ready")
async def ready(session: AsyncSession = Depends(get_session)):
    if not await postgres_ready(session):
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status": "ready"}
