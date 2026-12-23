import pytest

from atlas.llm.cost import (
    Budget,
    BudgetExceeded,
    PricingTable,
    UnsupportedModelPricing,
    cost_usd,
    price_for,
)


def test_environment_pricing_override_and_version(monkeypatch):
    monkeypatch.setenv("ATLAS_LLM_PRICING_VERSION", "reviewed-test-v2")
    monkeypatch.setenv(
        "ATLAS_LLM_MODEL_PRICING_JSON",
        '{"custom-model":{"input_per_million_usd":2.0,"output_per_million_usd":4.0}}',
    )
    pricing = PricingTable.from_env()
    assert pricing.version == "reviewed-test-v2"
    assert price_for("custom-model-2026", pricing) == (2.0, 4.0)
    assert cost_usd("custom-model", 1_000_000, 500_000, pricing=pricing) == 4.0


def test_pricing_budget_uses_configured_table():
    pricing = PricingTable("test-v1", {"test-model": (1.0, 2.0)})
    budget = Budget(0.002, pricing=pricing)
    budget.reserve("test-model", 1000, 500)
    charged = budget.charge("test-model", 1000, 500)
    assert charged == pytest.approx(0.002)
    assert budget.spent_usd == pytest.approx(0.002)
    assert pricing.version == "test-v1"


def test_unknown_model_pricing_is_unavailable_not_zero():
    pricing = PricingTable("only-known-models", {"known-model": (1.0, 1.0)})
    with pytest.raises(UnsupportedModelPricing):
        cost_usd("unlisted-model", 100, 100, pricing=pricing)


def test_budget_rejects_spend_above_configured_cost_cap():
    pricing = PricingTable("test-cap-v1", {"test-model": (10.0, 10.0)})
    budget = Budget(0.001, pricing=pricing)
    with pytest.raises(BudgetExceeded):
        budget.reserve("test-model", 1000, 1000)
