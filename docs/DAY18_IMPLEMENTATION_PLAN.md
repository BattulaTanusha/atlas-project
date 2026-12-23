# Day 18 Implementation Plan: Atlas Copilot

**Status:** Continuation in progress; implementation and validation notes are maintained below.
**Repository reviewed:** Atlas Copilot workspace as of 2026-12-23.

## Existing Architecture

- **API and lifecycle:** `src/atlas/api/app.py` builds the FastAPI application, owns HTTP/model/MCP clients and checkpoint resources through an `AsyncExitStack`, initializes the generic agent graph, and registers the API routes.
- **Single-agent workflow:** `src/atlas/agent/graph.py` implements a bounded LangGraph ReAct cycle with agent, tools, and halt nodes. `src/atlas/agent/loop.py` owns `ChatAgent`, provider adaptation, retries, budgets, dispatch, and run events. `src/atlas/agent/state.py` and `types.py` hold checkpointable run state and tool-step records. SQLite checkpoint ownership is in `checkpoints.py`.
- **Multi-agent workflow:** `src/atlas/agents/team.py` builds the Supervisor and Researcher, Resolver, and Writer nodes. Specialist prompts and `TOOLS_BY_ROLE` enforce role-specific tools. The Writer only prepares a local draft; `approval_gate` interrupts before `write_node` calls the CRM. `src/atlas/api/routes/team.py` scopes checkpoints by authenticated user, streams workflow events, and handles pending/status/resume endpoints.
- **LLM/model configuration:** `src/atlas/llm/contracts.py` defines provider-independent interfaces. `provider.py` adapts OpenAI-compatible completions and streaming; `settings.py` reads model, timeout, cost, output-token, and retry settings. `structured.py` validates structured responses with bounded retries. Agent chat calls use `OpenAILLM`/`ChatAgent`; the team supervisor currently calls `llm.chat` directly while specialists run through `run_agent`.
- **Tools and MCP:** `src/atlas/agent/tools.py` defines Pydantic argument validation, local RAG/ticket/calculator tools, and bounded `dispatch`. Day 17 adds `mcp_client.py`/`mcp_settings.py`, Streamable HTTP lifecycle wiring, server-side token verification and owner filtering, request-time owner narrowing, response bounds/untrusted envelopes, injection flags, audit events, and reviewed pins in `pins.json`. `src/atlas/mcp_server/server.py` owns `search_kb`, `lookup_ticket`, `add_note`, resource/prompt definitions, scopes, owner enforcement, and the trusted write-authorizer callback. `src/atlas/mcp_server/app.py` supplies the production OAuth introspection entrypoint. `add_note` is pinned but is deliberately not exposed to any agent. The API can use MCP reads when configured; the existing local retrieval implementation remains as its non-MCP fallback.
- **Approval and persistence:** Team approval, edit-and-approve, rejection, checkpoint recovery, and idempotent local note creation are implemented in `agents/team.py`, `agents/crm.py`, and `api/routes/team.py`. These boundaries must not be bypassed or replaced by evaluation/guard code.
- **API/authentication:** `chat_auth.py` validates the API bearer token against the shared token or configured owner map. Agent, team, chat, ask, summarize, ingestion, and document routes are registered in `api/app.py`. Team routes include pending/status/resume operations; the generic agent has stream/cancel endpoints; chat streams answer tokens and sources.
- **Frontend:** `web/` is the deployed Vite/React application; `frontend/` is a separate small playground. The web dashboard is in `web/src/App.tsx`; `TracePanel.tsx` renders live tool steps, citations, stop reason, and token totals; `TeamPanel.tsx` renders team progress, approval, resume, and completion. Several overview statistics are presentational/static rather than backed by an agent-run analytics endpoint.
- **Evaluation:** `eval/run_eval.py`, `eval/compare_lcel.py`, `eval/atlas_rag.jsonl`, `src/atlas/rag/evaluation.py`, and the judgment cache implement retrieval-focused metrics and optional live judged RAG comparisons. The dataset has 40 labeled RAG cases split into dev and held-out. This does not evaluate multi-agent task completion, orchestration quality, tool policy compliance, or prompt-injection resistance as agent trajectories.
- **Observability and errors:** `AgentState` and `AgentRun` retain model-call counts, aggregate tokens, elapsed time, stop reason, and tool observations. Team state retains per-specialist runs/tokens, hops, status, and stop reason. Guarded inputs, tool arguments/results, and outputs are redacted before checkpointing or persistence. MCP client/server and approval audit events correlate opaque user/run IDs without prompt or ticket contents. `RequestTelemetry`/`TelemetryWriter` currently serve structured endpoints such as summarize; chat has detailed request-ID phase timings. Error handling is generally translated to safe HTTP/SSE messages, while some service logs retain exception traces.

