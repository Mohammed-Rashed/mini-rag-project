# MR-01 · Existing API baseline

Measured on feature/rag-performance-optimization at `4f4345ff85e1cfba267adf55e3da3dbd1c255dbb`
with local evaluation changes present. No application or storage changes.

## Reproduce

Follow the root README with Python 3.11, local Compose MongoDB and a configured
`src/.env`. Run from the repository root in Bash with the environment activated.

```bash
cd src
MR01_INTEGRATION=1 python -m unittest discover -s ../eval
```

Without the flag the two integration tests skip. They require a loopback MongoDB
connection with permission to create and drop isolated random `mr01_<uuid>`
databases. They run FastAPI startup and shutdown, use temporary uploads and
embedded Qdrant, and stub both model clients. Run serially because the tests
temporarily change the working directory and environment. No API credits required.

## Observed runtime

WSL Ubuntu, Python 3.11.18. All 13 direct versions matched
[`src/requirements.txt`](../src/requirements.txt).

| Component | Installed packages |
| --- | --- |
| HTTP and settings | fastapi 0.124.4, uvicorn 0.29.0, python-multipart 0.0.9, pydantic-settings 2.8.1 |
| Files | aiofiles 24.1.0, langchain 0.1.20, PyMuPDF 1.24.3 |
| Storage | motor 3.6.1, pymongo 4.9.2, qdrant-client 1.12.1 |
| Providers | openai 1.82.0, cohere 5.13.2, tokenizers 0.19.1 |

Effective settings with credentials and connection strings omitted. MongoDB was
already running locally on port 27007. The OpenAI-compatible endpoint was local
Ollama on port 11434. No remote vector URL was set.

```text
App_name=mini-rag-project
App_version=0.1.0
File_ALLOWED_TYPES=["text/plain","application/pdf"]
File_MAX_SIZE=10
File_DEFAULT_CHUNK_SIZE=512000
MONGO_DB_NAME=mini_rag_db
GENERATION_BACKEND=COHERE
GENERATION_MODEL_ID=command-a-03-2025
GENERATION_DEFAULT_MAX_TOKENS=1000
GENERATION_DEFAULT_TEMPERATURE=0.1
GENERATION_STRUCTURED_OUTPUT=True
OPENAI_GENERATION_REASONING_EFFORT=none
EMBEDDING_BACKEND=OPENAI
EMBEDDING_MODEL_ID=qwen3-embedding:0.6b
EMBEDDING_MODEL_SIZE=None
INPUT_DEFAULT_MAX_CHARACTERS=1000
RAG_TOP_K=3
RAG_SCORE_THRESHOLD=None
RAG_EXCERPT_MAX_CHARS=4000
PRIMARY_LANG=en
DEFAULT_LANG=en
VECTOR_DB_BACKEND=QDRANT
VECTOR_DB_PATH=qdrant_db
VECTOR_DB_DISTANCE_METHOD=cosine
```

A live synthetic Ollama request returned 1,024 values. With no explicit size,
indexing uses the first vector's length. The four embedded collections all use
1,024 dimensions and hold 46, 108, 230 and 304 points. MongoDB contained
4 projects, 10 assets and 688 chunks. The 688 points match the aggregate chunk
count. This does not establish per-record correspondence or historical model identity.

## HTTP snapshot

All paths use `/api/v1`. Success is HTTP 200. Exact synthetic response assertions
live in [test_baseline.py](../eval/test_baseline.py).

| Method and path | Request | Response |
| --- | --- | --- |
| GET /welcome | None | app_name, app_version, message |
| POST /data/upload/{project_id} | multipart file | file_upload_success, message, generated file_id, asset_id, internal project_id |
| POST /data/process/{project_id} | optional file_id, chunk_size=100, chunk_overlap=20, do_reset=0 | processing_success, inserted_chunks, processed_files, failed_files |
| POST /nlp/index/push/{project_id} | do_reset=0 | insert_into_vectordb_success, inserted_items_count, total_chunks |
| GET /nlp/index/info/{project_id} | None | vectordb_collection_retrieved, collection_info with name, vector_size, points_count, distance |
| POST /nlp/index/search/{project_id} | text, limit=5 | vectordb_search_success, results with id, score, text, metadata |
| POST /nlp/answer/{project_id} | question, optional top_k and score_threshold | answer_generated, answer, sources with chunk_id, text, original file_name, page |

Use the external alphanumeric project ID in URLs. TXT pages are null and PDF
citations display one-based pages. Answer headers include Server-Timing,
X-Prompt-Version and X-Retrieval on success. A model refusal returns 200 with
answer_not_found, localized text and empty sources. A missing index or invalid
citation returns 502 with vectordb_search_error or answer_generation_error.
Blank questions return 422. Unsupported MIME, missing file IDs and indexing
without chunks return 400.

## Verification and boundaries

- Uvicorn on loopback port 15001 with a temporary index returned 200 for welcome.
- Initially 22 of 24 tests passed. Two schema tests lacked RAG_EXCERPT_MAX_CHARS
  in their settings fixture. Both passed after supplying the current default.
- The synthetic TXT pipeline verifies one chunk, one point, search, source identity,
  answer headers, fallback and rejected citations. Live Cohere quality was not tested.
- Project lookup still upserts, reset can affect an entire project, and there is
  no tenant authorization. Leave those behaviors for the scheduled follow-up tasks.
- Before migration, pause writes, back up MongoDB, Qdrant and uploaded files together,
  checksum the copies and verify an isolated restore against per-project counts
  and citations. Keep the original stores available for rollback. No backup,
  migration, reset or re-embedding of existing documents was performed here.
