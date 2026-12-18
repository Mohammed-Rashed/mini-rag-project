# mini-RAG

Upload a PDF or UTF-8 text file, search its contents, and ask questions with source citations. This FastAPI service groups documents by project so you can query each collection separately.

The API saves uploads on disk, splits them into overlapping text chunks with LangChain, and stores the chunks in MongoDB. Indexing embeds the chunks in Qdrant. When you ask a question, the API retrieves relevant excerpts and sends them to the generation model along with your question.

## Run locally

Start in the repository root with Python 3.11, Docker Compose, and an OpenAI API key for the default configuration. Docker runs MongoDB. The API runs in your Python environment and uses embedded Qdrant by default.

For PostgreSQL development and readiness checks, follow the [optional pgvector setup](src/README.md#optional-postgresql-and-pgvector). The upload, indexing and answer routes continue to use MongoDB and Qdrant.

### 1. Create the configuration files and virtual environment

Skip either copy command if you already have the corresponding `.env` file.

**PowerShell**

```powershell
Copy-Item docker/.env.example docker/.env
Copy-Item src/.env.example src/.env
python -m venv src/.venv
& ./src/.venv/Scripts/Activate.ps1
```

**Bash**

```bash
cp docker/.env.example docker/.env
cp src/.env.example src/.env
python3.11 -m venv src/.venv
source src/.venv/bin/activate
```

### 2. Configure MongoDB and the models

- In `docker/.env`, set `MONGO_INITDB_ROOT_USERNAME` and `MONGO_INITDB_ROOT_PASSWORD` before starting MongoDB for the first time.
- In `src/.env`, replace the placeholders in `MONGO_URL=mongodb://<username>:<password>@localhost:27007` with the same credentials. Percent-encode reserved characters in the URL.
- Set `OPENAI_API_KEY` in `src/.env`. The [app template](src/.env.example) selects `text-embedding-3-small` for embeddings and `gpt-4o-mini` for answers.

With these defaults, OpenAI receives document chunks and queries for embedding, plus questions and retrieved excerpts for generation. Provider charges may apply. For Cohere, OpenAI-compatible servers, Grok generation, or a remote Qdrant instance, see the [configuration guide](src/README.md#5-configure-the-app).

### 3. Start the services

```sh
docker compose -f docker/docker-compose.yml up -d
cd src
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload --port 5000
```

Run Uvicorn from `src/` so the app can find its `.env` and resolve upload paths. Open [Swagger UI](http://localhost:5000/docs) to try every route or check the [welcome endpoint](http://localhost:5000/api/v1/welcome) for the app name and version.

## Ask your first question

In a second Bash terminal, run these commands in order. The first request creates project `demo1` and uploads a short policy directly from standard input. Use a fresh alphanumeric project ID if you already have a project with that name.

```bash
api=http://localhost:5000/api/v1
project=demo1

printf '%s\n' 'Customers can request a refund within 30 days of purchase.' |
  curl -sS "$api/data/upload/$project" -F 'file=@-;filename=policy.txt;type=text/plain'

curl -sS "$api/data/process/$project" -H 'Content-Type: application/json' -d '{}'
curl -sS "$api/nlp/index/push/$project" -H 'Content-Type: application/json' -d '{}'
curl -sS "$api/nlp/answer/$project" -H 'Content-Type: application/json' \
  -d '{"question":"How long do customers have to request a refund?"}'
```

Look for `answer_generated`, an answer mentioning **30 days**, and a `sources` entry quoting `policy.txt`. PDF citations also include a one-based page number when available. If the excerpts are insufficient, the API returns `answer_not_found` with an empty `sources` list.

## API reference

All paths below use the prefix `/api/v1`. Keep the same project ID in the URL throughout the workflow.

| Method | Path | Input or result |
| --- | --- | --- |
| GET | `/welcome` | App name and version |
| POST | `/data/upload/{project_id}` | Multipart field `file`. Returns a `file_id` for processing one file |
| POST | `/data/process/{project_id}` | `{}` processes all uploads. Use `{"file_id":"<file_id>"}` for one |
| POST | `/nlp/index/push/{project_id}` | `{}` embeds stored chunks. Compare `inserted_items_count` with `total_chunks` |
| GET | `/nlp/index/info/{project_id}` | Qdrant collection details |
| POST | `/nlp/index/search/{project_id}` | `{"text":"refund period","limit":3}` returns ranked excerpts without generating an answer |
| POST | `/nlp/answer/{project_id}` | `{"question":"What is the refund period?"}` returns an answer and sources |

**Reprocessing adds chunks by default.** To rebuild a project from all uploads, send `{"do_reset":1}` to processing, verify the processed file count and `failed_files`, then send the same body to index push. Processing clears all MongoDB chunks for the project, even if you specify one file. Index push clears the project's Qdrant collection before embedding.

See the [detailed guide](src/README.md) for the project layout, request options, MongoDB collections, and roadmap.
