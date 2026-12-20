"""Run the Celery consumer for versioned ingestion and durable deletion."""
from helpers.queue_config import QueueSettings
from services.ingestion_queue import QUEUE_NAME, create_celery


def main():
    try:
        app = create_celery(QueueSettings())
        app.worker_main([
            "worker", "--loglevel=INFO", "--pool=prefork", "--concurrency=5",
            "--queues=" + QUEUE_NAME, "--events",
        ])
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("Ingestion worker unavailable. Check database and control Redis settings.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
