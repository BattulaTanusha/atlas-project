"""Validated tool implementations for Atlas Agent."""

import ast
import asyncio
import logging
import math
import operator
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from atlas.agent.types import Call, Observation
from atlas.diagnostics import request_id_context
from atlas.observability import current_observability, trace_span
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Chunk, Hit


class ToolError(Exception):
    """Expected, user-safe tool failure."""


logger = logging.getLogger(__name__)
_AUDIT_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class SearchKBArgs(BaseModel):
    """Search published Atlas knowledge-base articles for relevant guidance."""

    query: str = Field(min_length=3, max_length=500)
    k: int = Field(default=4, ge=1, le=8)


class LookupTicketArgs(BaseModel):
    """Look up an existing support ticket by its ID, such as T-1042."""

    ticket_id: str = Field(pattern=r"(?i)^T-\d{3,6}$")


class CalculatorArgs(BaseModel):
    """Calculate a numeric expression using +, -, *, /, %, and **."""

    expression: str = Field(min_length=1, max_length=100)


_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def safe_calculate(expression: str) -> int | float:
    if len(expression) > 100:
        raise ToolError("Expression is too long (maximum 100 characters).")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError):
        raise ToolError(
            "Use a numeric expression with +, -, *, /, %, or ** only."
        ) from None
    if sum(1 for _ in ast.walk(tree)) > 40:
        raise ToolError("Expression is too complex.")

    def evaluate(node: ast.AST) -> int | float:
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            if abs(node.value) > 1e15 or (
                isinstance(node.value, float) and not math.isfinite(node.value)
            ):
                raise ToolError("A numeric value is outside the supported range.")
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](evaluate(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e6):
                raise ToolError("Exponent or base is too large.")
            if isinstance(node.op, (ast.Div, ast.Mod)) and right == 0:
                raise ToolError("Division by zero is not allowed.")
            try:
                result = _OPERATORS[type(node.op)](left, right)
            except (ArithmeticError, OverflowError):
                raise ToolError(
                    "The calculation is outside the supported range."
                ) from None
            if (
                not isinstance(result, (int, float))
                or abs(result) > 1e15
                or (isinstance(result, float) and not math.isfinite(result))
            ):
                raise ToolError(
                    "The calculation result is outside the supported range."
                )
            return result
        raise ToolError(
            "Only numeric expressions and approved arithmetic operators are allowed."
        )

    result = evaluate(tree)
    return int(result) if isinstance(result, float) and result.is_integer() else result


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    args: type[BaseModel]
    fn: Callable[[BaseModel], Awaitable[str]]

    def schema(self) -> dict[str, object]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (self.args.__doc__ or "").strip(),
                "parameters": self.args.model_json_schema(),
            },
        }


def build_tools(
    store: object,
    owner_scopes: tuple[str, ...] | None = None,
    rag_settings: RAGSettings | None = None,
) -> dict[str, Tool]:
    retrieval_settings = rag_settings or RAGSettings()

    async def search_kb(args: BaseModel) -> str:
        parsed = SearchKBArgs.model_validate(args)
        hits = await search_published_kb(
            store, parsed.query, parsed.k, owner_scopes, retrieval_settings
        )
        return format_kb_hits(hits)

    async def lookup_ticket(args: BaseModel) -> str:
        parsed = LookupTicketArgs.model_validate(args)
        canonical_id, match = await get_published_ticket(
            store, parsed.ticket_id, owner_scopes
        )
        if match is None:
            raise ToolError(f"Ticket {canonical_id} was not found.")
        return format_ticket(canonical_id, match)

    async def calculate(args: BaseModel) -> str:
        parsed = CalculatorArgs.model_validate(args)
        return str(safe_calculate(parsed.expression))

    return {
        tool.name: tool
        for tool in (
            Tool("search_kb", SearchKBArgs, search_kb),
            Tool("lookup_ticket", LookupTicketArgs, lookup_ticket),
            Tool("calculator", CalculatorArgs, calculate),
        )
    }


async def search_published_kb(
    store: object,
    query: str,
    k: int,
    owner_scopes: tuple[str, ...] | None,
    rag_settings: RAGSettings,
) -> list[Hit]:
    filters: dict[str, str | list[str]] = {"kind": "document"}
    if owner_scopes is not None:
        filters["owner"] = list(owner_scopes)
    started = time.perf_counter()
    hit_count = 0
    outcome = "cancelled"
    try:
        hits = await asyncio.to_thread(
            store.search_v2,
            query,
            k=k,
            filters=filters,
            rerank_enabled=rag_settings.use_reranker,
            reranker_model=rag_settings.reranker_model,
        )
        hit_count = len(hits)
        if not hits:
            outcome = "no_hits"
            raise ToolError(
                "No published knowledge-base results. Try different keywords."
            )
        outcome = "ok"
        return hits
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except ToolError:
        raise
    except Exception:
        outcome = "error"
        raise
    finally:
        logger.info(
            "agent search_kb completed request_id=%s outcome=%s hits=%d elapsed_ms=%.1f",
            request_id_context.get(),
            outcome,
            hit_count,
            (time.perf_counter() - started) * 1000,
        )


