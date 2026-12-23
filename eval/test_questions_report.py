"""EXT-07.B questions report. The pure tests run anywhere; the rest needs MR22/MR23/MR29_INTEGRATION=1
(disposable PostgreSQL + Redis). Models are doubles; no provider is called."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from alembic import command
from fastapi import HTTPException
from postgres_fixture import PostgresFixture
from services import questions_report
from services.auth import Role, TenantContext
from services.questions_report import (MAX_DAYS, group_questions, question_digest, question_key, rate, report_filter,
                                       with_answers)

INTEGRATION = os.getenv("MR29_INTEGRATION") == "1"
if INTEGRATION:
    import test_staff_inbox as inbox_fixture
    from test_handoff import NOT_FOUND
    Base = inbox_fixture.StaffInboxTests
else:
    Base = unittest.TestCase


def asked(*questions):
    """Unanswered questions as the report reads them: newest first, the last one asked at 1."""
    return [SimpleNamespace(id=f"m{at}", question=question, created_at=at, conversation_id=f"c{at}", channel="api",
                            assistant_name="A", kb_id="kb") for at, question in zip(range(len(questions), 0, -1), questions)]


class ReportRuleTests(unittest.TestCase):
    def test_nothing_to_measure_is_no_data_and_not_zero(self):
        self.assertIsNone(rate(0, 0))
        self.assertEqual((rate(0, 4), rate(1, 4), rate(4, 4)), (0, 0.25, 1))

    def test_the_same_question_is_recognised_across_spelling_and_punctuation(self):
        same = ("هل التوصيل متاح للمنصورة؟", "هل  التوصيل متاح للمنصوره", "هل التَّوصيل متاح للمنصورة ؟؟ 🙏")
        self.assertEqual(len({question_key(text) for text in same}), 1)
        self.assertEqual(question_key("Do you ship ABROAD?!"), question_key("do you ship abroad"))
        self.assertNotEqual(question_key("order 15"), question_key("order 1.5"))
        self.assertEqual(question_key(" ؟؟ "), "؟؟")  # nothing but punctuation is still one question

    def test_groups_show_the_newest_wording_and_the_most_repeated_first(self):
        groups = with_answers(group_questions(asked("Q b?", "q A", "q c", "Q a?")), {})
        self.assertEqual([(g["question"], g["times"], g["last_asked_at"], g["conversation_id"], g["message_id"]) for g in groups],
                         [("q A", 2, 3, "c3", "m3"), ("Q b?", 1, 4, "c4", "m4"), ("q c", 1, 2, "c2", "m2")])
        self.assertEqual({(g["answer"], g["asked_again"]) for g in groups}, {(None, False)})

    def test_questions_that_still_need_somebody_come_before_answered_ones(self):
        rows = asked("again", "again", "ready", "ready", "ready", "preparing", "preparing", "failed", "new", "new")
        answers = {"again": ("ready", 9), "ready": ("ready", 8), "preparing": ("preparing", None), "failed": ("failed", 1)}
        groups = with_answers(group_questions(rows), {("kb", question_digest(question)): ({"state": state}, since)
                                                      for question, (state, since) in answers.items()})
        self.assertEqual([(g["question"], g["asked_again"]) for g in groups],
                         [("again", True), ("new", False), ("failed", False), ("ready", False), ("preparing", False)])

    def test_each_knowledge_base_needs_its_own_answer(self):
        rows = asked("q", "q", "q")
        rows[1].kb_id = "other"
        self.assertEqual([(g["times"], g["message_id"]) for g in with_answers(group_questions(rows), {})], [(2, "m3"), (1, "m2")])

    def test_period_is_bounded_and_read_in_utc(self):
        noon = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        cairo = timezone(timedelta(hours=2))
        self.assertEqual(report_filter(until=noon).since, noon - timedelta(days=30))
        self.assertEqual(report_filter(datetime(2026, 12, 1, tzinfo=cairo), noon).since, datetime(2026, 11, 30, 22, tzinfo=timezone.utc))
        self.assertEqual(report_filter(datetime(2026, 12, 1), noon).since, datetime(2026, 12, 1, tzinfo=timezone.utc))
        report_filter(noon - timedelta(days=MAX_DAYS), noon)
        report_filter(datetime.now(timezone.utc) - timedelta(days=90))  # `until` defaults to the server's own clock
        for since, until in ((noon, noon), (noon + timedelta(1), noon), (noon - timedelta(days=MAX_DAYS, seconds=1), noon),
                             (None, datetime(1, 1, 1)), (datetime(1, 1, 1, tzinfo=cairo), datetime(1, 1, 2, tzinfo=cairo))):
            with self.subTest(since=since, until=until), self.assertRaises(HTTPException) as denied:
                report_filter(since, until)
            self.assertEqual(denied.exception.status_code, 422)


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class OutcomeTests(Base):
    def setUp(self):
        super().setUp()
        from routes import reports
        self.client.app.include_router(reports.router)
        self.assistant = self.create_assistant(settings={"handoff": True, "language": "ar", "handoff_topics": ["refund"]})
        self.widget_path = f"{self.assistants_path}/{self.assistant['id']}/widget"
        self.config = self.configure(expected_revision=0, enabled=True, allowed_origins=[self.ORIGIN])

    def outcomes(self):
        return self.sql("SELECT string_agg(role || ':' || coalesce(outcome, '-'), ' ' ORDER BY created_at, sequence) FROM messages")

    def test_each_answer_records_what_happened_to_its_question(self):
        token = self.session()["session_token"]
        answer = self.ask(token).json()
        self.assertEqual(answer["status"], "answered")
        self.model.ainvoke.return_value = NOT_FOUND
        self.assertEqual(self.ask(token, "m2", "بتوصلوا المنصورة؟").json()["status"], "answer_not_found")
        # The second unanswered turn shows the handoff notice, but its question still had no answer.
        self.assertIn(self.ask(token, "m3", "طب أسوان؟").json()["status"], ("handed_off", "away"))
        self.assertEqual(self.outcomes(), "user:- assistant:answered user:- assistant:not_found user:- assistant:not_found")
        self.assertEqual(self.sql("SELECT string_agg(reason, ',') FROM conversation_handoff_events"), "unanswered")
        # Staff own the chat now: the customer's message has no assistant reply, so nothing is recorded for it.
        self.ask(token, "m4", "حد موجود؟")
        self.assertEqual(self.sql("SELECT role || coalesce(outcome, '-') FROM messages ORDER BY sequence DESC LIMIT 1"), "user-")
        # The owner then reads the same conversation in the report, with the visitor's own rating.
        rated = self.client.post("/api/v1/widget/feedback", headers={"Authorization": "Bearer " + token},
                                 json={"message_id": answer["message_id"], "rating": "down", "reason": "wrong"})
        self.assertEqual(rated.status_code, 200, rated.text)
        summary, unanswered, negative = (self.client.get(f"/api/v1/organizations/{self.org}/reports/questions{path}",
            headers=self.headers).json() for path in ("", "/unanswered", "/negative"))
        self.assertEqual({key: summary["questions"][key] for key in ("total", "answered", "not_found", "handoff", "unknown")},
                         {"total": 3, "answered": 1, "not_found": 2, "handoff": 0, "unknown": 0})
        self.assertEqual(summary["feedback"], {"answers": 2, "up": 0, "down": 1, "rate": 0.5, "reasons": [{"reason": "wrong", "count": 1}]})
        self.assertEqual(summary["handoffs"], {"total": 1, "reasons": [{"reason": "unanswered", "count": 1}]})
        self.assertEqual([item["question"] for item in unanswered["items"]], ["طب أسوان؟", "بتوصلوا المنصورة؟"])
        self.assertEqual([(item["question"], item["answer"]) for item in negative["items"]], [("When does the library open?", "Friday")])

    def test_questions_sent_straight_to_staff_are_not_counted_as_unanswered(self):
        for number, message in enumerate(("I want to talk to a human", "رجعولي فلوسي لو سمحت")):
            token = self.session()["session_token"]
            self.assertIn(self.ask(token, f"m{number}", message).json()["status"], ("handed_off", "away"), message)
        self.assertEqual(self.sql("SELECT string_agg(DISTINCT outcome, ',') FROM messages WHERE role = 'assistant'"), "handoff")
        self.model.ainvoke.assert_not_awaited()

    def test_the_database_only_accepts_known_outcomes_on_answers(self):
        token = self.session()["session_token"]
        self.ask(token)
        for change in ("outcome = 'maybe' WHERE role = 'assistant'", "outcome = 'answered' WHERE role = 'user'"):
            with self.subTest(change=change), self.assertRaises(Exception):
                self.sql("UPDATE messages SET " + change)
        self.sql("UPDATE messages SET outcome = NULL")  # an older answer: allowed, and never guessed


class ReportFixture:
    """Stored customer conversations and the report over them."""
    def setUp(self):
        super().setUp()
        from routes import reports
        self.client.app.include_router(reports.router)
        self.report = f"/api/v1/organizations/{self.org}/reports/questions"

    def chat(self, channel="widget", assistant=None):
        return self.sql("INSERT INTO conversations(org_id, assistant_id, actor_kind, actor_id, integration_id, channel) VALUES "
            f"('{self.org}', '{assistant or self.assistant['id']}', 'EXTERNAL', '{uuid4().hex}', 'fixture', '{channel}') RETURNING id")

    def turn(self, conversation, outcome="answered", question="Q", *, answer="A", at="now()", rating=None, handoff=None):
        """One stored question and reply; `rating` is (rating, reason, comment), `handoff` an automatic reason."""
        value = "NULL" if outcome is None else f"'{outcome}'"
        sql = f"""WITH place AS (UPDATE conversations SET next_sequence = next_sequence + 2 WHERE id = '{conversation}'
                RETURNING org_id, id, next_sequence - 2 AS sequence),
            asked AS (INSERT INTO messages(org_id, conversation_id, sequence, role, text, created_at)
                SELECT org_id, id, sequence, 'user', '{question}', {at} FROM place)
            INSERT INTO messages(org_id, conversation_id, sequence, role, text, created_at, outcome)
                SELECT org_id, id, sequence + 1, 'assistant', '{answer}', {at}, {value} FROM place RETURNING id"""
        message = self.sql(sql)
        if rating:
            details = ", ".join("NULL" if part is None else f"'{part}'" for part in rating)
            self.sql(f"INSERT INTO message_feedback(message_id, org_id, conversation_id, channel, rating, reason, comment) "
                     f"VALUES ('{message}', '{self.org}', '{conversation}', 'widget', {details})")
        if handoff:
            self.sql("INSERT INTO conversation_handoff_events(org_id, conversation_id, from_state, to_state, reason, revision, created_at) "
                     f"SELECT org_id, conversation_id, 'bot', 'waiting_for_staff', '{handoff}', sequence, created_at "
                     f"FROM messages WHERE id = '{message}'")
        return message

    def get(self, path="", headers=None, status=200, **params):
        response = self.client.get(self.report + path, headers=headers or self.headers, params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL and Redis")
class ReportTests(ReportFixture, Base):
    def test_counts_show_their_denominators_and_leave_out_playground_and_older_answers(self):
        widget = self.chat()
        for _ in range(2):
            self.turn(widget)
        self.turn(widget, rating=("up", None, None))
        self.turn(widget, "tool", rating=("down", "wrong", None))
        self.turn(widget, "not_found")
        self.turn(widget, "handoff", handoff="customer_request")
        old = [self.turn(widget, None) for _ in range(2)]
        self.turn(self.chat("api"))
        whatsapp = self.chat("whatsapp")
        self.turn(whatsapp, "not_found", handoff="unanswered")
        playground = self.chat("dashboard")
        for _ in range(5):
            self.turn(playground, "not_found")
        # A staff member's own move is not an automatic handoff.
        self.sql("INSERT INTO conversation_handoff_events(org_id, conversation_id, from_state, to_state, reason, revision, actor_user_id) "
                 f"VALUES ('{self.org}', '{whatsapp}', 'staff', 'waiting_for_staff', 'released', 99, '{self.user}')")
        body = self.get()
        self.assertEqual(body["questions"], {"total": 10, "recorded": 8, "unknown": 2, "answered": 4, "tool": 1, "not_found": 2,
            "handoff": 1, "answered_rate": 0.625, "not_found_rate": 0.25, "handoff_rate": 0.125})
        # The handoff notice cannot be rated, and nobody could rate the two older answers.
        self.assertEqual(body["feedback"], {"answers": 5, "up": 1, "down": 1, "rate": 0.4, "reasons": [{"reason": "wrong", "count": 1}]})
        self.assertEqual(body["handoffs"], {"total": 2, "reasons": [{"reason": "customer_request", "count": 1},
                                                                    {"reason": "unanswered", "count": 1}]})
        self.sql(f"INSERT INTO message_feedback(message_id, org_id, conversation_id, channel, rating) "
                 f"VALUES ('{old[0]}', '{self.org}', '{widget}', 'widget', 'down')")
        feedback = self.get()["feedback"]
        self.assertEqual((feedback["answers"], feedback["down"], feedback["rate"]), (6, 2, 0.5))
        self.assertEqual(feedback["reasons"], [{"reason": "wrong", "count": 1}, {"reason": None, "count": 1}])

    def test_a_period_without_questions_is_no_data(self):
        self.turn(self.chat(), "not_found", at="now() - interval '40 days'")
        body = self.get()
        self.assertEqual([body["questions"][key] for key in ("total", "answered_rate", "not_found_rate", "handoff_rate")], [0, None, None, None])
        self.assertEqual((body["feedback"]["rate"], body["handoffs"]), (None, {"total": 0, "reasons": []}))
        for path in ("/unanswered", "/negative"):
            page = self.get(path)
            self.assertEqual((page["items"], page["total"], page["total_pages"]), ([], 0, 0))
        # Only older answers: still no percentage, because nothing was recorded for them.
        self.turn(self.chat(), None)
        questions = self.get()["questions"]
        self.assertEqual((questions["total"], questions["unknown"], questions["answered_rate"]), (1, 1, None))

    def test_period_edges_time_zones_and_assistant(self):
        other = self.create_assistant()
        widget = self.chat()
        self.turn(widget, "not_found", "before", at="'2026-12-01 21:59:59+00'")
        self.turn(widget, "not_found", "first", at="'2026-12-01 22:00:00+00'")
        self.turn(self.chat(assistant=other["id"]), "not_found", "other", at="'2026-12-02 21:59:59+00'")
        self.turn(widget, "not_found", "after", at="'2026-12-02 22:00:00+00'")
        day = {"since": "2026-12-02T00:00:00+02:00", "until": "2026-12-03T00:00:00+02:00"}  # one day in Cairo
        self.assertEqual(self.get(**day)["questions"]["total"], 2)
        self.assertEqual({item["question"] for item in self.get("/unanswered", **day)["items"]}, {"first", "other"})
        self.assertEqual(self.get(since="2026-12-01T22:00:00", until="2026-12-02T22:00:00")["questions"]["total"], 2)
        for assistant, expected in ((other["id"], ["other"]), (str(uuid4()), [])):
            self.assertEqual([item["question"] for item in self.get("/unanswered", assistant_id=assistant, **day)["items"]], expected)
            self.assertEqual(self.get(assistant_id=assistant, **day)["questions"]["total"], len(expected))
        for bad in ({"since": "2026-01-01T00:00:00Z", "until": "2026-12-01T00:00:00Z"}, {"since": day["until"], "until": day["since"]},
                    {"since": "yesterday"}, {"assistant_id": "x"}, {"until": "0001-01-01T00:00:00Z"}):
            for path in ("", "/unanswered", "/negative"):
                with self.subTest(bad=bad, path=path):
                    self.get(path, status=422, **bad)
        for path in ("/unanswered", "/negative"):
            self.get(path, status=422, page_size=51)
            self.get(path, status=422, page=0)

    def test_repeated_unanswered_questions_are_grouped_paged_and_bounded(self):
        first, latest = self.chat(), self.chat("whatsapp")
        self.turn(first, "not_found", "بتوصلوا المنصورة؟", at="now() - interval '3 hours'")
        self.turn(first, "not_found", "Do you ship abroad?", at="now() - interval '2 hours'")
        self.turn(latest, "not_found", "بتوصلوا المنصوره", at="now() - interval '1 hour'")
        self.turn(latest, "answered", "بتوصلوا المنصورة")  # an answered one is not listed
        page = self.get("/unanswered")
        self.assertEqual([(i["question"], i["times"], i["conversation_id"], i["channel"], i["assistant_name"]) for i in page["items"]],
            [("بتوصلوا المنصوره", 2, latest, "whatsapp", "Support"), ("Do you ship abroad?", 1, first, "widget", "Support")])
        self.assertEqual((page["total"], page["questions"], page["limited"]), (2, 3, False))
        second = self.get("/unanswered", page=2, page_size=1)
        self.assertEqual(([i["question"] for i in second["items"]], second["total_pages"]), (["Do you ship abroad?"], 2))
        self.assertEqual(self.get("/unanswered", page=3, page_size=1)["items"], [])
        with patch.object(questions_report, "MAX_GROUPED", 2):  # the oldest question no longer fits
            bounded = self.get("/unanswered")
        self.assertEqual(([i["times"] for i in bounded["items"]], bounded["questions"], bounded["limited"]), ([1, 1], 2, True))

    def test_negative_answers_come_with_their_question_reason_and_comment(self):
        widget = self.chat()
        self.turn(widget, question="السعر كام؟", answer="x" * 501, rating=("down", "wrong", "السعر قديم"), at="now() - interval '1 hour'")
        self.turn(widget, question="Hours?", answer="Friday", rating=("down", None, None))
        self.turn(widget, rating=("up", None, None))
        page = self.get("/negative")
        self.assertEqual([(i["question"], i["answer"], i["answer_cut"], i["reason"], i["comment"]) for i in page["items"]],
            [("Hours?", "Friday", False, None, None), ("السعر كام؟", "x" * 500, True, "wrong", "السعر قديم")])
        self.assertEqual({i["conversation_id"] for i in page["items"]}, {widget})
        self.assertEqual((page["total"], self.get("/negative", page=2, page_size=1)["items"][0]["question"]), (2, "السعر كام؟"))

    def test_a_slow_report_is_stopped_and_releases_its_connection(self):
        async def slow():
            from sqlalchemy import text
            async with self.sessions() as session:
                report = questions_report.QuestionsReport(session, TenantContext(UUID(self.user), UUID(self.org), Role.OWNER))
                async with report._reading():
                    await session.execute(text("SELECT pg_sleep(5)"))
        with patch.object(questions_report, "TIMEOUT_MS", 50), self.assertRaises(HTTPException) as stopped:
            self.client.portal.call(slow)
        self.assertEqual((stopped.exception.status_code, stopped.exception.detail), (503, "report_timeout"))
        self.assertEqual(self.get()["questions"]["total"], 0)  # the limit does not follow the pooled connection

    def test_only_owners_and_admins_of_this_organization_and_no_text_in_logs(self):
        self.turn(self.chat(), "not_found", "private order 5521", rating=("down", "other", "private comment"))
        _, admin = self.member("admin", "ADMIN")
        _, editor = self.member("editor", "EDITOR")
        _, viewer = self.member("viewer", "VIEWER")
        _, outsider, rival, _ = self.account("outsider")
        outsider = {"Authorization": "Bearer " + outsider}
        with self.assertLogs(level="INFO") as logs:
            for path in ("", "/unanswered", "/negative"):
                self.get(path, headers=admin)
                for headers, status in ((self.agent_headers, 403), (editor, 403), (viewer, 403), (outsider, 404), ({"X-None": "1"}, 401)):
                    with self.subTest(path=path, status=status):
                        self.assertNotIn("private", str(self.get(path, headers=headers, status=status)))
                # The other organization's own report holds nothing of ours, even when it names our assistant.
                own = self.client.get(f"/api/v1/organizations/{rival}/reports/questions{path}", headers=outsider,
                                      params={"assistant_id": self.assistant["id"]})
                self.assertEqual((own.status_code, own.headers["cache-control"]), (200, "no-store"))
                self.assertNotIn("private", own.text)
                self.assertEqual(own.json()["total"] if path else own.json()["questions"]["total"], 0)
        self.assertNotIn("private", "\n".join(logs.output))
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"), "0")


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL")
class OutcomeMigrationTests(PostgresFixture, unittest.TestCase):
    def test_round_trip_keeps_messages_and_marks_them_not_recorded(self):
        self.migrate(command.check)
        self.sql("""INSERT INTO organizations(id, name, slug) VALUES ('00000000-0000-4000-8000-0000000000b1', 'R', 'r-outcome');
            INSERT INTO knowledge_bases(id, org_id, public_id, name) VALUES ('00000000-0000-4000-8000-0000000000b2',
                '00000000-0000-4000-8000-0000000000b1', 'routcome', 'KB');
            INSERT INTO assistants(id, org_id, kb_id, public_id, name, settings) VALUES ('00000000-0000-4000-8000-0000000000b3',
                '00000000-0000-4000-8000-0000000000b1', '00000000-0000-4000-8000-0000000000b2', 'ROutcome', 'A', '{}');
            INSERT INTO conversations(id, org_id, assistant_id, actor_kind, actor_id, integration_id, channel) VALUES
                ('00000000-0000-4000-8000-0000000000b4', '00000000-0000-4000-8000-0000000000b1',
                '00000000-0000-4000-8000-0000000000b3', 'EXTERNAL', 'c', 'i', 'api');
            INSERT INTO messages(org_id, conversation_id, sequence, role, text, outcome) VALUES
                ('00000000-0000-4000-8000-0000000000b1', '00000000-0000-4000-8000-0000000000b4', 1, 'assistant', 'kept', 'answered')""")
        self.migrate(command.downgrade, "0033")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)
        self.assertEqual(self.sql("SELECT text || ':' || coalesce(outcome, 'not recorded') FROM messages"), "kept:not recorded")


def load_tests(loader, tests, pattern):
    suite = loader.loadTestsFromTestCase(ReportRuleTests)
    if INTEGRATION:
        for case in (OutcomeTests, ReportTests, OutcomeMigrationTests):
            suite.addTests(case(name) for name in sorted(vars(case)) if name.startswith("test_"))
    return suite
