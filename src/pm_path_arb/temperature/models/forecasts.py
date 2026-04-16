from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Self

from pydantic import Field, model_validator

from pm_path_arb.temperature.models.common import HourlyTemperaturePoint, TemperatureBaseModel
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus


class ProviderForecast(TemperatureBaseModel):
    provider_forecast_id: str
    provider_id: str
    provider_kind: ProviderKind
    provider_name: str
    status: ProviderStatus = ProviderStatus.SUCCESS
    lifecycle_state: ForecastLifecycleState = ForecastLifecycleState.NORMALIZED
    provider_timestamp: datetime | None = None
    fetched_at: datetime
    high_c: Decimal | None = None
    hourly_points: list[HourlyTemperaturePoint] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OfficialObservationSnapshot(TemperatureBaseModel):
    observation_id: str
    source_name: str
    source_url: str | None = None
    status: str = "success"
    target_date: date
    fetched_at: datetime
    reference_unit: str = "C"
    observed_high_c: Decimal | None = None
    observed_high_ref: Decimal | None = None
    observed_high_bucket_c: int | None = None
    latest_observed_temp_c: Decimal | None = None
    latest_observed_temp_ref: Decimal | None = None
    latest_observed_bucket_c: int | None = None
    latest_observed_at: datetime | None = None
    peak_observed_at: datetime | None = None
    first_pullback_seen: bool = False
    first_pullback_at: datetime | None = None
    prior_observed_high_bucket_c: int | None = None
    new_high_detected: bool = False
    new_high_at: datetime | None = None
    minutes_since_latest: int | None = None
    minutes_since_peak: int | None = None
    observation_finalized: bool = False
    hourly_points: list[HourlyTemperaturePoint] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OfficialForecastSnapshot(TemperatureBaseModel):
    forecast_id: str
    source_name: str
    source_url: str | None = None
    status: str = "success"
    target_date: date
    fetched_at: datetime
    predicted_high_c: Decimal | None = None
    predicted_high_ref: Decimal | None = None
    reference_unit: str = "C"
    metadata: dict[str, Any] = Field(default_factory=dict)


class ForecastSnapshot(TemperatureBaseModel):
    forecast_snapshot_id: str
    city_key: str
    target_date: date
    providers: list[ProviderForecast] = Field(default_factory=list)
    official_observation: OfficialObservationSnapshot | None = None
    official_forecast: OfficialForecastSnapshot | None = None
    built_at: datetime
    freshness_ok: bool
    official_observation_trading_ok: bool = True
    official_observation_trading_reason: str | None = None
    official_observation_trading_details: str | None = None
    provider_disagreement_score: Decimal
    lifecycle_state: ForecastLifecycleState = ForecastLifecycleState.ENSEMBLED


class TemperatureDistribution(TemperatureBaseModel):
    distribution_id: str
    city_key: str
    target_date: date
    probabilities_by_temp_c: dict[int, Decimal]
    support_min_c: int
    support_max_c: int
    generated_at: datetime

    @model_validator(mode="after")
    def validate_distribution(self) -> Self:
        if self.support_min_c > self.support_max_c:
            raise ValueError("support_min_c must be <= support_max_c")
        invalid_keys = [
            key
            for key in self.probabilities_by_temp_c
            if key < self.support_min_c or key > self.support_max_c
        ]
        if invalid_keys:
            raise ValueError("distribution keys must stay within support bounds")
        probability_sum = sum(self.probabilities_by_temp_c.values(), start=Decimal("0"))
        if abs(probability_sum - Decimal("1")) > Decimal("0.000001"):
            raise ValueError("distribution probabilities must sum to 1 within tolerance")
        if any(value < 0 for value in self.probabilities_by_temp_c.values()):
            raise ValueError("distribution probabilities must be non-negative")
        return self
