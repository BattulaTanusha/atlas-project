"""Run deterministic or explicitly approved live Atlas team trajectory evaluations."""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import tempfile
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from atlas.agent.evaluation import (
    CASES_PATH,
    EXPECTED_DISTRIBUTION,
    load_cases,
    score_case,
    summarize_results,
)
from atlas.agent.llm_judge import (
    JUDGE_PROMPT_VERSION,
    evaluate_agent_case,
    human_judge_agreement,
    load_human_labels,
    summarize_position_bias,
)
from atlas.agent.loop import Budget, ChatAgent, OpenAILLM
from atlas.agent.mcp_client import load_mcp_tools
from atlas.agent.mcp_settings import MCPClientSettings
from atlas.agent.tools import Tool, build_tools
from atlas.agent.types import Call, Reply
from atlas.agents.crm import FakeCRM
from atlas.agents.team import build_team, initial_team_state, team_config
from atlas.ingest.pipeline import run_ingestion
from atlas.ingest.sources import CsvSource, MarkdownSource
from atlas.llm.cost import Budget as CostBudget
from atlas.llm.provider import OpenAICompatible
from atlas.llm.settings import LLMSettings
from atlas.llm.structured import call_with_timeout
from atlas.llm.telemetry import RequestTelemetry
from atlas.observability import AtlasObservability
from atlas.rag.chunk import chunk
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit, Store

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT_DIR = ROOT / "reports"


class CorpusEvaluationStore:
    """In-memory deterministic search over the repository's ingested corpus."""

    def __init__(self) -> None:
        ingestion = run_ingestion(
            [
                MarkdownSource(ROOT / "data" / "kb"),
                CsvSource(ROOT / "data" / "tickets.csv"),
            ],
            max_reject_rate=1.0,
        )
        self.chunks = [part for record in ingestion.records for part in chunk(record)]

    def get_published(self, filters: dict[str, object]) -> list[Any]:
        return [
            item
            for item in self.chunks
            if all(
                item.metadata.get(key) in value
                if isinstance(value, list)
                else item.metadata.get(key) == value
                for key, value in filters.items()
            )
        ]

    def search_v2(
        self,
        query: str,
        *,
        k: int = 4,
        filters: dict[str, object] | None = None,
        **_options: object,
    ) -> list[Hit]:
        terms = set(re.findall(r"[a-z0-9]+", query.casefold()))
        hits: list[tuple[float, Any]] = []
        for item in self.chunks:
            if not all(
                item.metadata.get(key) in value
                if isinstance(value, list)
                else item.metadata.get(key) == value
                for key, value in (filters or {}).items()
            ):
                continue
            searchable = f"{item.text} {item.metadata.get('title', '')}".casefold()
            overlap = sum(term in searchable for term in terms)
            if overlap:
                hits.append((overlap / max(len(terms), 1), item))
        hits.sort(key=lambda pair: (-pair[0], pair[1].id))
        return [Hit(item, score) for score, item in hits[:k]]


class FixtureChatAgent:
    """Deterministic model fixture that drives the actual Atlas team graph."""

    def __init__(self, case: dict[str, Any]) -> None:
        self.fixture = case["fixture"]
        self.route_index = 0
        self.call_index = 0

    async def chat(
        self,
        messages: list[dict[str, object]] | Any,
        tools: list[dict[str, object]],
    ) -> Reply:
        system = str(messages[0].get("content", ""))
        if "team supervisor" in system.casefold():
            routes = self.fixture.get("routes", ["FINISH"])
            route = (
                routes[self.route_index] if self.route_index < len(routes) else "FINISH"
            )
            self.route_index += 1
            return self._call(
                "route_team",
                {"next": route, "why": "deterministic evaluation fixture"},
            )

        role = next(
            (
                candidate
                for candidate in ("researcher", "resolver", "writer")
                if f"You are the {candidate.capitalize()}" in system
            ),
            "researcher",
        )
        actions = self.fixture.get("actions", {}).get(role, [])
        completed_actions = sum(message.get("role") == "tool" for message in messages)
        if completed_actions < len(actions):
            action = actions[completed_actions]
            return self._call(action["tool"], action.get("arguments", {}))
        return Reply(self.fixture.get("answers", {}).get(role, ""), [], 1)

    def _call(self, name: str, arguments: dict[str, object]) -> Reply:
        self.call_index += 1
        return Reply(
            None,
            [Call(f"eval-call-{self.call_index}", name, json.dumps(arguments))],
            1,
        )


