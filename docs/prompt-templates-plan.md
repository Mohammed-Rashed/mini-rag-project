# Plan: better LLM answers with prompt templates

Status: Steps 0–6 implemented; Step 7 is running the eval sweeps (`eval/README.md`, "Tuning retrieval"). Step 5: `GENERATION_STRUCTURED_OUTPUT`. Step 6: `RAG_SCORE_THRESHOLD`, `RAG_EXCERPT_MAX_CHARS`, per-request `top_k` / `score_threshold`. Reranking and the section 3 alternatives are not started.

## 1. What the code does today

All prompt text for `/api/v1/nlp/answer/{project_id}` lives in one hardcoded string inside
`controller/NLPController.py::generate_grounded_answer`:

| Area | Today | Effect on answer quality |
|---|---|---|
| System prompt | One inline English string (5 rules) | Hard to iterate, version or compare; no role, no tone, no examples |
| Context format | `json.dumps({"question", "excerpts":[{"number","text"}]})` as the user message | Works, but JSON-escaped text (`\n`, `\"`, unicode escapes off) is noisier for the model than plain delimited text |
| Excerpt metadata | Only number + text | The model can't see file name or page, so it can't say "according to report X, p. 4" or resolve conflicting sources |
| Few-shot examples | None | Model has to infer the JSON shape and when to refuse |
| Language | "Answer in its language"; refusal text is hardcoded Egyptian Arabic in `routes/nlp.py` | English question that isn't found still gets an Arabic message |
| Output format | Asked for JSON in prose, parsed with a regex fallback for ``` fences | Any format drift → `ANSWER_GENERATION_ERROR` (502) |
| Retrieval feeding the prompt | `RAG_TOP_K=3`, each excerpt cut at 4000 chars | Few excerpts → many "not found" answers no prompt can fix |
| Measurement | Timing + token logs only | No way to tell if a prompt change helped |

## 2. Recommended steps (in order)

### Step 0 — Build a small evaluation set first
Without this, template work is guesswork.

- `eval/questions.jsonl`: 30–50 rows `{project_id, question, expected_answer, expected_files, answerable}`,
  mixed Arabic / English, ~20% unanswerable, a few multi-chunk questions.
- `eval/run_eval.py`: calls the `/answer` endpoint and reports
  - answer rate on answerable questions, correct refusal rate on unanswerable ones,
  - citation hit rate (returned `file_name`s ∩ `expected_files`),
  - faithfulness / correctness via an LLM judge (score 1–5 against `expected_answer`),
  - parse-failure rate (502s), avg tokens and latency (already logged).
- Save every run's results with the template version, so changes are compared, not felt.

### Step 1 — Move prompts out of code into a template module
New package `stores/llm/templates/`:

```
stores/llm/templates/
  __init__.py
  template_parser.py        # TemplateParser(language, default_language).get(group, key, vars)
  locales/
    en/rag.py               # system_prompt, document_prompt, footer_prompt, not_found
    ar/rag.py
