"""Run migrations separately from the API and its restricted database login."""

import asyncio
import os

from alembic import context
from alembic.util import CommandError
from sqlalchemy import make_url, pool
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import create_async_engine

from models.relational import Base


def run_migrations(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_online():
    try:
        url = make_url(os.environ.get("MIGRATION_DATABASE_URL", ""))
    except (ArgumentError, ValueError):
        raise CommandError("Set MIGRATION_DATABASE_URL to the migration role's async URL") from None
    if (
        url.drivername != "postgresql+asyncpg"
        or not url.host
        or not url.database
        or not url.username
        or url.username == "mini_rag"
    ):
        raise CommandError("Use a postgresql+asyncpg migration URL separate from the app role")

    engine = create_async_engine(url, poolclass=pool.NullPool, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