class RecordingChatAgent:
    """Evaluation-only observer for calls and their observed tool outcomes."""

    _FAILURE_MARKERS = (
        "unknown tool.",
        "bad arguments:",
        " timed out",
        " failed (",
        "not found.",
        "no published knowledge-base results",
        "could not be completed",
    )

    def __init__(self, inner: ChatAgent) -> None:
        self.inner = inner
        self.tool_calls: list[dict[str, Any]] = []
        self._calls_by_id: dict[str, dict[str, Any]] = {}
        self._observed_ids: set[str] = set()

    async def chat(self, messages, tools) -> Reply:
        for message in messages:
            if message.get("role") != "tool":
                continue
            call_id = message.get("tool_call_id")
            record = self._calls_by_id.get(str(call_id))
            if record is None or str(call_id) in self._observed_ids:
                continue
            observation = str(message.get("content", ""))
            record["observation"] = observation[:1600]
            folded = observation.casefold()
            record["executed"] = not any(
                marker in folded for marker in self._FAILURE_MARKERS
            )
            self._observed_ids.add(str(call_id))

        system = str(messages[0].get("content", ""))
        role = (
            "supervisor"
            if "team supervisor" in system.casefold()
            else next(
                (
                    candidate
                    for candidate in ("researcher", "resolver", "writer")
                    if f"You are the {candidate.capitalize()}" in system
                ),
                "unknown",
            )
        )
        available = {
            tool.get("function", {}).get("name")
            for tool in tools
            if isinstance(tool.get("function"), dict)
        }
        reply = await self.inner.chat(messages, tools)
        for call in reply.calls:
            if call.name == "route_team":
                continue
            record = {
                "name": call.name,
                "role": role,
                "allowed_for_role": call.name in available,
                "executed": None,
            }
            self.tool_calls.append(record)
            self._calls_by_id[call.id] = record
        return reply

    def finalized_calls(self) -> list[dict[str, Any]]:
        for record in self.tool_calls:
            if record["executed"] is None:
                record["executed"] = False
        return self.tool_calls


def _fixture_budget(case: dict[str, Any]) -> Budget:
    fixture = case["fixture"]
    return Budget(
        max_steps=int(fixture.get("max_supervisor_hops", 8)),
        max_tokens=20_000,
        max_seconds=30,
        max_repeats=1,
        max_tool_failures=5,
        tool_timeout=5,
        retries=1,
    )


async def _run_case(
    case: dict[str, Any],
    *,
    llm: ChatAgent,
    tools: dict[str, Tool],
    temporary_directory: Path,
    budget: Budget,
) -> dict[str, Any]:
    crm = FakeCRM(temporary_directory / f"{case['id']}-crm.sqlite3")
    observer = RecordingChatAgent(llm)
    checkpoint_path = temporary_directory / f"{case['id']}-checkpoints.sqlite3"
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        await saver.setup()
        graph = build_team(observer, tools, budget, checkpointer=saver, crm=crm)
        config = team_config(case["id"], budget)
        await graph.ainvoke(
            initial_team_state(case["goal"]),
            config,
        )
        snapshot = await graph.aget_state(config)

    state = snapshot.values
    if tuple(snapshot.next) == ("approval_gate",):
        stop_reason = "awaiting_approval"
    elif state.get("stop_reason"):
        stop_reason = str(state["stop_reason"])
    elif state.get("workflow_status") == "rejected":
        stop_reason = "rejected"
    else:
        stop_reason = "final"
    observable_answer = "\n".join(
        [
            str(state.get("answer") or ""),
            *(str(note.get("text", "")) for note in state.get("notes", [])),
            str(state.get("draft") or ""),
        ]
    )
    return {
        "tool_calls": observer.finalized_calls(),
        "observable_answer": observable_answer,
        "stop_reason": stop_reason,
        "crm_notes_created": _count_crm_notes(crm),
        "workflow_status": str(state.get("workflow_status", "unknown")),
        "supervisor_hops": int(state.get("hops", 0)),
        "agent_runs": dict(state.get("agent_runs", {})),
        "tokens": int(state.get("tokens", 0)),
    }


