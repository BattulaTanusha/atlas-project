import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ObservabilityPanel } from "./ObservabilityPanel";

const metrics = {
  available: true,
  workflows: {
    total: 4,
    success: 3,
    failure: 1,
    pending: 0,
    rejected: 0,
    duration_count: 4,
    duration_p50_ms: 1200,
    duration_p95_ms: 2100,
  },
  agents: { researcher: { count: 2, p50_ms: 64, p95_ms: 95 } },
  llm: {
    calls: 8,
    input_tokens: 1200,
    output_tokens: 500,
    total_tokens: 1700,
    usage_status: "complete",
    usage_missing_calls: 0,
    estimated_cost_known_usd: 0.012,
    cost_status: "estimated",
    cost_unavailable_calls: 0,
    pricing_version: "test-pricing-v1",
    models: {},
  },
  tools: {
    calls: 5,
    failures: 1,
    duration_p50_ms: 20,
    duration_p95_ms: 45,
  },
  mcp: {
    calls: 2,
    errors: 1,
    duration_p50_ms: 30,
    duration_p95_ms: 55,
  },
  retries: { total: 1, by_component: { llm: 1 } },
  approvals: { rejected: 1 },
  stop_reasons: { final: 3, error: 1 },
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ObservabilityPanel", () => {
  it("renders actual metrics returned by the authenticated endpoint", async () => {
    const fetch = vi.fn(async () =>
      new Response(JSON.stringify(metrics), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetch);
    render(<ObservabilityPanel token="test-token" />);

    expect(await screen.findByText("Workflow latency")).toBeInTheDocument();
    expect(screen.getByText("1200 ms")).toBeInTheDocument();
    expect(screen.getByText("Tool p95")).toBeInTheDocument();
    expect(screen.getByText("MCP p95")).toBeInTheDocument();
    expect(screen.getByText("researcher p50 / p95")).toBeInTheDocument();
    expect(screen.getByText("64 ms / 95 ms")).toBeInTheDocument();
    expect(screen.getByText("1,200")).toBeInTheDocument();
    expect(screen.getByText("$0.012")).toBeInTheDocument();
    expect(screen.getByText(/test-pricing-v1/)).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/observability\/metrics$/),
      expect.objectContaining({
        headers: { Authorization: "Bearer test-token" },
        signal: expect.any(AbortSignal),
      }),
    );
  });

  it("shows a clear empty state when no workflow telemetry has been collected", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ...metrics,
            available: false,
            workflows: { ...metrics.workflows, total: 0 },
          }),
          { status: 200 },
        ),
      ),
    );
    render(<ObservabilityPanel token="test-token" />);

    expect(
      await screen.findByText(
        "No completed workflow telemetry has been collected in this API process yet.",
      ),
    ).toBeInTheDocument();
  });

  it("shows an unavailable state when signed out or the endpoint fails", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    render(<ObservabilityPanel token={null} />);
    expect(
      await screen.findByText(
        "Observability metrics are unavailable. Sign in and check the API connection.",
      ),
    ).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });
});
