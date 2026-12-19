"""Run the ARQ ingestion consumer. Versioned processing is installed by MR-15."""
import asyncio

from arq.worker import Worker

from db.session import postgres_pool
from repositories.ingestion_repository import IngestionRepository
from services.ingestion_queue import (
    QUEUE_NAME, QueueSettings, control_queue, deserialize_job, serialize_job,
)
from services.ingestion_worker import process_ingestion


async def run_worker(processor=None):
    settings = QueueSettings()
    async with postgres_pool(settings.DATABASE_URL) as sessions:
        queue = await control_queue(settings)
        repository = IngestionRepository(
            sessions, lease_seconds=settings.INGESTION_LEASE_SECONDS,
            max_attempts=settings.INGESTION_MAX_ATTEMPTS, retry_seconds=settings.INGESTION_RETRY_SECONDS,
        )
        worker = Worker(
            functions=[process_ingestion], redis_pool=queue, queue_name=QUEUE_NAME,
            ctx={"repository": repository, "processor": processor},
            job_serializer=serialize_job, job_deserializer=deserialize_job,
            max_jobs=5, max_tries=1, keep_result=0, job_timeout=300, log_results=False,
        )
        try:
            await worker.async_run()
        finally:
            await worker.close()


def main():
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("Ingestion worker unavailable. Check database and control Redis settings.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