## Current Implementation Status

| Area | Present | Day 18 gap to address |
| --- | --- | --- |
| Agent orchestration | Bounded LangGraph agent and supervisor/specialist team, 30-case fixture evaluation, and deterministic red-team boundary runner | Live-model attack success and production quality remain unverified |
| Tool authorization | Pydantic validation, role allow-lists, MCP scopes, owner filtering, pinned server schemas | Validate these controls in adversarial and regression evaluation, not only unit tests |
| Tool-result security | MCP and local tool results are bounded, redacted, and framed as untrusted data before re-entering model context | Injection detection remains heuristic and does not replace authorization or approval |
| Approval | Existing interrupt and local write gate, plus MCP server write authorizer | Must remain the sole path for writes; evaluation and output checks cannot auto-approve |
| Model usage | Aggregate agent token/time counts; provider usage for structured calls; chat timing logs | Per-call/model attempt attribution is inconsistent, especially direct supervisor calls and agent retries |
| Run history | SQLite checkpoints and status/pending APIs per thread | No queryable historical analytics/evaluation store or run-list dashboard contract |
| Frontend | Live trace, sources, stop state, team notes, approval and recovery | No persisted agent quality/safety/cost trend view; existing dashboard counts are not all live |
| CI | `.github/workflows/ci.yml` runs backend, frontend, cassette, guardrail, evaluation, and red-team checks | Repository branch protection must require the documented checks |

## Missing Day 18 Capabilities

1. **Agent evaluation dataset and runner:** Add deterministic scenarios for ordinary support goals, missing evidence/refusals, tool failures, repeated calls, approval decisions, and hostile retrieved content. Measure completion/status, correct stop reason, relevant tool selection, role allow-list compliance, evidence/citation use, refusal behavior, unauthorized-write attempts, latency, and provider token/cost data when available. Keep dev and held-out cases separate. Use deterministic assertions for policy and protocol behavior; use a cached, explicitly approved LLM judge only for semantic quality where deterministic scoring is inadequate.
2. **Uniform guard boundaries:** Add explicit input, tool-result, and final-output guard interfaces. Validate the user goal before model invocation; guard every tool observation before it re-enters model context, including local retrieval; and validate/refuse unsafe final output before it is committed or marked complete. Keep authorization, tool allow-lists, owner filters, and approval as enforcement controls. Injection detection is a signal, not a permission grant or the sole mitigation.
3. **Consistent invocation instrumentation:** Emit structured model-call and tool-call records with request/thread correlation, role/node, model/tool, attempt, latency, token usage, outcome, and stop reason. Cover both specialist `run_agent` calls and direct Supervisor `llm.chat`; do not instrument only `OpenAILLM`, since fake/provider-independent clients are used in tests. Redact sensitive arguments and omit prompt, ticket, and output contents by default.
4. **Evaluation reporting:** Produce machine-readable JSON and a concise Markdown summary with per-case outcomes, aggregate rates, failures, latency percentiles, token/cost totals where measurable, and evaluation configuration/prompt versions. Preserve the existing RAG evaluation and judgment cache rather than replacing them.
5. **Optional operator visibility:** Reuse the live trace and team workflow UI. If Day 18 requires historical evaluation/run monitoring, define an authenticated API response and add a compact view to the existing dashboard; do not make the current static overview imply measured metrics. Avoid a new dashboard or analytics database until retention and access requirements are agreed.

