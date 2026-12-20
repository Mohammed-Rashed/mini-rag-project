"""Benchmark the real scoped SQL on a disposable DB only. Never connects to production."""
import argparse
import asyncio
import json
import math
import random
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from statistics import mean
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.expression import ClauseElement, Executable
from models.relational import Chunk, ChunkEmbedding, Document, DocumentVersion, EmbeddingConfig, KnowledgeBase, Organization
from postgres_fixture import PostgresFixture
from repositories.embedding_repository import EmbeddingRepository
from scoped_metrics import percentile
from stores.vectordb.schemes import VectorScope


class Explain(Executable, ClauseElement):
    inherit_cache = False
    def __init__(self, statement):
        self.statement = statement


@compiles(Explain)
def explain(element, compiler, **kwargs):
    return "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + compiler.process(element.statement,**kwargs)


@contextmanager
def disposable_database():
    # Reuse the audited integration fixture: fresh tmpfs container, loopback,
    # generated credentials, restricted app role and current Alembic schema.
    class Scratch(PostgresFixture, unittest.TestCase):
        pass
    try:
        Scratch.setUpClass()
        yield Scratch
    finally:
        Scratch.doClassCleanups()


def key(name):
    return uuid5(NAMESPACE_URL,"mini-rag/mr17/"+name)


async def seed(engine, count, seed_number):
    rng = random.Random(seed_number)
    vectors = []
    for _ in range(count):
        vector = [rng.gauss(0,1) for _ in range(1024)]
        norm = math.sqrt(sum(value*value for value in vector))
        vectors.append([value/norm for value in vector])
    sessions = async_sessionmaker(engine,expire_on_commit=False)
    async with sessions.begin() as session:
        for name in ("a","b"):
            session.add(Organization(id=key("org-"+name),name=name,slug="benchmark-"+name))
        for name,model in (("config","synthetic-1024"),("other-config","synthetic-other")):
            session.add(EmbeddingConfig(id=key(name),provider="OPENAI",model=model,dimension=1024,
                distance="cosine",preprocessing_version="v1",config_hash=name))
        await session.flush()
        for name,org in (("target","a"),("sibling","a"),("foreign","b")):
            session.add(KnowledgeBase(id=key("kb-"+name),org_id=key("org-"+org),public_id=name,name=name,
                                     active_embedding_config_id=key("config")))
        await session.flush()
        groups = [("target","target","a","READY"),("sibling","sibling","a","READY"),
                  ("foreign","foreign","b","READY"),("deleted","target","a","DELETING")]
        for group,kb,org,status in groups:
            doc = Document(id=key("doc-"+group),org_id=key("org-"+org),kb_id=key("kb-"+kb),
                           name=group+".txt",mime="text/plain",checksum="a"*64,status=status)
            session.add(doc)
            await session.flush()
            version = DocumentVersion(id=key("version-"+group),org_id=doc.org_id,kb_id=doc.kb_id,
                document_id=doc.id,version_no=1,storage_key=group+".txt",checksum="a"*64,state="READY")
            session.add(version)
            await session.flush()
            if status == "READY":
                doc.active_version_id = version.id
        session.add(DocumentVersion(id=key("version-inactive"),org_id=key("org-a"),kb_id=key("kb-target"),
            document_id=key("doc-target"),version_no=2,storage_key="inactive.txt",checksum="b"*64,state="INDEXING"))
        await session.flush()
        for group,kb,org in [(g,k,o) for g,k,o,_ in groups] + [("inactive","target","a")]:
            doc_group = "target" if group == "inactive" else group
            for offset in range(0,count,64):
                ids = [key(f"chunk-{group}-{i}") for i in range(offset,min(offset+64,count))]
                await session.execute(insert(Chunk),[dict(id=cid,org_id=key("org-"+org),kb_id=key("kb-"+kb),
                    document_id=key("doc-"+doc_group),version_id=key("version-"+group),chunk_order=i+1,
                    text=f"Synthetic {group} {i}",chunk_metadata={}) for i,cid in enumerate(ids,offset)])
                await session.execute(insert(ChunkEmbedding),[dict(org_id=key("org-"+org),kb_id=key("kb-"+kb),
                    chunk_id=cid,embedding_config_id=key("config"),embedding=vectors[i]) for i,cid in enumerate(ids,offset)])
                if group == "target":
                    await session.execute(insert(ChunkEmbedding),[dict(org_id=key("org-a"),kb_id=key("kb-target"),
                        chunk_id=cid,embedding_config_id=key("other-config"),embedding=vectors[i]) for i,cid in enumerate(ids,offset)])
    return vectors,{key(f"chunk-target-{i}") for i in range(count)}


def plan_nodes(node):
    yield node
    for child in node.get("Plans",[]):
        yield from plan_nodes(child)


