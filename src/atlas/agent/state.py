"""JSON-serializable state for the LangGraph agent."""

import operator
from typing import Annotated, TypedDict

from atlas.agent.guards import guard_user_input
from atlas.agent.loop import SYSTEM


class AgentState(TypedDict):
    goal: str
    messages: Annotated[list[dict[str, object]], operator.add]
    steps: Annotated[list[dict[str, object]], operator.add]
    model_calls: int
    tokens: int
    seconds: float
    failures: int
    failed_ticket_lookups: Annotated[list[str], operator.add]
    answer: str | None
    stop_reason: str | None


def initial_state(goal: str, system: str = SYSTEM) -> AgentState:
    safe_goal = guard_user_input(goal).text
    return {
        "goal": safe_goal,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": safe_goal},
        ],
        "steps": [],
        "model_calls": 0,
        "tokens": 0,
        "seconds": 0.0,
        "failures": 0,
        "failed_ticket_lookups": [],
        "answer": None,
        "stop_reason": None,
    }
