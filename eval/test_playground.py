"""MR27_INTEGRATION=1 uses disposable SQL/control Redis and deterministic models."""
import os
import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from unittest.mock import patch
from langchain_core.messages import AIMessage
from pydantic import ValidationError
from routes import playground, conversations
from stores.cache.QuotaRedis import QuotaRedis
import test_usage as usage_fixture


class PlaygroundSchemaTests(unittest.TestCase):
    def test_actor_history_scope_and_settings_cannot_be_injected(self):
        for extra in ({"external_user_id":"other"},{"history":[]},{"org_id":str(uuid4())},{"top_k":100}):
            with self.assertRaises(ValidationError):
                playground.PlaygroundRequest(assistant_id=uuid4(),message="question",**extra)


@unittest.skipUnless(os.getenv("MR27_INTEGRATION")=="1","requires disposable PostgreSQL and Redis")
class PlaygroundTests(usage_fixture.UsageTests):
    __unittest_skip__=False

    def setUp(self):
        super().setUp()
        self.client.app.include_router(playground.router)
        self.client.app.include_router(conversations.router)
        self.client.app.dependency_overrides[playground.get_settings]=lambda:self.settings
        self.draft=self.create_assistant(published=False)
        self.play_path=f"/api/v1/organizations/{self.org}/playground/chat"

    def ask(self,key="playground-1",token=None,**changes):
        return self.client.post(self.play_path,headers={"Authorization":"Bearer "+(token or self.token),"Idempotency-Key":key},
            json={"assistant_id":self.draft["id"],"message":"When does the library open?",**changes})

    def test_draft_shared_chat_citations_replay_owned_history_and_usage(self):
        result=self.ask()
        self.assertEqual(result.status_code,200,result.text)
        body=result.json()
        self.assertEqual(body["status"],"answered")
        self.assertIn("text",body["sources"][0])
        self.assertIn("chunk_id",body["sources"][0])
        self.assertIn("generation_ms",body["timing"])
        self.assertEqual(self.ask().json(),body)
        self.assertEqual(self.model.ainvoke.await_count,1)
        follow=self.ask("follow",conversation_id=body["conversation_id"],message="And the opening day?")
        self.assertEqual(follow.status_code,200,follow.text)
        history=self.client.get(f"/api/v1/organizations/{self.org}/conversations/{body['conversation_id']}",headers=self.headers)
        self.assertEqual(history.status_code,200,history.text)
        self.assertEqual(len(history.json()["messages"]),4)
        self.assertEqual(self.sql("SELECT status FROM assistants WHERE id='"+self.draft["id"]+"'"),"DRAFT")
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"),"4")

    def test_membership_role_foreign_assistant_and_conversation_are_rejected(self):
        first=self.ask().json()
        user,token,_,_=self.account("playground-member")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        self.assertEqual(self.ask("other-owner",token,conversation_id=first["conversation_id"]).status_code,404)
        self.sql(f"UPDATE memberships SET role='VIEWER' WHERE user_id='{user}' AND org_id='{self.org}'")
        self.assertEqual(self.ask("viewer",token).status_code,403)
        _,foreign,_,_=self.account("foreign-playground")
        self.assertEqual(self.ask("foreign",foreign).status_code,404)
        self.assertEqual(self.ask("unknown",assistant_id=str(uuid4())).status_code,404)
        self.assertEqual(self.model.ainvoke.await_count,1)

    def test_a_company_from_a_link_answers_within_its_own_copy_of_the_limits(self):
        # EXT-03.H: without limits it would refuse every question.
        from routes import companies, invitations
        for module in (companies,invitations):
            self.client.app.include_router(module.router)
        self.client.app.state.platform_company="alpha"
        def send(path,body,headers):
            response=self.client.post("/api/v1"+path,headers=headers,json=body)
            self.assertIn(response.status_code,(200,201),response.text)
            return response.json()
        link=send(f"/organizations/{self.org}/companies",{"name":"Nour","slug":"nour","email":"mona@example.test"},self.headers)
        joined=send("/auth/invitations/accept",{"token":link["token"],"password":"fixture-password-123"},{})
        mona={"Authorization":"Bearer "+joined["access_token"],"Idempotency-Key":"first"}
        org=self.client.get("/api/v1/me",headers=mona).json()["memberships"][0]["id"]
        kb=send(f"/organizations/{org}/knowledge-bases",{"public_id":"files","name":"Files"},mona)
        assistant=send(f"/organizations/{org}/assistants",{"kb_id":kb["id"],"public_id":"first","name":"First"},mona)
        reply=send(f"/organizations/{org}/playground/chat",{"assistant_id":assistant["id"],"message":"When does the library open?"},mona)
        self.assertEqual(reply["status"],"answer_not_found")  # it has no files yet, and never sees another company's
        def counted(org,headers):
            return [bucket["admitted_operations"] for bucket in self.client.get(f"/api/v1/organizations/{org}/usage",headers=headers).json()["buckets"]]
        self.assertEqual((counted(org,mona),counted(self.org,self.headers)),([1],[]))
        changed=self.client.put(f"/api/v1/organizations/{org}/usage/policy",headers=mona,
            json={"expected_revision":1,"limits":{**self.limits,"request_limit":self.limits["request_limit"]+1}})
        self.assertEqual(changed.status_code,403,changed.text)  # raising them stays with the operator

    def test_missing_enforcement_policy_pause_redis_fail_closed(self):
        self.settings.USAGE_ENFORCEMENT_ENABLED=False
        self.assertEqual(self.ask().status_code,503)
        self.settings.USAGE_ENFORCEMENT_ENABLED=True
        self.set_policy(enabled=False)
        self.assertEqual(self.ask().status_code,429)
        self.set_policy(enabled=True)
        with patch.object(QuotaRedis,"reserve",side_effect=ConnectionError("private redis password")):
            response=self.ask()
        self.assertEqual(response.status_code,503,response.text)
        self.assertNotIn("private redis",response.text)
        self.factory.create.assert_not_called()

    def test_changed_payload_or_revision_replay_never_calls_model_again(self):
        self.assertEqual(self.ask().status_code,200)
        self.assertEqual(self.ask(message="different question").status_code,409)
        edit=self.client.patch(self.assistants_path+"/"+self.draft["id"],headers=self.headers,
            json={"expected_revision":1,"settings":{"tone":"friendly"}})
        self.assertEqual(edit.status_code,200,edit.text)
        self.assertEqual(self.ask().status_code,409)
        self.assertEqual(self.model.ainvoke.await_count,1)

    def test_assistant_change_during_model_call_prevents_persistence(self):
        async def changed(*args,**kwargs):
            self.sql("UPDATE assistants SET revision=revision+1 WHERE id='"+self.draft["id"]+"'")
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect=changed
        response=self.ask()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")
        self.assertEqual(self.ask().status_code,409)

    def test_session_revocation_during_generation_never_returns_or_stores_excerpts(self):
        async def revoked(*args,**kwargs):
            self.sql("UPDATE auth_sessions SET revoked_at=now()")
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect=revoked
        response=self.ask()
        self.assertEqual(response.status_code,401,response.text)
        self.assertNotIn("Friday",response.text)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"0")

    def test_concurrent_key_generates_once_without_idle_sql_transaction(self):
        async def slow(*args,**kwargs):
            self.assertEqual(self.sql("SELECT count(*) FROM pg_stat_activity WHERE usename='mini_rag' AND state LIKE 'idle in transaction%'"),"0")
            await asyncio.sleep(.2)
            return AIMessage(content='{"answer":"Friday","source_numbers":[1]}')
        self.model.ainvoke.side_effect=slow
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _:self.ask(),range(2)))
        self.assertEqual(sorted(r.status_code for r in responses),[200,409])
        self.assertEqual(self.model.ainvoke.await_count,1)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"),"2")

    def test_fallback_and_external_contract_remain_separate(self):
        self.model.ainvoke.return_value=AIMessage(content='{"answer":null,"source_numbers":[]}')
        result=self.ask()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["status"],"answer_not_found")
        self.assertEqual(result.json()["sources"],[])
        # The external API still requires its own key and published assistant.
        external=self.client.post("/api/v1/chat",headers={**self.headers,"Idempotency-Key":"external-user-token"},
            json={"assistant_id":self.draft["id"],"message":"question","external_user_id":"customer"})
        self.assertEqual(external.status_code,401,external.text)


def load_tests(loader,tests,pattern):
    suite=unittest.TestSuite(loader.loadTestsFromTestCase(PlaygroundSchemaTests))
    for name in PlaygroundTests.__dict__:
        if name.startswith("test_"):
            suite.addTest(PlaygroundTests(name))
    return suite
