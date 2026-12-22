"""MR22_INTEGRATION=1: keys and guarded Chat API on disposable PostgreSQL."""
import asyncio
import json
import os
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4
from unittest.mock import AsyncMock, Mock, patch

from alembic import command
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from db.tenant import bind_tenant
from services.auth import Role, TenantContext
from routes import api_keys, assistants, chat
from services.api_key_service import digest, issue_secret, TOKEN
from services.assistant_settings import AssistantSettings
from services.assistant_templates import AssistantTemplates
from services.conversation_service import ConversationService
from postgres_fixture import PostgresFixture, migration_head
from test_documents import DocumentFixture
import test_rag_service as rag_fixture


class ChatSchemaTests(unittest.TestCase):
    def test_usage_and_laravel_request_contract(self):
        self.assertEqual(chat.public_usage({"prompt_tokens":10,"completion_tokens":3})["total_tokens"], 13)
        self.assertIsNone(chat.public_usage({})["total_tokens"])
        self.assertIsNone(chat.public_usage({"total_tokens":True})["total_tokens"])
        source = (Path(__file__).resolve().parents[1] / "docs/examples/mr22-laravel.php").read_text()
        for fragment in ("->withToken(config('services.mini_rag.key'))", "'Idempotency-Key'", "'/api/v1/chat'",
                         "'assistant_id'", "'conversation_id'", "'message'", "'external_user_id'", "->throw()"):
            self.assertIn(fragment, source)
        self.assertNotIn("->retry(", source)
    def test_secret_format_and_request_boundaries(self):
        prefix, secret = issue_secret()
        self.assertEqual(TOKEN.fullmatch(secret)[1], prefix)
        self.assertNotIn(secret, digest(secret))
        self.assertEqual(len(digest(secret)), 64)
        for extra in ({"history":[]}, {"org_id":str(uuid4())}, {"top_k":10}):
            with self.assertRaises(ValueError):
                chat.ChatRequest(assistant_id=uuid4(), message="q", external_user_id="customer", **extra)
        with self.assertRaises(ValueError):
            api_keys.CreateKey(name="key", assistant_ids=[uuid4()], scopes=["admin"])

    def test_fixed_tone_language_and_literal_fallback(self):
        config = AssistantSettings(language="ar", tone="concise", fallback="$private fallback")
        templates = AssistantTemplates(config)
        system = templates.get("rag", "service_system_prompt")
        self.assertIn("Respond in Arabic", system)
        self.assertIn("concise tone", system)
        self.assertNotIn("$private fallback", system)
        self.assertEqual(templates.get("rag", "not_found"), "$private fallback")

    def test_personal_requests_never_answered_from_other_peoples_records(self):
        # Answer quality: "Where is my order?" must not be answered from another customer's ticket.
        for language, own, privacy in (("en", "Where is my order?", "personal data of other people"),
                                       ("ar", "فين طلبي؟", "البيانات الشخصية لأشخاص آخرين")):
            with self.subTest(language=language):
                templates = AssistantTemplates(AssistantSettings(language=language, tone="friendly", fallback="x"))
                system = templates.get("rag", "service_system_prompt")
                self.assertIn(own, system)
                self.assertIn(privacy, system)
                self.assertIn('{"answer": null, "source_numbers": []}', system.split(own, 1)[1])
                self.assertEqual(templates.get("rag", "SERVICE_PROMPT_VERSION"), f"assistant-rag-{language}-v2")


