"""Celery transport for durable SQL ingestion jobs; payloads contain IDs only."""
import asyncio
import ssl

from celery import Celery
from redis.asyncio import Redis
from helpers.queue_config import QueueSettings

QUEUE_NAME = "mini-rag:ingestion:celery"
TASK_NAME = "mini_rag.process_ingestion"
WHATSAPP_TASK = "mini_rag.whatsapp_turn"  # EXT-04.B: same queue and worker pool, IDs only in payloads


def create_celery(settings):
    from services.ingestion_task import IngestionTask, WhatsAppTurnTask

    url = settings.REDIS_CONTROL_URL.get_secret_value()
    app = Celery("mini_rag", broker=url, backend=url)
    app.conf.update(
        task_default_queue=QUEUE_NAME,
        task_routes={TASK_NAME: {"queue": QUEUE_NAME}, WHATSAPP_TASK: {"queue": QUEUE_NAME}},
        task_serializer="json", result_serializer="json", accept_content=["json"],
        result_accept_content=["json"], event_serializer="json",
        task_track_started=True, worker_send_task_events=True, task_send_sent_event=True,
        task_acks_late=True, task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1, task_publish_retry=False,
        broker_connection_timeout=2, broker_connection_retry_on_startup=True,
        broker_transport_options={"visibility_timeout": 600, "socket_timeout": 2,
                                  "socket_connect_timeout": 2, "max_retries": 0},
        result_backend_transport_options={"visibility_timeout": 600, "retry_policy": {"max_retries": 0}},
        redis_socket_timeout=2, redis_socket_connect_timeout=2,
        visibility_timeout=600, result_expires=settings.CELERY_RESULT_EXPIRES,
        task_soft_time_limit=270, task_time_limit=300,
        worker_hijack_root_logger=False,
    )
    if url.startswith("rediss://"):
        tls = {"ssl_cert_reqs": ssl.CERT_REQUIRED, "ssl_check_hostname": True}
        app.conf.update(broker_use_ssl=tls, redis_backend_use_ssl=tls)
    app.register_task(IngestionTask())
    app.register_task(WhatsAppTurnTask())
    return app


class CeleryQueue:
    def __init__(self, settings):
        self.app = create_celery(settings)
        self.redis = Redis.from_url(settings.REDIS_CONTROL_URL.get_secret_value(),
                                    socket_timeout=2, socket_connect_timeout=2)

    async def enqueue_job(self, function, job_id, *, _queue_name, _job_id):
        if function != "process_ingestion" or _queue_name != QUEUE_NAME:
            raise ValueError("Unknown ingestion task")
        return await asyncio.to_thread(self.publish, job_id, _job_id)

    def publish(self, job_id, delivery_id):
        # Own the connection instead of leaving a short-lived app in Kombu's
        # process-wide producer pool.
        with self.app.connection_for_write() as connection:
            producer = self.app.amqp.Producer(connection)
            return self.app.send_task(TASK_NAME, args=[job_id], task_id=delivery_id,
                                      queue=QUEUE_NAME, retry=False, producer=producer)

    async def publish_whatsapp(self, turn_id):
        return await asyncio.to_thread(self._publish_whatsapp, str(turn_id))

    def _publish_whatsapp(self, turn_id):
        with self.app.connection_for_write() as connection:
            producer = self.app.amqp.Producer(connection)
            return self.app.send_task(WHATSAPP_TASK, args=[turn_id], queue=QUEUE_NAME, retry=False, producer=producer)

    async def aclose(self):
        await self.redis.aclose()
        await asyncio.to_thread(self.close_celery)

    def close_celery(self):
        # Celery.close() only deregisters the app. Release result subscriptions
        # explicitly; publish() owns and closes each broker connection.
        backend = self.app.backend
        backend.result_consumer.stop()
        backend.client.connection_pool.disconnect()
        self.app.close()


async def control_queue(settings):
    return CeleryQueue(settings)