async def benchmark(database, *, rows=256, queries=12, repeats=3, warmup=2, indexes=(), seed_number=17, top_k=5):
    admin = create_async_engine(database.dsn.replace("postgresql://","postgresql+asyncpg://"),hide_parameters=True)
    app = create_async_engine(database.app_url,hide_parameters=True)
    try:
        vectors, permitted = await seed(admin,rows,seed_number)
        async with admin.begin() as connection:
            await connection.execute(text("ANALYZE"))
            version = await connection.scalar(text("SELECT version()"))
            extension = await connection.scalar(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))
        repository = EmbeddingRepository(VectorScope(key("org-a"),key("kb-target"),key("config")),
                                        "OPENAI","synthetic-1024","v1")
        sessions = async_sessionmaker(app,expire_on_commit=False)
        selected = vectors[:queries]
        baseline = []
        variants = []
        for name in ("exact",*indexes):
            index_name = "bench_"+name
            async with admin.begin() as connection:
                for old in ("bench_hnsw","bench_ivfflat"):
                    await connection.execute(text("DROP INDEX IF EXISTS " + old))
                start = time.perf_counter()
                if name == "hnsw":
                    await connection.execute(text("CREATE INDEX bench_hnsw ON chunk_embeddings USING hnsw (embedding vector_cosine_ops)"))
                elif name == "ivfflat":
                    lists = max(1,int(math.sqrt(rows*6)))
                    await connection.execute(text(f"CREATE INDEX bench_ivfflat ON chunk_embeddings USING ivfflat (embedding vector_cosine_ops) WITH (lists={lists})"))
                build_ms = (time.perf_counter()-start)*1000 if name != "exact" else 0
                await connection.execute(text("ANALYZE chunk_embeddings"))
                size = await connection.scalar(text("SELECT pg_database_size(current_database())"))
                index_bytes = await connection.scalar(text("SELECT pg_relation_size(to_regclass(:name))"),{"name":index_name}) if name != "exact" else 0
            durations, recall, counts, self_matches, isolation = [],[],[],[],True
            for iteration in range(warmup+repeats):
                for i,vector in enumerate(selected):
                    async with sessions.begin() as session:
                        start = time.perf_counter()
                        hits = await repository.nearest(session,vector,top_k)
                        elapsed = (time.perf_counter()-start)*1000
                    ids = [row[0].id for row in hits]
                    isolation = isolation and len(ids)==len(set(ids)) and set(ids)<=permitted
                    if name == "exact" and iteration == 0:
                        if len(ids) != top_k or key(f"chunk-target-{i}") not in ids:
                            raise AssertionError("Exact baseline lost a known nearest neighbor")
                        baseline.append(set(ids))
                    if iteration >= warmup:
                        durations.append(elapsed)
                        counts.append(len(ids))
                        self_matches.append(key(f"chunk-target-{i}") in ids)
                        recall.append(len(set(ids)&baseline[i])/len(baseline[i]))
            async with sessions.begin() as session:
                explain_value = await session.scalar(Explain(repository.nearest_statement(selected[0],top_k)))
                plan = explain_value[0] if isinstance(explain_value,list) else json.loads(explain_value)[0]
            memory = await asyncio.to_thread(subprocess.check_output,
                ["docker","stats","--no-stream","--format","{{.MemUsage}}",database.container],text=True)
            nodes = list(plan_nodes(plan["Plan"]))
            variants.append({"name":name,"samples":len(durations),"recall_vs_exact_at_k":mean(recall),
                "scope_isolation_passed":isolation,"returned_count_min":min(counts),
                "known_self_match_rate":mean(self_matches),
                "latency_ms":{"p50":percentile(durations,.5),"p95":percentile(durations,.95)},
                "index_build_ms":build_ms,"index_bytes":index_bytes,"database_bytes":size,
                "container_memory_snapshot":memory.strip(),"peak_process_memory_bytes":None,
                "candidate_index_used":any(node.get("Index Name")==index_name for node in nodes),
                "plan":plan,"planner":"default; no ANN index" if name == "exact" else "default"})
        return {"schema":"mr17-pgvector-v1","postgres":version,"pgvector":extension,
            "fixture":{"kind":"dense Gaussian synthetic vectors, not semantic model quality","seed":seed_number,
                       "target_chunks":rows,"embedding_rows":rows*6,"dimension":1024,"top_k":top_k,
                       "queries":queries,"repeats":repeats,"warmup_rounds":warmup,
                       "distractors":["other tenant","sibling KB","inactive version","deleting document","wrong generation"]},
            "variants":variants,"decision":"keep_exact",
            "decision_reason":"Synthetic single-host evidence does not justify a production ANN migration; retain exact baseline.",
            "memory_note":"Docker container usage sampled after EXPLAIN; process/index-build peak memory is not measured.",
            "production_changes":False}
    finally:
        await app.dispose()
        await admin.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows",type=int,default=256)
    parser.add_argument("--queries",type=int,default=12)
    parser.add_argument("--repeats",type=int,default=3)
    parser.add_argument("--warmup",type=int,default=2)
    parser.add_argument("--top-k",type=int,default=5)
    parser.add_argument("--seed",type=int,default=17)
    parser.add_argument("--indexes",nargs="*",choices=["hnsw","ivfflat"],default=[])
    parser.add_argument("--output",type=Path,default=ROOT/"eval/results/pgvector.json")
    args = parser.parse_args(argv)
    if not 16 <= args.rows <= 10000 or not 1 <= args.queries <= min(args.rows,100):
        parser.error("rows must be 16..10000; queries must be 1..min(rows,100)")
    if not 1 <= args.top_k <= min(args.rows,100) or not 1 <= args.repeats <= 50 or not 0 <= args.warmup <= 10:
        parser.error("Invalid bounded benchmark settings")
    with disposable_database() as database:
        report = asyncio.run(benchmark(database,rows=args.rows,queries=args.queries,repeats=args.repeats,
            warmup=args.warmup,indexes=tuple(dict.fromkeys(args.indexes)),seed_number=args.seed,top_k=args.top_k))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    print("Benchmark saved:",args.output)
    return 0 if all(v["scope_isolation_passed"] for v in report["variants"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
