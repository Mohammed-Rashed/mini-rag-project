"""MR04_INTEGRATION=1 runs migrations only against a new, disposable Docker instance."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import asyncpg
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from migration_cases import SchemaCases
from postgres_fixture import INI, PostgresFixture, migration_head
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
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
            self.assertEqual(self.sql("SELECT count(*) FROM chunk_embeddings"), "0")
        finally:
            self.sql("UPDATE organizations SET name='Legacy' WHERE slug='legacy'")

    def test_populated_legacy_map_blocks_downgrade(self):
        self.sql("""
            INSERT INTO legacy_id_map (source_system, source_entity, legacy_id, target_uuid, checksum)
            VALUES ('fixture', 'project', 'first', gen_random_uuid(), repeat('a', 64))
        """)
        try:
            with self.assertRaisesRegex(DBAPIError, "Refusing to drop populated legacy ID map"):
                self.migrate(command.downgrade, "0005")
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
            self.assertEqual(self.sql("SELECT checksum FROM legacy_id_map"), "a" * 64)
        finally:
            self.sql("DELETE FROM legacy_id_map WHERE source_system = 'fixture'")

    def test_populated_authentication_schema_blocks_downgrade(self):
        self.sql("INSERT INTO users (email, password_hash) VALUES ('fixture@example.test', 'fixture')")
        try:
            with self.assertRaisesRegex(DBAPIError, "Refusing to drop populated authentication"):
                self.migrate(command.downgrade, "0006")
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
            self.assertEqual(self.sql("SELECT email FROM users"), "fixture@example.test")
        finally:
            self.sql("DELETE FROM users WHERE email='fixture@example.test'")

    def test_populated_ingestion_blocks_downgrade(self):
        self.sql("""
            WITH kb AS (
                INSERT INTO knowledge_bases(org_id, public_id, name)
                SELECT id,'QueueGuard','Queue guard' FROM organizations WHERE slug='legacy'
                RETURNING org_id,id
            ), doc AS (
                INSERT INTO documents(org_id,kb_id,name,mime,checksum)
                SELECT org_id,id,'queue-guard','text/plain','fixture' FROM kb
                RETURNING org_id,kb_id,id
            ), ver AS (
                INSERT INTO document_versions(org_id,kb_id,document_id,version_no,storage_key,checksum)
                SELECT org_id,kb_id,id,1,'queue-guard','fixture' FROM doc
                RETURNING org_id,kb_id,document_id,id
            )
            INSERT INTO ingestion_jobs(org_id,kb_id,document_id,version_id,idempotency_key)
            SELECT org_id,kb_id,document_id,id,'fixture-downgrade' FROM ver
        """)
        try:
            with self.assertRaisesRegex(DBAPIError,"Refusing to drop populated ingestion"):
                self.migrate(command.downgrade,"0009")
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"),migration_head())
            self.assertEqual(self.sql("SELECT count(*) FROM ingestion_jobs"),"1")
        finally:
            self.sql("""
                DELETE FROM ingestion_jobs WHERE idempotency_key='fixture-downgrade';
                DELETE FROM document_versions WHERE storage_key='queue-guard';
                DELETE FROM documents WHERE name='queue-guard';
                DELETE FROM knowledge_bases WHERE public_id='QueueGuard';
            """)

    def test_company_links_go_with_their_migration_and_everything_else_stays(self):
        user, org = "repeat('a', 32)::uuid", "repeat('b', 32)::uuid"
        kept = "SELECT string_agg(role, ',') || '/' || (SELECT count(*) FROM organizations WHERE slug = 'started') FROM member_invitations"
        required = "SELECT is_nullable FROM information_schema.columns WHERE table_name = 'member_invitations' AND column_name = 'org_id'"
        try:
            self.sql(f"""
                INSERT INTO users (id, email, password_hash) VALUES ({user}, 'platform@example.test', 'fixture');
                INSERT INTO organizations (id, name, slug) VALUES ({org}, 'Started', 'started');
                INSERT INTO member_invitations (org_id, email, role, token_digest, created_by, created_at, expires_at,
                                                accepted_at, accepted_by, company_name, company_slug, limits) VALUES
                    ({org}, 'ali@example.test', 'EDITOR', repeat('1', 64), {user}, now(), now(), NULL, NULL, NULL, NULL, NULL),
                    ({org}, 'mona@example.test', 'OWNER', repeat('2', 64), {user}, now(), now(), now(), {user}, 'Started', 'started', '{{}}'),
                    (NULL, 'mona@example.test', 'OWNER', repeat('3', 64), {user}, now(), now(), NULL, NULL, 'Waiting', 'waiting', '{{}}')
            """)
            self.assertEqual((self.sql(kept), self.sql(required)), ("EDITOR,OWNER,OWNER/1", "YES"))
            self.migrate(command.downgrade, "0038")
            self.assertEqual((self.sql(kept), self.sql(required)), ("EDITOR/1", "NO"))
            self.migrate(command.upgrade, "head")
            self.assertEqual((self.sql(kept), self.sql(required)), ("EDITOR/1", "YES"))
        finally:
            self.migrate(command.upgrade, "head")
            self.sql("""DELETE FROM member_invitations; DELETE FROM organizations WHERE slug = 'started';
                        DELETE FROM users WHERE email = 'platform@example.test'""")

    async def test_legacy_map_source_and_target_identity(self):
        await self.conn.execute("SET LOCAL ROLE mini_rag")
        insert = """
            INSERT INTO legacy_id_map (source_system, source_entity, legacy_id, target_uuid, checksum)
            VALUES ($1, $2, $3, $4, $5)
        """
        target, checksum = uuid4(), "abcd" * 16
        await self.conn.execute(insert, "mongo", "project", "1", target, checksum)
        await self._reject(asyncpg.UniqueViolationError, insert, "mongo", "project", "1", uuid4(), checksum)
        await self._reject(asyncpg.UniqueViolationError, insert, "other", "project", "2", target, checksum)
        await self._reject(asyncpg.CheckViolationError, insert, "mongo", "project", "2", uuid4(), "x" * 64)
        await self._reject(asyncpg.NotNullViolationError, insert, "mongo", "project", "2", None, checksum)
        await self.conn.execute(insert, "other", "project", "1", uuid4(), checksum)
        await self.conn.execute(insert, "mongo", "asset", "1", target, checksum)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM legacy_id_map"), 3)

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
            "organizations": {"SELECT", "INSERT"},
            "users": {"SELECT", "INSERT"},
            "memberships": crud,
            "auth_sessions": {"SELECT", "INSERT", "UPDATE"},
            "member_invitations": crud,
            "ingestion_jobs": {"SELECT", "INSERT", "UPDATE"},
            "outbox_events": {"SELECT", "INSERT", "UPDATE"},
            "embedding_configs": {"SELECT"},
            "knowledge_bases": crud,
            "documents": crud,
            "document_versions": crud,
            "chunks": crud,
            "chunk_embeddings": {"SELECT", "INSERT", "DELETE"},
            "legacy_id_map": {"SELECT", "INSERT"},
            "api_keys": {"SELECT"},
            "api_key_assistants": {"SELECT"},
            "widget_configs": {"SELECT"},
            "widget_sessions": {"SELECT"},
            # EXT-04.B: webhook number lookup and worker/dispatcher maintenance before a tenant is known.
            "whatsapp_numbers": {"SELECT"},
            "whatsapp_contacts": {"SELECT", "UPDATE"},
            "whatsapp_turns": {"SELECT", "UPDATE"},
            "whatsapp_messages": {"SELECT"},
        })
        for statement in (
            "UPDATE public.chunk_embeddings SET embedding = embedding WHERE false",
            "UPDATE public.legacy_id_map SET checksum = checksum WHERE false",
            "DELETE FROM public.legacy_id_map WHERE false",
            "SELECT * FROM public.assistant_read_tools",
        ):
            with self.subTest(statement=statement):
                await self._reject(asyncpg.InsufficientPrivilegeError, statement)

    def test_downgrade_preserves_earlier_grants(self):
        grants = """
            SELECT table_name, privilege_type FROM information_schema.table_privileges
            WHERE grantee = 'mini_rag' AND table_schema = 'public'
        """
        before = set(self.sql(grants).splitlines())
        expected = before.copy()
        try:
            self.migrate(command.downgrade, "0006")
            expected.discard("chunk_embeddings|DELETE")
            expected -= {entry for entry in expected if entry.split("|")[0] in
                         {"users", "memberships", "member_invitations", "auth_sessions", "ingestion_jobs", "outbox_events", "api_keys", "api_key_assistants", "widget_configs", "widget_sessions",
                          "whatsapp_numbers", "whatsapp_contacts", "whatsapp_turns", "whatsapp_messages"}} | {"organizations|INSERT"}
            self.assertEqual(set(self.sql(grants).splitlines()), expected)
            for revision, table in (("0005", "legacy_id_map"), ("0004", "chunk_embeddings")):
                with self.subTest(revision=revision):
                    removed = {f"{table}|SELECT", f"{table}|INSERT"}
                    self.assertTrue(removed <= expected)
                    self.migrate(command.downgrade, revision)
                    expected -= removed
                    self.assertEqual(set(self.sql(grants).splitlines()), expected)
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
            self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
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
