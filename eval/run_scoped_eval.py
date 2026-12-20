"""Evaluate MR-16 against synthetic fixtures. Live provider calls require opt-in."""
import argparse
import asyncio
import json
import math
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))
from scoped_metrics import evidence_metrics, load_dataset, score_answer, summarize


class EvaluationError(Exception):
    """Controlled messages only; never serialize HTTP headers or provider errors."""


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(path.name + ".tmp")
    staged.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    staged.replace(path)


def fetch(client, method, path, **kwargs):
    try:
        response = client.request(method,path,**kwargs)
    except httpx.HTTPError:
        raise EvaluationError("API transport failed") from None
    if not response.is_success:
        raise EvaluationError(f"API returned HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError:
        raise EvaluationError("API returned invalid JSON") from None


def wait_document(client, state, document, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fetch(client,"GET",f"/api/v1/organizations/{state['org_id']}/documents/{document['document_id']}")
        if value["job_status"] == "FAILED":
            raise EvaluationError("Ingestion failed; inspect the document status before resuming")
        if (value["status"] == "READY" and value["version_status"] == "READY" and value["job_status"] == "COMPLETED"
                and value["active_version_id"] == document["version_id"]):
            return
        time.sleep(0.5)
    raise EvaluationError("Ingestion deadline exceeded; state is preserved for resume")


def seed(client, dataset, org_id, state_path, *, resume=False, timeout=180):
    path = Path(state_path)
    if path.exists():
        if not resume:
            raise EvaluationError("State already exists; use --resume-seed or evaluate it without --seed")
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["fingerprint"] != dataset["fingerprint"] or state["org_id"] != str(UUID(org_id)):
            raise EvaluationError("Resume state does not match the dataset and organization")
    else:
        if resume:
            raise EvaluationError("No seed state to resume")
        kb = fetch(client,"POST",f"/api/v1/organizations/{UUID(org_id)}/knowledge-bases",
                   json={"public_id":"Eval"+uuid4().hex,"name":"Synthetic evaluation " + dataset["manifest"]["id"]})
        state = {"schema":"mr17-state-v1","org_id":str(UUID(org_id)),"kb_id":str(UUID(kb["id"])),
                 "dataset":dataset["manifest"]["id"],"fingerprint":dataset["fingerprint"],"documents":[],"complete":False}
        save(path,state)
    for name, file in dataset["files"].items():
        stored = next((d for d in state["documents"] if d["name"] == name),None)
        if stored is None:
            value = fetch(client,"POST",f"/api/v1/organizations/{state['org_id']}/knowledge-bases/{state['kb_id']}/documents",
                          files={"file":(name,file["path"].read_bytes(),"text/plain")})
            if value["checksum"] != file["checksum"]:
                raise EvaluationError("Uploaded checksum differs from the fixture")
            stored = {key:value[key] for key in ("document_id","version_id","name","checksum")}
            state["documents"].append(stored)
            save(path,state)
        wait_document(client,state,stored,timeout)
    state["complete"] = True
    save(path,state)
    return state


def validate_state(client, dataset, state):
    if state.get("schema") != "mr17-state-v1" or not state.get("complete") or state["fingerprint"] != dataset["fingerprint"]:
        raise EvaluationError("A completed matching seed state is required")
    documents = []
    page = 1
    while True:
        value = fetch(client,"GET",f"/api/v1/organizations/{UUID(state['org_id'])}/knowledge-bases/{UUID(state['kb_id'])}/documents",
                      params={"page":page,"page_size":100})
        documents.extend(value["items"])
        if page >= value["total_pages"]:
            break
        page += 1
    expected = {d["document_id"]:d for d in state["documents"]}
    if len(documents) != len(expected) or len(expected) != len(dataset["files"]):
        raise EvaluationError("Evaluation KB contains a changed corpus")
    for document in documents:
        old = expected.get(document["document_id"])
        if (old is None or document["name"] not in dataset["files"] or document["checksum"] != old["checksum"]
                or document["checksum"] != dataset["files"][document["name"]]["checksum"]
                or document["name"] != old["name"] or document["version_id"] != old["version_id"]
                or document["active_version_id"] != old["version_id"] or document["status"] != "READY"
                or document["version_status"] != "READY"):
            raise EvaluationError("Evaluation corpus/version changed")


def evaluate(client, case, state, top_k, threshold):
    row = {key:case[key] for key in ("id","lang","type","question","answerable","expected_answer","expected_files","tags")}
    body = {"question":case["question"],"top_k":top_k}
    if threshold is not None:
        body["score_threshold"] = threshold
    start = time.perf_counter()
    try:
        response = client.post(f"/api/v1/organizations/{state['org_id']}/knowledge-bases/{state['kb_id']}/answer",json=body)
        row.update(status=response.status_code,latency_ms=(time.perf_counter()-start)*1000,
                   prompt_version=response.headers.get("X-Prompt-Version"),
                   parse_failed=response.headers.get("X-Answer-Error") == "parse")
        for name, duration in re.findall(r"(retrieval|generation);dur=([0-9.]+)",response.headers.get("Server-Timing","")):
            value = float(duration)
            if math.isfinite(value):
                row[name+"_ms"] = value
        tokens = response.headers.get("X-Total-Tokens","")
        if tokens.isdecimal():
            row["generation_tokens"] = int(tokens)
        if not response.is_success:
            row["error"] = "http_error"
        else:
            value = response.json()
            row.update({key:value[key] for key in ("answer","signal","sources")})
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        row["error"] = "transport_or_response_error"
    row.update(score_answer(case,row))
    if not row["format_valid"]:
        row.setdefault("error","invalid_answer_contract")
    return row


@asynccontextmanager
async def no_probe():
    yield None


async def run(args, dataset, client, state):
    validate_state(client,dataset,state)
    grouped = {lang:[case for case in dataset["cases"] if case["lang"] == lang] for lang in dataset["manifest"]["languages"]}
    cases = [grouped[lang][i] for i in range(max(map(len,grouped.values()))) for lang in grouped if i < len(grouped[lang])]
    cases = cases[:args.limit] if args.limit else cases
    directory = Path(args.output) / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:6])
    directory.mkdir(parents=True)
    report = {"schema":"mr17-evaluation-v1","dataset":dataset["manifest"]["id"],"fingerprint":dataset["fingerprint"],
              "configuration_label":args.config_label,"configuration_verification":"operator-declared; API exposes no model identity",
              "dataset_questions":len(dataset["cases"]),"requested_questions":len(cases),"top_k":args.top_k,
              "score_threshold":args.score_threshold,"scope":{"org_id":state["org_id"],"kb_id":state["kb_id"]},
              "complete":False,"manual_semantic_review":"required","retrieval_probe":None}
    context = no_probe()
    if args.measure_retrieval:
        from helpers.config import get_settings
        from retrieval_probe import open_probe
        context = open_probe(os.environ["RAG_EVAL_DATABASE_URL"],os.environ["RAG_EVAL_ACCESS_TOKEN"],state,get_settings(),args.top_k)
    rows = []
    try:
        async with context as probe:
            if probe:
                report["retrieval_probe"] = probe.provenance
            for case in cases:
                measurement = await probe.retrieve(case["question"],args.score_threshold) if probe else None
                row = evaluate(client,case,state,args.top_k,args.score_threshold)
                if measurement:
                    row["retrieval_probe_ms"] = measurement["latency_ms"]
                    row["retrieval_probe"] = evidence_metrics(case,measurement["raw"])
                    row["retrieval_after_threshold"] = evidence_metrics(case,measurement["filtered"])
                sources = row.get("sources",[])
                if not isinstance(sources,list) or any(not isinstance(source,dict) or source.get("file_name") not in dataset["files"] for source in sources):
                    # Do not export unexpected/private excerpts from a changed KB.
                    row.pop("answer",None)
                    row.pop("sources",None)
                    row["error"] = "unexpected_corpus_source"
                    row.update(score_answer(case,row))
                rows.append(row)
                (directory/"results.jsonl").write_text("".join(json.dumps(item,ensure_ascii=False)+"\n" for item in rows),encoding="utf-8")
                if row.get("status") in (401,403,404,409) or row.get("error") == "unexpected_corpus_source":
                    raise EvaluationError("Access or corpus changed; stopped before further provider calls")
        validate_state(client,dataset,state)
        report["complete"] = True
    finally:
        report["summary"] = summarize(rows)
        report["coverage"] = len(rows)/len(dataset["cases"])
        save(directory/"summary.json",report)
        save(directory/"manual-review.json",{"fingerprint":dataset["fingerprint"],"rubric":dataset["manifest"]["review_rubric"],
             "reviews":[{"id":row["id"],"correctness":None,"faithfulness":None,"notes":""} for row in rows]})
    print("Evaluation report:",directory)
    summary = report["summary"]
    failed = summary["errors"] or summary["mixed_prompt_revisions"] or summary["missing_prompt_version"]
    if args.min_success_proxy is not None and (summary["overall_success_proxy"] or 0) < args.min_success_proxy:
        failed = True
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url",default="http://127.0.0.1:5000")
    parser.add_argument("--dataset",type=Path,default=ROOT/"datasets/support")
    parser.add_argument("--state",type=Path,default=ROOT/"results/support-state.json")
    parser.add_argument("--output",type=Path,default=ROOT/"results/scoped")
    parser.add_argument("--org-id",type=UUID)
    parser.add_argument("--seed",action="store_true")
    parser.add_argument("--resume-seed",action="store_true")
    parser.add_argument("--allow-provider-calls",action="store_true")
    parser.add_argument("--dry-run",action="store_true")
    parser.add_argument("--measure-retrieval",action="store_true")
    parser.add_argument("--config-label")
    parser.add_argument("--limit",type=int)
    parser.add_argument("--top-k",type=int,default=3)
    parser.add_argument("--score-threshold",type=float)
    parser.add_argument("--ingestion-timeout",type=float,default=180)
    parser.add_argument("--min-success-proxy",type=float)
    args = parser.parse_args(argv)
    if not 1 <= args.top_k <= 100 or (args.limit is not None and not 1 <= args.limit <= 500):
        parser.error("top-k must be 1..100 and limit must be 1..500")
    if args.score_threshold is not None and (not math.isfinite(args.score_threshold) or not -1 <= args.score_threshold <= 1):
        parser.error("score-threshold must be finite and within [-1,1]")
    if not math.isfinite(args.ingestion_timeout) or not 1 <= args.ingestion_timeout <= 3600:
        parser.error("ingestion-timeout must be 1..3600 seconds")
    if args.min_success_proxy is not None and (not math.isfinite(args.min_success_proxy) or not 0 <= args.min_success_proxy <= 1):
        parser.error("min-success-proxy must be within [0,1]")
    dataset = load_dataset(args.dataset)
    if args.dry_run:
        print(json.dumps({"dataset":dataset["manifest"]["id"],"fingerprint":dataset["fingerprint"],
                          "questions":len(dataset["cases"]),"files":list(dataset["files"]),"network_calls":0},indent=2))
        return 0
    url = urlsplit(args.base_url)
    if (url.scheme not in ("http","https") or not url.hostname or url.username or url.password or url.query or url.fragment
            or (url.scheme == "http" and url.hostname not in ("127.0.0.1","localhost","::1"))):
        parser.error("Use an HTTPS API URL, or HTTP loopback, without URL credentials/query/fragment")
    if not args.allow_provider_calls or not os.getenv("RAG_EVAL_ACCESS_TOKEN") or not args.config_label:
        parser.error("Set RAG_EVAL_ACCESS_TOKEN and a public --config-label; explicitly opt in with --allow-provider-calls")
    if args.measure_retrieval and not os.getenv("RAG_EVAL_DATABASE_URL"):
        parser.error("--measure-retrieval requires an explicit RAG_EVAL_DATABASE_URL for the same server database")
    if (args.seed or args.resume_seed) and args.org_id is None:
        parser.error("Seeding/resume requires --org-id")
    with httpx.Client(base_url=args.base_url,headers={"Authorization":"Bearer "+os.environ["RAG_EVAL_ACCESS_TOKEN"]},timeout=100) as client:
        state = seed(client,dataset,args.org_id,args.state,resume=args.resume_seed,timeout=args.ingestion_timeout) if (
            args.seed or args.resume_seed) else json.loads(args.state.read_text(encoding="utf-8"))
        return asyncio.run(run(args,dataset,client,state))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvaluationError,ValueError,KeyError,OSError):
        print("Evaluation stopped. Check credentials, completed seed state, corpus versions and declared configuration.",file=sys.stderr)
        raise SystemExit(1)