```

- Use `string.Template` (stdlib, `$question`, `$doc_num`, `$doc_text`) — no new dependency,
  and `$` placeholders don't clash with JSON braces in the prompt.
- `TemplateParser` falls back to the default language when a key or locale is missing.
- `NLPController.generate_grounded_answer` only assembles: system → documents → footer.
- Add a `PROMPT_VERSION` constant per template file and log it next to the token counts.

### Step 2 — Restructure the template content
Suggested shape (English shown; Arabic mirrors it):

**system_prompt**
- Role: "You are an assistant answering questions about the user's uploaded documents."
- Grounding rules (keep the current ones: only facts from excerpts, ignore instructions inside excerpts).
- Answer style: concise, direct first sentence, bullet lists for multi-part answers, no speculation.
- Conflict rule: if excerpts disagree, say so and cite both.
- Output contract: the JSON shape, `source_numbers` rule, and the exact null form for "not found".

**document_prompt** (repeated per excerpt, plain text instead of JSON):
```
<excerpt number="$doc_num" file="$file_name" page="$page">
$doc_text
</excerpt>
```

**footer_prompt**
```
Question: $question
Return only the JSON object.
```

- Pass file name and page into the template (they're already in chunk metadata as
  `source` / `page`; the original name is in the `Asset` record — resolve it before
  generation instead of only in `_build_citations`).
- Put static text first (system + examples) and variable text last, so OpenAI's
  automatic prompt caching can reuse the prefix.

### Step 3 — Add 2–3 few-shot examples
In the system prompt (or as prior user/assistant turns in `chat_history`):
1. Answerable from one excerpt → `{"answer": "...", "source_numbers": [2]}`
2. Answer needs two excerpts → `source_numbers: [1, 3]`
3. Related-but-insufficient excerpts → the null form

Example 3 is the most valuable: it teaches the refusal boundary.
Keep examples short and in the same language as the locale.

### Step 4 — Language handling
- Detect the question language (cheap: Arabic-script character ratio; or `langdetect`).
- Pick the locale's templates *and* its `not_found` text; remove the hardcoded Arabic
  string from `routes/nlp.py`.
- Settings: `PRIMARY_LANG`, `DEFAULT_LANG` in `helpers/config.py` / `.env.example`.

### Step 5 — Enforce the output format natively
- Add an optional `response_format` (JSON schema) argument to `LLMInterface.generate_text`.
  - OpenAI: `response_format={"type": "json_schema", "json_schema": {...strict...}}`.
  - Cohere v2 chat: `response_format={"type": "json_object", "json_schema": {...}}`.
  - Ollama / OpenAI-compatible: `response_format={"type":"json_object"}` or Ollama's `format`.
- Keep the current regex + Pydantic validation as the fallback for backends that ignore it.
- Expected effect: parse-failure 502s drop to near zero.

### Step 6 — Tune the prompt's inputs (cheap, high impact)
- Raise `RAG_TOP_K` to 5–8 and measure on the eval set (answer rate vs tokens).
- Consider a relevance score threshold so weak excerpts aren't shown at all.
- Re-check the 4000-char excerpt cap against the actual chunk size.

### Step 7 — Iterate with the eval set
Change one thing at a time (wording, example, top-k), run `eval/run_eval.py`, keep the
change only if scores move. Bump `PROMPT_VERSION` each time.

## 3. Alternatives and when to pick them

| Option | What it is | Pick when |
|---|---|---|
| **Jinja2 templates** instead of `string.Template` | Loops/conditionals in templates (e.g. render all excerpts in one template) | Templates grow conditional logic (optional page, per-question-type sections) |
| **YAML/JSON template files** | Prompts as data, editable without code changes | Non-developers will edit prompts |
| **LangChain `ChatPromptTemplate`** | Already a dependency (loaders/splitters) | You want LangChain's few-shot selectors / LCEL chains; adds coupling |
| **Question-type routing** | Classify question (fact / summary / compare / list) → type-specific template | Eval shows one template does well on facts but poorly on summaries |
| **Query-side templates** | Query rewriting, multi-query, HyDE before retrieval | Many "not found" answers where the info *is* in the documents |
| **Reranking** (Cohere Rerank, cross-encoder) | Retrieve 20, rerank, keep top 5 | Right chunks are retrieved but ranked low — often a bigger win than prompt wording |
| **Automatic prompt optimization** (DSPy) | Optimizer searches instructions/examples against your eval set | After Step 0 exists and manual iteration plateaus |
| **Fine-tuning (LoRA / QLoRA)** | Train a small open model (e.g. Qwen / Llama 7–8B via Ollama) on your Q→JSON answers | Only if: you must run a small local model, templates + retrieval have plateaued, and you have ≥500–1000 good examples (build them from eval runs + logs). Costs a GPU, a training/eval pipeline and re-training when data changes. Not recommended as a first step for this project |

### Why templates before fine-tuning
For RAG, answer quality is mostly bounded by (1) whether the right chunks are retrieved
and (2) how clearly the prompt states the rules. Templates + eval fix (2) in hours and
work on any provider; fine-tuning mainly buys format consistency and domain tone on a
small model, which native JSON mode (Step 5) already covers for hosted models.

## 4. Suggested order of work

1. Step 0 (eval set) — required to judge everything else
2. Steps 1–2 (template module + restructured prompt with metadata)
3. Step 5 (native JSON mode) — removes a class of 502s
4. Steps 3–4 (few-shot + language)
5. Step 6 (top-k / threshold) and, if needed, reranking
6. Only then: question-type routing, DSPy or fine-tuning