async def get_published_ticket(
    store: object,
    ticket_id: str,
    owner_scopes: tuple[str, ...] | None,
) -> tuple[str, Chunk | None]:
    parsed = LookupTicketArgs(ticket_id=ticket_id)
    ticket_number = parsed.ticket_id.strip().upper().removeprefix("T-")
    canonical_id = f"T-{ticket_number}"
    doc_id = f"ticket:{ticket_number}"
    filters: dict[str, str | list[str]] = {"kind": "ticket", "doc_id": doc_id}
    if owner_scopes is not None:
        filters["owner"] = list(owner_scopes)
    matches = await asyncio.to_thread(store.get_published, filters)
    match = next(
        (
            chunk
            for chunk in matches
            if chunk.metadata.get("kind") == "ticket"
            and chunk.metadata.get("doc_id") == doc_id
            and chunk.metadata.get("rag_status") == "published"
        ),
        None,
    )
    return canonical_id, match


def format_kb_hits(hits: list[Hit]) -> str:
    return "\n".join(
        f"[{index}] {hit.chunk.metadata.get('doc_id', hit.chunk.id)} | "
        f"{hit.chunk.metadata.get('title', 'Untitled')} | {hit.chunk.text}"
        for index, hit in enumerate(hits, 1)
    )


def format_ticket(ticket_id: str, chunk: Chunk) -> str:
    metadata = chunk.metadata
    available = [
        f"{label}: {metadata[key]}"
        for key, label in (
            ("category", "Category"),
            ("priority", "Priority"),
            ("status", "Status"),
            ("tags", "Tags"),
        )
        if metadata.get(key)
    ]
    opened_at = metadata.get("created_at") or metadata.get("opened_at")
    if opened_at:
        available.append(f"Opened: {opened_at}")
    sla = metadata.get("sla") or metadata.get("sla_h")
    if sla:
        available.append(f"SLA: {sla}")
    suffix = "\nMetadata: " + " | ".join(available) if available else ""
    return f"{metadata.get('title', '')}\n{chunk.text}{suffix}"


def _validation_message(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, item['loc'])) or 'arguments'}: {item['msg']}"
        for item in error.errors()[:3]
    )


async def dispatch(
    call: Call, tools: dict[str, Tool], timeout: float = 10.0
) -> Observation:
    started = time.monotonic()
    tool = tools.get(call.name)
    observability = current_observability()
    try:
        with trace_span(
            "atlas.tool.execution",
            **{
                "atlas.tool.name": call.name,
                "atlas.tool.mcp": bool(getattr(tool, "is_mcp", False)),
            },
        ):
            if tool is None:
                observation = Observation.fail(
                    f"Unknown tool. Available tools: {', '.join(tools)}"
                )
            else:
                try:
                    args = tool.args.model_validate_json(call.raw_args or "{}")
                    result = await asyncio.wait_for(tool.fn(args), timeout=timeout)
                    observation = Observation.success(result)
                except ValidationError as error:
                    observation = Observation.fail(
                        f"Bad arguments: {_validation_message(error)}"
                    )
                except (ValueError, TypeError) as error:
                    observation = Observation.fail(f"Bad arguments: {error}")
                except ToolError as error:
                    observation = Observation.fail(str(error))
                except asyncio.TimeoutError:
                    observation = Observation.fail(
                        f"{call.name} timed out after {timeout:g} seconds."
                    )
                except Exception as error:
                    observation = Observation.fail(
                        f"{call.name} failed ({type(error).__name__})."
                    )
    except BaseException:
        if observability is not None:
            observability.record_tool(
                call.name,
                outcome="failure",
                duration_seconds=time.monotonic() - started,
                mcp=bool(getattr(tool, "is_mcp", False)),
                error_class="other",
            )
        raise
    observation.ms = int((time.monotonic() - started) * 1000)
    _audit_tool_call(call.name, observation)
    if observability is not None:
        observation_error = observation.text.casefold()
        error_class = "timeout" if "timed out" in observation_error else "other"
        observability.record_tool(
            call.name,
            outcome="success" if observation.ok else "failure",
            duration_seconds=observation.ms / 1000,
            mcp=bool(getattr(tool, "is_mcp", False)),
            error_class=error_class,
        )
    return observation


def _audit_tool_call(tool_name: str, observation: Observation) -> None:
    from atlas.observability import current_run_ids

    correlation_id, run_id = current_run_ids()
    logger.info(
        "tool_audit",
        extra={
            "audit_event": {
                "event": "tool_call",
                "tool": tool_name if _AUDIT_TOOL_NAME.fullmatch(tool_name) else "other",
                "outcome": "success" if observation.ok else "failure",
                "duration_ms": observation.ms,
                "correlation_id": correlation_id,
                "run_id": run_id,
            }
        },
    )
