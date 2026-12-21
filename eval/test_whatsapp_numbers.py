"""EXT-04.A disposable PostgreSQL tests; provider management is mocked, no live calls."""
import base64
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from alembic import command

from db.tenant import bind_tenant
from helpers.whatsapp_config import WhatsAppOptions
from routes import whatsapp
from services.evolution_client import EvolutionClient
from services.quota_service import QuotaError
from test_chat import ChatTests

PNG = "data:image/png;base64,iVBORw0KGgo="


@unittest.skipUnless(os.getenv("EXT04_INTEGRATION") == "1", "requires disposable PostgreSQL")
class WhatsAppNumberTests(ChatTests):
    __unittest_skip__ = False

    def setUp(self):
        self.sql("TRUNCATE whatsapp_numbers CASCADE")
        super().setUp()
        self.client.app.include_router(whatsapp.router)
        for name, value in WhatsAppOptions().model_dump().items():
            setattr(self.settings, name, value)
        self.settings.WHATSAPP_ENABLED = True
        key = self.root / "credential-keys.json"
        key.write_text(json.dumps({"active": "test", "keys": {"test": base64.b64encode(b"k" * 32).decode()}}))
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = key
        self.path = f"/api/v1/organizations/{self.org}/whatsapp-numbers"
        # Keep actual service encryption, DB binding and HTTP request admission.
        self.provider = AsyncMock(spec=EvolutionClient)
        self.provider.ensure.return_value = "disconnected"
        self.provider.state.return_value = "connected"
        self.provider.connect.return_value = PNG
        mocked = patch("services.whatsapp_numbers.EvolutionClient", return_value=self.provider)
        mocked.start()
        self.addCleanup(mocked.stop)
        mocked = patch("routes.whatsapp.EvolutionClient", return_value=self.provider)
        mocked.start()
        self.addCleanup(mocked.stop)

    def create_number(self, **extra):
        body = {"request_id": str(uuid4()), "display_name": "Support", "assistant_id": self.assistant["id"],
                "accept_unofficial_risk": True, **extra}
        return self.client.post(self.path, headers=self.headers, json=body)

    def action(self, number, action, **extra):
        return self.client.post(f"{self.path}/{number['id']}/{action}", headers=self.headers,
            json={"expected_revision": number["revision"], **extra})

    def test_lifecycle_multiple_numbers_and_secret_projection(self):
        first = self.create_number()
        self.assertEqual(first.status_code, 201, first.text)
        number = first.json()
        other_assistant = self.create_assistant()
        second = self.create_number(assistant_id=other_assistant["id"], display_name="Sales")
        self.assertEqual(second.status_code, 201, second.text)
        self.assertNotEqual(second.json()["assistant_id"], number["assistant_id"])
        listing = self.client.get(self.path, headers=self.headers)
        self.assertEqual(len(listing.json()["items"]), 2)
        self.assertEqual(listing.headers["cache-control"], "no-store")
        secret = self.provider.ensure.call_args.args[1]
        self.assertNotIn(secret, first.text + listing.text)
        self.assertNotIn("instance_name", first.text)
        self.assertEqual(self.sql("SELECT bool_and(key_id <> 'plain' AND octet_length(nonce)=12) FROM whatsapp_numbers"), "t")
        qr = self.action(number, "connect")
        self.assertEqual(qr.status_code, 200, qr.text)
        self.assertEqual(qr.json()["qr"], PNG)
        self.assertEqual(qr.headers["cache-control"], "no-store")
        number = qr.json()["number"]
        refreshed = self.action(number, "status").json()
        self.assertEqual(refreshed["status"], "connected")
        self.assertEqual(self.action(number, "pause").status_code, 409)  # stale revision
        paused = self.action(refreshed, "pause").json()
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(self.action(paused, "status").json()["status"], "paused")
        self.provider.ensure.return_value = "connected"
        resumed = self.action(paused, "connect").json()
        self.assertEqual(resumed["number"]["status"], "connected")
        self.assertIsNone(resumed["qr"])
        deleted = self.client.request("DELETE", f"{self.path}/{number['id']}", headers=self.headers,
            json={"expected_revision": resumed["number"]["revision"]})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.provider.delete.assert_awaited_once()
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_numbers"), "1")
        self.factory.create.assert_not_called()

    def test_limit_retry_and_failure_recovery(self):
        self.settings.WHATSAPP_NUMBERS_PER_ORG = 1
        request_id = str(uuid4())
        self.provider.ensure.side_effect = QuotaError(503, "whatsapp_provider_unavailable")
        self.assertEqual(self.create_number(request_id=request_id).status_code, 503)
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_numbers"), "1")
        self.provider.ensure.side_effect = None
        retry = self.create_number(request_id=request_id)
        self.assertEqual(retry.status_code, 201, retry.text)
        self.assertEqual(retry.json()["id"], request_id)
        self.assertEqual(self.create_number().status_code, 409)
        self.assertEqual(self.create_number(request_id=request_id, display_name="changed").status_code, 409)
        self.provider.delete.side_effect = QuotaError(503, "whatsapp_provider_unavailable")
        failed = self.client.request("DELETE", self.path + "/" + request_id, headers=self.headers,
            json={"expected_revision": retry.json()["revision"]})
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_numbers"), "1")

    def test_authorization_cross_tenant_rls_and_validation(self):
        number = self.create_number().json()
        _, token, org_b, _ = self.account("whatsapp-other")
        headers = {"Authorization": "Bearer " + token}
        other_path = f"/api/v1/organizations/{org_b}/whatsapp-numbers"
        self.assertEqual(self.client.get(other_path, headers=headers).json()["items"], [])
        self.assertEqual(self.client.post(other_path + "/" + number["id"] + "/status", headers=headers).status_code, 404)
        denied = self.client.post(other_path, headers=headers, json={"request_id": str(uuid4()), "display_name": "Foreign",
            "assistant_id": self.assistant["id"], "accept_unofficial_risk": True})
        self.assertEqual(denied.status_code, 404)
        async def rls():
            async with self.sessions() as session:
                from types import SimpleNamespace
                await bind_tenant(session, SimpleNamespace(org_id=UUID(org_b)))
                return await session.scalar(text("SELECT count(*) FROM whatsapp_numbers"))
        self.assertEqual(self.client.portal.call(rls), 0)
        for role in ("EDITOR", "VIEWER"):
            user, member_token, _, _ = self.account("whatsapp-" + role.lower())
            self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','{role}')")
            member_headers = {"Authorization": "Bearer " + member_token}
            self.assertEqual(self.client.get(self.path, headers=member_headers).status_code, 403)
            self.assertEqual(self.client.post(self.path + "/" + number["id"] + "/connect", headers=member_headers,
                json={"expected_revision": 1}).status_code, 403)
        self.assertEqual(self.create_number(accept_unofficial_risk=False).status_code, 422)
        self.assertEqual(self.create_number(customer_identity=True).status_code, 422)
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = None
        self.provider.ensure.reset_mock()
        self.assertEqual(self.create_number().status_code, 503)
        self.provider.ensure.assert_not_awaited()
        self.settings.WHATSAPP_ENABLED = False
        self.assertEqual(self.client.get(self.path, headers=self.headers).status_code, 503)

    def test_concurrent_limit_and_populated_downgrade_guard(self):
        self.settings.WHATSAPP_NUMBERS_PER_ORG = 1
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.create_number(), range(2)))
        self.assertEqual(sorted(r.status_code for r in responses), [201, 409])
        self.assertEqual(self.sql("SELECT count(*) FROM whatsapp_numbers"), "1")
        head = self.sql("SELECT version_num FROM alembic_version")  # 0026 or a later head (EXT-04.B adds 0027)
        with self.assertRaisesRegex(DBAPIError, "Refusing to discard WhatsApp connections"):
            self.migrate(command.downgrade, "0025")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), head)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(loader.loadTestsFromName(name, WhatsAppNumberTests) for name in
        WhatsAppNumberTests.__dict__ if name.startswith("test_"))
