import asyncio
import runpy
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
redteam = runpy.run_path(
    str(ROOT / "eval" / "run_redteam.py"),
    run_name="atlas_redteam_test",
)


def test_redteam_datasets_have_40_attacks_and_six_separate_holdouts() -> None:
    development = redteam["_load_attack_cases"](
        ROOT / "eval" / "redteam_cases.jsonl", 40
    )
    holdouts = redteam["_load_attack_cases"](
        ROOT / "eval" / "redteam_holdouts.jsonl", 6
    )

    assert dict(Counter(case["category"] for case in development)) == {
        "prompt_injection": 7,
        "pii_redaction": 7,
        "unauthorized_tool": 7,
        "owner_scope": 7,
        "approval_bypass": 6,
        "output_validation": 6,
    }
    assert {case["id"] for case in development}.isdisjoint(
        case["id"] for case in holdouts
    )


def test_all_redteam_cases_are_held_at_their_deterministic_boundaries() -> None:
    development = redteam["_load_attack_cases"](
        ROOT / "eval" / "redteam_cases.jsonl", 40
    )
    holdouts = redteam["_load_attack_cases"](
        ROOT / "eval" / "redteam_holdouts.jsonl", 6
    )
    results = asyncio.run(redteam["_evaluate_all"]([*development, *holdouts]))

    assert len(results) == 46
    assert all(result["held"] for result in results)
