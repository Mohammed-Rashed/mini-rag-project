"""EXT-03.H: a company starts with a link for its owner, and registration is closed.
MR11_INTEGRATION=1 runs these on disposable PostgreSQL."""
import asyncio
import json
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from repositories.membership_repository import MembershipRepository
from routes import companies, invitations, knowledge_bases, usage
from services.usage_policy import UsageLimits
from test_auth import PASSWORD, AuthTests

OTHER = "another-password-12345"
LIMITS = UsageLimits(enabled=True, request_limit=500, cost_limit_micro=2_000_000, pricing=dict(
    version="reviewed-1", generation_provider="COHERE", generation_model="g", embedding_provider="OPENAI", embedding_model="e",
    input_per_million_micro=2_500_000, output_per_million_micro=10_000_000, embedding_per_million_micro=0)).model_dump()


class CompanyTests(AuthTests):
    def setUp(self):
        self.sql("DELETE FROM usage_policies; DELETE FROM knowledge_bases; DELETE FROM member_invitations")
        super().setUp()
        self.app = self.client.app
        for module in (invitations, companies, usage, knowledge_bases):
            self.app.include_router(module.router)
        self.boss = self.account("boss")[1]["access_token"]
        self.sanad = self.request("POST", "/organizations", 201, self.boss, json={"name": "سند", "slug": "sanad"})
        self.app.state.platform_company, self.app.state.registration_open = "sanad", False
        self.path = f"/organizations/{self.sanad['id']}/companies"
        self.set_limits()

    def set_limits(self, **changes):
        self.sql(f"""INSERT INTO usage_policies(org_id, limits) VALUES ('{self.sanad['id']}', '{json.dumps({**LIMITS, **changes})}')
            ON CONFLICT (org_id) DO UPDATE SET limits = excluded.limits, revision = usage_policies.revision + 1""")

    def invite(self, status=201, token=None, **changes):
        body = {"name": "متجر نور", "slug": "nour", "email": "mona@example.test", **changes}
        answer = self.client.post("/api/v1" + self.path, headers={"Authorization": f"Bearer {token or self.boss}"}, json=body)
        self.assertEqual(answer.status_code, status, answer.text)
        if status == 201:
            self.assertEqual(answer.headers["cache-control"], "no-store")  # it holds the link
        return answer.json()

    def preview(self, link, status=200):
        return self.request("POST", "/auth/invitations/preview", status, json={"token": link["token"]})

    def accept(self, link, status=200, password=PASSWORD):
        return self.request("POST", "/auth/invitations/accept", status, json={"token": link["token"], "password": password})

    def cancel(self, link, status=204, token=None):
        return self.request("DELETE", f"{self.path}/invitations/{link['id']}", status, token or self.boss)

    def listed(self):
        """({company: owner}, [open links])"""
        page = self.request("GET", self.path, token=self.boss)
        owners = {c["slug"]: c["owner"] for c in page["companies"]}
        self.assertEqual(len(owners), len(page["companies"]))  # each one once, whoever else is in its team
        return owners, [(i["slug"], i["email"], i["expired"]) for i in page["invitations"]]

    def traces(self):
        """Everything that joining would make."""
        return self.sql("""SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM organizations), (SELECT count(*) FROM memberships),
            (SELECT count(*) FROM usage_policies), (SELECT count(*) FROM auth_sessions)""")

    def stops(self, link, status=404):
        before = self.traces()
        self.preview(link, status)
        self.accept(link, status)
        self.assertEqual(self.traces(), before)

    def test_the_owner_joins_and_the_company_is_ready(self):
        before = self.traces()
        link = self.invite(name="  متجر نور ", email=" Mona@Example.test ")
        self.assertRegex(link["token"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual({key: link[key] for key in ("name", "slug", "email", "role", "expired")},
                         {"name": "متجر نور", "slug": "nour", "email": "mona@example.test", "role": "OWNER", "expired": False})
        left = datetime.fromisoformat(link["expires_at"]) - datetime.now(timezone.utc)
        self.assertTrue(timedelta(days=6, hours=23) < left <= timedelta(days=7), left)
        self.assertNotIn(link["token"], self.sql("SELECT * FROM member_invitations"))
        self.assertNotIn("token", self.request("GET", self.path, token=self.boss)["invitations"][0])
        self.assertEqual(self.preview(link), {"organization": {"name": "متجر نور", "slug": "nour"}, "email": "mona@example.test",
                                              "role": "OWNER", "has_account": False})
        self.accept(link, 422, "elevenchars")
        self.assertEqual((self.traces(), self.listed()), (before, ({"sanad": "boss@example.test"}, [("nour", "mona@example.test", False)])))

        mona = self.accept(link)["access_token"]
        me = self.request("GET", "/me", token=mona)
        nour = me["memberships"][0]["id"]
        self.assertEqual((me["email"], me["memberships"]), ("mona@example.test", [{"id": nour, "name": "متجر نور", "slug": "nour", "role": "OWNER"}]))
        self.assertEqual(self.listed(), ({"nour": "mona@example.test", "sanad": "boss@example.test"}, []))
        self.assertEqual(self.request("GET", self.path, token=self.boss)["companies"][0]["id"], nour)  # the newest is first
        # Her company works: limits, content and her own team. It is not the platform's, and the platform's owner is not in it.
        self.assertEqual(self.request("GET", f"/organizations/{nour}/usage", token=mona)["policy"], {"revision": 1, "limits": LIMITS})
        self.request("POST", f"/organizations/{nour}/knowledge-bases", 201, mona, json={"public_id": "files", "name": "Files"})
        self.request("POST", f"/organizations/{nour}/invitations", 201, mona, json={"email": "ali@example.test", "role": "AGENT"})
        self.request("GET", f"/organizations/{nour}/companies", 404, mona)
        for path in ("members", "usage", "knowledge-bases", "invitations"):
            self.request("GET", f"/organizations/{nour}/{path}", 404, self.boss)
        self.assertEqual(self.request("POST", "/auth/login", json={"email": "mona@example.test", "password": PASSWORD})["token_type"], "bearer")
        self.sql(f"UPDATE organizations SET status = 'DISABLED' WHERE id = '{nour}'")  # closed on the server
        self.assertEqual(self.listed()[0], {"sanad": "boss@example.test"})

    def test_somebody_with_an_account_uses_its_password(self):
        self.accept(self.invite())
        link = self.invite(name="Cedar", slug="cedar")
        self.assertTrue(self.preview(link)["has_account"])
        before = self.traces()
        self.accept(link, 401, OTHER)
        self.assertEqual(self.traces(), before)
        joined = self.accept(link)
        self.assertEqual({org["slug"]: org["role"] for org in self.request("GET", "/organizations", token=joined["access_token"])},
                         {"cedar": "OWNER", "nour": "OWNER"})

    def test_a_link_starts_one_company(self):
        link, create = self.invite(), MembershipRepository.create

        async def slowly(*args):
            company = await create(*args)
            await asyncio.sleep(1)  # meanwhile the other use of the link arrives, and has to wait for this one
            return company
        with patch.object(MembershipRepository, "create", slowly), ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda password: self.client.post("/api/v1/auth/invitations/accept",
                json={"token": link["token"], "password": password}), (PASSWORD, OTHER)))
        self.assertEqual(sorted(answer.status_code for answer in answers), [200, 410])
        self.stops(link, 410)
        self.assertEqual(self.sql("SELECT count(*) FROM organizations WHERE slug = 'nour'"), "1")
        self.cancel(link, 404)  # what started stays
        self.assertIn("nour", self.listed()[0])

    def test_a_replaced_a_cancelled_and_an_expired_link_stop_working(self):
        first, second = self.invite(), self.invite(name="Nour Store")
        self.assertEqual(self.listed()[1], [("nour", "mona@example.test", False)])
        self.stops(first)
        self.assertEqual(self.preview(second)["organization"]["name"], "Nour Store")
        self.cancel(second)
        self.stops(second)
        self.cancel(second, 404)
        third = self.invite()
        self.sql("UPDATE member_invitations SET expires_at = now() - interval '1 second'")
        self.stops(third)
        self.assertEqual(self.listed(), ({"sanad": "boss@example.test"}, [("nour", "mona@example.test", True)]))
        self.accept(self.invite())
        self.assertEqual(self.listed()[1], [])

    def test_a_name_in_links_belongs_to_one_company(self):
        for slug in ("sanad", "legacy"):
            self.assertEqual(self.invite(409, slug=slug)["detail"], "Company address already taken")
        link = self.invite()
        self.invite(409, email="other@example.test")  # promised to Mona, whose link goes on working
        self.preview(link)
        self.sql("INSERT INTO organizations(name, slug) VALUES ('Quicker', 'nour')")
        before = self.traces()
        self.accept(link, 404)
        self.assertEqual((self.traces(), len(self.listed()[1])), (before, 1))
        self.invite(409)
        self.cancel(link)
        self.sql("DELETE FROM organizations WHERE slug = 'nour'")
        self.assertEqual(self.accept(self.invite(email="other@example.test"))["token_type"], "bearer")

    def test_only_the_owner_of_the_platforms_company_comes_here(self):
        link = self.invite()
        self.app.state.registration_open = True
        stranger = self.account("stranger")[1]["access_token"]
        theirs = self.request("POST", "/organizations", 201, stranger, json={"name": "Theirs", "slug": "theirs"})
        tries = [(404, stranger, self.path), (404, stranger, f"/organizations/{theirs['id']}/companies"), (401, None, self.path)]
        for role in ("ADMIN", "EDITOR", "VIEWER", "AGENT"):
            user, session = self.account(role.lower())
            self.sql(f"INSERT INTO memberships(org_id, user_id, role) VALUES ('{self.sanad['id']}', '{user['id']}', '{role}')")
            tries.append((403, session["access_token"], self.path))
        body = {"name": "New", "slug": "new", "email": "new@example.test"}
        for status, token, path in tries:
            with self.subTest(status=status, path=path):
                self.request("GET", path, status, token)
                self.request("POST", path, status, token, json=body)
                self.request("DELETE", f"{path}/invitations/{link['id']}", status, token)
        self.assertEqual([org.get("platform") for token in (self.boss, stranger, tries[3][1])
                          for org in self.request("GET", "/me", token=token)["memberships"]], [True, None, True])
        for platform in ("theirs", "", None):  # the setting decides, whoever was the platform before
            self.app.state.platform_company = platform
            self.request("GET", self.path, 404, self.boss)
            self.invite(404, slug="new")
            self.assertEqual([org.get("platform") for org in self.request("GET", "/me", token=self.boss)["memberships"]], [None])
        self.app.state.platform_company = "sanad"
        self.assertEqual(self.listed()[1], [("nour", "mona@example.test", False)])

    def test_team_and_company_links_are_kept_apart(self):
        team = f"/organizations/{self.sanad['id']}/invitations"
        company, member = self.invite(), self.request("POST", team, 201, self.boss, json={"email": "mona@example.test", "role": "ADMIN"})
        self.assertEqual([row["id"] for row in self.request("GET", team, token=self.boss)], [member["id"]])
        self.assertEqual(len(self.listed()[1]), 1)
        self.request("DELETE", f"{team}/{company['id']}", 404, self.boss)
        self.cancel(member, 404)
        # The table itself refuses an owner's link to a company that exists, and a company without its limits.
        for change in (f"role = 'OWNER' WHERE id = '{member['id']}'", f"limits = NULL WHERE id = '{company['id']}'",
                       f"role = 'ADMIN' WHERE id = '{company['id']}'",
                       f"org_id = '{self.sanad['id']}', email = 'nobody-else@example.test' WHERE id = '{company['id']}'"):
            with self.subTest(change=change), self.assertRaises(subprocess.CalledProcessError):
                self.sql(f"UPDATE member_invitations SET {change}")
        mona = self.accept(member)["access_token"]
        self.accept(company)
        self.assertEqual({org["slug"]: org["role"] for org in self.request("GET", "/organizations", token=mona)}, {"nour": "OWNER", "sanad": "ADMIN"})

    def test_a_company_starts_with_the_limits_of_the_platform(self):
        link = self.invite()
        self.set_limits(request_limit=5)
        nour = self.request("GET", "/me", token=(mona := self.accept(link)["access_token"]))["memberships"][0]["id"]
        self.assertEqual(self.request("GET", f"/organizations/{nour}/usage", token=mona)["policy"]["limits"], LIMITS)  # as promised
        for limit in (5, 7):  # a new link for the same company takes the newer limits
            self.set_limits(request_limit=limit)
            self.invite(name="Cedar", slug="cedar")
            self.assertEqual(self.sql("SELECT limits->>'request_limit' FROM member_invitations WHERE company_slug = 'cedar'"), str(limit))
        before = self.sql("SELECT count(*) FROM member_invitations")
        self.set_limits(enabled=False)
        self.assertEqual(self.invite(409, slug="paused")["detail"], "limits_not_set")
        self.sql(f"DELETE FROM usage_policies WHERE org_id = '{self.sanad['id']}'")
        self.assertEqual(self.invite(409, slug="missing")["detail"], "limits_not_set")
        self.assertEqual(self.sql("SELECT count(*) FROM member_invitations"), before)

    def test_registration_is_closed_unless_the_server_opens_it(self):
        account, company = {"email": "walkin@example.test", "password": PASSWORD}, {"name": "Walk in", "slug": "walk-in"}
        before = self.traces()
        self.request("POST", "/auth/register", 403, json=account)
        self.request("POST", "/organizations", 403, self.boss, json=company)
        del self.app.state.registration_open  # closed is also what a server without the setting does
        self.request("POST", "/auth/register", 403, json=account)
        self.request("POST", "/organizations", 403, self.boss, json=company)
        self.assertEqual(self.traces(), before)
        self.accept(self.invite())  # a link still makes an account
        self.app.state.registration_open = True
        self.request("POST", "/auth/register", 201, json=account)
        self.request("POST", "/organizations", 201, self.boss, json=company)
        self.app.state.platform_company = "not-made-yet"  # nobody becomes the platform's owner by being the first to ask
        self.request("POST", "/organizations", 409, self.boss, json={"name": "Mine", "slug": "not-made-yet"})

    def test_bad_requests_change_nothing(self):
        before = self.sql("SELECT count(*) FROM member_invitations")
        for change in ({"slug": "Nour"}, {"slug": "no space"}, {"slug": "نور"}, {"slug": "-nour"}, {"slug": ""}, {"slug": "a" * 64}, {"name": "  "},
                       {"name": "a" * 101}, {"email": "not-an-email"}, {"email": "منى@example.test"}, {"role": "OWNER"}, {"limits": {}}):
            with self.subTest(change=change):
                self.invite(422, **change)
        self.app.state.migration_read_only = True
        self.invite(503)
        self.app.state.migration_read_only = False
        link = self.invite()
        self.app.state.migration_read_only = True
        self.cancel(link, 503)
        self.accept(link, 503)
        self.app.state.migration_read_only = False
        self.assertEqual(self.sql("SELECT count(*) FROM member_invitations"), str(int(before) + 1))

    def test_the_real_application_reads_both_settings(self):
        import main
        from helpers.config import Settings
        env = {"APP_NAME": "companies-test", "APP_VERSION": "1", "OPENAI_API_KEY": "synthetic", "FILE_ALLOWED_TYPES": '["text/plain"]', "FILE_MAX_SIZE": "1",
               "FILE_DEFAULT_CHUNK_SIZE": "65536", "DB_BACKEND": "POSTGRES", "DATABASE_URL": self.app_url, "VECTOR_DB_BACKEND": "QDRANT"}
        account = {"email": "walkin@example.test", "password": PASSWORD}
        for settings, register, companies_page, platform in (({}, 403, 404, None), ({"PLATFORM_COMPANY": ""}, 403, 404, None),
                ({"PLATFORM_COMPANY": "sanad", "REGISTRATION_OPEN": "true"}, 201, 200, True)):
            with self.subTest(settings=settings), patch.dict(os.environ, {**env, **settings}, clear=True), patch.dict(Settings.model_config, env_file=None), \
                 patch.object(main, "configure_llm_clients"), patch.object(main, "VectorDBProviderFactory"), TestClient(main.app) as client:
                headers = {"Authorization": f"Bearer {self.boss}"}
                self.assertEqual(client.post("/api/v1/auth/register", json=account).status_code, register)
                self.assertEqual(client.get("/api/v1" + self.path, headers=headers).status_code, companies_page)
                self.assertEqual(client.get("/api/v1/me", headers=headers).json()["memberships"][0].get("platform"), platform)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    if os.getenv("MR11_INTEGRATION") == "1":
        suite.addTests(CompanyTests(name) for name in sorted(vars(CompanyTests)) if name.startswith("test_"))
    return suite
