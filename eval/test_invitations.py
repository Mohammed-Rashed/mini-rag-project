"""EXT-03.G: joining a team with a one-time link. MR11_INTEGRATION=1 runs these on disposable PostgreSQL."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from helpers.config import get_settings
from routes import invitations
from test_auth import PASSWORD, AuthTests

OTHER = "another-password-12345"


class InvitationTests(AuthTests):
    def setUp(self):
        self.sql("DELETE FROM member_invitations")
        super().setUp()
        self.client.app.include_router(invitations.router)
        self.owner = self.account("owner")[1]["access_token"]
        self.org = self.request("POST", "/organizations", 201, self.owner, json={"name": "متجر نور", "slug": "nour"})
        self.path = f"/organizations/{self.org['id']}/invitations"

    def invite(self, email="mona@example.test", role="AGENT", status=201, token=None):
        return self.request("POST", self.path, status, token or self.owner, json={"email": email, "role": role})

    def preview(self, link, status=200):
        return self.request("POST", "/auth/invitations/preview", status, json={"token": link["token"]})

    def accept(self, link, status=200, password=PASSWORD):
        return self.request("POST", "/auth/invitations/accept", status, json={"token": link["token"], "password": password})

    def stops(self, link, status=404):
        """Neither looking nor joining works, whatever the password, and no account is made."""
        accounts = self.sql("SELECT count(*) FROM users")
        self.preview(link, status)
        self.accept(link, status)
        self.accept(link, status, "short")
        self.assertEqual(self.sql("SELECT count(*) FROM users"), accounts)

    def open(self):
        return [(row["email"], row["role"], row["expired"]) for row in self.request("GET", self.path, token=self.owner)]

    def team(self):
        members = self.request("GET", f"/organizations/{self.org['id']}/members", token=self.owner)
        return {member["email"]: member["role"] for member in members}

    def companies(self, session):
        return {org["slug"]: org["role"] for org in self.request("GET", "/organizations", token=session["access_token"])}

    def test_a_new_person_chooses_a_password_and_is_in_the_team(self):
        link = self.invite(" Mona@Example.test ")
        self.assertRegex(link["token"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual((link["email"], link["role"], link["expired"]), ("mona@example.test", "AGENT", False))
        left = datetime.fromisoformat(link["expires_at"]) - datetime.now(timezone.utc)
        self.assertTrue(timedelta(days=6, hours=23) < left <= timedelta(days=7), left)
        self.assertNotIn(link["token"], self.sql("SELECT * FROM member_invitations"))
        self.assertNotIn("token", self.request("GET", self.path, token=self.owner)[0])
        shown = {"organization": {"name": "متجر نور", "slug": "nour"}, "email": "mona@example.test", "role": "AGENT", "has_account": False}
        self.assertEqual([self.preview(link), self.preview(link)], [shown, shown])
        self.accept(link, 422, "elevenchars")
        self.assertEqual((self.sql("SELECT count(*) FROM users"), self.open()), ("1", [("mona@example.test", "AGENT", False)]))
        joined = self.accept(link)
        me = self.request("GET", "/me", token=joined["access_token"])
        self.assertEqual((me["email"], me["memberships"]), ("mona@example.test", [{**self.org, "role": "AGENT"}]))
        self.assertEqual((self.team(), self.open()), ({"owner@example.test": "OWNER", "mona@example.test": "AGENT"}, []))
        self.request("POST", "/auth/login", json={"email": "mona@example.test", "password": PASSWORD})
        self.assertEqual(self.sql("SELECT accepted_by = (SELECT id FROM users WHERE email = 'mona@example.test') FROM member_invitations"), "t")

    def test_a_link_works_once(self):
        link = self.invite()
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda password: self.client.post("/api/v1/auth/invitations/accept",
                json={"token": link["token"], "password": password}), (PASSWORD, OTHER)))
        self.assertEqual(sorted(answer.status_code for answer in answers), [200, 410])
        self.stops(link, 410)
        joined = next(answer.json() for answer in answers if answer.status_code == 200)
        mona = self.request("GET", "/me", token=joined["access_token"])["id"]
        self.request("DELETE", f"/organizations/{self.org['id']}/members/{mona}", 204, self.owner)
        self.stops(link, 410)  # somebody who was removed does not come back with it
        self.assertEqual((self.companies(joined), self.team()), ({}, {"owner@example.test": "OWNER"}))
        self.accept(self.invite(role="VIEWER"), password=PASSWORD if answers[0].status_code == 200 else OTHER)
        self.assertEqual(self.companies(joined), {"nour": "VIEWER"})

    def test_somebody_with_an_account_joins_with_their_own_password(self):
        _, mona = self.account("mona")
        self.request("POST", "/organizations", 201, mona["access_token"], json={"name": "Hers", "slug": "hers"})
        before = self.sql("SELECT password_hash FROM users WHERE email = 'mona@example.test'")
        link = self.invite(role="EDITOR")
        # Anybody can register any address, so an invitation alone gives its account nothing.
        self.assertEqual((self.companies(mona), "mona@example.test" in self.team()), ({"hers": "OWNER"}, False))
        self.assertTrue(self.preview(link)["has_account"])
        for wrong in (OTHER, "short"):
            self.accept(link, 401, wrong)
        self.assertEqual((self.companies(mona), len(self.open())), ({"hers": "OWNER"}, 1))
        self.sql("UPDATE users SET status = 'DISABLED' WHERE email = 'mona@example.test'")
        self.accept(link, 401)
        self.sql("UPDATE users SET status = 'ACTIVE' WHERE email = 'mona@example.test'")
        joined = self.accept(link)
        self.assertEqual(self.companies(joined), {"hers": "OWNER", "nour": "EDITOR"})
        self.assertEqual(self.sql("SELECT password_hash FROM users WHERE email = 'mona@example.test'"), before)

    def test_a_replaced_a_cancelled_and_an_expired_link_stop_working(self):
        first, second = self.invite(), self.invite(role="ADMIN")
        self.assertEqual(self.open(), [("mona@example.test", "ADMIN", False)])
        self.stops(first)
        self.assertEqual(self.preview(second)["role"], "ADMIN")
        self.request("DELETE", f"{self.path}/{second['id']}", 204, self.owner)
        self.stops(second)
        self.request("DELETE", f"{self.path}/{second['id']}", 404, self.owner)
        third = self.invite()
        self.sql("UPDATE member_invitations SET expires_at = now() - interval '1 second'")
        self.stops(third)
        self.assertEqual(self.open(), [("mona@example.test", "AGENT", True)])
        self.accept(self.invite())
        self.assertEqual((self.open(), self.team()["mona@example.test"]), ([], "AGENT"))

    def test_a_link_opened_before_the_account_existed_asks_for_its_password(self):
        cedar = self.account("cedar")[1]["access_token"]
        other = self.request("POST", "/organizations", 201, cedar, json={"name": "Cedar", "slug": "cedar"})
        here, there = self.invite(), self.request("POST", f"/organizations/{other['id']}/invitations", 201, cedar,
                                                  json={"email": "mona@example.test", "role": "VIEWER"})
        self.assertEqual([self.preview(link)["has_account"] for link in (here, there)], [False, False])
        with ThreadPoolExecutor(max_workers=2) as pool:  # both at once: one makes the account, and its password is the one that counts
            answers = list(pool.map(lambda pair: self.client.post("/api/v1/auth/invitations/accept",
                json={"token": pair[0]["token"], "password": pair[1]}), ((here, PASSWORD), (there, OTHER))))
        self.assertEqual(sorted(answer.status_code for answer in answers), [200, 401])
        late, password = (there, PASSWORD) if answers[0].status_code == 200 else (here, OTHER)
        self.assertTrue(self.preview(late)["has_account"])
        self.assertEqual(self.companies(self.accept(late, password=password)), {"nour": "AGENT", "cedar": "VIEWER"})

    def test_only_the_owner_invites_and_only_to_their_own_company(self):
        link = self.invite("late@example.test")
        for role in ("ADMIN", "EDITOR", "VIEWER", "AGENT"):
            user, session = self.account(role.lower())
            self.request("PUT", f"/organizations/{self.org['id']}/members/{user['id']}", 204, self.owner, json={"role": role})
            with self.subTest(role=role):
                self.invite(status=403, token=session["access_token"])
                self.request("GET", self.path, 403, session["access_token"])
                self.request("DELETE", f"{self.path}/{link['id']}", 403, session["access_token"])
        stranger = self.account("stranger")[1]["access_token"]
        theirs = self.request("POST", "/organizations", 201, stranger, json={"name": "Theirs", "slug": "theirs"})
        self.invite(status=404, token=stranger)
        self.request("GET", self.path, 404, stranger)
        self.request("DELETE", f"{self.path}/{link['id']}", 404, stranger)
        self.request("DELETE", f"/organizations/{theirs['id']}/invitations/{link['id']}", 404, stranger)
        self.assertEqual(self.request("GET", f"/organizations/{theirs['id']}/invitations", token=stranger), [])
        self.request("GET", self.path, 401)
        self.invite(role="OWNER", status=403)
        for email in ("owner@example.test", " ADMIN@example.test"):
            self.invite(email, status=409)  # already in the team
        for email in ("not-an-email", "a b@example.test", "منى@example.test"):
            self.invite(email, status=422)
        self.assertEqual(self.open(), [("late@example.test", "AGENT", False)])

    def test_open_invitations_are_limited(self):
        self.accept(self.invite("joined@example.test"))
        self.sql(f"""INSERT INTO member_invitations(org_id, email, role, token_digest, created_by, expires_at)
            SELECT '{self.org['id']}', 'p' || n || '@example.test', 'VIEWER', 'digest' || n, (SELECT id FROM users WHERE email = 'owner@example.test'),
            now() + interval '1 day' FROM generate_series(1, 49) n""")
        self.invite("last@example.test")
        self.invite("more@example.test", status=429)
        self.invite("p1@example.test")  # a new link for one of them is not one more
        self.assertEqual(len(self.open()), 50)

    def test_bad_requests_reveal_nothing_and_change_nothing(self):
        link = self.invite()
        for token in ("", "x", "a" * 43, "م" * 43, link["token"] + "a", link["token"][:-1] + "\n"):
            self.stops({"token": token})
        for body in ({"token": {"private": "secret"}, "password": "secret"}, {"token": link["token"], "password": ["secret"]}, {}):
            answer = self.client.post("/api/v1/auth/invitations/accept", json=body)
            self.assertEqual((answer.status_code, "secret" in answer.text), (422, False))
        for password in ("", "a" * 1025):
            self.accept(link, 422, password)
        self.sql("UPDATE organizations SET status = 'DISABLED' WHERE slug = 'nour'")
        self.stops(link)
        self.sql("UPDATE organizations SET status = 'ACTIVE' WHERE slug = 'nour'")
        self.client.app.state.migration_read_only = True
        self.accept(link, 503)
        self.invite("later@example.test", status=503)
        self.request("DELETE", f"{self.path}/{link['id']}", 503, self.owner)
        self.client.app.state.migration_read_only = False
        self.accept(link)
        self.assertEqual(self.sql("SELECT has_table_privilege('mini_rag_tenant', 'member_invitations', 'SELECT, INSERT, UPDATE, DELETE')"), "f")

    def test_joining_in_the_browser_signs_in_with_the_cookie(self):
        self.client.app.dependency_overrides[get_settings] = lambda: SimpleNamespace(AUTH_COOKIE_SECURE=False)
        link, mode = self.invite(), {"X-Auth-Mode": "cookie"}
        def send(**headers):
            return self.client.post("/api/v1/auth/invitations/accept", headers={**mode, **headers}, json={"token": link["token"], "password": PASSWORD})
        for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(send(**headers).status_code, 403)
        joined = send(Origin="http://testserver")
        self.assertEqual(joined.status_code, 200, joined.text)
        self.assertNotIn("refresh_token", joined.json())
        self.assertEqual(joined.headers["cache-control"], "no-store")
        for part in ("mr_refresh=", "httponly", "samesite=strict", "path=/api/v1/auth"):
            self.assertIn(part, joined.headers["set-cookie"].lower())
        renewed = self.client.post("/api/v1/auth/refresh", headers=mode)
        self.assertEqual(self.request("GET", "/me", token=renewed.json()["access_token"])["email"], "mona@example.test")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    if os.getenv("MR11_INTEGRATION") == "1":
        suite.addTests(InvitationTests(name) for name in sorted(vars(InvitationTests)) if name.startswith("test_"))
    return suite
