"""MR-32 optional static-answer cache.

Unit tests run anywhere. MR32_INTEGRATION=1 (with MR29_INTEGRATION=1 for the shared widget
fixture) runs the API/widget flows on disposable PostgreSQL and control Redis.
"""
import json
import os
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from pydantic import SecretStr, ValidationError

from helpers.cache_config import CacheOptions
from repositories.rag_repository import KnowledgeSnapshot
from services.answer_cache import AnswerCache, AnswerCacheScope, eligible, normalize_question
from services.assistant_settings import AssistantSettings
from services.cache_service import CacheService
from stores.cache import NoOpCacheProvider
from stores.vectordb.schemes import RetrievedDocument
from test_embedding_cache import MemoryCache, SECRET

INTEGRATION = os.getenv("MR32_INTEGRATION") == "1" and os.getenv("MR29_INTEGRATION") == "1"
SETTINGS = SimpleNamespace(GENERATION_BACKEND="OPENAI", GENERATION_MODEL_ID="m1", GENERATION_DEFAULT_MAX_TOKENS=1000,
                           GENERATION_DEFAULT_TEMPERATURE=.1, CACHE_ANSWER_ENABLED=True)


class AnswerCacheUnitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = CacheService(MemoryCache())
        self.subject = AnswerCache(self.cache, SECRET, 120)
        self.snapshot = KnowledgeSnapshot(uuid4(), uuid4(), 3, uuid4(), "OPENAI", "e", 1024, "cosine", "v1", "hash")
        self.scope = AnswerCacheScope("widget", str(uuid4()), uuid4(), 2)
        self.chunk = str(uuid4())
        self.store = SimpleNamespace(load_active=AsyncMock(return_value=[RetrievedDocument(
            id=self.chunk, text="Current SQL text", score=.8, metadata={"file_name": "C:\\docs\\faq.pdf", "display_page": 2})]))

    def key(self, question="When do you open?", **changes):
        options = dict(snapshot=self.snapshot, scope=self.scope, prompt_version="p1", settings=SETTINGS, top_k=3, threshold=None)
        options.update(changes)
        return self.subject.key(question, **options)

    def test_key_binds_every_context_part_and_hides_the_question(self):
        base = self.key()
        self.assertTrue(base.startswith(f"mr:v1:answer:{self.snapshot.org_id}:{self.scope.assistant_id}:3:2:"))
        self.assertNotIn("open", base.lower())
        self.assertEqual(base, self.key("  When   do you\nopen? "))           # whitespace only
        self.assertNotEqual(base, self.key("when do you open?"))              # case matters
        variants = [
            self.key(snapshot=replace(self.snapshot, epoch=4)),
            self.key(snapshot=replace(self.snapshot, config_hash="other")),
            self.key(snapshot=replace(self.snapshot, org_id=uuid4())),
            self.key(scope=replace(self.scope, assistant_revision=3)),
            self.key(scope=replace(self.scope, integration_id=str(uuid4()))),
            self.key(scope=replace(self.scope, channel="api")),
            self.key(prompt_version="p2"),
            self.key(settings=SimpleNamespace(**{**vars(SETTINGS), "GENERATION_MODEL_ID": "m2"})),
            self.key(settings=SimpleNamespace(**{**vars(SETTINGS), "GENERATION_DEFAULT_TEMPERATURE": .7})),
            self.key(top_k=4), self.key(threshold=.2),
        ]
        self.assertEqual(len(set(variants + [base])), len(variants) + 1)
        other_secret = AnswerCache(self.cache, SecretStr("another-secret-of-sufficient-length-123"), 120)
        self.assertNotEqual(base, other_secret.key("When do you open?", snapshot=self.snapshot, scope=self.scope,
            prompt_version="p1", settings=SETTINGS, top_k=3, threshold=None))
        self.assertEqual(normalize_question("e\u0301"), "\u00e9")

    def test_scope_is_public_only_and_configuration_is_bounded(self):
        for channel in ("dashboard", "playground", ""):
            with self.assertRaises(ValueError):
                AnswerCacheScope(channel, "x", uuid4(), 1)
        with self.assertRaises(ValueError):
            AnswerCacheScope("api", "x", uuid4(), 0)
        with self.assertRaises(ValueError):
            AnswerCache(self.cache, SECRET, 301)
        with self.assertRaises(ValueError):
            AnswerCache(self.cache, SecretStr("short"), 60)
        self.assertFalse(CacheOptions().CACHE_ANSWER_ENABLED)
        self.assertEqual(CacheOptions().CACHE_ANSWER_TTL_SECONDS, 120)
        with self.assertRaises(ValidationError):
            CacheOptions(CACHE_ANSWER_TTL_SECONDS=3600)
        self.assertFalse(AssistantSettings().answer_cache)
        with self.assertRaises(ValidationError):
            AssistantSettings(answer_cache="yes")

    def test_eligibility_needs_every_opt_in_and_no_history(self):
        on, enabled = AssistantSettings(answer_cache=True), SimpleNamespace(enabled=True)
        widget = SimpleNamespace(channel="widget")
        self.assertTrue(eligible(SETTINGS, enabled, on, widget, []))
        self.assertFalse(eligible(SimpleNamespace(CACHE_ANSWER_ENABLED=False), enabled, on, widget, []))
        self.assertFalse(eligible(SETTINGS, SimpleNamespace(enabled=False), on, widget, []))
        self.assertFalse(eligible(SETTINGS, None, on, widget, []))
        self.assertFalse(eligible(SETTINGS, enabled, AssistantSettings(), widget, []))
        self.assertFalse(eligible(SETTINGS, enabled, on, widget, ["earlier turn"]))
        self.assertFalse(eligible(SETTINGS, enabled, on, SimpleNamespace(channel="dashboard"), []))

    async def test_hit_reloads_current_sources_and_stale_or_invalid_entries_miss(self):
        key = self.key()
        source = RetrievedDocument(id=self.chunk, text="Generated-time excerpt", score=.8, metadata={})
        await self.subject.store(key, "We open at 9.", [source])
        stored = await self.cache.get(key)
        self.assertNotIn(b"excerpt", stored)
        self.assertEqual(set(json.loads(stored)), {"schema", "answer", "sources"})
        answer, sources = await self.subject.lookup(key, self.store)
        self.assertEqual(answer, "We open at 9.")
        self.assertEqual(sources[0].text, "Current SQL text")
        self.assertEqual(sources[0].metadata["file_name"], "faq.pdf")
        self.store.load_active.return_value = None                       # chunk deleted or replaced
        self.assertIsNone(await self.subject.lookup(key, self.store))
        self.assertEqual(self.cache.metrics()["answer_stale_entries"], 1)
        for bad in (b"not json", json.dumps({"schema": "answer-v1", "answer": "", "sources": []}).encode(),
                    json.dumps({"schema": "answer-v1", "answer": "x", "sources": [{"id": "1", "score": 2}]}).encode()):
            await self.cache.set(key, bad, 60)
            self.assertIsNone(await self.subject.lookup(key, self.store))
        await self.subject.store(self.key("Unknown?"), "fallback", [])         # not-found answers are never stored
        self.assertIsNone(await self.cache.get(self.key("Unknown?")))

    async def test_noop_cache_stores_nothing(self):
        cache = CacheService(NoOpCacheProvider())
        subject = AnswerCache(cache, SECRET, 60)
        await subject.store("k", "x", [RetrievedDocument(id=self.chunk, text="t", score=.5, metadata={})])
        self.assertIsNone(await subject.lookup("k", self.store))


