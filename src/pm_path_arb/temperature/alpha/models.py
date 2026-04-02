from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import TemperatureAlphaStatus, TemperatureMetric


class TemperatureFeatureVector(TemperatureBaseModel):
    feature_vector_id: str
    schema_version: str = "temperature_alpha_features_v1"
    city_key: str
    target_date: date
    market_event_id: str
    metric: TemperatureMetric = TemperatureMetric.DAILY_HIGH
    timezone: str
    generated_at: datetime
    source_distribution_id: str
    source_forecast_snapshot_id: str
    mu_base_c: Decimal
    sigma_base_c: Decimal
    support_min_c: int
    support_max_c: int
    provider_disagreement_c: Decimal
    provider_count: int
    provider_family_count: int
    freshness_ok: bool
    degraded_freshness: bool
    forecast_age_minutes: int
    time_to_resolution_minutes: int
    refresh_count_6h: int = 0
    forecast_drift_1h_c: Decimal | None = None
    forecast_drift_3h_c: Decimal | None = None
    forecast_drift_abs_3h_c: Decimal | None = None
    hourly_implied_high_c: Decimal | None = None
    daily_hourly_gap_c: Decimal | None = None
    wind_speed_avg: Decimal | None = None
    wind_speed_max: Decimal | None = None
    wind_gust_max: Decimal | None = None
    wind_speed_morning_avg: Decimal | None = None
    wind_speed_afternoon_avg: Decimal | None = None
    humidity_avg: Decimal | None = None
    humidity_max: Decimal | None = None
    humidity_morning_avg: Decimal | None = None
    humidity_afternoon_avg: Decimal | None = None
    dew_point_avg_c: Decimal | None = None
    dew_point_max_c: Decimal | None = None
    cloud_cover_avg: Decimal | None = None
    cloud_cover_max: Decimal | None = None
    cloud_cover_afternoon_avg: Decimal | None = None
    precip_probability_max: Decimal | None = None
    precip_probability_afternoon_max: Decimal | None = None
    precip_amount_sum: Decimal | None = None
    pressure_avg: Decimal | None = None
    pressure_trend_3h: Decimal | None = None
    diurnal_range_c: Decimal | None = None
    hour_of_peak_temp: int | None = None
    sunrise_local_hour: Decimal | None = None
    sunset_local_hour: Decimal | None = None
    daylight_minutes: int | None = None
    sunrise_to_peak_minutes: int | None = None
    peak_to_sunset_minutes: int | None = None
    feature_coverage_ratio: Decimal
    feature_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_vector(self) -> Self:
        if self.sigma_base_c <= 0:
            raise ValueError("sigma_base_c must be positive")
        if self.provider_count < 1:
            raise ValueError("provider_count must be >= 1")
        if self.provider_family_count < 1:
            raise ValueError("provider_family_count must be >= 1")
        if not Decimal("0") <= self.feature_coverage_ratio <= Decimal("1"):
            raise ValueError("feature_coverage_ratio must be in [0, 1]")
        return self


class ResidualCorrectionOutput(TemperatureBaseModel):
    correction_id: str
    market_event_id: str
    feature_vector_id: str
    model_version: str
    delta_mu: Decimal = Decimal("0")
    reason_codes: list[str] = Field(default_factory=list)
    generated_at: datetime


class UncertaintyAdjustmentOutput(TemperatureBaseModel):
    adjustment_id: str
    market_event_id: str
    feature_vector_id: str
    model_version: str
    sigma_multiplier: Decimal = Decimal("1")
    confidence_score: Decimal
    coverage_penalty: Decimal = Decimal("0")
    disagreement_penalty: Decimal = Decimal("0")
    generated_at: datetime

    @model_validator(mode="after")
    def validate_adjustment(self) -> Self:
        if self.sigma_multiplier <= 0:
            raise ValueError("sigma_multiplier must be positive")
        for field_name in ("confidence_score", "coverage_penalty", "disagreement_penalty"):
            value = getattr(self, field_name)
            if not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{field_name} must be in [0, 1]")
        return self


