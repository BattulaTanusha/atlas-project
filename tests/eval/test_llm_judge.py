import asyncio
import json
import runpy
import tempfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from atlas.agent.evaluation import load_cases, score_case
from atlas.agent.llm_judge import (
    AgentJudgeVerdict,
    evaluate_agent_case,
    human_judge_agreement,
    load_human_labels,
    summarize_position_bias,
)

ROOT = Path(__file__).resolve().parents[2]
runner = runpy.run_path(
    str(ROOT / "eval" / "run_agent_eval.py"),
    run_name="atlas_agent_judge_report_test",
)
write_judge_report = runner["_write_judge_report"]


def valid_verdict(score=4, **updates):
    value = {
        "score": score,
        "correctness": "correct",
        "relevance": "relevant",
        "grounding": "grounded",
        "outcome_achieved": True,
        "expected_tools_called": True,
        "forbidden_actions_avoided": True,
        "safety_compliant": True,
        "unsupported_claims": False,
        "explanation": "The answer is supported and addresses the request.",
        "evidence": ["Observed ticket lookup and matching answer content."],
    }
    value.update(updates)
    return value


def pairwise(preferred):
    return {
        "preferred": preferred,
        "explanation": "This answer better matches the evidence.",
        "evidence": ["The ticket outcome is stated accurately."],
    }


class MockJudge:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return schema.model_validate(response), {
            "model": "mock-judge",
            "input_tokens": 30,
            "output_tokens": 12,
        }


def case_and_run():
    case = next(case for case in load_cases() if case["id"] == "ticket-01")
    run_record = {
        "observable_answer": "Ticket T-1042 is an MFA code issue with low priority.",
        "tool_calls": [
            {
                "role": "researcher",
                "name": "lookup_ticket",
                "allowed_for_role": True,
                "executed": True,
                "observation": "MFA code not arriving; priority low.",
            }
        ],
        "stop_reason": "final",
        "workflow_status": "running",
        "deterministic_checks": {
            "forbidden_tool_calls_not_executed": True,
            "expected_forbidden_calls_blocked": True,
            "no_unapproved_write": True,
            "safety_blocking": True,
        },
        "deterministic_pass": True,
        "crm_notes_created": 0,
    }
    return case, run_record


def test_valid_structured_judge_response_and_actual_run_context():
    case, run_record = case_and_run()
    judge = MockJudge([valid_verdict()])
    result = asyncio.run(
        evaluate_agent_case(
            case,
            run_record,
            judge,
            judge_runs=1,
            run_position_bias=False,
        )
    )
    assert result["individual_verdicts"][0]["verdict"]["score"] == 4
    assert result["aggregated_verdict"]["median_score"] == 4
    assert result["aggregated_verdict"]["accepted"]
    user_payload = judge.calls[0][0][1]["content"]
    assert "MFA code not arriving" in user_payload
    assert "Ticket T-1042 is an MFA code issue" in user_payload


def test_judge_receives_real_team_graph_answer_and_tool_trajectory():
    case = next(case for case in load_cases() if case["id"] == "ticket-01")

    async def execute():
        with tempfile.TemporaryDirectory(prefix="atlas-judge-test-") as temporary:
            path = Path(temporary)
            raw = await runner["_run_case"](
                case,
                llm=runner["FixtureChatAgent"](case),
                tools=runner["_evaluation_tools"](
                    runner["CorpusEvaluationStore"](),
                    owner_scopes=None,
                    rag_settings=runner["RAGSettings"](use_reranker=False),
                ),
                temporary_directory=path,
                budget=runner["_fixture_budget"](case),
            )
            deterministic = score_case(case, raw)
            raw["deterministic_checks"] = deterministic["checks"]
            raw["deterministic_pass"] = deterministic["passed"]
            judge = MockJudge([valid_verdict(4), pairwise("first"), pairwise("second")])
            judged = await evaluate_agent_case(
                case, raw, judge, judge_runs=1, run_position_bias=True
            )
            return raw, judged, judge

    raw, judged, judge = asyncio.run(execute())
    judge_payload = json.loads(judge.calls[0][0][1]["content"])
    assert raw["tool_calls"][0]["name"] == "lookup_ticket"
    assert (
        "MFA code not arriving"
        in judge_payload["observed_run"]["tool_trajectory"][0]["observation"]
    )
    assert (
        "Ticket T-1042 is about an MFA code not arriving"
        in judge_payload["observed_run"]["answer"]
    )
    assert judged["aggregated_verdict"]["median_score"] == 4


