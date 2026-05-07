from __future__ import annotations

from datetime import date
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import (
    PositionState,
    PreBreakoutPaperState,
    ResolutionState,
    TemperatureEntrySource,
    TemperatureOrderState,
    YesBandPaperState,
)


class OrderJournalRecord(TemperatureBaseModel):
    journal_id: str
    order_id: str
    token_id: str
    side: Side
    status: TemperatureOrderState
    intent_id: str | None = None
    candidate_id: str | None = None
    position_id: str | None = None
    pricing_id: str | None = None
    rationale: str | None = None
    entry_source: TemperatureEntrySource | None = None
    price: Decimal
    original_size: Decimal
    open_size: Decimal
    repricing_count: int = 0
    trigger: str | None = None
    from_state: str | None = None
    to_state: str | None = None
    reason: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class FillJournalRecord(TemperatureBaseModel):
    fill_id: str
    order_id: str
    token_id: str
    side: Side
    position_id: str | None = None
    fill_role: str
    price: Decimal
    size: Decimal
    remaining_order_size: Decimal | None = None
    resulting_position_size: Decimal | None = None
    created_at: datetime


class PreBreakoutPaperJournalRecord(TemperatureBaseModel):
    journal_id: str
    paper_id: str
    state: PreBreakoutPaperState
    channel: str
    record_id: str | None = None
    market_event_id: str
    event_id: str | None = None
    event_slug: str | None = None
    city_key: str
    target_date: date
    forecast_snapshot_id: str | None = None
    reference_unit: str = "C"
    observed_high_bucket: int
    breakout_threshold_bucket: int | None = None
    breakout_probability: Decimal | None = None
    latest_source_temp: Decimal | None = None
    latest_source_unit: str | None = None
    wu_source_temp_f: Decimal | None = None
    settlement_bucket_now: int | None = None
    next_settlement_bucket: int | None = None
    settlement_tick_distance: int | None = None
    current_bucket_label: str | None = None
    target_bucket_label: str
    target_bucket_lower: int | None = None
    target_bucket_upper: int | None = None
    yes_token_id: str | None = None
    no_token_id: str
    entry_price: Decimal
    fee_cost: Decimal = Decimal("0")
    ev_net_entry: Decimal | None = None
    entry_price_implied_prob: Decimal | None = None
    nowcast_probability_before_cap: Decimal | None = None
    warming_grade: str | None = None
    strong_warming_evidence_names: list[str] = Field(default_factory=list)
    dedup_warming_source_count: int = 0
    minutes_since_peak: int | None = None
    minutes_since_latest: int | None = None
    minutes_to_predicted_peak: int | None = None
    simulated_size: Decimal = Decimal("1")
    opened_at: datetime
    settled_at: datetime | None = None
    observation_id: str | None = None
    observation_finalized: bool | None = None
    final_observed_high_bucket: int | None = None
    final_observed_high_c: Decimal | None = None
    payout_per_share: Decimal | None = None
    pnl_per_share: Decimal | None = None
    pnl_total: Decimal | None = None
    outcome: str | None = None
    reason: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class YesBandPaperJournalRecord(TemperatureBaseModel):
    journal_id: str
    paper_id: str
    state: YesBandPaperState
    record_id: str | None = None
    market_event_id: str
    event_id: str | None = None
    event_slug: str | None = None
    city_key: str
    target_date: date
    forecast_snapshot_id: str | None = None
    reference_unit: str = "C"
    protected_anchor_bucket: int
    band_lower: int
    band_upper: int
    bucket_token_ids: list[str] = Field(default_factory=list)
    bucket_labels: list[str] = Field(default_factory=list)
    invalidated_bucket_labels: list[str] = Field(default_factory=list)
    yes_asks: list[Decimal | None] = Field(default_factory=list)
    yes_ask_sizes: list[Decimal | None] = Field(default_factory=list)
    entry_price: Decimal
    basket_cost: Decimal
    fee_cost: Decimal = Decimal("0")
    in_band_probability: Decimal | None = None
    ev_net_entry: Decimal | None = None
    simulated_size: Decimal
    opened_at: datetime
    settled_at: datetime | None = None
    observation_id: str | None = None
    observation_finalized: bool | None = None
    final_observed_high_bucket: int | None = None
    final_observed_high_c: Decimal | None = None
    payout_per_share: Decimal | None = None
    pnl_per_share: Decimal | None = None
    pnl_total: Decimal | None = None
    outcome: str | None = None
    reason: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class PositionSizeMismatch(TemperatureBaseModel):
    token_id: str
    internal_size: Decimal
    observed_size: Decimal


