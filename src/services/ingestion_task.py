"""Synchronous Celery boundary around the existing asynchronous leased worker."""
import asyncio

from celery import Task
from celery.exceptions import Retry
from sqlalchemy import select

from db.session import postgres_pool
from helpers.queue_config import QueueSettings
from models.relational import IngestionJob
from repositories.ingestion_repository import IngestionRepository


class IngestionTaskError(Exception):
    """Only controlled codes may cross the broker/event boundary."""


async def execute_ingestion(job_id, *, settings=None, application=None, processor=None):
    from helpers.config import get_settings
    from services.document_storage import document_storage
    from services.ingestion_worker import JobWorker
    from services.versioned_ingestion import VersionedIngestion
    from fastapi.concurrency import run_in_threadpool

    settings = settings or QueueSettings()
    async with postgres_pool(settings.DATABASE_URL) as sessions:
        repository = IngestionRepository(
            sessions, lease_seconds=settings.INGESTION_LEASE_SECONDS,
            max_attempts=settings.INGESTION_MAX_ATTEMPTS, retry_seconds=settings.INGESTION_RETRY_SECONDS,
        )
        if processor is None:
            application = application or get_settings()
            storage = await run_in_threadpool(document_storage, application)
            processor = VersionedIngestion(repository, storage, application)
        outcome = await JobWorker(repository, processor).run(job_id)
        result = {"job_id": job_id, "outcome": outcome}
        if outcome != "invalid_job":
            from uuid import UUID
            async with sessions() as session:
                job = await session.scalar(select(IngestionJob).where(IngestionJob.id == UUID(job_id)))
                if job is not None:
                    result.update(state=job.state, error_code=job.error_code, attempts=job.attempts,
                                  document_id=str(job.document_id), version_id=str(job.version_id),
                                  job_type=job.job_type)
        return result


class IngestionTask(Task):
    name = "mini_rag.process_ingestion"
    max_retries = 0
    runner = None

    def run(self, job_id):
        try:
            result = self.runner(job_id) if self.runner else asyncio.run(execute_ingestion(job_id))
        except Exception:
            # SQL outbox recovery handles infrastructure failures after the lease expires.
            raise IngestionTaskError("worker_unavailable") from None
        outcome = result["outcome"]
        if outcome == "retry_scheduled":
            # Report RETRY to Flower, but let the SQL dispatcher schedule the next attempt.
            # Raising Retry directly does not publish a second Celery retry chain.
            raise Retry(exc=IngestionTaskError(result.get("error_code") or "processing_failed"))
        if outcome in ("failed", "invalid_job", "awaiting_processor", "lease_lost"):
            raise IngestionTaskError(result.get("error_code") or outcome)
        return result


class WhatsAppTurnTask(Task):
    """EXT-04.B: answer/send one WhatsApp turn. SQL leases decide ownership; Celery is only transport."""
    name = "mini_rag.whatsapp_turn"
    max_retries = 0
    runner = None

    def run(self, turn_id):
        from services.whatsapp_turns import execute_turn
        try:
            return {"turn_id": turn_id,
                    "outcome": self.runner(turn_id) if self.runner else asyncio.run(execute_turn(turn_id))}
        except Exception:
            # Lease expiry plus the dispatcher redeliver; the ledger keeps a redelivered answer idempotent.
            raise IngestionTaskError("worker_unavailable") from None
