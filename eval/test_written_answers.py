"""EXT-07.D written answers. The pure tests run anywhere; the rest needs MR22_INTEGRATION=1 (disposable PostgreSQL).
The model and the embeddings are doubles; no provider is called."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from alembic import command
from langchain_core.messages import AIMessage
from pydantic import ValidationError
from postgres_fixture import PostgresFixture
from services.written_answers import AnswerText, answer_file
from test_questions_report import ReportFixture

INTEGRATION = os.getenv("MR22_INTEGRATION") == "1"
if INTEGRATION:
    import test_chat as chat_fixture
    Base = chat_fixture.ChatTests
else:
    Base = unittest.TestCase

ASKED, REPLY = "بتوصلوا المنصورة؟", "أيوه، التوصيل للمنصورة خلال 48 ساعة."


def reply(content):
    return AIMessage(content=content, response_metadata={"token_usage": {"prompt_tokens": 10, "completion_tokens": 3},
                                                         "structured_output": True})


def vector(text):
    return [0.0, 1.0] + [0.0] * 1022 if "المنصور" in text else [1.0] + [0.0] * 1023


class AnswerTextTests(unittest.TestCase):
    settings = SimpleNamespace(File_ALLOWED_TYPES=["text/plain"], File_MAX_SIZE=1)

    def test_text_is_trimmed_and_the_question_is_one_line(self):
        body = AnswerText(question="  Do you \n ship\tabroad? ", answer="\n Yes.\n\nTo Europe. \n")
        self.assertEqual((body.question, body.answer), ("Do you ship abroad?", "Yes.\n\nTo Europe."))

    def test_empty_long_and_unsafe_text_is_refused(self):
        AnswerText(question="q" * 500, answer="a" * 2000)
        for changes in ({"question": " \n "}, {"answer": "  "}, {"question": "q" * 501}, {"answer": "a" * 2001},
                        {"question": "a\x00b"}, {"answer": "a\x1bb"}, {"kb_id": str(uuid4())}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                AnswerText(**{"question": "q", "answer": "a", **changes})

    def test_the_file_holds_both_and_its_name_never_shows_the_question(self):
        for question, answer, name in ((ASKED, REPLY, "إجابات الفريق"), (ASKED, "Yes, within 48 hours.", "Team answers")):
            upload = answer_file(AnswerText(question=question, answer=answer), self.settings)
            with upload.source as source:
                self.assertEqual(source.read().decode(), f"{question}\n\n{answer}\n")
            self.assertEqual((upload.name, upload.mime, upload.extension), (name, "text/plain", ".txt"))


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL")
class WrittenAnswerTests(ReportFixture, Base):
    def setUp(self):
        super().setUp()
        from repositories.ingestion_repository import IngestionRepository
        from routes import written_answers
        from services.versioned_ingestion import VersionedIngestion
        self.client.app.include_router(written_answers.router)
        self.enable_test_admission()
        for name, value in dict(File_ALLOWED_TYPES=["text/plain"], File_MAX_SIZE=1, INGESTION_BATCH_SIZE=2, INGESTION_MAX_CHUNKS=1000,
                                INGESTION_EMBEDDING_CONFIG_ID=self.config, MIGRATED_FILES_ROOT=self.root / "migrated").items():
            setattr(self.settings, name, value)
        self.vectors = AsyncMock(side_effect=lambda texts: [vector(text) for text in texts])
        self.jobs = IngestionRepository(self.sessions, lease_seconds=3, max_attempts=1)
        self.processor = VersionedIngestion(self.jobs, self.storage, self.settings, SimpleNamespace(aembed_documents=self.vectors))
        self.embeddings.aembed_query = AsyncMock(side_effect=vector)
        self.model.ainvoke = AsyncMock(side_effect=self.think)

    async def think(self, messages, **_):
        """Answers only from what was really found for this customer."""
        excerpt = messages[-1].content.split('<excerpt number="2"')[0]
        return reply('{"answer":"خلال 48 ساعة","source_numbers":[1]}' if "48" in excerpt else '{"answer":null,"source_numbers":[]}')

    def customer(self, message=ASKED):
        response = self.post(message=message, external_user_id=uuid4().hex)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def write(self, message, question=ASKED, answer=REPLY, status=202, headers=None):
        response = self.client.post(f"{self.report}/unanswered/{message}/answer", headers=headers or self.headers,
                                    json={"question": question, "answer": answer})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def edit(self, document, version_no, answer=REPLY, status=202, headers=None, question=ASKED):
        response = self.client.put(f"/api/v1/organizations/{self.org}/documents/{document}/answer", headers=headers or self.headers,
                                   json={"question": question, "answer": answer, "version_no": version_no})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def prepare(self, outcome="finished"):
        """The background worker takes the job that waits."""
        from services.ingestion_worker import JobWorker
        job = self.sql("SELECT id FROM ingestion_jobs WHERE state = 'QUEUED'")
        self.assertEqual(self.client.portal.call(JobWorker(self.jobs, self.processor).run, job), outcome)

    def listed(self):
        return self.get("/unanswered")["items"]

    def files(self):
        return sorted(path.read_text(encoding="utf-8") for path in self.root.rglob("*.txt"))

    def role(self, name, role):
        user, token, _, _ = self.account(name)
        granted = self.client.put(f"/api/v1/organizations/{self.org}/members/{user}", headers=self.headers, json={"role": role})
        self.assertEqual(granted.status_code, 204, granted.text)
        return {"Authorization": "Bearer " + token}

    def test_the_next_customer_gets_the_written_answer(self):
        self.assertEqual(self.customer()["status"], "answer_not_found")
        [item] = self.listed()
        self.assertEqual((item["question"], item["answer"], item["asked_again"]), (ASKED, None, False))
        saved = self.write(item["message_id"], question="بتوصلوا\nالمنصورة؟ ")
        self.assertEqual(saved, {"document_id": saved["document_id"], "version_no": 1, "question": ASKED, "answer": REPLY,
                                 "state": "preparing"})
        self.assertEqual(self.customer()["status"], "answer_not_found")  # not ready yet
        self.prepare()
        answered = self.customer("بتوصّلوا المنصوره")
        self.assertEqual((answered["status"], answered["sources"]), ("answered", [{"document_name": "إجابات الفريق", "page": None}]))
        [item] = self.listed()
        self.assertEqual((item["times"], item["answer"], item["asked_again"]), (2, {**saved, "state": "ready"}, False))
        # One document through the ordinary pipeline, in one piece whatever the usual piece size is.
        self.assertEqual(self.files(), [f"{ASKED}\n\n{REPLY}\n"])
        self.assertEqual(self.sql("SELECT count(*) || ':' || max(chunk_size) FROM document_versions WHERE storage_key LIKE '%.txt'"), "1:4000")
        self.assertEqual(self.sql("SELECT count(*) FROM chunks WHERE text LIKE '%48%'"), "1")

    def test_an_answer_that_does_not_help_brings_the_question_back_first(self):
        chat = self.chat()
        for _ in range(3):
            self.turn(chat, "not_found", ASKED, at="now() - interval '1 hour'")
        self.turn(chat, "not_found", "Do you ship abroad?", at="now() - interval '1 hour'")
        self.write(self.listed()[0]["message_id"], answer="راجع موقعنا.")
        self.assertEqual([(i["times"], i["answer"] and i["answer"]["state"]) for i in self.listed()], [(1, None), (3, "preparing")])
        self.prepare()
        self.assertEqual([(i["times"], i["asked_again"]) for i in self.listed()], [(1, False), (3, False)])
        self.assertEqual(self.customer()["status"], "answer_not_found")
        self.assertEqual([(i["times"], i["asked_again"]) for i in self.listed()], [(4, True), (1, False)])
        # A better answer settles it: only questions after the new text is ready count again.
        document = self.listed()[0]["answer"]
        self.edit(document["document_id"], 1)
        self.prepare()
        self.assertEqual([(i["times"], i["asked_again"]) for i in self.listed()], [(1, False), (4, False)])

    def test_an_edit_replaces_the_answer_when_it_is_ready(self):
        self.customer()
        message = self.listed()[0]["message_id"]
        document = self.write(message, answer="خلال 48 ساعة.")["document_id"]
        self.edit(document, 1, status=409)  # still being prepared
        self.prepare()
        edited = self.edit(document, 1, answer="مش بنوصّل دلوقتي.", question="التوصيل للمنصورة متاح؟")
        self.assertEqual((edited["version_no"], edited["state"]), (2, "preparing"))
        self.assertEqual(self.customer()["status"], "answered")  # the earlier answer serves until then
        self.assertEqual(self.listed()[0]["answer"], edited)  # and staff see that their new text is not in use yet
        self.prepare()
        self.assertEqual(self.customer()["status"], "answer_not_found")
        self.edit(document, 1, answer="نص قديم", status=409)  # somebody else changed it meanwhile
        [item] = self.listed()  # the new wording still belongs to the customer's question
        self.assertEqual((item["question"], item["answer"]["question"], item["answer"]["answer"], item["answer"]["version_no"]),
                         (ASKED, "التوصيل للمنصورة متاح؟", "مش بنوصّل دلوقتي.", 2))

    def test_two_people_answering_at_once_keep_one_answer(self):
        self.customer()
        message = self.listed()[0]["message_id"]
        def send(answer):
            return self.client.post(f"{self.report}/unanswered/{message}/answer", headers=self.headers,
                                    json={"question": ASKED, "answer": answer}).status_code
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(send, ("first", "second"))), [202, 409])
        self.write(message, status=409)
        self.assertEqual(self.sql("SELECT count(*) FROM documents WHERE mime = 'text/plain'"), "1")
        self.assertEqual(self.files(), [f"{ASKED}\n\n{self.listed()[0]['answer']['answer']}\n"])

    def test_a_failed_answer_says_so_and_can_be_saved_again(self):
        self.customer()
        self.vectors.side_effect = RuntimeError("provider down")
        document = self.write(self.listed()[0]["message_id"])["document_id"]
        self.prepare("failed")
        self.turn(self.chat(), "not_found", "New question", at="now() - interval '1 day'")
        self.assertEqual([i["answer"] and i["answer"]["state"] for i in self.listed()], ["failed", None])
        self.vectors.side_effect = lambda texts: [vector(text) for text in texts]
        self.edit(document, 1)
        self.prepare()
        self.assertEqual(self.listed()[1]["answer"]["state"], "ready")
        self.assertEqual(self.customer()["status"], "answered")

    def test_deleting_the_document_removes_its_text_and_the_question_needs_an_answer_again(self):
        self.customer()
        message = self.listed()[0]["message_id"]
        document = self.write(message)["document_id"]
        self.prepare()
        path = f"/api/v1/organizations/{self.org}/documents/{document}"
        self.assertEqual(self.client.get(path, headers=self.headers).json()["written_answer"]["answer"], REPLY)
        self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 202)
        self.assertEqual(self.sql("SELECT count(*) FROM written_answers"), "0")
        self.assertIsNone(self.listed()[0]["answer"])
        self.assertEqual(self.customer()["status"], "answer_not_found")
        self.edit(document, 1, status=404)
        self.prepare()
        self.assertEqual((self.files(), self.sql("SELECT count(*) FROM chunks WHERE text LIKE '%48%'")), ([], "0"))
        self.assertNotEqual(self.write(message)["document_id"], document)

    def test_answers_are_listed_with_the_documents_and_a_file_cannot_replace_one(self):
        self.customer()
        saved = {**self.write(self.listed()[0]["message_id"]), "state": "ready"}
        self.prepare()  # while it is being prepared, any new version is refused anyway
        self.assertEqual(self.upload(b"Friday").json()["written_answer"], None)
        listed = self.client.get(self.path, headers=self.headers).json()["items"]
        self.assertEqual([(i["name"], i["written_answer"]) for i in listed],
                         [("hours.pdf", None), ("إجابات الفريق", saved), ("hours.txt", None)])
        replaced = self.client.post(self.path, headers=self.headers, data={"document_id": saved["document_id"]},
                                    files={"file": ("new.txt", b"New", "text/plain")})
        self.assertEqual((replaced.status_code, replaced.json()["detail"]), (409, "Edit the written answer instead"))
        self.assertEqual(len(self.files()), 2)

    def test_each_knowledge_base_gets_its_own_answer_and_a_shared_one_is_answered_once(self):
        shared = self.create_assistant()["id"]
        first, self.kb = self.kb, self.client.post(f"/api/v1/organizations/{self.org}/knowledge-bases", headers=self.headers,
                                                   json={"name": "Second", "public_id": "Second"}).json()["id"]
        other = self.create_assistant()["id"]
        for assistant in (self.assistant["id"], shared, other):
            self.turn(self.chat(assistant=assistant), "not_found", ASKED, at="now() - interval '1 hour'")
        by_kb = {self.sql(f"SELECT a.kb_id FROM messages m JOIN conversations c ON c.id = m.conversation_id JOIN assistants a "
                          f"ON a.id = c.assistant_id WHERE m.id = '{i['message_id']}'"): i for i in self.listed()}
        self.assertEqual({kb: i["times"] for kb, i in by_kb.items()}, {first: 2, self.kb: 1})
        document = self.write(by_kb[self.kb]["message_id"])["document_id"]
        self.assertEqual(self.sql(f"SELECT kb_id FROM documents WHERE id = '{document}'"), self.kb)
        self.assertEqual([(i["times"], i["answer"] is None) for i in self.listed()], [(2, True), (1, False)])

    def test_only_a_customer_question_without_an_answer_can_be_answered(self):
        customer, playground = self.chat(), self.chat("dashboard")
        for message in (self.turn(customer, "answered"), self.turn(customer, "handoff"), self.turn(playground, "not_found"), uuid4()):
            self.write(message, status=404)
        question = self.turn(customer, "not_found", ASKED)
        self.write(question, answer=" ", status=422)
        self.assertEqual((self.files(), self.sql("SELECT count(*) FROM written_answers")), ([], "0"))

    def test_roles_other_organizations_and_no_text_in_logs(self):
        message = self.turn(self.chat(), "not_found", "private order 5521")
        admin, editor, viewer, agent = (self.role(name, name.upper()) for name in ("admin", "editor", "viewer", "agent"))
        _, outsider, rival, _ = self.account("outsider")
        outsider = {"Authorization": "Bearer " + outsider}
        with self.assertLogs(level="INFO") as logs:
            for headers, status in ((editor, 403), (viewer, 403), (agent, 403), (outsider, 404), ({"X-None": "1"}, 401)):
                self.write(message, "private question", "private answer", status, headers)
            foreign = self.client.post(f"/api/v1/organizations/{rival}/reports/questions/unanswered/{message}/answer", headers=outsider,
                                       json={"question": "q", "answer": "a"})
            self.assertEqual(foreign.status_code, 404)
            document = self.write(message, "private question", "private answer", headers=admin)["document_id"]
            self.prepare()
            for headers, status in ((viewer, 403), (agent, 403), (outsider, 404), (editor, 202)):  # editors work on documents
                self.edit(document, 1, "private edit", status, headers)
            foreign = self.client.put(f"/api/v1/organizations/{rival}/documents/{document}/answer", headers=outsider,
                                      json={"question": "q", "answer": "a", "version_no": 2})
            self.assertEqual(foreign.status_code, 404)
        self.assertNotIn("private", "\n".join(logs.output))
        # The database itself hides the row from every other organization.
        scoped = "SET ROLE mini_rag_tenant; SELECT set_config('mini_rag.org_id', '{}', false); SELECT count(*) FROM written_answers"
        self.assertEqual([self.sql(scoped.format(org)).splitlines()[-1] for org in (self.org, rival)], ["1", "0"])


@unittest.skipUnless(INTEGRATION, "requires disposable PostgreSQL")
class WrittenAnswerMigrationTests(PostgresFixture, unittest.TestCase):
    def test_downgrade_keeps_written_answers_and_is_clean_without_them(self):
        self.migrate(command.check)
        self.sql("""INSERT INTO organizations(id, name, slug) VALUES ('00000000-0000-4000-8000-0000000000c1', 'W', 'w-answers');
            INSERT INTO knowledge_bases(id, org_id, public_id, name) VALUES ('00000000-0000-4000-8000-0000000000c2',
                '00000000-0000-4000-8000-0000000000c1', 'wanswers', 'KB');
            INSERT INTO documents(id, org_id, kb_id, name, mime, checksum) VALUES ('00000000-0000-4000-8000-0000000000c3',
                '00000000-0000-4000-8000-0000000000c1', '00000000-0000-4000-8000-0000000000c2', 'Team answers', 'text/plain', 'x');
            INSERT INTO written_answers(document_id, org_id, kb_id, question_digest, question, answer) VALUES (
                '00000000-0000-4000-8000-0000000000c3', '00000000-0000-4000-8000-0000000000c1',
                '00000000-0000-4000-8000-0000000000c2', 'd', 'q', 'a')""")
        with self.assertRaisesRegex(Exception, "Refusing to discard written answers"):
            self.migrate(command.downgrade, "0036")
        self.sql("DELETE FROM documents WHERE id = '00000000-0000-4000-8000-0000000000c3'")
        self.assertEqual(self.sql("SELECT count(*) FROM written_answers"), "0")
        self.migrate(command.downgrade, "0036")
        self.migrate(command.upgrade, "head")
        self.migrate(command.check)


def load_tests(loader, tests, pattern):
    suite = loader.loadTestsFromTestCase(AnswerTextTests)
    if INTEGRATION:
        for case in (WrittenAnswerTests, WrittenAnswerMigrationTests):
            suite.addTests(case(name) for name in sorted(vars(case)) if name.startswith("test_"))
    return suite
