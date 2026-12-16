# Bilingual RAG evaluation

Use the app's Python environment with httpx and a running mini-RAG server.
From the repository root, run once with a fresh alphanumeric project ID.

```bash
python eval/run_eval.py --seed --project HarborEval1
```

This uploads four fictional bilingual text files, processes each as one chunk,
indexes them and asks 30 questions. It uses the server's configured providers
and may incur charges. Seeding checks for an existing vector index but cannot
detect unindexed uploads before writing. Use a new project after partial setup.
For repeat runs omit --seed. HarborEval1 is the default project in questions.jsonl.

```bash
python eval/run_eval.py
python eval/run_eval.py --judge-url http://localhost:11434/v1/chat/completions --judge-model qwen3:1.7b
```

The optional judge receives questions, references, answers and cited excerpts.
Set JUDGE_API_KEY in the shell if required. Use --base-url for a different API
server and --questions for another JSONL dataset with the same fields.

Each UTC directory under eval/results contains results.jsonl with individual
responses and summary.json with aggregate scores. Keep the corpus, model,
retrieval settings and judge fixed for comparisons. Bump PROMPT_VERSION in
the active locale after editing it. Use --version baseline for older servers
without version headers. Legacy servers cannot identify parse errors or report
token counts via headers.

- Answer and citation hit rates use all 24 answerable questions. A hit requires
  at least one expected filename. Inspect the saved sources for full coverage
  on the four multi-file questions.
- Refusal rate uses the six unanswerable questions and the answer_not_found signal.
- HTTP 502 includes retrieval and generation failures. Parse failures count only
  responses marked by X-Answer-Error as invalid JSON, schema or citation selection.
- Latency is client round-trip time in milliseconds. Token averages cover only
  responses reporting generation usage. Judge averages use valid 1–5 ratings only.
  Missing averages are null. Errors and mixed versions cause a nonzero exit.

Run the offline checks from src with the app environment active.

```bash
python -m unittest discover -s ../eval -v
```
