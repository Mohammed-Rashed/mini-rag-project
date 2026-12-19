"""Validate bounded uploads before publishing immutable source bytes."""
import codecs
import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import PureWindowsPath

import fitz
from fastapi import HTTPException

BLOCK_SIZE = 64 * 1024
TYPES = {".txt": "text/plain", ".pdf": "application/pdf"}


@dataclass
class ValidatedUpload:
    source: object
    name: str
    mime: str
    size: int
    checksum: str
    extension: str


def validate_pdf(source):
    source.seek(0)
    data = source.read()
    if not data.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="invalid_file")
    try:
        with fitz.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or pdf.is_repaired or not pdf.page_count or pdf.metadata.get("encryption"):
                raise HTTPException(status_code=422, detail="invalid_file")
            has_text = False
            for page in pdf:
                has_text = bool(page.get_text().strip()) or has_text
            if not has_text:
                raise HTTPException(status_code=422, detail="ocr_required")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="invalid_file") from None


def prepare_upload(file, settings):
    # Only the basename is display metadata. Storage keys never use user names.
    name = PureWindowsPath(file.filename or "").name
    extension = PureWindowsPath(name).suffix.lower()
    if not name or len(name) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise HTTPException(status_code=422, detail="invalid_filename")
    mime = TYPES.get(extension)
    if mime is None or file.content_type != mime or mime not in settings.File_ALLOWED_TYPES:
        raise HTTPException(status_code=415, detail="unsupported_file_type")
    size, checksum = 0, hashlib.sha256()
    source = tempfile.TemporaryFile()
    decoder = codecs.getincrementaldecoder("utf-8")() if extension == ".txt" else None
    has_text = False
    try:
        file.file.seek(0)
        while block := file.file.read(BLOCK_SIZE):
            size += len(block)
            if size > settings.File_MAX_SIZE * 1024 * 1024:
                raise HTTPException(status_code=413, detail="file_too_large")
            source.write(block)
            checksum.update(block)
            if decoder:
                text = decoder.decode(block)
                if any(ord(char) < 32 and char not in "\t\r\n" for char in text):
                    raise HTTPException(status_code=422, detail="invalid_file")
                has_text = bool(text.strip()) or has_text
        if decoder:
            decoder.decode(b"", final=True)
            source.seek(0)
            if source.read(5) == b"%PDF-":
                raise HTTPException(status_code=422, detail="invalid_file")
            if not has_text:
                raise HTTPException(status_code=422, detail="invalid_file")
        else:
            validate_pdf(source)
        source.seek(0)
        return ValidatedUpload(source, name, mime, size, checksum.hexdigest(), extension)
    except UnicodeError:
        source.close()
        raise HTTPException(status_code=422, detail="invalid_file") from None
    except BaseException:
        source.close()
        raise
