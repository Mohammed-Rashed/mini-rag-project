"""MR11_INTEGRATION=1 runs account and tenant tests on disposable PostgreSQL."""
import os
import unittest
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db.session import postgres_lifespan
from postgres_fixture import PostgresFixture
from routes.auth import router
from services.auth import hash_password, verify_password

PASSWORD = "test-password-12345"


class PasswordTests(unittest.TestCase):
    def test_salted_password_hash_and_verification(self):
        first, second = hash_password(PASSWORD), hash_password(PASSWORD)
        self.assertNotEqual(first, second)
        self.assertNotIn(PASSWORD, first)
        self.assertTrue(verify_password(PASSWORD, first))
        self.assertFalse(verify_password("wrong", first))
        self.assertFalse(verify_password(PASSWORD, "bad-hash"))


@unittest.skipUnless(os.getenv("MR11_INTEGRATION") == "1", "requires disposable PostgreSQL")
class AuthTests(PostgresFixture, unittest.TestCase):
    def setUp(self):
        # Later migrations add user FKs (e.g. api_keys); these empty tables
        # prevent TRUNCATE even in this class-owned disposable database.
        self.sql("DELETE FROM auth_sessions; DELETE FROM memberships; DELETE FROM users")
        self.sql("DELETE FROM organizations WHERE slug != 'legacy'")

        @asynccontextmanager
        async def lifespan(app):
            async with postgres_lifespan(app, SecretStr(self.app_url)):
                yield

        app = FastAPI(lifespan=lifespan)
        app.state.registration_open = True  # EXT-03.H: closed on a real server
        app.include_router(router)
        self.client = TestClient(app).__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def request(self, method, path, status=200, token=None, **kwargs):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        result = self.client.request(method, "/api/v1" + path, headers=headers, **kwargs)
        self.assertEqual(result.status_code, status, result.text)
        return result.json() if result.content else None

    def account(self, label):
        email = label + "@example.test"
        user = self.request("POST", "/auth/register", 201, json={"email": email, "password": PASSWORD})
        session = self.request("POST", "/auth/login", json={"email": email, "password": PASSWORD})
        return user, session

    def test_register_login_rotate_and_revoke(self):
        user, session = self.account("person")
        self.assertEqual(user["email"], "person@example.test")
        self.request("POST", "/auth/register", 409,
                     json={"email": " PERSON@EXAMPLE.TEST ", "password": PASSWORD})
        self.request("POST", "/auth/login", 401, json={"email": user["email"], "password": "incorrect"})
        self.request("POST", "/auth/login", 401, json={"email": "missing@example.test", "password": PASSWORD})
        access, refresh = session["access_token"], session["refresh_token"]
        self.assertEqual(self.request("GET", "/me", token=access)["id"], user["id"])
        self.request("GET", "/me", 401, token=refresh)
        self.request("GET", "/me", 401)
        self.request("POST", "/auth/refresh", 401, json={"refresh_token": access})
        stored = self.sql("SELECT password_hash FROM users")
        self.assertNotIn(PASSWORD, stored)
        self.assertTrue(verify_password(PASSWORD, stored))
        for raw in (access, refresh):
            self.assertNotIn(raw, self.sql("SELECT access_digest, refresh_digest FROM auth_sessions"))

        def rotate():
            return self.client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: rotate(), range(2)))
        self.assertEqual(sorted(r.status_code for r in results), [200, 401])
        rotated = next(r.json() for r in results if r.status_code == 200)
        self.request("GET", "/me", 401, token=access)
        self.request("GET", "/me", token=rotated["access_token"])
        self.request("POST", "/auth/logout", 204, json={"refresh_token": rotated["refresh_token"]})
        self.request("GET", "/me", 401, token=rotated["access_token"])
        self.request("POST", "/auth/refresh", 401, json={"refresh_token": rotated["refresh_token"]})

    def test_browser_cookie_session_survives_reload_and_resists_csrf(self):
        from types import SimpleNamespace
        from helpers.config import get_settings
        # TestClient speaks plain HTTP to "testserver"; Secure cookies would not be resent.
        self.client.app.dependency_overrides[get_settings] = lambda: SimpleNamespace(AUTH_COOKIE_SECURE=False)
        self.request("POST", "/auth/register", 201, json={"email": "browser@example.test", "password": PASSWORD})
        mode = {"X-Auth-Mode": "cookie"}
        login = self.client.post("/api/v1/auth/login", headers=mode,
                                 json={"email": "browser@example.test", "password": PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        self.assertNotIn("refresh_token", login.json())
        header = login.headers["set-cookie"].lower()
        for part in ("mr_refresh=", "httponly", "samesite=strict", "path=/api/v1/auth"):
            self.assertIn(part, header)
        first = self.client.cookies.get("mr_refresh")
        # A "reload": no access token in memory, only the cookie.
        for headers in ({}, {**mode, "Origin": "https://evil.example"}, {**mode, "Sec-Fetch-Site": "cross-site"}):
            rejected = self.client.post("/api/v1/auth/refresh", headers=headers)
            self.assertIn(rejected.status_code, (401, 403), rejected.text)
        self.assertEqual(self.client.cookies.get("mr_refresh"), first)
        restored = self.client.post("/api/v1/auth/refresh", headers={**mode, "Origin": "http://testserver"})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertNotIn("refresh_token", restored.json())
        self.assertNotEqual(self.client.cookies.get("mr_refresh"), first)
        self.request("GET", "/me", token=restored.json()["access_token"])
        current = self.client.cookies.get("mr_refresh")
        # The rotated-away cookie value cannot be replayed, and failure clears the cookie.
        self.client.cookies.clear()
        self.client.cookies.set("mr_refresh", first)
        replay = self.client.post("/api/v1/auth/refresh", headers=mode)
        self.assertEqual(replay.status_code, 401, replay.text)
        self.assertIn("mr_refresh=", replay.headers.get("set-cookie", ""))
        self.client.cookies.clear()
        self.client.cookies.set("mr_refresh", current)
        logout = self.client.post("/api/v1/auth/logout", headers=mode)
        self.assertEqual(logout.status_code, 204, logout.text)
        # The server deletes its own Path=/api/v1/auth cookie (the test jar copy above was set by hand).
        self.assertRegex(logout.headers.get("set-cookie", "").lower(), r"mr_refresh=.*max-age=0.*path=/api/v1/auth")
        self.request("GET", "/me", 401, token=restored.json()["access_token"])
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers=mode).status_code, 401)

    def test_expired_and_disabled_accounts_fail_closed(self):
        user, session = self.account("expired")
        self.sql("UPDATE auth_sessions SET access_expires_at = now() - interval '1 second'")
        self.request("GET", "/me", 401, token=session["access_token"])
        self.sql("UPDATE auth_sessions SET refresh_expires_at = now() - interval '1 second'")
        self.request("POST", "/auth/refresh", 401, json={"refresh_token": session["refresh_token"]})
        session = self.request("POST", "/auth/login", json={"email": user["email"], "password": PASSWORD})
        self.sql("UPDATE users SET status = 'DISABLED'")
        self.request("GET", "/me", 401, token=session["access_token"])
        self.request("POST", "/auth/refresh", 401, json={"refresh_token": session["refresh_token"]})

    def test_membership_isolation_and_revocation(self):
        owner, owner_session = self.account("owner")
        member, member_session = self.account("member")
        other, other_session = self.account("other")
        a, b, c = [session["access_token"] for session in (owner_session, member_session, other_session)]
        org = self.request("POST", "/organizations", 201, a, json={"name": "Alpha", "slug": "alpha"})
        private = self.request("POST", "/organizations", 201, c, json={"name": "Private", "slug": "private"})
        self.assertEqual(org["role"], "OWNER")
        self.assertEqual(self.request("GET", "/organizations", token=a), [org])
        self.assertEqual(self.request("GET", "/organizations", token=b), [])
        path = f"/organizations/{org['id']}/members"
        self.request("GET", path, 404, token=b)
        self.request("GET", f"/organizations/{private['id']}/members", 404, token=a)
        self.request("GET", "/organizations/00000000-0000-4000-8000-000000000001/members", 404, token=a)
        target = path + "/" + member["id"]
        self.request("PUT", target, 204, a, json={"role": "VIEWER"})
        self.assertEqual(self.request("GET", "/me", token=b)["memberships"][0]["role"], "VIEWER")
        self.request("GET", path, 403, token=b)
        self.request("PUT", target, 403, b, json={"role": "ADMIN"})
        self.request("PUT", target, 403, a, json={"role": "OWNER"})
        self.request("PUT", target, 204, a, json={"role": "ADMIN"})
        self.assertEqual(len(self.request("GET", path, token=b)), 2)
        self.request("DELETE", target, 403, token=b)
        self.request("DELETE", path + "/" + owner["id"], 404, token=a)
        self.request("DELETE", target, 204, token=a)
        self.request("GET", path, 404, token=b)
        self.assertEqual(self.request("GET", "/organizations", token=b), [])
        self.sql("UPDATE organizations SET status='DISABLED' WHERE slug='alpha'")
        self.request("GET", path, 404, token=a)

    def test_private_validation_and_read_only(self):
        invalid = self.client.post("/api/v1/auth/register",
                                   json={"email": "invalid", "password": {"private": "secret"}})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn("secret", invalid.text)
        self.request("POST", "/auth/register", 422, json={"email": "bad\x00@example.test", "password": PASSWORD})
        self.client.app.state.migration_read_only = True
        self.request("POST", "/auth/register", 503, json={"email": "a@example.test", "password": PASSWORD})