class ObservedOpenOrder(TemperatureBaseModel):
    order_id: str
    token_id: str
    side: Side | None = None
    price: Decimal | None = None
    open_size: Decimal


class ObservedPortfolioState(TemperatureBaseModel):
    open_order_ids: list[str] = Field(default_factory=list)
    open_orders: list[ObservedOpenOrder] = Field(default_factory=list)
    position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    generated_at: datetime


class PortfolioReconciliationSnapshot(TemperatureBaseModel):
    snapshot_id: str
    healthy: bool
    internal_open_order_ids: list[str] = Field(default_factory=list)
    observed_open_order_ids: list[str] = Field(default_factory=list)
    missing_order_ids: list[str] = Field(default_factory=list)
    unexpected_order_ids: list[str] = Field(default_factory=list)
    internal_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    observed_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    position_size_mismatches: list[PositionSizeMismatch] = Field(default_factory=list)
    orphaned_position_ids: list[str] = Field(default_factory=list)
    reopened_position_ids: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    created_at: datetime


class ReconciledPositionState(TemperatureBaseModel):
    position_id: str
    token_id: str
    status: PositionState
    open_size: Decimal


class PortfolioPositionPerformanceRecord(TemperatureBaseModel):
    portfolio_bucket: str
    proxy_wallet: str | None = None
    token_id: str | None = None
    event_id: str | None = None
    condition_id: str | None = None
    event_slug: str | None = None
    title: str | None = None
    outcome: str | None = None
    outcome_index: int | None = None
    size: Decimal
    avg_price: Decimal | None = None
    initial_value: Decimal | None = None
    current_value: Decimal | None = None
    cash_pnl: Decimal | None = None
    percent_pnl: Decimal | None = None
    total_bought: Decimal | None = None
    realized_pnl: Decimal | None = None
    percent_realized_pnl: Decimal | None = None
    cur_price: Decimal | None = None
    redeemable: bool = False
    mergeable: bool = False
    negative_risk: bool = False
    end_time: datetime | None = None


class PortfolioPerformanceSnapshot(TemperatureBaseModel):
    snapshot_id: str
    funder_address: str
    api_credentials_loaded: bool
    total_value_usd: Decimal | None = None
    current_position_count: int
    closed_position_count: int
    open_order_count: int
    observed_open_order_count: int
    reconciliation_healthy: bool
    reconciliation_actions: list[str] = Field(default_factory=list)
    current_market_value_usd: Decimal = Decimal("0")
    closed_market_value_usd: Decimal = Decimal("0")
    current_cash_pnl_usd: Decimal = Decimal("0")
    current_realized_pnl_usd: Decimal = Decimal("0")
    closed_realized_pnl_usd: Decimal = Decimal("0")
    current_positions: list[PortfolioPositionPerformanceRecord] = Field(default_factory=list)
    closed_positions: list[PortfolioPositionPerformanceRecord] = Field(default_factory=list)
    generated_at: datetime


class ResolutionJournalRecord(TemperatureBaseModel):
    journal_id: str
    source: str
    token_id: str
    position_id: str | None = None
    market_event_id: str | None = None
    event_id: str | None = None
    event_slug: str | None = None
    city_key: str | None = None
    target_date: date | None = None
    outcome: str
    resolution_state: ResolutionState | None = None
    payout_per_share: Decimal | None = None
    observation_id: str | None = None
    observed_high_bucket: int | None = None
    reference_unit: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
