"""MR-24 offline chunking/lexical diagnostics; never calls an API or provider."""
import argparse
import hashlib
import json
import math
import platform
import re
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from statistics import mean
from time import perf_counter

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from langchain_core.documents import Document

from helpers.queue_config import QueueOptions
from services.document_parsing import split_content
from scoped_metrics import evidence_metrics, load_dataset, normalize, percentile


BASE_SIZE = QueueOptions.model_fields["INGESTION_CHUNK_SIZE"].default
BASE_OVERLAP = QueueOptions.model_fields["INGESTION_CHUNK_OVERLAP"].default
VARIANTS = (
    ("current-character-defaults", BASE_SIZE, BASE_OVERLAP, False),
    ("smaller-character", 400, 50, False),
    ("paragraph-bounded", BASE_SIZE, BASE_OVERLAP, True),
)


def tokenize(text):
    # Deliberately simple: no Arabic stemming, synonym expansion or stopword list.
    return re.findall(r"\w+", normalize(text))


def chunks_for(dataset, size, overlap, paragraphs=False):
    if type(size) is not int or type(overlap) is not int or not 0 <= overlap < size <= 10000:
        raise ValueError("Invalid chunk bounds")
    chunks = []
    for name, file in sorted(dataset["files"].items()):
        parts = file["text"].split("\n\n") if paragraphs else [file["text"]]
        documents = [Document(page_content=part) for part in parts if part.strip()]
        for index, chunk in enumerate(split_content(documents, name, False, size, overlap)):
            text = chunk.page_content
            identity = json.dumps([name, index, text], ensure_ascii=False).encode()
            chunks.append({"chunk_id": hashlib.sha256(identity).hexdigest(),
                           "file_name": name, "text": text})
    if not chunks:
        raise ValueError("Dataset produced no chunks")
    return chunks


class LexicalIndex:
    """Small, deterministic BM25 diagnostic; not PostgreSQL FTS or production search."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.terms = [Counter(tokenize(c["text"])) for c in chunks]
        self.lengths = [sum(terms.values()) for terms in self.terms]
        self.average_length = mean(self.lengths) or 1
        self.frequency = Counter(term for terms in self.terms for term in terms)

    def retrieve(self, question, k):
        if type(k) is not int or not 1 <= k <= 20:
            raise ValueError("k must be between 1 and 20")
        query = set(tokenize(question))
        scores = []
        for chunk, terms, length in zip(self.chunks, self.terms, self.lengths):
            score = 0.0
            for term in sorted(query & terms.keys()):
                frequency = self.frequency[term]
                idf = math.log(1 + (len(self.chunks) - frequency + .5) / (frequency + .5))
                tf = terms[term]
                score += idf * tf * 2.2 / (tf + 1.2 * (.25 + .75 * length / self.average_length))
            if score > 0:
                scores.append((score, chunk))
        scores.sort(key=lambda item: (-item[0], item[1]["file_name"], item[1]["chunk_id"]))
        return [chunk for _, chunk in scores[:k]]


def summarize(rows):
    positives = [row for row in rows if row["answerable"]]
    negatives = [row for row in rows if not row["answerable"]]
    return {
        "questions": len(rows), "answerable": len(positives),
        "source_file_recall_at_k": mean(r["source_file_recall"] for r in positives) if positives else None,
        "evidence_span_recall_at_k": mean(r["evidence_span_recall"] for r in positives) if positives else None,
        "full_evidence_hit_rate": mean(r["evidence_span_recall"] == 1 for r in positives) if positives else None,
        # A retrieval candidate is not a generated answer or an abstention decision.
        "unanswerable_candidate_rate": mean(r["returned"] > 0 for r in negatives) if negatives else None,
        "context_characters_mean": mean(r["context_characters"] for r in rows) if rows else None,
    }


def experiment(dataset, k=5, repeats=5):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("repeats must be between 1 and 20")
    if type(k) is not int or not 1 <= k <= 20:
        raise ValueError("k must be between 1 and 20")
    variants = []
    for name, size, overlap, paragraphs in VARIANTS:
        chunks = chunks_for(dataset, size, overlap, paragraphs)
        index = LexicalIndex(chunks)
        rows, timings = [], []
        for case in dataset["cases"]:
            index.retrieve(case["question"], k)  # one unmeasured warmup per query
            for _ in range(repeats):
                start = perf_counter()
                retrieved = index.retrieve(case["question"], k)
                timings.append((perf_counter() - start) * 1000)
            rows.append({"id": case["id"], "lang": case["lang"], "type": case.get("type", "unlabelled"),
                         "answerable": case["answerable"], "returned": len(retrieved),
                         "context_characters": sum(len(c["text"]) for c in retrieved),
                         **evidence_metrics(case, retrieved)})
        capacities = [evidence_metrics(c, chunks)["evidence_span_recall"]
                      for c in dataset["cases"] if c["answerable"]]
        variants.append({"name": name, "chunk_size_characters": size, "overlap_characters": overlap,
                         "paragraph_boundaries": paragraphs, "chunks": len(chunks),
                         "indexed_characters": sum(len(c["text"]) for c in chunks),
                         "corpus_evidence_capacity": mean(capacities) if capacities else None,
                         "metrics": summarize(rows),
                         "by_language": {lang: summarize([r for r in rows if r["lang"] == lang])
                                         for lang in sorted({r["lang"] for r in rows})},
                         "by_type": {kind: summarize([r for r in rows if r["type"] == kind])
                                     for kind in sorted({r["type"] for r in rows})},
                         "lexical_latency_ms": {"samples": len(timings), "p50": percentile(timings, .5),
                                                "p95": percentile(timings, .95)}, "rows": rows})
    return {"schema": "mr24-offline-diagnostics-v1", "dataset": dataset["manifest"]["id"],
            "environment": {"python": platform.python_version(),
                            "langchain-text-splitters": version("langchain-text-splitters")},
            "fingerprint": dataset["fingerprint"], "k": k, "repeats": repeats,
            "method": "python-bm25-normalized-v1", "provider_calls": 0,
            "tokens": None, "dense": None, "hybrid": None, "reranking": None, "query_rewrite": None,
            "warning": "Offline lexical/chunk diagnostics only; no dense, PostgreSQL FTS, Arabic morphology, "
                       "citation faithfulness, abstention, tenant isolation or live model quality measurement.",
            "variants": variants}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "datasets/support")
    parser.add_argument("--output", type=Path, default=ROOT / "results/mr24-quality.json")
    parser.add_argument("--k", type=int, choices=range(1, 21), default=5)
    parser.add_argument("--repeats", type=int, choices=range(1, 21), default=5)
    args = parser.parse_args(argv)
    report = experiment(load_dataset(args.dataset), args.k, args.repeats)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(args.output), "provider_calls": 0,
                      "variants": [{"name": v["name"], "chunks": v["chunks"], **v["metrics"]}
                                   for v in report["variants"]]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