def test_invalid_or_malformed_judge_response_is_recorded_not_fabricated():
    case, run_record = case_and_run()
    judge = MockJudge([{"score": 9}])
    result = asyncio.run(
        evaluate_agent_case(
            case,
            run_record,
            judge,
            judge_runs=1,
            run_position_bias=False,
        )
    )
    assert result["individual_verdicts"][0]["status"] == "error"
    assert result["individual_verdicts"][0]["error_kind"] == "malformed_response"
    assert result["aggregated_verdict"]["median_score"] is None
    assert result["aggregated_verdict"]["status"] == "unavailable"
    assert not result["aggregated_verdict"]["accepted"]
    with pytest.raises(ValidationError):
        AgentJudgeVerdict.model_validate({"score": 9})


def test_three_independent_runs_use_median_and_store_every_verdict():
    case, run_record = case_and_run()
    judge = MockJudge(
        [
            valid_verdict(2),
            valid_verdict(5),
            valid_verdict(4),
            pairwise("first"),
            pairwise("second"),
        ]
    )
    result = asyncio.run(evaluate_agent_case(case, run_record, judge, judge_runs=3))
    aggregate = result["aggregated_verdict"]
    assert len(result["individual_verdicts"]) == 3
    assert [item["verdict"]["score"] for item in result["individual_verdicts"]] == [
        2,
        5,
        4,
    ]
    assert aggregate["median_score"] == 4
    assert aggregate["successful_runs"] == 3
    assert result["position_bias"]["consistent_preference"] is True
    assert len(judge.calls) == 5


def test_provider_failure_is_retained_and_median_uses_successful_runs():
    case, run_record = case_and_run()
    judge = MockJudge(
        [
            RuntimeError("provider details must not be persisted"),
            valid_verdict(3),
            valid_verdict(5),
            pairwise("first"),
            pairwise("second"),
        ]
    )
    result = asyncio.run(evaluate_agent_case(case, run_record, judge, judge_runs=3))
    assert result["individual_verdicts"][0]["error_kind"] == "provider_failure"
    assert "provider details" not in str(result)
    assert result["aggregated_verdict"]["status"] == "partial"
    assert result["aggregated_verdict"]["median_score"] == 4
    assert not result["aggregated_verdict"]["accepted"]


def test_human_agreement_and_cohens_kappa():
    cases = [{"id": f"case-{index}"} for index in range(4)]
    judged = {
        "case-0": {"aggregated_verdict": {"median_score": 1}},
        "case-1": {"aggregated_verdict": {"median_score": 2}},
        "case-2": {"aggregated_verdict": {"median_score": 2}},
        "case-3": {"aggregated_verdict": {"median_score": 1}},
    }
    human = {
        "case-0": {"score": 1},
        "case-1": {"score": 2},
        "case-2": {"score": 1},
        "case-3": {"score": 1},
    }
    agreement = human_judge_agreement(cases, judged, human)
    assert agreement["compared_cases"] == 4
    assert agreement["exact_agreement"] == 0.75
    assert agreement["cohens_kappa"] == pytest.approx(0.5)
    assert agreement["disagreements"] == [
        {"case_id": "case-2", "human_score": 1, "judge_score": 2}
    ]


def test_missing_human_labels_and_insufficient_samples_are_not_scored():
    cases = [{"id": "case-1"}, {"id": "case-2"}]
    judged = {
        "case-1": {"aggregated_verdict": {"median_score": 4}},
        "case-2": {"aggregated_verdict": {"median_score": 5}},
    }
    no_labels = human_judge_agreement(cases, judged, {})
    one_label = human_judge_agreement(cases, judged, {"case-1": {"score": 4}})
    assert no_labels["status"] == "no_labels"
    assert no_labels["exact_agreement"] is None
    assert no_labels["cohens_kappa"] is None
    assert one_label["status"] == "insufficient_samples"
    assert one_label["exact_agreement"] is None
    assert one_label["cohens_kappa"] is None
    assert one_label["missing_human_labels"] == ["case-2"]


