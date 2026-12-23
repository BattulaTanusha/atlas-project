"""Low-cardinality OpenTelemetry tracing and Prometheus metrics for Atlas."""

import os
import re
import threading
import time
import uuid
from collections import Counter, defaultdict, deque
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dotenv import load_dotenv
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CollectorRegistry, Histogram, make_asgi_app
from prometheus_client import Counter as PromCounter

if TYPE_CHECKING:
    from atlas.llm.cost import PricingTable

_CORRELATION_ID = ContextVar("atlas_correlation_id", default="")
_RUN_ID = ContextVar("atlas_run_id", default="")
_ACTIVE_OBSERVABILITY: ContextVar["AtlasObservability | None"] = ContextVar(
    "atlas_observability", default=None
)
_ACTIVE_RUN: ContextVar["WorkflowTelemetry | None"] = ContextVar(
    "atlas_workflow_telemetry", default=None
)
_SAFE_CORRELATION = re.compile(
    r"^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
_WORKFLOWS = frozenset(
    {"agent", "team", "chat", "ask", "summarize", "evaluation", "other"}
)
_AGENTS = frozenset(
    {"researcher", "resolver", "writer", "supervisor", "agent", "other"}
)
_TOOLS = frozenset(
    {
        "search_kb",
        "lookup_ticket",
        "calculator",
        "draft_note",
        "add_note",
        "tools/list",
        "other",
    }
)
_STOP_REASONS = frozenset(
    {
        "final",
        "max_steps",
        "max_tokens",
        "max_seconds",
        "tool_failed",
        "repeated_call",
        "llm_error",
        "guard_rejected",
        "cancelled",
        "max_hops",
        "draft_missing",
        "awaiting_approval",
        "approved",
        "rejected",
        "written",
        "routed",
        "timeout",
        "error",
        "other",
    }
)
_WORKFLOW_OUTCOMES = frozenset(
    {"success", "failure", "pending", "rejected", "cancelled", "other"}
)


def _enum_label(value: object, allowed: frozenset[str]) -> str:
    label = str(value).strip().lower()
    return label if label in allowed else "other"


def _model_label(value: str) -> str:
    label = value.strip()
    return label[:64] if label else "unknown"


def _percentile(
    samples: list[float] | tuple[float, ...], percentile: float
) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def extract_token_usage(value: object) -> tuple[int | None, int | None, int | None]:
    """Extract only provider-reported token counts from LangChain/OpenAI metadata."""
    usage = getattr(value, "usage_metadata", None)
    if not isinstance(usage, Mapping):
        response_metadata = getattr(value, "response_metadata", None)
        usage = (
            response_metadata.get("token_usage")
            if isinstance(response_metadata, Mapping)
            else None
        )
    if not isinstance(usage, Mapping):
        return None, None, None
    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
    total_tokens = usage.get("total_tokens")
    if type(input_tokens) is not int or input_tokens < 0:
        input_tokens = None
    if type(output_tokens) is not int or output_tokens < 0:
        output_tokens = None
    if type(total_tokens) is not int or total_tokens < 0:
        total_tokens = (
            input_tokens + output_tokens
            if input_tokens is not None and output_tokens is not None
            else None
        )
    return input_tokens, output_tokens, total_tokens


@dataclass(slots=True)
class WorkflowTelemetry:
    observability: "AtlasObservability"
    workflow: str
    run_id: str
    correlation_id: str
    evaluation_case_id: str | None
    trace_id: str | None = None
    started_at: float = field(default_factory=time.perf_counter)
    outcome: str = "success"
    stop_reason: str = "final"
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    missing_usage_calls: int = 0
    known_cost_usd: float = 0.0
    unavailable_cost_calls: int = 0
    tool_calls: int = 0
    tool_failures: int = 0

    def finish(self, *, outcome: str, stop_reason: str) -> None:
        self.outcome = outcome
        self.stop_reason = stop_reason

    def summary(self, duration_ms: float | None = None) -> dict[str, Any]:
        elapsed = (
            duration_ms
            if duration_ms is not None
            else (time.perf_counter() - self.started_at) * 1000
        )
        usage_complete = self.missing_usage_calls == 0
        cost_available = self.unavailable_cost_calls == 0 and self.llm_calls > 0
        return {
            "run_id": self.run_id,
            "correlation_id": self.correlation_id,
            "trace_id": self.trace_id,
            "workflow": self.workflow,
            "outcome": self.outcome,
            "stop_reason": self.stop_reason,
            "duration_ms": round(elapsed, 3),
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens
            if usage_complete and self.llm_calls
            else None,
            "output_tokens": self.output_tokens
            if usage_complete and self.llm_calls
            else None,
            "total_tokens": (
                self.input_tokens + self.output_tokens
                if usage_complete and self.llm_calls
                else None
            ),
            "known_input_tokens": self.input_tokens,
            "known_output_tokens": self.output_tokens,
            "usage_status": "complete"
            if usage_complete and self.llm_calls
            else ("partial" if self.llm_calls else "unavailable"),
            "usage_missing_calls": self.missing_usage_calls,
            "estimated_cost_usd": round(self.known_cost_usd, 8)
            if cost_available
            else None,
            "known_estimated_cost_usd": round(self.known_cost_usd, 8),
            "cost_status": "estimated"
            if cost_available
            else ("partial" if self.known_cost_usd else "unavailable"),
            "cost_unavailable_calls": self.unavailable_cost_calls,
            "tool_calls": self.tool_calls,
            "tool_failures": self.tool_failures,
        }


class AtlasObservability:
    """Own trace provider, bounded aggregate metrics and the dashboard snapshot."""

    def __init__(
        self,
        *,
        service_name: str = "atlas-copilot",
        span_exporter: SpanExporter | None = None,
        registry: CollectorRegistry | None = None,
        pricing: "PricingTable | None" = None,
        retention_runs: int = 2000,
    ) -> None:
        if retention_runs < 1:
            raise ValueError("retention_runs must be positive")
        if pricing is None:
            from atlas.llm.cost import PricingTable

            pricing = PricingTable.from_env()
        self.pricing = pricing
        self.registry = registry or CollectorRegistry(auto_describe=True)
        self._lock = threading.RLock()
        self._retention_runs = retention_runs
        self._workflow_samples: deque[float] = deque(maxlen=retention_runs)
        self._queue_wait_samples: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._workflow_type_samples: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._agent_samples: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._node_samples: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._llm_samples: dict[tuple[str, str], deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._tool_samples: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._mcp_samples: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=retention_runs)
        )
        self._counts: Counter[str] = Counter()
        self._stop_reasons: Counter[str] = Counter()
        self._approval_outcomes: Counter[str] = Counter()
        self._models: set[str] = set()
        self._model_tokens: dict[str, Counter[str]] = defaultdict(Counter)
        self._model_costs: dict[str, float] = defaultdict(float)
        self._model_unpriced: Counter[str] = Counter()

        self.workflow_runs = PromCounter(
            "atlas_workflow_runs",
            "Workflow executions",
            ("workflow", "outcome", "stop_reason"),
            registry=self.registry,
        )
        self.workflow_duration = Histogram(
            "atlas_workflow_duration_seconds",
            "Workflow duration",
            ("workflow",),
            registry=self.registry,
        )
        self.queue_wait = Histogram(
            "atlas_workflow_queue_wait_seconds",
            "Workflow task queue wait",
            ("workflow",),
            registry=self.registry,
        )
        self.agent_runs = PromCounter(
            "atlas_agent_runs",
            "Agent executions",
            ("agent", "outcome", "stop_reason"),
            registry=self.registry,
        )
        self.agent_duration = Histogram(
            "atlas_agent_duration_seconds",
            "Agent duration",
            ("agent",),
            registry=self.registry,
        )
        self.node_duration = Histogram(
            "atlas_langgraph_node_duration_seconds",
            "LangGraph node duration",
            ("node",),
            registry=self.registry,
        )
        self.llm_calls = PromCounter(
            "atlas_llm_calls",
            "LLM calls",
            ("provider", "model", "outcome"),
            registry=self.registry,
        )
        self.llm_duration = Histogram(
            "atlas_llm_request_duration_seconds",
            "LLM request duration",
            ("provider", "model"),
            registry=self.registry,
        )
        self.llm_input_tokens = PromCounter(
            "atlas_llm_input_tokens",
            "Provider-reported input tokens",
            ("provider", "model"),
            registry=self.registry,
        )
        self.llm_output_tokens = PromCounter(
            "atlas_llm_output_tokens",
            "Provider-reported output tokens",
            ("provider", "model"),
            registry=self.registry,
        )
        self.llm_usage_missing = PromCounter(
            "atlas_llm_usage_missing",
            "LLM calls with missing token metadata",
            ("provider", "model"),
            registry=self.registry,
        )
        self.llm_cost = PromCounter(
            "atlas_llm_estimated_cost_usd",
            "Estimated LLM cost from configured pricing",
            ("provider", "model", "pricing_version"),
            registry=self.registry,
        )
        self.llm_cost_unavailable = PromCounter(
            "atlas_llm_cost_unavailable",
            "LLM calls with unavailable price/token data",
            ("provider", "model"),
            registry=self.registry,
        )
        self.tool_calls = PromCounter(
            "atlas_tool_calls",
            "Tool executions",
            ("tool", "outcome"),
            registry=self.registry,
        )
        self.tool_duration = Histogram(
            "atlas_tool_duration_seconds",
            "Tool execution duration",
            ("tool",),
            registry=self.registry,
        )
        self.mcp_errors = PromCounter(
            "atlas_mcp_errors",
            "MCP request errors",
            ("tool", "error_class"),
            registry=self.registry,
        )
        self.mcp_requests = PromCounter(
            "atlas_mcp_requests",
            "MCP protocol requests",
            ("tool", "outcome"),
            registry=self.registry,
        )
        self.mcp_duration = Histogram(
            "atlas_mcp_request_duration_seconds",
            "MCP request duration",
            ("tool",),
            registry=self.registry,
        )
        self.retries = PromCounter(
            "atlas_retries", "Retries", ("component",), registry=self.registry
        )
        self.approvals = PromCounter(
            "atlas_approval_outcomes",
            "Approval decisions",
            ("decision",),
            registry=self.registry,
        )
        self.stop_reasons = PromCounter(
            "atlas_stop_reasons",
            "Workflow stop reasons",
            ("workflow", "reason"),
            registry=self.registry,
        )

        resource = Resource.create({"service.name": service_name})
        self.tracer_provider = TracerProvider(resource=resource)
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.getenv(
            "OTEL_EXPORTER_OTLP_ENDPOINT"
        )
        if span_exporter is not None:
            self.tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
        elif endpoint:
            headers = self._otlp_headers(os.getenv("OTEL_EXPORTER_OTLP_HEADERS", ""))
            exporter = OTLPSpanExporter(endpoint=endpoint, headers=headers or None)
            self.tracer_provider.add_span_processor(BatchSpanProcessor(exporter))
        self.tracer = self.tracer_provider.get_tracer("atlas", "1")

    @staticmethod
    def _otlp_headers(value: str) -> dict[str, str]:
        headers: dict[str, str] = {}
        for part in value.split(","):
            key, separator, item = part.partition("=")
            if separator and key.strip() and item.strip():
                headers[key.strip()] = item.strip()
        return headers

    @classmethod
    def from_env(cls, *, service_name: str | None = None) -> "AtlasObservability":
        project_root = Path(__file__).resolve().parents[2]
        load_dotenv(project_root / ".env", override=False)
        return cls(
            service_name=service_name
            or os.getenv("OTEL_SERVICE_NAME", "atlas-copilot"),
            retention_runs=int(os.getenv("ATLAS_METRICS_RETENTION_RUNS", "2000")),
        )

    @contextmanager
    def activate_request(
        self,
        correlation_id: str | None = None,
        run_id: str | None = None,
    ) -> Iterator[str]:
        supplied = correlation_id or ""
        identifier = (
            supplied if _SAFE_CORRELATION.fullmatch(supplied) else uuid.uuid4().hex
        )
        safe_run_id = run_id if run_id and _SAFE_CORRELATION.fullmatch(run_id) else ""
        obs_token = _ACTIVE_OBSERVABILITY.set(self)
        correlation_token = _CORRELATION_ID.set(identifier)
        run_token = _RUN_ID.set(safe_run_id)
        try:
            yield identifier
        finally:
            _RUN_ID.reset(run_token)
            _CORRELATION_ID.reset(correlation_token)
            _ACTIVE_OBSERVABILITY.reset(obs_token)

    @contextmanager
    def workflow(
        self,
        workflow: str,
        *,
        run_id: str | None = None,
        correlation_id: str | None = None,
        evaluation_case_id: str | None = None,
    ) -> Iterator[WorkflowTelemetry]:
        run_context = WorkflowTelemetry(
            observability=self,
            workflow=_enum_label(workflow, _WORKFLOWS),
            run_id=run_id or uuid.uuid4().hex,
            correlation_id=correlation_id or _CORRELATION_ID.get() or uuid.uuid4().hex,
            evaluation_case_id=evaluation_case_id,
        )
        run_token = _ACTIVE_RUN.set(run_context)
        run_id_token = _RUN_ID.set(run_context.run_id)
        with self.span(
            "atlas.workflow",
            attributes={
                "atlas.workflow.name": run_context.workflow,
                "atlas.run_id": run_context.run_id,
                "atlas.correlation_id": run_context.correlation_id,
                "atlas.evaluation.case_id": evaluation_case_id or "",
            },
        ) as span:
            span_context = span.get_span_context()
            if span_context.is_valid:
                run_context.trace_id = f"{span_context.trace_id:032x}"
            started = time.perf_counter()
            try:
                yield run_context
            except BaseException as error:
                if type(error).__name__ == "CancelledError":
                    run_context.finish(outcome="cancelled", stop_reason="cancelled")
                else:
                    run_context.finish(outcome="failure", stop_reason="error")
                if isinstance(error, Exception):
                    span.set_attribute("error.type", type(error).__name__)
                    span.set_status(Status(StatusCode.ERROR, type(error).__name__))
                raise
            finally:
                duration = time.perf_counter() - started
                span.set_attribute("atlas.workflow.outcome", run_context.outcome)
                span.set_attribute(
                    "atlas.workflow.stop_reason",
                    _enum_label(run_context.stop_reason, _STOP_REASONS),
                )
                self._record_workflow(run_context, duration)
                _ACTIVE_RUN.reset(run_token)
                _RUN_ID.reset(run_id_token)

    @contextmanager
    def span(
        self,
        name: str,
        *,
        attributes: Mapping[str, object] | None = None,
    ) -> Iterator[Span]:
        safe_attributes: dict[str, Any] = {}
        for key, value in (attributes or {}).items():
            if isinstance(value, (str, bool, int, float)):
                safe_attributes[key] = value
            elif isinstance(value, (tuple, list)) and all(
                isinstance(item, (str, bool, int, float)) for item in value
            ):
                safe_attributes[key] = tuple(value)
        correlation_id = _CORRELATION_ID.get()
        run_id = _RUN_ID.get()
        if correlation_id:
            safe_attributes.setdefault("atlas.correlation_id", correlation_id)
        if run_id:
            safe_attributes.setdefault("atlas.run_id", run_id)
        with self.tracer.start_as_current_span(
            name, attributes=safe_attributes
        ) as span:
            started = time.perf_counter()
            try:
                yield span
            except BaseException as error:
                if isinstance(error, Exception):
                    span.set_attribute("error.type", type(error).__name__)
                    span.set_status(Status(StatusCode.ERROR, type(error).__name__))
                raise
            finally:
                elapsed = time.perf_counter() - started
                node = safe_attributes.get("atlas.node")
                if isinstance(node, str):
                    self.record_node(node, elapsed)

    def record_node(self, node: str, duration_seconds: float) -> None:
        label = _enum_label(
            node,
            frozenset(
                {
                    "agent",
                    "tools",
                    "halt",
                    "supervisor",
                    "researcher",
                    "resolver",
                    "writer",
                    "approval_gate",
                    "write_node",
                    "other",
                }
            ),
        )
        elapsed = max(0.0, duration_seconds)
        self.node_duration.labels(label).observe(elapsed)
        with self._lock:
            self._counts["node_calls"] += 1
            self._node_samples[label].append(elapsed * 1000)

    def record_queue_wait(self, workflow: str, duration_seconds: float) -> None:
        label = _enum_label(workflow, _WORKFLOWS)
        elapsed = max(0.0, duration_seconds)
        self.queue_wait.labels(label).observe(elapsed)
        with self._lock:
            self._counts["queue_wait_samples"] += 1
            self._queue_wait_samples[label].append(elapsed * 1000)

    def record_agent(
        self,
        agent: str,
        duration_seconds: float,
        *,
        outcome: str,
        stop_reason: str,
    ) -> None:
        role = _enum_label(agent, _AGENTS)
        status = "success" if outcome == "success" else "failure"
        reason = _enum_label(stop_reason, _STOP_REASONS)
        self.agent_runs.labels(role, status, reason).inc()
        self.agent_duration.labels(role).observe(max(0.0, duration_seconds))
        with self._lock:
            self._counts[f"agent:{role}:runs"] += 1
            self._agent_samples[role].append(duration_seconds * 1000)

    def record_llm(
        self,
        *,
        provider: str,
        model: str,
        outcome: str,
        duration_seconds: float,
        input_tokens: int | None,
        output_tokens: int | None,
        pricing_version: str | None = None,
        reported_cost_usd: float | None = None,
        span: Span | None = None,
    ) -> float | None:
        model_label = _model_label(model)
        provider_label = _model_label(provider)
        outcome_label = "success" if outcome == "success" else "failure"
        self.llm_calls.labels(provider_label, model_label, outcome_label).inc()
        self.llm_duration.labels(provider_label, model_label).observe(
            max(0.0, duration_seconds)
        )
        with self._lock:
            self._llm_samples[(provider_label, model_label)].append(
                duration_seconds * 1000
            )
        usage_present = (
            type(input_tokens) is int
            and input_tokens >= 0
            and type(output_tokens) is int
            and output_tokens >= 0
        )
        cost: float | None = reported_cost_usd
        cost_source = "provider" if reported_cost_usd is not None else "estimated"
        if usage_present:
            self.llm_input_tokens.labels(provider_label, model_label).inc(input_tokens)
            self.llm_output_tokens.labels(provider_label, model_label).inc(
                output_tokens
            )
            with self._lock:
                self._counts["input_tokens"] += input_tokens
                self._counts["output_tokens"] += output_tokens
        else:
            self.llm_usage_missing.labels(provider_label, model_label).inc()
            with self._lock:
                self._counts["usage_missing_calls"] += 1
        if cost is None and usage_present:
            from atlas.llm.cost import UnsupportedModelPricing, cost_usd

            try:
                cost = cost_usd(
                    model, input_tokens, output_tokens, pricing=self.pricing
                )
            except UnsupportedModelPricing:
                cost = None
        if cost is None:
            self.llm_cost_unavailable.labels(provider_label, model_label).inc()
            with self._lock:
                self._counts["cost_unavailable_calls"] += 1
                if usage_present:
                    self._model_unpriced[model_label] += 1
        else:
            version = pricing_version or self.pricing.version
            self.llm_cost.labels(
                provider_label, model_label, _model_label(version)
            ).inc(cost)
            cost_source = "provider" if reported_cost_usd is not None else "estimated"
            with self._lock:
                self._counts["estimated_cost_usd"] += cost
                self._model_costs[model_label] += cost
        with self._lock:
            self._counts["llm_calls"] += 1
            self._models.add(model_label)
            self._model_tokens[model_label]["calls"] += 1
            if usage_present:
                self._model_tokens[model_label]["input_tokens"] += input_tokens
                self._model_tokens[model_label]["output_tokens"] += output_tokens
            else:
                self._model_tokens[model_label]["usage_missing_calls"] += 1
            run_context = _ACTIVE_RUN.get()
            if run_context is not None and run_context.observability is self:
                run_context.llm_calls += 1
                if usage_present:
                    run_context.input_tokens += input_tokens
                    run_context.output_tokens += output_tokens
                else:
                    run_context.missing_usage_calls += 1
                if cost is None:
                    run_context.unavailable_cost_calls += 1
                else:
                    run_context.known_cost_usd += cost
        target_span = span or trace.get_current_span()
        if target_span.is_recording():
            target_span.set_attribute("gen_ai.system", provider_label)
            target_span.set_attribute("gen_ai.request.model", model_label)
            target_span.set_attribute("atlas.llm.outcome", outcome_label)
            target_span.set_attribute(
                "atlas.llm.cost.source",
                cost_source if cost is not None else "unavailable",
            )
            target_span.set_attribute(
                "atlas.llm.pricing.version", pricing_version or self.pricing.version
            )
            if usage_present:
                target_span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
                target_span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
                target_span.set_attribute(
                    "gen_ai.usage.total_tokens", input_tokens + output_tokens
                )
            if cost is not None:
                target_span.set_attribute("atlas.llm.cost.usd", cost)
        return cost

    def record_tool(
        self,
        tool: str,
        *,
        outcome: str,
        duration_seconds: float,
        mcp: bool = False,
        error_class: str = "other",
    ) -> None:
        label = _enum_label(tool, _TOOLS)
        result = "success" if outcome == "success" else "failure"
        self.tool_calls.labels(label, result).inc()
        self.tool_duration.labels(label).observe(max(0.0, duration_seconds))
        with self._lock:
            self._tool_samples[label].append(duration_seconds * 1000)
            self._counts["tool_calls"] += 1
            if result == "failure":
                self._counts["tool_failures"] += 1
            run_context = _ACTIVE_RUN.get()
            if run_context is not None and run_context.observability is self:
                run_context.tool_calls += 1
                if result == "failure":
                    run_context.tool_failures += 1
        del mcp, error_class

    def record_mcp_request(
        self,
        tool: str,
        *,
        outcome: str,
        duration_seconds: float,
        error_class: str = "other",
    ) -> None:
        label = _enum_label(tool, _TOOLS)
        result = "success" if outcome == "success" else "failure"
        self.mcp_requests.labels(label, result).inc()
        self.mcp_duration.labels(label).observe(max(0.0, duration_seconds))
        with self._lock:
            self._mcp_samples[label].append(duration_seconds * 1000)
            self._counts["mcp_calls"] += 1
            if result == "failure":
                error_label = _enum_label(
                    error_class,
                    frozenset({"timeout", "auth", "pin", "transport", "other"}),
                )
                self.mcp_errors.labels(label, error_label).inc()
                self._counts["mcp_errors"] += 1

    def record_retry(self, component: str) -> None:
        label = _enum_label(component, frozenset({"llm", "mcp", "tool", "other"}))
        self.retries.labels(label).inc()
        with self._lock:
            self._counts["retries"] += 1
            self._counts[f"retries:{label}"] += 1

    def record_approval(self, decision: str) -> None:
        label = _enum_label(
            decision,
            frozenset(
                {
                    "requested",
                    "approve",
                    "edit_and_approve",
                    "reject",
                    "rejected",
                    "invalid",
                    "write_succeeded",
                    "write_failed",
                    "other",
                }
            ),
        )
        self.approvals.labels(label).inc()
        with self._lock:
            self._approval_outcomes[label] += 1

    def record_stop_reason(self, workflow: str, reason: str) -> None:
        self.stop_reasons.labels(
            _enum_label(workflow, _WORKFLOWS), _enum_label(reason, _STOP_REASONS)
        ).inc()
        with self._lock:
            self._stop_reasons[_enum_label(reason, _STOP_REASONS)] += 1

    def _record_workflow(self, run: WorkflowTelemetry, duration_seconds: float) -> None:
        workflow = _enum_label(run.workflow, _WORKFLOWS)
        outcome = _enum_label(run.outcome, _WORKFLOW_OUTCOMES)
        reason = _enum_label(run.stop_reason, _STOP_REASONS)
        self.workflow_runs.labels(workflow, outcome, reason).inc()
        self.workflow_duration.labels(workflow).observe(max(0.0, duration_seconds))
        self.record_stop_reason(workflow, reason)
        with self._lock:
            self._counts["workflow_runs"] += 1
            self._counts[f"workflow:{outcome}"] += 1
            self._workflow_samples.append(duration_seconds * 1000)
            self._workflow_type_samples[workflow].append(duration_seconds * 1000)
            run_context = _ACTIVE_RUN.get()
            if run_context is not None and run_context.observability is self:
                run_context.finish(outcome=outcome, stop_reason=reason)

    def metrics_snapshot(self) -> dict[str, Any]:
        with self._lock:
            workflow_count = self._counts["workflow_runs"]
            llm_calls = self._counts["llm_calls"]
            missing_usage = self._counts["usage_missing_calls"]
            cost_unavailable = self._counts["cost_unavailable_calls"]
            known_cost = self._counts["estimated_cost_usd"]
            usage_status = (
                "unavailable"
                if not llm_calls
                else ("partial" if missing_usage else "complete")
            )
            cost_status = (
                "unavailable"
                if not llm_calls or cost_unavailable == llm_calls
                else ("partial" if cost_unavailable else "estimated")
            )
            models = {
                model: {
                    "calls": values["calls"],
                    "input_tokens": (
                        values["input_tokens"]
                        if values["usage_missing_calls"] == 0
                        else None
                    ),
                    "output_tokens": (
                        values["output_tokens"]
                        if values["usage_missing_calls"] == 0
                        else None
                    ),
                    "known_input_tokens": values["input_tokens"] or None,
                    "known_output_tokens": values["output_tokens"] or None,
                    "total_tokens": (
                        values["input_tokens"] + values["output_tokens"]
                        if values["usage_missing_calls"] == 0
                        else None
                    ),
                    "usage_missing_calls": values["usage_missing_calls"],
                    "estimated_cost_usd": round(self._model_costs[model], 8)
                    if values["calls"] > values["usage_missing_calls"]
                    and self._model_unpriced[model] == 0
                    else None,
                }
                for model, values in sorted(self._model_tokens.items())
            }
            agent_durations = {
                role: {
                    "count": len(samples),
                    "p50_ms": _percentile(tuple(samples), 0.50),
                    "p95_ms": _percentile(tuple(samples), 0.95),
                }
                for role, samples in sorted(self._agent_samples.items())
            }
            return {
                "available": bool(self._counts),
                "collected_at_unix": time.time(),
                "window_run_limit": self._retention_runs,
                "workflows": {
                    "total": workflow_count,
                    "success": self._counts["workflow:success"],
                    "failure": self._counts["workflow:failure"],
                    "pending": self._counts["workflow:pending"],
                    "rejected": self._counts["workflow:rejected"],
                    "cancelled": self._counts["workflow:cancelled"],
                    "duration_count": len(self._workflow_samples),
                    "duration_p50_ms": _percentile(tuple(self._workflow_samples), 0.50),
                    "duration_p95_ms": _percentile(tuple(self._workflow_samples), 0.95),
                    "by_workflow": {
                        name: {
                            "count": len(samples),
                            "p50_ms": _percentile(tuple(samples), 0.50),
                            "p95_ms": _percentile(tuple(samples), 0.95),
                        }
                        for name, samples in sorted(self._workflow_type_samples.items())
                    },
                    "queue_wait_p50_ms": _percentile(
                        tuple(
                            value
                            for samples in self._queue_wait_samples.values()
                            for value in samples
                        ),
                        0.50,
                    ),
                    "queue_wait_p95_ms": _percentile(
                        tuple(
                            value
                            for samples in self._queue_wait_samples.values()
                            for value in samples
                        ),
                        0.95,
                    ),
                },
                "agents": agent_durations,
                "nodes": {
                    node: {
                        "count": len(samples),
                        "p50_ms": _percentile(tuple(samples), 0.50),
                        "p95_ms": _percentile(tuple(samples), 0.95),
                    }
                    for node, samples in sorted(self._node_samples.items())
                },
                "llm": {
                    "calls": llm_calls,
                    "input_tokens": (
                        self._counts["input_tokens"]
                        if missing_usage == 0 and llm_calls
                        else None
                    ),
                    "output_tokens": (
                        self._counts["output_tokens"]
                        if missing_usage == 0 and llm_calls
                        else None
                    ),
                    "total_tokens": (
                        self._counts["input_tokens"] + self._counts["output_tokens"]
                        if missing_usage == 0 and llm_calls
                        else None
                    ),
                    "known_input_tokens": self._counts["input_tokens"] or None,
                    "known_output_tokens": self._counts["output_tokens"] or None,
                    "usage_status": usage_status,
                    "usage_missing_calls": missing_usage,
                    "estimated_cost_known_usd": round(known_cost, 8)
                    if llm_calls > cost_unavailable
                    else None,
                    "cost_status": cost_status,
                    "cost_unavailable_calls": cost_unavailable,
                    "pricing_version": self.pricing.version,
                    "duration_p50_ms": _percentile(
                        tuple(
                            value
                            for samples in self._llm_samples.values()
                            for value in samples
                        ),
                        0.50,
                    ),
                    "duration_p95_ms": _percentile(
                        tuple(
                            value
                            for samples in self._llm_samples.values()
                            for value in samples
                        ),
                        0.95,
                    ),
                    "models": models,
                },
                "tools": {
                    "calls": self._counts["tool_calls"],
                    "failures": self._counts["tool_failures"],
                    "duration_p50_ms": _percentile(
                        tuple(
                            value
                            for samples in self._tool_samples.values()
                            for value in samples
                        ),
                        0.50,
                    ),
                    "duration_p95_ms": _percentile(
                        tuple(
                            value
                            for samples in self._tool_samples.values()
                            for value in samples
                        ),
                        0.95,
                    ),
                },
                "mcp": {
                    "calls": self._counts["mcp_calls"],
                    "errors": self._counts["mcp_errors"],
                    "duration_p50_ms": _percentile(
                        tuple(
                            value
                            for samples in self._mcp_samples.values()
                            for value in samples
                        ),
                        0.50,
                    ),
                    "duration_p95_ms": _percentile(
                        tuple(
                            value
                            for samples in self._mcp_samples.values()
                            for value in samples
                        ),
                        0.95,
                    ),
                },
                "retries": {
                    "total": self._counts["retries"],
                    "by_component": {
                        component: self._counts[f"retries:{component}"]
                        for component in ("llm", "mcp", "tool", "other")
                        if self._counts[f"retries:{component}"]
                    },
                },
                "approvals": dict(self._approval_outcomes),
                "stop_reasons": dict(self._stop_reasons),
            }

    def prometheus_asgi_app(self):
        return make_asgi_app(registry=self.registry)

    def shutdown(self) -> None:
        self.tracer_provider.force_flush(timeout_millis=3000)
        self.tracer_provider.shutdown()