@unittest.skipUnless(os.getenv("MR22_INTEGRATION") == "1", "requires disposable PostgreSQL")
class ChatTests(DocumentFixture, unittest.TestCase):
    def test_curl_contract_and_production_admission(self):
        client = self.client
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                payload = self.rfile.read(int(self.headers["Content-Length"]))
                reply = client.post(self.path, content=payload, headers={name:self.headers[name] for name in
                    ("Authorization","Idempotency-Key","Content-Type")})
                self.send_response(reply.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply.content)))
                self.end_headers()
                self.wfile.write(reply.content)
        script = Path(__file__).resolve().parents[1] / "docs/examples/mr22-chat.sh"
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            env = dict(os.environ, MINI_RAG_URL=f"http://127.0.0.1:{server.server_port}",
                       MINI_RAG_API_KEY=self.key["api_key"], ASSISTANT_ID=self.assistant["id"], REQUEST_ID="curl-contract")
            try:
                blocked = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(blocked.returncode, 22)
                self.assertEqual(json.loads(blocked.stdout)["error"]["code"], "unavailable")
                self.factory.create.assert_not_called()
                self.enable_test_admission()
                success = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(success.returncode, 0)
                self.assertEqual(json.loads(success.stdout)["status"], "answered")
            finally:
                server.shutdown()
                worker.join(timeout=5)

    def test_cross_tenant_key_grants_and_restricted_auth_role(self):
        _, token, org, kb = self.account("foreign")
        foreign = self.client.post(f"/api/v1/organizations/{org}/assistants", headers={"Authorization":"Bearer " + token},
            json={"kb_id":kb,"public_id":"Foreign" + uuid4().hex,"name":"Foreign"}).json()
        response = self.client.post(self.keys_path, headers=self.headers,
            json={"name":"Forbidden","assistant_ids":[foreign["id"]]})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(self.keys_path, headers={"Authorization":"Bearer " + token}).status_code, 404)
        async def check():
            async with self.sessions() as session:
                await bind_tenant(session, TenantContext(UUID(self.user),UUID(self.org),Role.OWNER))
                self.assertEqual(await session.scalar(text("SELECT count(*) FROM api_keys WHERE org_id=:org"), {"org":UUID(org)}), 0)
                with self.assertRaises(DBAPIError):
                    await session.execute(text("INSERT INTO api_key_assistants(org_id,key_id,assistant_id) VALUES (:org,:key,:assistant)"),
                        {"org":UUID(self.org),"key":UUID(self.key["id"]),"assistant":UUID(foreign["id"])})
                await session.rollback()
                with self.assertRaises(DBAPIError):
                    await session.execute(text("UPDATE api_keys SET revoked_at=now()"))
        self.client.portal.call(check)

    def test_issuer_membership_removal_disables_key(self):
        user, token, _, _ = self.account("issuer")
        member = f"/api/v1/organizations/{self.org}/members/{user}"
        self.assertEqual(self.client.put(member, headers=self.headers, json={"role":"ADMIN"}).status_code, 204)
        issued = self.client.post(self.keys_path, headers={"Authorization":"Bearer " + token},
            json={"name":"Admin key","assistant_ids":[self.assistant["id"]]})
        self.assertEqual(issued.status_code, 201, issued.text)
        self.assertEqual(self.post(key=issued.json()).status_code, 503)
        self.assertEqual(self.client.delete(member, headers=self.headers).status_code, 204)
        self.assertEqual(self.post(key=issued.json()).status_code, 401)
        self.factory.create.assert_not_called()
    def setUp(self):
        super().setUp()
        for router in (assistants.router, api_keys.router, chat.router):
            self.client.app.include_router(router)
        self.sessions = self.client.app.state.postgres_sessions
        self.settings = rag_fixture.settings()
        self.client.app.dependency_overrides[chat.get_settings] = lambda:self.settings
        self.headers = {"Authorization":"Bearer " + self.token}
        self.keys_path = f"/api/v1/organizations/{self.org}/api-keys"
        self.assistants_path = f"/api/v1/organizations/{self.org}/assistants"
        self.config = UUID(self.sql(f"INSERT INTO embedding_configs(provider,model,dimension,distance,preprocessing_version,config_hash) "
            f"VALUES ('OPENAI','fixture',1024,'cosine','v1','{uuid4().hex}') RETURNING id"))
        self.embeddings = rag_fixture.QueryEmbeddings()
        self.model = Mock()
        self.model.ainvoke = AsyncMock(return_value=AIMessage(content='{"answer":"Friday","source_numbers":[1]}',
            response_metadata={"token_usage":{"prompt_tokens":10,"completion_tokens":3},"structured_output":True}))
        self.factory = Mock()
        self.factory.create.side_effect = lambda provider, **kwargs:self.model if kwargs.get("for_generation") else self.embeddings
        mocked = patch("services.rag_service.LLMProviderFactory", return_value=self.factory)
        mocked.start()
        self.addCleanup(mocked.stop)
        rag_fixture.RAGApiTests.seed(self)
        self.assistant = self.create_assistant()
        self.key = self.issue()

    def create_assistant(self, *, published=True, settings=None):
        result = self.client.post(self.assistants_path, headers=self.headers, json={"kb_id":self.kb,
            "name":"Support", "public_id":"Chat" + uuid4().hex, "settings":settings or {}})
        self.assertEqual(result.status_code, 201, result.text)
        value = result.json()
        if published:
            result = self.client.patch(self.assistants_path + "/" + value["id"], headers=self.headers,
                                      json={"expected_revision":1,"status":"PUBLISHED"})
            self.assertEqual(result.status_code, 200, result.text)
            value = result.json()
        return value

    def issue(self, **changes):
        body = {"name":"Integration", "assistant_ids":[self.assistant["id"]], **changes}
        response = self.client.post(self.keys_path, headers=self.headers, json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def enable_test_admission(self):
        self.client.app.dependency_overrides[chat.require_chat_admission] = lambda:True

    def post(self, *, key=None, **changes):
        selected = key or self.key
        return self.client.post("/api/v1/chat", headers={"Authorization":"Bearer " + selected["api_key"],
            "Idempotency-Key":uuid4().hex}, json={"assistant_id":self.assistant["id"],
                "message":"When does the library open?", "external_user_id":"customer-a", **changes})

    def test_default_admission_blocks_calls_and_secret_only_returned_once(self):
        response = self.post()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["error"]["code"], "unavailable")
        self.factory.create.assert_not_called()
        self.assertEqual(self.sql("SELECT count(*) FROM conversations"), "0")
        metadata = self.client.get(self.keys_path, headers=self.headers)
        self.assertEqual(metadata.status_code, 200)
        self.assertNotIn(self.key["api_key"], metadata.text)
        self.assertNotIn("key_digest", metadata.text)
        stored = self.sql(f"SELECT key_digest FROM api_keys WHERE id='{self.key['id']}'")
        self.assertEqual(stored, digest(self.key["api_key"]))
        self.assertEqual(metadata.headers["cache-control"], "no-store")

    def test_revoke_roles_scope_and_assistant_allowlists(self):
        self.enable_test_admission()
        limited = self.issue(scopes=[])
        self.assertEqual(self.post(key=limited).status_code, 403)
        other = self.create_assistant()
        self.assertEqual(self.post(assistant_id=other["id"]).status_code, 404)
        draft = self.create_assistant(published=False)
        key = self.issue(assistant_ids=[draft["id"]])
        self.assertEqual(self.post(key=key, assistant_id=draft["id"]).status_code, 404)
        self.assertEqual(self.client.delete(self.keys_path + "/" + self.key["id"], headers=self.headers).status_code, 204)
        self.assertEqual(self.post().status_code, 401)
        reader, token, org, kb = self.account("reader")
        self.client.put(f"/api/v1/organizations/{self.org}/members/{reader}", headers=self.headers, json={"role":"EDITOR"})
        headers = {"Authorization":"Bearer " + token}
        self.assertEqual(self.client.get(self.keys_path, headers=headers).status_code, 403)
        self.assertEqual(self.client.delete(self.keys_path + "/" + key["id"], headers=headers).status_code, 403)
        self.factory.create.assert_not_called()

    def test_chat_persists_owned_history_and_returns_title_only_citations(self):
        self.enable_test_admission()
        first = self.post()
        self.assertEqual(first.status_code, 200, first.text)
        value = first.json()
        self.assertEqual(value["status"], "answered")
        self.assertEqual(value["usage"]["total_tokens"], 13)
        self.assertEqual(value["sources"], [{"document_name":"hours.pdf","page":1}])
        self.assertNotIn("text", value["sources"][0])
        again = self.post(conversation_id=value["conversation_id"], message="And the next day?")
        self.assertEqual(again.status_code, 200, again.text)
        messages = self.model.ainvoke.call_args.args[0]
        self.assertTrue(any(type(m) is HumanMessage and "When does" in m.content for m in messages))
        self.assertTrue(any(type(m) is AIMessage and m.content == "Friday" for m in messages))
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "4")
        self.assertEqual(self.sql(f"SELECT role FROM messages WHERE id='{again.json()['message_id']}'"), "assistant")
        self.assertEqual(self.sql(f"SELECT last_used_at IS NOT NULL FROM api_keys WHERE id='{self.key['id']}'"), "t")
        before = self.factory.create.call_count
        self.assertEqual(self.post(conversation_id=value["conversation_id"], external_user_id="customer-b").status_code, 404)
        other_key = self.issue()
        self.assertEqual(self.post(key=other_key, conversation_id=value["conversation_id"]).status_code, 404)
        self.assertEqual(self.factory.create.call_count, before)

    def test_configuration_language_tone_top_k_and_fallback_are_server_owned(self):
        self.enable_test_admission()
        value = self.create_assistant(settings={"language":"ar","tone":"concise","top_k":2,
                                              "score_threshold":None,"fallback":"لا توجد معلومة موثقة."})
        key = self.issue(assistant_ids=[value["id"]])
        self.settings.RAG_SCORE_THRESHOLD = .99
        self.embeddings.vector = [0., 1.] + [0.] * 1022
        response = self.post(key=key, assistant_id=value["id"])
        self.assertEqual(response.status_code, 200, response.text)
        system = self.model.ainvoke.call_args.args[0][0].content
        self.assertIn("Respond in Arabic", system)
        self.assertIn("concise tone", system)
        self.assertEqual(response.headers["x-prompt-version"], "assistant-rag-ar-v2")
        changed = self.client.patch(self.assistants_path + "/" + value["id"], headers=self.headers,
            json={"expected_revision":2,"settings":{"score_threshold":.99},"status":"PUBLISHED"})
        self.assertEqual(changed.status_code, 200, changed.text)
        response = self.post(key=key, assistant_id=value["id"])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["answer"], "لا توجد معلومة موثقة.")
        self.assertEqual(response.json()["status"], "answer_not_found")

    def test_revocation_and_configuration_changes_during_generation_are_rejected(self):
        self.enable_test_admission()
        async def revoke(*args, **kwargs):
            result = await asyncio.to_thread(self.client.delete, self.keys_path + "/" + self.key["id"], headers=self.headers)
            self.assertEqual(result.status_code, 204)
            return AIMessage(content='{"answer":"Private stale answer","source_numbers":[1]}')
        self.model.ainvoke.side_effect = revoke
        response = self.post()
        self.assertEqual(response.status_code, 401, response.text)
        self.assertNotIn("Private stale", response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")
        self.key = self.issue()
        async def change(*args, **kwargs):
            result = await asyncio.to_thread(self.client.patch, self.assistants_path + "/" + self.assistant["id"],
                headers=self.headers, json={"expected_revision":2,"settings":{"tone":"friendly"},"status":"PUBLISHED"})
            self.assertEqual(result.status_code, 200)
            return AIMessage(content='{"answer":"Stale configuration","source_numbers":[1]}')
        self.model.ainvoke.side_effect = change
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")

    def test_final_persist_guard_rechecks_revocation(self):
        self.enable_test_admission()
        original = ConversationService.append_turn
        async def append(service, *args, **kwargs):
            response = await asyncio.to_thread(self.client.delete, self.keys_path + "/" + self.key["id"], headers=self.headers)
            self.assertEqual(response.status_code, 204)
            return await original(service, *args, **kwargs)
        with patch.object(ConversationService, "append_turn", append):
            response = self.post()
        self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")

    def test_invalid_requests_and_provider_errors_never_echo_secrets(self):
        self.enable_test_admission()
        for extra in ({"history":[]}, {"org_id":self.org}, {"message":"\x00"}):
            response = self.post(**extra)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()["error"]["code"], "validation_error")
        self.embeddings.hook = AsyncMock(side_effect=RuntimeError(self.key["api_key"]))
        response = self.post()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertNotIn(self.key["api_key"], response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "0")

    def test_concurrent_continuations_have_one_committed_winner(self):
        self.enable_test_admission()
        first = self.post().json()
        async def generate(*args, **kwargs):
            await asyncio.sleep(.15)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect = generate
        async def concurrent():
            return await asyncio.gather(*(asyncio.to_thread(self.post, conversation_id=first["conversation_id"],
                                                           message="Follow up") for _ in range(2)))
        replies = asyncio.run(concurrent())
        self.assertEqual(sorted(r.status_code for r in replies), [200,409])
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "4")


@unittest.skipUnless(os.getenv("MR22_INTEGRATION") == "1", "requires disposable PostgreSQL")
class ApiKeyMigrationTests(PostgresFixture, unittest.TestCase):
    def test_empty_round_trip_and_populated_key_downgrade_guard(self):
        self.migrate(command.downgrade, "0013")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        user = self.sql("INSERT INTO users(email,password_hash) VALUES ('key-migration@example.test','fixture') RETURNING id")
        prefix, secret = issue_secret()
        self.sql(f"INSERT INTO api_keys(org_id,issuer_id,name,prefix,key_digest,scopes) VALUES "
            f"('00000000-0000-4000-8000-000000000001','{user}','Fixture','{prefix}','{digest(secret)}','[]')")
        with self.assertRaisesRegex(Exception, "Refusing to discard integration credentials"):
            self.migrate(command.downgrade, "0013")
        self.assertEqual(self.sql("SELECT version_num FROM alembic_version"), migration_head())
        self.assertEqual(self.sql("SELECT count(*) FROM api_keys"), "1")


if __name__ == "__main__":
    unittest.main()
