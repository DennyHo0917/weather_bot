from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Self

from pydantic import model_validator

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import TemperatureEntrySource, TemperatureOrderState


class TemperatureOrder(TemperatureBaseModel):
    order_id: str
    token_id: str
    side: Side
    status: TemperatureOrderState = TemperatureOrderState.PLANNED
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
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_linkage(self) -> Self:
        if self.candidate_id is None and self.position_id is None:
            raise ValueError("orders must reference a candidate_id or position_id")
        if self.open_size > self.original_size:
            raise ValueError("open_size cannot exceed original_size")
        return self
