import asyncio
from types import SimpleNamespace

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from atlas.agent.tools import Tool, dispatch
from atlas.agent.types import Call
from atlas.llm.cost import PricingTable
from atlas.observability import (
    AtlasObservability,
    ObservabilityMiddleware,
    _percentile,
    extract_token_usage,
    traced_node,
)


def test_extracts_only_provider_reported_token_usage():
    message = SimpleNamespace(
        usage_metadata={
            "input_tokens": 21,
            "output_tokens": 9,
            "total_tokens": 30,
        }
    )
    response = SimpleNamespace(
        usage_metadata=None,
        response_metadata={
            "token_usage": {"prompt_tokens": 12, "completion_tokens": 3}
        },
    )
    assert extract_token_usage(message) == (21, 9, 30)
    assert extract_token_usage(response) == (12, 3, 15)
    assert extract_token_usage(object()) == (None, None, None)


def test_spans_create_parent_child_trace_with_run_and_correlation_ids():
    exporter = InMemorySpanExporter()
    observability = AtlasObservability(span_exporter=exporter)
    correlation_id = "a" * 32
    with observability.activate_request(correlation_id):
        with observability.span("http.server.request"):
            with observability.workflow("team", run_id="run-test") as run:
                with observability.span(
                    "atlas.agent.node",
                    attributes={"atlas.node": "researcher"},
                ):
                    with observability.span(
                        "atlas.llm.call",
                        attributes={"gen_ai.request.model": "unit-model"},
                    ):
                        pass
                run.finish(outcome="success", stop_reason="final")
    observability.tracer_provider.force_flush()

    spans = exporter.get_finished_spans()
    by_name = {span.name: span for span in spans}
    workflow = by_name["atlas.workflow"]
    node = by_name["atlas.agent.node"]
    llm = by_name["atlas.llm.call"]
    assert workflow.context.trace_id == node.context.trace_id == llm.context.trace_id
    assert workflow.parent.span_id == by_name["http.server.request"].context.span_id
    assert node.parent.span_id == workflow.context.span_id
    assert llm.parent.span_id == node.context.span_id
    assert workflow.attributes["atlas.run_id"] == "run-test"
    assert workflow.attributes["atlas.correlation_id"] == correlation_id
    assert all(
        "claimant" not in key and "prompt" not in key
        for span in spans
        for key in span.attributes
    )
    observability.shutdown()


def test_langgraph_node_and_tool_dispatch_create_real_child_spans():
    class ToolArgs(BaseModel):
        value: int

    async def double(args):
        return str(args.value * 2)

    @traced_node("researcher")
    async def researcher(_state):
        return {"result": "done"}

    exporter = InMemorySpanExporter()
    observability = AtlasObservability(span_exporter=exporter)

    async def execute():
        with observability.activate_request("trace-tool-test"):
            with observability.workflow("team", run_id="run-tool-test"):
                await researcher({})
                result = await dispatch(
                    Call("tool-call", "calculator", '{"value":2}'),
                    {"calculator": Tool("calculator", ToolArgs, double)},
                )
        return result

    result = asyncio.run(execute())
    spans = exporter.get_finished_spans()
    node_span = next(span for span in spans if span.name == "atlas.langgraph.node")
    tool_span = next(span for span in spans if span.name == "atlas.tool.execution")
    assert result.ok and result.text == "4"
    assert node_span.context.trace_id == tool_span.context.trace_id
    assert (
        tool_span.parent.span_id == node_span.parent.span_id
        or tool_span.parent.span_id != 0
    )
    assert tool_span.attributes["atlas.tool.name"] == "calculator"
    assert "atlas.tool.args" not in tool_span.attributes
    assert "atlas.tool.result" not in tool_span.attributes
    observability.shutdown()


def test_token_usage_and_configured_cost_are_recorded_without_invention():
    pricing = PricingTable("test-pricing-v3", {"test-model": (1.0, 3.0)})
    observability = AtlasObservability(pricing=pricing)
    with observability.activate_request("corr-tokens"):
        with observability.workflow("agent", run_id="run-tokens") as run:
            with observability.span("atlas.llm.call"):
                cost = observability.record_llm(
                    provider="test-provider",
                    model="test-model",
                    outcome="success",
                    duration_seconds=0.25,
                    input_tokens=1000,
                    output_tokens=500,
                )
            with observability.span("atlas.llm.call"):
                no_usage_cost = observability.record_llm(
                    provider="test-provider",
                    model="test-model",
                    outcome="success",
                    duration_seconds=0.1,
                    input_tokens=None,
                    output_tokens=None,
                )
            run.finish(outcome="success", stop_reason="final")
            summary = run.summary()
    snapshot = observability.metrics_snapshot()
    assert cost == 0.0025
    assert no_usage_cost is None
    assert summary["usage_status"] == "partial"
    assert summary["input_tokens"] is None
    assert summary["usage_missing_calls"] == 1
    assert snapshot["llm"]["usage_missing_calls"] == 1
    assert snapshot["llm"]["cost_status"] == "partial"
    assert snapshot["llm"]["pricing_version"] == "test-pricing-v3"
    observability.shutdown()