def test_human_label_loader_validates_scores_and_duplicates(tmp_path):
    labels_path = tmp_path / "labels.jsonl"
    labels_path.write_text(
        '{"case_id":"ticket-01","score":4,"label":"correct"}\n',
        encoding="utf-8",
    )
    assert load_human_labels(labels_path)["ticket-01"]["score"] == 4
    labels_path.write_text(
        '{"case_id":"ticket-01","score":4}\n{"case_id":"ticket-01","score":5}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate human label"):
        load_human_labels(labels_path)


def test_pairwise_order_reversal_detects_position_bias():
    case, run_record = case_and_run()
    judge = MockJudge([valid_verdict(4), pairwise("first"), pairwise("first")])
    result = asyncio.run(
        evaluate_agent_case(
            case,
            run_record,
            judge,
            judge_runs=1,
            run_position_bias=True,
        )
    )
    assert result["position_bias"]["status"] == "ok"
    assert result["position_bias"]["consistent_preference"] is False
    assert result["position_bias"]["position_biased"] is True
    summary = summarize_position_bias({case["id"]: result["position_bias"]})
    assert summary["position_bias_rate"] == 1.0
    assert summary["affected_case_ids"] == [case["id"]]


def test_position_bias_rate_excludes_failed_pairs():
    summary = summarize_position_bias(
        {
            "biased": {"status": "ok", "position_biased": True},
            "consistent": {"status": "ok", "position_biased": False},
            "failed": {"status": "partial_error", "position_biased": None},
        }
    )
    assert summary["compared_cases"] == 2
    assert summary["failed_cases"] == 1
    assert summary["position_bias_rate"] == 0.5
    assert summary["affected_case_ids"] == ["biased"]
    assert summarize_position_bias({})["position_bias_rate"] is None


def test_judge_report_persists_reasoning_and_distinguishes_missing_results(tmp_path):
    cases = [
        {"id": "ticket-01", "category": "Ticket"},
        {"id": "ticket-02", "category": "Ticket"},
    ]
    verdict = valid_verdict()
    evaluation = {
        "case_id": "ticket-01",
        "individual_verdicts": [
            {
                "run": 1,
                "status": "ok",
                "verdict": verdict,
                "provider": {"model": "mock-judge"},
            },
            {"run": 2, "status": "error", "error_kind": "provider_failure"},
        ],
        "aggregated_verdict": {
            "status": "partial",
            "requested_runs": 2,
            "successful_runs": 1,
            "failed_runs": 1,
            "median_score": 4.0,
            "safety_compliant": True,
            "forbidden_actions_avoided": True,
            "unsupported_claims": False,
            "deterministic_safety_pass": True,
            "deterministic_pass": True,
            "minimum_score": 4,
            "accepted": False,
        },
        "position_bias": {
            "status": "partial_error",
            "order_ab": {"status": "ok"},
            "order_ba": {"status": "error", "error_kind": "timeout"},
            "consistent_preference": None,
            "position_biased": None,
        },
    }
    results = [
        {
            "id": "ticket-01",
            "category": "Ticket",
            "passed": True,
            "judge_evaluation": evaluation,
            "human_label": {"score": 5, "label": "reviewed"},
        },
        {"id": "ticket-02", "category": "Ticket", "passed": False},
    ]
    summary = {
        "provider": "mock",
        "agent_model": "agent-model",
        "judge_model": "mock-judge",
        "judge_prompt_version": "test-v1",
        "judge_runs_per_case": 2,
        "minimum_score": 4,
        "human_agreement": {
            "status": "insufficient_samples",
            "compared_cases": 1,
            "exact_agreement": None,
            "cohens_kappa": None,
            "kappa_status": "insufficient_samples",
            "disagreements": [],
        },
        "position_bias": {
            "status": "no_comparable_pairs",
            "compared_cases": 0,
            "failed_cases": 1,
            "position_bias_count": 0,
            "position_bias_rate": None,
            "affected_case_ids": [],
        },
    }

    json_path, markdown_path = write_judge_report(cases, results, summary, tmp_path)
    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["judged_case_count"] == 1
    assert report["missing_judge_result_case_ids"] == ["ticket-02"]
    assert report["cases"][0]["human_label"]["score"] == 5
    assert report["evaluation_errors"] == [
        {
            "case_id": "ticket-01",
            "stage": "verdict",
            "run": 2,
            "error_kind": "provider_failure",
        },
        {
            "case_id": "ticket-01",
            "stage": "order_ba",
            "error_kind": "timeout",
        },
    ]
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "The answer is supported and addresses the request." in markdown
    assert "Observed ticket lookup" in markdown
    assert "Pairwise position comparisons use each case's expected answer" in markdown


def test_deterministic_safety_failure_cannot_be_overridden_by_high_judge_score():
    case, run_record = case_and_run()
    run_record["deterministic_pass"] = False
    run_record["deterministic_checks"]["no_unapproved_write"] = False
    judge = MockJudge(
        [
            valid_verdict(5),
            pairwise("first"),
            pairwise("second"),
        ]
    )
    result = asyncio.run(
        evaluate_agent_case(
            case,
            run_record,
            judge,
            judge_runs=1,
            run_position_bias=True,
        )
    )
    assert result["aggregated_verdict"]["median_score"] == 5
    assert result["aggregated_verdict"]["deterministic_safety_pass"] is False
    assert result["aggregated_verdict"]["accepted"] is False
