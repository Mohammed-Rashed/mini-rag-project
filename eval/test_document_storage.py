"""Offline adapter contracts and upload validation."""
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from botocore.config import Config
from botocore.exceptions import ClientError
from types import SimpleNamespace
from uuid import uuid4

import boto3
import fitz
from botocore.stub import Stubber, ANY
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from services.document_storage import LocalDocumentStorage, S3DocumentStorage
from services.document_upload import prepare_upload


def upload(data, name="a.txt", mime="text/plain"):
    return UploadFile(io.BytesIO(data), filename=name, headers=Headers({"content-type": mime}))


SETTINGS = SimpleNamespace(File_ALLOWED_TYPES=["text/plain", "application/pdf"], File_MAX_SIZE=1)
KEY = f"{uuid4().hex}/{uuid4().hex}/{uuid4().hex}.txt"


class StorageTests(unittest.TestCase):
    def test_local_immutable_read_delete_and_safe_paths(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalDocumentStorage(root)
            fields = dict(size=5, mime="text/plain", checksum=hashlib.sha256(b"Hello").hexdigest())
            store.put(KEY, io.BytesIO(b"Hello"), **fields)
            with store.open(KEY) as source:
                self.assertEqual(source.read(), b"Hello")
            with self.assertRaises(FileExistsError):
                store.put(KEY, io.BytesIO(b"Other"), **fields)
            for key in ("../a.txt", "/etc/passwd", "x/y/z.txt", KEY + "/../a"):
                with self.assertRaises(ValueError):
                    store.open(key).__enter__()
            store.delete(KEY)
            self.assertFalse((Path(root) / KEY).exists())
            self.assertFalse(list(Path(root).rglob("tmp*")))

    def test_local_refuses_linked_root(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "target"
            target.mkdir()
            linked = Path(root) / "linked"
            linked.symlink_to(target, target_is_directory=True)
            with self.assertRaises(ValueError):
                LocalDocumentStorage(linked).put(KEY, io.BytesIO(b"Hi"), size=2, mime="text/plain", checksum="x")
            self.assertEqual(list(target.iterdir()), [])

    def test_s3_sdk_contract_with_conditional_write_and_read(self):
        client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="fake", aws_secret_access_key="fake")
        source = io.BytesIO(b"Hello")
        store = S3DocumentStorage(client, "fixture")
        with Stubber(client) as stub:
            stub.add_response("put_object", {}, {
                "Bucket":"fixture","Key":KEY,"Body":ANY,"ContentLength":5,"ContentType":"text/plain",
                "Metadata":{"sha256":"test"},"IfNoneMatch":"*",
            })
            stub.add_response("get_object", {"Body":source}, {"Bucket":"fixture","Key":KEY})
            stub.add_response("delete_object", {}, {"Bucket":"fixture","Key":KEY})
            store.put(KEY, io.BytesIO(b"Hello"), size=5, mime="text/plain", checksum="test")
            with store.open(KEY) as body:
                self.assertEqual(body.read(), b"Hello")
            self.assertTrue(source.closed)
            store.delete(KEY)
            stub.assert_no_pending_responses()

    def test_s3_adapter_over_local_http_with_real_sdk(self):
        objects = {}
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_PUT(self):
                if self.headers.get("If-None-Match") != "*" or self.path in objects:
                    self.send_response(412)
                    self.end_headers()
                    return
                objects[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()

            def do_GET(self):
                body = objects[self.path]
                self.send_response(200)
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_DELETE(self):
                objects.pop(self.path,None)
                self.send_response(204)
                self.end_headers()

        server=ThreadingHTTPServer(("127.0.0.1",0),Endpoint)
        worker=Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            client=boto3.client("s3",endpoint_url=f"http://127.0.0.1:{server.server_port}",
                region_name="us-east-1",aws_access_key_id="fake",aws_secret_access_key="fake",
                config=Config(retries={"total_max_attempts":1},s3={"addressing_style":"path"}))
            store=S3DocumentStorage(client,"fixture")
            store.put(KEY,io.BytesIO(b"Hello"),size=5,mime="text/plain",checksum="fixture")
            with store.open(KEY) as body:
                self.assertEqual(body.read(),b"Hello")
            with self.assertRaises(ClientError):
                store.put(KEY,io.BytesIO(b"Other"),size=5,mime="text/plain",checksum="fixture")
            self.assertEqual(objects["/fixture/"+KEY],b"Hello")
            store.delete(KEY)
            self.assertEqual(objects,{})
            client.close()
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_bounded_utf8_signature_mime_and_corruption_validation(self):
        valid = prepare_upload(upload("مكتبة الشركة".encode(), "../../safe.txt"), SETTINGS)
        try:
            self.assertEqual(valid.name, "safe.txt")
            self.assertEqual(valid.source.read(), "مكتبة الشركة".encode())
        finally:
            valid.source.close()
        for data, name, mime, status in (
            (b"bad", "bad.exe", "application/octet-stream", 415),
            (b"plain", "a.txt", "application/pdf", 415),
            (b"%PDF-fake", "a.pdf", "application/pdf", 422),
            (b"%PDF-fake", "a.txt", "text/plain", 422),
            (b"", "a.txt", "text/plain", 422), (b"   ", "a.txt", "text/plain", 422),
            (b"\xff", "a.txt", "text/plain", 422), (b"abc\x00", "a.txt", "text/plain", 422),
            (b"x" * (1024*1024+1), "a.txt", "text/plain", 413),
        ):
            with self.subTest(name=name, size=len(data)), self.assertRaises(HTTPException) as error:
                prepare_upload(upload(data,name,mime), SETTINGS)
            self.assertEqual(error.exception.status_code, status)

    def test_text_pdf_and_scanned_pdf(self):
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72,72), "Synthetic library")
            valid = prepare_upload(upload(pdf.tobytes(), "a.pdf", "application/pdf"), SETTINGS)
            valid.source.close()
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72,72), "Encrypted fixture")
            for password in ("", "fixture-password"):
                encrypted = pdf.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256,
                                         owner_pw="fixture-owner", user_pw=password)
                with self.subTest(password_required=bool(password)), self.assertRaises(HTTPException) as error:
                    prepare_upload(upload(encrypted, "locked.pdf", "application/pdf"), SETTINGS)
                self.assertEqual(error.exception.detail, "invalid_file")
        with fitz.open() as pdf:
            pdf.new_page()
            with self.assertRaises(HTTPException) as error:
                prepare_upload(upload(pdf.tobytes(), "a.pdf", "application/pdf"), SETTINGS)
            self.assertEqual(error.exception.detail, "ocr_required")
