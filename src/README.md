# mini-RAG

A **Retrieval-Augmented Generation (RAG)** API that answers questions using your own documents.

You upload documents to a project. The service splits and embeds the chunks. When you ask a question, it retrieves the most relevant chunks and sends them to an LLM to generate an answer with sources.

> 🚧 **Status: work in progress.** The API supports upload, chunking, Qdrant indexing, semantic search, and question answering with sources. See the [Roadmap](#roadmap).

---

## Project goals

- **Answer questions from your own data:** responses come from the documents you upload, not only from the LLM's training data, which cuts down on hallucinations.
- **Keep projects separate:** every document and chunk belongs to a project, so different knowledge bases don't mix.
- **Support common formats:** start with PDF and plain text, then add more.
- **Stay provider-agnostic:** plug in different LLM and embedding providers (OpenAI, Cohere, OpenAI-compatible local models) and different vector stores through configuration.
- **Be production-ready:** clean MVC layout, async I/O, settings from environment variables, Docker-based infrastructure, and a path to deployment.
- **Serve as a learning project:** each piece of the RAG pipeline is built by hand to show how it works.

## How it works

```
             ┌──────────────┐
  Upload ──▶ │  Documents   │ ──▶ Chunking ──▶ Embeddings ──▶ ┌───────────────┐
             └──────────────┘                                  │  Vector Store │
                                                               └───────┬───────┘
                                                                       │ top-k relevant chunks
  Question ─────────────────────────────▶ Retrieval ◀──────────────────┘
                                             │
                                             ▼
                                     Prompt + Context ──▶ LLM ──▶ Answer
```

1. **Ingest:** upload a document (PDF / TXT) to a project. ✅
2. **Process:** split it into overlapping chunks and store them in MongoDB. ✅
3. **Embed & store:** generate embeddings and save them in a vector database (Qdrant by default, swappable). ✅
4. **Retrieve:** find the chunks most similar to the user's question. ✅
5. **Generate:** send the question and retrieved excerpts to an LLM and return the answer with sources. ✅

## Tech stack

| Layer | Technology |
|---|---|
| Language | Python 3.8+ |
| API | FastAPI, Uvicorn |
| Configuration | pydantic-settings (`.env`) |
| Document loading & chunking | LangChain (`PyMuPDFLoader`, `TextLoader`, `RecursiveCharacterTextSplitter`), PyMuPDF |
| Database | MongoDB 8 (Docker), Motor (async driver) |
| Optional development database | PostgreSQL 17, pgvector 1.0.0, SQLAlchemy asyncio and asyncpg |
| File storage | Local disk (`assets/files/projects/<project_id>/`), aiofiles |
| LLM & embeddings | LangChain Core `BaseChatModel` and `Embeddings` adapters over the OpenAI and Cohere v2 SDKs |
| Vector database | Qdrant for the current HTTP routes. Scoped pgvector adapter for server-side retrieval. |

## Project structure

```
mini-rag-project/
├── docker/
│   ├── docker-compose.yml     # MongoDB and optional postgres profile
│   ├── postgres/init.sql      # First-boot extension and restricted application role
│   └── .env.example           # Local database settings template
└── src/
    ├── main.py                # FastAPI app; MongoDB connection and LLM clients on startup
    ├── requirements.txt
    ├── .env.example           # App settings template
    ├── alembic.ini            # Migration configuration, no credentials
    ├── migrations/            # Async Alembic environment and versioned schema
    ├── scripts/               # Legacy metadata and file migration commands
    ├── db/base.py             # SQLAlchemy metadata, UUIDs and timestamps
    ├── db/session.py          # PostgreSQL pool and async session dependency
    ├── helpers/
    │   └── config.py          # Settings loaded from .env
    ├── routes/
    │   ├── base.py            # GET  /api/v1/welcome
    │   ├── health.py          # GET  /health/live and /health/ready
    │   ├── data.py            # POST /api/v1/data/upload, /process
    │   ├── nlp.py             # /api/v1/nlp/index/push, /info, /search
    │   └── schemes/           # Request bodies (ProcessRequest, PushRequest, SearchRequest)
    ├── controller/
    │   ├── BaseController.py
    │   ├── DataController.py      # File type/size validation
    │   ├── ProjectController.py   # Saving files to project folders
    │   ├── ProcessController.py   # Loading files and splitting into chunks
    │   └── NLPController.py       # Embedding chunks, indexing and searching the vector DB
    ├── models/
    │   ├── relational.py      # PostgreSQL entities for the migration
    │   ├── ProjectModel.py    # projects collection
    │   ├── ChunkModel.py      # chunks collection
    │   ├── AssetModel.py      # assets collection (uploaded files per project)
    │   ├── db_schemes/        # Pydantic schemas: Project, DataChunk, Asset
    │   └── enums/             # Response signals, collection names, file types
    ├── stores/llm/
    │   ├── LLMInterface.py        # SDK contract for chat and batched embeddings
    │   ├── langchain_adapters.py  # LangChain chat and embedding interfaces
    │   ├── LLMEnums.py            # Backends, chat roles, document types
    │   ├── LLMProviderFactory.py  # Binds each LangChain model at startup
    │   └── providers/
    │       ├── OpenAiProvider.py  # OpenAI / OpenAI-compatible servers
    │       └── CoHereProvider.py  # Cohere v2
    ├── stores/vectordb/
    │   ├── VectorDBInterface.py        # Abstract vector store (no vendor types)
    │   ├── schemes.py                  # VectorRecord, RetrievedDocument, CollectionInfo
    │   ├── VectorDBEnums.py            # Backends, distance methods
    │   ├── VectorDBProviderFactory.py  # Builds a provider from settings
    │   └── providers/
    │       ├── QdrantDBProvider.py     # Qdrant collections for the current HTTP API
    │       └── PgVectorProvider.py     # Async, per-KB exact cosine search
    ├── repositories/embedding_repository.py   # Scoped SQL and immutable embedding inserts
    ├── services/scoped_retriever.py           # Async LangChain retriever
    ├── assets/files/          # Uploaded files (git-ignored)
    └── assets/database/       # Local vector DB data (git-ignored)
```

## Getting started

### Prerequisites

- Python 3.10 or newer
- Docker and Docker Compose (for MongoDB)
- Git

### 1. Clone the repo

```bash
git clone https://github.com/Mohammed-Rashed/mini-rag-project.git
cd mini-rag-project
```

### 2. Start MongoDB with Docker

```bash
cd docker
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
```

Edit `docker/.env` and set a username and password:

```env
MONGO_INITDB_ROOT_USERNAME=admin
MONGO_INITDB_ROOT_PASSWORD=change-me
```

Then start the container:

```bash
docker compose up -d
```

MongoDB is now reachable on **localhost:27007** (mapped to port 27017 inside the container). Check it with `docker ps`; the container is named `rag-mongodb`.

### 3. Create a virtual environment

```bash
cd ../src
python -m venv venv
source venv/bin/activate      # Windows PowerShell: venv\Scripts\Activate.ps1
```

### 4. Install dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure the app

```bash
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
```

Edit `src/.env`:

```env
APP_NAME="mini-rag-project"
APP_VERSION="0.1.0"
OPENAI_API_KEY="sk-..."                         # required by settings, even when only Cohere is used

File_ALLOWED_TYPES=["text/plain", "application/pdf"]
File_MAX_SIZE=10                                # max upload size in MB
File_DEFAULT_CHUNK_SIZE=512000                  # bytes read per write when saving uploads

MONGO_URL="mongodb://admin:change-me@localhost:27007"   # use the credentials from docker/.env
MONGO_DB_NAME="mini-rag"

# LLM (all optional; defaults shown)
GENERATION_BACKEND="OPENAI"                     # OPENAI, COHERE or GROK
EMBEDDING_BACKEND="OPENAI"                      # OPENAI or COHERE
# OPENAI_API_URL="http://localhost:11434/v1"    # only for OpenAI-compatible servers (Ollama, LM Studio)
COHERE_API_KEY="..."                            # required when a backend is COHERE
# XAI_API_KEY="..."                             # required when generation uses GROK
GENERATION_MODEL_ID="gpt-4o-mini"               # Cohere: "command-r-plus-08-2024"
EMBEDDING_MODEL_ID="text-embedding-3-small"     # Cohere: "embed-multilingual-v3.0"
EMBEDDING_MODEL_SIZE=1536                       # leave unset for Cohere v3 embed models
LLM_TIMEOUT_SECONDS=60
INPUT_DEFAULT_MAX_CHARACTERS=1000
RAG_TOP_K=3
# RAG_SCORE_THRESHOLD=0.3
RAG_EXCERPT_MAX_CHARS=4000
GENERATION_DEFAULT_MAX_TOKENS=1000
GENERATION_DEFAULT_TEMPERATURE=0.1
GENERATION_STRUCTURED_OUTPUT=true

# Vector DB (all optional; defaults shown)
VECTOR_DB_BACKEND="QDRANT"
VECTOR_DB_PATH="qdrant_db"                      # local folder under assets/database/
# VECTOR_DB_URL="http://localhost:6333"         # use a Qdrant server instead of the local folder
# VECTOR_DB_API_KEY=""
VECTOR_DB_DISTANCE_METHOD="cosine"              # cosine, dot or euclidean
```

| Variable | Description |
|---|---|
| `APP_NAME`, `APP_VERSION` | Returned by the welcome endpoint |
| `OPENAI_API_KEY` | OpenAI API key (required by settings) |
| `File_ALLOWED_TYPES` | Allowed upload MIME types |
| `File_MAX_SIZE` | Max upload size in MB |
| `File_DEFAULT_CHUNK_SIZE` | Buffer size in bytes used when writing uploads to disk |
| `MONGO_URL` | MongoDB connection string |
| `MONGO_DB_NAME` | Database name |
| `GENERATION_BACKEND` | Text generation provider: `OPENAI`, `COHERE`, or `GROK` |
| `EMBEDDING_BACKEND` | Embedding provider: `OPENAI` or `COHERE` |
| `OPENAI_API_URL` | Optional base URL for an OpenAI-compatible server; leave unset for OpenAI |
| `OPENAI_GENERATION_REASONING_EFFORT` | Optional thinking control for the `OPENAI` generation backend. Use `none` with supported Ollama models to run chat without thinking. |
| `COHERE_API_KEY` | Cohere API key; startup fails if a backend is `COHERE` and this is missing |
| `XAI_API_KEY` | xAI API key used by the `GROK` generation backend |
| `GENERATION_MODEL_ID`, `EMBEDDING_MODEL_ID` | Model names for the chosen backends |
| `EMBEDDING_MODEL_SIZE` | Optional positive vector size. Set it for models that accept dimensions, such as OpenAI `text-embedding-3-*` or Cohere `embed-v4`. Leave it unset for Cohere v3 and local models with fixed dimensions. |
| `LLM_TIMEOUT_SECONDS` | Positive SDK timeout for chat and embedding requests, default 60 seconds per attempt. SDK retries and schema fallback can extend the total duration. |
| `INPUT_DEFAULT_MAX_CHARACTERS` | Default limit for generation prompts. The answer endpoint bounds the question and each excerpt separately. |
| `RAG_TOP_K` | Maximum excerpts retrieved for each answer (1–100, default 3). The search endpoint uses its own `limit`. |
| `RAG_SCORE_THRESHOLD` | Optional. Excerpts weaker than this are dropped before generation; if none remain the answer is `answer_not_found` without calling the LLM. With `cosine`/`dot` a score must be ≥ the value, with `euclidean` (a distance) ≤ the value. Unset keeps all excerpts |
| `RAG_EXCERPT_MAX_CHARS` | Characters of each excerpt sent to the LLM and returned as a source (min 200, default 4000). Keep it at or above your chunk size |
| `GENERATION_DEFAULT_MAX_TOKENS`, `GENERATION_DEFAULT_TEMPERATURE` | Defaults for generated answers |
| `GENERATION_STRUCTURED_OUTPUT` | `true` (default) asks the generation backend to enforce the answer's JSON schema (OpenAI-compatible `json_schema` with `strict`, Cohere `json_object` with a schema). A backend that rejects it is retried once without it and then gets plain requests until restart. The `/answer` response header `X-Structured-Output` is `schema` or `off`. Set `false` for servers that accept the schema but mishandle it |
| `VECTOR_DB_BACKEND` | `QDRANT` by default. Use `PGVECTOR` for [read-only migration staging](#staging-cutover-and-rollback-mr-10). |
| `VECTOR_DB_PATH` | Folder name under `src/assets/database/` for local (embedded) mode |
| `VECTOR_DB_URL`, `VECTOR_DB_API_KEY` | Optional server address and key; when the URL is set, the local folder isn't used |
| `VECTOR_DB_DISTANCE_METHOD` | Similarity metric for new collections: `cosine`, `dot` or `euclidean` |

On startup the app creates `app.generation_client`, `app.embedding_client` and `app.vectordb_client` from these settings. If a client can't be built (unknown backend, missing Cohere key), the server stops with an error naming the backend.

To use Grok for answers and an Ollama model for embeddings, set these values in `src/.env` and remove any `EMBEDDING_MODEL_SIZE` override. Start Ollama and run `ollama pull qwen3-embedding:0.6b` before indexing.

```dotenv
GENERATION_BACKEND=GROK
GENERATION_MODEL_ID=grok-4.7
XAI_API_KEY=your-xai-key
EMBEDDING_BACKEND=OPENAI
OPENAI_API_URL=http://127.0.0.1:11434/v1
OPENAI_API_KEY=ollama
EMBEDDING_MODEL_ID=qwen3-embedding:0.6b
```

> **Python 3.8:** `requirements.txt` pins `tokenizers==0.19.1` (a Cohere dependency) because newer versions have no Python 3.8 build and need Rust to compile. On Python 3.10+ you can drop that pin.

### 6. Run the server

Run it from the `src/` folder, because the app reads `.env` and writes to `assets/files/` relative to the current directory:

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 5000
```

Open the interactive API docs at **http://localhost:5000/docs**.

## Optional PostgreSQL and pgvector

The default Compose command still starts MongoDB alone. To test the PostgreSQL
connection, use the existing local settings files from the setup above. Keep both
files private. Run the commands below from the repository root.

1. In `docker/.env`, set `POSTGRES_PASSWORD` for the bootstrap administrator and
   `POSTGRES_APP_PASSWORD` for the restricted `mini_rag` login. Use different,
   nonempty random passwords. Compose mounts them as secrets. The database listens
   on host loopback at `127.0.0.1:55432` by default. Set `POSTGRES_PORT` to change it.
2. In `src/.env`, set `DATABASE_URL` using the **application** password. Percent-encode
   reserved characters in the password and match the configured host port. The local
   service needs no query options. The only supported URL option is asyncpg's
   `ssl` parameter. Unsupported options such as `sslmode` fail startup.

   ```dotenv
   DATABASE_URL=postgresql+asyncpg://mini_rag:<encoded-app-password>@127.0.0.1:55432/mini_rag
   ```

3. Start PostgreSQL, then start or restart the API using the command above.

   ```sh
   docker compose -f docker/docker-compose.yml up -d --wait postgres
   ```

On a fresh `postgres_data` volume, the bootstrap administrator installs the
pinned extension and creates the application login without schema creation
privileges. Compose checks a TCP login and the extension version. Restarting the
service preserves the volume. Editing the password variables alone does not
rotate existing database credentials. Use `docker compose -f docker/docker-compose.yml stop postgres`
to stop only this service.

| Probe | Expected result |
| --- | --- |
| `GET /health/live` | 200 while the API is running. No database or model call. |
| `GET /health/ready` | 200 when the application session sees pgvector 1.0.0. Returns 503 when the URL is unset, the two-second check times out, the connection fails or the extension is missing or incompatible. |

These probes are outside `/api/v1`. Omitting `DATABASE_URL` keeps the legacy
API running without a PostgreSQL pool. With a URL configured, each process
owns a lazy pool of five connections with up to five more during bursts.
`db.session.get_session` supplies a session per request. Jobs can use
`async with app.state.postgres_sessions() as session`. Callers commit explicitly.
Shutdown disposes the pool. No data is copied or reindexed.

To run the PostgreSQL tests in Bash, use the application environment and a
loopback URL without query options. The integration tests use read-only queries.

```bash
cd src
MR03_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_postgres*.py' -v
```

## PostgreSQL schema migrations

Alembic runs separately from FastAPI. These revisions create seven tables and
one empty organization. They leave existing files, documents and vectors in
place. Provision the restricted `mini_rag` login before upgrading. Revisions
`0004` through `0008` skip application-role grants if that role is absent.

| Revision | Changes |
| --- | --- |
| `0001` | Install or verify pgvector 1.0.0. Create organizations, global embedding configurations and knowledge bases. Seed `legacy` with UUID `00000000-0000-4000-8000-000000000001`. |
| `0002` | Create documents, versions and ordered chunks. Composite keys keep each link inside its organization and knowledge base. A document can activate only its own version. |
| `0003` | Link each embedding to a scoped chunk and an embedding configuration. The first generation uses `vector(1024)` to match the [verified baseline](../docs/MR-01-baseline.md). |
| `0004` | Grant the application role read access to organizations and embedding configurations, and CRUD access to knowledge bases, documents, versions and chunks. |
| `0005` | Grant the application role `SELECT` and `INSERT` on `chunk_embeddings` only. Downgrading to `0004` revokes these grants without changing stored vectors. |
| `0006` | Add `legacy_id_map` with immutable source identities, target UUIDs and SHA-256 checksums. The application role can read and insert mappings. Downgrade refuses a populated map. |
| `0007` | Add users, organization memberships and expiring database-backed auth sessions. Downgrade refuses populated auth tables. |
| `0008` | Add knowledge-base archive status and PostgreSQL row-level security (RLS) for the tenant query role. Downgrade refuses archived rows. |
| `0009` | Grant the tenant role scoped INSERT access to documents and document versions for authenticated uploads. |
| `0010` | Durable ingestion jobs and SQL outbox events with tenant FKs/RLS, idempotent version identity and worker lease fields. Downgrade refuses populated jobs/outbox. |
| `0011` | Pin version embedding/chunking settings, distinguish ingest/delete jobs, and grant scoped lifecycle updates plus cleanup vector deletion. Downgrade protects populated version state. |

The 1,536-dimensional example in the provider settings is incompatible with
this generation. Changing dimensions requires a new migration. The database
constraints protect relationships. Authentication and row-level policies
remain separate work.

### Test without changing your database

Run from `src/` with dependencies installed and Docker available. This test
starts a disposable container from the pinned image, uses a random loopback
port and removes the container when finished. It needs no migration credentials.

```bash
MR04_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_migrations.py' -v
```

### Apply to a selected development database

Preview the SQL from `src/` with `python -m alembic upgrade head --sql`.
For an online upgrade, supply `MIGRATION_DATABASE_URL` only to the migration
process through a private environment variable. Use a role allowed to create
the extension and tables. The local Compose URL format is
`postgresql+asyncpg://mini_rag_admin:<encoded-admin-password>@127.0.0.1:55432/mini_rag`.
Keep the API's `DATABASE_URL` on the restricted `mini_rag` account.

After confirming the target and backing up any existing data, run from `src/`.

```bash
python -m alembic upgrade head
python -m alembic current
python -m alembic check
```

The downgrade path is for empty schemas. It retains pgvector and refuses
to drop populated tables or an edited legacy organization. Restore a verified
backup if data must be recovered.

## Legacy metadata and file migration

MR-08 runs separately from FastAPI. It reads the MongoDB `projects`, `assets`
and `chunks` collections and verifies the original TXT and PDF uploads. It
leaves the source intact. New documents and versions remain inactive.
Only the separate MR-09 `--reembed` mode can call an embedding model and
write vectors. All stages leave Qdrant and the running API unchanged.

### Preview

Run from `src/`. Configure `MONGO_URL` and `MONGO_DB_NAME` in the environment
or local `.env`. Use a read-only MongoDB login. The database name forms part
of each source identity and must stay the same across retries. For target
checks and imports, set `DATABASE_URL` to the restricted PostgreSQL login on
a database upgraded to `0006`. No provider keys are required.

```bash
python -m scripts.migrate_legacy_data --dry-run --source-only --report migration-report-source.json
python -m scripts.migrate_legacy_data --dry-run --report migration-report.json
```

The first command previews IDs and source checksums without a PostgreSQL
connection. The second also checks for existing mappings, occupied IDs and
changed target rows when `DATABASE_URL` is set. Check `target_checked` in the
report. Neither command creates directories, collections, tables or checkpoints.
Omit `--report` to print JSON. Keep reports private and outside both file trees.

By default all projects are scanned. Repeat `--project-id Alpha` with a separate
ID for each project to limit a run. Use the same selection and file roots for
every stage. Source files live under `<files-root>/<project_id>/<asset_name>`.
`--files-root` defaults to `assets/files/projects`. The default `--target-root`
is its `pg_<legacy organization UUID in hex>` directory, matching the SQL catalog.
Use separate temporary roots for experiments.

### Import and reconcile

Review the preview, confirm ownership of the selected projects and verify
backups before any real import. Use a consistent snapshot or pause source
writes during the run. Both write modes require `--confirm-import`.

```bash
python -m scripts.migrate_legacy_data --import-metadata --confirm-import --resume --report migration-report-metadata.json
python -m scripts.migrate_legacy_data --import-files --confirm-import --resume --report migration-report-files.json
python -m scripts.validate_migration --report validation-report.json
```

- Metadata goes into the seeded `legacy` organization. A project maps to a
  knowledge base, a file asset maps to a document and version 1, and each
  chunk maps to its verified version. UUIDs are deterministic. The importer
  preserves the original filename, page, chunk order and UTC timestamps when
  available. It normalizes Windows and POSIX source paths to the storage key.
- Each SQL batch commits its rows and ID mappings together. The default
  `--batch-size` is 100 source records. Rerun with `--resume` after interruption.
  Matching rows and file copies are checked and skipped. Conflicts require
  review. Existing data is never overwritten.
- Missing, corrupt, unsafe or ambiguous records are reported and skipped.
  Independent valid batches can commit even if the command exits with errors.
  File publication uses a temporary file and a same-directory hard link, so
  the destination filesystem must support hard links.
- `--validate` is the read-only equivalent of `scripts.validate_migration`.
  Reports include a run ID, per-project counts, source-to-target mappings,
  checksums and error codes. Exit status 0 means the requested stage passed,
  1 indicates discrepancies or an operational failure, and 2 indicates invalid
  arguments. `vectors: not_checked` leaves vector backfill and cutover pending.

### Stage and validate vectors (MR-09)

After the metadata and file imports, select a trusted `embedding_configs` row
by UUID. The restricted migration login can read these rows. If needed, have
the database owner provision a new, immutable configuration separately. For
the Qwen baseline, the following example uses the OpenAI-compatible endpoint
and `v1` preprocessing, which passes original chunk text unchanged.

```sql
WITH spec(provider, model, dimension, distance, preprocessing_version) AS (
    VALUES ('OPENAI', 'qwen3-embedding:0.6b', 1024, 'cosine', 'v1')
)
INSERT INTO embedding_configs (provider, model, dimension, distance, preprocessing_version, config_hash)
SELECT spec.*, encode(sha256(convert_to(row_to_json(spec)::text, 'UTF8')), 'hex') FROM spec
ON CONFLICT (config_hash) DO NOTHING RETURNING id;

SELECT id, provider, model, dimension, distance, preprocessing_version, config_hash
FROM embedding_configs;
```

Set `CONFIG_ID` to the verified UUID in your shell. Keep the same project and
file options across stages. Preview and validation use only the databases and
files. A vector preview requires the metadata and file copies to match.

```bash
python -m scripts.migrate_legacy_data --dry-run --embedding-config-id "$CONFIG_ID" --report vector-preview.json
python -m scripts.migrate_legacy_data --reembed --embedding-config-id "$CONFIG_ID" --confirm-import --resume --max-chunks 100 --report vector-backfill.json
python -m scripts.validate_migration --embedding-config-id "$CONFIG_ID" --report vector-validation.json
```

- Review the preview and approve the provider, endpoint and cost before a real
  write. Re-embedding loads the application's settings and sends chunk text to
  the configured OpenAI-compatible or Cohere service. Match `EMBEDDING_BACKEND`
  and `EMBEDDING_MODEL_ID` to the selected row. Use cosine distance and 1,024
  dimensions. Leave `EMBEDDING_MODEL_SIZE` unset for a native 1,024-dimensional
  model. Existing Qdrant vectors are never copied.
- `--max-chunks` caps inputs attempted per invocation, including failed batches.
  Token charges depend on document lengths and provider rates. SDK retries are
  disabled. Each call handles at most 50 inputs, further limited by `--batch-size`
  and the remaining budget. Use one writer per selected scope.
- Each committed batch is a checkpoint. A failed or capped run exits with 1
  when incomplete. Save its report, then rerun with `--resume` and a new budget.
  Retries skip committed vectors for the pinned configuration. A request that
  failed before commit may incur another charge on retry.
- Check `vectors.complete` and the per-version counts, including missing and
  invalid rows. A preview can succeed with missing vectors. Validation requires
  complete coverage and fails on empty versions, unexpected rows or mismatches.
  Omitting the UUID checks metadata and files only. Backfill rejects KBs with
  an active configuration and never publishes versions or switches the API.

### Test with synthetic data

The tests use temporary files and disposable MongoDB and pgvector containers
on random loopback ports. Have both pinned Compose images available locally.

```bash
MR08_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_legacy*.py' -v
MR09_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_vector*.py' -v
```

The MR-09 tests use deterministic model responses. They compare English and
Arabic answers, citations and missing-answer behavior between temporary
Qdrant and the backfilled PostgreSQL fixture. Only test setup publishes the
disposable versions for retrieval.

## Authentication and organization membership (MR-11, EXT-03.G, EXT-03.H)

Apply Alembic revision `0007` with the migration role and configure
`DATABASE_URL` for the restricted application role. Account and organization
endpoints use PostgreSQL. MR-12 provides the authenticated knowledge-base API and restricts the legacy
compatibility routes to an explicitly enabled, private read-only migration rehearsal.

| Method | Path (under /api/v1) | Purpose |
| --- | --- | --- |
| POST | /auth/register | Create an account with email and password. Closed unless `REGISTRATION_OPEN=true` |
| POST | /auth/login | Return a short-lived access token and rotating refresh token |
| POST | /auth/refresh | Exchange the current refresh token for a replacement pair |
| POST | /auth/logout | Revoke the session using its current refresh token |
| GET | /me | Current identity and active organization memberships |
| GET / POST | /organizations | List own organizations, or create one. Creating is closed unless `REGISTRATION_OPEN=true` |
| GET | /organizations/{org_id}/members | Owner or admin member list |
| PUT / DELETE | /organizations/{org_id}/members/{user_id} | Owner assigns or removes a registered member |
| GET / POST | /organizations/{org_id}/invitations | Owner lists open invitations, or makes a one-time link for an email and a role |
| DELETE | /organizations/{org_id}/invitations/{invitation_id} | Owner cancels an open invitation |
| POST | /auth/invitations/preview | What a link offers, without using it: organization, email, role, and whether the email has an account |
| POST | /auth/invitations/accept | Join with the link's token and a password, and sign in like `/auth/login` |
| GET / POST | /organizations/{org_id}/companies | Platform owner lists the companies and open links, or makes a one-time link that starts a company |
| DELETE | /organizations/{org_id}/companies/invitations/{invitation_id} | Platform owner cancels such a link before it is used |

Register and log in using JSON with `email` and `password` fields. Passwords
must have at least 12 characters and at most 1024 UTF-8 bytes. The server
normalizes email to lowercase and stores salted scrypt password hashes. Send
`Authorization: Bearer <access_token>` on authenticated routes. Refresh and
logout take JSON with `refresh_token`. Use TLS outside localhost and keep
tokens private. The access token expires in up to 15 minutes, and the session
has a seven-day absolute expiry. Both tokens rotate together. The database
stores SHA-256 digests of random tokens. A revoked or expired session is rejected.

Creating an organization takes `{"name":"Example","slug":"example"}` and
atomically gives the caller the OWNER role. Only the owner may grant ADMIN,
EDITOR, VIEWER or AGENT to another registered user via a JSON role field. The original
owner cannot be removed or reassigned by these endpoints. Member management
takes a user UUID from a registered account. Access outside an active
membership returns 404, and insufficient role permissions return 403.
The reusable `tenant_context` dependency derives the organization and role
from the authenticated user's current membership, using the path UUID as a
selection. There is no automatic membership in the migration's legacy organization.

To add somebody to a team, the owner posts `{"email":"mona@example.com","role":"AGENT"}`
to `/invitations` and sends that person the link `<dashboard>/invite#<ar|en>.<token>`.
The Team page does both. The link works once, for seven days, and a new one for the
same email replaces it. A new person chooses a password; somebody with an account
proves it is theirs with its password. Registration does not verify who owns an
address, so an email alone never gives access to an organization. The token is
returned once and only its digest is stored. `preview` and `accept` answer `404` for a
link that is unknown, expired, cancelled or replaced, and `410` for one that was used.
Requires migration `0038`. See [EXT-03.G report](../docs/EXT-03G-invite-link.md).

A new company starts the same way. `PLATFORM_COMPANY` names the company that runs the
platform by its slug, and only its owner can use `/companies`; everywhere else these
routes answer `404`. The owner posts `{"name":"Nour Store","slug":"nour","email":"mona@example.com"}`
and sends Mona the link, which `preview` and `accept` handle like a team link with the
role OWNER. The organization, Mona's membership and a copy of the platform company's
usage limits are made together when she joins, so an unused link leaves nothing behind.
`409` means that the slug is taken or promised to another email, or, with the detail
`limits_not_set`, that the platform company has no enabled limits to copy.
Registering and creating an organization directly answer `403` unless
`REGISTRATION_OPEN=true`: for the first account of a new server, or for development.
Requires migration `0039`. See [EXT-03.H report](../docs/EXT-03H-company-invite.md).

Migration read-only mode pauses account/session mutation and membership changes.
For public deployment, place authentication behind TLS, and put rate limits on login
and `/auth/invitations/`. Dashboard secure token storage and the
authenticated KB lifecycle are subsequent tasks in the implementation plan.

Test with a disposable PostgreSQL container from `src/`.

```bash
MR11_INTEGRATION=1 python -m unittest discover -s ../eval -p test_auth.py -v
MR11_INTEGRATION=1 python -m unittest discover -s ../eval -p test_invitations.py -v
MR11_INTEGRATION=1 python -m unittest discover -s ../eval -p test_companies.py -v
```

## Knowledge-base management and tenant isolation (MR-12)

Apply Alembic revision `0008` using the database migration administrator with
permission to create and grant roles. Provision the `mini_rag` login before
running migrations. Authenticate using the MR-11 account endpoints and include
the bearer access token in each request. For example, set `ORG_ID`, `KB_ID`,
and `ACCESS_TOKEN` in your shell to the IDs and token returned by the API.

| Method | Path under /api/v1 | Roles |
| --- | --- | --- |
| POST | /organizations/{org_id}/knowledge-bases | OWNER, ADMIN, EDITOR |
| GET | /organizations/{org_id}/knowledge-bases | All members |
| GET | /organizations/{org_id}/knowledge-bases/{kb_id} | All members |
| PATCH | /organizations/{org_id}/knowledge-bases/{kb_id} | OWNER, ADMIN, EDITOR |
| DELETE | /organizations/{org_id}/knowledge-bases/{kb_id} | OWNER, ADMIN |

Create a knowledge base with:

```bash
curl -X POST "http://localhost:5000/api/v1/organizations/$ORG_ID/knowledge-bases" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H "Content-Type: application/json" \
  -d '{"public_id":"Library","name":"Company Library"}'
```

GET lists active knowledge bases using `page` (default 1) and `page_size`
(default 20, maximum 100). Results include items and total pages. PATCH accepts
`{"name":"New name"}`. Public IDs are unique within an organization. A UUID
from an unrelated organization or an archived KB returns 404. Insufficient
role permissions return 403. DELETE archives the KB and increments its
content epoch, preserving documents, chunks, vector rows and the public ID.
MR-13 adds authenticated document upload and status below. The authenticated answer API follows ingestion.

### PostgreSQL row-level security

The API first authenticates the user and verifies current organization
membership with the existing application session. It then switches the same
transaction to the NOLOGIN, NOBYPASSRLS `mini_rag_tenant` role and binds the
verified organization using transaction-local `set_config`. The role has
SELECT/INSERT/UPDATE access to knowledge bases and read access to document,
version, chunk and embedding tables. Policies on those five tables enforce
organization scope for reads and writes. A missing scope returns no rows.
Transaction completion resets both the role and scope before pool reuse.

The existing `mini_rag` login also serves the migration tools and retains a
maintenance policy to permit cross-organization reconciliation. The new KB
routes explicitly switch to the scoped role. RLS is defense in depth against
an omitted repository predicate. The login itself remains a privileged
application credential for migration and identity queries. Keep it private and
use the scoped role for new tenant repositories. Extending scoped roles and
policies to additional tables and worker paths follows their implementation.

### Legacy route gate

The unauthenticated `/api/v1/data/*` and `/api/v1/nlp/*` routes return 404
by default, including when a bearer token is supplied. The MR-10 private
read-only rehearsal is available with both `MIGRATION_READ_ONLY=true` and
`MIGRATION_LEGACY_ROUTES=true`. The configuration rejects the legacy flag
when writable mode is enabled. Use only an isolated loopback rehearsal,
with the migration snapshot and pinned configuration described below.

Run the new tests with disposable PostgreSQL from `src/`.

```bash
MR12_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_knowledge_bases.py' -v
```

## Document storage and upload (MR-13)

Install the updated requirements and apply Alembic revision `0009` with the
migration administrator. The normal API uses the restricted database login
and the existing verified organization membership and RLS dependencies.

| Method | Path under /api/v1 | Purpose |
| --- | --- | --- |
| POST | /organizations/{org_id}/knowledge-bases/{kb_id}/documents | Multipart upload, HTTP 202 |
| GET | /organizations/{org_id}/knowledge-bases/{kb_id}/documents | Paginated list |
| GET | /organizations/{org_id}/documents/{document_id} | Document and version status |

OWNER, ADMIN and EDITOR may upload. All current members may read document
lists and status. Requests for inaccessible or archived KBs/documents return
404. The migration read-only flag pauses uploads.

```bash
curl -X POST "http://localhost:5000/api/v1/organizations/$ORG_ID/knowledge-bases/$KB_ID/documents" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -F "file=@./hours.txt;type=text/plain"
```

In Postman, choose Body → form-data, add a `file` field with type File, and
select a UTF-8 TXT or text-bearing PDF. Postman supplies the multipart header.
The server validates the extension, MIME, actual byte count and content.
Empty/binary TXT, corrupt/encrypted PDF and PDF requiring repairs return 422.
PDFs without extractable text return 422 with `ocr_required`. Unsupported
types return 415. Files beyond `File_MAX_SIZE` MiB return 413. At deployment,
configure a reverse-proxy request-body limit as well because multipart parsing
can spool the request before application-level validation.

The accepted response includes `document_id`, `version_id`, `kb_id`, name,
MIME, SHA-256 checksum, `status: "QUEUED"`, `version_status: "QUEUED"`,
`job_id`, `job_status`, `job_attempts` and a controlled `error_code`.
Its Location header points to the document status route. MR-14 inserts the
document, version, job and outbox event in one SQL transaction. MR-15 processes
that job and reports the latest version together with `active_version_id`.
Existing migrated rows without jobs return null job fields.

List queries accept `page` (default 1) and `page_size` (default 20, maximum
100), returning items and total pages. The initial version remains inactive.
The response exposes document metadata and IDs. Source bytes stay in the
configured storage and storage keys stay server-side.

### Storage configuration

Local development defaults to:

```dotenv
STORAGE_BACKEND=LOCAL
STORAGE_LOCAL_ROOT=assets/files/documents
```

Objects use immutable `<org hex>/<kb hex>/<random UUID>.txt|pdf` keys.
The filename is display metadata. Local publication uses a temporary file
and an atomic hard link, and rejects symbolic links and junctions. Keep the
storage root under application ownership and use a filesystem supporting
hard links. Preserve this root together with the PostgreSQL backup.

For a private S3-compatible bucket, configure:

```dotenv
STORAGE_BACKEND=S3
S3_BUCKET=mini-rag-documents
S3_REGION=us-east-1
# S3_ENDPOINT_URL=http://127.0.0.1:9000
```

Provide credentials through the standard AWS environment or instance role.
For example export AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY in the process
environment. Keep the bucket private and allow the service the required object
PUT/GET/DELETE operations. Configure the endpoint in trusted server settings.
The adapter uses conditional PUT with `If-None-Match: *` so the endpoint must
support conditional writes. See the [S3 PutObject reference](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html).
Local and S3 adapters share put/open/delete operations for future worker use.
The current validation uses the real SDK with a local HTTP fixture and SDK
response stubs. A hosted S3 service has a separate deployment verification step.

Validation and storage I/O run before the metadata transaction. After storage
succeeds, the API rechecks the access session, role and KB state, then inserts
document and version together. A known failure before commit rolls back the
rows and attempts source cleanup. A storage timeout, cleanup failure or
ambiguous SQL commit can leave an object for reconciliation. The log records
the generated key. Preserve that object until PostgreSQL availability permits
checking whether a committed version references it, then remove only confirmed
unreferenced objects. A repeated successful upload creates a separate document.

Storage backend/root/bucket apply to the objects created by this API. Keep them
stable for existing data. Legacy migration files retain their original layout.
Storage migration and crash-recovery reconciliation are operational procedures.

Run from `src/` using disposable PostgreSQL and deterministic fixtures.

```bash
MR13_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_document*.py' -v
```

## SQL outbox and Redis worker (MR-14)

Apply Alembic revision `0010` and install the updated requirements.
Uploads commit one ingestion job per document version plus its outbox event.
The initial job state is QUEUED. The API accepts an upload while Redis is
unavailable because its durable delivery record is in PostgreSQL.
Document list/status responses include the job UUID, state, attempt count and
a controlled error code.

The dispatcher reserves each due event in a short SQL transaction, sends only
the job UUID to the `mini-rag:ingestion:celery` Celery queue, then records delivery.
Dispatcher leases recover after a crash. A failed or lost Redis message is
redelivered from SQL while its job remains due. A Redis acknowledgement marks
delivery progress. Job completion comes from the leased SQL worker state.

### Local infrastructure and processes

Add separate, nonempty random `REDIS_CONTROL_PASSWORD` and
`REDIS_CACHE_PASSWORD` values to private `docker/.env`. Compose's optional
`queue` profile provides two digest-pinned Redis instances. Control Redis uses
AOF and a noeviction policy. The cache has its own memory limit and eviction
policy. The base Compose file uses internal networking. The local override
publishes loopback ports for a dispatcher and worker running in WSL.

From the repository root:

```bash
docker compose --env-file docker/.env -f docker/docker-compose.yml -f docker/docker-compose.queue-local.yml --profile queue up -d --wait redis-control redis-cache
```

In `src/.env`, set the restricted application `DATABASE_URL` and:

```dotenv
REDIS_CONTROL_URL=redis://:<url-encoded-control-password>@127.0.0.1:56379/0
INGESTION_LEASE_SECONDS=60
INGESTION_MAX_ATTEMPTS=5
INGESTION_RETRY_SECONDS=5
OUTBOX_REPLAY_SECONDS=60
OUTBOX_POLL_SECONDS=2
```

Use `rediss://` for a TLS service. Keep this URL private. The cache service
is provisioned for the later cache adapter. Queue delivery uses control Redis.

Run each command in its own terminal from `src/`, with the application
environment active:

```bash
python -m scripts.dispatch_outbox
python -m scripts.ingestion_worker
```

For a single dispatcher pass use `python -m scripts.dispatch_outbox --once`.
An unavailable queue leaves jobs/outbox in SQL for later delivery. A single pass
returns 1 on connection/delivery failure. A healthy pass with no due work returns 0.
API readiness remains a database probe, so check dispatcher/worker logs separately.

### Worker and retry contract

The Celery consumer uses JSON serialization and loads the authoritative job by
UUID. It derives the organization, KB, document, version, storage key and
checksum from SQL. A short row-lock transaction claims a due job, increments
its attempt counter and records a random lease token. Concurrent messages
for an actively leased job are skipped.

The worker renews its lease while the async processor runs outside a SQL
transaction. A failed processor moves the job to RETRY_WAIT with exponential,
bounded delay, or FAILED when the configured SQL attempt limit is reached.
The outbox replays due jobs after a worker cancellation or expired lease.
A replacement receives a new token. Every processor output/publication
transaction must call `IngestionRepository.locked_lease(session, lease)` and
abort when it returns None. This fences a stale worker's writes. Retryable
external calls need their own bounded/idempotent policy as they may repeat
after an interrupted attempt.

MR-15 installs the versioned document processor in the command-line consumer.
Configure the ingestion embedding generation below before running queued work.
The low-level worker still supports an empty hook for isolated infrastructure
tests. Each Celery delivery creates and closes its own async SQL pool and
ingestion processor inside the worker process.

For an installed processor, COMPLETED is recorded only after SQL shows its
version READY and the document's active pointer on that version. A processor
returning before publication schedules a retry with `publication_incomplete`.
Recovery recognizes a previously committed publication and avoids processing
it again. Failed updates preserve an existing active document pointer.
Tests use a deterministic publishing processor to verify this contract.

Celery uses late acknowledgement, one prefetched message per child, worker-loss
redelivery and a 300-second hard limit (270-second soft limit). Its 600-second
Redis visibility timeout exceeds the task limit. SQL leases remain the final
fence against duplicate execution. Producer retries are disabled; the durable
outbox owns delivery recovery. Only the SQL job UUID crosses the broker.

The pinned Celery/Kombu versions preserve compatibility with the existing Redis
client and LangChain dependency constraints. Install from `src/`:

```bash
python -m pip install -r requirements.txt
```

The pinned queue/monitor dependencies require Python 3.10 or newer (Flower's
minimum); the verified interpreter is Python 3.11.
See the [Celery Redis transport documentation](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html).

### Flower task monitoring

For the combined local/production Docker runtime, see
[Docker runtime setup](../docker/RUNTIME.md). It packages the API, dispatcher,
Celery worker, Flower, PostgreSQL and Redis with shared document storage,
dependency health checks and automatic process restart policies.

Add a private operator login to `src/.env`:

```dotenv
FLOWER_BASIC_AUTH=operator:<random-password-at-least-12-characters>
FLOWER_PORT=5555
CELERY_RESULT_EXPIRES=86400
```

Run the monitor in another terminal from `src/`:

```bash
python -m scripts.monitor_ingestion
```

Open [Flower](http://127.0.0.1:5555) and sign in with that operator login.
The wrapper binds to loopback and enables read-only mode, Basic authentication
and persistent event history under ignored `assets/flower/`. Flower is an
operator view across organizations; keep it separate from the tenant UI.
For remote operation use a trusted tunnel or authenticated TLS reverse proxy.

Flower shows worker availability, task IDs, arguments, runtime and outcomes.
The argument is the SQL `job_id`; the Celery delivery ID has the format
`ingest:<outbox-event-id>:<delivery-attempt>`. A completed ingestion returns
only IDs, job type, SQL state, attempt count, controlled error code and outcome.
No document text, storage credentials or provider responses are sent in results.
Celery results expire after `CELERY_RESULT_EXPIRES` seconds (default one day).
Flower persists observed events across its restarts; it needs to be running
to observe new task events. PostgreSQL remains the durable lifecycle history.

A SQL-scheduled retry appears as RETRY for that Celery delivery; the dispatcher
sends the next due attempt with a new delivery ID. Celery does not create a
second retry chain. Terminal SQL failures appear as FAILURE. SUCCESS with
`outcome=not_claimed` is a skipped duplicate or otherwise unclaimable delivery.
Check the SQL-backed document status for the final READY/DELETED result.

### Switch an existing ARQ installation

1. Finish or stop the old dispatcher and ARQ worker with Ctrl+C before updating
   dependencies. Keep the API, worker and dispatcher on the same checkout and env.
2. Install `requirements.txt`, then start the existing dispatcher and worker
   commands above; the worker now starts Celery prefork children with events.
3. Start Flower before uploading a test document to observe its lifecycle.
4. Pending SQL jobs recover through the outbox after their next due/replay time,
   including jobs whose old worker lease expires. Completed jobs stay completed.

Celery uses a distinct Redis queue key so the old ARQ sorted set cannot collide
with its list transport. Existing Redis data and PostgreSQL jobs are retained.
This transport change needs no database migration beyond the MR-15 `0011` head.

Run the new integration tests from `src/`. They use disposable PostgreSQL and
password-authenticated Redis containers, including a Redis restart.

```bash
MR14_INTEGRATION=1 python -m unittest discover -s ../eval -p test_ingestion.py -v
```

## Versioned ingestion and document deletion (MR-15)

Apply Alembic revision `0011` and configure the API and worker with the same
PostgreSQL database and storage backend. Use an existing, trusted
`embedding_configs` UUID for the intended provider/model and native
1,024-dimensional cosine embeddings. Provision that row using the MR-09
instructions. The worker uses the established LangChain embedding factory.
Provider credentials and endpoint belong in private server settings.

```dotenv
INGESTION_EMBEDDING_CONFIG_ID=<verified-config-uuid>
INGESTION_CHUNK_SIZE=800
INGESTION_CHUNK_OVERLAP=100
INGESTION_BATCH_SIZE=32
INGESTION_MAX_CHUNKS=10000
```

Match `EMBEDDING_BACKEND`, `EMBEDDING_MODEL_ID`, `EMBEDDING_MODEL_SIZE` and
cosine distance to that generation. Leave the size unset for a native
1,024-dimensional model. Keep dispatcher and worker running with the MR-14
commands. Uploading a document now leads from QUEUED through PROCESSING and
INDEXING to READY, or RETRY_WAIT/FAILED with a controlled reason code.

The source is streamed to a temporary file under a byte limit and checked
against its stored SHA-256 checksum. Existing LangChain TXT/PDF loaders and
the shared splitter produce trusted source/page metadata. Chunk IDs are
deterministic within a version. Each output transaction checks the SQL lease,
tenant, KB and document state before writing. Embeddings use batches of up to
50 inputs and disable hidden SDK retries. A retry skips committed vectors for
its pinned configuration.

Chunk size/overlap are stored per version. The embedding configuration binds
on first processing and stays fixed on retries. A configured chunk-count cap,
plus a conservative decoded-character budget based on chunk size minus overlap,
rejects excessive work before provider calls. Queued versions created before
this migration use its 800/100 chunking defaults.

Publication locks the job, KB, document and version, verifies exact chunk/vector
coverage, and commits the active pointer, READY state, completed job and
incremented KB content epoch together. The first publication selects the KB's
embedding configuration. Later versions must use that same generation.
Changing the KB-wide embedding space remains a separate generation migration.

### Replace a document or reprocess its source

To replace source bytes, reuse the upload endpoint and add the existing
`document_id` as a multipart text field:

```bash
curl -X POST "http://localhost:5000/api/v1/organizations/$ORG_ID/knowledge-bases/$KB_ID/documents" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -F "file=@./updated-hours.txt;type=text/plain" -F "document_id=$DOCUMENT_ID"
```

The document must belong to the selected KB. Each replacement creates a new
immutable source object, version and ingestion job. Its previous active version
continues to serve retrieval while processing runs or fails. A pending
QUEUED/PROCESSING/RETRY_WAIT job returns 409 for another replacement/reprocess.

OWNER, ADMIN and EDITOR can request another version of the same stored source:

```bash
curl -X POST "http://localhost:5000/api/v1/organizations/$ORG_ID/documents/$DOCUMENT_ID/retry" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H "Content-Type: application/json" \
  -d '{"chunk_size":800,"chunk_overlap":100}'
```

Use `{}` to retain that source version's chunking. The response is 202 with the
new version/job IDs. The latest version and its job appear in document status;
`active_version_id` identifies the version currently serving retrieval.
Older versions and source objects are retained until document deletion.
The authenticated answer API is documented in MR-16 below. MR-15 retrieval is verified
through the existing scoped pgvector adapter.

### Delete and clean up

OWNER and ADMIN can delete a document:

```bash
curl -X DELETE "http://localhost:5000/api/v1/organizations/$ORG_ID/documents/$DOCUMENT_ID" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

The 202 response reports DELETING and a durable cleanup job. In the same SQL
transaction, the document loses its active pointer and the KB epoch increases.
Search excludes it immediately. Late ingestion output is fenced out by the
document state. Repeating deletion reuses the pending cleanup job.

The worker deletes each unique version's source object, then embeddings and
chunks in FK order, and marks the document/versions DELETED and job COMPLETED.
Missing local files are an idempotent success. Storage failures use the durable
retry policy while the document remains DELETING. After cleanup reaches FAILED,
an OWNER or ADMIN may POST `{}` to the same retry endpoint to reset that cleanup
job. The document stays excluded from retrieval throughout.

Document/version/job metadata remains as an audit tombstone. Object-store
versioning and backup retention policies govern final erasure of historical
copies. Set `MIGRATED_FILES_ROOT` to the verified target-copy directory for
legacy imports using local storage. Its default is
`assets/files/projects/pg_00000000000040008000000000000001`.
Only mapped legacy documents can access that layout. Cleanup removes the scoped
migration copy and preserves original migration backups.

Run the isolated end-to-end checks from `src/`. They use real PostgreSQL,
pgvector and Redis with deterministic embedding responses.

```bash
MR15_INTEGRATION=1 python -m unittest discover -s ../eval -p test_versioned_ingestion.py -v
```

## Authenticated grounded answers (MR-16)

Apply migrations through `0011` and ingest at least one document to READY. This
task adds no database migration. Use an active login session belonging to the
organization; OWNER, ADMIN, EDITOR and VIEWER may ask questions about an active KB.
Legacy `/api/v1/nlp/answer/{project_id}` remains behind its existing rehearsal gate.

```bash
curl -X POST "http://localhost:5000/api/v1/organizations/$ORG_ID/knowledge-bases/$KB_ID/answer" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"What are the working hours?","top_k":3}'
```

Arabic example:

```json
{"question":"ما هي مواعيد العمل؟","top_k":3}
```

The optional `score_threshold` is a finite cosine similarity in [-1, 1]; higher
is more similar. Omitted/null overrides use the server's RAG settings. Questions
are stripped and limited to 1,000 characters. `top_k` is an integer from 1 to 100.
The request rejects extra fields, including caller-supplied organization filters,
embedding configurations, models and history. Assistant configuration, persisted
conversation ownership/history, public API keys and usage quotas follow their
separate roadmap tasks; this endpoint accepts authenticated KB questions only.

The response preserves the existing answer contract:

```json
{
  "signal": "answer_generated",
  "answer": "Working hours are Sunday to Thursday, 9 AM to 5 PM.",
  "sources": [
    {
      "chunk_id": "11111111-1111-4111-8111-111111111111",
      "text": "Working hours: Sunday to Thursday, 9 AM to 5 PM.",
      "file_name": "support-test.txt",
      "page": null
    }
  ]
}
```

If no supporting answer exists, HTTP 200 returns `answer_not_found`, the existing
localized fallback and empty sources. No chat generation is performed when
retrieval/threshold/context packing yields no excerpts. A KB without an active
embedding configuration also avoids query embedding calls.

`RAGService` is instantiated per authorized request. It resolves the KB's active
immutable embedding configuration and content epoch, constructs the existing
`ScopedRetriever`/pgvector adapter and uses only active READY versions. Query
embedding provider/model, 1024 dimensions, cosine metric and v1 preprocessing
must match that stored generation. The legacy embedded index selected during
application startup does not determine retrieval for this new endpoint.

Generation uses the shared `ChatPromptTemplate` -> model Runnable -> validated
parser pipeline. The old controller delegates to that same generator while
retaining its v2 prompts and HTTP behavior. New scoped answers use `rag-en-v3` or
`rag-ar-v3`: conversation history is context only; numbered excerpts are evidence.
The reusable service accepts bounded, trusted user/assistant history internally;
the current HTTP endpoint does not load or accept conversation history.

Excerpts are deduplicated, capped individually and packed under an aggregate
rendered-character budget, including escaped text and source metadata. Returned
source text is the exact clipped excerpt seen by the model. Filenames and PDF
page numbers come from scoped SQL/parser metadata, not model-generated IDs or
uploaded metadata labels. Citation numbers must be strict integers within the
actual packed excerpts. Invalid JSON, unsupported citation numbers, contradictory
answer/source shapes and extra generated fields are generation errors. These
checks validate reference identity; semantic factual quality still needs MR-17
evaluation with the selected model.

Provider-supported JSON schema is requested when enabled. The established
provider fallback retries once without schema if that format is unsupported;
plain JSON still passes the same parser. There is no model-driven JSON repair
loop. Request-owned SDK clients are closed on success, failure and cancellation;
injected service factories retain caller ownership. LangSmith tracing is disabled
in request-local contexts around retrieval and generation without changing global
environment variables or enabling external telemetry.

Authorization/session membership, KB status, active config and content epoch are
checked again before chat generation and before returning an answer. No SQL
transaction remains open during model calls. Publication/deletion during a
question invalidates the response with 409; revoked sessions return 401 and lost
membership/archived KBs return 404. Old excerpts/citations are not returned after
that invalidation. Retry the question against the current authorized state.

| Outcome | HTTP |
| --- | --- |
| Answer or localized abstention | 200 |
| Invalid question/options | 422 |
| Missing/expired/revoked login | 401 |
| Inaccessible organization/KB | 404 |
| Active content changed while answering | 409 |
| Query embedding/retrieval provider failure | 502, `vectordb_search_error` |
| Generation/refusal transport/malformed output failure | 502, `answer_generation_error` |
| Database/model configuration unavailable or migration read-only mode | 503 |
| Overall answer deadline exceeded | 504, `X-Answer-Error: timeout` |

Server settings (also available in private Docker `app.env`):

```dotenv
RAG_CONTEXT_MAX_CHARS=12000
RAG_HISTORY_MAX_CHARS=4000
RAG_HISTORY_MAX_MESSAGES=10
RAG_TIMEOUT_SECONDS=90
```

Existing `RAG_TOP_K`, `RAG_SCORE_THRESHOLD`, `RAG_EXCERPT_MAX_CHARS` and
`GENERATION_STRUCTURED_OUTPUT` remain effective. Character budgets bound prompt
data, rather than claiming a model-specific token count; choose budgets compatible
with the deployed model's context window. The whole-request deadline bounds the
response; an already dispatched synchronous SDK call may finish under its own
configured provider timeout after cancellation.

Successful responses include `Cache-Control: no-store`, `X-Prompt-Version`,
`X-Retrieval` and `Server-Timing`. When the provider reports generation token
counts, `X-Total-Tokens` contains their total; it is not a durable usage/billing
ledger and does not include unreported query-embedding tokens. Structured-output
support is reported as `X-Structured-Output: schema/off`; malformed output uses
`X-Answer-Error: parse` on its 502 response. No raw provider errors are returned.

Run focused tests from `src/`:

```bash
MR16_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_rag_service.py' -v
```

They use real disposable PostgreSQL/pgvector with deterministic model responses,
including tenant/KB/version isolation, concurrent organizations, citation/page
validation, bilingual fallback, bounded history/context, revocation/deletion races,
timeouts and absence of idle SQL transactions during providers. The Docker smoke
test additionally exercises the real SDK against an internal HTTP model fixture,
from queued ingestion through authenticated answers and deletion fallback.

## Staging cutover and rollback (MR-10)

Rehearse on an isolated database, copied files and a quiesced legacy snapshot.
Keep the staging API private because the compatibility routes have no application
authentication. Record the Git commit, project scope, source file checksums,
MongoDB backup, Qdrant snapshot and embedding configuration UUID. Pause source
writes during the final reconciliation. Preserve and test restoration of the
original backups before any live decision.

Run from `src/` with the migration settings pointed at the isolated target.
Complete the metadata, file and vector stages above. Match the original
embedding provider, endpoint and model. Configure the staging environment with:

```dotenv
DB_BACKEND=POSTGRES
VECTOR_DB_BACKEND=PGVECTOR
MIGRATION_READ_ONLY=true
MIGRATION_LEGACY_ROUTES=true
MIGRATION_EMBEDDING_CONFIG_ID=<verified-configuration-uuid>
VECTOR_DB_DISTANCE_METHOD=cosine
```

Retain the MongoDB settings for the offline migration commands. Set
`DATABASE_URL` to the staging database using its restricted application role.
Use the same roots and project selection as the preceding stages. Set `CONFIG_ID`
in your shell to the verified configuration UUID.

```bash
python -m scripts.validate_migration --embedding-config-id "$CONFIG_ID" --report staging-validation.json
python -m scripts.migrate_legacy_data --stage-cutover --confirm-staging --embedding-config-id "$CONFIG_ID" --report staging-cutover.json
python -m uvicorn main:app --host 127.0.0.1 --port 5000
```

The activation command repeats validation from the source and atomically marks
the selected complete versions ready, selects the pinned embedding generation,
and increments each newly activated knowledge base's content epoch. It rejects
conflicting states and supports repeat invocation on the same selection.
Keep the run ID and review the report. The API checks active index coverage at
startup and readiness, and exposes the existing info, search and answer routes
with scoped PostgreSQL queries. Upload, process and index push (including reset)
return HTTP 503 while migration read-only mode is enabled. PostgreSQL UUIDs may
replace legacy chunk IDs in citations. Use the migration ID map for comparison.

Verify `/health/live`, `/health/ready`, index info, bilingual search and answers,
source filenames/pages/excerpts, unknown projects, and write rejection. Compare
against the legacy snapshot. Record results and verify the expected project list.

### Rehearse rollback

Stop the staging API and change its environment to:

```dotenv
DB_BACKEND=MONGODB
VECTOR_DB_BACKEND=QDRANT
MIGRATION_READ_ONLY=true
MIGRATION_LEGACY_ROUTES=true
```

Remove `MIGRATION_EMBEDDING_CONFIG_ID`. Use the original model settings, a
read-only MongoDB account and the corresponding Qdrant endpoint or an existing
disposable copy of its stopped local index (set `VECTOR_DB_PATH` to that copy).
Restart the API on loopback. PostgreSQL is optional during this rollback.
Readiness requires a readable Mongo project with a populated matching Qdrant
collection. Repeat the smoke checks and confirm the preserved source and
staging snapshots. Read-only mode continues to reject the mutation routes.

### Retirement gate

Live activation and eventual removal of MongoDB and Qdrant require explicit user
approval after reviewed reconciliation and retrieval evaluation, verified backup
restoration, rollback rehearsal and a defined acceptance window. If PostgreSQL
ever accepts new writes, reconcile or export those writes before rollback.
Record the decision and retain the backups and legacy services during the
rollback window. MR-10 keeps the existing legacy adapters and dependencies,
and establishes a read-only staging switch. The later ingestion work provides
the versioned write lifecycle.

Run the isolated rehearsal tests from `src/` with the Compose images available.

```bash
MR10_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_cutover*.py' -v
```

## Scoped pgvector retrieval

MR-07 adds an async adapter alongside the existing Qdrant client. MR-10 enables
its use by the read-only staging API. The adapter shares the SQLAlchemy pool and requires
an authorized organization UUID, knowledge base UUID and embedding configuration
UUID. Resolve them in trusted server code. Authentication and data migration
are separate tasks.

For a provisioned KB, build the retriever inside the request or job. The
embedding provider, model, preprocessing version, 1,024 dimensions and cosine
metric must match the stored configuration.

```python
from services.scoped_retriever import ScopedRetriever
from stores.vectordb import VectorDBProviderFactory, VectorScope

async def retrieve(app, settings, org_id, kb_id, active_config, question):
    store = VectorDBProviderFactory(settings).create(
        "PGVECTOR",
        sessions=app.state.postgres_sessions,
        scope=VectorScope(org_id, kb_id, active_config.id),
        preprocessing_version=active_config.preprocessing_version,
    )
    retriever = ScopedRetriever(store=store, embeddings=app.embedding_client, limit=5)
    return await retriever.ainvoke(question)
```

The retriever checks the active configuration before embedding, releases the
database connection during the provider call and checks visibility again in
the search query. Only active, ready versions of documents outside deletion
are eligible. SQL filters rows before applying the limit (1–100). Results
are LangChain documents ordered by increasing cosine distance, with chunk
UUIDs breaking ties. The returned similarity score is `1 - distance`.

`await store.insert_many(records)` accepts `VectorRecord` objects for existing
chunks. Each record must carry its chunk UUID, matching text and a finite,
nonzero vector. The transaction rejects mismatched batches and returns the
number of new rows. Repeated chunk/configuration pairs retain the original
vector. Inserting vectors leaves version and configuration activation unchanged.

Run the scoped retrieval tests from `src/` with Docker available. They create
a disposable pgvector database and use synthetic embeddings for two tenants.

```bash
MR07_INTEGRATION=1 python -m unittest discover -s ../eval -p 'test_pgvector*.py' -v
```

## LangChain providers and parsing

`LLMProviderFactory.create` returns a LangChain `BaseChatModel` for generation
and `Embeddings` for indexing and search. The adapters use the existing OpenAI,
OpenAI-compatible and Cohere v2 clients. Grok remains generation-only. The
application binds each model at startup and runs calls outside the API event loop.

TXT and PDF loaders produce LangChain `Document` objects. Splitting preserves
the stored file path and zero-based PDF page positions, including blank pages.
The API converts page numbers to one-based citations. File metadata cannot set
project, organization, document or chunk IDs. Unreadable files appear in
`failed_files`.

Indexing calls `embed_documents` once per page of up to 50 chunks. Search calls
`embed_query`. Both check vector dimensions against the configured size or the
existing collection. If the size is unset, the first valid batch determines
the collection size. Only reuse an index with the same embedding model.

Chat uses `invoke` with the existing localized system and user messages.
The SDK can retry a rejected schema in plain mode. The controller validates
the answer and citation numbers in either mode. When reported, token counts
and schema use appear in `X-Total-Tokens` and `X-Structured-Output`.
Embedding callers can pass `usage={}` to either synchronous adapter method
to collect the provider's token counts separately.

Run the deterministic provider and parsing tests from `src/`. These use
synthetic files and simulated provider responses without API credentials.

```bash
python -m unittest discover -s ../eval -p 'test_langchain_providers.py' -v
python -m unittest discover -s ../eval -p 'test_parsing.py' -v
```

## Legacy API reference

These historical routes are disabled in normal MR-12 operation. The private
read-only rehearsal exposes info, search and answer while rejecting writes.

| Method | Endpoint | Description | Status |
|---|---|---|---|
| `GET` | `/api/v1/welcome` | Returns the app name, version and a welcome message | ✅ |
| `POST` | `/api/v1/data/upload/{project_id}` | Upload a PDF or TXT file to a project | ✅ |
| `POST` | `/api/v1/data/process/{project_id}` | Split an uploaded file into chunks and store them in MongoDB | ✅ |
| `POST` | `/api/v1/nlp/index/push/{project_id}` | Embed the project's chunks and store them in the vector DB | ✅ |
| `GET` | `/api/v1/nlp/index/info/{project_id}` | Vector collection info (size, point count, distance) | ✅ |
| `POST` | `/api/v1/nlp/index/search/{project_id}` | Semantic search over the project's chunks | ✅ |
| `POST` | `/api/v1/nlp/answer/{project_id}` | Generate an answer with sources from the project's index | ✅ |

### Example usage

Use the same alphanumeric `project_id` in each URL. The first upload that passes
file validation creates the project. Later uploads reuse it. The upload response
contains MongoDB's internal `project_id`, so keep using the original URL ID.

Processing and all NLP routes now require an existing project. For an unknown ID
they return HTTP 404 with `{"signal":"project_not_found"}` and leave storage
unchanged. For an existing project without an index, index info still returns
HTTP 404 with `{"signal":"vectordb_collection_not_found"}`. Invalid IDs return 422.

**1. Upload a file**

```bash
curl -X POST "http://localhost:5000/api/v1/data/upload/project1" \
  -F "file=@./my-document.pdf"
```

Response:

```json
{
  "signal": "file_upload_success",
  "message": "File 'my-document.pdf' with id: 3f2a...e9.pdf uploaded successfully to project 'project1'.",
  "file_id": "3f2a...e9.pdf",
  "asset_id": "6750c1...",
  "project_id": "6750b8..."
}
```

The file is saved to `assets/files/projects/project1/`, and a record is added to the `assets` collection. `file_id` is what you pass to the next step.

**2. Process files into chunks**

Process one file:

```bash
curl -X POST "http://localhost:5000/api/v1/data/process/project1" \
  -H "Content-Type: application/json" \
  -d '{"file_id": "3f2a...e9.pdf", "chunk_size": 500, "chunk_overlap": 50, "do_reset": 0}'
```

Or leave out `file_id` to process **every file** uploaded to the project:

```bash
curl -X POST "http://localhost:5000/api/v1/data/process/project1"   -H "Content-Type: application/json"   -d '{"chunk_size": 500, "chunk_overlap": 50, "do_reset": 1}'
```

| Field | Default | Description |
|---|---|---|
| `file_id` | `null` | Optional. `file_id` returned by the upload step; it must belong to this project, or the API returns `400` with `"signal": "no_file_found_with_this_id"`. If omitted, all files in the project are processed (`400` with `"signal": "not_found_files"` if the project has none) |
| `chunk_size` | `100` | Max characters per chunk |
| `chunk_overlap` | `20` | Characters shared between consecutive chunks |
| `do_reset` | `0` | `1` deletes **all** of the project's existing chunks once, before processing |

Response:

```json
{
  "signal": "processing_success",
  "inserted_chunks": 120,
  "processed_files": 3,
  "failed_files": []
}
```

`failed_files` lists files that were skipped because they are missing from disk, have an unsupported type, or produced no chunks. If every file fails, the API returns `400` with `"signal": "processing_failed"` and the `failed_files` list.

**3. Index chunks into the vector DB**

```bash
curl -X POST "http://localhost:5000/api/v1/nlp/index/push/project1" \
  -H "Content-Type: application/json" \
  -d '{"do_reset": 1}'
```

`do_reset: 1` drops the project's collection first. A repeated push uses the same
chunk IDs. If a batch fails or only part of it is written, the API stops and
returns HTTP 400 with `insert_into_vectordb_error`. Prior batches can remain in
the index. Retry without reset to update the same IDs.

A complete push returns `{"signal": "insert_into_vectordb_success", "inserted_items_count": 120, "total_chunks": 120}`.

**4. Check the collection**

```bash
curl "http://localhost:5000/api/v1/nlp/index/info/project1"
```

**5. Search**

```bash
curl -X POST "http://localhost:5000/api/v1/nlp/index/search/project1" \
  -H "Content-Type: application/json" \
  -d '{"text": "what is the refund policy?", "limit": 3}'
```

Returns `results`: a list of `{id, text, score, metadata}`, best match first.

**6. Ask a question**

```bash
curl -X POST "http://localhost:5000/api/v1/nlp/answer/project1" \
  -H "Content-Type: application/json" \
  -d '{"question": "What is the refund period?"}'
```

Optional body fields `top_k` (1–100) and `score_threshold` override `RAG_TOP_K` and `RAG_SCORE_THRESHOLD` for one request; they exist for evaluation sweeps. The `X-Retrieval` response header reports the settings used and how many excerpts were retrieved and kept, e.g. `top_k=5;threshold=0.3;retrieved=5;used=2`.

Use a project that has already been indexed. The endpoint sends the question and up to `RAG_TOP_K` excerpts to the configured generation provider. A supported answer has signal `answer_generated` and a list of `sources`, with the chunk ID, excerpt, and original file name and one-based page when available. Insufficient context returns `answer_not_found` with an empty source list. A failed search or generation returns HTTP `502` with `vectordb_search_error` or `answer_generation_error`.

The `Server-Timing` response header reports retrieval and generation durations in milliseconds. The generation measurement includes the request to the model provider. Responses that finish before generation report retrieval alone.

### Switching vector databases

Collection providers implement `VectorDBInterface`. The asynchronous
`ScopedVectorDBInterface` binds a single knowledge base and configuration.
Keep the current Qdrant collections until a separate migration and cutover
have been verified.

## Database collections

| Collection | Purpose | Key fields | Indexes |
|---|---|---|---|
| `projects` | One document per project | `project_id` | `project_id` (unique) |
| `assets` | One document per uploaded file | `asset_project_id`, `asset_type` (`file`), `asset_name` (= `file_id`), `asset_original_name`, `asset_size` (bytes), `asset_pushed_at` | `asset_project_id`; `asset_project_id + asset_name` (unique) |
| `chunks` | Text chunks produced by `/process` | `chunk_text`, `chunk_metadata`, `chunk_order`, `chunk_project_id` | `chunk_project_id` |

Collections and their indexes are created automatically the first time they are used.

## Roadmap

- [x] FastAPI app skeleton with settings from `.env`
- [x] MVC structure (routes, controllers, models)
- [x] File upload with type and size validation
- [x] Load PDF / TXT and split into chunks with LangChain
- [x] MongoDB (Docker) with `projects` and `chunks` collections and indexes
- [x] `assets` collection that tracks uploaded files per project
- [x] LLM provider layer: OpenAI and Cohere for generation and embeddings, chosen by `.env`
- [ ] Endpoints to list projects and chunks
- [x] Generate embeddings for stored chunks (indexing endpoint)
- [x] Store and search vectors in a vector database (Qdrant, behind a swappable interface)
- [x] Question-answering endpoint with sources
- [ ] Support more document formats
- [ ] Dockerize the API service alongside MongoDB
- [ ] Tests, logging and deployment

## MR-17 evaluation

For authenticated KB evaluation, the 36-question Arabic/English support corpus,
and disposable pgvector benchmarks, see [evaluation instructions](../eval/README.md#mr-17-authenticated-knowledge-base-evaluation)
and [measured results and retrieval decision](../docs/MR-17-evaluation.md).
Production retrieval remains exact; MR-17 adds no migration or runtime configuration.

## MR-18 query embedding cache

Authenticated KB answers can optionally reuse tenant-scoped query embeddings through
Redis. Default `CACHE_BACKEND=NOOP` preserves uncached behavior. See
[configuration, behavior and tests](../docs/MR-18-query-embedding-cache.md).
Search results and generated answers are not cached by this step.

## MR-19 retrieval cache

Set `CACHE_RETRIEVAL_ENABLED=true` with the configured MR-18 Redis cache to opt into
scoped retrieval-reference caching (default false, TTL 300 seconds). Active text is
always reloaded from PostgreSQL; answers are still generated per request. See
[invalidation, measured benchmark and tests](../docs/MR-19-retrieval-cache.md).

## MR-20 assistants

Authenticated organization-scoped assistant CRUD supports authorized KB binding,
settings, publishing and optimistic revisions. Requires migration `0012`. See
[endpoints, sample payloads, roles and validation](../docs/MR-20-assistants.md).
Assistant chat and conversation history follow in later steps.

## MR-21 conversation history

Migration `0013` adds owned conversations/messages and bounded server-loaded
LangChain history. Authenticated list/detail reads expose only the caller's
dashboard conversations. See [ownership, read endpoints and tests](../docs/MR-21-conversation-history.md).
Conversation creation/turn persistence are internal services; public chat remains MR-22.

## MR-22 integration keys and chat

Migration `0014` adds scoped, hashed integration credentials and assistant grants.
ChatService consumes published assistant settings and owned server-loaded history.
The `/api/v1/chat` execution gate stays closed until MR-23 quotas/usage/idempotency.
See [endpoints, examples, tests and limitations](../docs/MR-22-api-keys-chat.md).

## MR-23 usage controls and replay

Migration `0015` adds durable per-org usage, conservative budgets, control-Redis
admission and idempotent replay. Chat can execute only after explicit enforcement
configuration and operator-provisioned policies. Enabled deployments also meter
direct KB answering and ingestion embeddings. See [setup, policy template, recovery
and tests](../docs/MR-23-usage-quotas-idempotency.md). Defaults remain disabled.

## MR-25 dashboard shell

The React/TypeScript/Vite dashboard supports existing-account sign-in, organization
selection, logout and Arabic/English layout. Run `npm ci` and `npm run dev` from
`frontend`, with the existing API running. See [startup, session behavior and
hosting](../frontend/README.md) and [review/test results](../docs/MR-25-dashboard-auth-shell.md).
Knowledge-base/documents screens are described in MR-26 below.

## MR-26 knowledge-base and documents dashboard

After selecting an organization, open **Knowledge bases** to create/select a KB,
upload PDF/TXT documents, monitor processing and retry/delete according to your
role. Status polling uses the existing scoped APIs and cancels on scope changes.
See [dashboard flow](../frontend/README.md#knowledge-bases-and-documents--mr-26)
and [MR-26 review/tests](../docs/MR-26-knowledge-base-documents-ui.md).

## MR-27 assistants and playground

Open **Assistants** to create, configure and (owner/admin) publish assistants, then
**Playground** to test saved draft/published settings as the signed-in user via
`POST /api/v1/organizations/{org_id}/playground/chat` (`assistant_id`, optional
`conversation_id`, `message`, required `Idempotency-Key`). It shares ChatService and
MR-23 usage admission with `/api/v1/chat`, returns source excerpts and timings, and
requires usage enforcement to be enabled. See [dashboard flow](../frontend/README.md#assistants-and-playground--mr-27)
and [MR-27 review/tests](../docs/MR-27-assistants-playground.md).

## MR-28 API integration

Dashboard **Integration** manages MR-22 API keys (create with assistant grants,
one-time secret, revoke) and shows copyable cURL/Laravel/Node.js snippets. A Laravel
demo lives in `docs/examples/laravel/` and a framework-free client in
`docs/examples/sanad-chat.php`. See [MR-28 report](../docs/MR-28-api-integration.md).

## MR-29 widget guest sessions

Owners/admins configure one widget per published assistant
(`/organizations/{org}/assistants/{assistant}/widget`: exact allowed origins, theme,
citation mode, revoke-all). Guests call `POST /api/v1/widget/session` with the public
widget ID and parent origin, then `/widget/chat` with a short-lived `mr_ws_` token bound
to one visitor conversation; renewal is rotating and bounded. Requires usage
enforcement and control Redis. See [MR-29 report](../docs/MR-29-widget-sessions.md).

## MR-30 website widget (embed + loader)

The dashboard (`frontend/`) now serves the embed iframe (`/embed.html`) and loader
(`/widget/v1/widget.js`) and has a widget settings screen. No backend changes. Set
`WIDGET_EMBED_ORIGINS` to the dashboard's public origin in production. See
[MR-30 report](../docs/MR-30-widget-embed.md).

## MR-31 conversation history and usage summary

Migration `0017` adds a SELECT-only RLS policy (`history_reader`) so owners/admins can
read every conversation in their organization from a READ ONLY transaction:
`GET /api/v1/organizations/{org}/history/conversations` (filters: `assistant_id`,
`channel`, `since`, `until`) and `.../history/conversations/{id}`. Sources are names
and pages only. `GET .../usage/summary?days=1..90` returns the current period against
the limits, daily totals and a per-source split, keeping provider-reported tokens
apart from counted tokens and estimated cost. See
[MR-31 report](../docs/MR-31-conversations-usage.md).

## MR-32 optional static-answer cache

Off by default. When `CACHE_ANSWER_ENABLED=true`, the Redis cache is on and an
assistant opts in (`settings.answer_cache`), the first turn of an API or widget
conversation reuses a found answer for the identical question. Sharing is limited
to the same API key or widget, for `CACHE_ANSWER_TTL_SECONDS` (default 120, max 300).
Keys bind the org, assistant revision, KB content epoch, embedding config,
prompt/model/generation settings and an HMAC of the question. Values hold only the
answer and chunk IDs; excerpts are reloaded and a deleted chunk forces a new answer.
Follow-ups, the Playground and not-found replies are never cached. See
[MR-32 report](../docs/MR-32-static-answer-cache.md).


## MR-33 runtime/CI hardening

CI (`.github/workflows/ci.yml`) runs lint, unit tests and every integration suite
against disposable PostgreSQL+pgvector, Redis and MongoDB. It also runs the frontend
build with Vitest and Playwright, and a full Compose smoke test with Trivy image scans.
Compose gains a `web` service (dashboard, widget, same-origin `/api/` proxy).
`WIDGET_TRUSTED_PROXIES` (IPs/CIDRs, default empty) lets widget per-IP limits use
`X-Forwarded-For` from trusted proxies only. See
[MR-33 report](../docs/MR-33-runtime-ci-hardening.md).

## EXT-01 phase 1 — explicit read-only assistant API tool

One opt-in, revisioned `service_info` HTTPS GET connector per assistant, with
operator-approved hosts, tenant/role checks, bounded public JSON, pinned public-IP
connections and MR-23 audit/budget/idempotency. Requires migration `0018` and
explicit configuration; disabled by default. This phase has no automatic model
tool selection or private customer lookup. See [scope, setup, Postman and checks](../docs/EXT-01-phase-1-read-only-tool.md).

## EXT-01 phase 2 — automatic tool selection in Playground

Opt-in native tool selection can choose the approved public service-info reader,
execute it once and summarize its result; otherwise it uses existing RAG. Requires
migration `0019`, operator `READ_TOOL_AUTOMATIC_ENABLED=true` and owner/admin tool
approval with `automatic: true`. API evidence is distinct from KB citations and
persists in the owned conversation. External/widget permissions are unchanged.
See [limits, provider support, setup and verification](../docs/EXT-01-phase-2-automatic-read-tool.md).
