# mini-RAG

A **Retrieval-Augmented Generation (RAG)** API that answers questions using your own documents.

You upload documents to a project. The service splits them into chunks and stores them. Later it will embed the chunks in a vector database, and when you ask a question it will retrieve the most relevant chunks and send them to an LLM to generate a grounded answer.

> 🚧 **Status: work in progress.** The project is built step by step, from a simple API toward a production-ready service. Upload and chunking work today, and an LLM provider layer (OpenAI and Cohere) is in place for generation and embeddings. Storing embeddings, retrieval and answer endpoints are next. See the [Roadmap](#roadmap).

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
3. **Embed & store:** generate embeddings (provider ready ✅) and save them in a vector database (⬜).
4. **Retrieve:** find the chunks most similar to the user's question. ⬜
5. **Generate:** send the question and retrieved context to an LLM to produce the answer (provider ready ✅, endpoint ⬜).

## Tech stack

| Layer | Technology |
|---|---|
| Language | Python 3.8+ |
| API | FastAPI, Uvicorn |
| Configuration | pydantic-settings (`.env`) |
| Document loading & chunking | LangChain (`PyMuPDFLoader`, `TextLoader`, `RecursiveCharacterTextSplitter`), PyMuPDF |
| Database | MongoDB 8 (Docker), Motor (async driver) |
| File storage | Local disk (`assets/files/projects/<project_id>/`), aiofiles |
| LLM & embeddings | `openai` SDK (OpenAI and OpenAI-compatible servers), `cohere` SDK (v2 client) |
| Planned | Vector database |

## Project structure

```
mini-rag-project/
├── docker/
│   ├── docker-compose.yml     # MongoDB service
│   └── .env.example           # MongoDB root credentials template
└── src/
    ├── main.py                # FastAPI app; MongoDB connection and LLM clients on startup
    ├── requirements.txt
    ├── .env.example           # App settings template
    ├── helpers/
    │   └── config.py          # Settings loaded from .env
    ├── routes/
    │   ├── base.py            # GET  /api/v1/welcome
    │   ├── data.py            # POST /api/v1/data/upload, /process
    │   └── schemes/data.py    # Request bodies (ProcessRequest)
    ├── controller/
    │   ├── BaseController.py
    │   ├── DataController.py      # File type/size validation
    │   ├── ProjectController.py   # Saving files to project folders
    │   └── ProcessController.py   # Loading files and splitting into chunks
    ├── models/
    │   ├── ProjectModel.py    # projects collection
    │   ├── ChunkModel.py      # chunks collection
    │   ├── AssetModel.py      # assets collection (uploaded files per project)
    │   ├── db_schemes/        # Pydantic schemas: Project, DataChunk, Asset
    │   └── enums/             # Response signals, collection names, file types
    ├── stores/llm/
    │   ├── LLMInterface.py        # Abstract provider: generate_text, embed_text, construct_prompt
    │   ├── LLMEnums.py            # Backends, chat roles, document types
    │   ├── LLMProviderFactory.py  # Builds a provider from settings
    │   └── providers/
    │       ├── OpenAiProvider.py  # OpenAI / OpenAI-compatible servers
    │       └── CoHereProvider.py  # Cohere v2
    └── assets/files/          # Uploaded files (git-ignored)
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
GENERATION_BACKEND="OPENAI"                     # OPENAI or COHERE
EMBEDDING_BACKEND="OPENAI"                      # OPENAI or COHERE
# OPENAI_API_URL="http://localhost:11434/v1"    # only for OpenAI-compatible servers (Ollama, LM Studio)
COHERE_API_KEY="..."                            # required when a backend is COHERE
GENERATION_MODEL_ID="gpt-4o-mini"               # Cohere: "command-r-plus-08-2024"
EMBEDDING_MODEL_ID="text-embedding-3-small"     # Cohere: "embed-multilingual-v3.0"
EMBEDDING_MODEL_SIZE=1536                       # leave unset for Cohere v3 embed models
INPUT_DEFAULT_MAX_CHARACTERS=1000
GENERATION_DEFAULT_MAX_TOKENS=1000
GENERATION_DEFAULT_TEMPERATURE=0.1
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
| `GENERATION_BACKEND`, `EMBEDDING_BACKEND` | Provider for text generation and for embeddings: `OPENAI` or `COHERE` (can differ) |
| `OPENAI_API_URL` | Optional base URL for an OpenAI-compatible server; leave unset for OpenAI |
| `COHERE_API_KEY` | Cohere API key; startup fails if a backend is `COHERE` and this is missing |
| `GENERATION_MODEL_ID`, `EMBEDDING_MODEL_ID` | Model names for the chosen backends |
| `EMBEDDING_MODEL_SIZE` | Optional vector size. Sent only when set; OpenAI `text-embedding-3-*` and Cohere `embed-v4` accept it, Cohere v3 models don't |
| `INPUT_DEFAULT_MAX_CHARACTERS` | Prompts are cut to this many characters before sending |
| `GENERATION_DEFAULT_MAX_TOKENS`, `GENERATION_DEFAULT_TEMPERATURE` | Defaults for generated answers |

On startup the app creates `app.generation_client` and `app.embedding_client` from these settings. If a client can't be built (unknown backend, missing Cohere key), the server stops with an error naming the backend.

> **Python 3.8:** `requirements.txt` pins `tokenizers==0.19.1` (a Cohere dependency) because newer versions have no Python 3.8 build and need Rust to compile. On Python 3.10+ you can drop that pin.

### 6. Run the server

Run it from the `src/` folder, because the app reads `.env` and writes to `assets/files/` relative to the current directory:

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 5000
```

Open the interactive API docs at **http://localhost:5000/docs**.

## API

| Method | Endpoint | Description | Status |
|---|---|---|---|
| `GET` | `/api/v1/welcome` | Returns the app name, version and a welcome message | ✅ |
| `POST` | `/api/v1/data/upload/{project_id}` | Upload a PDF or TXT file to a project | ✅ |
| `POST` | `/api/v1/data/process/{project_id}` | Split an uploaded file into chunks and store them in MongoDB | ✅ |
| — | Embedding / indexing endpoint | Push chunks into a vector database | ⬜ Planned |
| — | Search / answer endpoint | Retrieve relevant chunks and generate an answer | ⬜ Planned |

### Example usage

`project_id` must be alphanumeric. A project is created automatically the first time you use its ID.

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
- [ ] Generate embeddings for stored chunks (indexing endpoint)
- [ ] Store and search vectors in a vector database
- [ ] Question-answering endpoint (retrieve + LLM generation)
- [ ] Support more document formats
- [ ] Dockerize the API service alongside MongoDB
- [ ] Tests, logging and deployment
