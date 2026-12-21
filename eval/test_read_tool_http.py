"""Read connector safety/contract tests using real HTTP parsing and fake network streams."""
import asyncio
import json
import ssl
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import httpcore
from services.quota_service import QuotaError
from services.read_tool_http import (Credential, ReadToolConfig, ServiceInfoReader, approved_host, credential,
                                     public_ip, resolve_public)
from routes.assistant_tools import ReadToolInput
from pydantic import SecretStr

URL="https://service.example.test/info"
OUTPUT={"service_name":"Parcel support","status":"operational","message":"متاح الآن"}


class RecordingStream(httpcore.AsyncMockStream):
    def __init__(self,buffer):
        super().__init__(buffer)
        self.written=[]
        self.tls=None
        self.closed=False
    async def write(self,buffer,timeout=None):
        self.written.append(buffer)
        return await super().write(buffer,timeout)
    async def start_tls(self,ssl_context,server_hostname=None,timeout=None):
        self.tls=(ssl_context,server_hostname)
        return await super().start_tls(ssl_context,server_hostname,timeout)
    async def aclose(self):
        self.closed=True
        await super().aclose()


class ReadToolSchemaTests(unittest.TestCase):
    def test_only_fixed_https_named_endpoint_and_no_model_supplied_arguments(self):
        for url in ("http://service.example.test/info","https://127.0.0.1/info","https://user:secret@service.example.test/info",
                    "https://service.example.test:8443/info","https://service.example.test/info?q=x",
                    "https://service.example.test/info#x","https://service.example.test/a/../secret",
                    "https://service.example.test/%2fprivate","https://service.example.test/\r\nheader"):
            with self.subTest(url=url),self.assertRaises(ValueError):
                ReadToolConfig(url=url)
        self.assertEqual(ReadToolConfig(url="https://SERVICE.example.test").url,"https://service.example.test/")
        for key in ("url","customer_id","headers","arguments"):
            with self.assertRaises(ValueError):
                ReadToolInput.model_validate({key:"untrusted"})

    def test_private_reserved_and_transition_addresses_are_denied(self):
        for ip in ("127.0.0.1","10.0.0.1","169.254.169.254","100.64.0.1","0.0.0.0","192.168.1.1",
                   "224.0.0.1","::1","fe80::1","fc00::1","::ffff:127.0.0.1","64:ff9b::7f00:1",
                   "2002:7f00:1::","2001::1"):
            self.assertFalse(public_ip(ip),ip)
        self.assertTrue(public_ip("8.8.8.8"))
        self.assertTrue(public_ip("2606:4700:4700::1111"))

    def test_credentials_are_org_origin_bound_versioned_and_never_in_repr(self):
        org=uuid4()
        config=ReadToolConfig(url=URL,credential_ref="support")
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"credentials.json"
            path.write_text(json.dumps({str(org)+":support":{"origin":"https://service.example.test","version":"v1","token":"private-test-token"}}))
            settings=SimpleNamespace(READ_TOOL_CREDENTIALS_FILE=path)
            value=credential(config,settings,org)
            self.assertEqual(value.version,"v1")
            self.assertNotIn("private-test-token",repr(value))
            with self.assertRaises(QuotaError):
                credential(config,settings,uuid4())
            with self.assertRaises(QuotaError):
                credential(config.model_copy(update={"url":"https://other.example.test/info"}),settings,org)
        with self.assertRaises(QuotaError):
            approved_host(config,SimpleNamespace(READ_TOOL_ALLOWED_HOSTS=["example.test"]))


class ReadToolHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def wire(self,body=None,status=200,headers=None,config=None):
        data=json.dumps(OUTPUT,ensure_ascii=False).encode() if body is None else body
        pairs=[("Content-Type","application/json"),("Content-Length",str(len(data)))] if headers is None else headers
        head=(f"HTTP/1.1 {status} Test\r\n"+"".join(f"{key}: {value}\r\n" for key,value in pairs)+"\r\n").encode()
        stream=RecordingStream([head,data])
        connector=AsyncMock(return_value=stream)
        dns=AsyncMock(return_value="8.8.8.8")
        settings=SimpleNamespace(READ_TOOL_ALLOWED_HOSTS=["service.example.test"])
        with patch("services.read_tool_http.resolve_public",dns),patch.object(httpcore.AnyIOBackend,"connect_tcp",connector):
            result=await ServiceInfoReader().read(config or ReadToolConfig(url=URL),settings,Credential("v1",SecretStr("safe-token")))
        return result,stream,connector,dns

    async def test_pins_public_ip_preserves_host_tls_and_sends_one_get(self):
        result,stream,connector,dns=await self.wire()
        self.assertEqual(result.model_dump(),OUTPUT)
        self.assertEqual(connector.call_args.args[:2],("8.8.8.8",443))
        dns.assert_awaited_once_with("service.example.test")
        sent=b"".join(stream.written)
        self.assertIn(b"GET /info HTTP/1.1",sent)
        self.assertIn(b"Host: service.example.test",sent)
        self.assertIn(b"Authorization: Bearer safe-token",sent)
        context,hostname=stream.tls
        self.assertEqual(hostname,"service.example.test")
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
        self.assertTrue(stream.closed)

    async def test_redirect_status_compression_and_wrong_content_are_not_followed(self):
        cases=[dict(status=302,headers=[("Location","http://127.0.0.1/private"),("Content-Length","0")],body=b""),
               dict(status=503),dict(headers=[("Content-Type","text/html")]),
               dict(headers=[("Content-Type","application/json"),("Content-Encoding","gzip")]),
               dict(headers=[("Content-Type","application/json"),("Content-Type","application/json")])]
        for case in cases:
            with self.subTest(case=case),self.assertRaises(QuotaError):
                await self.wire(**case)

    async def test_size_schema_duplicate_keys_and_invalid_utf8_are_rejected(self):
        for body in (b"x"*9000,b"\xff",b'{"status":"operational","status":"degraded"}',
                     b'{"service_name":"S","status":"operational","message":"m","orders":[]}',
                     b'{"service_name":"S","status":"invalid","message":"m"}'):
            with self.subTest(body=body[:60]),self.assertRaises(QuotaError):
                await self.wire(body=body)
        with self.assertRaises(QuotaError):
            await self.wire(body=b"x"*9000,headers=[("Content-Type","application/json")])

    async def test_dns_mixed_answers_are_denied_and_failure_is_sanitized(self):
        loop=asyncio.get_running_loop()
        rows=[(2,1,6,"",("8.8.8.8",443)),(2,1,6,"",("127.0.0.1",443))]
        with patch.object(loop,"getaddrinfo",AsyncMock(return_value=rows)),self.assertRaises(QuotaError):
            await resolve_public("service.example.test")
        settings=SimpleNamespace(READ_TOOL_ALLOWED_HOSTS=["service.example.test"])
        with patch("services.read_tool_http.resolve_public",side_effect=RuntimeError("private diagnostic")):
            with self.assertRaises(QuotaError) as error:
                await ServiceInfoReader().read(ReadToolConfig(url=URL),settings,Credential("v1"))
        self.assertNotIn("private diagnostic",str(error.exception))

    async def test_total_deadline_and_cancellation_stop_before_outbound_connection(self):
        event=asyncio.Event()
        async def stall(host):
            event.set()
            await asyncio.sleep(30)
        settings=SimpleNamespace(READ_TOOL_ALLOWED_HOSTS=["service.example.test"])
        reader=ServiceInfoReader()
        with patch("services.read_tool_http.resolve_public",stall),patch.object(httpcore.AnyIOBackend,"connect_tcp",AsyncMock()) as connect:
            with self.assertRaises(QuotaError) as error:
                await reader.read(ReadToolConfig(url=URL,timeout_seconds=1),settings,Credential("v1"))
            self.assertEqual(error.exception.status_code,504)
            task=asyncio.create_task(reader.read(ReadToolConfig(url=URL),settings,Credential("v1")))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            connect.assert_not_called()
