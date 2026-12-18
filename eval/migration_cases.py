"""Constraint checks for the disposable MR-04 database, rolled back per test."""

from uuid import uuid4

import asyncpg

ORG = "INSERT INTO organizations (name, slug) VALUES ($1::text, $1::text) RETURNING id"
KB = """
    INSERT INTO knowledge_bases (org_id, public_id, name)
    VALUES ($1, $2::text, $2::text) RETURNING id
"""
DOC = """
    INSERT INTO documents (org_id, kb_id, name, mime, checksum)
    VALUES ($1, $2, $3, 'text/plain', 'test-checksum') RETURNING id
"""
VERSION = """
    INSERT INTO document_versions (org_id, kb_id, document_id, version_no, storage_key, checksum)
    VALUES ($1, $2, $3, $4, $5, 'test-checksum') RETURNING id
"""
CHUNK = """
    INSERT INTO chunks (org_id, kb_id, document_id, version_id, chunk_order, text)
    VALUES ($1, $2, $3, $4, $5, 'Synthetic text') RETURNING id
"""
CONFIG = """
    INSERT INTO embedding_configs
        (provider, model, dimension, distance, preprocessing_version, config_hash)
    VALUES ('test', 'synthetic', $1, 'cosine', 'v1', $2) RETURNING id
"""
EMBEDDING = """
    INSERT INTO chunk_embeddings (org_id, kb_id, chunk_id, embedding_config_id, embedding)
    VALUES ($1, $2, $3, $4, $5::text::vector)
"""


class SchemaCases:
    async def _reject(self, error, statement, *args):
        # Roll back the failed statement without aborting the outer test transaction.
        with self.assertRaises(error):
            async with self.conn.transaction():
                await self.conn.execute(statement, *args)
                await self.conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

    async def _scopes(self):
        org = await self.conn.fetchval(ORG, "org-a")
        other = await self.conn.fetchval(ORG, "org-b")
        kb = await self.conn.fetchval(KB, org, "shared")
        sibling = await self.conn.fetchval(KB, org, "sibling")
        # The same public ID is valid in another organization.
        remote = await self.conn.fetchval(KB, other, "shared")
        return (org, kb), [(org, sibling), (other, remote)]

    async def test_scoped_document_and_version_references(self):
        scope, unrelated = await self._scopes()
        org, kb = scope
        other_org, _ = unrelated[1]
        await self._reject(asyncpg.ForeignKeyViolationError, DOC, other_org, kb, "bad.txt")
        doc = await self.conn.fetchval(DOC, org, kb, "a.txt")
        version = await self.conn.fetchval(VERSION, org, kb, doc, 1, "a/v1")
        for wrong_scope in unrelated:
            with self.subTest(scope=wrong_scope):
                await self._reject(asyncpg.ForeignKeyViolationError, VERSION, *wrong_scope, doc, 2, "a/v2")
                await self._reject(asyncpg.ForeignKeyViolationError, CHUNK, *wrong_scope, doc, version, 1)

    async def test_version_must_belong_to_document(self):
        scope, _ = await self._scopes()
        first = await self.conn.fetchval(DOC, *scope, "a.txt")
        second = await self.conn.fetchval(DOC, *scope, "b.txt")
        version = await self.conn.fetchval(VERSION, *scope, first, 1, "a/v1")
        activate = "UPDATE documents SET active_version_id = $1 WHERE id = $2"
        await self._reject(asyncpg.ForeignKeyViolationError, activate, version, second)
        await self._reject(asyncpg.ForeignKeyViolationError, CHUNK, *scope, second, version, 1)
        await self.conn.execute(activate, version, first)
        await self.conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        self.assertEqual(
            await self.conn.fetchval("SELECT active_version_id FROM documents WHERE id = $1", first),
            version,
        )

    async def test_unique_scope_and_sequence_keys(self):
        scope, _ = await self._scopes()
        duplicate = asyncpg.UniqueViolationError
        await self._reject(duplicate, ORG, "org-a")
        await self._reject(duplicate, KB, scope[0], "shared")
        doc = await self.conn.fetchval(DOC, *scope, "a.txt")
        await self._reject(asyncpg.CheckViolationError, VERSION, *scope, doc, 0, "a/v0")
        version = await self.conn.fetchval(VERSION, *scope, doc, 1, "a/v1")
        await self._reject(duplicate, VERSION, *scope, doc, 1, "a/duplicate")
        await self._reject(asyncpg.CheckViolationError, CHUNK, *scope, doc, version, 0)
        await self.conn.execute(CHUNK, *scope, doc, version, 1)
        await self._reject(duplicate, CHUNK, *scope, doc, version, 1)
        newer = await self.conn.fetchval(VERSION, *scope, doc, 2, "a/v2")
        await self.conn.execute(CHUNK, *scope, doc, newer, 1)

    async def test_scoped_embeddings_and_fixed_dimension(self):
        scope, unrelated = await self._scopes()
        doc = await self.conn.fetchval(DOC, *scope, "a.txt")
        version = await self.conn.fetchval(VERSION, *scope, doc, 1, "a/v1")
        chunk = await self.conn.fetchval(CHUNK, *scope, doc, version, 1)
        await self._reject(asyncpg.CheckViolationError, CONFIG, 1536, "wrong-size")
        config = await self.conn.fetchval(CONFIG, 1024, "config-a")
        await self._reject(asyncpg.UniqueViolationError, CONFIG, 1024, "config-a")
        activate = "UPDATE knowledge_bases SET active_embedding_config_id = $1 WHERE id = $2"
        missing = uuid4()
        await self._reject(asyncpg.ForeignKeyViolationError, activate, missing, scope[1])
        await self.conn.execute(activate, config, scope[1])
        vector = "[" + ",".join(["1"] * 1024) + "]"
        await self._reject(asyncpg.ForeignKeyViolationError, EMBEDDING, *scope, chunk, missing, vector)
        for wrong_scope in unrelated:
            with self.subTest(scope=wrong_scope):
                await self._reject(
                    asyncpg.ForeignKeyViolationError, EMBEDDING, *wrong_scope, chunk, config, vector
                )
        await self._reject(asyncpg.DataError, EMBEDDING, *scope, chunk, config, "[1,2,3]")
        await self.conn.execute(EMBEDDING, *scope, chunk, config, vector)
        await self._reject(asyncpg.UniqueViolationError, EMBEDDING, *scope, chunk, config, vector)
        self.assertEqual(
            await self.conn.fetchval(
                "SELECT vector_dims(embedding) FROM chunk_embeddings WHERE chunk_id = $1", chunk
            ),
            1024,
        )
