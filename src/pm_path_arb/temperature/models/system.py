from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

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


class TemperatureYesBandPaperRecord(TemperatureBaseModel):
    record_id: str
    market_event_id: str
    city_key: str
    target_date: date
    forecast_snapshot_id: str
    created_at: datetime
    reference_unit: str = "C"
    protected_anchor_bucket: int
    band_lower: int
    band_upper: int
    bucket_token_ids: list[str] = Field(default_factory=list)
    bucket_labels: list[str] = Field(default_factory=list)
    invalidated_bucket_labels: list[str] = Field(default_factory=list)
    yes_asks: list[Decimal | None] = Field(default_factory=list)
    yes_ask_sizes: list[Decimal | None] = Field(default_factory=list)
    basket_executable_shares: Decimal | None = None
    basket_required_balance_usd: Decimal | None = None
    available_balance_usd: Decimal | None = None
    basket_cost: Decimal | None = None
    fee_cost: Decimal = Decimal("0")
    in_band_probability: Decimal | None = None
    ev_net_entry: Decimal | None = None
    qualified: bool = False
    reason: str
    observed_high_c: Decimal | None = None
    latest_observed_temp_c: Decimal | None = None
    predicted_high_c: Decimal | None = None


class TemperaturePreBreakoutPaperRecord(TemperatureBaseModel):
    record_id: str
    market_event_id: str
    city_key: str
    target_date: date
    forecast_snapshot_id: str
    created_at: datetime
    reference_unit: str = "C"
    observed_high_bucket: int
    breakout_threshold_bucket: int | None = None
    breakout_probability: Decimal | None = None
    observed_high_c: Decimal | None = None
    latest_observed_temp_c: Decimal | None = None
    latest_observed_at: datetime | None = None
    current_bucket_label: str | None = None
    target_bucket_label: str
    target_bucket_lower: int | None = None
    target_bucket_upper: int | None = None
    yes_token_id: str | None = None
    no_token_id: str
    yes_best_bid: Decimal | None = None
    yes_best_ask: Decimal | None = None
    no_best_bid: Decimal | None = None
    no_best_ask: Decimal | None = None
    taker_entry_price: Decimal | None = None
    taker_fee_cost: Decimal | None = None
    taker_ev_net_entry: Decimal | None = None
    taker_qualified: bool = False
    taker_reason: str
    maker_entry_price: Decimal | None = None
    maker_fee_cost: Decimal | None = None
    maker_ev_net_entry: Decimal | None = None
    maker_qualified: bool = False
    maker_reason: str
    qualified: bool = False
    reason: str
    trend_direction: str | None = None
    warming_evidence_count: int = 0
    cooling_evidence_count: int = 0
    trend_evidence_names: list[str] = Field(default_factory=list)
    latest_raw_report: str | None = None
    latest_cloud_cover_text: str | None = None
    latest_wind_speed_kt: Decimal | None = None
    latest_pressure_hpa: Decimal | None = None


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
    same_day_no_skip_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_records: list[TemperatureYesBandPaperRecord] = Field(default_factory=list)
    pre_breakout_paper_counts: dict[str, int] = Field(default_factory=dict)
    pre_breakout_paper_records: list[TemperaturePreBreakoutPaperRecord] = Field(default_factory=list)
    planned_candidate_ids: list[str] = Field(default_factory=list)
    expired_candidate_ids: list[str] = Field(default_factory=list)
    alpha_status: TemperatureAlphaStatus | None = None
    baseline_distribution_id: str | None = None
    corrected_distribution_id: str | None = None
    top_scored_token_ids: list[str] = Field(default_factory=list)
    created_at: datetime
