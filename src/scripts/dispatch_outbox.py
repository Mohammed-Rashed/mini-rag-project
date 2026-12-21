"""Run the durable ingestion outbox dispatcher from src/."""
import argparse
import asyncio
import logging

from db.session import postgres_pool
from repositories.ingestion_repository import IngestionRepository
from services.ingestion_queue import QueueSettings, control_queue
from services.ingestion_worker import OutboxDispatcher
from services.whatsapp_turns import TurnDispatcher

logger = logging.getLogger(__name__)


async def dispatch(*, once=False):
    settings = QueueSettings()
    async with postgres_pool(settings.DATABASE_URL) as sessions:
        repository = IngestionRepository(sessions, lease_seconds=settings.INGESTION_LEASE_SECONDS,
                                         retry_seconds=settings.INGESTION_RETRY_SECONDS)
        while True:
            queue = None
            try:
                queue = await control_queue(settings)
                dispatcher = OutboxDispatcher(repository, queue, replay_seconds=settings.OUTBOX_REPLAY_SECONDS)
                await dispatcher.tick()
                # EXT-04.B: due WhatsApp turns share the dispatcher loop and the Celery worker pool.
                whatsapp = TurnDispatcher(sessions, queue)
                await whatsapp.tick()
                if once and (dispatcher.failed or whatsapp.failed):
                    return 1
            except Exception:
                logger.error("Outbox delivery unavailable; durable events remain eligible for retry")
                if once:
                    return 1
            finally:
                if queue is not None:
                    await queue.aclose()
            if once:
                return 0
            await asyncio.sleep(settings.OUTBOX_POLL_SECONDS)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(dispatch(once=args.once))
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("Configure DATABASE_URL and REDIS_CONTROL_URL for the outbox dispatcher.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
