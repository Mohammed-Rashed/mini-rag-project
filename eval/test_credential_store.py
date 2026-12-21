"""EXT-01.3.D: write-only, encrypted org credentials.

Unit tests need no services. EXT01_INTEGRATION=1 runs the API tests on disposable PostgreSQL and
Redis; the pinned JSON reader is replaced at its boundary, so no external HTTP request is made.
"""
import base64
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from alembic import command

from postgres_fixture import PostgresFixture
from services import credential_store
from services.quota_service import QuotaError
from test_tool_catalog import ToolCatalogTests
from test_tool_contract import HOURS

TOKEN = "synthetic-crm-token-0123456789"
NEW_TOKEN = "synthetic-crm-token-rotated-9876"


def write_keys(path, active, **keys):
    path.write_text(json.dumps({"active": active, "keys": {k: base64.b64encode(v).decode() for k, v in keys.items()}}))


class KeyRingUnitTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = self.dir / "keys.json"
        self.settings = SimpleNamespace(TOOL_CREDENTIAL_KEYS_FILE=self.path)
        write_keys(self.path, "k1", k1=os.urandom(32))

    def row(self, **changes):
        values = dict(org_id=uuid4(), id=uuid4(), name="crm_read", origin="https://api.example.test", version=1,
                      key_id=None, nonce=None, ciphertext=None)
        values.update(changes)
        return SimpleNamespace(**values)

    def test_seal_round_trip_never_stores_plaintext(self):
        ring = credential_store.KeyRing.load(self.settings)
        row = self.row()
        credential_store.seal(ring, row, TOKEN)
        self.assertEqual((row.key_id, len(row.nonce)), ("k1", 12))
        self.assertNotIn(TOKEN.encode(), row.ciphertext)
        self.assertEqual(credential_store.unseal(ring, row), TOKEN)
        again = self.row(org_id=row.org_id, id=row.id)
        credential_store.seal(ring, again, TOKEN)
        self.assertNotEqual(again.nonce, row.nonce)  # fresh nonce per seal

    def test_bound_fields_and_tamper_fail_closed(self):
        ring = credential_store.KeyRing.load(self.settings)
        row = self.row()
        credential_store.seal(ring, row, TOKEN)
        for change in ({"org_id": uuid4()}, {"id": uuid4()}, {"name": "other"}, {"origin": "https://evil.example.test"},
                       {"version": 2}, {"ciphertext": row.ciphertext[:-1] + bytes([row.ciphertext[-1] ^ 1])},
                       {"key_id": "missing"}):
            with self.subTest(change=change), self.assertRaises(QuotaError) as caught:
                credential_store.unseal(ring, SimpleNamespace(**{**vars(row), **change}))
            self.assertEqual(caught.exception.code, "tool_credentials_unavailable")

    def test_key_file_validation_and_rotation(self):
        old = os.urandom(32)
        write_keys(self.path, "k1", k1=old)
        row = self.row()
        credential_store.seal(credential_store.KeyRing.load(self.settings), row, TOKEN)
        write_keys(self.path, "k2", k1=old, k2=os.urandom(32))  # new active key; the old one still decrypts
        ring = credential_store.KeyRing.load(self.settings)
        self.assertEqual(credential_store.unseal(ring, row), TOKEN)
        fresh = self.row()
        credential_store.seal(ring, fresh, TOKEN)
        self.assertEqual(fresh.key_id, "k2")
        for content in ("not json", json.dumps({"active": "k1", "keys": {"k1": base64.b64encode(b"short").decode()}}),
                        json.dumps({"active": "k9", "keys": {"k1": base64.b64encode(old).decode()}})):
            self.path.write_text(content)
            with self.subTest(content=content[:20]), self.assertRaises(QuotaError) as caught:
                credential_store.KeyRing.load(self.settings)
            self.assertEqual(caught.exception.code, "credential_encryption_unavailable")
        self.path.unlink()
        with self.assertRaises(QuotaError):
            credential_store.KeyRing.load(self.settings)


