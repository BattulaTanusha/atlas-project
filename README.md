# Atlas Copilot

Atlas Copilot is an evolving enterprise support-and-knowledge copilot project.
The first increment establishes a reproducible Python package and quality
checks; features such as retrieval, agents, and an API will be added in later
increments.

## Architecture

The `src` layout keeps application code separate from tests and gives upcoming
capabilities clear homes:

```text
src/atlas/
├── agents/     # Future agent workflows
├── api/        # Future service/API layer
├── ingest/     # Support-log ingestion and triage
├── models/     # Domain models and interfaces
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

The package also contains support-log generation and triage, and
`atlas.models` contains validated ticket, document, answer, and agent-run
models, plus the ticket-store protocol and in-memory implementation.
`atlas.api` provides an async FastAPI service for bounded, retrying ingestion,
health checks, and browsing the in-memory corpus.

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
