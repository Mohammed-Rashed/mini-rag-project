"""EXT-04.A private provider boundary: mock HTTP only, no WhatsApp calls."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from helpers.whatsapp_config import WhatsAppOptions
from routes.whatsapp import CreateNumber
from services.evolution_client import EvolutionClient, qr_image
from services.quota_service import QuotaError

NAME = "sanad_" + "a" * 32
PNG = "data:image/png;base64,iVBORw0KGgo="


class EvolutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        key = Path(temporary.name) / "key"
        key.write_text("synthetic-global-key-12345")
        self.client = EvolutionClient(SimpleNamespace(EVOLUTION_API_URL="http://evolution:8080", EVOLUTION_API_KEY_FILE=key))

    async def request_with(self, handler, operation):
        original = httpx.AsyncClient
        def client(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return original(**kwargs, transport=httpx.MockTransport(handler))
        with patch("services.evolution_client.httpx.AsyncClient", side_effect=client):
            return await operation()

    async def test_provider_paths_and_projection(self):
        seen = []
        def handler(request):
            seen.append(request)
            self.assertEqual(request.headers["apikey"], "synthetic-global-key-12345")
            if "/connect/" in request.url.path:
                return httpx.Response(200, json={"base64": PNG, "pairingCode": "never-forward", "code": "never-forward"})
            return httpx.Response(200, json={"instance": {"state": "open"}, "hash": "secret"})
        self.assertEqual(await self.request_with(handler, lambda: self.client.state(NAME)), "connected")
        self.assertEqual(await self.request_with(handler, lambda: self.client.connect(NAME)), PNG)
        self.assertEqual(seen[0].url.path, "/instance/connectionState/" + NAME)

    async def test_create_recovers_missing_instance_and_delete_is_retryable(self):
        seen = []
        def handler(request):
            seen.append(request)
            if request.method in {"GET", "DELETE"}:
                return httpx.Response(404)
            return httpx.Response(201, json={"hash": "never-forward"})
        self.assertEqual(await self.request_with(handler, lambda: self.client.ensure(NAME, "synthetic-instance-token")), "disconnected")
        self.assertIn(b'"integration":"WHATSAPP-BAILEYS"', seen[1].content)
        await self.request_with(handler, lambda: self.client.delete(NAME))

    async def test_fail_closed_on_redirect_errors_oversize_and_malformed_state(self):
        for response in (httpx.Response(302, headers={"Location": "https://external.test"}),
                         httpx.Response(401, json={"secret": "do-not-echo"}), httpx.Response(200, text="x" * 400001),
                         httpx.Response(200, json={"instance": {"state": "unexpected"}}),
                         httpx.Response(200, json={"instance": []}), httpx.Response(200, text="bad-json")):
            with self.subTest(status=response.status_code), self.assertRaises(QuotaError) as caught:
                await self.request_with(lambda _: response, lambda: self.client.state(NAME))
            self.assertEqual(caught.exception.code, "whatsapp_provider_unavailable")

    def test_config_and_qr_and_risk_consent(self):
        self.assertFalse(WhatsAppOptions().WHATSAPP_ENABLED)
        for url in ("https://public.example.com", "http://8.8.8.8", "http://user:pass@evolution", "http://evolution/path",
                    "http://evolution:bad", "http://evolution:0"):
            with self.assertRaises(ValueError):
                WhatsAppOptions(EVOLUTION_API_URL=url)
        for qr in ("https://external.test/qr", "data:image/svg+xml;base64,AAAA", "data:image/png;base64,AAAA"):
            with self.assertRaises(QuotaError):
                qr_image(qr)
        with self.assertRaises(ValueError):
            CreateNumber(request_id="a", display_name="test", assistant_id="a", accept_unofficial_risk=False)


if __name__ == "__main__":
    unittest.main()
