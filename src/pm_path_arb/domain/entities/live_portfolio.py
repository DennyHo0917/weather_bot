from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict


class LivePositionSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proxy_wallet: str | None = None
    asset: str | None = None
    event_id: str | None = None
    condition_id: str | None = None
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
    title: str | None = None
    slug: str | None = None
    event_slug: str | None = None
    outcome: str | None = None
    outcome_index: int | None = None
    opposite_outcome: str | None = None
    opposite_asset: str | None = None
    end_time: datetime | None = None
    negative_risk: bool = False


class LiveActivitySnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activity_id: str | None = None
    proxy_wallet: str | None = None
    activity_type: str | None = None
    side: str | None = None
    condition_id: str | None = None
    asset: str | None = None
    outcome: str | None = None
    size: Decimal | None = None
    usdc_size: Decimal | None = None
    price: Decimal | None = None
    transaction_hash: str | None = None
    title: str | None = None
    slug: str | None = None
    timestamp: datetime | None = None
    negative_risk: bool = False


class LivePortfolioSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    funder_address: str
    api_credentials_loaded: bool
    total_value_usd: Decimal | None = None
    current_positions: list[LivePositionSnapshot]
    closed_positions: list[LivePositionSnapshot]
    recent_activity: list[LiveActivitySnapshot]
    open_orders: list[dict[str, Any]]
    generated_at: datetime


class LivePortfolioReconciliationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    funder_address: str
    api_credentials_loaded: bool
    total_value_usd: Decimal | None = None
    current_position_count: int
    closed_position_count: int
    activity_count: int
    open_order_count: int
    position_proxy_wallet_mismatches: int
    activity_proxy_wallet_mismatches: int
    order_owner_mismatches: int
    position_condition_ids_without_open_orders: list[str]
    open_order_markets_without_positions: list[str]
    warnings: list[str]
    generated_at: datetime
