from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import TradeCandidate
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue


class CandidateEnvelope(TemperatureBaseModel):
    candidate: TradeCandidate
    event: TemperatureMarketEvent
    bucket: TemperatureBucketMarket
    fair_value: BucketFairValue
    bucket_index: int
    bucket_width_c: int
    expected_entry_price: Decimal


class RiskDecision(TemperatureBaseModel):
    candidate_id: str
    token_id: str
    approved: bool
    reason: str
    details: str | None = None
    proposed_price: Decimal | None = None
    proposed_size: Decimal | None = None
    reserved_notional_usd: Decimal | None = None
    decided_at: datetime


class RiskApprovedCandidate(TemperatureBaseModel):
    envelope: CandidateEnvelope
    decision: RiskDecision


class RiskEvaluationBatch(TemperatureBaseModel):
    approved: list[RiskApprovedCandidate] = Field(default_factory=list)
    rejected: list[RiskDecision] = Field(default_factory=list)