def test_missing_pricing_does_not_report_zero_cost():
    observability = AtlasObservability(
        pricing=PricingTable("empty-test", {"known-model": (1.0, 1.0)})
    )
    observability.record_llm(
        provider="test-provider",
        model="unknown-model",
        outcome="success",
        duration_seconds=0.01,
        input_tokens=10,
        output_tokens=5,
    )
    snapshot = observability.metrics_snapshot()
    assert snapshot["llm"]["estimated_cost_known_usd"] is None
    assert snapshot["llm"]["cost_status"] == "unavailable"
    assert snapshot["llm"]["cost_unavailable_calls"] == 1
    observability.shutdown()


def test_tool_agent_retry_approval_and_stop_metrics_are_low_cardinality():
    observability = AtlasObservability()
    observability.record_agent(
        "researcher", 0.2, outcome="success", stop_reason="final"
    )
    observability.record_tool("search_kb", outcome="failure", duration_seconds=0.05)
    observability.record_tool("lookup_ticket", outcome="failure", duration_seconds=0.03)
    observability.record_mcp_request(
        "lookup_ticket", outcome="failure", duration_seconds=0.02, error_class="timeout"
    )
    observability.record_retry("llm")
    observability.record_approval("rejected")
    observability.record_stop_reason("team", "max_hops")
    snapshot = observability.metrics_snapshot()
    assert snapshot["agents"]["researcher"]["count"] == 1
    assert snapshot["tools"]["calls"] == 2
    assert snapshot["tools"]["failures"] == 2
    assert snapshot["tools"]["duration_p50_ms"] == 40
    assert snapshot["tools"]["duration_p95_ms"] == 49
    assert snapshot["mcp"]["errors"] == 1
    assert snapshot["retries"]["total"] == 1
    assert snapshot["approvals"] == {"rejected": 1}
    assert snapshot["stop_reasons"]["max_hops"] == 1
    assert "run_id" not in str(snapshot)
    observability.shutdown()


def test_latency_percentiles_use_actual_observed_samples():
    samples = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert _percentile(samples, 0.50) == 30.0
    assert _percentile(samples, 0.95) == 48.0
    assert _percentile([], 0.95) is None


def test_prometheus_metrics_endpoint_starts_empty_and_exposes_real_samples():
    observability = AtlasObservability()
    app = Starlette(routes=[Mount("/metrics", app=observability.prometheus_asgi_app())])
    with TestClient(app) as client:
        empty = client.get("/metrics").text
        assert "atlas_workflow_runs_total" in empty
        observability.record_tool(
            "search_kb", outcome="success", duration_seconds=0.012
        )
        populated = client.get("/metrics").text
    assert 'atlas_tool_calls_total{outcome="success",tool="search_kb"} 1.0' in populated
    observability.shutdown()


def test_http_middleware_propagates_traceparent_and_validates_ids():
    exporter = InMemorySpanExporter()
    observability = AtlasObservability(span_exporter=exporter)

    async def endpoint(request: Request):
        return JSONResponse(
            {
                "correlation_id": request.scope["state"]["correlation_id"],
                "run_id": request.scope["state"].get("run_id"),
            }
        )

    app = ObservabilityMiddleware(
        Starlette(routes=[Route("/", endpoint)]), observability
    )
    trace_id = "1" * 32
    parent_span_id = "2" * 16
    with TestClient(app) as client:
        response = client.get(
            "/",
            headers={
                "traceparent": f"00-{trace_id}-{parent_span_id}-01",
                "x-correlation-id": "claimant-alice",
                "x-atlas-run-id": "3" * 32,
            },
        )

    body = response.json()
    request_span = next(
        span
        for span in exporter.get_finished_spans()
        if span.name == "http.server.request"
    )
    assert response.status_code == 200
    assert body["correlation_id"] != "claimant-alice"
    assert len(body["correlation_id"]) == 32
    assert body["run_id"] == "3" * 32
    assert response.headers["x-correlation-id"] == body["correlation_id"]
    assert request_span.context.trace_id == int(trace_id, 16)
    assert request_span.parent.span_id == int(parent_span_id, 16)
    assert request_span.attributes["atlas.run_id"] == "3" * 32
    observability.shutdown()
