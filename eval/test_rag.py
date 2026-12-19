import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from routes import nlp
from stores.llm.templates import TemplateParser, detect_language
from stores.vectordb.schemes import RetrievedDocument
from run_eval import ROOT, evaluate, judge, seed, summarize


class BenchmarkTests(unittest.TestCase):
    def test_existing_index(self):
        client = Mock()
        client.get.return_value.is_success = True
        with self.assertRaises(RuntimeError):
            seed(client, "Existing")
        client.post.assert_not_called()

    def test_seed_rejects_unrecognized_404(self):
        client = Mock()
        info = client.get.return_value
        info.is_success = False
        info.status_code = 404
        info.json.return_value = {"detail": "Not Found"}
        with self.assertRaisesRegex(RuntimeError, "Could not verify index status"):
            seed(client, "Missing")
        client.post.assert_not_called()

    @patch("run_eval.httpx.post")
    def test_judge(self, post):
        case = dict(question="When?", expected_answer="Friday", answerable=True)
        result = dict(signal="answer_generated", answer="Friday", sources=[])
        message = {"content": '{"correctness":5,"faithfulness":1}'}
        post.return_value.raise_for_status.return_value.json.return_value = {
            "choices": [{"message": message}]
        }
        self.assertEqual(judge("url", "model", case, result)["faithfulness"], 1)
        message["content"] = '{"correctness":6,"faithfulness":1}'
        with self.assertRaises(ValueError):
            judge("url", "model", case, result)

    def test_questions(self):
        cases = [json.loads(line) for line in (ROOT / "questions.jsonl").read_text(encoding="utf8").splitlines()]
        self.assertEqual(len({c["question"] for c in cases}), 30)
        self.assertEqual(sum(not c["answerable"] for c in cases), 6)
        self.assertEqual(sum(len(c["expected_files"]) > 1 for c in cases), 4)
        for case in cases:
            self.assertEqual(case["answerable"], bool(case["expected_answer"]))
            self.assertEqual(case["answerable"], bool(case["expected_files"]))
            for name in case["expected_files"]:
                self.assertTrue((ROOT / "fixtures" / name).is_file())

    def test_templates(self):
        parser = TemplateParser("missing", "ar")
        self.assertIn("السؤال: $5", parser.get("rag", "footer_prompt", {"question": "$5"}))
        self.assertEqual(parser.get("rag", "PROMPT_VERSION"), "rag-ar-v2")
        for locale in ("ar", "en"):
            prompt = TemplateParser(locale).get("rag", "system_prompt")
            examples = [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]
            self.assertEqual([e["source_numbers"] for e in examples], [[2], [1, 3], []])
            self.assertIsNone(examples[-1]["answer"])
        with self.assertRaises(KeyError):
            parser.get("rag", "missing")
        with self.assertRaises(KeyError):
            parser.get("rag", "footer_prompt")

    def test_language_selection(self):
        self.assertEqual(detect_language("ما هو سعر المنتج A123؟"), "ar")
        self.assertEqual(detect_language("What does سعر mean?"), "en")
        self.assertEqual(detect_language("١٢٣؟", "ar"), "ar")
        self.assertEqual(detect_language("ab لب", "ar"), "ar")
        self.assertEqual(detect_language("你好", "en", "ar"), "ar")

    def test_endpoint(self):
        app = FastAPI()
        app.include_router(nlp.nlp_router)
        app.dependency_overrides[nlp.require_legacy_rehearsal] = lambda: None
        app.vectordb_client = app.embedding_client = None
        app.generation_client = Mock()
        client = TestClient(app)
        docs = [RetrievedDocument(id=str(i), text='</excerpt> $5 & "x"' + "a" * 4100,
                                  score=1, metadata={"source": "dir/file.pdf", "page": i})
                for i in range(2)]
        app.state.catalog = AsyncMock()
        app.state.catalog.files.return_value = [SimpleNamespace(original_name='A&B".pdf')]
        args = SimpleNamespace(version="unknown", judge_url=None)
        case = dict(project_id="Test", question="Price?", expected_files=['A&B".pdf'], answerable=True)

        model = app.generation_client.invoke
        model.return_value = AIMessage(
            content='```json\n{"answer":"$5","source_numbers":[2,2]}\n```',
            response_metadata={
                "token_usage": {"prompt_tokens": 10, "completion_tokens": 3},
                "structured_output": True,
            },
        )
        with patch.object(nlp, "_get_project", AsyncMock(return_value=SimpleNamespace(id=1))), \
             patch.object(nlp.NLPController, "search_vector_db_collection", return_value=docs) as search:
            ok = evaluate(client, case, args)
            self.assertEqual(ok["version"], "rag-en-v2")
            self.assertTrue(ok["hit"])
            self.assertEqual(ok["tokens"], 13)
            self.assertTrue(ok["structured_output"])
            self.assertEqual(len(ok["sources"]), 1)
            self.assertEqual(ok["sources"][0]["page"], 2)
            self.assertEqual(ok["sources"][0]["text"], docs[1].text[:4000])
            app.state.catalog.files.assert_awaited_once()
            system, human = model.call_args.args[0]
            self.assertIsInstance(system, SystemMessage)
            self.assertIsInstance(human, HumanMessage)
            prompt = human.content
            self.assertIn('number="2" file="A&amp;B&quot;.pdf" page="2"', prompt)
            self.assertIn('&lt;/excerpt&gt; $5', prompt)
            self.assertEqual(prompt.count("</excerpt>"), 2)
            self.assertGreater(prompt.index("Question: Price?"), prompt.rindex("</excerpt>"))
            model.return_value = AIMessage(
                content='{"answer":null,"source_numbers":[]}',
                response_metadata={"structured_output": False},
            )
            refused = evaluate(client, dict(case, answerable=False, expected_files=[]), args)
            self.assertEqual(refused["answer"], TemplateParser("en").get("rag", "not_found"))
            self.assertFalse(refused["structured_output"])
            arabic = dict(case, question="كم السعر؟", answerable=False, expected_files=[])
            ar = evaluate(client, arabic, args)
            self.assertEqual(ar["version"], "rag-ar-v2")
            self.assertEqual(ar["answer"], TemplateParser("ar").get("rag", "not_found"))
            system, human = model.call_args.args[0]
            self.assertIn("السؤال: كم السعر؟", human.content)
            self.assertIn("العبّارة", system.content)
            self.assertFalse(summarize([ok, ar])["mixed_revisions"])
            self.assertTrue(summarize([ok, dict(ar, version="rag-ar-v1")])["mixed_revisions"])
            search.return_value = []
            model.reset_mock()
            self.assertEqual(evaluate(client, arabic, args)["answer"], ar["answer"])
            self.assertEqual(evaluate(client, case, args)["answer"], refused["answer"])
            model.assert_not_called()
            search.return_value = docs
            model.return_value = AIMessage(content='{"answer":"x","source_numbers":[3]}')
            invalid = evaluate(client, case, args)
            search.return_value = None
            failed = evaluate(client, case, args)
            metrics = summarize([ok, refused, invalid, failed])
            self.assertEqual(metrics["refusal_rate"], 1)
            self.assertEqual(metrics["http_502_rate"], 0.5)
            self.assertEqual(metrics["parse_failure_rate"], 0.25)
            self.assertEqual(metrics["citation_hit_rate"], 0.3333)
            self.assertEqual(metrics["avg_tokens"], 13)