class ObservabilityMiddleware:
    """Create a request span and propagate a validated correlation ID."""

    def __init__(self, app, observability: AtlasObservability) -> None:
        self.app = app
        self.observability = observability

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        carrier = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in scope.get("headers", [])
        }
        parent_context = propagate.extract(carrier)
        raw_correlation = carrier.get("x-correlation-id", "")
        raw_run_id = carrier.get("x-atlas-run-id", "")
        with _attached_otel_context(parent_context):
            with self.observability.activate_request(
                raw_correlation, raw_run_id
            ) as correlation_id:
                scope.setdefault("state", {})["correlation_id"] = correlation_id
                if raw_run_id and _SAFE_CORRELATION.fullmatch(raw_run_id):
                    scope.setdefault("state", {})["run_id"] = raw_run_id
                request_id_token: Token[str] | None = None
                try:
                    from atlas.diagnostics import request_id_context

                    request_id_token = request_id_context.set(correlation_id)
                    status_code = 500

                    async def send_with_correlation(message):
                        nonlocal status_code
                        if message.get("type") == "http.response.start":
                            status_code = int(message.get("status", 500))
                            headers = list(message.get("headers", []))
                            headers.append(
                                (b"x-correlation-id", correlation_id.encode("ascii"))
                            )
                            message = {**message, "headers": headers}
                        await send(message)

                    with self.observability.span(
                        "http.server.request",
                        attributes={"http.request.method": scope.get("method", "GET")},
                    ) as span:
                        try:
                            await self.app(scope, receive, send_with_correlation)
                        finally:
                            route = scope.get("route")
                            route_template = getattr(route, "path", None)
                            if isinstance(route_template, str):
                                span.set_attribute("http.route", route_template)
                            span.set_attribute("http.response.status_code", status_code)
                            if status_code >= 500:
                                span.set_status(Status(StatusCode.ERROR))
                finally:
                    if request_id_token is not None:
                        from atlas.diagnostics import request_id_context

                        request_id_context.reset(request_id_token)


