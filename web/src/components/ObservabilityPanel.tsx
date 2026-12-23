import { useEffect, useState } from "react";
import { API_BASE_URL } from "../api/client";

type WorkflowMetrics = {
  total: number;
  success: number;
  failure: number;
  pending?: number;
  rejected?: number;
  duration_count: number;
  duration_p50_ms: number | null;
  duration_p95_ms: number | null;
};

type MetricsSnapshot = {
  available: boolean;
  workflows: WorkflowMetrics;
  agents: Record<
    string,
    { count: number; p50_ms: number | null; p95_ms: number | null }
  >;
  llm: {
    calls: number;
    input_tokens: number | null;
    output_tokens: number | null;
    total_tokens: number | null;
    usage_status: "complete" | "partial" | "unavailable";
    usage_missing_calls: number;
    estimated_cost_known_usd: number | null;
    cost_status: "estimated" | "partial" | "unavailable";
    cost_unavailable_calls: number;
    pricing_version: string;
    models: Record<string, unknown>;
  };
  tools: {
    calls: number;
    failures: number;
    duration_p50_ms: number | null;
    duration_p95_ms: number | null;
  };
  mcp: {
    calls: number;
    errors: number;
    duration_p50_ms: number | null;
    duration_p95_ms: number | null;
  };
  retries: { total: number; by_component: Record<string, number> };
  approvals: Record<string, number>;
  stop_reasons: Record<string, number>;
};

type LoadState = "loading" | "loaded" | "error";

function number(value: number | null | undefined): string {
  return value == null ? "Unavailable" : new Intl.NumberFormat().format(value);
}

function latency(value: number | null): string {
  return value == null ? "Unavailable" : `${Math.round(value)} ms`;
}

function money(value: number | null): string {
  return value == null
    ? "Unavailable"
    : new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 4,
      }).format(value);
}

function Count({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0 border-l-2 border-atlas-primary/30 pl-3">
      <dt className="text-[11px] font-medium text-atlas-muted">{label}</dt>
      <dd className="mt-1 break-words text-lg font-semibold text-atlas-ink">{value}</dd>
    </div>
  );
}

