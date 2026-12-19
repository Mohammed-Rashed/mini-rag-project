"""Read legacy uploads and publish verified copies without replacing existing files."""
import codecs
import hashlib
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from typing import Optional

import fitz


class LegacyFileError(ValueError):
    """Only a short reason code is safe to include in a migration report."""


@contextmanager
def _file_errors():
    try:
        yield
    except FileNotFoundError:
        raise LegacyFileError("missing_file") from None
    except OSError:
        raise LegacyFileError("file_io_error") from None


def _check_path(path: Path) -> None:
    # Check every component, including a dangling link or a Windows junction.
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        valid = stat.S_ISREG if part == path else stat.S_ISDIR
        if (not valid(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise LegacyFileError("unsafe_path")


def _check_pdf(path: Path) -> None:
    try:
        with fitz.open(str(path)) as pdf:
            if (not pdf.is_pdf or pdf.needs_pass or pdf.is_repaired or not pdf.page_count
                    or pdf.metadata.get("encryption")):
                raise LegacyFileError("corrupt_file")
            for page in pdf:
                page.get_text()
    except (RuntimeError, ValueError):
        raise LegacyFileError("corrupt_file") from None


def _digest(path: Path, *, validate_text=False, output=None) -> str:
    digest = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8")() if validate_text else None
    has_text = False
    try:
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
                if decoder:
                    text = decoder.decode(block)
                    has_text = has_text or bool(text.strip())
                if output:
                    output.write(block)
        if decoder:
            decoder.decode(b"", final=True)
            if not has_text:
                raise LegacyFileError("corrupt_file")
    except UnicodeDecodeError:
        raise LegacyFileError("corrupt_file") from None
    return digest.hexdigest()


class LegacyFiles:
    def __init__(self, source_root: Path, target_root: Path):
        self.source_root = Path(os.path.abspath(source_root))
        self.target_root = Path(os.path.abspath(target_root))
        if self.source_root == self.target_root:
            raise LegacyFileError("unsafe_path")

    @staticmethod
    def _path(root: Path, project_id: str, file_id: str) -> Path:
        if (not isinstance(project_id, str) or not project_id.isalnum()
                or not isinstance(file_id, str) or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", file_id)
                or PureWindowsPath(project_id).is_reserved() or PureWindowsPath(file_id).is_reserved()):
            raise LegacyFileError("unsafe_path")
        path = root / project_id / file_id
        if path.suffix.lower() not in (".txt", ".pdf"):
            raise LegacyFileError("unsupported_file")
        _check_path(path)
        return path

    def inspect(self, project_id: str, file_id: str, expected_size: Optional[int] = None) -> str:
        with _file_errors():
            path = self._path(self.source_root, project_id, file_id)
            size = path.stat().st_size
            if expected_size is not None and size != expected_size:
                raise LegacyFileError("size_mismatch")
            if path.suffix.lower() == ".pdf":
                _check_pdf(path)
                return _digest(path)
            return _digest(path, validate_text=True)

    def target_checksum(self, project_id: str, file_id: str) -> Optional[str]:
        with _file_errors():
            path = self._path(self.target_root, project_id, file_id)
            try:
                return _digest(path)
            except FileNotFoundError:
                return None

    def copy(self, project_id: str, file_id: str, checksum: str) -> bool:
        if self.inspect(project_id, file_id) != checksum:
            raise LegacyFileError("checksum_mismatch")
        with _file_errors():
            source = self._path(self.source_root, project_id, file_id)
            target = self._path(self.target_root, project_id, file_id)
            existing = self.target_checksum(project_id, file_id)
            if existing is None:
                target.parent.mkdir(parents=True, exist_ok=True)
                _check_path(target)
                staged = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
                try:
                    with staged:
                        if _digest(source, output=staged) != checksum:
                            raise LegacyFileError("checksum_mismatch")
                        staged.flush()
                        os.fsync(staged.fileno())
                    # A same-directory link publishes all bytes at once and never
                    # replaces a destination created by a concurrent migration.
                    try:
                        os.link(staged.name, target)
                        return True
                    except FileExistsError:
                        existing = self.target_checksum(project_id, file_id)
                finally:
                    Path(staged.name).unlink()
            if existing != checksum:
                raise LegacyFileError("target_conflict")
            return False
