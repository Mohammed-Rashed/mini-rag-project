"""Integrity checks for question sets under eval/datasets/<name>/. Run from src (see README.md)."""
import json
import unittest

from run_eval import ROOT

TYPES = {"single", "reasoning", "conflict", "cross_lingual", "multi_file", "unanswerable"}


class DatasetTests(unittest.TestCase):
    def test_datasets(self):
        folders = sorted(p for p in (ROOT / "datasets").iterdir() if p.is_dir())
        self.assertTrue(folders)
        for folder in folders:
            with self.subTest(dataset=folder.name):
                lines = (folder / "questions.jsonl").read_text(encoding="utf-8").splitlines()
                cases = [json.loads(line) for line in lines if line.strip()]
                files = {p.name for p in (folder / "files").glob("*.txt")}
                self.assertTrue(files)
                self.assertEqual(len({c["question"] for c in cases}), len(cases))
                self.assertEqual(len({c["project_id"] for c in cases}), 1)
                for case in cases:
                    self.assertIn(case.get("type"), TYPES)
                    self.assertEqual(case["answerable"], case["type"] != "unanswerable")
                    self.assertEqual(case["answerable"], bool(case["expected_answer"]))
                    self.assertEqual(case["answerable"], bool(case["expected_files"]))
                    self.assertLessEqual(set(case["expected_files"]), files)
                    if case["type"] == "multi_file":
                        self.assertGreater(len(case["expected_files"]), 1)


if __name__ == "__main__":
    unittest.main()
