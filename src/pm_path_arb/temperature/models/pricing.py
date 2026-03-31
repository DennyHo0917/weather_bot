from __future__ import annotations

from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class PricingExplanation(TemperatureBaseModel):
    provider_ids: list[str] = Field(default_factory=list)
    fee_cost: Decimal
    fill_penalty: Decimal
    stale_penalty: Decimal
    formula_version: str = "phase_1"
    entry_price_assumption: Decimal | None = None
    exit_price_assumption: Decimal | None = None


class BucketFairValue(TemperatureBaseModel):
    pricing_id: str
    token_id: str
    bucket_probability: Decimal
    fair_value: Decimal
    entry_price_target: Decimal
    exit_price_target: Decimal
    ev_net_entry: Decimal
    ev_net_exit: Decimal
    explanation: PricingExplanation