@contextmanager
def _attached_otel_context(context: otel_context.Context) -> Iterator[None]:
    token = otel_context.attach(context)
    try:
        yield
    finally:
        otel_context.detach(token)


def current_observability() -> AtlasObservability | None:
    return _ACTIVE_OBSERVABILITY.get()


def current_workflow() -> WorkflowTelemetry | None:
    return _ACTIVE_RUN.get()


@contextmanager
def trace_span(name: str, **attributes: object) -> Iterator[Span | None]:
    observability = current_observability()
    if observability is None:
        yield None
        return
    with observability.span(name, attributes=attributes) as span:
        yield span


def traced_node(node_name: str):
    """Wrap an async LangGraph node in a span while preserving its signature."""

    def decorate(function):
        @wraps(function)
        async def wrapped(*args, **kwargs):
            with trace_span(
                "atlas.langgraph.node",
                **{
                    "atlas.node": _enum_label(
                        node_name,
                        frozenset(
                            {
                                "agent",
                                "tools",
                                "halt",
                                "supervisor",
                                "researcher",
                                "resolver",
                                "writer",
                                "approval_gate",
                                "write_node",
                                "other",
                            }
                        ),
                    )
                },
            ):
                return await function(*args, **kwargs)

        return wrapped

    return decorate


def current_run_ids() -> tuple[str | None, str | None]:
    correlation_id = _CORRELATION_ID.get() or None
    run_id = _RUN_ID.get() or None
    return correlation_id, run_id


async def inject_trace_context(request: Any) -> None:
    """Inject W3C trace context plus Atlas correlation/run IDs into HTTPX requests."""
    headers: dict[str, str] = {}
    propagate.inject(headers)
    correlation_id, run_id = current_run_ids()
    if correlation_id:
        headers["x-correlation-id"] = correlation_id
    if run_id:
        headers["x-atlas-run-id"] = run_id
    request.headers.update(headers)