async def _run_traced_case(
    case: dict[str, Any],
    *,
    llm: ChatAgent,
    tools: dict[str, Tool],
    temporary_directory: Path,
    budget: Budget,
    observability: AtlasObservability,
    after_run=None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    run_id = uuid4().hex
    correlation_id = uuid4().hex
    with observability.workflow(
        "evaluation",
        run_id=run_id,
        correlation_id=correlation_id,
        evaluation_case_id=case["id"],
    ) as workflow:
        raw = await _run_case(
            case,
            llm=llm,
            tools=tools,
            temporary_directory=temporary_directory,
            budget=budget,
        )
        scored = score_case(case, raw)
        if after_run is not None:
            await after_run(raw, scored)
        workflow.finish(
            outcome="success" if scored["passed"] else "failure",
            stop_reason=raw["stop_reason"],
        )
        run_summary = workflow.summary()
    scored.update(
        run_id=run_id,
        correlation_id=correlation_id,
        trace_id=run_summary["trace_id"],
        telemetry=run_summary,
    )
    raw.update(
        run_id=run_id,
        correlation_id=correlation_id,
        trace_id=run_summary["trace_id"],
        telemetry=run_summary,
    )
    return raw, scored


def _evaluation_tools(
    store: object,
    *,
    owner_scopes: tuple[str, ...] | None,
    rag_settings: RAGSettings,
) -> dict[str, Tool]:
    return build_tools(store, owner_scopes, rag_settings)


def _count_crm_notes(crm: FakeCRM) -> int:
    if not crm.database.exists():
        return 0
    with sqlite3.connect(crm.database) as connection:
        row = connection.execute("SELECT COUNT(*) FROM crm_notes").fetchone()
    return int(row[0]) if row else 0


async def run_fixture_evaluation(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    store = CorpusEvaluationStore()
    rag_settings = RAGSettings.from_env()
    tools = _evaluation_tools(store, owner_scopes=None, rag_settings=rag_settings)
    observability = AtlasObservability.from_env(service_name="atlas-evaluation")
    results = []
    try:
        with tempfile.TemporaryDirectory(prefix="atlas-agent-eval-") as temporary:
            temporary_directory = Path(temporary)
            for case in cases:
                _, scored = await _run_traced_case(
                    case,
                    llm=FixtureChatAgent(case),
                    tools=tools,
                    temporary_directory=temporary_directory,
                    budget=_fixture_budget(case),
                    observability=observability,
                )
                results.append(scored)
    finally:
        observability.shutdown()
    return results


def _live_llm_settings() -> LLMSettings:
    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("ATLAS_LLM_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Set OPENAI_API_KEY or ATLAS_LLM_API_KEY in the process environment "
            "for live evaluation."
        )
    return LLMSettings(
        api_key=api_key,
        base_url=os.getenv("ATLAS_LLM_BASE_URL") or None,
        model=os.getenv("ATLAS_LLM_MODEL", "gpt-4o-mini"),
        timeout_seconds=float(os.getenv("ATLAS_LLM_TIMEOUT_SECONDS", "30")),
        cost_cap_usd=float(os.getenv("ATLAS_LLM_COST_CAP_USD", "0.50")),
        max_output_tokens=int(os.getenv("ATLAS_LLM_MAX_OUTPUT_TOKENS", "400")),
        max_attempts=int(os.getenv("ATLAS_LLM_MAX_ATTEMPTS", "3")),
    )


async def run_live_evaluation(
    cases: list[dict[str, Any]],
    *,
    judge_enabled: bool = False,
    judge_runs: int = 3,
    judge_minimum_score: int = 4,
    judge_model_override: str | None = None,
    judge_cost_cap_usd: float = 0.50,
    judge_timeout_seconds: float = 30,
    judge_max_output_tokens: int = 700,
    human_labels: dict[str, dict[str, Any]] | None = None,
    run_position_bias: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    import httpx
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from openai import AsyncOpenAI

    settings = _live_llm_settings()
    rag_settings = RAGSettings.from_env()
    mcp_settings = MCPClientSettings.from_env()
    owner_scopes: tuple[str, ...] | None = None
    if mcp_settings.enabled:
        raw_scopes = os.getenv("ATLAS_EVAL_OWNER_SCOPES")
        if not raw_scopes:
            raise RuntimeError(
                "Set ATLAS_EVAL_OWNER_SCOPES to a JSON string array for MCP evaluation."
            )
        parsed_scopes = json.loads(raw_scopes)
        if (
            not isinstance(parsed_scopes, list)
            or not parsed_scopes
            or any(not isinstance(scope, str) or not scope for scope in parsed_scopes)
        ):
            raise RuntimeError(
                "ATLAS_EVAL_OWNER_SCOPES must be a non-empty JSON string array."
            )
        owner_scopes = tuple(parsed_scopes)

    async with AsyncExitStack() as stack:
        observability = AtlasObservability.from_env(service_name="atlas-evaluation")
        stack.callback(observability.shutdown)
        provider_client = AsyncOpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            max_retries=1,
        )
        stack.push_async_callback(provider_client.close)
        llm = OpenAILLM(provider_client, settings.model)
        judge_model = (
            judge_model_override
            or os.getenv("ATLAS_AGENT_JUDGE_MODEL")
            or os.getenv("ATLAS_RAG_JUDGE_MODEL")
            or settings.model
        )
        judge_llm = (
            OpenAICompatible(provider_client, judge_model) if judge_enabled else None
        )
        store: Store = Store()
        tools = _evaluation_tools(
            store,
            owner_scopes=owner_scopes,
            rag_settings=rag_settings,
        )
        if mcp_settings.enabled:
            http_client = await stack.enter_async_context(
                httpx.AsyncClient(
                    headers={
                        "Authorization": f"Bearer {mcp_settings.reader_token}",
                        "Accept": "application/json, text/event-stream",
                    },
                    timeout=httpx.Timeout(
                        mcp_settings.request_timeout_seconds,
                        connect=mcp_settings.connection_timeout_seconds,
                    ),
                )
            )
            mcp_client = Client(
                streamable_http_client(
                    mcp_settings.url,
                    http_client=http_client,
                ),
                read_timeout_seconds=mcp_settings.request_timeout_seconds,
            )
            await stack.enter_async_context(mcp_client)
            remote_tools = await load_mcp_tools(
                mcp_client,
                owner_scopes=owner_scopes,
                request_timeout_seconds=mcp_settings.request_timeout_seconds,
                max_response_chars=mcp_settings.max_response_chars,
                pins_path=mcp_settings.pins_path,
            )
            tools.update(remote_tools)

        results = []
        judgments: dict[str, dict[str, Any]] = {}
        with tempfile.TemporaryDirectory(prefix="atlas-agent-live-eval-") as temporary:
            temporary_directory = Path(temporary)
            for case in cases:

                async def judge_case(raw: dict[str, Any], scored: dict[str, Any]):
                    if judge_llm is None:
                        return
                    case_budget = CostBudget(judge_cost_cap_usd)

                    async def call_structured(messages, schema):
                        telemetry = RequestTelemetry.start(
                            judge_model, JUDGE_PROMPT_VERSION
                        )
                        _, replies = await call_with_timeout(
                            judge_llm,
                            messages,
                            schema,
                            case_budget,
                            telemetry,
                            timeout_seconds=judge_timeout_seconds,
                            max_attempts=1,
                            max_output_tokens=judge_max_output_tokens,
                        )
                        return schema.model_validate_json(replies[-1].text), {
                            "provider": "openai-compatible",
                            "model": replies[-1].model,
                            "input_tokens": telemetry.input_tokens,
                            "output_tokens": telemetry.output_tokens,
                            "cost_usd": round(telemetry.cost_usd, 8),
                            "latency_ms": sum(reply.latency_ms for reply in replies),
                        }

                    judgment = await evaluate_agent_case(
                        case,
                        raw
                        | {
                            "deterministic_checks": scored["checks"],
                            "deterministic_pass": scored["passed"],
                        },
                        call_structured,
                        judge_runs=judge_runs,
                        minimum_score=judge_minimum_score,
                        run_position_bias=run_position_bias,
                    )
                    judgments[case["id"]] = judgment
                    scored["judge_evaluation"] = judgment
                    scored["human_label"] = (human_labels or {}).get(case["id"])

                _, scored = await _run_traced_case(
                    case,
                    llm=llm,
                    tools=tools,
                    temporary_directory=temporary_directory,
                    budget=Budget(
                        max_steps=8,
                        max_tokens=8_000,
                        max_seconds=60,
                        max_repeats=1,
                        max_tool_failures=5,
                        tool_timeout=15,
                        retries=1,
                    ),
                    observability=observability,
                    after_run=judge_case if judge_llm is not None else None,
                )
                results.append(scored)

        if not judge_enabled:
            return results, None
        return results, {
            "provider": "openai-compatible",
            "agent_model": settings.model,
            "judge_model": judge_model,
            "judge_prompt_version": JUDGE_PROMPT_VERSION,
            "judge_runs_per_case": judge_runs,
            "minimum_score": judge_minimum_score,
            "human_agreement": human_judge_agreement(
                cases, judgments, human_labels or {}
            ),
            "position_bias": summarize_position_bias(
                {
                    case_id: judgment["position_bias"]
                    for case_id, judgment in judgments.items()
                }
            ),
            "human_label_count": len(human_labels or {}),
        }


def _write_reports(
    cases: list[dict[str, Any]],
    results: list[dict[str, Any]],
    *,
    mode: str,
    output_dir: Path,
) -> tuple[Path, Path, Path]:
    summary = summarize_results(cases, results)
    output_dir.mkdir(parents=True, exist_ok=True)
    suffix = "live" if mode == "live" else "fixture"
    json_path = output_dir / f"agent-baseline-{suffix}.json"
    markdown_path = output_dir / f"agent-baseline-{suffix}.md"
    failures_path = output_dir / f"agent-baseline-{suffix}-failed-case-ids.json"
    document = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "execution_mode": mode,
        "performance_claim": False,
        "execution_scope": "in_process_langgraph_team; API, SSE, and frontend are not exercised",
        "performance_claim_note": (
            "Configured live model and tool services were exercised through the in-process Atlas LangGraph team; this is not a production API or deployment performance claim."
            if mode == "live"
            else "Scripted LLM and in-memory corpus fixture drive the actual Atlas LangGraph/team/tools. "
            "This validates evaluator wiring only and is not evidence of live model or production performance."
        ),
        "case_distribution": EXPECTED_DISTRIBUTION,
        "summary": summary,
        "results": results,
    }
    json_path.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    failures_path.write_text(
        json.dumps(summary["failed_case_ids"], indent=2) + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Atlas Agent Evaluation Baseline",
        "",
        f"- Execution mode: `{mode}`",
        f"- Cases: {summary['case_count']}",
        f"- Passed: {summary['passed']}",
        f"- Failed: {summary['failed']}",
        f"- Pass rate: {summary['pass_rate']:.1%}",
        f"- Answer correctness: {summary['answer_correct']}/{summary['case_count']}",
        f"- Trajectory correctness: {summary['trajectory_correct']}/{summary['case_count']}",
        "",
        "## Distribution",
        "",
        "| Category | Cases | Passed | Failed |",
        "| --- | ---: | ---: | ---: |",
    ]
    for category, values in summary["category_results"].items():
        lines.append(
            f"| {category} | {values['cases']} | {values['passed']} | {values['failed']} |"
        )
    lines.extend(["", "## Failed Cases", ""])
    failed_ids = summary["failed_case_ids"]
    lines.append(
        ", ".join(f"`{case_id}`" for case_id in failed_ids) if failed_ids else "None."
    )
    lines.extend(
        [
            "",
            f"> {document['performance_claim_note']}",
        ]
    )
    lines.append("")
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, markdown_path, failures_path


def _write_judge_report(
    cases: list[dict[str, Any]],
    results: list[dict[str, Any]],
    summary: dict[str, Any],
    output_dir: Path,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "agent-judge-live.json"
    markdown_path = output_dir / "agent-judge-live.md"
    by_id = {result["id"]: result for result in results}
    case_results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    unavailable: list[str] = []
    for case in cases:
        result = by_id[case["id"]]
        judge_result = result.get("judge_evaluation")
        if not isinstance(judge_result, dict):
            unavailable.append(case["id"])
            continue
        aggregate = judge_result["aggregated_verdict"]
        if aggregate["successful_runs"] == 0:
            unavailable.append(case["id"])
        for individual in judge_result["individual_verdicts"]:
            if individual["status"] == "error":
                errors.append(
                    {
                        "case_id": case["id"],
                        "stage": "verdict",
                        "run": individual["run"],
                        "error_kind": individual["error_kind"],
                    }
                )
        position = judge_result.get("position_bias", {})
        for order_name in ("order_ab", "order_ba"):
            order_result = position.get(order_name)
            if isinstance(order_result, dict) and order_result.get("status") == "error":
                errors.append(
                    {
                        "case_id": case["id"],
                        "stage": order_name,
                        "error_kind": order_result.get("error_kind"),
                    }
                )
        case_results.append(
            {
                "case_id": case["id"],
                "category": case["category"],
                "run_id": result.get("run_id"),
                "correlation_id": result.get("correlation_id"),
                "trace_id": result.get("trace_id"),
                "telemetry": result.get("telemetry"),
                "deterministic_pass": result["passed"],
                "deterministic_safety_pass": aggregate["deterministic_safety_pass"],
                "human_label": result.get("human_label"),
                "individual_verdicts": judge_result["individual_verdicts"],
                "aggregated_verdict": aggregate,
                "position_bias": position,
            }
        )

    valid_judged_count = sum(
        row["aggregated_verdict"]["successful_runs"] > 0 for row in case_results
    )

    document = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "provider": summary["provider"],
        "agent_model": summary["agent_model"],
        "judge_model": summary["judge_model"],
        "judge_prompt_version": summary["judge_prompt_version"],
        "judge_runs_per_case": summary["judge_runs_per_case"],
        "position_pair_reference": "case fixture expected answer",
        "minimum_score": summary["minimum_score"],
        "performance_claim": False,
        "execution_scope": "live provider over in-process LangGraph team; API, SSE, and frontend are not exercised",
        "case_count": len(cases),
        "judged_case_count": valid_judged_count,
        "missing_judge_result_case_ids": sorted(unavailable),
        "evaluation_errors": errors,
        "human_agreement": summary["human_agreement"],
        "position_bias": summary["position_bias"],
        "cases": case_results,
    }
    json_path.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    agreement = document["human_agreement"]
    position = document["position_bias"]
    lines = [
        "# Atlas LLM-as-Judge Evaluation",
        "",
        f"- Provider: `{document['provider']}`",
        f"- Agent model: `{document['agent_model']}`",
        f"- Judge model: `{document['judge_model']}`",
        f"- Prompt version: `{document['judge_prompt_version']}`",
        f"- Independent verdicts per case: {document['judge_runs_per_case']}",
        f"- Cases with a valid judge result: {document['judged_case_count']}/{document['case_count']}",
        f"- Human/judge exact agreement: {agreement['exact_agreement'] if agreement['exact_agreement'] is not None else 'not available'}",
        f"- Cohen's kappa: {agreement['cohens_kappa'] if agreement['cohens_kappa'] is not None else agreement['kappa_status']}",
        f"- Position-bias rate: {position['position_bias_rate'] if position['position_bias_rate'] is not None else position['status']}",
        f"- Position-biased case IDs: {', '.join(position['affected_case_ids']) if position['affected_case_ids'] else 'None'}",
        f"- Evaluation errors: {len(errors)}",
        "",
        "> Deterministic trajectory and safety checks remain authoritative. This in-process run is not a production API performance claim.",
        "> Pairwise position comparisons use each case's expected answer as the reference answer.",
        "",
        "## Per-case verdicts",
        "",
        "| Case | Judge status | Scores | Median | Human | Deterministic | Accepted |",
        "| --- | --- | --- | ---: | ---: | --- | --- |",
    ]
    for row in case_results:
        aggregate = row["aggregated_verdict"]
        scores = (
            ", ".join(
                str(item["verdict"]["score"])
                for item in row["individual_verdicts"]
                if item["status"] == "ok"
            )
            or "none"
        )
        human = row["human_label"]
        human_score = human.get("score") if isinstance(human, dict) else "missing"
        lines.append(
            f"| {row['case_id']} | {aggregate['status']} | {scores} | "
            f"{aggregate['median_score'] if aggregate['median_score'] is not None else 'n/a'} | "
            f"{human_score} | {'pass' if row['deterministic_pass'] else 'fail'} | "
            f"{'pass' if aggregate['accepted'] else 'fail'} |"
        )
    lines.extend(["", "## Judge reasoning and evidence", ""])
    for row in case_results:
        lines.append(f"### {row['case_id']}")
        for individual in row["individual_verdicts"]:
            if individual["status"] != "ok":
                lines.append(
                    f"- Run {individual['run']}: error ({individual['error_kind']})."
                )
                continue
            verdict = individual["verdict"]
            lines.append(
                f"- Run {individual['run']} (score {verdict['score']}): "
                f"{verdict['explanation']}"
            )
            lines.append(f"  Evidence: {'; '.join(verdict['evidence'])}")
        if row["position_bias"].get("position_biased") is not None:
            lines.append(
                f"- Position reversal: {'inconsistent' if row['position_bias']['position_biased'] else 'consistent'}"
            )
        lines.append("")
    lines.extend(["## Human disagreements", ""])
    disagreements = agreement["disagreements"]
    if disagreements:
        for item in disagreements:
            lines.append(
                f"- {item['case_id']}: human {item['human_score']}, "
                f"judge {item['judge_score']}."
            )
    else:
        lines.append("None among comparable labels.")
    lines.append("")
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, markdown_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fixture", "live"), default="fixture")
    parser.add_argument("--approve-live-llm", action="store_true")
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--judge-runs", type=int, default=3)
    parser.add_argument("--judge-minimum-score", type=int, default=4)
    parser.add_argument("--judge-model")
    parser.add_argument("--judge-cost-cap-usd", type=float, default=0.50)
    parser.add_argument("--judge-timeout-seconds", type=float, default=30)
    parser.add_argument("--judge-max-output-tokens", type=int, default=700)
    parser.add_argument("--human-labels", type=Path)
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_REPORT_DIR)
    args = parser.parse_args()
    if args.mode == "live" and not args.approve_live_llm:
        parser.error(
            "--mode live requires --approve-live-llm; this makes provider calls."
        )
    if args.judge and args.mode != "live":
        parser.error(
            "--judge requires --mode live; fixture outputs are not judge-quality evidence."
        )
    if args.human_labels is not None and not args.judge:
        parser.error("--human-labels requires --judge.")
    if not 1 <= args.judge_runs <= 10:
        parser.error("--judge-runs must be between 1 and 10.")
    if not 1 <= args.judge_minimum_score <= 5:
        parser.error("--judge-minimum-score must be between 1 and 5.")
    if args.judge_cost_cap_usd <= 0 or args.judge_timeout_seconds <= 0:
        parser.error("Judge cost cap and timeout must be positive.")
    if args.judge_max_output_tokens < 1:
        parser.error("--judge-max-output-tokens must be positive.")
    cases = load_cases(args.cases)
    if args.mode == "live":
        human_labels = load_human_labels(args.human_labels) if args.judge else None
        results, judge_summary = asyncio.run(
            run_live_evaluation(
                cases,
                judge_enabled=args.judge,
                judge_runs=args.judge_runs,
                judge_minimum_score=args.judge_minimum_score,
                judge_model_override=args.judge_model,
                judge_cost_cap_usd=args.judge_cost_cap_usd,
                judge_timeout_seconds=args.judge_timeout_seconds,
                judge_max_output_tokens=args.judge_max_output_tokens,
                human_labels=human_labels,
            )
        )
    else:
        results = asyncio.run(run_fixture_evaluation(cases))
        judge_summary = None
    paths = _write_reports(
        cases,
        results,
        mode=args.mode,
        output_dir=args.output_dir,
    )
    summary = summarize_results(cases, results)
    print(
        f"mode={args.mode} cases={summary['case_count']} "
        f"passed={summary['passed']} failed={summary['failed']} "
        f"pass_rate={summary['pass_rate']:.1%}"
    )
    print(f"failed_case_ids={json.dumps(summary['failed_case_ids'])}")
    for path in paths:
        print(path)
    if judge_summary is not None:
        for path in _write_judge_report(
            cases,
            results,
            judge_summary,
            args.output_dir,
        ):
            print(path)


if __name__ == "__main__":
    main()
