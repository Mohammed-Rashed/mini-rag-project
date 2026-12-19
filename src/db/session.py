import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

READY_TIMEOUT_SECONDS = 2


@asynccontextmanager
async def postgres_pool(database_url: Optional[SecretStr]):
    """Own the bounded pool for an API process or a standalone command."""
    if not database_url:
        yield None
        return

    try:
        url = make_url(database_url.get_secret_value())
    except (ArgumentError, ValueError):
        raise ValueError("Invalid DATABASE_URL") from None
    if url.drivername != "postgresql+asyncpg" or not url.host or not url.database:
        raise ValueError("DATABASE_URL requires postgresql+asyncpg, a host and a database")
    # SQLAlchemy passes query arguments straight to asyncpg.connect().
    if url.query and (set(url.query) != {"ssl"} or url.query["ssl"] not in (
        "disable", "allow", "prefer", "require", "verify-ca", "verify-full"
    )):
        raise ValueError("DATABASE_URL only supports the asyncpg ssl query parameter")

    engine = create_async_engine(
        url,
        pool_size=5,
        max_overflow=5,
        pool_timeout=3,
        pool_pre_ping=True,
        connect_args={"timeout": 3},
        hide_parameters=True,
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@asynccontextmanager
async def postgres_lifespan(app: FastAPI, database_url: Optional[SecretStr]) -> AsyncIterator[None]:
    app.state.postgres_sessions = None
    async with postgres_pool(database_url) as sessions:
        app.state.postgres_sessions = sessions
        try:
            yield
        finally:
            app.state.postgres_sessions = None


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Give each request a session. Callers explicitly commit their own transactions."""
    sessions = request.app.state.postgres_sessions
    if sessions is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    async with sessions() as session:
        yield session


async def postgres_ready(session: AsyncSession) -> bool:
    """Verify the pinned extension through the same pool and role as API requests."""
    query = text("SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'vector'")
    try:
        version = await asyncio.wait_for(session.scalar(query), timeout=READY_TIMEOUT_SECONDS)
    except (asyncio.TimeoutError, OSError, SQLAlchemyError, asyncpg.PostgresError, asyncpg.InterfaceError):
        return False
    return version == "1.0.0"
