from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import ConfigDict

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class FreshnessAssessment(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    age_minutes: Decimal
    multiplier: Decimal
    excluded: bool


def assess_forecast_freshness(
    *,
    pricing_time: datetime,
    provider_timestamp: datetime,
    soft_staleness_minutes: int,
    max_staleness_minutes: int,
) -> FreshnessAssessment:
    age_seconds = max((pricing_time - provider_timestamp).total_seconds(), 0.0)
    age_minutes = Decimal(str(age_seconds / 60.0))
    if age_minutes <= Decimal(soft_staleness_minutes):
        return FreshnessAssessment(age_minutes=age_minutes, multiplier=Decimal("1.00"), excluded=False)
    if age_minutes <= Decimal(max_staleness_minutes):
        return FreshnessAssessment(age_minutes=age_minutes, multiplier=Decimal("0.75"), excluded=False)
    return FreshnessAssessment(age_minutes=age_minutes, multiplier=Decimal("0.00"), excluded=True)
