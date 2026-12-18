"""MR04_INTEGRATION=1 runs migrations only against a new, disposable Docker instance."""

import os
import secrets
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import asyncpg
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from migration_cases import SchemaCases
from sqlalchemy.exc import DBAPIError

ROOT = Path(__file__).resolve().parents[1]
INI = ROOT / "src" / "alembic.ini"


def docker(*args, env=None):
    return subprocess.check_output(["docker", *args], env=env, text=True).strip()


class MigrationConfigTests(unittest.TestCase):
    def test_api_credentials_are_never_the_default_migration_target(self):
        app_url = "postgresql+asyncpg://mini_rag:unused@localhost/mini_rag"
        with patch.dict(os.environ, {"DATABASE_URL": app_url}, clear=True):
            with self.assertRaisesRegex(CommandError, "MIGRATION_DATABASE_URL"):
                command.current(Config(str(INI)))
            os.environ["MIGRATION_DATABASE_URL"] = app_url
            with self.assertRaisesRegex(CommandError, "app role"):
                command.current(Config(str(INI)))


@unittest.skipUnless(os.getenv("MR04_INTEGRATION") == "1", "requires local Docker")
class MigrationTests(SchemaCases, unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the pinned image only. No project volumes, init.sql or existing database.
        image = docker(
            "compose",
            "-f",
            str(ROOT / "docker/docker-compose.yml"),
            "--profile",
            "postgres",
            "config",
            "--images",
            "postgres",
        )
        password = secrets.token_hex(32)
        cls.container = docker(
            "run",
            "--rm",
            "-d",
            "--tmpfs",
            "/var/lib/postgresql/data",
            "-e",
            "POSTGRES_PASSWORD",
            "-p",
            "127.0.0.1::5432",
            image,
            env=dict(os.environ, POSTGRES_PASSWORD=password),
        )
        cls.addClassCleanup(docker, "stop", cls.container)
        address = docker("port", cls.container, "5432")
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Expected a loopback-only test database")
        probe = ["docker", "exec", cls.container, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres"]
        for _ in range(60):
            if subprocess.run(probe, check=False).returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Test database did not start")
        cls.dsn = f"postgresql://postgres:{password}@{address}/postgres"
        cls.migrate(command.upgrade, "head")

    @classmethod
    def migrate(cls, operation, *args):
        url = cls.dsn.replace("postgresql://", "postgresql+asyncpg://")
        with patch.dict(os.environ, MIGRATION_DATABASE_URL=url):
            operation(Config(str(INI)), *args)

    def sql(self, statement):
        return docker(
            "exec",
            self.container,
            "psql",
            "-U",
            "postgres",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            statement,
        )

    async def asyncSetUp(self):
        self.conn = await asyncpg.connect(self.dsn)
        self.tx = self.conn.transaction()
        await self.tx.start()

    async def asyncTearDown(self):
        try:
            await self.tx.rollback()
        finally:
            await self.conn.close()

    def test_empty_round_trip_and_repeat_upgrade(self):
        self.migrate(command.downgrade, "base")
        self.assertEqual(
            self.sql("SELECT tablename FROM pg_tables WHERE schemaname='public'"), "alembic_version"
        )
        self.assertEqual(self.sql("SELECT extversion FROM pg_extension WHERE extname='vector'"), "1.0.0")
        self.migrate(command.upgrade, "head")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.assertEqual(self.sql("SELECT slug FROM organizations"), "legacy")

    def test_populated_downgrade_is_atomic(self):
        self.sql("UPDATE organizations SET name='Edited' WHERE slug='legacy'")
        try:
            with self.assertRaisesRegex(DBAPIError, "Refusing to drop populated"):
                self.migrate(command.downgrade, "base")
            self.assertEqual(self.sql("SELECT name FROM organizations"), "Edited")
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), "0003")
            self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"), "0")
        finally:
            self.sql("UPDATE organizations SET name='Legacy' WHERE slug='legacy'")

    async def test_scoped_indexes(self):
        indexes = await self.conn.fetch("SELECT indexdef FROM pg_indexes WHERE schemaname='public'")
        definitions = [row["indexdef"] for row in indexes]
        for key in (
            "knowledge_bases USING btree (org_id, public_id)",
            "documents USING btree (org_id, kb_id, id)",
            "document_versions USING btree (org_id, kb_id, document_id, id)",
            "chunks USING btree (org_id, kb_id, document_id, version_id)",
            "chunk_embeddings USING btree (org_id, kb_id, embedding_config_id)",
        ):
            with self.subTest(key=key):
                self.assertTrue(any(key in definition for definition in definitions))