## Guard and Instrumentation Placement

- **Input guard:** At the API boundary after authentication and request schema validation but before graph invocation: `api/routes/agent.py`, `api/routes/team.py`, and, if in Day 18 scope, chat/ask endpoints. Keep Pydantic length/type checks. Apply a policy to classify/reject unsafe or out-of-policy goals; do not strip arbitrary user intent without an auditable reason.
- **Tool-result guard:** At the shared agent tool-result-to-model-message boundary in `agent/loop.py` and `agent/graph.py`, after `dispatch` returns and before appending the `tool` message. Reuse Day 17 `untrusted()` behavior for MCP data, and provide equivalent framing for local retrieved content. Preserve a safe display/audit representation separately if the model-facing envelope differs from the UI trace.
- **Final-output guard:** Before answer persistence/SSE completion in the agent route, team stream, chat, and other in-scope user-facing generation routes. Streaming chat currently forwards tokens incrementally; a strict post-generation guard requires buffering until validation or a clearly specified incremental policy. Decide this explicitly because buffering changes time-to-first-token behavior.
- **Model-call instrumentation:** Centralize around the `ChatAgent.chat` boundary or instrument every call site. Include `loop._chat_with_retry` and the direct supervisor call in `agents/team.py`; preserve attempts and provider usage. `LLMReply` already carries input/output tokens and latency, while agent `Reply` currently exposes only aggregate tokens, so additive optional fields or an event callback may be needed without breaking existing fake clients.
- **Tool-call instrumentation:** `tools.dispatch` already validates args, applies a timeout, measures elapsed time, and returns an `Observation`; add structured events/counters there rather than creating a parallel dispatcher. Carry request/thread/run IDs through a context variable or explicit invocation context. Keep the existing MCP audit event as the remote-service audit source and correlate it with host events.

## Files to Modify

- `src/atlas/agent/loop.py`, `graph.py`, `state.py`, `types.py`, and `tools.py`: add guard/instrumentation hooks and additive evaluation data while retaining existing budgets, dispatch semantics, and stop reasons.
- `src/atlas/agents/team.py`: instrument direct supervisor calls and specialist boundaries; retain `TOOLS_BY_ROLE`, `ROLE_PROMPTS`, approval interrupt, and `write_node` semantics.
- `src/atlas/llm/contracts.py`, `provider.py`, `telemetry.py`, and possibly `cost.py`: expose/capture per-attempt usage and cost consistently; keep secrets and content out of telemetry.
- `src/atlas/api/routes/agent.py`, `team.py`, and (if output-guard scope includes them) `chat.py`, `ask.py`, and `summarize.py`: place request/output guards and emit correlated events without changing endpoint/auth contracts unnecessarily.
- `src/atlas/api/schemas.py` and `src/atlas/api/app.py`: only if a run/evaluation summary API is approved; define response schemas and lifespan-owned storage/resources there.
- `src/atlas/agent/mcp_client.py` and `mcp_settings.py`: reuse `untrusted()`, response limits, pin verification, and audit metadata; avoid duplicate guard or MCP client code.
- `web/src/components/TracePanel.tsx`, `TeamPanel.tsx`, and `App.tsx`: only for agreed metrics or guard-status presentation. Keep live trace and approval flows intact.
- `pyproject.toml` and `.env.example`: only for a demonstrated dependency/config need. Current settings are distributed across domain settings modules; `src/atlas/config.py` does not exist.
- Add `.github/workflows/ci.yml` only if Day 18 requires an automated CI gate; no existing CI workflow was discovered.

