"""Safe metadata for tracing Atlas RAG executions."""

import os

from langchain_core.runnables import RunnableConfig

from atlas.observability import current_run_ids
from atlas.prompts import prompt


def chat_trace_config() -> RunnableConfig:
    """Return non-sensitive trace metadata without conversation contents."""
    _, prompt_id = prompt("ask", question="", context="")
    correlation_id, run_id = current_run_ids()
    return {
        "run_name": "atlas_ask",
        "tags": ["atlas", "rag-v2"],
        "metadata": {
            "prompt_id": prompt_id,
            "environment": os.getenv("ATLAS_ENVIRONMENT", "development"),
            "correlation_id": correlation_id,
            "run_id": run_id,
        },
    }
