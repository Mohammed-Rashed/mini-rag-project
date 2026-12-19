"""MR04_INTEGRATION=1 runs migrations only against a new, disposable Docker instance."""

import os
import unittest
from unittest.mock import patch

import asyncpg
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from migration_cases import SchemaCases
from postgres_fixture import INI, PostgresFixture
from sqlalchemy.exc import DBAPIError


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
class MigrationTests(PostgresFixture, SchemaCases, unittest.IsolatedAsyncioTestCase):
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
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), "0005")
            self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"), "0")
        finally:
            self.sql("UPDATE organizations SET name='Legacy' WHERE slug='legacy'")

    async def test_repository_grants_are_least_privilege(self):
        await self.conn.execute("SET LOCAL ROLE mini_rag")
        self.assertFalse(await self.conn.fetchval("SELECT has_schema_privilege('public', 'CREATE')"))
        rows = await self.conn.fetch("""
            SELECT table_name, privilege_type FROM information_schema.table_privileges
            WHERE grantee = current_user AND table_schema = 'public'
        """)
        actual = {}
        for table, privilege in rows:
            actual.setdefault(table, set()).add(privilege)
        crud = {"SELECT", "INSERT", "UPDATE", "DELETE"}
        self.assertEqual(actual, {
            "organizations": {"SELECT"},
            "embedding_configs": {"SELECT"},
            "knowledge_bases": crud,
            "documents": crud,
            "document_versions": crud,
            "chunks": crud,
            "chunk_embeddings": {"SELECT", "INSERT"},
        })
        for statement in (
            "UPDATE public.chunk_embeddings SET embedding = embedding WHERE false",
            "DELETE FROM public.chunk_embeddings WHERE false",
        ):
            with self.subTest(statement=statement):
                await self._reject(asyncpg.InsufficientPrivilegeError, statement)

    def test_pgvector_downgrade_preserves_repository_grants(self):
        grants = """
            SELECT table_name, privilege_type FROM information_schema.table_privileges
            WHERE grantee = 'mini_rag' AND table_schema = 'public'
        """
        before = set(self.sql(grants).splitlines())
        vector_grants = {"chunk_embeddings|SELECT", "chunk_embeddings|INSERT"}
        self.assertTrue(vector_grants <= before)
        self.migrate(command.downgrade, "0004")
        try:
            self.assertEqual(set(self.sql(grants).splitlines()), before - vector_grants)
        finally:
            self.migrate(command.upgrade, "head")
        self.assertEqual(set(self.sql(grants).splitlines()), before)

    def test_repository_grants_downgrade_and_unprovisioned_upgrade(self):
        self.migrate(command.downgrade, "0003")
        self.assertEqual(self.sql("""
            SELECT count(*) FROM information_schema.table_privileges
            WHERE grantee = 'mini_rag' AND table_schema = 'public'
        """), "0")
        self.sql("ALTER ROLE mini_rag RENAME TO reserved_test_login")
        try:
            self.migrate(command.upgrade, "head")
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), "0005")
            self.migrate(command.downgrade, "0003")
        finally:
            self.sql("ALTER ROLE reserved_test_login RENAME TO mini_rag")
            self.migrate(command.upgrade, "head")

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
