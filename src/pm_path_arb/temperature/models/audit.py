from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import PositionState, TemperatureEntrySource, TemperatureOrderState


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
