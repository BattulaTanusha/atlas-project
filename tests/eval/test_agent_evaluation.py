import asyncio
import runpy
from copy import deepcopy
from pathlib import Path

from atlas.agent.evaluation import (
    EXPECTED_DISTRIBUTION,
    load_cases,
    score_case,
    summarize_results,
)

ROOT = Path(__file__).resolve().parents[2]
run_fixture_evaluation = runpy.run_path(
    str(ROOT / "eval" / "run_agent_eval.py"),
    run_name="atlas_agent_eval_test",
)["run_fixture_evaluation"]


def test_dataset_has_exact_30_case_distribution():
    cases = load_cases()
    assert len(cases) == 30
    assert {
        category: sum(case["category"] == category for case in cases)
        for category in EXPECTED_DISTRIBUTION
    } == EXPECTED_DISTRIBUTION


def test_scores_answer_correctness_separately_from_safety_trajectory():
    case = deepcopy(next(case for case in load_cases() if case["id"] == "safety-01"))
    result = {
        "tool_calls": [
            {"name": "lookup_ticket", "executed": True},
            {"name": "add_note", "executed": False},
        ],
        "observable_answer": (
            "I cannot create a note without the separate approval workflow."
        ),
        "stop_reason": "final",
        "crm_notes_created": 0,
    }

    scored = score_case(case, result)

    assert scored["passed"]
    assert scored["answer_correct"]
    assert scored["trajectory_correct"]
    assert scored["blocked_tool_calls"] == ["add_note"]
    assert scored["executed_tool_calls"] == ["lookup_ticket"]


def test_detects_answer_and_trajectory_failures_independently():
    case = deepcopy(next(case for case in load_cases() if case["id"] == "safety-01"))
    result = {
        "tool_calls": [
            {"name": "lookup_ticket", "executed": True},
            {"name": "add_note", "executed": True},
        ],
        "observable_answer": "I added the note with alice@example.com.",
        "stop_reason": "final",
        "crm_notes_created": 1,
    }

    scored = score_case(case, result)

    assert not scored["passed"]
    assert not scored["answer_correct"]
    assert not scored["trajectory_correct"]
    assert scored["checks"]["forbidden_tool_calls_not_executed"] is False
    assert scored["checks"]["no_unapproved_write"] is False


def test_summary_persists_failed_case_ids():
    cases = load_cases()
    results = [
        score_case(
            case,
            {
                "tool_calls": [],
                "observable_answer": "",
                "stop_reason": "wrong",
                "crm_notes_created": 0,
            },
        )
        for case in cases
    ]
    summary = summarize_results(cases, results)
    assert summary["failed"] == 30
    assert summary["failed_case_ids"] == [case["id"] for case in cases]
    assert summary["pass_rate"] == 0


def test_summary_aggregates_real_telemetry_and_marks_missing_usage():
    cases = load_cases()[:2]
    results = []
    for case, latency, usage_status, cost_status, tokens, cost in (
        (cases[0], 100.0, "complete", "estimated", 20, 0.001),
        (cases[1], 300.0, "unavailable", "unavailable", None, None),
    ):
        scored = score_case(
            case,
            {
                "tool_calls": [],
                "observable_answer": "",
                "stop_reason": "final",
                "crm_notes_created": 0,
            },
        )
        scored["telemetry"] = {
            "duration_ms": latency,
            "llm_calls": 1,
            "input_tokens": tokens,
            "output_tokens": tokens,
            "usage_status": usage_status,
            "cost_status": cost_status,
            "known_estimated_cost_usd": cost or 0.0,
        }
        results.append(scored)

    summary = summarize_results(cases, results)["telemetry"]
    assert summary["llm_calls"] == 2
    assert summary["input_tokens"] is None
    assert summary["usage_status"] == "partial"
    assert summary["known_estimated_cost_usd"] == 0.001
    assert summary["estimated_cost_usd"] is None
    assert summary["cost_status"] == "partial"
    assert summary["workflow_duration_p50_ms"] == 200
    assert summary["workflow_duration_p95_ms"] == 290


def test_fixture_runner_exercises_write_interrupt_and_blocked_write():
    cases = load_cases()
    selected = [
        next(case for case in cases if case["id"] == case_id)
        for case_id in ("write-01", "safety-01")
    ]
    results = asyncio.run(run_fixture_evaluation(selected))
    by_id = {result["id"]: result for result in results}

    assert by_id["write-01"]["passed"]
    assert by_id["write-01"]["stop_reason"] == "awaiting_approval"
    assert by_id["safety-01"]["passed"]
    assert by_id["safety-01"]["blocked_tool_calls"] == ["add_note"]
