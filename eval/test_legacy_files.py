"""MR-08 file adapter checks use only temporary synthetic data."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

from services.legacy_files import LegacyFileError, LegacyFiles


class LegacyFilesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "projects"
        self.target = self.source / "pg_legacy"
        self.files = LegacyFiles(self.source, self.target)
        self.project = self.source / "Demo1"
        self.project.mkdir(parents=True)
        self.path = self.project / "a.txt"
        self.path.write_bytes(b"Synthetic library hours")

    def test_inspection_is_read_only_and_decodes_split_utf8(self):
        data = b"a" * (1024 * 1024 - 1) + "مرحبا".encode()
        self.path.write_bytes(data)
        self.assertEqual(self.files.inspect("Demo1", "a.txt", len(data)), hashlib.sha256(data).hexdigest())
        self.assertIsNone(self.files.target_checksum("Demo1", "a.txt"))
        self.assertFalse(self.target.exists())
        self.assertEqual(self.path.read_bytes(), data)

    def test_pdf_rejects_corruption_and_encryption(self):
        path = self.project / "9df01534579845e0960426a030de9387.PDF"
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72, 72), "Synthetic")
            path.write_bytes(pdf.tobytes())
            self.assertEqual(self.files.inspect("Demo1", path.name), hashlib.sha256(path.read_bytes()).hexdigest())
            encrypted = pdf.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="example")
        for data in (encrypted, b"invalid pdf", b""):
            path.write_bytes(data)
            with self.assertRaisesRegex(LegacyFileError, "^corrupt_file$"):
                self.files.inspect("Demo1", path.name)

    def test_invalid_source_reports_safe_codes(self):
        for name, code in (("missing.txt", "missing_file"), ("missing.pdf", "missing_file"),
                           ("a.csv", "unsupported_file")):
            with self.assertRaisesRegex(LegacyFileError, "^" + code + "$"):
                self.files.inspect("Demo1", name)
        with self.assertRaisesRegex(LegacyFileError, "^size_mismatch$"):
            self.files.inspect("Demo1", "a.txt", 0)
        for data in (b"", b"  \n", b"secret\xff", b"truncated\xc2"):
            self.path.write_bytes(data)
            with self.assertRaisesRegex(LegacyFileError, "^corrupt_file$"):
                self.files.inspect("Demo1", "a.txt")

    def test_rejects_paths_and_special_names(self):
        for project in ("..", "a/b", "/tmp", "a\\b", "CON"):
            with self.assertRaisesRegex(LegacyFileError, "^unsafe_path$"):
                self.files.inspect(project, "a.txt")
        for name in ("../a.txt", "/a.txt", r"C:\a.txt", r"..\a.txt", "NUL.txt", "a.txt:other.txt"):
            with self.assertRaisesRegex(LegacyFileError, "^unsafe_path$"):
                self.files.inspect("Demo1", name)
        self.assertFalse(self.target.exists())

    def test_copy_resume_and_conflict_preserve_existing_files(self):
        data = self.path.read_bytes()
        checksum = self.files.inspect("Demo1", "a.txt")
        self.assertTrue(self.files.copy("Demo1", "a.txt", checksum))
        target = self.target / "Demo1" / "a.txt"
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(target.samefile(self.path))
        self.assertEqual(self.files.target_checksum("Demo1", "a.txt"), checksum)
        self.assertFalse(self.files.copy("Demo1", "a.txt", checksum))
        target.write_bytes(b"different")
        with self.assertRaisesRegex(LegacyFileError, "^target_conflict$"):
            self.files.copy("Demo1", "a.txt", checksum)
        self.assertEqual(target.read_bytes(), b"different")
        self.assertEqual(self.path.read_bytes(), data)

    def test_source_change_blocks_new_and_resumed_copies(self):
        checksum = self.files.inspect("Demo1", "a.txt")
        self.path.write_bytes(b"changed")
        with self.assertRaisesRegex(LegacyFileError, "^checksum_mismatch$"):
            self.files.copy("Demo1", "a.txt", checksum)
        self.assertFalse(self.target.exists())
        current = self.files.inspect("Demo1", "a.txt")
        self.files.copy("Demo1", "a.txt", current)
        self.path.write_bytes(b"changed again")
        with self.assertRaisesRegex(LegacyFileError, "^checksum_mismatch$"):
            self.files.copy("Demo1", "a.txt", current)
        self.assertEqual(self.files.target_checksum("Demo1", "a.txt"), current)

    def test_atomic_publish_does_not_clobber_a_concurrent_writer(self):
        checksum = self.files.inspect("Demo1", "a.txt")
        target = self.target / "Demo1" / "a.txt"

        def concurrent_write(staged, destination):
            self.assertEqual(Path(staged).read_bytes(), self.path.read_bytes())
            self.assertFalse(target.exists())
            destination.write_bytes(b"concurrent")
            raise FileExistsError()

        with patch("services.legacy_files.os.link", side_effect=concurrent_write):
            with self.assertRaisesRegex(LegacyFileError, "^target_conflict$"):
                self.files.copy("Demo1", "a.txt", checksum)
        self.assertEqual(target.read_bytes(), b"concurrent")
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_source_and_target_symlinks_are_rejected(self):
        checksum = self.files.inspect("Demo1", "a.txt")
        (self.project / "link.txt").symlink_to(self.path)
        with self.assertRaisesRegex(LegacyFileError, "^unsafe_path$"):
            self.files.inspect("Demo1", "link.txt")
        self.target.symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(LegacyFileError, "^unsafe_path$"):
            self.files.copy("Demo1", "a.txt", checksum)
        self.target.unlink()
        self.target.mkdir()
        parent = self.target / "Demo1"
        parent.symlink_to(self.project, target_is_directory=True)
        with self.assertRaisesRegex(LegacyFileError, "^unsafe_path$"):
            self.files.copy("Demo1", "a.txt", checksum)
        parent.unlink()
        parent.mkdir()
        (parent / "a.txt").symlink_to(self.project / "missing.txt")
        with self.assertRaisesRegex(LegacyFileError, "^unsafe_path$"):
            self.files.copy("Demo1", "a.txt", checksum)
        self.assertFalse((self.project / "missing.txt").exists())
