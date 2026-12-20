"""MR-24 diagnostic correctness; synthetic corpus, zero paid calls."""
import copy
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.documents import Document

from experiment_retrieval_quality import (BASE_OVERLAP, BASE_SIZE, LexicalIndex,
                                           chunks_for, experiment, main, summarize, tokenize)
from scoped_metrics import load_dataset
from services.document_parsing import split_content


DATASET = Path(__file__).parent / "datasets/support"


class QualityExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_dataset(DATASET)

    def test_baseline_uses_production_splitter_defaults_and_keeps_provenance(self):
        chunks = chunks_for(self.dataset, BASE_SIZE, BASE_OVERLAP)
        expected = []
        for name, file in sorted(self.dataset["files"].items()):
            expected.extend((name, doc.page_content) for doc in split_content(
                [Document(page_content=file["text"])], name, False, BASE_SIZE, BASE_OVERLAP))
        self.assertEqual([(c["file_name"], c["text"]) for c in chunks], expected)
        self.assertEqual(len(chunks), len({c["chunk_id"] for c in chunks}))
        self.assertEqual(chunks, chunks_for(self.dataset, BASE_SIZE, BASE_OVERLAP))
        self.assertTrue(all(len(c["text"]) <= BASE_SIZE for c in chunks))

    def test_paragraph_variant_does_not_join_across_boundaries(self):
        dataset = {"files": {"x.txt": {"text": "first paragraph\n\nsecond paragraph"}}}
        self.assertEqual([c["text"] for c in chunks_for(dataset, 100, 5, True)],
                         ["first paragraph", "second paragraph"])
        self.assertEqual(len(chunks_for(dataset, 100, 5)), 1)

    def test_unicode_exact_identifiers_and_missing_words(self):
        self.assertEqual(tokenize("السِّعر ٥٠ ـجنيه"), tokenize("السعر 50 جنيه"))
        chunks = [{"chunk_id": "a", "file_name": "a.txt", "text": "Order 150"},
                  {"chunk_id": "b", "file_name": "b.txt", "text": "Order 50"}]
        index = LexicalIndex(chunks)
        self.assertEqual(index.retrieve("٥٠", 5), [chunks[1]])
        self.assertEqual(index.retrieve("missing", 5), [])
        self.assertEqual(index.retrieve("", 5), [])

    def test_bm25_formula_and_tie_order(self):
        chunks = [{"chunk_id": "2", "file_name": "b.txt", "text": "parcel"},
                  {"chunk_id": "1", "file_name": "a.txt", "text": "parcel"},
                  {"chunk_id": "3", "file_name": "c.txt", "text": "different"}]
        index = LexicalIndex(chunks)
        self.assertEqual(index.retrieve("parcel", 1), [chunks[1]])
        # With equal lengths/frequencies, the rarer term ranks first.
        self.assertEqual(index.retrieve("different parcel", 3)[0], chunks[2])
        self.assertEqual(index.retrieve("parcel parcel", 3), index.retrieve("parcel", 3))

    def test_invalid_bounds_fail(self):
        for size, overlap in ((0, 0), (20, 20), (10001, 0), (10, -1), (True, 0)):
            with self.assertRaises(ValueError):
                chunks_for(self.dataset, size, overlap)
        for value in (0, 21, True):
            with self.assertRaises(ValueError):
                experiment(self.dataset, k=value)
            with self.assertRaises(ValueError):
                experiment(self.dataset, repeats=value)

    def test_report_denominators_and_unmeasured_fields(self):
        report = experiment(self.dataset, k=5, repeats=1)
        self.assertEqual(report["fingerprint"], self.dataset["fingerprint"])
        self.assertEqual(report["provider_calls"], 0)
        for key in ("tokens", "dense", "hybrid", "reranking", "query_rewrite"):
            self.assertIsNone(report[key])
        for variant in report["variants"]:
            self.assertEqual(variant["metrics"]["questions"], 36)
            self.assertEqual(variant["metrics"]["answerable"], 30)
            self.assertEqual(variant["by_language"]["ar"]["questions"], 18)
            self.assertEqual(variant["by_language"]["en"]["questions"], 18)
            self.assertEqual(variant["lexical_latency_ms"]["samples"], 36)
            self.assertGreaterEqual(variant["lexical_latency_ms"]["p95"],
                                    variant["lexical_latency_ms"]["p50"])
            for row in variant["rows"]:
                if not row["answerable"]:
                    self.assertIsNone(row["evidence_span_recall"])
        self.assertIsNone(summarize([])["evidence_span_recall_at_k"])
        dataset = copy.deepcopy(self.dataset)
        dataset["cases"] = [c for c in dataset["cases"] if not c["answerable"]]
        self.assertIsNone(experiment(dataset, repeats=1)["variants"][0]["corpus_evidence_capacity"])

    def test_labels_never_affect_ranking(self):
        modified = copy.deepcopy(self.dataset)
        for case in modified["cases"]:
            case["expected_answer"] = "misleading answer"
            case["expected_files"] = ["untrusted_note.txt"]
            case["relevant_spans"] = [{"file": "untrusted_note.txt", "text": "nonexistent"}]
        observed = []
        original = LexicalIndex.retrieve

        def capture(instance, question, k):
            result = original(instance, question, k)
            observed.append([c["chunk_id"] for c in result])
            return result

        with patch.object(LexicalIndex, "retrieve", capture):
            experiment(self.dataset, repeats=1)
            first = observed[:]
            observed.clear()
            experiment(modified, repeats=1)
        self.assertEqual(first, observed)

    def test_cli_writes_report_without_question_or_source_text(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            target = Path(directory) / "report.json"
            self.assertEqual(main(["--output", str(target), "--repeats", "1"]), 0)
            report = json.loads(target.read_text())
            self.assertEqual(report["schema"], "mr24-offline-diagnostics-v1")
            self.assertNotIn("question", report["variants"][0]["rows"][0])
            self.assertNotIn("text", report["variants"][0]["rows"][0])

    def test_standalone_cli_from_another_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            script = Path(__file__).parent / "experiment_retrieval_quality.py"
            result = subprocess.run([sys.executable, str(script), "--output", str(target),
                                     "--repeats", "1"], cwd=directory, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(target.read_text())["provider_calls"], 0)


if __name__ == "__main__":
    unittest.main()