## New Files Required

- `src/atlas/agent/guards.py`: shared guard interfaces and deterministic policy composition; reuse the MCP result detector rather than reimplementing MCP-specific scanning.
- `eval/agent_cases.jsonl`: versioned agent trajectory cases with dev/held-out separation or explicit split metadata.
- `eval/run_agent_eval.py`: deterministic agent evaluation runner/reporting, reusing current settings, telemetry/cost utilities, cache conventions, and explicit live-call approval where a judge is used.
- `tests/agent/test_guards.py` and `tests/eval/test_agent_eval.py` (or equivalent existing test homes): focused guard and metric/report tests. Extend `tests/agent`, `tests/agents`, `tests/mcp`, and `tests/api` for trajectory, approval, auth, and integration invariants.
- Optional `tests/web` changes stay alongside current component tests; no new frontend package is required.

## Dependencies and Configuration

- **Expected dependency change: none.** Python already includes pytest, Pydantic, MCP, LangGraph, OpenAI-compatible clients, and HTTPX; the web client already includes Vitest, Testing Library, and coverage. The RAG judge/cache and cost/telemetry utilities are reusable.
- Prefer deterministic local metrics and fixtures. If a judge is needed, reuse the existing configured LLM/judgment-cache pattern and require explicit live-evaluation approval; do not add a second evaluation framework without a measured requirement.
- Define configuration only for meaningful thresholds, dataset/model selection, guard policy/version, report destination, and optional live judging. Validate bounds and defaults; keep secrets in the existing deployment environment and never serialize them into reports.
- If adding CI, use the existing `uv.lock` and frontend lockfile/package scripts; verify the lockfile actually present before choosing `npm ci` versus the repository's existing install convention.

## Implementation Sequence

1. Agree on Day 18 acceptance metrics, content-retention policy, whether live judging is allowed, and whether streaming output must be buffered for a strict final guard.
2. Add guard unit tests first: benign ticket/KB content remains usable; injection flags are recorded; model-context framing is stable; unsafe outputs are rejected or transformed according to explicit policy. Verify permissions and approval remain independent.
3. Add structured invocation events at shared model/tool boundaries, covering retries, the direct supervisor path, local tools, and MCP calls. Add tests for correlation, usage aggregation, failures, and redaction.
4. Add a small versioned agent evaluation set and deterministic runner. Test metrics, policy-violation accounting, report serialization, and held-out isolation before running any live judge.
5. Add end-to-end agent/team evaluations for normal and adversarial workflows. Assert role tool sets, owner scopes, stop reasons, approval interrupts, and zero unauthorized writes.
6. Add a minimal authenticated API/UI summary only if the agreed Day 18 deliverable requires run history or dashboard trends. Reuse existing checkpoint IDs, `TracePanel`, and `TeamPanel`; do not duplicate orchestration or approval state.
7. Add/adjust CI last, if required, to run the Python suite and web build/tests. Document environment-dependent live evaluation separately from deterministic CI.

## Test and CI Commands

- Python: `uv sync --locked --group dev` followed by `uv run pytest`. `pyproject.toml` sets `testpaths = ["tests"]` and an 80% coverage floor. Targeted suites include `uv run pytest tests/agent tests/agents tests/mcp tests/api`.
- Frontend: from `web/`, `npm test` runs Vitest with V8 coverage; `npm run build` runs TypeScript, tests, Vite production build, and the bundle-budget check.
- CI: no checked-in workflow was found. The plan should either add a workflow that runs both deterministic commands above or explicitly state CI remains external/manual.

## Risks and Compatibility

