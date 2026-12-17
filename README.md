# Atlas Copilot

Atlas Copilot is an evolving enterprise support-and-knowledge copilot project.
It provides validated support-ticket ingestion, triage, a bounded LLM-powered
ticket summarizer, and an API for ingestion and corpus browsing.

## Architecture

The `src` layout keeps application code separate from tests and gives upcoming
capabilities clear homes:

```text
src/atlas/
├── agents/     # Future agent workflows
├── api/        # FastAPI application and routes
├── chains/     # Named LCEL RAG and independent A13 pipelines
├── ingest/     # Support-log ingestion and triage
├── llm/        # Provider-independent model calls and structured output
├── models/     # Domain models and interfaces
├── prompts/    # Versioned prompt templates
├── rag/        # Chroma retrieval, hybrid search, reranking and evaluation
└── cli.py      # Command-line entry point
eval/           # Labeled dev/held-out RAG dataset and evaluation runner
reports/        # Machine-readable and Markdown evaluation results
tests/          # Automated tests, organized by capability
```

Currently, `atlas.ingest` contains Markdown, CSV, and paginated REST loaders
that validate input with Pydantic, normalize records into `CorpusRecord`, and
report rejected rows, duplicate IDs, retry counts, and incomplete API pages.
Ticket records are also validated against the `Ticket` domain model, and
Markdown sections against `Document`. REST failures are retried with bounded
backoff and `Retry-After` support; non-retryable HTTP errors fail explicitly.
API URL, optional bearer token, timeout/retry limits, and the maximum reject
rate are read from `ATLAS_*` environment variables via `IngestSettings`.
The `.env` files are ignored by Git; do not commit credentials. Copy
`.env.example` to `.env` and add deployment credentials locally.

```powershell
Copy-Item .env.example .env
```

For model-backed endpoints, configure `OPENAI_API_KEY` (or its
`ATLAS_LLM_API_KEY` alias) and `ATLAS_BEARER_TOKEN`. `ATLAS_LLM_MODEL` and
`ATLAS_LLM_BASE_URL` select the model and compatible provider. Retrieval,
history, tracing, and deployment settings are listed in `.env.example`;
important controls include `ATLAS_RAG_VERSION`, `ATLAS_CONVERSATION_DB`,
`ATLAS_HISTORY_TOKEN_BUDGET`, `LANGSMITH_TRACING`, and `LANGSMITH_PROJECT`.

### Grounded questions

Build the local Chroma index from the Week 1 Markdown knowledge base and ticket
CSV before asking questions:

```powershell
uv sync --group dev
uv run python -m atlas.rag.ingest
```

The first run downloads `all-MiniLM-L6-v2`. Re-run indexing after changing the
local corpus; it replaces changed chunks and removes stale ones from the Atlas
collection. `--kb`, `--tickets`, and `--store` select different paths;
`ATLAS_CHROMA_PATH` changes the default store path for both the command and API.
The command indexes these local sources, not records received through `/ingest`.

Set `ATLAS_BEARER_TOKEN` and `OPENAI_API_KEY`, then start the API and web app as
described below. The chat panel creates an authenticated server-side session
with `POST /chat/session`, then streams the current message to
`POST /chat/stream` using its `session_id`. Conversation history is loaded from
SQLite on the server and is never supplied by the browser. The history database
is configured by `ATLAS_CONVERSATION_DB`; its approximate token budget defaults
to 1500 and can be changed with `ATLAS_HISTORY_TOKEN_BUDGET`. The chat emits
`status`, `sources`, `token`, `done`, and `error` SSE events. The synchronous
`POST /ask` API remains available with its existing request and response
contract.

