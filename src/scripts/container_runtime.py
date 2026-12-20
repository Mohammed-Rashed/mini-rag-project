"""Container-only settings/secrets bridge; domain services keep their existing contracts."""
import asyncio
import base64
import os
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

from dotenv import dotenv_values

SECRET_ROOT = Path("/run/secrets")


def secret(name):
    value = (SECRET_ROOT / name).read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError("Required runtime secret is empty")
    return value


def configure(role):
    for name in ("app_settings", "queue_settings"):
        path = SECRET_ROOT / name
        if path.is_file():
            os.environ.update({key: value for key, value in dotenv_values(path).items() if value is not None})
    # These settings belong to deployment wiring, never to a copied host .env URL.
    os.environ.update(DB_BACKEND="POSTGRES", MIGRATION_READ_ONLY="false",
                      MIGRATION_LEGACY_ROUTES="false", VECTOR_DB_BACKEND="QDRANT",
                      STORAGE_BACKEND="LOCAL", STORAGE_LOCAL_ROOT="/app/assets/files/documents",
                      MIGRATED_FILES_ROOT="/app/assets/files/projects/pg_00000000000040008000000000000001")
    os.environ.pop("MIGRATION_EMBEDDING_CONFIG_ID", None)
    for key in ("DATABASE_URL", "MIGRATION_DATABASE_URL", "REDIS_CONTROL_URL"):
        os.environ.pop(key, None)
    host = os.environ.get("POSTGRES_HOST", "postgres")
    database = os.environ.get("POSTGRES_DB", "mini_rag")
    if role == "migrate":
        password = quote(secret("postgres_password"), safe="")
        os.environ["MIGRATION_DATABASE_URL"] = f"postgresql+asyncpg://mini_rag_admin:{password}@{host}:5432/{database}"
    elif role in ("api", "dispatcher", "worker"):
        password = quote(secret("postgres_app_password"), safe="")
        os.environ["DATABASE_URL"] = f"postgresql+asyncpg://mini_rag:{password}@{host}:5432/{database}"
    else:
        # Flower does not access SQL, so it receives no database password.
        os.environ["DATABASE_URL"] = "postgresql+asyncpg://unused@postgres/mini_rag"
    if role in ("api", "dispatcher", "worker", "flower"):
        password = quote(secret("redis_control_password"), safe="")
        redis = os.environ.get("REDIS_HOST", "redis-control")
        os.environ["REDIS_CONTROL_URL"] = f"redis://:{password}@{redis}:6379/0"
    if role in ("api", "worker"):
        os.environ["USAGE_HMAC_KEY"] = secret("usage_hmac_key")
    if role == "flower":
        os.environ["FLOWER_BASIC_AUTH"] = secret("flower_basic_auth")
        os.environ.update(FLOWER_ADDRESS="0.0.0.0", FLOWER_PORT="5555")


async def bootstrap_embedding_config():
    from uuid import UUID
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    config_id = UUID(os.environ["INGESTION_EMBEDDING_CONFIG_ID"])
    provider = os.environ.get("EMBEDDING_BACKEND", "OPENAI")
    model = os.environ["EMBEDDING_MODEL_ID"]
    size = os.environ.get("EMBEDDING_MODEL_SIZE", "")
    if provider not in ("OPENAI", "COHERE") or size not in ("", "1024"):
        raise ValueError("Runtime ingestion requires a verified 1024-dimensional embedding configuration")
    engine = create_async_engine(os.environ["MIGRATION_DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.begin() as connection:
            parameters = {"id": config_id, "provider": provider, "model": model}
            await connection.execute(text("""
                WITH spec(provider, model, dimension, distance, preprocessing_version) AS (
                    VALUES (CAST(:provider AS text), CAST(:model AS text), 1024, 'cosine', 'v1')
                )
                INSERT INTO embedding_configs
                    (id, provider, model, dimension, distance, preprocessing_version, config_hash)
                SELECT :id, spec.*, encode(sha256(convert_to(row_to_json(spec)::text,'UTF8')), 'hex') FROM spec
                ON CONFLICT DO NOTHING
            """), parameters)
            matched = await connection.scalar(text("""
                SELECT id FROM embedding_configs WHERE id=:id AND provider=:provider AND model=:model
                    AND dimension=1024 AND distance='cosine' AND preprocessing_version='v1'
            """), parameters)
            if matched is None:
                raise ValueError("Embedding config conflicts with restored data; pin its existing verified ID")
    finally:
        await engine.dispose()


def health(role):
    if role in ("api", "flower"):
        headers = {}
        port, path = (5000, "/health/ready") if role == "api" else (5555, "/")
        if role == "flower":
            headers["Authorization"] = "Basic " + base64.b64encode(secret("flower_basic_auth").encode()).decode()
        with urlopen(Request(f"http://127.0.0.1:{port}{path}", headers=headers), timeout=3) as response:
            return 0 if response.status == 200 else 1
    configure(role)
    from helpers.queue_config import QueueSettings
    from services.ingestion_queue import create_celery
    settings = QueueSettings()
    if role == "worker":
        app = create_celery(settings)
        try:
            replies = app.control.ping(destination=["celery@" + socket.gethostname()], timeout=2)
            return 0 if replies else 1
        finally:
            app.close()
    async def dependencies():
        from db.session import postgres_pool
        from redis.asyncio import Redis
        from sqlalchemy import text
        redis = Redis.from_url(settings.REDIS_CONTROL_URL.get_secret_value(), socket_timeout=2)
        try:
            async with postgres_pool(settings.DATABASE_URL) as sessions, sessions() as session:
                await session.execute(text("SELECT 1"))
            return 0 if await redis.ping() else 1
        finally:
            await redis.aclose()
    return asyncio.run(dependencies())


def main():
    role = sys.argv[1] if len(sys.argv) > 1 else "api"
    if role.startswith("health-"):
        return health(role.removeprefix("health-"))
    if role not in ("api", "dispatcher", "worker", "flower", "migrate"):
        raise ValueError("Unknown container service")
    configure(role)
    if role == "migrate":
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
        asyncio.run(bootstrap_embedding_config())
        return 0
    commands = {
        "api": ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "5000"],
        "dispatcher": [sys.executable, "-m", "scripts.dispatch_outbox"],
        "worker": [sys.executable, "-m", "scripts.ingestion_worker"],
        "flower": [sys.executable, "-m", "scripts.monitor_ingestion"],
    }
    os.execvp(commands[role][0], commands[role])


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # Deployment errors must not print secret file contents or connection URLs.
        print("Container startup/health check failed; verify runtime settings and service dependencies.", file=sys.stderr)
        raise SystemExit(1)