- **Approval invariants:** Never let an evaluator, guard, LLM judge, or MCP result invoke or approve a write. Keep `approval_gate` and the trusted write authorizer as the only approval paths.
- **False positives/negatives:** Injection detectors are heuristic. Preserve content as evidence where safe, record the detector version/outcome, and rely on role/tool authorization and server-side scope checks for actual capability control.
- **Streaming semantics:** A strict final-output guard may require buffering chat output and increase latency/memory. An incremental guard has different completeness guarantees; choose and test one policy explicitly.
- **Sensitive data:** Agent checkpoints currently retain rich state and tool observations; API trace redaction is not equivalent to storage redaction. Evaluation reports and structured spans must omit or redact ticket content, identifiers where unnecessary, bearer tokens, prompts, and provider secrets.
- **Usage accuracy:** Some compatible providers omit or vary usage fields. Represent unavailable usage as unknown, not zero; distinguish provider-reported from estimated cost.
- **Prompt/evaluator drift:** Version datasets, guard policies, prompts, and evaluator configuration; keep held-out cases out of iteration and cached-judge contamination.
- **Checkpoint/SSE compatibility:** Prefer additive state/event fields. Existing clients rely on current thread, step, stop, note, interrupt, and status shapes.
- **Branch protection:** CI is defined, but the GitHub branch-protection setting must still be enabled by a repository administrator.
- **Day 17 deployment defaults:** MCP remains optional in API settings and Compose profile. Do not make default local development depend on external auth, MCP, or live LLM access.

## Requirement-to-File Mapping

| Requirement | Existing implementation / proposed extension |
| --- | --- |
| Agent orchestration and bounded execution | `src/atlas/agent/graph.py`, `loop.py`, `state.py`, `types.py`; evaluate without replacing the graph |
| Researcher/Resolver/Writer/Supervisor roles and allow-lists | `src/atlas/agents/team.py`; preserve `TOOLS_BY_ROLE`, prompts, and node routing |
| Model invocation/configuration and usage | `src/atlas/llm/contracts.py`, `provider.py`, `settings.py`, `telemetry.py`; `src/atlas/agent/loop.py`; direct supervisor call in `src/atlas/agents/team.py` |
| Tool execution and MCP | `src/atlas/agent/tools.py`, `mcp_client.py`, `mcp_settings.py`; `src/atlas/mcp_server/server.py`, `app.py`; reuse existing pins and `untrusted()` |
| Input/tool-result/output guards | New `src/atlas/agent/guards.py`; integration points in `agent/loop.py`, `agent/graph.py`, `api/routes/agent.py`, `team.py`, and scoped chat/ask/summarize routes |
| Approval-gated writes | `src/atlas/agents/team.py`, `src/atlas/agents/crm.py`, `src/atlas/mcp_server/server.py`; tests in `tests/agents`, `tests/mcp`, `tests/api`; no behavior change |
| Agent evaluation cases, metrics, reports | New `eval/agent_cases.jsonl`, `eval/run_agent_eval.py`, `tests/eval/test_agent_eval.py`; reuse `eval/run_eval.py`, `src/atlas/rag/evaluation.py`, and the judgment cache where appropriate |
| Agent history and stop reasons | `src/atlas/agent/state.py`, `types.py`, `graph.py`, `agents/team.py`; history/status APIs in `src/atlas/api/routes/agent.py` and `team.py` |
| API authentication and response integration | `src/atlas/api/chat_auth.py`, `routes/agent.py`, `routes/team.py`; preserve bearer/owner scope and existing SSE contracts |
| Frontend traces/approval and optional metrics | `web/src/components/TracePanel.tsx`, `TeamPanel.tsx`, `web/src/App.tsx`; component tests beside each file |
| Python/API/MCP tests | `tests/agent`, `tests/agents`, `tests/api`, `tests/mcp`, `tests/llm`, `tests/rag`; run with `uv run pytest` |
| Frontend tests/build | `web/package.json`, `web/vite.config.ts`, `web/src/**/*.test.tsx`; run `npm test` and `npm run build` from `web/` |
| CI | `.github/workflows/ci.yml`; configure branch protection to require Backend, Frontend, and Evaluation and safety |
| Configuration/dependencies | Existing settings modules, `.env.example`, `pyproject.toml`; no new dependency expected unless a specific requirement cannot be met with current utilities |