export function ObservabilityPanel({ token }: { token: string | null }) {
  const [state, setState] = useState<LoadState>("loading");
  const [metrics, setMetrics] = useState<MetricsSnapshot | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function load() {
      if (!token) {
        setMetrics(null);
        setState("error");
        return;
      }
      try {
        const response = await fetch(`${API_BASE_URL}/observability/metrics`, {
          headers: { Authorization: `Bearer ${token}` },
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`Metrics endpoint returned ${response.status}.`);
        }
        const value = (await response.json()) as MetricsSnapshot;
        if (!active) return;
        setMetrics(value);
        setState("loaded");
      } catch {
        if (!active || controller.signal.aborted) return;
        setMetrics(null);
        setState("error");
      }
    }

    void load();
    const timer = window.setInterval(() => void load(), 30_000);
    return () => {
      active = false;
      controller.abort();
      window.clearInterval(timer);
    };
  }, [token]);

  const hasRuns = Boolean(metrics?.workflows.total);

  return (
    <section aria-label="Atlas observability" className="mb-6 space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-atlas-ink">Workflow observability</h2>
          <p className="mt-1 text-xs text-atlas-muted">
            Aggregated in-memory telemetry from this API process.
          </p>
        </div>
        {state === "loaded" && hasRuns && (
          <span className="text-[11px] text-atlas-muted" role="status">
            Updates every 30 seconds · {metrics?.llm.pricing_version}
          </span>
        )}
      </div>

      {state === "loading" && (
        <p className="border-l-2 border-atlas-line py-2 pl-3 text-sm text-atlas-muted" role="status">
          Loading collected telemetry…
        </p>
      )}
      {state === "error" && (
        <p className="border-l-2 border-atlas-amber py-2 pl-3 text-sm text-atlas-muted" role="status">
          Observability metrics are unavailable. Sign in and check the API connection.
        </p>
      )}
      {state === "loaded" && !hasRuns && (
        <p className="border-l-2 border-atlas-line py-2 pl-3 text-sm text-atlas-muted" role="status">
          No completed workflow telemetry has been collected in this API process yet.
        </p>
      )}
      {state === "loaded" && hasRuns && metrics && (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
          <section aria-label="Workflow totals" className="rounded-lg border border-atlas-line bg-white p-4">
            <h3 className="text-xs font-semibold text-atlas-ink">Workflows</h3>
            <dl className="mt-3 grid grid-cols-2 gap-3">
              <Count label="Total" value={number(metrics.workflows.total)} />
              <Count label="Succeeded" value={number(metrics.workflows.success)} />
              <Count label="Failed" value={number(metrics.workflows.failure)} />
              <Count label="Pending approval" value={number(metrics.workflows.pending)} />
            </dl>
          </section>
          <section aria-label="Latency" className="rounded-lg border border-atlas-line bg-white p-4">
            <h3 className="text-xs font-semibold text-atlas-ink">Workflow latency</h3>
            <dl className="mt-3 grid grid-cols-2 gap-3">
              <Count label="p50" value={latency(metrics.workflows.duration_p50_ms)} />
              <Count label="p95" value={latency(metrics.workflows.duration_p95_ms)} />
              <Count label="Tool p50" value={latency(metrics.tools.duration_p50_ms)} />
              <Count label="Tool p95" value={latency(metrics.tools.duration_p95_ms)} />
              <Count label="MCP p50" value={latency(metrics.mcp.duration_p50_ms)} />
              <Count label="MCP p95" value={latency(metrics.mcp.duration_p95_ms)} />
            </dl>
          </section>
          <section aria-label="Agent latency" className="rounded-lg border border-atlas-line bg-white p-4">
            <h3 className="text-xs font-semibold text-atlas-ink">Agent latency</h3>
            <dl className="mt-3 grid grid-cols-2 gap-3">
              {Object.entries(metrics.agents).map(([agent, values]) => (
                <div key={agent} className="min-w-0 border-l-2 border-atlas-primary/30 pl-3">
                  <dt className="text-[11px] font-medium capitalize text-atlas-muted">
                    {agent} p50 / p95
                  </dt>
                  <dd className="mt-1 break-words text-sm font-semibold text-atlas-ink">
                    {latency(values.p50_ms)} / {latency(values.p95_ms)}
                  </dd>
                </div>
              ))}
            </dl>
          </section>
          <section aria-label="LLM usage and cost" className="rounded-lg border border-atlas-line bg-white p-4">
            <h3 className="text-xs font-semibold text-atlas-ink">LLM usage and cost</h3>
            <dl className="mt-3 grid grid-cols-2 gap-3">
              <Count label="Calls" value={number(metrics.llm.calls)} />
              <Count label="Input tokens" value={number(metrics.llm.input_tokens)} />
              <Count label="Output tokens" value={number(metrics.llm.output_tokens)} />
              <Count label="Total tokens" value={number(metrics.llm.total_tokens)} />
              <Count label="Estimated cost" value={money(metrics.llm.estimated_cost_known_usd)} />
            </dl>
            <p className="mt-3 text-[10px] text-atlas-muted">
              Usage: {metrics.llm.usage_status}; cost: {metrics.llm.cost_status}.
              {metrics.llm.usage_missing_calls > 0 && ` ${metrics.llm.usage_missing_calls} calls omitted usage.`}
            </p>
          </section>
          <section aria-label="Tool and workflow outcomes" className="rounded-lg border border-atlas-line bg-white p-4">
            <h3 className="text-xs font-semibold text-atlas-ink">Tool and workflow outcomes</h3>
            <dl className="mt-3 grid grid-cols-2 gap-3">
              <Count label="Tool failures" value={number(metrics.tools.failures)} />
              <Count label="MCP failures" value={number(metrics.mcp.errors)} />
              <Count label="Retries" value={number(metrics.retries.total)} />
              <Count label="Approvals" value={number(Object.values(metrics.approvals).reduce((sum, item) => sum + item, 0))} />
            </dl>
            <p className="mt-3 break-words text-[10px] text-atlas-muted">
              Stop reasons: {Object.entries(metrics.stop_reasons).map(([reason, count]) => `${reason} ${count}`).join(" · ") || "None recorded"}
            </p>
          </section>
        </div>
      )}
    </section>
  );
}
