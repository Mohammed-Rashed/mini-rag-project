"""Local parsing checks with synthetic documents and no application credentials."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz
from langchain_core.documents import Document

from controller import ProcessController


class ParsingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        with patch("controller.BaseController.get_settings"):
            self.processor = ProcessController("Demo1")
        self.processor.project_path = self.root

    def test_utf8_text_split_preserves_order_and_overlap(self):
        path = self.root / "sample.TXT"
        path.write_text("أبجدabcdefgh", encoding="utf-8")
        documents = self.processor.get_file_content(path.name)
        self.assertIsInstance(documents[0], Document)
        chunks = self.processor.process_file_content(documents, path.name, chunk_size=6, chunk_overlap=2)
        self.assertEqual([part.page_content for part in chunks], ["أبجدab", "abcdef", "efgh"])
        for part in chunks:
            self.assertIsInstance(part, Document)
            self.assertEqual(part.metadata, {"source": str(path)})

    def test_pdf_preserves_source_and_zero_based_pages(self):
        path = self.root / "sample.pdf"
        with fitz.open() as pdf:
            pdf.set_metadata({"title": "Hours"})
            for text in ("Friday", "", "Saturday"):
                page = pdf.new_page()
                if text:
                    page.insert_text((72, 72), text)
            pdf.save(str(path))

        documents = self.processor.get_file_content(path.name)
        chunks = self.processor.process_file_content(documents, path.name)
        self.assertEqual([part.page_content for part in chunks], ["Friday", "Saturday"])
        self.assertEqual([part.metadata["page"] for part in chunks], [0, 2])
        for part in chunks:
            self.assertEqual(part.metadata["source"], str(path))
            self.assertEqual(part.metadata["total_pages"], 3)
            self.assertEqual(part.metadata["title"], "Hours")

    def test_untrusted_metadata_cannot_supply_ids_or_citation_locations(self):
        forged = {
            "org_id": "x", "kb_id": "x", "document_id": "x", "version_id": "x",
            "chunk_id": "x", "chunk_order": 23, "file_name": "wrong.pdf",
            "source": "wrong.pdf", "file_path": "wrong.pdf", "page": 45, "total_pages": 90,
        }
        document = Document(page_content="Friday", metadata={**forged, "title": "Hours"})
        chunk, = self.processor.process_file_content([document], "actual.pdf")
        path = str(self.root / "actual.pdf")
        self.assertEqual(chunk.metadata, {
            "source": path, "file_path": path, "page": 0, "total_pages": 1, "title": "Hours",
        })
        self.assertEqual(document.metadata["source"], "wrong.pdf")
        text, = self.processor.process_file_content([document], "actual.txt")
        self.assertEqual(text.metadata, {"source": str(self.root / "actual.txt")})

    def test_missing_unsupported_and_unreadable_files(self):
        (self.root / "unsupported.csv").write_bytes(b"one,two")
        (self.root / "broken.txt").write_bytes(b"\xff")
        (self.root / "broken.pdf").write_bytes(b"invalid PDF")
        for name in ("missing.txt", "unsupported.csv", "broken.txt", "broken.pdf"):
            with self.subTest(name=name):
                self.assertIsNone(self.processor.get_file_content(name))

    def test_empty_content_and_invalid_chunk_settings_yield_no_chunks(self):
        split = self.processor.process_file_content
        self.assertEqual(split([Document(page_content="  ")], "empty.txt"), [])
        for size, overlap in ((0, 0), (3, 4), (3, -1), (None, 0), (3, None)):
            with self.subTest(size=size, overlap=overlap):
                self.assertEqual(split([Document(page_content="test")], "test.txt", size, overlap), [])
