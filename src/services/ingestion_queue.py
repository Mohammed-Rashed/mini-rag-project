"""ARQ transport settings and JSON serialization for job identifiers."""
import json
from arq import create_pool
from arq.connections import RedisSettings
from helpers.queue_config import QueueSettings

QUEUE_NAME = "mini-rag:ingestion"



def serialize_job(data):
    return json.dumps(data, separators=(",", ":")).encode("utf-8")


def deserialize_job(data):
    return json.loads(data)


async def control_queue(settings):
    redis = RedisSettings.from_dsn(settings.REDIS_CONTROL_URL.get_secret_value())
    redis.conn_timeout, redis.conn_retries = 2, 0
    redis.ssl_check_hostname = True
    return await create_pool(redis, default_queue_name=QUEUE_NAME,
                             job_serializer=serialize_job, job_deserializer=deserialize_job)
