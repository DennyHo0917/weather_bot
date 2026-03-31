from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import PositionState, ResolutionState


class PositionThesis(TemperatureBaseModel):
    position_id: str
    token_id: str
    status: PositionState = PositionState.OPEN
    resolution_state: ResolutionState = ResolutionState.AWAITING_OFFICIAL_RESULT
    entry_fair_value: Decimal
    latest_fair_value: Decimal
    entry_distribution_id: str
    latest_distribution_id: str
    entry_price: Decimal
    current_price: Decimal | None = None
    open_size: Decimal
    exit_required: bool = False
    created_at: datetime
    updated_at: datetime

