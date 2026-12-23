"""Cost estimates and per-request spend limits."""

import json
import os
from dataclasses import dataclass

from pydantic import BaseModel

PRICES_PER_MILLION: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o": (2.50, 10.00),
    "fake": (0.15, 0.60),
}
TOKEN_ESTIMATE_OVERHEAD = 256


@dataclass(frozen=True, slots=True)
class PricingTable:
    version: str
    prices_per_million: dict[str, tuple[float, float]]

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("pricing version must not be blank")
        if not self.prices_per_million:
            raise ValueError("pricing table must include at least one model")
        if any(
            not model.strip()
            or input_price <= 0
            or output_price <= 0
            for model, (input_price, output_price) in self.prices_per_million.items()
        ):
            raise ValueError("model prices must be positive")

    @classmethod
    def from_env(cls) -> "PricingTable":
        prices = dict(PRICES_PER_MILLION)
        raw = os.getenv("ATLAS_LLM_MODEL_PRICING_JSON", "").strip()
        if raw:
            try:
                overrides = json.loads(raw)
            except json.JSONDecodeError as error:
                raise ValueError("ATLAS_LLM_MODEL_PRICING_JSON must be valid JSON") from error
            if not isinstance(overrides, dict):
                raise ValueError("ATLAS_LLM_MODEL_PRICING_JSON must be a JSON object")
            for model, price in overrides.items():
                if (
                    not isinstance(model, str)
                    or not isinstance(price, dict)
                    or type(price.get("input_per_million_usd")) not in (int, float)
                    or type(price.get("output_per_million_usd")) not in (int, float)
                ):
                    raise ValueError("Each model price requires numeric input/output rates")
                prices[model] = (
                    float(price["input_per_million_usd"]),
                    float(price["output_per_million_usd"]),
                )
        return cls(
            version=os.getenv("ATLAS_LLM_PRICING_VERSION", "atlas-default-v1"),
            prices_per_million=prices,
        )


class BudgetExceeded(RuntimeError):
    """The next bounded model call could exceed the configured cost cap."""


class UnsupportedModelPricing(ValueError):
    """No token price is configured for the selected model."""


def price_for(
    model: str, pricing: PricingTable | None = None
) -> tuple[float, float]:
    table = pricing or PricingTable.from_env()
    matches = [name for name in table.prices_per_million if model.startswith(name)]
    if not matches:
        raise UnsupportedModelPricing(
            f"No token pricing configured for model {model!r}"
        )
    return table.prices_per_million[max(matches, key=len)]


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    pricing: PricingTable | None = None,
) -> float:
    input_price, output_price = price_for(model, pricing)
    return (
        input_tokens * input_price + output_tokens * output_price
    ) / 1_000_000


def estimate_input_tokens(
    messages: list[dict[str, str]], schema: type[BaseModel]
) -> int:
    """Conservative byte-based estimate, including schema and message framing."""
    messages_json = json.dumps(messages, ensure_ascii=False)
    schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    content_bytes = len((messages_json + schema_json).encode("utf-8"))
    return content_bytes + TOKEN_ESTIMATE_OVERHEAD


@dataclass(slots=True)
class Budget:
    """Request-scoped budget; reserve worst-case cost before each model call."""

    cap_usd: float
    spent_usd: float = 0.0
    pricing: PricingTable | None = None

    def __post_init__(self) -> None:
        if self.cap_usd <= 0:
            raise ValueError("cost cap must be greater than zero")
        if self.pricing is None:
            self.pricing = PricingTable.from_env()

    def reserve(self, model: str, input_tokens: int, max_output_tokens: int) -> None:
        worst_case = cost_usd(
            model, input_tokens, max_output_tokens, pricing=self.pricing
        )
        if self.spent_usd + worst_case > self.cap_usd:
            raise BudgetExceeded(
                f"Request has spent {self.spent_usd:.6f} USD of its "
                f"{self.cap_usd:.2f} USD cap; the next call could cost "
                f"{worst_case:.6f} USD"
            )

    def charge(self, model: str, input_tokens: int, output_tokens: int) -> float:
        actual = cost_usd(model, input_tokens, output_tokens, pricing=self.pricing)
        self.spent_usd += actual
        return actual