The streaming endpoint displays numbered citations with retrieved source text.
It accepts optional `owner`, `category`, and `document_id` constraints. It
excludes Markdown articles with front matter
`status: archived`. The shared bearer token does not establish a user or team.
Session identity is derived from a SHA-256 fingerprint of the presented bearer
token; clients sharing one token therefore share the same session namespace.
Use distinct bearer tokens when separate session histories are required.
For owner-restricted retrieval, configure distinct bearer tokens and their
allowed owner values in
`ATLAS_RAG_TOKEN_OWNER_SCOPES` as a JSON object, for example
`{"<it-ops-token>":["it-ops"],"<finance-token>":["finance"]}`. A scoped token
is constrained to its configured owners even when the caller omits `owner`;
requesting another owner returns `403`. Store real token values as deployment
secrets. This is owner-level retrieval enforcement, not a general identity or
authorization system; category filters remain retrieval constraints, and the
shared token remains unrestricted. Do not treat it as complete ACL enforcement
for restricted documents.

The default SQLite history store is suitable for the single API instance in
the supplied Compose deployment. Compose mounts a named volume at `/app/state`
so conversation history survives API container replacement without hiding the
sample corpus under `/app/data`. Do not scale this API to multiple instances
with local SQLite; use a shared database service such as PostgreSQL before
deploying multiple replicas. SQLite on a network/shared filesystem is not a
safe substitute for a database designed for concurrent replicas.

Retrieval uses `ATLAS_RAG_VERSION=v2` by default. Set it to `v1` to compare the
dense-only baseline. Version 2 fuses dense and BM25 rankings, reranks up to
`ATLAS_RAG_CANDIDATES` candidates (default `20`) with the local
`cross-encoder/ms-marco-MiniLM-L-6-v2` model, and rewrites follow-up questions
from recent conversation history. `ATLAS_RAG_TOP_N` controls the final context
size (default `4`), and `ATLAS_RAG_RERANKER_MODEL` selects another compatible
Sentence Transformers cross-encoder. The first v2 request downloads the
reranker model if it is not cached locally.
When both local models are cached, set `HF_HUB_OFFLINE=1` and
`TRANSFORMERS_OFFLINE=1` to prevent Hub checks and keep retrieval offline. Leave
these unset when the models still need to be downloaded.

Chat backend INFO logs include an opaque request ID and elapsed timings for
history loading, embedding, dense Chroma search, BM25, reranking, source
emission, answer generation, first token, and completion. They do not include
the question, answer, bearer token, or API keys. The first query may be slower
while the local embedding and reranker models initialize.

### RAG evaluation

The fixed 40-case evaluation set is in `eval/atlas_rag.jsonl` (30 dev, 10
held-out), labeled against this repository's current knowledge base and ticket
CSV. It covers KB questions, ticket-ID and metadata lookups, follow-ups,
metadata filters, and supported/unsupported questions. Index the corpus before
running retrieval evaluation.

```powershell
uv run python eval/run_eval.py --split dev --mode quick
uv run python eval/run_eval.py --split dev --mode smoke --smoke-cases 2 --approve-live-llm
uv run python eval/run_eval.py --split dev --mode full --approve-live-llm
uv run python eval/run_eval.py --split heldout --mode heldout --approve-live-llm
```

Quick mode is the development default: it evaluates the first five dev cases
across all four retrieval variants using deterministic retrieval metrics only
(no LLM calls). Full and held-out modes require the explicit
`--approve-live-llm` flag. Smoke mode is a live integration check limited to
one or two dev cases across the same four variants and also requires approval.
It writes a separate `rag-dev-smoke` report. The live modes measure `v1` (dense), `hybrid` (RRF), `rerank`
(hybrid plus cross-encoder), and full `v2` (rerank plus history rewrite) on
identical cases. Reports include run timestamps, configuration, failures,
retrieval metrics, judged faithfulness and answer relevance, refusal accuracy,
and latency. Context precision is Average Precision (AP).

The answer model remains configured by `ATLAS_LLM_MODEL`. The evaluation judge
defaults to `gpt-4o-mini`; override it with `ATLAS_RAG_JUDGE_MODEL`. Judgment
results are cached by question, answer, contexts, judge configuration, and
prompt version. Set `ATLAS_RAG_EVAL_CACHE_ENABLED=false` to disable the cache,
or `ATLAS_RAG_EVAL_CACHE` to select its path. Judge timeout, output limit, and
transient retry limit can be set with `ATLAS_RAG_EVAL_TIMEOUT_SECONDS`,
`ATLAS_RAG_EVAL_MAX_OUTPUT_TOKENS`, and `ATLAS_RAG_EVAL_MAX_RETRIES`.

