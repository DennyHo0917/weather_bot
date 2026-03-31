from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType


class RedemptionTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_key: str
    action_type: SettlementActionType
    funder_address: str
    condition_id: str
    asset: str | None = None
    opposite_asset: str | None = None
    outcome: str | None = None
    event_slug: str | None = None
    size_tokens: Decimal
    amount_raw: int | None = None
    index_sets: list[int]
    redeem_amounts: list[int] | None = None
    partition: list[int] | None = None
    negative_risk: bool = False
    status: RedemptionTaskStatus
    attempt_count: int = 0
    last_transaction_id: str | None = None
    last_transaction_hash: str | None = None
    last_transaction_state: str | None = None
    last_error: str | None = None
    next_retry_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class SettlementReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created_at: datetime
    relayer_available: bool
    candidate_count: int
    submitted_count: int
    confirmed_count: int
    succeeded_count: int
    retryable_count: int
    skipped_duplicate_count: int
    failed_count: int
    canceled_open_order_count: int
    warnings: list[str]
    tasks: list[RedemptionTask]
