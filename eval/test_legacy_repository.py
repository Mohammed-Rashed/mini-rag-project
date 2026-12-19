import os
import unittest

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from postgres_fixture import PostgresFixture
from repositories.legacy_migration_repository import LegacyMigrationRepository
from services.legacy_records import project_row, row


@unittest.skipUnless(os.getenv("MR08_INTEGRATION") == "1", "requires Docker")
class LegacyRepositoryTests(PostgresFixture, unittest.IsolatedAsyncioTestCase):
    async def test_batch_rollback_and_resume(self):
        engine = create_async_engine(self.app_url)
        self.addAsyncCleanup(engine.dispose)
        source = "mongodb:test"
        repo = LegacyMigrationRepository(async_sessionmaker(engine), source)
        project = project_row(source, {"_id": "p", "project_id": "Test"})
        self.assertEqual(await repo.reconcile([(project,)]), ["planned"])
        self.assertEqual(await repo.inventory(), set())
        self.assertEqual(await repo.reconcile([(project,)], write=True), ["inserted"])
        self.assertEqual(await repo.reconcile([(project,)], write=True), ["matched"])
        collision = project_row(source, {"_id": "new", "project_id": "Test"})
        self.assertEqual(await repo.reconcile([(collision,)], write=True), ["target_conflict"])

        def pair(key, number):
            document = row(source, "asset", key, name=key, kb_id=project.target_id,
                           mime="text/plain", checksum="b" * 64)
            version = row(source, "version", key, document_id=document.target_id, kb_id=project.target_id,
                          storage_key=key, version_no=number, checksum="b" * 64)
            return document, version

        with self.assertRaises(IntegrityError):
            await repo.reconcile([pair("first", 1), pair("second", 0)], write=True)
        self.assertEqual(await repo.inventory(), {("project", "p")})
        self.assertEqual((await repo.target_counts([project.target_id]))["asset"], 0)
        self.assertEqual(await repo.reconcile([pair("first", 1), pair("second", 1)], write=True),
                         ["inserted", "inserted"])
        self.assertEqual(len(await repo.inventory()), 5)
