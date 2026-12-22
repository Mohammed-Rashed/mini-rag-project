"""MR-17 protocol and metric checks; no provider calls or running API required."""
import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from langchain_core.documents import Document

from run_scoped_eval import EvaluationError, evaluate, main, run, seed, validate_state
from scoped_metrics import contains, load_dataset, percentile, score_answer, summarize
from retrieval_probe import RetrievalProbe

DATASET = Path(__file__).parent / "datasets/support"


class ScopedEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.dataset = load_dataset(DATASET)
        self.state = {"schema": "mr17-state-v1", "org_id": str(uuid4()), "kb_id": str(uuid4()),
                      "fingerprint": self.dataset["fingerprint"], "complete": True, "documents": []}
        for name, file in self.dataset["files"].items():
            self.state["documents"].append({"document_id": str(uuid4()), "version_id": str(uuid4()),
                                           "name": name, "checksum": file["checksum"]})

    def response(self, case):
        return {"answer": case["expected_answer"] or "No supported answer.",
                "signal": "answer_generated" if case["answerable"] else "answer_not_found",
                "sources": [{"chunk_id": str(uuid4()), "file_name": name, "page": None,
                             "text": self.dataset["files"][name]["text"]} for name in case["expected_files"]]}

    def listing(self):
        return {"items": [{**d, "active_version_id": d["version_id"], "status": "READY",
                            "version_status": "READY", "job_status": "COMPLETED"}
                           for d in self.state["documents"]], "total_pages": 1}

    def client(self, handler):
        return httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))

    def test_labels_and_fingerprint(self):
        cases = self.dataset["cases"]
        self.assertEqual(len(cases), 36)
        self.assertEqual(sum(c["lang"] == "ar" for c in cases), 18)
        self.assertEqual(sum(not c["answerable"] for c in cases), 6)
        self.assertEqual(self.dataset["fingerprint"], load_dataset(DATASET)["fingerprint"])
        for case in cases:
            self.assertTrue(score_answer(case, {"status": 200, **self.response(case)})["success_proxy"], case["id"])

    def test_lexical_boundaries_and_missing_latency(self):
        self.assertTrue(contains("السعر ٥٠ جنيه", "50"))
        self.assertFalse(contains("150 EGP", "50"))
        self.assertFalse(contains("unopened", "opened"))
        self.assertIsNone(percentile([None, float("nan"), -1], .95))
        self.assertEqual(percentile([1, 2, 3, 4], .95), 4)

    def test_missing_evidence_and_invalid_contract_fail(self):
        case = next(c for c in self.dataset["cases"] if len(c["expected_files"]) > 1)
        value = self.response(case)
        value["sources"] = value["sources"][:1]
        score = score_answer(case, {"status": 200, **value})
        self.assertFalse(score["success_proxy"])
        self.assertLess(score["evidence_span_recall"], 1)
        for bad in (None, 12, [], {"chunk_id": 12}, {"chunk_id": "bad"}):
            with self.subTest(source=bad):
                self.assertFalse(score_answer(case, {"status": 200, **value, "sources": [bad]})["format_valid"])
        value = self.response(case)
        value["sources"].append(value["sources"][0])
        self.assertFalse(score_answer(case, {"status": 200, **value})["format_valid"])

    def test_errors_stay_in_denominator_and_revisions_match_across_locales(self):
        case = self.dataset["cases"][0]
        rows = [{**case, **score_answer(case, {"status": status, **self.response(case)}),
                 "prompt_version": version} for status, version in ((200, "rag-en-v4"), (500, "rag-ar-v4"))]
        result = summarize(rows)
        self.assertEqual(result["overall_success_proxy"], .5)
        self.assertFalse(result["mixed_prompt_revisions"])
        self.assertIsNone(result["latency_ms"]["p50"])
        self.assertIsNone(result["semantic_faithfulness"])
        rows[-1]["prompt_version"] = "rag-ar-v2"
        self.assertTrue(summarize(rows)["mixed_prompt_revisions"])

    def test_dry_run_and_provider_opt_in(self):
        with patch("run_scoped_eval.httpx.Client") as client, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--dry-run"]), 0)
            client.assert_not_called()
        with patch.dict("os.environ", {}, clear=True), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main([])

    def test_seed_resume_and_corpus_drift(self):
        uploaded = []
        documents = iter(self.state["documents"])
        def handler(request):
            if request.method == "POST" and request.url.path.endswith("knowledge-bases"):
                return httpx.Response(200, json={"id": self.state["kb_id"]})
            if request.method == "POST":
                document = next(documents)
                uploaded.append(document["name"])
                return httpx.Response(200, json=document)
            if request.url.path.endswith("/documents"):
                return httpx.Response(200, json=self.listing())
            document = next(d for d in self.listing()["items"] if request.url.path.endswith(d["document_id"]))
            return httpx.Response(200, json=document)
        with tempfile.TemporaryDirectory() as directory, self.client(handler) as client:
            path = Path(directory) / "state.json"
            state = seed(client, self.dataset, self.state["org_id"], path)
            self.assertEqual(len(uploaded), 4)
            seed(client, self.dataset, self.state["org_id"], path, resume=True)
            self.assertEqual(len(uploaded), 4)
            validate_state(client, self.dataset, state)
            self.state["documents"][0]["checksum"] = "changed"
            with self.assertRaises(EvaluationError):
                validate_state(client, self.dataset, state)

    def test_api_errors_do_not_export_response_secrets(self):
        with self.client(lambda _: httpx.Response(403, json={"detail": "private-token"})) as client:
            row = evaluate(client, self.dataset["cases"][0], self.state, 3, None)
        self.assertEqual(row["error"], "http_error")
        self.assertNotIn("private-token", json.dumps(row))

    def test_complete_mock_run_and_unknown_corpus_stop(self):
        by_question = {c["question"]: c for c in self.dataset["cases"]}
        calls = []
        unknown = False
        def handler(request):
            if request.method == "GET":
                return httpx.Response(200, json=self.listing())
            case = by_question[json.loads(request.content)["question"]]
            calls.append(case["id"])
            value = self.response(case)
            if unknown:
                value["sources"][0]["file_name"] = "private.txt"
                value["sources"][0]["text"] = "private excerpt"
                value["answer"] = "private answer"
            return httpx.Response(200, json=value, headers={"X-Prompt-Version": f"rag-{case['lang']}-v4",
                "Server-Timing": "retrieval;dur=1.5, generation;dur=2", "X-Total-Tokens": "12"})
        with tempfile.TemporaryDirectory() as directory, self.client(handler) as client:
            args = SimpleNamespace(output=directory, config_label="mock-only", limit=None, top_k=3,
                                   score_threshold=None, measure_retrieval=False, min_success_proxy=1)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(run(args, self.dataset, client, self.state)), 0)
            report = json.loads(next(Path(directory).glob("*/summary.json")).read_text())
            self.assertTrue(report["complete"])
            self.assertEqual(report["summary"]["questions"], 36)
            self.assertEqual(report["summary"]["overall_success_proxy"], 1)
            self.assertEqual(report["summary"]["token_samples"], 36)
            calls.clear()
            unknown = True
            with self.assertRaises(EvaluationError):
                asyncio.run(run(args, self.dataset, client, self.state))
            self.assertEqual(len(calls), 1)
            outputs = "".join(p.read_text() for p in Path(directory).glob("*/results.jsonl"))
            self.assertNotIn("private excerpt", outputs)
            self.assertNotIn("private answer", outputs)


class RetrievalProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_revalidated_and_threshold_applied(self):
        access = SimpleNamespace(validate=AsyncMock())
        document = Document(page_content="Synthetic evidence", metadata={"chunk_id": str(uuid4()),
            "file_name": "policy_en.txt", "score": .5, "storage_key": "private"})
        retriever = SimpleNamespace(ainvoke=AsyncMock(return_value=[document]))
        probe = RetrievalProbe(access, "snapshot", retriever, None)
        result = await probe.retrieve("question", .6)
        self.assertEqual(access.validate.await_count, 2)
        self.assertEqual(len(result["raw"]), 1)
        self.assertEqual(result["filtered"], [])
        self.assertNotIn("private", json.dumps(result))
        access.validate.side_effect = ValueError("revoked")
        with self.assertRaises(ValueError):
            await probe.retrieve("question")
        self.assertEqual(retriever.ainvoke.await_count, 1)


if __name__ == "__main__":
    unittest.main()