class CorrectedTemperatureEstimate(TemperatureBaseModel):
    estimate_id: str
    market_event_id: str
    city_key: str
    target_date: date
    feature_vector_id: str
    correction_id: str
    adjustment_id: str
    mu_base_c: Decimal
    sigma_base_c: Decimal
    delta_mu: Decimal
    sigma_multiplier: Decimal
    mu_corrected_c: Decimal
    sigma_corrected_c: Decimal
    confidence_score: Decimal
    generated_at: datetime

    @model_validator(mode="after")
    def validate_estimate(self) -> Self:
        if self.mu_corrected_c != self.mu_base_c + self.delta_mu:
            raise ValueError("mu_corrected_c must equal mu_base_c + delta_mu")
        if self.sigma_corrected_c != self.sigma_base_c * self.sigma_multiplier:
            raise ValueError("sigma_corrected_c must equal sigma_base_c * sigma_multiplier")
        if self.sigma_corrected_c <= 0:
            raise ValueError("sigma_corrected_c must be positive")
        if not Decimal("0") <= self.confidence_score <= Decimal("1"):
            raise ValueError("confidence_score must be in [0, 1]")
        return self


class CorrectedTemperatureDistribution(TemperatureBaseModel):
    distribution_id: str
    market_event_id: str
    city_key: str
    target_date: date
    estimate_id: str
    baseline_distribution_id: str
    probabilities_by_temp_c: dict[int, Decimal]
    support_min_c: int
    support_max_c: int
    generated_at: datetime

    @model_validator(mode="after")
    def validate_distribution(self) -> Self:
        if self.support_min_c > self.support_max_c:
            raise ValueError("support_min_c must be <= support_max_c")
        probability_sum = sum(self.probabilities_by_temp_c.values(), start=Decimal("0"))
        if abs(probability_sum - Decimal("1")) > Decimal("0.000001"):
            raise ValueError("distribution probabilities must sum to 1 within tolerance")
        if any(value < 0 for value in self.probabilities_by_temp_c.values()):
            raise ValueError("distribution probabilities must be non-negative")
        return self


class ScoredTemperatureOpportunity(TemperatureBaseModel):
    score_id: str
    market_event_id: str
    city_key: str
    target_date: date
    token_id: str
    estimate_id: str
    pricing_id: str
    bucket_probability: Decimal
    entry_ev_net: Decimal
    confidence_score: Decimal
    execution_score: Decimal
    observation_pullback_sources: int = 0
    observation_score_multiplier: Decimal = Decimal("1")
    final_score: Decimal
    rank_within_event: int
    global_rank: int | None = None
    suppression_reasons: list[str] = Field(default_factory=list)
    created_at: datetime


class AlphaAuditRecord(TemperatureBaseModel):
    audit_id: str
    run_id: str | None = None
    market_event_id: str
    city_key: str
    target_date: date
    baseline_distribution_id: str
    corrected_distribution_id: str
    feature_vector_id: str
    estimate_id: str
    alpha_status: TemperatureAlphaStatus
    fallback_reason: str | None = None
    model_versions: dict[str, str] = Field(default_factory=dict)
    created_at: datetime


class AlphaComputationResult(TemperatureBaseModel):
    market_event_id: str
    city_key: str
    target_date: date
    alpha_status: TemperatureAlphaStatus
    baseline_distribution_id: str
    corrected_distribution_id: str
    feature_vector: TemperatureFeatureVector
    correction: ResidualCorrectionOutput
    adjustment: UncertaintyAdjustmentOutput
    estimate: CorrectedTemperatureEstimate
    corrected_distribution: CorrectedTemperatureDistribution
    fallback_reason: str | None = None
    model_versions: dict[str, str] = Field(default_factory=dict)
    created_at: datetime
