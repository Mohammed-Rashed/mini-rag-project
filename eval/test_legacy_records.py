import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from bson import ObjectId

from services.legacy_records import InvalidRecord, asset_rows, chunk_row, legacy_id, project_row


class LegacyRecordTests(unittest.TestCase):
    def setUp(self):
        self.source = "mongodb:synthetic"
        self.record = {"_id": ObjectId(), "project_id": "Library"}
        self.project = project_row(self.source, self.record)
        files = Mock()
        files.inspect.return_value = "a" * 64
        self.asset, self.version = asset_rows(self.source, {
            "_id": ObjectId(), "asset_type": "file", "asset_name": "stored.pdf",
            "asset_original_name": "المكتبة.pdf", "asset_pushed_at": "2025-01-01T02:00:00+02:00",
        }, self.project, files)
        self.assets = {(self.project.target_id, "stored.pdf"): self.version}

    def test_repeatable_id_and_normalized_timestamp(self):
        key = str(self.record["_id"]).upper()
        second = project_row(self.source, dict(self.record, _id=key))
        self.assertEqual(second, self.project)
        self.assertEqual(second.checksum, self.project.checksum)
        self.assertNotEqual(self.project.target_id, project_row("another", self.record).target_id)
        self.assertNotEqual(self.asset.target_id, self.version.target_id)
        self.assertEqual(self.version.values["document_id"], self.asset.target_id)
        self.assertEqual(self.asset.values["created_at"], datetime(2025, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.asset.values["name"], "المكتبة.pdf")
        with self.assertRaises(InvalidRecord):
            legacy_id(None)

    def test_metadata_integrity_and_untrusted_paths(self):
        data = {"source": r"C:\files\projects\Library\stored.pdf", "page": 2,
                "org_id": "wrong", "score": 1.0, "title": "Library"}
        record = {"_id": ObjectId(), "chunk_text": "الحمد لله", "chunk_order": 7, "chunk_metadata": data}
        result = chunk_row(self.source, record, self.project, self.assets)
        self.assertEqual(result.values["chunk_metadata"], {"source": "stored.pdf", "page": 2, "title": "Library"})
        self.assertEqual(result.values["chunk_order"], 7)
        self.assertEqual(result.values["version_id"], self.version.target_id)
        self.assertIn("org_id", data)
        for change in ({"source": "../stored.pdf"}, {"source": "projects/Other/stored.pdf"},
                       {"source": "missing.pdf"}, {"page": -1}, {"value": float("inf")}):
            with self.subTest(change=change), self.assertRaises(InvalidRecord):
                chunk_row(self.source, dict(record, chunk_metadata={**data, **change}), self.project, self.assets)
