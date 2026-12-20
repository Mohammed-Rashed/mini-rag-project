"""MR-19 disposable PostgreSQL+Redis API benchmark with deterministic providers."""
import argparse
import json
import secrets
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pydantic import SecretStr
from services.cache_service import CacheService
from stores.cache import NoOpCacheProvider
from stores.cache.RedisCacheProvider import RedisCacheProvider
from stores.vectordb.providers.PgVectorProvider import PgVectorProvider
from scoped_metrics import percentile
import test_rag_service as rag_fixture
import test_embedding_cache_redis as redis_fixture


def benchmark(*, rows=16, queries=4, repeats=5, warmup=1):
    # Reuse existing isolated fixtures and their cleanup; no external DB/Redis URL.
    class Scratch(rag_fixture.RAGApiTests):
        pass
    case = Scratch(methodName="test_question_limits_and_read_only_gate")
    redis_case = redis_fixture.RedisEmbeddingCacheTests(methodName="test_real_redis_sync_async_hit_ttl_and_delete")
    try:
        Scratch.setUpClass()
        case.setUp()
        redis_case.setUp()
        for i in range(rows):
            case.seed(f"Benchmark Friday policy {i}.", name=f"policy-{i}.txt")
        case.enable_embedding_cache()
        case.settings.CACHE_RETRIEVAL_TTL_SECONDS = 300
        questions = [f"When does benchmark library {i} open?" for i in range(queries)]
        expected, variants = {}, []
        original = PgVectorProvider.search_by_vector
        for name in ("noop", "embedding_only", "retrieval_cache"):
            provider = NoOpCacheProvider() if name == "noop" else RedisCacheProvider(redis_case.options)
            cache = CacheService(provider)
            case.client.app.state.embedding_cache = cache
            case.settings.CACHE_HMAC_KEY = SecretStr(secrets.token_hex(32))
            case.settings.CACHE_RETRIEVAL_ENABLED = name == "retrieval_cache"
            calls = []
            async def search(store, *args, **kwargs):
                calls.append(1)
                return await original(store, *args, **kwargs)
            client = provider.sync_client if provider.enabled else None
            before_keys = set(client.scan_iter(match="mr:v1:*")) if client else set()
            durations, retrieval_durations, identical = [], [], True
            try:
                with patch.object(PgVectorProvider, "search_by_vector", search):
                    for iteration in range(warmup + repeats):
                        if iteration == warmup:
                            start_searches = len(calls)
                            start_embeddings = len(case.embeddings.calls)
                            start_generations = case.chat.ainvoke.await_count
                        for question in questions:
                            start = time.perf_counter()
                            response = case.post(question, top_k=min(5, rows))
                            elapsed = (time.perf_counter() - start) * 1000
                            if response.status_code != 200:
                                raise AssertionError("Benchmark API request failed")
                            payload = response.json()
                            expected.setdefault(question, payload)
                            identical = identical and payload == expected[question]
                            if iteration >= warmup:
                                durations.append(elapsed)
                                timing = response.headers["server-timing"].split(",")[0].split("dur=")[1]
                                retrieval_durations.append(float(timing))
                keys = set(client.scan_iter(match="mr:v1:*")) - before_keys if client else set()
                variants.append({"name": name, "samples": len(durations), "output_consistent": identical,
                    "api_latency_ms": {"p50": percentile(durations, .5), "p95": percentile(durations, .95)},
                    "retrieval_latency_ms": {"p50": percentile(retrieval_durations, .5), "p95": percentile(retrieval_durations, .95)},
                    "measured_search_calls": len(calls) - start_searches,
                    "measured_query_embedding_calls": len(case.embeddings.calls) - start_embeddings,
                    "measured_generation_calls": case.chat.ainvoke.await_count - start_generations,
                    "warmup_search_calls": start_searches, "metrics_including_warmup": cache.metrics(),
                    "redis_new_keys": len(keys), "redis_key_memory_bytes": sum(client.memory_usage(key) or 0 for key in keys),
                    "errors": 0})
            finally:
                case.client.portal.call(cache.close)
        return {"schema": "mr19-retrieval-cache-benchmark-v1", "fixture": {
            "kind": "disposable PostgreSQL/pgvector and authenticated Redis; real API/scoped SQL; deterministic providers",
            "documents": rows, "chunks": rows, "queries": queries, "repeats": repeats,
            "warmup_rounds": warmup, "top_k": min(5, rows), "dimension": 1024}, "variants": variants,
            "live_provider_calls": 0, "production_changes": False,
            "limitations": "Small synthetic corpus; fixed variant order; local test client; mocked providers; warm-hit workload. No production latency or model-quality claim."}
    finally:
        redis_case.doCleanups()
        case.doCleanups()
        Scratch.doClassCleanups()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=16)
    parser.add_argument("--queries", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--output", type=Path, default=ROOT / "eval/results/mr19-retrieval-cache.json")
    args = parser.parse_args(argv)
    if not 1 <= args.rows <= 128 or not 1 <= args.queries <= 32 or not 1 <= args.repeats <= 50 or not 1 <= args.warmup <= 3:
        parser.error("Use rows 1..128, queries 1..32, repeats 1..50, warmup 1..3")
    report = benchmark(rows=args.rows, queries=args.queries, repeats=args.repeats, warmup=args.warmup)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Benchmark saved:", args.output)
    return 0 if all(v["output_consistent"] for v in report["variants"]) and report["variants"][-1]["measured_search_calls"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
