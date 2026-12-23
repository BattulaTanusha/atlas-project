# Phase 4 Observability

Atlas creates an OpenTelemetry request span for HTTP traffic and nested workflow,
LangGraph-node, agent, LLM, local-tool, and MCP spans where those execution
boundaries are active. Each request response includes `X-Correlation-ID`; agent,
team, and chat streams also include `X-Atlas-Run-ID`. W3C trace context, the
correlation ID, and run ID are forwarded to the MCP service. Prometheus labels
are bounded to workflow/role/tool/model/outcome enums; unique IDs are never
metric labels.

## Configuration

Set `OTEL_EXPORTER_OTLP_ENDPOINT` to the collector base URL, or
`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to an explicit traces endpoint. Optional
`OTEL_EXPORTER_OTLP_HEADERS` accepts comma-separated `name=value` pairs; keep
collector credentials in deployment secrets. `OTEL_SERVICE_NAME` selects the
resource service name. The API defaults to `atlas-copilot`; the standalone MCP
service uses `atlas-mcp`.
`ATLAS_LLM_STREAM_USAGE=true` asks supported streaming OpenAI-compatible
providers to include usage in their final stream chunk. Set it to `false` for a
proxy that rejects `stream_options`; those stream calls are marked as missing
usage rather than estimated.

`ATLAS_LLM_PRICING_VERSION` identifies the active pricing schedule. Optional
`ATLAS_LLM_MODEL_PRICING_JSON` supplies model overrides as a JSON object:

```json
{
  "provider-model-name": {
    "input_per_million_usd": 1.0,
    "output_per_million_usd": 3.0
  }
}
```

Prices are in USD per million tokens. Unlisted model prices remain unavailable;
reported totals are not silently replaced with zero. When token usage is missing,
token totals are unavailable or marked partial, not estimated. The cost shown is
an estimate from provider-reported token counts and the configured price table;
the current supported provider adapter does not report invoice/billing cost.
`ATLAS_METRICS_RETENTION_RUNS` bounds in-memory latency samples (default 2000).

## Endpoints

- `GET /observability/metrics` returns an authenticated JSON snapshot for the web dashboard. It uses the existing Atlas bearer authentication and owner-token configuration.
- `GET /metrics` exposes Prometheus exposition for an internal scraper. Keep this path on a trusted network; it is not separately bearer-protected.
- The dashboard polls the authenticated JSON endpoint and displays an empty state before any workflow samples exist. Values are from the current API process and reset when it restarts.

No prompt text, request body, tool arguments, tool results, claimant/user identifiers,
or credentials are added to span attributes. Correlation and run IDs are trace
attributes and response headers only. Tool and MCP spans contain bounded names,
outcomes, durations, model identifiers, token counts, and pricing version.

Queue wait is measured between registration of agent/team background work and
its coroutine starting. Provider retries visible to Atlas are counted; retries
performed internally by an SDK without an exposed event cannot be counted
reliably. LangChain streaming usage is requested where supported and remains
unavailable when the provider omits it.
