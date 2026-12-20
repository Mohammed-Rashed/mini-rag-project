"""Labeled evaluation metrics. Lexical checks never claim semantic grounding."""
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from statistics import mean
from uuid import UUID


def normalize(value):
    value = unicodedata.normalize("NFKD", value).casefold().replace("ـ", "")
    value = "".join(c for c in value if unicodedata.category(c) != "Mn")
    value = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    return " ".join(value.split())


def contains(value, term):
    value, term = normalize(value), normalize(term)
    boundary = r"\d" if term.isdecimal() else r"\w"
    return bool(re.search(r"(?<!" + boundary + ")" + re.escape(term) + r"(?!" + boundary + ")", value))


def percentile(values, fraction):
    """Nearest-rank percentile; missing samples stay missing, never become zero."""
    values = sorted(v for v in values if type(v) in (int, float) and math.isfinite(v) and v >= 0)
    return values[max(0, math.ceil(fraction * len(values)) - 1)] if values else None


def load_dataset(directory):
    directory = Path(directory).resolve()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    files = {}
    for name in manifest["files"]:
        if Path(name).name != name or not name.endswith(".txt") or "\\" in name:
            raise ValueError("Dataset files must be local TXT basenames")
        raw = (directory / "files" / name).read_bytes()
        files[name] = {"path": directory / "files" / name, "text": raw.decode("utf-8"),
                       "checksum": hashlib.sha256(raw).hexdigest()}
    if manifest["questions"] != "questions.jsonl":
        raise ValueError("Unsupported questions path")
    cases = [json.loads(line) for line in (directory / "questions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    if not cases or len(cases) > 500 or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Question IDs must be unique and bounded")
    for case in cases:
        if case["lang"] not in manifest["languages"] or not 0 < len(case["question"].strip()) <= 1000:
            raise ValueError("Invalid question language or length")
        if type(case["answerable"]) is not bool or case["answerable"] != bool(case["expected_answer"]):
            raise ValueError("Inconsistent answer label")
        if set(case["expected_files"]) - files.keys() or case["answerable"] != bool(case["expected_files"]):
            raise ValueError("Inconsistent source labels")
        if case["answerable"] != bool(case["relevant_spans"]) or case["answerable"] != bool(case["required_concepts"]):
            raise ValueError("Answerable questions require evidence and concept labels")
        for span in case["relevant_spans"]:
            if span["file"] not in case["expected_files"] or not span["text"] or span["text"] not in files[span["file"]]["text"]:
                raise ValueError("Evidence labels must quote the corpus exactly")
        if any(not group or any(not isinstance(term, str) or not term.strip() for term in group)
               for group in case["required_concepts"]):
            raise ValueError("Invalid concept alternatives")
    fingerprint = hashlib.sha256(json.dumps({"manifest": manifest, "cases": cases,
        "files": {name: item["checksum"] for name, item in files.items()}},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {"manifest": manifest, "cases": cases, "files": files, "fingerprint": fingerprint}


def evidence_metrics(case, sources):
    expected = set(case["expected_files"])
    files = {source.get("file_name") for source in sources}
    spans = case["relevant_spans"]
    covered = [any(source.get("file_name") == span["file"] and
                   normalize(span["text"]) in normalize(source.get("text", "")) for source in sources) for span in spans]
    supported = [any(source.get("file_name") == span["file"] and
                     normalize(span["text"]) in normalize(source.get("text", "")) for span in spans) for source in sources]
    return {
        "source_file_recall": len(expected & files) / len(expected) if expected else None,
        "citation_file_precision": len(expected & files) / len(files) if files else (0.0 if expected else None),
        "evidence_span_recall": sum(covered) / len(spans) if spans else None,
        "citation_span_precision_proxy": sum(supported) / len(sources) if sources else (0.0 if expected else None),
    }


def score_answer(case, row):
    sources = row.get("sources", [])
    valid = (row.get("status") == 200 and row.get("signal") in ("answer_generated", "answer_not_found")
             and isinstance(row.get("answer"), str) and bool(row["answer"].strip()) and isinstance(sources, list))
    ids = []
    if valid:
        for source in sources:
            try:
                if not isinstance(source, dict) or not isinstance(source.get("chunk_id"), str):
                    raise ValueError
                UUID(source["chunk_id"])
                if not isinstance(source["text"], str) or not source["text"].strip():
                    raise ValueError
                name, page = source["file_name"], source["page"]
                if not isinstance(name, str) or Path(name).name != name or "\\" in name:
                    raise ValueError
                if page is not None and (type(page) is not int or page < 1):
                    raise ValueError
                ids.append(source["chunk_id"])
            except (ValueError, TypeError, KeyError):
                valid = False
                break
        valid = valid and len(set(ids)) == len(ids)
        valid = valid and ((row["signal"] == "answer_generated") == bool(sources))
    result = {"format_valid": valid}
    if not valid:
        return {**result, "success_proxy": False, "correct_abstention": False if not case["answerable"] else None,
                "false_abstention": False, **({key: 0.0 for key in ("source_file_recall", "citation_file_precision",
                "evidence_span_recall", "citation_span_precision_proxy", "concept_match_proxy")} if case["answerable"] else {})}
    if not case["answerable"]:
        return {**result, "correct_abstention": row["signal"] == "answer_not_found" and not sources,
                "success_proxy": row["signal"] == "answer_not_found" and not sources}
    evidence = evidence_metrics(case, sources)
    concepts = all(any(contains(row["answer"], term) for term in group) for group in case["required_concepts"])
    return {**result, **evidence, "concept_match_proxy": concepts,
            "false_abstention": row["signal"] == "answer_not_found",
            "success_proxy": row["signal"] == "answer_generated" and concepts and evidence["evidence_span_recall"] == 1.0}


def summarize(rows):
    def average(key, subset):
        values = [r[key] for r in subset if type(r.get(key)) in (int, float, bool)]
        return mean(values) if values else None
    positives = [r for r in rows if r["answerable"]]
    negatives = [r for r in rows if not r["answerable"]]
    versions = sorted({r["prompt_version"] for r in rows if r.get("prompt_version")})
    revisions = {re.sub(r"^rag-(en|ar)-", "rag-", version) for version in versions}
    result = {
        "questions": len(rows), "errors": sum("error" in row for row in rows),
        "versions": versions, "mixed_prompt_revisions": len(revisions) > 1,
        "missing_prompt_version": sum(not row.get("prompt_version") for row in rows),
        "overall_success_proxy": average("success_proxy", rows),
        "format_valid_rate": average("format_valid", rows),
        "correct_abstention_rate": average("correct_abstention", negatives),
        "false_abstention_rate": average("false_abstention", positives),
        **{key: average(key, positives) for key in ("source_file_recall", "citation_file_precision",
            "evidence_span_recall", "citation_span_precision_proxy", "concept_match_proxy", "success_proxy")},
        "semantic_correctness": None, "semantic_faithfulness": None,
        "warning": "Lexical proxies require manual semantic review. API citations are not the complete retrieval set.",
        "token_samples": sum(type(row.get("generation_tokens")) is int for row in rows),
        "mean_generation_tokens": average("generation_tokens", rows),
    }
    for key in ("latency_ms", "retrieval_ms", "generation_ms", "retrieval_probe_ms"):
        samples = [row.get(key) for row in rows]
        result[key] = {"p50": percentile(samples, 0.5), "p95": percentile(samples, 0.95),
                       "samples": sum(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in samples)}
    result["retrieval_probe_samples"] = sum("retrieval_probe" in row for row in rows)
    result["retrieval_file_recall_at_k"] = mean([row["retrieval_probe"]["source_file_recall"]
        for row in positives if row.get("retrieval_probe", {}).get("source_file_recall") is not None]) if any(
        row.get("retrieval_probe", {}).get("source_file_recall") is not None for row in positives) else None
    result["retrieval_evidence_recall_at_k"] = mean([row["retrieval_probe"]["evidence_span_recall"]
        for row in positives if row.get("retrieval_probe", {}).get("evidence_span_recall") is not None]) if any(
        row.get("retrieval_probe", {}).get("evidence_span_recall") is not None for row in positives) else None
    for grouping in ("lang", "type"):
        result["by_" + grouping] = {value: {"questions": len(part), "success_proxy": average("success_proxy", part),
            "errors": sum("error" in row for row in part)} for value in sorted({row[grouping] for row in rows})
            for part in [[row for row in rows if row[grouping] == value]]}
    return result