if INTEGRATION:
    import test_widget
    Base = test_widget.WidgetTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class AnswerCacheFlowTests(Base):
    __unittest_skip__ = not INTEGRATION

    def setUp(self):
        super().setUp()
        self.memory = CacheService(MemoryCache())
        self.client.app.state.embedding_cache = self.memory
        self.settings.CACHE_HMAC_KEY = SecretStr("cache-test-secret-independent-" * 2)
        self.settings.CACHE_EMBEDDING_TTL_SECONDS = 60
        self.settings.CACHE_ANSWER_ENABLED = True
        self.settings.CACHE_ANSWER_TTL_SECONDS = 120
        self.set_answer_cache(True)

    def set_answer_cache(self, value, **settings):
        current = self.client.get(f"{self.assistants_path}/{self.assistant['id']}", headers=self.headers).json()
        response = self.client.patch(f"{self.assistants_path}/{self.assistant['id']}", headers=self.headers,
            json={"expected_revision": current["revision"], "settings": {**current["settings"], "answer_cache": value, **settings},
                  "status": "PUBLISHED"})  # edits return an assistant to draft; republish in one step
        self.assertEqual(response.status_code, 200, response.text)
        self.assistant = response.json()

    def api(self, key, **changes):
        return self.send(key, **changes)

    def widget_turn(self, message="When does the library open?", token=None):
        token = token or self.session()["session_token"]
        return self.ask(token, uuid4().hex, message), token

    def calls(self):
        return self.model.ainvoke.await_count

    def test_first_turns_share_within_an_integration_and_charge_no_provider_usage(self):
        first = self.api("a1")
        self.assertEqual(first.status_code, 200, first.text)
        second = self.api("a2", external_user_id="customer-b")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(self.calls(), 1)
        self.assertEqual(second.json()["answer"], first.json()["answer"])
        self.assertEqual(second.json()["sources"], first.json()["sources"])
        self.assertNotEqual(second.json()["conversation_id"], first.json()["conversation_id"])
        self.assertEqual(second.json()["usage"], {"input_tokens": None, "output_tokens": None, "total_tokens": None})
        # The hit is still an admitted, recorded request, with zero provider events.
        self.assertEqual(self.sql("SELECT count(*) FROM idempotency_records WHERE state='COMPLETED'"), "2")
        self.assertEqual(self.sql("SELECT count(DISTINCT request_id) FROM usage_events"), "1")
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "4")
        self.assertEqual(self.memory.metrics().get("answer_hits"), 1)
        # Another key, the widget and other orgs never share the API entry.
        other = self.issue(name="Second key")
        response = self.client.post("/api/v1/chat", headers={"Authorization": "Bearer " + other["api_key"],
            "Idempotency-Key": "k3"}, json={"assistant_id": self.assistant["id"], "external_user_id": "c",
            "message": "When does the library open?"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.calls(), 2)
        reply, _ = self.widget_turn()
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(self.calls(), 3)
        reply, _ = self.widget_turn()                                     # a second visitor
        self.assertEqual(self.calls(), 3)
        self.assertEqual(reply.json()["sources"], [{"document_name": "hours.pdf"}])

    def test_follow_ups_dashboard_and_not_found_are_never_cached(self):
        first = self.api("b1").json()
        follow = self.api("b2", conversation_id=first["conversation_id"])
        self.assertEqual(follow.status_code, 200, follow.text)
        self.assertEqual(self.calls(), 2)                                  # history → always generated
        _, token = self.widget_turn()
        self.widget_turn(token=token)
        self.assertEqual(self.calls(), 4)                                  # widget follow-up generated too
        from routes import playground
        self.client.app.include_router(playground.router)
        self.client.app.dependency_overrides[playground.get_settings] = lambda: self.settings
        for n in (1, 2):
            play = self.client.post(f"/api/v1/organizations/{self.org}/playground/chat",
                headers={**self.headers, "Idempotency-Key": f"play-{n}"},
                json={"assistant_id": self.assistant["id"], "message": "When does the library open?"})
            self.assertEqual(play.status_code, 200, play.text)
        self.assertEqual(self.calls(), 6)                                  # Playground never uses the cache
        from langchain_core.messages import AIMessage
        self.model.ainvoke.return_value = AIMessage(content='{"answer":null,"source_numbers":[]}',
            response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3}, "structured_output": True})
        for n in (1, 2):
            missing = self.api(f"nf{n}", message="Something not in the documents?")
            self.assertEqual(missing.json()["status"], "answer_not_found", missing.text)
        self.assertEqual(self.calls(), 8)

    def test_content_assistant_and_switch_changes_invalidate(self):
        self.api("c1")
        self.sql("UPDATE knowledge_bases SET content_epoch=content_epoch+1")   # any upload/delete bumps the epoch
        self.assertEqual(self.api("c2").status_code, 200)
        self.assertEqual(self.calls(), 2)
        self.api("c3")
        self.assertEqual(self.calls(), 2)                                  # new epoch entry is reused
        self.set_answer_cache(True, tone="friendly")                       # any assistant edit bumps the revision
        self.api("c4")
        self.assertEqual(self.calls(), 3)
        self.set_answer_cache(False)
        self.api("c5"); self.api("c6")
        self.assertEqual(self.calls(), 5)                                  # opt-out takes effect at once
        self.set_answer_cache(True)
        self.settings.CACHE_ANSWER_ENABLED = False
        self.api("c7"); self.api("c8")
        self.assertEqual(self.calls(), 7)                                  # global switch off
        self.settings.CACHE_ANSWER_ENABLED = True
        self.settings.GENERATION_DEFAULT_TEMPERATURE = 0.7
        self.assertEqual(self.api("c9").status_code, 200)
        self.assertEqual(self.calls(), 8)                                  # generation settings change → miss
        # (A model change is in the key too; usage pricing is bound to the model, see unit tests.)

    def test_cache_outage_falls_back_to_generation(self):
        class Broken(MemoryCache):
            async def get(self, key):
                raise ConnectionError("cache down")
            async def set(self, key, value, ttl):
                raise ConnectionError("cache down")
        self.client.app.state.embedding_cache = CacheService(Broken())
        for n in (1, 2):
            response = self.api(f"d{n}")
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.calls(), 2)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(AnswerCacheUnitTests))
    if INTEGRATION:
        suite.addTests(AnswerCacheFlowTests(name) for name, value in AnswerCacheFlowTests.__dict__.items()
                       if name.startswith("test_") and callable(value))
    return suite


if __name__ == "__main__":
    unittest.main()
