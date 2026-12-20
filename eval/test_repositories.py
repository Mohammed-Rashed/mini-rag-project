"""MR-05 SQL repositories, using only the restricted role on disposable PostgreSQL."""
import asyncio
import os
import unittest
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from postgres_fixture import PostgresFixture
from repositories.chunk_repository import ChunkRepository
from repositories.document_repository import DocumentRepository
from repositories.project_repository import ProjectRepository
from services.postgres_catalog import PostgresCatalog


@unittest.skipUnless(os.getenv("MR05_INTEGRATION") == "1", "requires Docker with pgvector")
class RepositoryTests(PostgresFixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.org, self.other = uuid4(), uuid4()
        self.sql(f"""
            INSERT INTO organizations (id, name, slug)
            VALUES ('{self.org}', 'One', '{self.org}'), ('{self.other}', 'Two', '{self.other}')
        """)
        engine = create_async_engine(self.app_url)
        self.addAsyncCleanup(engine.dispose)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def test_project_crud_and_scope(self):
        async with self.sessions.begin() as session:
            projects = ProjectRepository(session, self.org)
            other = ProjectRepository(session, self.other)
            self.assertEqual((await projects.organization()).name, "One")
            self.assertIsNone(await projects.find("Demo"))
            kb = await projects.get_or_create("Demo")
            self.assertIsInstance(kb.id, UUID)
            self.assertTrue(await projects.rename(kb.id, "Library"))
            self.assertNotEqual((await other.get_or_create("Demo")).id, kb.id)
            self.assertIsNone(await other.get(kb.id))
            self.assertFalse(await other.rename(kb.id, "Wrong"))
            self.assertFalse(await other.delete(kb.id))
        async with self.sessions.begin() as session:
            projects = ProjectRepository(session, self.org)
            first = await projects.get_or_create("Demo")
            self.assertEqual(first.name, "Library")
            second = await projects.get_or_create("Second")
            # Pagination orders by timestamps then UUID, not insertion order.
            # Make fixture ordering independent of the host clock resolution/adjustments.
            first.created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
            second.created_at = datetime(2024, 1, 2, tzinfo=timezone.utc)
            await session.flush()
            self.assertEqual(await projects.page(2, 1), ([second], 2))
            self.assertEqual(await projects.page(project_ids=["Second"]), ([second], 1))
            self.assertEqual(await projects.page(project_ids=[]), ([], 0))
            with self.assertRaises(ValueError):
                await projects.page(page=0)
            with self.assertRaises(ValueError):
                await projects.get_or_create("bad-id")
            self.assertTrue(await projects.delete(kb.id))
            self.assertIsNone(await projects.find("Demo"))

    async def test_concurrent_creation_and_caller_owned_rollback(self):
        async def create():
            async with self.sessions.begin() as session:
                return (await ProjectRepository(session, self.org).get_or_create("Same")).id

        first, second = await asyncio.gather(create(), create())
        self.assertEqual(first, second)
        with self.assertRaisesRegex(RuntimeError, "abort"):
            async with self.sessions.begin() as session:
                projects = ProjectRepository(session, self.org)
                await projects.rename(first, "Rollback")
                await projects.get_or_create("Transient")
                raise RuntimeError("abort")
        async with self.sessions() as session:
            projects = ProjectRepository(session, self.org)
            self.assertIsNone(await projects.find("Transient"))
            self.assertEqual((await projects.get(first)).name, "Same")

    async def test_files_chunks_paging_and_scoped_deletion(self):
        async with self.sessions.begin() as session:
            projects = ProjectRepository(session, self.org)
            kb = await projects.get_or_create("A")
            sibling = await projects.get_or_create("B")
            documents = DocumentRepository(session, self.org, kb.id)
            doc, version = await documents.create(
                name="pages.txt", mime="text/plain", checksum="a" * 64, storage_key="stored.txt"
            )
            self.assertIsNone(doc.active_version_id)
            self.assertEqual((version.state, version.version_no), ("UPLOADED", 1))
            self.assertTrue(await documents.rename(doc.id, "renamed.txt"))
            self.assertEqual(await documents.files("stored.txt"), [(doc, version)])
            self.assertEqual(await documents.files("absent.txt"), [])
            chunks = ChunkRepository(session, self.org, kb.id)
            self.assertEqual(await chunks.append(doc.id, version.id, [
                ("first", {"page": 1}), ("second", {"page": 2})
            ]), 2)
            self.assertEqual(await chunks.append(doc.id, version.id, [("third", {})]), 1)
            first, second = await chunks.page(1, 2)
            third, = await chunks.page(2, 2)
            self.assertEqual((first.text, second.chunk_metadata, third.chunk_order),
                             ("first", {"page": 2}, 3))
            self.assertEqual(await chunks.get(first.id), first)
            self.assertEqual(await chunks.page(3, 2), [])
            with self.assertRaises(ValueError):
                await chunks.page(page_size=0)

        async with self.sessions.begin() as session:
            for scope in [(self.other, kb.id), (self.org, sibling.id)]:
                documents = DocumentRepository(session, *scope)
                chunks = ChunkRepository(session, *scope)
                self.assertEqual(await documents.files(), [])
                self.assertIsNone(await documents.get(doc.id))
                self.assertFalse(await documents.rename(doc.id, "foreign"))
                self.assertFalse(await documents.delete(doc.id))
                self.assertIsNone(await chunks.get(first.id))
                self.assertEqual(await chunks.page(), [])
                self.assertEqual(await chunks.reset(), 0)
            documents = DocumentRepository(session, self.org, kb.id)
            self.assertEqual((await documents.get(doc.id)).name, "renamed.txt")
            self.assertEqual(await ChunkRepository(session, self.org, kb.id).reset(), 3)
            self.assertTrue(await documents.delete(doc.id))
            self.assertEqual(await documents.files(), [])
            self.assertTrue(await ProjectRepository(session, self.org).delete(kb.id))

    async def test_foreign_version_rolls_back_reset_and_new_document(self):
        async with self.sessions.begin() as session:
            kb = await ProjectRepository(session, self.org).get_or_create("Demo")
            doc, version = await DocumentRepository(session, self.org, kb.id).create(
                name="file", mime="text/plain", checksum="b" * 64, storage_key="file.txt"
            )
            await ChunkRepository(session, self.org, kb.id).append(doc.id, version.id, [("original", {})])

        with self.assertRaises(IntegrityError):
            async with self.sessions.begin() as session:
                chunks = ChunkRepository(session, self.org, kb.id)
                await chunks.reset()
                new, _ = await DocumentRepository(session, self.org, kb.id).create(
                    name="other", mime="text/plain", checksum="c" * 64, storage_key="other.txt"
                )
                await chunks.append(new.id, version.id, [("mismatched", {})])

        async with self.sessions() as session:
            docs = await DocumentRepository(session, self.org, kb.id).files()
            self.assertEqual([d.id for d, _ in docs], [doc.id])
            stored, = await ChunkRepository(session, self.org, kb.id).page()
            self.assertEqual(stored.text, "original")

    async def test_catalog_serializes_append_and_rolls_back_whole_reset(self):
        catalog = PostgresCatalog(self.sessions, self.org)
        other = PostgresCatalog(self.sessions, self.other)
        await catalog.check_organization()
        with self.assertRaises(RuntimeError):
            await PostgresCatalog(self.sessions, uuid4()).check_organization()
        upload = dict(file_id="stored.txt", original_name="name.txt", mime="text/plain",
                      size=10, checksum="d" * 64)
        project, file = await catalog.register_upload("Demo", **upload)
        foreign, other_file = await other.register_upload("Demo", **upload)
        self.assertEqual(await catalog.get_project("Demo"), project)
        self.assertNotEqual(project.index_key, foreign.index_key)
        self.assertNotEqual(catalog.directory("Demo"), other.directory("Demo"))
        self.assertEqual(await catalog.files(project), [file])
        self.assertEqual(await catalog.files(foreign), [])

        await asyncio.gather(*(
            catalog.save_chunks(project, [(file, [(text, {})])], reset=False)
            for text in ["A", "B"]
        ))
        before = await catalog.get_chunks(project, 1)
        self.assertCountEqual([row.chunk_text for row in before], ["A", "B"])
        self.assertEqual(await other.get_chunks(project, 1), [])
        with self.assertRaises(ValueError):
            await other.save_chunks(project, [(other_file, [("other", {})])], reset=True)
        with self.assertRaises(IntegrityError):
            await catalog.save_chunks(project, [
                (file, [("first insert", {})]), (other_file, [("foreign insert", {})])
            ], reset=True)
        self.assertEqual(await catalog.get_chunks(project, 1), before)