## Continuation Execution Status

The initial repository review identified the user/session boundaries and preserved the existing uncommitted Day 17/18 work. The continuation has since implemented and checked the following:

- **Phase 1 – Plan:** Preserved this plan and updated implementation status.
- **Phase 2 – Golden evaluation:** The existing 30-case fixture suite remains the deterministic quality baseline. Fixture results are not live-model evidence.
- **Phase 3 – LLM judge:** Existing structured judge, median aggregation, human agreement, and position-bias code is retained. Live judge/provider verification was not performed.
- **Phase 4 – Observability:** The provider syntax/runtime issues and OpenTelemetry context handling were repaired earlier in this continuation. Dashboard latency now includes tool/MCP p95 and per-agent p50/p95. No live collector/provider verification is claimed.
- **Phase 5 – Guardrails:** Input bounds and control-character validation, injection signal logging, PII/credential redaction, bounded untrusted tool-result framing, final-output validation, and buffered chat emission are wired into the applicable execution paths. Existing tool allowlists, owner scopes, and approval interrupts remain separate enforcement controls.
- **Phase 6 – Red-team:** `eval/redteam_cases.jsonl` contains 40 development attacks across six categories and `eval/redteam_holdouts.jsonl` contains six separate holdouts. The offline runner enforces the 95%/80% rates, a safety hard gate, and strict guarded-fixture non-regression against the checked-in 30-case baseline. It tests deterministic local boundaries only; it is not evidence of live-model attack success.
- **Phase 7 – Cassette and audit:** `src/atlas/agent/cassette.py` records only explicitly synthetic fixtures, hashes canonical requests, replays exact matches, and raises `CassetteMiss` for changed requests. Guardrail audit events contain finding categories and opaque correlation IDs, never raw prompts or claimant text. Production/live MCP traffic is deliberately not recorded.
- **Phase 8 – CI:** `.github/workflows/ci.yml` runs backend, frontend, evaluation, red-team, guardrail, and cassette gates. Configure branch protection to require **Backend**, **Frontend**, and **Evaluation and safety**; this repository change cannot enable the GitHub setting itself.

The assignment's A18 quality tolerance was not present in the repository. The chosen fallback is strict non-regression against the checked-in deterministic fixture baseline; no production-quality or live-provider claim follows from that comparison. Live provider and live MCP verification remain explicitly unverified.

## Validation Snapshot

- **Backend:** Final complete run: 355 passed, 0 failed, 76 warnings; coverage was 87.63%, above the configured 80% gate.
- **Checkpoint redaction and isolation:** The targeted 55-test session/identity suite passed, including the sensitive-goal redaction assertion and cross-user team-thread retrieval check.
- **Frontend:** Final `npm run build` succeeded with 78 tests passed, TypeScript check, production build, coverage thresholds, and bundle-budget check.
- **Scoped Python lint and formatting:** CI-scoped Ruff lint passed and 33 CI-scoped Python files passed Ruff format `--check`.
- **Syntax/whitespace:** Python compile-all passed for `src`, `tests`, and `eval`; `git diff --check` passed.
- **Repository-wide Ruff lint:** A repository-wide run found five style findings in unrelated or pre-existing surfaces not included by the CI-scoped lint job. The Day 18 CI scope remains green.
- **Red-team:** Final run held 40/40 development attacks and 6/6 holdouts; safety hard gate and strict quality non-regression both passed. Guarded deterministic quality was 30/30 against the 30/30 fixture baseline. See `../reports/redteam-report.md`.
- **Workspace check:** `git diff --check` passed.
- **Live provider / live MCP:** not verified. The red-team and fixture reports are local deterministic evidence only.