Tune only against dev, then run the held-out mode for the final report. The set
is a small regression fixture, not a substitute for representative production
questions.

Version 1 refuses when the top cosine score is below `0.30`. Version 2 has no
separate calibrated relevance threshold yet; it relies on the grounded answer
contract to refuse when evidence is insufficient. Both versions refuse when
citations are missing or invalid. Citation numbering is checked, but whether a
passage supports every claim is measured only by the optional evaluation judge.
Calibrate refusal behavior against representative questions before production.

The `POST /summarize` endpoint accepts ticket text or an ingested
`document_id` and returns a schema-validated severity, category, entities, and
summary. It retries invalid model output at most three times, applies a
30-second request timeout, enforces a per-request USD 0.50 estimated cost cap,
and appends token, cost, latency, attempt, and outcome telemetry to
`data/telemetry.jsonl`. The telemetry file is ignored by Git and excludes
ticket text and credentials. Configure `OPENAI_API_KEY`; optional
`ATLAS_LLM_MODEL`, `ATLAS_LLM_BASE_URL`, `ATLAS_LLM_TIMEOUT_SECONDS`,
`ATLAS_LLM_COST_CAP_USD`, `ATLAS_LLM_MAX_OUTPUT_TOKENS`, and
`ATLAS_LLM_MAX_ATTEMPTS` settings are also supported. Cost estimates use the
model price table in `atlas.llm.cost`; update it for models with different
pricing before using them.
When `data/tickets.csv` exists, the default app loads its valid rows as sample
documents (`ticket:<id>`); CSV titles and ticket metadata are included in the
summary prompt. This sample loading is optional and does not replace `/ingest`.

The package also contains support-log generation and triage, and
`atlas.models` contains validated ticket, document, answer, and agent-run
models, plus the ticket-store protocol and in-memory implementation.
`atlas.api` provides an async FastAPI service for bounded, retrying ingestion,
health checks, browsing the in-memory corpus, and ticket summarization.

### Independent A13 pipeline

`atlas.chains.pipeline.build_pipeline(llm, classify, retriever)` implements
the notebook's separate four-stage assignment: `1_normalise` cleans the
question, `2_classify` invokes a supplied structured classifier returning
`kb`, `chat`, or `other`, `3_route` selects grounded retrieval/generation,
chat generation, or a fixed refusal, and `4_text` applies `StrOutputParser`
as the final step on all branches. The `other` branch returns the fixed refusal
as an `AIMessage` to the parser. The module does not reuse or alter the
production RAG chain.

Build the structured classifier from the existing configured rewrite model
with `build_classifier(models.rewrite)`, then pass it to
`build_pipeline(models.answer, classifier, retriever)`. The pipeline still
accepts any injected classifier runnable, which keeps deterministic test
classifiers straightforward. Invoke with `{"question": "..."}`; the result is
a string and both sync and async streaming are supported. The deterministic
fake-model/retriever tests run with the full suite or separately:

```powershell
uv run pytest tests/chains/test_a13_pipeline.py
```

### Versioned prompts and regression checks

Prompts live under `src/atlas/prompts/templates/<task>/<version>.j2`. The
`atlas.prompts` loader renders templates with strict undefined-variable checks
and returns a prompt ID containing the task, version, and source hash. The
summarize endpoint records that ID in telemetry; streaming chat returns it in
the `X-Atlas-Prompt-ID` response header. Golden cases for summarization and
knowledge Q&A are kept in separate dev and held-out splits under
`src/atlas/prompts/golden/`.

The normal `uv run pytest` suite exercises the regression scorer against both
golden sets with a local fake model. To score a version against held-out cases
with the configured model and write a report under `reports/`, run:

```powershell
uv run python -m atlas.prompts.regression summarize v1 heldout
uv run python -m atlas.prompts.regression qa v1 heldout
```

These live checks make model calls and incur provider cost. Use the `dev`
split while tuning; reserve `heldout` for the final comparison.

## Requirements and setup

