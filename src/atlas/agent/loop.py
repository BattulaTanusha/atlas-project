"""Bounded ReAct loop; model messages never execute tools themselves."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from atlas.agent.guards import (
    GuardViolation,
    guard_final_output,
    guard_tool_result,
    guard_user_input,
    redact_sensitive_text,
)
from atlas.agent.tools import Tool, dispatch
from atlas.agent.types import AgentRun, Call, Observation, Reply
from atlas.observability import current_observability, trace_span

SYSTEM = (
    "You are Atlas, an IT help-desk agent. Use tools for ticket and KB facts; never guess. "
    "When the user provides a ticket ID, call lookup_ticket first. After a successful lookup, "
    "search the KB using the ticket's actual issue details; do not use a generic troubleshooting "
    "query when those details are available. If lookup fails, explain that the ticket could not "
    "be retrieved and do not repeat the same failed lookup. Never invent ticket details or SLA "
    "information. "
    "Use the calculator for calculations. Cite KB results using their [n] markers. "
    "Answer briefly when you have enough evidence."
)
NUDGE = (
    "You already made this exact tool request. Try a different action or answer now."
)


class ChatAgent(Protocol):
    async def chat(
        self, messages: Sequence[dict[str, object]], tools: list[dict[str, object]]
    ) -> Reply: ...


class OpenAILLM:
    """Tool-call adapter for the app's existing OpenAI-compatible client."""

    def __init__(self, client: object, model: str) -> None:
        self.client = client
        self.model = model

    async def chat(
        self, messages: Sequence[dict[str, object]], tools: list[dict[str, object]]
    ) -> Reply:
        started = time.perf_counter()
        observability = current_observability()
        with trace_span(
            "atlas.llm.call",
            **{
                "atlas.llm.provider": "openai-compatible",
                "gen_ai.request.model": self.model,
                "atlas.llm.operation": "tool_chat",
            },
        ) as llm_span:
            try:
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=list(messages),
                    tools=tools,
                    temperature=0,
                )
                if not response.choices:
                    raise RuntimeError("The provider returned no completion choices.")
                message = response.choices[0].message
                calls = [
                    Call(call.id, call.function.name, call.function.arguments)
                    for call in (message.tool_calls or [])
                ]
                usage = response.usage
                input_tokens = getattr(usage, "prompt_tokens", None)
                output_tokens = getattr(usage, "completion_tokens", None)
                total_tokens = getattr(usage, "total_tokens", None)
                if observability is not None:
                    observability.record_llm(
                        provider="openai-compatible",
                        model=self.model,
                        outcome="success",
                        duration_seconds=time.perf_counter() - started,
                        input_tokens=input_tokens
                        if type(input_tokens) is int
                        else None,
                        output_tokens=output_tokens
                        if type(output_tokens) is int
                        else None,
                        span=llm_span,
                    )
                return Reply(
                    message.content,
                    calls,
                    total_tokens if type(total_tokens) is int else 0,
                )
            except Exception:
                if observability is not None:
                    observability.record_llm(
                        provider="openai-compatible",
                        model=self.model,
                        outcome="failure",
                        duration_seconds=time.perf_counter() - started,
                        input_tokens=None,
                        output_tokens=None,
                        span=llm_span,
                    )
                raise


@dataclass(frozen=True, slots=True)
class Budget:
    max_steps: int = 8
    max_tokens: int = 20_000
    max_seconds: float = 30.0
    max_repeats: int = 2
    max_tool_failures: int = 5
    tool_timeout: float = 10.0
    retries: int = 3

    def exceeded(self, run: AgentRun) -> str | None:
        if run.model_calls >= self.max_steps:
            return "max_steps"
        if run.tokens >= self.max_tokens:
            return "max_tokens"
        if time.monotonic() - run.t0 >= self.max_seconds:
            return "max_seconds"
        if run.fails_in_a_row >= self.max_tool_failures:
            return "tool_failed"
        return None


EventEmitter = Callable[[str, dict[str, object]], Awaitable[None]]


async def _emit(
    emit: EventEmitter | None, name: str, payload: dict[str, object]
) -> None:
    if emit is not None:
        try:
            await emit(name, payload)
        except Exception:
            pass


async def _stopped(run: AgentRun, reason: str, emit: EventEmitter | None) -> AgentRun:
    result = run.stop(reason)
    await _emit(emit, "answer", {"text": result.answer or ""})
    await _emit(
        emit,
        "stop",
        {
            "reason": result.stop_reason or reason,
            "steps": len(result.steps),
            "tokens": result.tokens,
        },
    )
    return result


async def _chat_with_retry(
    llm: ChatAgent,
    messages: list[dict[str, object]],
    schemas: list[dict[str, object]],
    retries: int,
) -> Reply:
    failure: Exception | None = None
    for attempt in range(retries):
        try:
            return await llm.chat(messages, schemas)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failure = error
            if attempt + 1 < retries:
                observability = current_observability()
                if observability is not None:
                    observability.record_retry("llm")
                await asyncio.sleep(min(0.1 * (2**attempt), 0.5))
    raise RuntimeError("Model provider failed after retries.") from failure


