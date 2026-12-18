import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import asyncpg
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db.session import postgres_lifespan
from helpers.config import Settings
from routes.health import health_router


class PostgresLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_url_and_invalid_config(self):
        app = FastAPI()
        with patch("db.session.create_async_engine") as create:
            create.return_value.dispose = AsyncMock()
            async with postgres_lifespan(app, None):
                self.assertIsNone(app.state.postgres_sessions)
            for value in (
                "private-value",
                "postgresql://user:private-value@localhost/db",
                "postgresql+asyncpg://user:private-value@localhost/db?sslmode=require",
            ):
                settings = Settings(
                    _env_file=None, App_name="test", App_version="1", OPENAI_API_KEY="unused",
                    File_ALLOWED_TYPES=["text/plain"], File_MAX_SIZE=10, File_DEFAULT_CHUNK_SIZE=1024,
                    MONGO_URL="mongodb://localhost", MONGO_DB_NAME="unused", DATABASE_URL=value,
                )
                self.assertIsInstance(settings.DATABASE_URL, SecretStr)
                self.assertNotIn("private-value", repr(settings))
                self.assertNotIn("private-value", settings.model_dump_json())
                with self.assertRaises(ValueError) as error:
                    async with postgres_lifespan(app, settings.DATABASE_URL):
                        self.fail("Invalid database configuration was accepted")
                self.assertNotIn("private-value", str(error.exception))
            create.assert_not_called()

    async def test_pool_disposed_even_if_startup_fails(self):
        app = FastAPI()
        url = SecretStr("postgresql+asyncpg://localhost/demo")
        with patch("db.session.create_async_engine") as create:
            create.return_value.dispose = AsyncMock()
            with self.assertRaisesRegex(RuntimeError, "startup failed"):
                async with postgres_lifespan(app, url):
                    self.assertIsNotNone(app.state.postgres_sessions)
                    raise RuntimeError("startup failed")
            create.return_value.dispose.assert_awaited_once()
            self.assertIsNone(app.state.postgres_sessions)


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(health_router)
        self.session = AsyncMock()
        self.session.__aenter__.return_value = self.session
        self.app.state.postgres_sessions = Mock(return_value=self.session)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def assert_unavailable(self):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Database unavailable"})

    def test_liveness_never_connects_and_unconfigured_readiness_fails(self):
        self.assertEqual(self.client.get("/health/live").json(), {"status": "ok"})
        self.app.state.postgres_sessions.assert_not_called()
        self.app.state.postgres_sessions = None
        self.assert_unavailable()

    def test_missing_or_wrong_extension(self):
        for version in (None, "0.8.0"):
            with self.subTest(version=version):
                self.session.scalar.return_value = version
                self.assert_unavailable()

    def test_database_errors_are_private(self):
        for error in (ConnectionRefusedError, asyncpg.InvalidPasswordError):
            with self.subTest(error=error):
                self.session.scalar.side_effect = error("private connection details")
                self.assert_unavailable()

    @patch("db.session.READY_TIMEOUT_SECONDS", 0.05)
    def test_slow_check_times_out_and_releases_session(self):
        async def slow_query(query):
            await asyncio.sleep(1)
            return "1.0.0"

        self.session.scalar.side_effect = slow_query
        self.assert_unavailable()
        self.session.__aexit__.assert_awaited_once()
