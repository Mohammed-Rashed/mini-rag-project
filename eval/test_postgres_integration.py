"""Run from src with MR03_INTEGRATION=1 and a local application DATABASE_URL."""
import os
import unittest
from contextlib import ExitStack
from unittest.mock import DEFAULT, patch

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from helpers.config import Settings


@unittest.skipUnless(os.getenv("MR03_INTEGRATION") == "1", "requires local PostgreSQL")
class PostgresIntegrationTests(unittest.TestCase):
    def setUp(self):
        raw_url = os.getenv("DATABASE_URL")
        if not raw_url:
            configured = Settings().DATABASE_URL
            self.assertTrue(configured, "Set DATABASE_URL in src/.env or the environment")
            raw_url = configured.get_secret_value()
        try:
            url = make_url(raw_url)
        except (ArgumentError, ValueError):
            self.fail("Set DATABASE_URL to the local application connection string")
        # Reject query overrides that could redirect asyncpg to a different host.
        self.assertTrue(
            url.drivername == "postgresql+asyncpg"
            and url.host in {"127.0.0.1", "localhost", "::1"} and not url.query,
            "Use a loopback PostgreSQL URL without query options",
        )
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(Settings.model_config, env_file=None))
        stack.enter_context(patch.dict(os.environ, {
            "DATABASE_URL": raw_url, "APP_NAME": "test", "APP_VERSION": "1",
            "MONGO_URL": "mongodb://localhost", "MONGO_DB_NAME": "unused",
            "OPENAI_API_KEY": "unused", "FILE_ALLOWED_TYPES": '["text/plain"]',
            "FILE_MAX_SIZE": "10", "FILE_DEFAULT_CHUNK_SIZE": "512000",
        }, clear=True))
        import main

        stack.enter_context(patch.multiple(
            main, AsyncIOMotorClient=DEFAULT, LLMProviderFactory=DEFAULT,
            VectorDBProviderFactory=DEFAULT,
        ))
        self.app = main.app

    def test_health_and_shutdown(self):
        with TestClient(self.app) as client:
            for endpoint, status in (("live", "ok"), ("ready", "ready")):
                response = client.get(f"/health/{endpoint}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": status})
        self.assertIsNone(self.app.state.postgres_sessions)

    def test_independent_sessions_and_restricted_vector_access(self):
        async def check_sessions():
            sessions = self.app.state.postgres_sessions
            async with sessions() as first, sessions() as second:
                pid = text("SELECT pg_backend_pid()")
                self.assertNotEqual(await first.scalar(pid), await second.scalar(pid))
                await first.rollback()
                self.assertFalse(first.in_transaction())
                self.assertTrue(second.in_transaction())
                row = (await second.execute(text("""
                    SELECT extversion, '[1,2,3]'::vector <-> '[1,2,5]'::vector,
                           rolsuper, has_schema_privilege('public', 'CREATE')
                    FROM pg_extension, pg_roles
                    WHERE extname = 'vector' AND rolname = current_user
                """))).one()
                self.assertEqual(tuple(row), ("1.0.0", 2.0, False, False))
            self.assertFalse(second.in_transaction())

        with TestClient(self.app) as client:
            client.portal.call(check_sessions)
