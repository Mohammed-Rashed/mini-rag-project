"""EXT-02.A customer verification. MR22_INTEGRATION=1 uses disposable PostgreSQL with mocked models
(the MR-22 Chat API fixture). Assertions are signed locally with synthetic secrets; no external calls."""
import os
import time
import unittest
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
from alembic import command

from routes import verification
from services import customer_verification as service
from services.conversation_scope import ConversationScope, bind_conversation
from postgres_fixture import PostgresFixture
from test_chat import ChatTests


class AssertionUnitTests(unittest.TestCase):
    def test_operations_must_be_a_small_unique_list_of_names(self):
        self.assertEqual(service.operations_of({"scope": ["orders.read", "shipments.read"]}), ["orders.read", "shipments.read"])
        for bad in (None, [], "orders.read", ["Orders"], ["a", "a"], ["x"] * 11, [1]):
            with self.assertRaises(Exception):
                service.operations_of({"scope": bad})


@unittest.skipUnless(os.getenv("MR22_INTEGRATION") == "1", "requires disposable PostgreSQL")
class VerificationTests(ChatTests):
    def setUp(self):
        # Issuers reference organizations, which the shared fixture deletes between tests.
        self.sql("TRUNCATE verification_issuers CASCADE")
        super().setUp()
        self.addCleanup(self.sql, "TRUNCATE verification_issuers CASCADE")
        for router in (verification.router, verification.chat_router):
            self.client.app.include_router(router)
        self.settings.VERIFICATION_ASSERTION_MAX_SECONDS = 300
        self.settings.VERIFICATION_PROOF_SECONDS = 1800
        self.settings.TOOL_CREDENTIAL_KEYS_FILE = None  # MVP storage without a key file
        self.issuers_path = f"/api/v1/organizations/{self.org}/verification-issuers"
        self.enable_test_admission()
        self.issuer = self.create_issuer()
        self.conversation = self.post().json()["conversation_id"]

    def create_issuer(self, name="store", path=None, headers=None):
        response = self.client.post(path or self.issuers_path, headers=headers or self.headers, json={"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def assertion(self, issuer=None, *, secret=None, algorithm="HS256", **changes):
        issuer = issuer or self.issuer
        now = int(time.time())
        claims = {"iss": issuer["issuer"], "aud": "sanad", "sub": "cust-1001", "external_user_id": "customer-a",
                  "scope": ["orders.read"], "iat": now, "exp": now + 120, "jti": uuid4().hex, **changes}
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, secret or issuer["secret"], algorithm=algorithm)

    def exchange(self, assertion, *, key=None, conversation=None, user="customer-a"):
        return self.client.post("/api/v1/chat/verification", headers={"Authorization": "Bearer " + (key or self.key)["api_key"]},
            json={"assistant_id": self.assistant["id"], "conversation_id": conversation or self.conversation,
                  "external_user_id": user, "assertion": assertion})

    def denied(self, response):
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(response.json()["error"]["code"], "verification_failed")

    def proof(self, operation="orders.read", user="customer-a", key=None, conversation=None):
        scope = ConversationScope(UUID(self.org), "EXTERNAL", user, (key or self.key)["id"], "api")
        async def read():
            async with self.sessions() as session:
                await bind_conversation(session, SimpleNamespace(org_id=UUID(self.org)), scope)
                return await service.active_proof(session, scope, UUID(conversation or self.conversation), operation)
        return self.client.portal.call(read)

    def test_issuer_secret_is_shown_once_and_admin_only(self):
        self.assertTrue(self.issuer["issuer"].startswith("vi_"))
        self.assertEqual((self.issuer["audience"], self.issuer["version"]), ("sanad", 1))
        listed = self.client.get(self.issuers_path, headers=self.headers)
        self.assertEqual(listed.headers["cache-control"], "no-store")
        self.assertNotIn(self.issuer["secret"], listed.text)
        self.assertNotIn("secret", listed.json()["items"][0])
        self.assertEqual(self.client.post(self.issuers_path, headers=self.headers, json={"name": "store"}).status_code, 409)
        rotated = self.client.post(f"{self.issuers_path}/{self.issuer['id']}/rotate", headers=self.headers, json={"expected_version": 1})
        self.assertEqual(rotated.status_code, 200, rotated.text)
        self.assertNotEqual(rotated.json()["secret"], self.issuer["secret"])
        self.assertEqual(self.client.post(f"{self.issuers_path}/{self.issuer['id']}/rotate", headers=self.headers,
                                          json={"expected_version": 1}).status_code, 409)
        user, token, _, _ = self.account("verification-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        self.assertEqual(self.client.get(self.issuers_path, headers={"Authorization": "Bearer " + token}).status_code, 403)

    def test_exchange_mints_a_bound_proof_and_retry_is_safe(self):
        signed = self.assertion(scope=["shipments.read", "orders.read"])
        first = self.exchange(signed)
        self.assertEqual(first.status_code, 201, first.text)
        value = first.json()
        self.assertEqual(value["operations"], ["orders.read", "shipments.read"])
        self.assertNotIn("cust-1001", first.text)
        self.assertEqual(self.exchange(signed).json()["verification_id"], value["verification_id"])  # lost-response retry
        self.assertEqual(self.sql("SELECT count(*) FROM customer_verifications"), "1")
        verified = self.proof()
        self.assertEqual(verified.subject, "cust-1001")
        self.assertIsNone(self.proof("payments.write"))  # only the asserted operations
        self.assertIsNone(self.proof(user="customer-b"))  # another actor of the same integration
        self.assertIsNone(self.proof(key=self.issue()))  # another integration
        other = self.post(conversation_id=None).json()["conversation_id"]
        self.denied(self.exchange(signed, conversation=other))  # replay into another conversation
        self.assertIsNone(self.proof(conversation=other))
        self.factory.create.reset_mock()

    def test_proving_the_same_customer_again_keeps_the_first_valid_proof(self):
        # The bubble does this on every page (EXT-09.D), while an earlier answer may still be bound to the first proof.
        first, second = (self.exchange(self.assertion()).json()["verification_id"] for _ in range(2))
        self.assertNotEqual(first, second)
        self.assertEqual(str(self.proof().proof_id), first)
        self.sql(f"UPDATE customer_verifications SET expires_at = now() - interval '1 second' WHERE id = '{first}'")
        self.assertEqual(str(self.proof().proof_id), second)
        # On the Chat API another customer may sign in within the same conversation: the last one counts.
        other = self.exchange(self.assertion(sub="cust-2002")).json()["verification_id"]
        verified = self.proof()
        self.assertEqual((str(verified.proof_id), verified.subject), (other, "cust-2002"))
        self.sql("UPDATE customer_verifications SET revoked_at = now()")
        self.assertIsNone(self.proof())

    def test_every_bad_assertion_gets_the_same_neutral_denial(self):
        now = int(time.time())
        org_b = self.account("verification-b")
        other_issuer = self.create_issuer(path=f"/api/v1/organizations/{org_b[2]}/verification-issuers",
                                          headers={"Authorization": "Bearer " + org_b[1]})
        cases = {
            "wrong secret": self.assertion(secret="x" * 43),
            "other org issuer": self.assertion(other_issuer),
            "wrong audience": self.assertion(aud="someone-else"),
            "expired": self.assertion(iat=now - 400, exp=now - 100),
            "too long lived": self.assertion(exp=now + 3600),
            "issued in the future": self.assertion(iat=now + 600, exp=now + 700),
            "no nonce": self.assertion(jti=None),
            "short nonce": self.assertion(jti="abc"),
            "other external user": self.assertion(external_user_id="customer-b"),
            "no scope": self.assertion(scope=None),
            "unsigned": jwt.encode({"iss": self.issuer["issuer"]}, None, algorithm="none"),
            "garbage": "not-a-jwt",
        }
        bodies = set()
        for label, signed in cases.items():
            with self.subTest(label):
                response = self.exchange(signed)
                self.denied(response)
                bodies.add(response.json()["error"]["message"])
        self.assertEqual(len(bodies), 1)
        self.assertEqual(self.sql("SELECT count(*) FROM customer_verifications"), "0")
        # Another actor's conversation is denied the same way, without confirming it exists.
        self.denied(self.exchange(self.assertion(external_user_id="customer-b"), user="customer-b"))
        self.denied(self.exchange(self.assertion(), conversation=str(uuid4())))

    def test_revocation_rotation_and_expiry_end_access(self):
        self.assertEqual(self.exchange(self.assertion()).status_code, 201)
        self.assertIsNotNone(self.proof())
        ended = self.client.post("/api/v1/chat/verification/revoke", headers={"Authorization": "Bearer " + self.key["api_key"]},
            json={"assistant_id": self.assistant["id"], "conversation_id": self.conversation, "external_user_id": "customer-a"})
        self.assertEqual((ended.status_code, ended.json()["revoked"]), (200, 1))
        self.assertIsNone(self.proof())
        self.assertEqual(self.exchange(self.assertion()).status_code, 201)
        self.sql("UPDATE customer_verifications SET expires_at = now() - interval '1 second' WHERE revoked_at IS NULL")
        self.assertIsNone(self.proof())
        self.assertEqual(self.exchange(self.assertion()).status_code, 201)
        rotated = self.client.post(f"{self.issuers_path}/{self.issuer['id']}/rotate", headers=self.headers, json={"expected_version": 1}).json()
        self.assertIsNone(self.proof())  # proofs minted with the old secret version stop working
        self.denied(self.exchange(self.assertion()))  # old secret refused
        self.assertEqual(self.exchange(self.assertion(rotated)).status_code, 201)
        revoked = self.client.post(f"{self.issuers_path}/{self.issuer['id']}/revoke", headers=self.headers, json={"expected_version": 2})
        self.assertEqual(revoked.json()["status"], "revoked")
        self.assertIsNone(self.proof())
        self.denied(self.exchange(self.assertion(rotated)))
        self.assertEqual(self.sql(f"SELECT ciphertext IS NULL FROM verification_issuers WHERE id='{self.issuer['id']}'"), "t")


class VerificationMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_rls_and_populated_downgrade_guard(self):
        self.migrate(command.downgrade, "0023")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        for table in ("verification_issuers", "customer_verifications"):
            self.assertEqual(self.sql(f"SELECT rowsecurity::text FROM pg_tables WHERE tablename='{table}'"), "true")
        org = self.sql("INSERT INTO organizations(name,slug) VALUES ('V','v-migration') RETURNING id")
        self.sql(f"INSERT INTO verification_issuers(org_id,public_id,name,created_by,updated_by,revoked_at) VALUES "
                 f"('{org}','vi_abcdefghijklmnop','x','{org}','{org}',now())")
        with self.assertRaises(Exception):
            self.migrate(command.downgrade, "0023")
        self.sql("DELETE FROM verification_issuers")
        self.sql(f"DELETE FROM organizations WHERE id='{org}'")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(AssertionUnitTests))
    if os.getenv("MR22_INTEGRATION") == "1":
        suite.addTests(loader.loadTestsFromTestCase(VerificationMigrationTests))
        names = sorted(name for name in vars(VerificationTests) if name.startswith("test_"))
        suite.addTests(VerificationTests(name) for name in names)
    return suite
