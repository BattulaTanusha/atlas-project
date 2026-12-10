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
├── api/        # Future service/API layer
├── ingest/     # Support-log ingestion and triage
├── models/     # Domain models and interfaces
├── llm/        # Provider-independent model calls and structured output
└── cli.py      # Command-line entry point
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
The `.env` files are ignored by Git; do not commit credentials.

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
`POST /chat/stream` returns named SSE events (`status`, `token`, `done`, and
`error`). The chat UI preserves partial output on stream failure, supports
Stop/Retry, and displays first-token latency. Ingestion requires
`ATLAS_API_BASE_URL`; sample CSV documents load at API startup when available.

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
