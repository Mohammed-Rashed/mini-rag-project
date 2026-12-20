"""Run a local, authenticated Flower monitor for Celery ingestion deliveries."""
import os
from pathlib import Path

from helpers.queue_config import QueueSettings
from services.ingestion_queue import create_celery


def main():
    settings = QueueSettings()
    auth = settings.FLOWER_BASIC_AUTH
    if auth is None or ":" not in auth.get_secret_value():
        raise ValueError("Set FLOWER_BASIC_AUTH to username:password in private src/.env")
    username, password = auth.get_secret_value().split(":", 1)
    if not username or len(password) < 12 or "," in auth.get_secret_value():
        raise ValueError("Use one Flower login with a password of at least 12 characters")
    os.environ["FLOWER_BASIC_AUTH"] = auth.get_secret_value()
    state = Path("assets/flower")
    state.mkdir(parents=True, exist_ok=True)
    app = create_celery(settings)
    return app.start([
        "flower", "--address=" + settings.FLOWER_ADDRESS, "--port=" + str(settings.FLOWER_PORT), "--read_only=True",
        "--persistent=True", "--db=" + str(state / "state"), "--state_save_interval=10000",
    ])


if __name__ == "__main__":
    main()
