# mini-RAG

A **Retrieval-Augmented Generation (RAG)** API that answers questions based on your own documents.

Upload documents, the service splits them into chunks, stores their embeddings in a vector database, and when you ask a question it retrieves the most relevant chunks and sends them to an LLM to generate a grounded answer.

> 🚧 **Status: work in progress.** The project is being built step by step, moving from a simple API to a production-ready service. See the [Roadmap](#roadmap) for what's done and what's next.

---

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

1. **Ingest:** upload a document (PDF / TXT).
2. **Process:** split it into chunks and generate embeddings.
3. **Store:** save the vectors and metadata in a vector database.
4. **Retrieve:** find the chunks most similar to the user's question.
5. **Generate:** send the question and retrieved context to an LLM to produce the answer.

## Tech stack

| Layer | Technology |
|---|---|
| Language | Python 3.8+ |
| API | FastAPI, Uvicorn |
| Configuration | python-dotenv (`.env`) |
| Planned | Vector database, LLM providers (OpenAI / local models), Docker |

## Project structure

```
mini-rag-project/
├── main.py            # FastAPI app entry point
├── routes/
│   ├── __init__.py
│   └── base.py        # Base routes (/api/v1/welcome)
├── requirements.txt
└── README.md
```

## Getting started

### 1. Clone the repo

```bash
git clone https://github.com/Mohammed-Rashed/mini-rag-project.git
cd mini-rag-project
```

### 2. Create a virtual environment

```bash
python -m venv venv
source venv/bin/activate      # On Windows: venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Create a `.env` file in the project root:

```env
APP_NAME=mini-rag-project
APP_VERSION=0.1.0
```

### 5. Run the server

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 5000
```

Open the interactive API docs at **http://localhost:5000/docs**.

## API

| Method | Endpoint | Description | Status |
|---|---|---|---|
| `GET` | `/api/v1/welcome` | Returns the app name, version and a welcome message | ✅ |
| `POST` | `/api/v1/data/upload` | Upload a document | ⬜ Planned |
| `POST` | `/api/v1/data/process` | Split a document into chunks | ⬜ Planned |
