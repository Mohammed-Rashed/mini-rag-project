"""Offline checks for RAG_SCORE_THRESHOLD, RAG_EXCERPT_MAX_CHARS and per-request top_k.
Run from src (see README.md). The endpoint test assumes VECTOR_DB_DISTANCE_METHOD=cosine."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from controller.NLPController import NLPController
from routes import nlp
from stores.llm.templates import TemplateParser
from stores.vectordb.schemes import RetrievedDocument
from run_eval import evaluate, parse_retrieval, summarize


def documents(*scores):
    return [RetrievedDocument(id=str(i), text=f"text {i}", score=score,
                              metadata={"source": "dir/file.txt"})
            for i, score in enumerate(scores)]


def controller(**settings):
    instance = NLPController.__new__(NLPController)
    instance.app_settings = SimpleNamespace(**settings)
    return instance


class FilterTests(unittest.TestCase):
    def test_no_threshold_keeps_all(self):
        docs = documents(0.9, 0.1)
        self.assertEqual(controller(VECTOR_DB_DISTANCE_METHOD="cosine").filter_by_score(docs, None), docs)

    def test_similarity_keeps_higher_scores(self):
        kept = controller(VECTOR_DB_DISTANCE_METHOD="cosine").filter_by_score(documents(0.9, 0.5, 0.1), 0.5)
        self.assertEqual([d.score for d in kept], [0.9, 0.5])

    def test_euclidean_keeps_smaller_distances(self):
        kept = controller(VECTOR_DB_DISTANCE_METHOD="Euclidean").filter_by_score(documents(0.2, 0.8), 0.5)
        self.assertEqual([d.score for d in kept], [0.2])

    def test_excerpt_cap_setting(self):
        instance = controller(RAG_EXCERPT_MAX_CHARS=300, GENERATION_STRUCTURED_OUTPUT=False)
        instance.generation_client = Mock()
        instance.generation_client.invoke.return_value = AIMessage(content='{"answer":"a","source_numbers":[1]}')
        doc = RetrievedDocument(id="1", text="x" * 1000, score=1.0)
        _, sources = instance.generate_grounded_answer("Q?", [doc], templates=TemplateParser("en"))
        self.assertEqual(len(sources[0].text), 300)


class RunnerTests(unittest.TestCase):
    def test_parse_retrieval(self):
        self.assertEqual(parse_retrieval("top_k=5;threshold=0.3;retrieved=5;used=2"),
                         {"top_k": 5, "threshold": "0.3", "retrieved": 5, "used": 2})

    def test_summary_fields(self):
        rows = [
            dict(version="v", signal="answer_generated", answerable=True, excerpts_used=2,
                 structured_output=True, retrieval={"top_k": 5, "threshold": "none"}),
            dict(version="v", signal="answer_not_found", answerable=False, excerpts_used=0,
                 structured_output=False, retrieval={"top_k": 5, "threshold": "none"}),
        ]
        summary = summarize(rows)
        self.assertEqual(summary["retrieval_settings"], ["top_k=5;threshold=none"])
        self.assertEqual(summary["avg_excerpts_used"], 1)
        self.assertEqual(summary["structured_output_rate"], 0.5)


class EndpointTests(unittest.TestCase):
    def test_overrides_and_threshold(self):
        app = FastAPI()
        app.include_router(nlp.nlp_router)
        app.dependency_overrides[nlp.require_legacy_rehearsal] = lambda: None
        app.vectordb_client = app.embedding_client = None
        app.generation_client = Mock()
        model = app.generation_client.invoke
        model.return_value = AIMessage(content='{"answer":"a","source_numbers":[1]}')
        client = TestClient(app)
        app.state.catalog = AsyncMock()
        app.state.catalog.files.return_value = [SimpleNamespace(original_name="file.txt")]
        case = dict(project_id="Test", question="Q?", expected_files=["file.txt"], answerable=True)

        with patch.object(nlp, "_get_project", AsyncMock(return_value=SimpleNamespace(id=1))), \
             patch.object(nlp.NLPController, "search_vector_db_collection",
                          return_value=documents(0.9, 0.1)) as search:
            args = SimpleNamespace(version="unknown", judge_url=None, top_k=7, score_threshold=0.5)
            row = evaluate(client, case, args)
            self.assertEqual(search.call_args.kwargs["limit"], 7)
            self.assertEqual(row["retrieval"], {"top_k": 7, "threshold": "0.5", "retrieved": 2, "used": 1})
            self.assertEqual(model.call_args.args[0][1].content.count("</excerpt>"), 1)

            model.reset_mock()
            row = evaluate(client, case, SimpleNamespace(version="unknown", judge_url=None,
                                                         top_k=None, score_threshold=0.95))
            self.assertEqual(row["signal"], "answer_not_found")
            self.assertEqual(row["excerpts_used"], 0)
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