@unittest.skipUnless(os.getenv("EXT01_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class CredentialApiTests(ToolCatalogTests):
    __unittest_skip__ = False

    def setUp(self):
        if getattr(self, "dsn", None):
            self.sql("TRUNCATE org_credentials")
        super().setUp()
        self.addCleanup(self.sql, "TRUNCATE org_credentials")
        from routes import credentials
        self.client.app.include_router(credentials.router)
        self.client.app.dependency_overrides[credentials.get_settings] = lambda: self.settings
        self.keys_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.keys_dir)
        self.keys = self.keys_dir / "credential-keys.json"
        self.k1 = os.urandom(32)
        write_keys(self.keys, "k1", k1=self.k1)
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = self.keys
        self.path = f"{self.base}/credentials"

    def add(self, name="crm_read", origin="https://branches.example.test", token=TOKEN, auth=None, status=201):
        response = self.client.post(self.path, headers=self.auth(auth), json={"name": name, "origin": origin, "token": token})
        self.assertEqual(response.status_code, status, response.text)
        return response

    def protected_tool(self, ref="crm_read", name="crm_hours"):
        return self.create(name, {**HOURS, "credential_ref": ref})

    def sent_token(self):
        return self.reader.call_args.args[3].token.get_secret_value()

    def test_secret_is_write_only_encrypted_and_sent_only_to_its_tool(self):
        created = self.add()
        self.assertNotIn(TOKEN, created.text)
        self.assertEqual(set(created.json()), {"id", "name", "origin", "version", "status", "created_at", "updated_at", "revoked_at"})
        listing = self.client.get(self.path, headers=self.auth())
        self.assertEqual(listing.headers["cache-control"], "no-store")
        self.assertNotIn(TOKEN, listing.text)
        # Stored only as AES-GCM ciphertext.
        self.assertEqual(self.sql(f"SELECT position(convert_to('{TOKEN}','UTF8') in ciphertext) FROM org_credentials"), "0")
        self.assertEqual(self.sql("SELECT key_id||':'||octet_length(nonce) FROM org_credentials"), "k1:12")
        # A malformed submission is rejected without echoing the secret.
        bad = self.client.post(self.path, headers=self.auth(), json={"name": "x", "origin": "https://a.test", "token": "with space " + TOKEN})
        self.assertEqual(bad.status_code, 422)
        self.assertNotIn(TOKEN, bad.text)

        tool = self.protected_tool()
        response = self.preview(tool["id"], "protected", {"branch_code": 7})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(TOKEN, response.text)
        self.assertEqual(self.sent_token(), TOKEN)
        self.assertTrue(self.reader.call_args.args[3].version.startswith("db:"))
        self.assertEqual(self.sql(f"SELECT count(*) FROM idempotency_records WHERE response::text LIKE '%{TOKEN}%'"), "0")

    def test_origin_binding_roles_and_tenant_isolation(self):
        self.add(origin="https://catalog.example.test")  # another approved host
        tool = self.create("crm_hours", {**HOURS, "credential_ref": "crm_read"}, enabled=False)
        enable = self.client.patch(f"{self.base}/tools/{tool['id']}", headers=self.auth(), json={"expected_revision": 1, "enabled": True})
        self.assertEqual(enable.status_code, 503, enable.text)
        self.assertEqual(enable.json()["error"]["code"], "tool_credentials_unavailable")
        self.add(status=409)  # names are unique per organization

        user, editor, _, _ = self.account("cred-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        self.assertEqual(self.client.get(self.path, headers=self.auth(editor)).status_code, 403)
        self.add(name="editor_key", auth=editor, status=403)

        _, foreign, foreign_org, _ = self.account("cred-foreign")
        own_id = self.client.get(self.path, headers=self.auth()).json()["items"][0]["id"]
        other = f"/api/v1/organizations/{foreign_org}/credentials"
        self.assertEqual(self.client.get(other, headers=self.auth(foreign)).json(), {"items": []})
        rotate = self.client.post(f"{other}/{own_id}/rotate", headers=self.auth(foreign), json={"expected_version": 1, "token": NEW_TOKEN})
        self.assertEqual(rotate.status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=self.auth(foreign)).status_code, 404)
        # A foreign org's tool that names this credential cannot use it.
        foreign_tool = self.client.post(f"/api/v1/organizations/{foreign_org}/tools", headers=self.auth(foreign),
            json={"name": "steal", "description": "x", "enabled": True, "definition": {**HOURS, "credential_ref": "crm_read"}})
        self.assertEqual(foreign_tool.status_code, 503, foreign_tool.text)
        self.reader.assert_not_called()

    def test_rotation_replaces_secret_and_invalidates_replay(self):
        credential = self.add().json()
        tool = self.protected_tool()
        first = self.preview(tool["id"], "rotate-1", {"branch_code": 7})
        self.assertEqual(first.status_code, 200, first.text)
        stale = self.client.post(f"{self.path}/{credential['id']}/rotate", headers=self.auth(), json={"expected_version": 2, "token": NEW_TOKEN})
        self.assertEqual((stale.status_code, stale.json()["error"]["code"]), (409, "credential_version_changed"))
        rotated = self.client.post(f"{self.path}/{credential['id']}/rotate", headers=self.auth(), json={"expected_version": 1, "token": NEW_TOKEN})
        self.assertEqual((rotated.status_code, rotated.json()["version"]), (200, 2), rotated.text)
        self.assertNotIn(NEW_TOKEN, rotated.text)
        replay = self.preview(tool["id"], "rotate-1", {"branch_code": 7})
        self.assertEqual((replay.status_code, replay.json()["error"]["code"]), (409, "replay_context_changed"))
        second = self.preview(tool["id"], "rotate-2", {"branch_code": 7})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(self.sent_token(), NEW_TOKEN)
        self.assertEqual(self.reader.call_count, 2)

    def test_revocation_erases_secret_and_blocks_use(self):
        credential = self.add().json()
        tool = self.protected_tool()
        revoked = self.client.post(f"{self.path}/{credential['id']}/revoke", headers=self.auth(), json={"expected_version": 1})
        self.assertEqual((revoked.status_code, revoked.json()["status"]), (200, "revoked"), revoked.text)
        self.assertEqual(self.sql("SELECT (ciphertext IS NULL AND nonce IS NULL AND key_id IS NULL)::text FROM org_credentials"), "true")
        again = self.client.post(f"{self.path}/{credential['id']}/revoke", headers=self.auth(), json={"expected_version": 2})
        self.assertEqual(again.status_code, 200)  # idempotent
        response = self.preview(tool["id"], "after-revoke", {"branch_code": 7})
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (503, "tool_credentials_unavailable"))
        rotate = self.client.post(f"{self.path}/{credential['id']}/rotate", headers=self.auth(), json={"expected_version": 2, "token": NEW_TOKEN})
        self.assertEqual((rotate.status_code, rotate.json()["error"]["code"]), (409, "credential_revoked"))
        self.add(status=409)  # a revoked name is not silently reused
        self.reader.assert_not_called()

    def test_tamper_key_loss_restore_and_key_rotation(self):
        first = self.add().json()
        self.add(name="other_key", token=NEW_TOKEN)
        tool = self.protected_tool()
        # Swapping sealed values between rows fails authentication instead of sending the wrong secret.
        self.sql("UPDATE org_credentials a SET nonce=b.nonce, ciphertext=b.ciphertext FROM org_credentials b "
                 "WHERE a.name='crm_read' AND b.name='other_key'")
        swapped = self.preview(tool["id"], "tampered", {"branch_code": 7})
        self.assertEqual((swapped.status_code, swapped.json()["error"]["code"]), (503, "tool_credentials_unavailable"))
        self.reader.assert_not_called()
        rotate = self.client.post(f"{self.path}/{first['id']}/rotate", headers=self.auth(), json={"expected_version": 1, "token": TOKEN})
        self.assertEqual(rotate.status_code, 200, rotate.text)

        backup = self.keys.read_bytes()
        self.keys.unlink()  # lost key file: fail closed, writes refused
        lost = self.preview(tool["id"], "key-lost", {"branch_code": 7})
        self.assertEqual((lost.status_code, lost.json()["error"]["code"]), (503, "tool_credentials_unavailable"))
        refused = self.add(name="new_key", status=503)
        self.assertEqual(refused.json()["error"]["code"], "credential_encryption_unavailable")
        self.keys.write_bytes(backup)  # restoring the separately backed-up key file restores access
        self.assertEqual(self.preview(tool["id"], "key-restored", {"branch_code": 7}).status_code, 200)

        write_keys(self.keys, "k2", k1=self.k1, k2=os.urandom(32))
        self.assertEqual(self.preview(tool["id"], "k2-old-row", {"branch_code": 7}).status_code, 200)
        rotate = self.client.post(f"{self.path}/{first['id']}/rotate", headers=self.auth(), json={"expected_version": 2, "token": TOKEN})
        self.assertEqual(rotate.status_code, 200, rotate.text)
        self.assertEqual(self.sql("SELECT key_id FROM org_credentials WHERE name='crm_read'"), "k2")
        self.assertEqual(self.sent_token(), TOKEN)

    def test_mvp_plain_storage_without_key_file_then_encrypts_on_replace(self):
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = None  # MVP: no key file configured
        first = self.add().json()
        self.assertNotIn(TOKEN, json.dumps(first))  # still write-only through the API
        self.assertEqual(self.sql("SELECT key_id || '/' || (nonce IS NULL)::text FROM org_credentials"), "plain/true")
        tool = self.protected_tool()
        self.assertEqual(self.preview(tool["id"], "plain", {"branch_code": 7}).status_code, 200)
        self.assertEqual(self.sent_token(), TOKEN)
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = self.keys  # key file added later: old row keeps working
        self.assertEqual(self.preview(tool["id"], "plain-with-keys", {"branch_code": 7}).status_code, 200)
        rotate = self.client.post(f"{self.path}/{first['id']}/rotate", headers=self.auth(), json={"expected_version": 1, "token": NEW_TOKEN})
        self.assertEqual(rotate.status_code, 200, rotate.text)
        self.assertEqual(self.sql("SELECT key_id FROM org_credentials"), "k1")  # replace re-encrypts
        self.assertEqual(self.preview(tool["id"], "sealed", {"branch_code": 7}).status_code, 200)
        self.assertEqual(self.sent_token(), NEW_TOKEN)


class CredentialMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_rls_and_populated_downgrade_guard(self):
        self.migrate(command.downgrade, "0020")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.assertEqual(self.sql("SELECT rowsecurity::text FROM pg_tables WHERE tablename='org_credentials'"), "true")
        self.assertEqual(self.sql("SELECT string_agg(privilege_type, ',' ORDER BY privilege_type) FROM information_schema.role_table_grants "
                                  "WHERE table_name='org_credentials' AND grantee='mini_rag_tenant'"), "INSERT,SELECT,UPDATE")
        org = self.sql("INSERT INTO organizations(name,slug) VALUES ('Cred','cred-migration') RETURNING id")
        self.sql(f"INSERT INTO org_credentials(org_id,name,origin,created_by,updated_by,revoked_at) VALUES "
                 f"('{org}','x','https://a.test','{org}','{org}',now())")
        with self.assertRaises(Exception):
            self.migrate(command.downgrade, "0020")
        self.sql(f"INSERT INTO org_credentials(org_id,name,origin,created_by,updated_by,key_id,ciphertext) VALUES "
                 f"('{org}','p','https://a.test','{org}','{org}','plain','\\x41')")
        with self.assertRaises(Exception):  # unencrypted rows must be replaced before dropping plain support
            self.migrate(command.downgrade, "0022")
        self.sql("DELETE FROM org_credentials")
        self.sql(f"DELETE FROM organizations WHERE id='{org}'")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(KeyRingUnitTests))
    if os.getenv("EXT01_INTEGRATION") == "1":
        suite.addTests(loader.loadTestsFromTestCase(CredentialMigrationTests))
        names = sorted(name for name in vars(CredentialApiTests) if name.startswith("test_"))
        suite.addTests(CredentialApiTests(name) for name in names)
    return suite
