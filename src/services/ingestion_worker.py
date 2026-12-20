"""SQL-backed delivery retries and worker leases independent of Redis acknowledgements."""
import asyncio
from contextlib import suppress
from uuid import UUID

from .ingestion_queue import QUEUE_NAME

OUTCOMES = {"COMPLETED": "finished", "RETRY_WAIT": "retry_scheduled", "FAILED": "failed"}


class OutboxDispatcher:
    def __init__(self, repository, queue, *, replay_seconds=60):
        self.repository, self.queue = repository, queue
        self.replay_seconds = replay_seconds
        self.failed = 0

    async def tick(self, limit=20):
        delivered, self.failed = 0, 0
        for _ in range(limit):
            events = await self.repository.reserve_deliveries(1)
            if not events:
                break
            event = events[0]
            try:
                await asyncio.wait_for(self.queue.enqueue_job(
                    "process_ingestion", str(event.job_id), _queue_name=QUEUE_NAME,
                    _job_id=f"ingest:{event.event_id}:{event.attempt}",
                ), timeout=min(5, self.repository.lease_seconds / 2))
                # Repeated delivery is safe because SQL claim fences duplicate consumers.
                success = True
            except Exception:
                success = False
                self.failed += 1
            acknowledged = await self.repository.delivered(
                event, success=success, replay_seconds=self.replay_seconds,
            )
            delivered += int(success and acknowledged)
        return delivered


class IngestionFailure(Exception):
    CODES = {"source_missing","source_changed","invalid_source","embedding_configuration",
             "invalid_embedding","chunk_conflict","incomplete_embeddings","cleanup_failed"}

    def __init__(self, code):
        if code not in self.CODES:
            raise ValueError("Unknown ingestion reason code")
        self.code = code
        super().__init__(code)


class LeaseLost(Exception):
    pass


class JobWorker:
    def __init__(self, repository, processor=None):
        self.repository, self.processor = repository, processor

    async def run(self, job_id):
        try:
            key = UUID(job_id)
        except (ValueError, TypeError, AttributeError):
            return "invalid_job"
        if self.processor is None:
            # MR-15 installs versioned ingestion here. Durable jobs stay queued
            # and outbox recovery redelivers them after the processor is available.
            return "awaiting_processor"
        lease = await self.repository.claim(key)
        if lease is None:
            return "not_claimed"
        task = asyncio.create_task(self.processor(lease))
        heartbeat = asyncio.create_task(self._keep_alive(lease))
        try:
            done, _ = await asyncio.wait((task, heartbeat), return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat  # A lost lease or DB outage cancels the processor.
                raise LeaseLost
            await task
            applied = await self.repository.finish(lease)
            return OUTCOMES[applied] if applied else "lease_lost"
        except asyncio.CancelledError:
            # A killed worker leaves the job discoverable after lease expiry.
            raise
        except LeaseLost:
            return "lease_lost"
        except Exception as exc:
            code = exc.code if isinstance(exc,IngestionFailure) else "processing_failed"
            applied = await self.repository.finish(lease, error_code=code)
            return OUTCOMES[applied] if applied else "lease_lost"
        finally:
            task.cancel()
            heartbeat.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
            with suppress(asyncio.CancelledError, Exception):
                await heartbeat

    async def _keep_alive(self, lease):
        while True:
            await asyncio.sleep(self.repository.lease_seconds / 3)
            if not await self.repository.heartbeat(lease):
                raise LeaseLost


async def process_ingestion(ctx, job_id):
    return await JobWorker(ctx["repository"], ctx.get("processor")).run(job_id)
