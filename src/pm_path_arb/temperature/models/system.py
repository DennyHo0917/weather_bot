from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.types import TemperatureAlphaStatus, TemperatureRunState, TemperatureRuntimeMode


class TemperatureRun(TemperatureBaseModel):
    run_id: str
    mode: TemperatureRuntimeMode
    status: TemperatureRunState = TemperatureRunState.BOOTSTRAPPING
    active_city_keys: list[str] = Field(default_factory=list)
    started_at: datetime
    updated_at: datetime


class TemperatureNextDayNoAnchorState(TemperatureBaseModel):
    market_event_id: str
    city_key: str
    timezone: str
    target_date: date
    reference_unit: str = "C"
    anchor_predicted_bucket: int
    anchored_at: datetime
    source_name: str
    source_url: str | None = None
    forecast_id: str | None = None
    last_seen_predicted_bucket: int | None = None
    last_seen_at: datetime | None = None
    pending_predicted_bucket: int | None = None
    pending_started_at: datetime | None = None
    pending_confirmation_count: int = 0
    last_shift_confirmed_at: datetime | None = None


class TemperatureSameDayNoAnchorState(TemperatureBaseModel):
    market_event_id: str
    city_key: str
    timezone: str
    target_date: date
    reference_unit: str = "C"
    protected_predicted_buckets: tuple[int, ...] = ()
    anchored_at: datetime
    source_name: str
    source_url: str | None = None
    forecast_id: str | None = None
    last_seen_predicted_bucket: int | None = None
    last_seen_at: datetime | None = None


class PricingSnapshot(TemperatureBaseModel):
    snapshot_id: str
    market_event_id: str
    city_key: str
    target_date: date
    forecast_snapshot_id: str
    distribution_id: str
    fair_values: list[BucketFairValue] = Field(default_factory=list)
    created_at: datetime


class CycleSummaryRecord(TemperatureBaseModel):
    summary_id: str
    run_id: str
    mode: TemperatureRuntimeMode
    city_key: str
    target_date: date
    market_event_id: str
    forecast_snapshot_id: str
    distribution_id: str
    fair_value_count: int = 0
    candidate_count: int = 0
    risk_approved_count: int = 0
    intent_count: int = 0
    planned_candidate_ids: list[str] = Field(default_factory=list)
    expired_candidate_ids: list[str] = Field(default_factory=list)
    alpha_status: TemperatureAlphaStatus | None = None
    baseline_distribution_id: str | None = None
    corrected_distribution_id: str | None = None
    top_scored_token_ids: list[str] = Field(default_factory=list)
    created_at: datetime
