"""EXT-03.B staff inbox. Needs MR22/MR23/MR29_INTEGRATION=1 (disposable PostgreSQL + Redis); models are doubles."""
import os
import unittest
from uuid import uuid4

if os.getenv("MR29_INTEGRATION") == "1":
    import test_widget as widget_fixture
    Base = widget_fixture.WidgetTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(os.getenv("MR29_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class StaffInboxTests(Base):
    __unittest_skip__ = False

    def setUp(self):
        super().setUp()
        from routes import history, inbox
        self.client.app.include_router(inbox.router)
        self.client.app.include_router(history.router)
        self.inbox = f"/api/v1/organizations/{self.org}/inbox"
        self.agent, self.agent_headers = self.member("agent", "AGENT")
        self.other, self.other_headers = self.member("agent2", "AGENT")

    def member(self, name, role):
        user, token, _, _ = self.account(name)
        response = self.client.put(f"/api/v1/organizations/{self.org}/members/{user}", headers=self.headers, json={"role": role})
        self.assertEqual(response.status_code, 204, response.text)
        return user, {"Authorization": "Bearer " + token}

    def waiting_widget_conversation(self):
        """A visitor chats once, then the conversation is queued for staff (as the EXT-03.A triggers would)."""
        token = self.session()["session_token"]
        self.assertEqual(self.ask(token).status_code, 200)
        conversation = self.sql("SELECT id FROM conversations WHERE channel = 'widget'")
        self.sql(f"UPDATE conversations SET handoff_state = 'waiting_for_staff', handoff_revision = 2, "
                 f"handoff_at = now() WHERE id = '{conversation}'")
        return token, conversation

    def act(self, conversation, action, headers=None, **body):
        return self.client.post(f"{self.inbox}/conversations/{conversation}/{action}",
                                headers=headers or self.agent_headers, json=body)

    def poll(self, token, after=0):
        response = self.client.get(f"/api/v1/widget/messages?after={after}", headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_agent_reaches_only_the_inbox(self):
        for path in (self.assistants_path, self.keys_path, f"/api/v1/organizations/{self.org}/history/conversations",
                     f"/api/v1/organizations/{self.org}/members", f"/api/v1/organizations/{self.org}/usage"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers=self.agent_headers).status_code, 403)
        self.assertEqual(self.counts(self.agent_headers), {"waiting": 0, "mine": 0, "overdue": 0})
        editor, headers = self.member("editor", "EDITOR")
        self.assertEqual(self.client.get(self.inbox + "/summary", headers=headers).status_code, 403)
        _, outsider, _, _ = self.account("outsider")
        self.assertEqual(self.client.get(self.inbox + "/summary", headers={"Authorization": "Bearer " + outsider}).status_code, 404)

    def test_claim_reply_reaches_the_widget_and_other_agents_are_kept_out(self):
        token, conversation = self.waiting_widget_conversation()
        self.assertEqual(self.client.get(self.inbox + "/summary", headers=self.agent_headers).json()["waiting"], 1)
        listed = self.client.get(self.inbox + "/conversations", headers=self.agent_headers).json()["items"]
        self.assertEqual([(i["id"], i["handoff"]["state"]) for i in listed], [(conversation, "waiting_for_staff")])
        self.assertEqual(self.poll(token), {"handoff": "waiting_for_staff", "messages": []})
        claimed = self.act(conversation, "claim", expected_revision=2)
        self.assertEqual(claimed.status_code, 200, claimed.text)
        self.assertEqual((claimed.json()["handoff"]["state"], claimed.json()["handoff"]["assigned_to_me"]), ("staff", True))
        # Another agent no longer sees it and cannot act on it.
        self.assertEqual(self.client.get(self.inbox + "/conversations", headers=self.other_headers).json()["items"], [])
        self.assertEqual(self.client.get(f"{self.inbox}/conversations/{conversation}", headers=self.other_headers).status_code, 404)
        self.assertEqual(self.act(conversation, "reply", self.other_headers, expected_revision=3, text="hi").status_code, 404)
        sent = self.act(conversation, "reply", expected_revision=3, text="أهلاً، أنا من فريق الدعم")
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(self.act(conversation, "reply", expected_revision=3, text="again").status_code, 409)  # double submit
        polled = self.poll(token)
        self.assertEqual((polled["handoff"], [m["text"] for m in polled["messages"]]), ("staff", ["أهلاً، أنا من فريق الدعم"]))
        self.assertEqual(self.poll(token, polled["messages"][-1]["sequence"])["messages"], [])
        # The visitor's next message waits for staff: no model call, stored for the agent.
        calls = self.model.ainvoke.await_count
        held = self.ask(token, "m2", "Order 55 is late")
        self.assertEqual((held.json()["status"], self.model.ainvoke.await_count), ("with_staff", calls))
        detail = self.client.get(f"{self.inbox}/conversations/{conversation}", headers=self.agent_headers).json()
        self.assertEqual([m["role"] for m in detail["messages"]], ["user", "assistant", "staff", "user"])
        self.assertEqual(detail["messages"][2]["author_user_id"], self.agent)
        # Back to the bot: assignment cleared, the bot answers again and sees the staff reply in its history.
        resumed = self.act(conversation, "state", expected_revision=sent.json()["handoff"]["revision"], state="bot")
        self.assertEqual((resumed.json()["handoff"]["state"], resumed.json()["handoff"]["assigned_user_id"]), ("bot", None))
        self.assertEqual(self.ask(token, "m3").json()["status"], "answered")
        history = self.model.ainvoke.await_args.args[0]
        self.assertTrue(any("فريق الدعم" in str(getattr(m, "content", "")) for m in history))
        self.assertEqual(self.sql("SELECT string_agg(reason, ',' ORDER BY revision) FROM conversation_handoff_events"),
                         "claimed,resumed")

    def test_assignment_is_for_managers_and_staff_members_only(self):
        _, conversation = self.waiting_widget_conversation()
        self.assertEqual(self.act(conversation, "assign", expected_revision=2, user_id=self.other).status_code, 403)
        editor, _ = self.member("editor", "EDITOR")
        self.assertEqual(self.act(conversation, "assign", self.headers, expected_revision=2, user_id=editor).status_code, 422)
        assigned = self.act(conversation, "assign", self.headers, expected_revision=2, user_id=self.other)
        self.assertEqual(assigned.json()["handoff"]["assigned_user_id"], self.other, assigned.text)
        self.assertEqual(self.act(conversation, "claim", expected_revision=3).status_code, 404)  # hidden from agent 1
        self.assertEqual(self.counts(self.other_headers), {"waiting": 1, "mine": 0, "overdue": 0})
        claimed = self.act(conversation, "claim", self.other_headers, expected_revision=3)
        self.assertEqual(claimed.json()["handoff"]["state"], "staff", claimed.text)
        released = self.act(conversation, "state", self.other_headers, expected_revision=4, state="waiting_for_staff")
        self.assertEqual((released.json()["handoff"]["state"], released.json()["handoff"]["assigned_user_id"]),
                         ("waiting_for_staff", None))
        closed = self.act(conversation, "state", self.headers, expected_revision=5, state="closed")
        self.assertEqual(closed.json()["handoff"]["state"], "closed", closed.text)
        self.assertEqual(self.sql("SELECT count(*) FROM conversation_handoff_events WHERE actor_user_id IS NULL"), "0")

    def test_overdue_conversations_come_first_and_polling_marks_presence(self):
        _, recent = self.waiting_widget_conversation()
        self.assertEqual(self.sql("SELECT count(*) FROM staff_presence"), "0")
        self.assertEqual(self.counts(self.agent_headers), {"waiting": 1, "mine": 0, "overdue": 0})
        self.assertEqual(self.sql(f"SELECT count(*) FROM staff_presence WHERE user_id = '{self.agent}'"), "1")
        self.sql(f"UPDATE conversations SET handoff_at = now() - interval '20 minutes' WHERE id = '{recent}'")
        self.assertEqual(self.client.get(self.inbox + "/summary", headers=self.agent_headers).json()["overdue"], 1)
        listed = self.client.get(self.inbox + "/conversations", headers=self.agent_headers).json()["items"]
        self.assertEqual([(i["id"], i["handoff"]["overdue"]) for i in listed], [(recent, True)])
        # The org's own threshold applies.
        self.sql(f"INSERT INTO support_settings (org_id, overdue_minutes) VALUES ('{self.org}', 30)")
        self.assertEqual(self.client.get(self.inbox + "/summary", headers=self.agent_headers).json()["overdue"], 0)

    def summary(self, headers):
        response = self.client.get(self.inbox + "/summary", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def counts(self, headers):
        return {k: v for k, v in self.summary(headers).items() if k != "alerts"}

    def alerts(self, headers):
        return {(a["kind"], a["conversation_id"]): a["key"] for a in self.summary(headers)["alerts"]}

    def test_alerts_have_one_stable_key_per_event_and_carry_no_customer_text(self):
        token, conversation = self.waiting_widget_conversation()
        first = self.alerts(self.agent_headers)
        self.assertEqual(list(first), [("waiting", conversation)])
        self.assertEqual(self.alerts(self.agent_headers), first)  # the next poll is the same event
        claimed = self.act(conversation, "claim", expected_revision=2)
        self.assertEqual(claimed.status_code, 200, claimed.text)
        self.assertEqual(self.alerts(self.agent_headers), {})  # its older messages are not announced
        self.assertEqual(self.ask(token, "m2", "Secret order 55").json()["status"], "with_staff")
        raw = self.client.get(self.inbox + "/summary", headers=self.agent_headers)
        self.assertNotIn("Secret", raw.text)
        second = self.alerts(self.agent_headers)
        self.assertEqual(list(second), [("message", conversation)])
        self.ask(token, "m3", "Still there?")
        self.assertNotEqual(self.alerts(self.agent_headers), second)  # a new message is a new event
        self.assertEqual(self.alerts(self.other_headers), {})  # another agent's conversation
        self.assertEqual(self.alerts(self.headers), {})  # the owner sees it, but it is not assigned to them
        released = self.act(conversation, "state", expected_revision=3, state="waiting_for_staff")
        self.assertEqual(released.status_code, 200, released.text)
        self.assertNotEqual(self.alerts(self.other_headers)[("waiting", conversation)], first[("waiting", conversation)])
        self.sql(f"UPDATE conversations SET handoff_at = now() - interval '20 minutes' WHERE id = '{conversation}'")
        self.assertEqual(set(self.alerts(self.agent_headers)), {("waiting", conversation), ("overdue", conversation)})
        _, outsider, org, _ = self.account("outsider")
        other = self.client.get(f"/api/v1/organizations/{org}/inbox/summary", headers={"Authorization": "Bearer " + outsider})
        self.assertEqual(other.json()["alerts"], [])

    def test_notification_preferences_are_personal(self):
        path = self.inbox + "/preferences"
        off, on = {"browser": False, "sound": False}, {"browser": True, "sound": False}
        self.assertEqual(self.client.get(path, headers=self.agent_headers).json(), off)
        self.assertEqual(self.client.put(path, headers=self.agent_headers, json=on).json(), on)
        self.assertEqual(self.client.put(path, headers=self.agent_headers, json={**on, "sound": True}).status_code, 200)
        self.assertEqual(self.client.get(path, headers=self.agent_headers).json(), {"browser": True, "sound": True})
        self.assertEqual(self.client.get(path, headers=self.other_headers).json(), off)
        self.assertEqual(self.client.put(path, headers=self.agent_headers, json={"browser": "yes", "sound": True}).status_code, 422)
        _, headers = self.member("editor", "EDITOR")
        self.assertEqual(self.client.put(path, headers=headers, json=on).status_code, 403)

    def test_owner_adds_members_by_email(self):
        members = f"/api/v1/organizations/{self.org}/members"
        newcomer, token, _, _ = self.account("newcomer")
        added = self.client.post(members, headers=self.headers, json={"email": " NewComer@Example.test ", "role": "AGENT"})
        self.assertEqual((added.status_code, added.json()), (201, {"id": newcomer, "email": "newcomer@example.test", "role": "AGENT"}))
        self.assertEqual(self.client.get(self.inbox + "/summary", headers={"Authorization": "Bearer " + token}).status_code, 200)
        self.assertEqual(self.client.post(members, headers=self.headers, json={"email": "newcomer@example.test", "role": "ADMIN"}).status_code, 409)
        self.assertEqual(self.client.post(members, headers=self.headers, json={"email": "nobody@example.test", "role": "AGENT"}).status_code, 404)
        self.assertEqual(self.client.post(members, headers=self.headers, json={"email": "not-an-email", "role": "AGENT"}).status_code, 422)
        self.assertEqual(self.client.post(members, headers=self.headers, json={"email": "x@example.test", "role": "OWNER"}).status_code, 403)
        admin, admin_headers = self.member("admin", "ADMIN")
        late, _, _, _ = self.account("late")
        for headers in (admin_headers, self.agent_headers):
            self.assertEqual(self.client.post(members, headers=headers, json={"email": "late@example.test", "role": "AGENT"}).status_code, 403)
        roles = {m["email"]: m["role"] for m in self.client.get(members, headers=admin_headers).json()}
        self.assertEqual(roles["newcomer@example.test"], "AGENT")
        self.assertNotIn("late@example.test", roles)

    def test_api_and_playground_conversations_take_no_staff_replies(self):
        self.enable_test_admission()
        conversation = self.post().json()["conversation_id"]
        self.sql(f"UPDATE conversations SET handoff_state = 'waiting_for_staff' WHERE id = '{conversation}'")
        self.assertEqual(self.act(conversation, "reply", self.headers, expected_revision=1, text="hi").status_code, 409)
        self.assertEqual(self.act(uuid4(), "claim", expected_revision=1).status_code, 404)
        self.assertEqual(self.sql("SELECT count(*) FROM messages WHERE role = 'staff'"), "0")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    if os.getenv("MR29_INTEGRATION") == "1":
        suite.addTests(StaffInboxTests(name) for name in sorted(vars(StaffInboxTests)) if name.startswith("test_"))
    return suite
