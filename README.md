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

Currently, `atlas.ingest` contains support-log generation and triage, and
`atlas.models` contains the support-ticket domain model. The API and agent
packages are placeholders. No AI, database, or web service is implemented yet.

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
```

Ruff checks common Python errors, undefined names, and import ordering. Pytest
discovers tests under `tests/` and includes the `src` package on its import path.