- Python 3.13 (the selected version is recorded in `.python-version`)
- [uv](https://docs.astral.sh/uv/)

From the repository root, install the locked application and development
dependencies:

```powershell
uv sync --locked --group dev
```

`uv.lock` pins the resolved dependency versions so contributors can reproduce
the environment with the same command.

## Web clients

The React client in `web/` contains the Day 7 Ask Atlas dashboard, now connected
to the FastAPI service with a generated OpenAPI TypeScript contract, TanStack
Query document caching, and a cancellable SSE chat panel. The separate
`frontend/` folder remains a small playground for React state and form exercises.

Start the API in one terminal from the repository root:

```powershell
uv run uvicorn atlas.api.app:app --reload --host 127.0.0.1 --port 8000
```

In another terminal:

```powershell
Set-Location web
npm install
npm run dev
```

The API allows local Vite origins by default. Set `ATLAS_CORS_ORIGINS` to a
comma-separated list of exact origins to override them. Vite proxies `/api` to
the API on port 8000. `GET /documents` provides the cached document list,
`POST /ingest` refreshes it from the configured upstream, and
`POST /chat/stream` is the chat panel's grounded streaming endpoint. Obtain a
session with `POST /chat/session`, then send `{ "session_id": "...", "message":
"..." }` to `/chat/stream`; the server verifies bearer-token authentication and
session ownership. Ingestion requires
`ATLAS_API_BASE_URL`; sample CSV documents load at API startup when available.

For a direct grounded question, use `POST /ask` with a bearer token and JSON
such as `{"question":"How do I fix VPN error 619?"}`. Optional owner/category
filters and the existing request/response schema remain supported.

For chat, first call `POST /chat/session` with the bearer token and retain its
returned `session_id`. Then send
`{"session_id":"<returned UUID>","message":"How do I fix VPN error 619?"}`
to `/chat/stream`. The browser does not send history: the API loads
user/session-scoped history from SQLite, trims it, and saves the exchange only
after a validated answer. The stream retains SSE framing and emits `status`,
`sources`, `token`, `done`, and `error` events. Use `curl.exe -N` to inspect
streaming manually.

SQLite is stored at `ATLAS_CONVERSATION_DB` (default
`data/conversation_history.sqlite3`). The supplied Compose configuration
mounts a persistent named volume at `/app/state` to preserve history across
container replacement without masking `/app/data`. This local SQLite
arrangement is for a single API instance; use a shared database service such
as PostgreSQL before deploying multiple replicas.

LangSmith tracing is opt-in. Set `LANGSMITH_TRACING=true`,
`LANGSMITH_API_KEY`, and optionally `LANGSMITH_PROJECT` in the backend
environment to inspect runs in the LangSmith project. Traces include safe
identity/session/prompt/environment metadata and named retrieval, rewrite, and
answer stages. Because enabled traces may contain model inputs and outputs,
use an appropriately access-controlled LangSmith project and avoid sending
sensitive conversations when tracing is enabled.

Run deterministic checks with `uv run pytest`, `uv run ruff check .`,
`uv run ruff format --check .`, and `uv run mypy`. From `web/`, run
`npm test` for frontend tests and `npm run build` for TypeScript checking,
tests, and the production bundle. Validate Compose with
`docker compose config --quiet`. Evaluation and held-out prompt-regression
commands documented above can make live model calls; the normal tests use
fakes and do not call a live model.

Regenerate the frontend contract after changing API routes or schemas with
`npm run gen:api` from `web/` while the API is running. Use `npm run build` for
a TypeScript check and production build, or `npm test` for component and stream
behavior tests. See [web/README.md](web/README.md) for client setup.

## Run

Display the installed project version:

```powershell
uv run atlas --version
```

Generate and triage a sample support log:

```powershell
uv run python -m atlas.ingest.generate_log_file support.log --lines 50000 --seed 7
uv run python -m atlas.ingest.log_triage support.log --top 10
```

Generate the Day 3 data and API plumbing lesson fixtures (standard library
only; writes to `data/` beside the script):

```powershell
uv run python generate_sample_data.py
```

Use `--output-dir` to choose another destination, or `--seed` to change the
random sample values. The generated `data/kb/` and `data/tickets.csv` can be
loaded by the Markdown and CSV ingestion sources. Generated fixtures are
valid by default; pass `--include-invalid-examples` only when demonstrating
ingestion rejection and data-quality reporting.

### Try the streaming demo

Set `OPENAI_API_KEY` or `ATLAS_LLM_API_KEY` in the API process environment, then
start the API and web client using the commands in [web/README.md](web/README.md).
Open the Vite URL (normally `http://localhost:5173/`), enter a prompt in **Ask
Atlas**, and watch the answer and first-token status update. The API key belongs
only in the backend environment; never put it in a `VITE_*` variable or commit
it. The demo uses `fetch` plus SSE because chat is a cancellable JSON `POST`;
the client buffers partial network chunks into complete event frames before
decoding them.

## Quality checks

Run the test suite and Ruff lint gate:

```powershell
uv run pytest
uv run ruff check .
uv run mypy
```

Use the ingestion API from Python:

```python
from pathlib import Path

from atlas.ingest import CsvSource, IngestSettings, MarkdownSource, make_rest_source
from atlas.ingest import run_ingestion

settings = IngestSettings.from_env()
api_source = make_rest_source(settings)
try:
    result = run_ingestion(
        [
            MarkdownSource(Path("data/kb")),
            CsvSource(Path("data/tickets.csv")),
            api_source,
        ],
        max_reject_rate=settings.max_reject_rate,
    )
    print(result.quality_report)
finally:
    api_source.client.close()
```

Set `ATLAS_API_BASE_URL` and, if required by the service, `ATLAS_API_TOKEN`
in your shell before creating the REST source. Other supported settings are
`ATLAS_API_TIMEOUT_SECONDS`, `ATLAS_API_RETRIES`,
`ATLAS_API_RETRY_BASE_SECONDS`, `ATLAS_API_RETRY_CAP_SECONDS`, and
`ATLAS_INGEST_MAX_REJECT_RATE`. The service additionally uses
`ATLAS_INGEST_MAX_CONCURRENCY` (default `5`, maximum `50`) to cap concurrent
upstream requests.

## Run the API service

Configure the upstream REST API, then start the service:

```powershell
$env:ATLAS_API_BASE_URL = "https://support.example.com"
uv run uvicorn atlas.api.app:app --host 0.0.0.0 --port 8000
```

`GET /health` reports service health. `POST /ingest` accepts an optional list
of relative upstream endpoint paths (default `/tickets`) and an optional
`max_reject_rate`; paths cannot select another host. Requests to upstream
endpoints run concurrently up to the configured cap and retry transient
failures with bounded backoff. Successful batches are validated by the
existing ingestion pipeline and stored in memory. A failed quality gate
returns HTTP 409 and does not change the stored corpus. `GET /documents`
returns the stored corpus with `limit` and `offset` pagination.

FastAPI publishes the interactive OpenAPI UI at `/docs` and its JSON schema
at `/openapi.json`.

Summarize a ticket by supplying text:

```powershell
curl.exe -X POST http://localhost:8000/summarize `
  -H "Content-Type: application/json" `
  -d '{"text":"VPN disconnects every ten minutes after the latest update, blocking finance month-end close."}'
```

You can also pass a `document_id` from the ingested corpus instead. The request
must contain exactly one of `text` or `document_id`. Invalid model output
returns HTTP 502, a timed-out model request returns 504, and a request that
would exceed its cost cap is rejected with 429. Use `uv run pytest` to test
these failure paths with a fake model and no API calls.

Build and run the locked production container:

```powershell
docker build -t atlas-copilot .
docker run --rm -p 8000:8000 `
  -e ATLAS_API_BASE_URL="https://support.example.com" atlas-copilot
curl.exe http://localhost:8000/health
```

Ruff checks common Python errors, undefined names, and import ordering. Pytest
discovers tests under `tests/`, includes the `src` package on its import path,
and enforces at least 80% coverage across `atlas`. Mypy runs in strict mode on
`atlas.models` and `atlas.ingest`.