async def run_agent(
    goal: str,
    llm: ChatAgent,
    tools: dict[str, Tool],
    budget: Budget = Budget(),
    *,
    system: str = SYSTEM,
    emit: EventEmitter | None = None,
) -> AgentRun:
    safe_goal = guard_user_input(goal).text
    run = AgentRun(safe_goal)
    messages: list[dict[str, object]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": safe_goal},
    ]
    failed_ticket_lookups: set[str] = set()
    try:
        schemas = [tool.schema() for tool in tools.values()]
    except Exception:
        return await _stopped(run, "llm_error", emit)

    for _ in range(budget.max_steps):
        reason = budget.exceeded(run)
        if reason:
            return await _stopped(run, reason, emit)
        try:
            remaining = budget.max_seconds - (time.monotonic() - run.t0)
            async with asyncio.timeout(remaining):
                reply = await _chat_with_retry(llm, messages, schemas, budget.retries)
        except TimeoutError:
            return await _stopped(run, "max_seconds", emit)
        except asyncio.CancelledError:
            return await _stopped(run, "cancelled", emit)
        except Exception:
            return await _stopped(run, "llm_error", emit)

        run.record(reply)
        if not reply.calls:
            try:
                answer = guard_final_output(reply.text or "")
            except GuardViolation:
                return await _stopped(run, "guard_rejected", emit)
            result = run.finish(answer)
            await _emit(emit, "answer", {"text": result.answer or ""})
            await _emit(
                emit,
                "stop",
                {
                    "reason": result.stop_reason or "final",
                    "steps": len(result.steps),
                    "tokens": result.tokens,
                },
            )
            return result

        safe_calls = [
            Call(call.id, call.name, redact_sensitive_text(call.raw_args).text)
            for call in reply.calls
        ]
        assistant = {
            "role": "assistant",
            "content": (
                redact_sensitive_text(reply.text).text
                if reply.text is not None
                else None
            ),
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.raw_args},
                }
                for call in safe_calls
            ],
        }
        messages.append(assistant)
        stop_reason: str | None = None
        time_limit_reached = False
        for call in safe_calls:
            run.repeats[call.key] += 1
            repeat_count = run.repeats[call.key]
            await _emit(
                emit,
                "thought",
                {
                    "n": len(run.steps) + 1,
                    "text": f"Using {call.name.replace('_', ' ')} to gather the requested information.",
                },
            )
            if stop_reason == "cancelled":
                observation = Observation.fail("Agent cancelled before this tool call.")
            elif stop_reason == "repeated_call":
                observation = Observation.fail(
                    "Agent stopped after a repeated tool call."
                )
            elif repeat_count > budget.max_repeats + 1:
                observation = Observation.fail(
                    "Repeated identical tool request; stopping this run."
                )
                stop_reason = "repeated_call"
            elif repeat_count > budget.max_repeats:
                observation = Observation.fail(NUDGE)
            elif call.name == "lookup_ticket" and call.key in failed_ticket_lookups:
                observation = Observation.fail(
                    "This exact ticket lookup already failed. Do not retry it; "
                    "explain that the ticket could not be retrieved."
                )
            elif time_limit_reached:
                observation = Observation.fail(
                    "Agent time budget exceeded before this tool call."
                )
            else:
                try:
                    remaining = budget.max_seconds - (time.monotonic() - run.t0)
                    if remaining <= 0:
                        observation = Observation.fail(
                            "Agent time budget exceeded before this tool call."
                        )
                        time_limit_reached = True
                    else:
                        async with asyncio.timeout(remaining):
                            observation = await dispatch(
                                call, tools, budget.tool_timeout
                            )
                except TimeoutError:
                    observation = Observation.fail(
                        "Agent time budget exceeded during this tool call."
                    )
                    time_limit_reached = True
                except asyncio.CancelledError:
                    observation = Observation.fail(
                        "Agent cancelled during this tool call."
                    )
                    stop_reason = "cancelled"
            if call.name == "lookup_ticket" and not observation.ok:
                failed_ticket_lookups.add(call.key)
            guarded = guard_tool_result(call.name, observation.text)
            safe_observation = Observation(
                observation.ok,
                guarded.text,
                observation.ms,
            )
            step = run.log(
                call,
                safe_observation,
                reply.tokens,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": (guarded.model_text or guarded.text)[:1500],
                }
            )
            await _emit_step(emit, step)
        if stop_reason:
            return await _stopped(run, stop_reason, emit)
        if time_limit_reached:
            return await _stopped(run, "max_seconds", emit)

    return await _stopped(run, budget.exceeded(run) or "max_steps", emit)


async def _emit_step(emit: EventEmitter | None, step: object) -> None:
    await _emit(
        emit,
        "step",
        {
            "n": step.n,
            "tool": step.tool,
            "args": _safe_args(step.args),
            "ok": step.ok,
            "observation": step.observation,
            "ms": step.ms,
            "tokens": step.tokens,
        },
    )


def _safe_args(raw: str) -> object:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw[:500]
