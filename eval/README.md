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
retrieval settings and judge fixed for comparisons. Keep both locales on the
same revision when bumping PROMPT_VERSION. A run can mix rag-en-v2 and rag-ar-v2.
Use --version baseline for older servers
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
  Missing averages are null. Errors and mixed revisions cause a nonzero exit.

## Clinic dataset

`eval/datasets/clinic/` is a larger fictional test set: two handbooks
(`files/handbook_en.txt`, `files/handbook_ar.txt`) that split into several chunks
each, and 32 questions in `questions.jsonl`. Each question has a `type`:
`single`, `reasoning` (needs arithmetic), `conflict` (a later fee update
overrides an earlier fee), `cross_lingual` (question and document in different
languages), `multi_file` and `unanswerable` (near misses with no answer). The
summary's `by_type` shows the share of each type answered as expected.

Seed once into a fresh project, then repeat runs without `--seed`:

```powershell
python eval/run_eval.py --seed --questions eval/datasets/clinic/questions.jsonl --fixtures eval/datasets/clinic/files
python eval/run_eval.py --questions eval/datasets/clinic/questions.jsonl --top-k 5
```

`--chunk-size` and `--chunk-overlap` (defaults 1200 and 0) set how `--seed`
splits the files. To try another chunk size, seed a new project with
`--project <NewId>`. To make your own dataset, copy the folder layout:
`files/*.txt` plus a `questions.jsonl` with one project ID.

You can also upload the two handbooks through `/docs` and ask the questions by hand.

## Tuning retrieval

`--top-k` and `--score-threshold` override the server's `RAG_TOP_K` and
`RAG_SCORE_THRESHOLD` per request, so one server can be swept without restarts.
Each summary lists `retrieval_settings`, `avg_excerpts_used` and
`structured_output_rate`. Compare runs on answer rate, refusal rate, citation hit
rate and avg_tokens. Pick a threshold by looking at the `score` of sources in
results.jsonl for answerable vs unanswerable questions.

```powershell
foreach ($k in 3, 5, 8) { python eval/run_eval.py --top-k $k }
foreach ($t in 0.2, 0.3, 0.4) { python eval/run_eval.py --top-k 5 --score-threshold $t }
```

Change one thing per run (prompt wording, an example, top-k, threshold), keep it
only if the scores improve, and bump PROMPT_VERSION in both locales for prompt edits.

Run the offline checks from src with the app environment active.

```bash
python -m unittest discover -s ../eval -v
```
