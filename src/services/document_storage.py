"""Immutable source objects under server-generated organization and KB keys."""
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Protocol

KEY = re.compile(r"[0-9a-f]{32}/[0-9a-f]{32}/[0-9a-f]{32}\.(txt|pdf)")


def check_key(key):
    if not KEY.fullmatch(key):
        raise ValueError("Invalid storage key")


class DocumentStorage(Protocol):
    def put(self, key: str, source: BinaryIO, *, size: int, mime: str, checksum: str): ...
    def open(self, key: str): ...
    def delete(self, key: str): ...


class LocalDocumentStorage:
    def __init__(self, root):
        self.root = Path(os.path.abspath(root))

    def path(self, key):
        check_key(key)
        path = self.root / key
        # Reject links/junctions through the complete path, including the configured root.
        for part in (*reversed(path.parents), path):
            try:
                info = part.lstat()
            except FileNotFoundError:
                break
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError("Unsafe storage path")
        return path

    def put(self, key, source, *, size, mime, checksum):
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path(key)
        staged = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with staged:
                source.seek(0)
                shutil.copyfileobj(source, staged, length=1024 * 1024)
                staged.flush()
                os.fsync(staged.fileno())
            # The link publishes complete bytes and refuses an existing key.
            os.link(staged.name, path)
        finally:
            Path(staged.name).unlink(missing_ok=True)

    @contextmanager
    def open(self, key):
        with self.path(key).open("rb") as source:
            yield source

    def delete(self, key):
        self.path(key).unlink(missing_ok=True)


class S3DocumentStorage:
    def __init__(self, client, bucket):
        self.client, self.bucket = client, bucket

    def put(self, key, source, *, size, mime, checksum):
        check_key(key)
        source.seek(0)
        self.client.put_object(Bucket=self.bucket, Key=key, Body=source, ContentLength=size,
                               ContentType=mime, Metadata={"sha256": checksum}, IfNoneMatch="*")

    @contextmanager
    def open(self, key):
        check_key(key)
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        try:
            yield body
        finally:
            body.close()

    def delete(self, key):
        check_key(key)
        self.client.delete_object(Bucket=self.bucket, Key=key)


def document_storage(settings):
    if settings.STORAGE_BACKEND == "LOCAL":
        return LocalDocumentStorage(settings.STORAGE_LOCAL_ROOT)
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3", endpoint_url=settings.S3_ENDPOINT_URL, region_name=settings.S3_REGION,
        config=Config(connect_timeout=5, read_timeout=30, retries={"total_max_attempts": 1},
                      s3={"addressing_style": "path"}),
    )
    return S3DocumentStorage(client, settings.S3_BUCKET)
