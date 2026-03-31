from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Self

from pydantic import model_validator

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import CandidateRiskStatus, CandidateState, ExecutionIntentAction


class TradeCandidate(TemperatureBaseModel):
    candidate_id: str
    city_key: str
    target_date: date
    token_id: str
    side: str = "buy_yes"
    fair_value: Decimal
    market_price: Decimal
    edge: Decimal
    ev_net: Decimal
    forecast_snapshot_id: str
    risk_status: CandidateRiskStatus = CandidateRiskStatus.PENDING
    state: CandidateState = CandidateState.IDENTIFIED
    decision_reason: str


class ExecutionIntent(TemperatureBaseModel):
    intent_id: str
    action: ExecutionIntentAction
    token_id: str
    side: Side | None = None
    candidate_id: str | None = None
    position_id: str | None = None
    order_id: str | None = None
    price: Decimal | None = None
    size: Decimal = Decimal("0")
    maker_only: bool = True
    reason: str
    created_at: datetime

    @model_validator(mode="after")
    def validate_intent(self) -> Self:
        if self.candidate_id is None and self.position_id is None and self.order_id is None:
            raise ValueError("execution intents must reference a candidate, position, or order")

        actionable = {
            ExecutionIntentAction.CREATE,
            ExecutionIntentAction.REPLACE,
            ExecutionIntentAction.EXIT,
        }
        if self.action in actionable:
            if self.side is None:
                raise ValueError("actionable execution intents require a side")
            if self.price is None or self.price <= 0 or self.price >= 1:
                raise ValueError("actionable execution intents require a tradable price")
            if self.size <= 0:
                raise ValueError("actionable execution intents require positive size")

        if self.action is ExecutionIntentAction.CREATE and self.candidate_id is None:
            raise ValueError("create intents must reference a candidate_id")
        if self.action is ExecutionIntentAction.REPLACE and self.order_id is None:
            raise ValueError("replace intents must reference an order_id")
        if self.action is ExecutionIntentAction.CANCEL and self.order_id is None:
            raise ValueError("cancel intents must reference an order_id")
        if self.action is ExecutionIntentAction.EXIT and self.position_id is None:
            raise ValueError("exit intents must reference a position_id")
        return self


class DecisionLogRecord(TemperatureBaseModel):
    run_id: str
    entity_type: str
    entity_id: str
    city_key: str | None = None
    target_date: date | None = None
    token_id: str | None = None
    decision_type: str
    inputs_hash: str
    decision_payload: dict[str, Any]
    created_at: datetime

    @model_validator(mode="after")
    def validate_payload(self) -> Self:
        required_keys = {"inputs", "outputs", "reasons", "state_before", "state_after"}
        missing = required_keys.difference(self.decision_payload)
        if missing:
            raise ValueError(f"decision_payload missing required keys: {sorted(missing)}")
        return self
