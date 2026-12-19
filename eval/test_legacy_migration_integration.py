"""Run with MR08_INTEGRATION=1 against disposable MongoDB and PostgreSQL containers."""
import hashlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from unittest.mock import patch
from uuid import uuid4

import fitz
from bson import ObjectId
from pymongo import MongoClient
from sqlalchemy.exc import SQLAlchemyError

from postgres_fixture import ROOT, PostgresFixture, docker
from repositories.legacy_migration_repository import LegacyMigrationRepository
from scripts.migrate_legacy_data import main


class MigrationFixture(PostgresFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = docker("compose", "-f", str(ROOT / "docker/docker-compose.yml"),
                       "config", "--images", "mongodb")
        container = docker("run", "--rm", "-d", "--pull=never", "--tmpfs", "/data/db",
                           "-p", "127.0.0.1::27017", image)
        cls.addClassCleanup(docker, "stop", container)
        address = docker("port", container, "27017")
        if not address.startswith("127.0.0.1:"):
            raise RuntimeError("Expected a loopback-only test database")
        cls.mongo_url = f"mongodb://{address}"
        cls.mongo = MongoClient(cls.mongo_url, serverSelectionTimeoutMS=30000)
        cls.addClassCleanup(cls.mongo.close)
        cls.mongo.admin.command("ping")

    def setUp(self):
        # PostgresFixture.sql executes exclusively inside this class's temporary container.
        self.sql("TRUNCATE legacy_id_map, knowledge_bases CASCADE")
        self.db = self.mongo["mr08_" + uuid4().hex]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.target = self.root / "target"
        self.env = {}

    def seed(self, project, *, pdf=False):
        owner = self.db.projects.insert_one({"project_id": project}).inserted_id
        suffix = ".pdf" if pdf else ".txt"
        key = uuid4().hex + suffix
        path = self.source / project / key
        path.parent.mkdir()
        text = f"Hours for {project}"
        if pdf:
            with fitz.open() as doc:
                doc.new_page()
                doc.new_page().insert_text((72, 72), text)
                doc.save(str(path))
        else:
            path.write_text(text, encoding="utf-8")
        self.db.assets.insert_one({
            "asset_project_id": owner, "asset_type": "file", "asset_name": key,
            "asset_original_name": project + suffix, "asset_size": path.stat().st_size,
            "asset_pushed_at": datetime(2025, 1, 2, tzinfo=timezone.utc),
        })
        source = f"assets/files/projects/{project}/{key}"
        metadata = {"source": source}
        if pdf:
            metadata = {"source": str(PureWindowsPath(source)), "page": 1}
        self.db.chunks.insert_one({
            "chunk_project_id": owner, "chunk_order": 1,
            "chunk_text": text, "chunk_metadata": metadata,
        })
        return path

    def source_snapshot(self):
        documents = {name: list(self.db[name].find().sort("_id", 1))
                     for name in self.db.list_collection_names()}
        files = {path: path.read_bytes() for path in self.source.rglob("*") if path.is_file()}
        return documents, files

    def invoke(self, mode, *options, expected=0):
        report = self.root / f"{uuid4().hex}.json"
        args = [mode, "--files-root", str(self.source), "--target-root", str(self.target),
                "--batch-size", "1", "--report", str(report), *options]
        before = self.source_snapshot()
        with patch.dict(os.environ, {
            "MONGO_URL": self.mongo_url, "MONGO_DB_NAME": self.db.name,
            "DATABASE_URL": self.app_url, **self.env,
        }, clear=True), patch("sys.stderr", new_callable=io.StringIO):
            try:
                code = main(args)
            except SystemExit as error:
                if expected != 2:
                    raise
                code = error.code
        self.assertEqual(self.source_snapshot(), before)
        self.assertEqual(code, expected, mode)
        if expected != 2:
            result = json.loads(report.read_text(encoding="utf-8"))
            self.assertIsInstance(result["counts"], dict)
            self.assertIsInstance(result["errors"], list)
            self.assertEqual(bool(result["errors"]), expected == 1)
            return result

    def counts(self):
        return self.sql("""
            SELECT (SELECT count(*) FROM knowledge_bases), (SELECT count(*) FROM documents),
                   (SELECT count(*) FROM document_versions), (SELECT count(*) FROM chunks),
                   (SELECT count(*) FROM legacy_id_map), (SELECT count(*) FROM chunk_embeddings)
        """)


@unittest.skipUnless(os.getenv("MR08_INTEGRATION") == "1", "requires local Docker images")
class LegacyMigrationTests(MigrationFixture, unittest.TestCase):
    def test_preview_confirmed_import_resume_and_validation(self):
        files = [self.seed("Alpha"), self.seed("Beta", pdf=True)]
        preview = self.invoke("--dry-run")
        for mode in ("--import-metadata", "--import-files"):
            self.invoke(mode, expected=2)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.counts(), "0|0|0|0|0|0")
        self.assertEqual(len(preview["mappings"]), 8)
        self.invoke("--import-metadata", "--confirm-import")
        self.assertEqual(self.counts(), "2|2|2|2|8|0")
        self.invoke("--import-files", "--confirm-import")
        for mode in ("--import-metadata", "--import-files"):
            self.invoke(mode, "--confirm-import", "--resume")
        self.invoke("--validate")
        self.assertEqual(self.counts(), "2|2|2|2|8|0")
        saved = self.sql("""
            SELECT source_entity, legacy_id, target_uuid, checksum FROM legacy_id_map
        """)
        keys = ("source_entity", "legacy_id", "target_uuid", "checksum")
        self.assertCountEqual(saved.splitlines(), [
            "|".join(row[key] for key in keys) for row in preview["mappings"]
        ])
        rows = self.sql("""
            SELECT k.public_id, d.name, d.checksum, v.checksum, v.storage_key,
                   c.metadata->>'source', c.metadata->>'page', c.chunk_order, c.text
            FROM knowledge_bases k JOIN organizations o ON o.id = k.org_id
            JOIN documents d ON d.kb_id = k.id
            JOIN document_versions v ON v.document_id = d.id
            JOIN chunks c ON c.version_id = v.id
            WHERE o.slug = 'legacy' AND k.active_embedding_config_id IS NULL
              AND d.active_version_id IS NULL AND d.status <> 'READY' AND v.state <> 'READY'
            ORDER BY k.public_id
        """).splitlines()
        self.assertEqual(len(rows), 2)
        for row, path in zip(rows, files):
            project = path.parent.name
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            public, name, doc_hash, version_hash, key, source, page, order, text = row.split("|")
            self.assertEqual((public, name), (project, project + path.suffix))
            self.assertEqual((doc_hash, version_hash), (checksum, checksum))
            self.assertEqual((PureWindowsPath(key).name, PureWindowsPath(source).name), (path.name,) * 2)
            self.assertEqual((page, order, text), ("1" if project == "Beta" else "", "1", f"Hours for {project}"))
            self.assertEqual((self.target / project / path.name).read_bytes(), path.read_bytes())

        copied = self.target / "Alpha" / files[0].name
        copied.write_bytes(b"changed target")
        self.invoke("--validate", expected=1)
        self.assertEqual(copied.read_bytes(), b"changed target")

    def test_missing_file_and_orphan_do_not_block_valid_records(self):
        valid = self.seed("Valid")
        missing = self.seed("Missing")
        original = missing.read_bytes()
        missing.unlink()
        orphan = self.db.assets.insert_one({
            "asset_project_id": ObjectId(), "asset_type": "file", "asset_name": "orphan.txt",
        }).inserted_id
        self.invoke("--dry-run", expected=1)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.counts(), "0|0|0|0|0|0")
        self.invoke("--import-metadata", "--confirm-import", expected=1)
        self.invoke("--import-files", "--confirm-import", expected=1)
        self.assertEqual((self.target / "Valid" / valid.name).read_bytes(), valid.read_bytes())
        self.assertFalse((self.target / "Missing" / missing.name).exists())
        self.assertEqual(self.sql("SELECT name FROM documents"), "Valid.txt")

        # Repair only this synthetic source, then resume without duplicating the valid batch.
        missing.write_bytes(original)
        self.db.assets.delete_one({"_id": orphan})
        for mode in ("--import-metadata", "--import-files"):
            self.invoke(mode, "--confirm-import", "--resume")
        self.invoke("--validate")
        self.assertEqual(self.counts(), "2|2|2|2|8|0")
        self.assertEqual((self.target / "Missing" / missing.name).read_bytes(), original)

    def test_duplicate_normalized_ids_are_quarantined_before_linking(self):
        self.seed("One")
        key = self.db.projects.find_one()["_id"]
        # MongoDB accepts the same ObjectId as a string under a distinct _id.
        self.db.projects.insert_one({"_id": str(key), "project_id": "Other"})
        self.seed("Good")
        preview = self.invoke("--dry-run", expected=1)
        self.assertIn("duplicate_id", [item["code"] for item in preview["errors"]])
        self.invoke("--import-metadata", "--confirm-import", expected=1)
        self.assertEqual(self.sql("SELECT public_id FROM knowledge_bases"), "Good")
        self.assertEqual(self.counts(), "1|1|1|1|4|0")

    def test_project_selection_and_changed_source_or_target(self):
        self.seed("Alpha")
        self.seed("Beta")
        opts = ("--project-id", "Alpha")
        preview = self.invoke("--dry-run", "--source-only", *opts)
        self.assertFalse(preview["target_checked"])
        self.assertEqual(len(preview["mappings"]), 4)
        self.assertNotIn("Hours for Alpha", json.dumps(preview))
        self.invoke("--import-metadata", "--confirm-import", *opts)
        self.invoke("--import-files", "--confirm-import", *opts)
        self.assertEqual(self.counts(), "1|1|1|1|4|0")
        self.assertFalse((self.target / "Beta").exists())
        self.invoke("--validate", *opts)
        self.db.chunks.update_one({"chunk_text": "Hours for Alpha"}, {"$set": {"chunk_text": "changed"}})
        changed = self.invoke("--import-metadata", "--confirm-import", "--resume", *opts, expected=1)
        self.assertIn("source_changed", [item["code"] for item in changed["errors"]])
        self.assertEqual(self.sql("SELECT text FROM chunks"), "Hours for Alpha")
        self.db.chunks.update_one({"chunk_text": "changed"}, {"$set": {"chunk_text": "Hours for Alpha"}})
        self.sql("UPDATE chunks SET text='changed target'")
        drift = self.invoke("--validate", *opts, expected=1)
        self.assertIn("target_changed", [item["code"] for item in drift["errors"]])
        self.assertEqual(self.sql("SELECT text FROM chunks"), "changed target")

    def test_interruption_reports_committed_progress_and_resumes(self):
        self.seed("Alpha")
        self.seed("Beta")
        original = LegacyMigrationRepository.reconcile

        async def interrupt(repo, groups, **kwargs):
            if groups[0][0].entity == "asset":
                raise SQLAlchemyError("private connection credentials")
            return await original(repo, groups, **kwargs)

        with patch.object(LegacyMigrationRepository, "reconcile", interrupt):
            partial = self.invoke("--import-metadata", "--confirm-import", expected=1)
        self.assertNotIn("private connection credentials", json.dumps(partial))
        self.assertEqual(partial["counts"]["inserted"], {"project": 2})
        self.assertEqual(self.counts(), "2|0|0|0|2|0")
        resumed = self.invoke("--import-metadata", "--confirm-import", "--resume")
        self.assertEqual(resumed["counts"]["matched"], {"project": 2})
        self.assertEqual(self.counts(), "2|2|2|2|8|0")
        self.invoke("--validate", expected=1)  # Metadata is present, but files are still absent.
        self.invoke("--import-files", "--confirm-import", "--resume")
        self.invoke("--validate")
